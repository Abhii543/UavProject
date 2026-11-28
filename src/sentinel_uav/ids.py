"""Advisory assessments over durable, securely attributed observations."""

import json
import math
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from sentinel_uav.database import Migration, open_database, write_transaction
from sentinel_uav.ml.features import (
    FEATURE_SCHEMA,
    WINDOW_SECONDS,
    WindowObservation,
    extract_window,
)
from sentinel_uav.monitoring import SEVERITIES

if TYPE_CHECKING:
    from sentinel_uav.ml.anomaly import AnomalyModel

IDS_MIGRATION = Migration(
    5,
    "advisory_intrusion_detection",
    (
        """CREATE TABLE main.ids_assessments (
            id INTEGER PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES secure_runs(run_id),
            profile TEXT NOT NULL,
            window_start TEXT NOT NULL,
            window_end TEXT NOT NULL CHECK (window_end > window_start),
            feature_schema INTEGER NOT NULL CHECK (feature_schema > 0),
            model_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('normal', 'anomaly', 'insufficient')),
            score REAL,
            threshold REAL NOT NULL,
            observation_count INTEGER NOT NULL CHECK (observation_count > 0),
            features_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            episode_anchor INTEGER REFERENCES ids_assessments(id),
            CHECK ((status = 'insufficient') = (score IS NULL)),
            CHECK (episode_anchor IS NULL OR status = 'anomaly'),
            UNIQUE (run_id, window_start, profile, feature_schema, model_version)
        )""",
        """CREATE INDEX main.ids_assessments_window ON ids_assessments(window_start DESC, id DESC)""",
        """CREATE INDEX main.telemetry_observations_window ON telemetry_observations(run_id, received_at_utc)""",
        """CREATE INDEX main.security_events_run_window ON security_events(run_id, fingerprint, at_utc)""",
        """CREATE VIEW main.all_monitoring_alerts AS
           SELECT * FROM monitoring_alerts
           UNION ALL
           SELECT 'ml:' || COALESCE(a.episode_anchor, a.id), 'ml', min(a.id),
                  min(a.window_start), max(a.window_end), r.uav_id,
                  'communication_anomaly', 'warning', count(*)
           FROM ids_assessments AS a
           JOIN simulation_runs AS r ON r.id = a.run_id
           WHERE a.status = 'anomaly'
           GROUP BY COALESCE(a.episode_anchor, a.id), r.uav_id""",
    ),
)
IDS_ASSESSMENT_TIME_MIGRATION = Migration(
    6,
    "ids_assessment_time",
    ("ALTER TABLE main.ids_assessments ADD COLUMN assessed_at TEXT",),
)

_WINDOW = timedelta(seconds=WINDOW_SECONDS)
# Intake accepts samples up to 30 seconds old. Wait one more second before finalizing.
_LATE_GRACE = timedelta(seconds=31)
_RECENT_WINDOWS = 6
_MAX_WINDOW_OBSERVATIONS = 4096

# Exclude operational status changes, retries and capacity events from rejection counts.
_INTAKE_REJECTIONS = (
    "tls_handshake_failed",
    "gateway_not_authorized",
    "run_not_authorized",
    "run_mismatch",
    "invalid_run_id",
    "invalid_run",
    "invalid_hello",
    "unsupported_version",
    "invalid_record",
    "invalid_sequence",
    "invalid_timestamp",
    "invalid_payload",
    "invalid_json",
    "incomplete_line",
    "oversized_line",
    "wrong_profile",
    "profile_mismatch",
    "stale_record",
    "future_record",
    "sequence_conflict",
    "missing_signing_proof",
    "replayed_timestamp",
    "signing_replay",
    "signing_stale",
    "signing_future",
    "signature_required",
    "signature_invalid",
    "wrong_link",
    "wrong_source",
    "malformed_frame",
    "unsupported_message",
    "invalid_sample",
    "signing_key_unavailable",
    "invalid_signing_clock_policy",
)
_REJECTION_PARAMETERS = ", ".join("?" for _ in _INTAKE_REJECTIONS)


def _timestamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _load_model(directory: Path, profile: str) -> "AnomalyModel | None":
    from sentinel_uav.ml.anomaly import load_anomaly_model

    return load_anomaly_model(directory, profile)


