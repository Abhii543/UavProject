import json
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from sentinel_uav.database import initialize_database, open_database
from sentinel_uav.telemetry.model import Observation, Transition
from sentinel_uav.telemetry.store import open_store

pytestmark = pytest.mark.simulator

START = datetime(2026, 11, 27, 12, tzinfo=UTC)
POSITION = Observation(
    message_type="GLOBAL_POSITION_INT",
    received_at=START,
    system_id=1,
    component_id=1,
    mavlink_version=2,
    frame_length=40,
    lat_deg=0,
    groundspeed_m_s=0,
)


def test_fresh_store_keeps_persistent_phase_two_tables(tmp_path: Path) -> None:
    with open_store(tmp_path) as store:
        assert store.history("missing", 5) is None

    with open_database(tmp_path) as connection:
        tables = connection.execute(
            "SELECT name FROM main.sqlite_schema WHERE type = 'table'"
        ).fetchall()
        assert {name for (name,) in tables} >= {
            "uavs",
            "simulation_runs",
            "telemetry_observations",
            "connection_transitions",
            "schema_migrations",
        }
        assert connection.execute(
            "SELECT version FROM schema_migrations"
        ).fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_upgrade_preserves_phase_one_database_and_existing_rows(tmp_path: Path) -> None:
    assert initialize_database(tmp_path) == 0
    with open_database(tmp_path) as connection:
        connection.execute("CREATE TABLE existing_note (note TEXT)")
        connection.execute("INSERT INTO existing_note VALUES ('preserve me')")

    with open_store(tmp_path):
        pass
    with open_store(tmp_path):
        pass

    with open_database(tmp_path) as connection:
        assert connection.execute("SELECT * FROM existing_note").fetchall() == [
            ("preserve me",)
        ]
        assert connection.execute(
            "SELECT version FROM schema_migrations"
        ).fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,)]


def test_history_keeps_provenance_and_distinguishes_zero_from_null(
    tmp_path: Path,
) -> None:
    local_time = START.astimezone(timezone(timedelta(hours=5, minutes=30)))
    with open_store(tmp_path) as store:
        live = store.start_run("copter", "sitl", 1, 1, local_time)
        synthetic = store.start_run("copter", "synthetic", 1, 1, START)
        store.append(live, (POSITION,))

        live_history = store.history(live, 10)
        synthetic_history = store.history(synthetic, 10)

    assert live_history is not None
    assert live_history["run"]["source"] == "sitl"
    assert live_history["run"]["started_at_utc"] == "2026-11-27T12:00:00.000000Z"
    position = live_history["observations"][0]
    assert position["received_at_utc"] == "2026-11-27T12:00:00.000000Z"
    assert position["authentication"] == "unverified"
    assert position["lat_deg"] == 0
    assert position["groundspeed_m_s"] == 0
    assert position["battery_voltage_v"] is None
    assert synthetic_history is not None
    assert synthetic_history["run"]["source"] == "synthetic"
    assert synthetic_history["observations"] == []


def test_invalid_observation_rolls_back_batch_and_transition(tmp_path: Path) -> None:
    with open_store(tmp_path) as store:
        run_id = store.start_run("copter", "synthetic", 1, 1, START)
        with pytest.raises(sqlite3.IntegrityError):
            store.append(
                run_id,
                (POSITION, replace(POSITION, mavlink_version=3)),
                Transition(
                    at=START, previous="waiting", state="active", reason="heartbeat"
                ),
            )

        history = store.history(run_id, 5)

    assert history is not None
    assert history["observations"] == []
    assert [transition["state"] for transition in history["transitions"]] == ["waiting"]


def test_committed_history_is_available_in_a_second_process(tmp_path: Path) -> None:
    with open_store(tmp_path) as store:
        run_id = store.start_run("copter", "synthetic", 1, 1, START)
        store.append(run_id, (POSITION, replace(POSITION, lat_deg=2)))
        store.stop(
            run_id,
            Transition(at=START, previous="waiting", state="stopped", reason="stop"),
        )

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import json, sys\n"
            "from sentinel_uav.telemetry.store import open_store\n"
            "with open_store(Path(sys.argv[1])) as store:\n"
            "    print(json.dumps(store.history(sys.argv[2], 1)))",
            str(tmp_path),
            run_id,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    history = json.loads(result.stdout)
    assert history["run"]["ended_at_utc"] == "2026-11-27T12:00:00.000000Z"
    assert [row["lat_deg"] for row in history["observations"]] == [2]
    assert [transition["state"] for transition in history["transitions"]] == ["stopped"]


def test_history_does_not_allow_unbounded_sql_limit(tmp_path: Path) -> None:
    with open_store(tmp_path) as store:
        run_id = store.start_run("copter", "synthetic", 1, 1, START)
        with pytest.raises(ValueError, match="limit"):
            store.history(run_id, -1)


def test_closed_run_cannot_receive_rows(tmp_path: Path) -> None:
    with open_store(tmp_path) as store:
        run_id = store.start_run("copter", "synthetic", 1, 1, START)
        store.stop(
            run_id,
            Transition(at=START, previous="waiting", state="stopped", reason="stop"),
        )
        with pytest.raises(ValueError, match="closed"):
            store.append(run_id, (POSITION,))
        history = store.history(run_id, 5)

    assert history is not None
    assert history["observations"] == []
