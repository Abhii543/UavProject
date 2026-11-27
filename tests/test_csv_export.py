import csv
import io
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from sentinel_uav import identity as identity_module
from sentinel_uav.database import open_database
from sentinel_uav.identity import open_identity
from sentinel_uav.telemetry.store import _utc_string

PASSWORD = "academic-fixture-password"


def test_authorized_telemetry_csv_export_has_no_1000_record_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_identity(tmp_path) as identity:
        identity.bootstrap("admin", PASSWORD)
        token = identity.login("admin", PASSWORD)
        identity.register_uav(token, "copter")
        run_id = str(uuid4())
        started = datetime(2026, 1, 1, tzinfo=UTC)
        identity.db.execute(
            "INSERT INTO simulation_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, "copter", "synthetic", 1, 1, _utc_string(started), None),
        )
        identity.db.executemany(
            """INSERT INTO telemetry_observations
               (run_id, message_type, received_at_utc, system_id, component_id, mavlink_version, frame_length, armed, mode_code)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id,
                    "HEARTBEAT",
                    _utc_string(started + timedelta(microseconds=index)),
                    1,
                    1,
                    2,
                    21,
                    index % 2,
                    index,
                )
                for index in range(1001)
            ],
        )
        identity.db.commit()

        serialize = identity_module._csv

        def serialize_while_writer_is_available(cursor: sqlite3.Cursor) -> str:
            with open_database(tmp_path) as writer:
                writer.execute("PRAGMA busy_timeout = 0")
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("ROLLBACK")
            return serialize(cursor)

        monkeypatch.setattr(identity_module, "_csv", serialize_while_writer_is_available)
        complete = list(csv.DictReader(io.StringIO(identity.export_telemetry(token, "copter"))))
        assert len(complete) == 1001
        assert {int(row["mode_code"]) for row in complete} == set(range(1001))
        assert all(row["run_id"] == run_id for row in complete)

        explicit = list(csv.DictReader(io.StringIO(identity.export_telemetry(token, "copter", limit=1001))))
        assert len(explicit) == 1001
        paged = list(csv.DictReader(io.StringIO(identity.export_telemetry(token, "copter", limit=500, offset=500))))
        assert len(paged) == 500
        through_id = int(complete[1]["id"])
        assert identity.observations(token, "copter", through_id=through_id)[0]["id"] == through_id
        fenced = list(csv.DictReader(io.StringIO(
            identity.export_telemetry(token, "copter", run_id=run_id, through_id=through_id)
        )))
        assert fenced == complete[1:]

        count = identity.db.execute("SELECT COUNT(*) FROM telemetry_observations").fetchone()
        assert count[0] == 1001