class IdsMonitor:
    """Score a bounded recent window range on a worker separate from intake."""

    def __init__(self, runtime_dir: Path, models_dir: Path | None) -> None:
        self.runtime_dir = runtime_dir
        self.models_dir = models_dir
        self._models: dict[str, AnomalyModel | None] = {}
        self._degraded: set[str] = set()

    def state(self, profile: str | None) -> str:
        if profile is None:
            return "unknown"
        if profile in self._degraded:
            return "degraded"
        return "healthy" if self._models.get(profile) is not None else "unavailable"

    def poll(self, now: datetime, is_connected: Callable[[str], bool]) -> None:
        if self.models_dir is None:
            return
        settled = now - _LATE_GRACE
        earliest = settled - (_RECENT_WINDOWS + 1) * _WINDOW
        with open_database(self.runtime_dir) as db:
            runs = db.execute(
                """SELECT r.id, r.started_at_utc, r.ended_at_utc, s.profile,
                          EXISTS (SELECT 1 FROM telemetry_observations AS o
                                  JOIN secure_observations AS receipt
                                    ON receipt.observation_id = o.id AND receipt.run_id = o.run_id
                                  WHERE o.run_id = r.id AND o.received_at_utc >= ?) AS has_recent
                   FROM secure_runs AS s JOIN simulation_runs AS r ON r.id = s.run_id
                   WHERE (r.ended_at_utc IS NULL OR r.ended_at_utc >= ?)
                   ORDER BY r.started_at_utc DESC""",
                (_timestamp(earliest), _timestamp(earliest)),
            ).fetchall()
            for run_id, started_at, ended_at, profile, has_recent in runs:
                connected = ended_at is None and is_connected(run_id)
                if not has_recent and not connected:
                    continue
                if profile not in self._models:
                    self._models[profile] = _load_model(self.models_dir, profile)
                model = self._models[profile]
                if model is None:
                    continue
                origin = datetime.fromisoformat(started_at)
                cutoff = (
                    min(settled, datetime.fromisoformat(ended_at))
                    if ended_at
                    else settled
                )
                completed = (cutoff - origin) // _WINDOW
                for index in range(max(0, completed - _RECENT_WINDOWS), completed):
                    self._assess(db, run_id, profile, origin + index * _WINDOW, model)

    def _assess(
        self,
        db: sqlite3.Connection,
        run_id: str,
        profile: str,
        start: datetime,
        model: "AnomalyModel",
    ) -> None:
        start_text, end_text = _timestamp(start), _timestamp(start + _WINDOW)
        scope = (run_id, profile, FEATURE_SCHEMA, model.version)
        if db.execute(
            """SELECT 1 FROM ids_assessments WHERE run_id = ? AND profile = ?
               AND feature_schema = ? AND model_version = ? AND window_start = ?""",
            (*scope, start_text),
        ).fetchone():
            return
        samples = db.execute(
            """SELECT o.received_at_utc, o.message_type, o.frame_length
               FROM telemetry_observations AS o
               JOIN secure_observations AS s ON s.observation_id = o.id AND s.run_id = o.run_id
               WHERE o.run_id = ? AND o.received_at_utc >= ? AND o.received_at_utc < ?
                 AND (? != 'sitl-signed' OR (o.authentication = 'verified' AND s.signing_timestamp IS NOT NULL))
               ORDER BY o.received_at_utc, o.id LIMIT ?""",
            (run_id, start_text, end_text, profile, _MAX_WINDOW_OBSERVATIONS + 1),
        ).fetchall()
        if not samples:
            # Durable observations cannot distinguish an empty monitored interval from downtime.
            return
        window = None
        if len(samples) <= _MAX_WINDOW_OBSERVATIONS:
            window = extract_window(
                profile,
                start,
                [
                    WindowObservation(datetime.fromisoformat(at), kind, length)
                    for at, kind, length in samples
                ],
            )
        score = None
        features: dict[str, float] = {}
        status = "insufficient"
        if window is not None:
            try:
                score = model.score(window)
                if not math.isfinite(score):
                    raise ValueError("Non-finite advisory score")
            except (ValueError, RuntimeError, TypeError):
                self._degraded.add(profile)
                return
            self._degraded.discard(profile)
            features = dict(zip(window.names, window.values, strict=True))
            status = "anomaly" if score > model.threshold else "normal"
        evidence = _attributed_evidence(db, run_id, start_text, end_text)
        with write_transaction(db):
            anchor = None
            if status == "anomaly":
                previous = db.execute(
                    """SELECT COALESCE(episode_anchor, id) FROM ids_assessments
                       WHERE run_id = ? AND profile = ? AND feature_schema = ? AND model_version = ?
                         AND window_end = ? AND status = 'anomaly'""",
                    (*scope, start_text),
                ).fetchone()
                if previous is not None:
                    anchor = previous[0]
            db.execute(
                """INSERT INTO ids_assessments
                       (run_id, profile, feature_schema, model_version, window_start, window_end,
                        assessed_at, status, score, threshold, observation_count, features_json, evidence_json,
                        episode_anchor)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (run_id, window_start, profile, feature_schema, model_version) DO NOTHING""",
                (
                    *scope,
                    start_text,
                    end_text,
                    _timestamp(datetime.now(UTC)),
                    status,
                    score,
                    model.threshold,
                    len(samples),
                    json.dumps(features, allow_nan=False),
                    json.dumps(evidence, allow_nan=False),
                    anchor,
                ),
            )


