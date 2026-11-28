from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from sentinel_uav.database import initialize_database, open_database
from sentinel_uav.ids import (
    IdsMonitor,
    list_detections,
    security_overview,
)
from sentinel_uav.telemetry.store import MIGRATIONS, _utc_string

START = datetime(2026, 11, 27, 12, tzinfo=UTC)


def _at(seconds: int) -> str:
    return _utc_string(START + timedelta(seconds=seconds))


@pytest.fixture
def lab(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    initialize_database(tmp_path, migrations=MIGRATIONS[: getattr(request, "param", None)])
    with open_database(tmp_path) as db:
        db.executemany(
            "INSERT INTO uavs VALUES (?, ?)", [("scope", "Scope"), ("other", "Other")]
        )
        for uav, profile, fingerprint in (
            ("scope", "synthetic", "b" * 64),
            ("other", "sitl-signed", "c" * 64),
        ):
            db.execute(
                """INSERT INTO gateway_registrations
                   (gateway_id, uav_id, fingerprint, profile, expires_at_utc, system_id,
                    component_id, link_id, key_id) VALUES (?, ?, ?, ?, ?, 1, 1, 1, ?)""",
                (
                    uav,
                    uav,
                    fingerprint,
                    profile,
                    _at(500),
                    "fixture-key" if uav == "other" else None,
                ),
            )
            db.execute(
                """INSERT INTO simulation_runs VALUES (?, ?, ?, 1, 1, ?, NULL)""",
                (uav, uav, "synthetic" if uav == "scope" else "sitl", _at(0)),
            )
            db.execute(
                """INSERT INTO secure_runs (run_id, gateway_id, fingerprint, profile, key_id)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    uav,
                    uav,
                    fingerprint,
                    profile,
                    "fixture-key" if uav == "other" else None,
                ),
            )
        for index, (run, at, committed, verified) in enumerate(
            [
                ("scope", 2, True, False),
                ("scope", 4, False, False),
                ("scope", 32, True, False),
                ("scope", 61, True, False),
                ("scope", 120, True, False),
                ("other", 4, True, True),
            ],
            start=1,
        ):
            db.execute(
                """INSERT INTO telemetry_observations
                   (id, run_id, message_type, received_at_utc, system_id, component_id,
                    mavlink_version, frame_length, authentication)
                   VALUES (?, ?, 'HEARTBEAT', ?, 1, 1, 2, 32, ?)""",
                (index, run, _at(at), "verified" if verified else "unverified"),
            )
            if committed:
                db.execute(
                    "INSERT INTO secure_observations VALUES (?, ?, ?, ?)",
                    (run, index, index, index if verified else None),
                )
        db.executemany(
            "INSERT INTO security_events (at_utc, reason, fingerprint, run_id) VALUES (?, ?, ?, ?)",
            [
                (_at(11), "signature_invalid", "b" * 64, "scope"),
                (_at(12), "signature_invalid", "c" * 64, "scope"),
                (_at(31), "secure_run_opened", "b" * 64, "scope"),
            ],
        )
    return tmp_path


def test_idempotent_windows_and_contiguous_advisory_episodes(
    lab: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def extract(profile, start, observations):
        if start == START + timedelta(seconds=60):
            return None
        return SimpleNamespace(
            names=("message_count",), values=(float(len(observations)),)
        )

    score_calls = []

    def score(window) -> float:
        score_calls.append(window.values)
        return 1.0

    monkeypatch.setattr("sentinel_uav.ids.extract_window", extract)
    monkeypatch.setattr(
        "sentinel_uav.ids._load_model",
        lambda _directory, profile: (
            SimpleNamespace(version="fixture", threshold=0.5, score=score)
            if profile == "synthetic"
            else None
        ),
    )
    monitor = IdsMonitor(lab, lab)

    def connected(_run: str) -> bool:
        return True

    monitor.poll(START + timedelta(seconds=59), connected)
    assert score_calls == []
    monitor.poll(START + timedelta(seconds=181), connected)
    monitor.poll(START + timedelta(seconds=181), connected)
    IdsMonitor(lab, lab).poll(START + timedelta(seconds=181), connected)
    assert score_calls == [(1.0,), (1.0,), (1.0,)]
    assert monitor.state("synthetic") == "healthy"
    assert monitor.state("sitl-signed") == "unavailable"
    with open_database(lab) as db:
        page = list_detections(
            db, uav_id="scope", run_id=None, status=None, limit=2, offset=0
        )
        assert page["next_offset"] == 2
        assert [row["status"] for row in page["rows"]] == ["anomaly", "insufficient"]
        assert page["rows"][1]["score"] is None
        assert page["rows"][1]["observation_count"] == 1
        all_rows = list_detections(
            db,
            uav_id="scope",
            run_id="scope",
            status="anomaly",
            limit=10,
            offset=0,
        )["rows"]
        assert (
            all_rows[1]["alert_id"]
            == all_rows[2]["alert_id"]
            != all_rows[0]["alert_id"]
        )
        assert all_rows[2]["detection_source"] == "ml"
        assert [event["event_id"] for event in all_rows[2]["evidence"]] == [1]
        assert all_rows[1]["detection_source"] == "ml"
        assert all(
            datetime.fromisoformat(row["assessed_at"]) >= datetime.fromisoformat(row["window_end"])
            for row in all_rows
        )
        assert db.execute(
            "SELECT occurrences FROM all_monitoring_alerts WHERE source='ml' ORDER BY first_seen_at"
        ).fetchall() == [(2,), (1,)]


@pytest.mark.parametrize("lab", [5], indirect=True)
def test_migration_keeps_existing_assessment_with_unknown_emission_time(lab: Path) -> None:
    with open_database(lab) as db:
        db.execute(
            """INSERT INTO ids_assessments
                   (run_id, profile, window_start, window_end, feature_schema, model_version,
                    status, score, threshold, observation_count, features_json, evidence_json)
               VALUES ('scope', 'synthetic', ?, ?, 1, 'prior', 'anomaly', 0.8, 0.5, 8, '{}', '[]')""",
            (_at(0), _at(30)),
        )
    initialize_database(lab, migrations=MIGRATIONS)
    with open_database(lab) as db:
        rows = list_detections(
            db, uav_id="scope", run_id=None, status=None, limit=1, offset=0
        )["rows"]
        assert rows[0]["assessed_at"] is None
        assert rows[0]["alert_id"] == "ml:1"


def test_overview_scope_and_signed_proof_never_counts_synthetic_as_verified(
    lab: Path,
) -> None:
    with open_database(lab) as db:

        def overview(uav_id: str | None, authorized: bool):
            return security_overview(
                db,
                uav_id=uav_id,
                is_connected=lambda _run: True,
                include_security=authorized,
                now=START + timedelta(seconds=181),
            )

        scope = overview("scope", True)
        assert scope["profile"] == "synthetic"
        assert scope["authenticated_gateways"] == 1
        assert scope["accepted_messages"] == 4
        assert scope["verified_messages"] == 0
        assert scope["rejected_messages"] == 1
        assert 2 not in {event["id"] for event in scope["recent_events"]}
        admin = overview(None, True)
        assert admin["accepted_messages"] == 5
        assert admin["verified_messages"] == 1
        assert admin["rejected_messages"] == 2
        viewer = overview("other", False)
        assert viewer["connection"] == "connected"
        assert viewer["rejected_messages"] is None
        assert viewer["recent_events"] == []


def test_missing_model_keeps_deterministic_alerts_available(lab: Path) -> None:
    monitor = IdsMonitor(lab, None)
    monitor.poll(START + timedelta(seconds=181), lambda _run: True)
    assert monitor.state("synthetic") == "unavailable"
    with open_database(lab) as db:
        assert db.execute("SELECT count(*) FROM ids_assessments").fetchone() == (0,)
        assert db.execute(
            """SELECT id, kind FROM all_monitoring_alerts
               WHERE uav_id = 'scope' ORDER BY id"""
        ).fetchall() == [("transport:1", "signature_failure")]