def _rows(cursor: sqlite3.Cursor) -> list[dict[str, object]]:
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor]


def _attributed_evidence(
    db: sqlite3.Connection, run_id: str, start: str, end: str
) -> list[dict[str, object]]:
    return _rows(
        db.execute(
            f"""SELECT e.id AS event_id, e.reason, e.at_utc FROM security_events AS e
            JOIN secure_runs AS s ON s.run_id = e.run_id AND s.fingerprint = e.fingerprint
            WHERE s.run_id = ? AND e.at_utc >= ? AND e.at_utc < ?
              AND (e.reason IN ({_REJECTION_PARAMETERS}) OR e.reason = 'gateway_connection_closed')
            ORDER BY e.at_utc, e.id LIMIT 10""",
            (run_id, start, end, *_INTAKE_REJECTIONS),
        )
    )


def list_detections(
    db: sqlite3.Connection,
    *,
    uav_id: str | None,
    run_id: str | None,
    status: str | None,
    limit: int,
    offset: int,
) -> dict[str, object]:
    """Return only assessments belonging to a scope already authorized by the caller."""
    records = _detection_rows(db, uav_id, run_id, status, limit + 1, offset)
    return {
        "rows": records[:limit],
        "next_offset": offset + limit if len(records) > limit else None,
    }


def _detection_rows(
    db: sqlite3.Connection,
    uav_id: str | None,
    run_id: str | None,
    status: str | None,
    limit: int,
    offset: int,
) -> list[dict[str, object]]:
    cursor = db.execute(
        """SELECT a.id, r.uav_id, a.run_id, a.profile, a.window_start, a.window_end, a.assessed_at,
                  a.status, a.score, a.threshold, a.model_version, a.feature_schema, a.observation_count,
                  a.features_json, a.evidence_json,
                  CASE WHEN a.status = 'anomaly' THEN 'ml:' || COALESCE(a.episode_anchor, a.id) END AS alert_id
           FROM ids_assessments AS a JOIN simulation_runs AS r ON r.id = a.run_id
           WHERE (? IS NULL OR r.uav_id = ?) AND (? IS NULL OR a.run_id = ?)
             AND (? IS NULL OR a.status = ?)
           ORDER BY a.window_start DESC, a.id DESC LIMIT ? OFFSET ?""",
        (uav_id, uav_id, run_id, run_id, status, status, limit, offset),
    )
    records = _rows(cursor)
    for row in records:
        row["feature_values"] = json.loads(str(row.pop("features_json")))
        evidence = json.loads(str(row.pop("evidence_json")))
        row["evidence"] = evidence
        row["severity"] = "warning" if row["status"] == "anomaly" else None
        row["detection_source"] = "ml"
    return records


def security_overview(
    db: sqlite3.Connection,
    *,
    uav_id: str | None,
    is_connected: Callable[[str], bool],
    include_security: bool,
    now: datetime | None = None,
) -> dict[str, object]:
    """Summarize authenticated communication and authorized security evidence."""
    scoped = (uav_id, uav_id)
    latest = db.execute(
        """SELECT s.profile FROM secure_runs AS s JOIN simulation_runs AS r ON s.run_id = r.id
           WHERE (? IS NULL OR r.uav_id = ?) ORDER BY r.started_at_utc DESC, r.id DESC LIMIT 1""",
        scoped,
    ).fetchone()
    active = [
        (gateway, profile)
        for run_id, gateway, profile in db.execute(
            """SELECT r.id, s.gateway_id, s.profile FROM secure_runs AS s
               JOIN simulation_runs AS r ON s.run_id = r.id
               JOIN gateway_registrations AS g
                 ON g.gateway_id = s.gateway_id AND g.fingerprint = s.fingerprint
                   AND g.uav_id = r.uav_id AND g.profile = s.profile
               WHERE (? IS NULL OR r.uav_id = ?) AND r.ended_at_utc IS NULL
                 AND g.revoked_at_utc IS NULL AND g.expires_at_utc > ?
                 AND NOT EXISTS (SELECT 1 FROM suspended_uavs WHERE uav_id = r.uav_id)
                 AND NOT EXISTS (SELECT 1 FROM retired_signing_generations AS retired
                                 WHERE retired.uav_id = r.uav_id AND retired.key_id = g.key_id)""",
            (*scoped, _timestamp(now or datetime.now(UTC))),
        )
        if is_connected(run_id)
    ]
    profiles = sorted({profile for _, profile in active})
    profile = (
        next(iter(profiles))
        if len(profiles) == 1
        else (latest[0] if not profiles and latest is not None else None)
    )
    accepted, verified = db.execute(
        """SELECT count(*), count(CASE WHEN s.profile = 'sitl-signed' AND o.authentication = 'verified'
                                       AND receipt.signing_timestamp IS NOT NULL THEN 1 END)
           FROM secure_observations AS receipt
           JOIN secure_runs AS s ON s.run_id = receipt.run_id
           JOIN simulation_runs AS r ON r.id = s.run_id
           JOIN telemetry_observations AS o ON o.id = receipt.observation_id AND o.run_id = r.id
           WHERE (? IS NULL OR r.uav_id = ?)""",
        scoped,
    ).fetchone()
    overview: dict[str, object] = {
        "connection": "connected"
        if active
        else ("disconnected" if latest else "unknown"),
        "profile": profile,
        "profiles": profiles,
        "authenticated_gateways": len({gateway for gateway, _ in active}),
        "accepted_messages": accepted,
        "verified_messages": verified,
        "rejected_messages": None,
        "anomalies": None,
        "open_incidents": None,
        "alert_counts": None,
        "recent_events": [],
        "recent_windows": [],
    }
    if not include_security:
        return overview

    events = """FROM security_events AS e
                LEFT JOIN secure_runs AS s ON s.run_id = e.run_id AND s.fingerprint = e.fingerprint
                LEFT JOIN simulation_runs AS r ON r.id = s.run_id
                WHERE (? IS NULL OR r.uav_id = ?)"""
    counts = dict.fromkeys(SEVERITIES, 0)
    counts.update(
        db.execute(
            """SELECT severity, count(*) FROM all_monitoring_alerts
           WHERE (? IS NULL OR uav_id = ?) GROUP BY severity""",
            scoped,
        ).fetchall()
    )
    overview.update(
        rejected_messages=db.execute(
            f"SELECT count(*) {events} AND e.reason IN ({_REJECTION_PARAMETERS})",
            (*scoped, *_INTAKE_REJECTIONS),
        ).fetchone()[0],
        anomalies=db.execute(
            """SELECT count(*) FROM all_monitoring_alerts
               WHERE source = 'ml' AND (? IS NULL OR uav_id = ?)""",
            scoped,
        ).fetchone()[0],
        open_incidents=db.execute(
            """SELECT count(*) FROM incidents WHERE status != 'resolved'
               AND (? IS NULL OR uav_id = ?)""",
            scoped,
        ).fetchone()[0],
        alert_counts=counts,
        recent_events=_rows(
            db.execute(
                f"""SELECT e.id, e.at_utc, e.reason, s.run_id, r.uav_id {events}
                ORDER BY e.id DESC LIMIT 10""",
                scoped,
            )
        ),
        recent_windows=_detection_rows(db, uav_id, None, None, 40, 0),
    )
    return overview
