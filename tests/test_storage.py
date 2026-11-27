import csv
import io
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from sentinel_uav.database import initialize_database, open_database
from sentinel_uav.identity import open_identity
from sentinel_uav.secure.model import Registration
from sentinel_uav.secure.store import open_secure_store
from sentinel_uav.storage import backup, prune_telemetry, restore
from sentinel_uav.telemetry.store import MIGRATIONS

pytestmark = pytest.mark.storage
PASSWORD = "academic-fixture-password"
STAMP = "2025-01-01T00:00:00.000000Z"


def _observation(db: sqlite3.Connection, run: str, message: str) -> int | None:
    return db.execute(
        """INSERT INTO telemetry_observations
           (run_id, message_type, received_at_utc, system_id, component_id,
            mavlink_version, frame_length) VALUES (?, ?, ?, 1, 1, 2, 12)""",
        (run, message, STAMP),
    ).lastrowid


def _run(db: sqlite3.Connection, run: str, uav: str) -> None:
    db.execute(
        "INSERT INTO simulation_runs VALUES (?, ?, 'synthetic', 1, 1, ?, NULL)",
        (run, uav, STAMP),
    )


def test_history_and_research_export_permissions(tmp_path: Path) -> None:
    run = str(uuid4())
    with open_identity(tmp_path) as identity, open_secure_store(tmp_path) as gateways:
        identity.bootstrap("admin", PASSWORD)
        admin = identity.login("admin", PASSWORD)
        identity.register_uav(admin, "one")
        identity.register_uav(admin, "two")
        tokens = {}
        for role in ("viewer", "operator"):
            identity.register_user(admin, role, PASSWORD, role)
            identity.assign_uav(admin, "one", role)
            tokens[role] = identity.login(role, PASSWORD)
        viewer, operator = tokens["viewer"], tokens["operator"]
        fingerprint = "a" * 64
        now = datetime.now(UTC)
        gateways.register(
            Registration(
                "gw",
                "one",
                fingerprint,
                "synthetic",
                now + timedelta(hours=1),
                1,
                1,
                0,
                None,
            )
        )
        assert gateways.hello(fingerprint, run, now).status == "ready"
        gateways.event("fixture", fingerprint, run)
        gateways.event("fixture", "b" * 64, run)
        other_run = str(uuid4())
        _run(identity.db, other_run, "two")
        _observation(identity.db, run, "HEARTBEAT")
        _observation(identity.db, run, "=1+1")
        _observation(identity.db, other_run, "HEARTBEAT")
        identity.suspend_uav(admin, "one")

        assert (
            identity.observations(viewer, "one", limit=1, offset=1)[0]["message_type"]
            == "HEARTBEAT"
        )
        assert identity.observations(viewer, "one", run_id=other_run) == []
        assert (
            len(identity.observations(operator, "one", message_type="HEARTBEAT")) == 1
        )
        assert identity.devices(viewer, "one")[0]["gateway_id"] == "gw"
        assert identity.users(admin)[0] == {
            "username": "admin",
            "role": "administrator",
        }
        assert (
            len(identity.security_events(operator, uav_id="one", reason="fixture")) == 1
        )
        assert (
            len(identity.security_events(admin, reason="fixture", limit=1, offset=1))
            == 1
        )
        assert {
            row["actor"] for row in identity.audit_history(viewer, action="login")
        } == {"viewer"}
        assert (
            len(identity.audit_history(admin, action="login", limit=1, offset=2)) == 1
        )

        for denied in (
            lambda: identity.devices(viewer, "two"),
            lambda: identity.users(operator),
            lambda: identity.security_events(viewer, uav_id="one"),
            lambda: identity.security_events(operator),
            lambda: identity.security_events(operator, uav_id="two"),
            lambda: identity.export_telemetry(operator, "one"),
            lambda: identity.export_security(viewer),
        ):
            with pytest.raises(PermissionError):
                denied()
        with pytest.raises(ValueError, match="Limit"):
            identity.observations(admin, "one", limit=1001)
        with pytest.raises(ValueError, match="Offset"):
            identity.audit_history(admin, offset=-1)

        rows = list(
            csv.DictReader(io.StringIO(identity.export_telemetry(admin, "one")))
        )
        assert [row["message_type"] for row in rows] == ["'=1+1", "HEARTBEAT"]
        assert rows[0]["run_id"] == run and rows[0]["source"] == "synthetic"
        assert rows[0]["lat_deg"] == "" and rows[0]["authentication"] == "unverified"
        events = list(
            csv.DictReader(
                io.StringIO(identity.export_security(admin, reason="fixture"))
            )
        )
        assert len(events) == 2 and "fingerprint" not in events[0]
        identity.logout(admin)
        with pytest.raises(PermissionError):
            identity.export_security(admin)


def test_backup_restore_and_retention_preserve_replay_state(tmp_path: Path) -> None:
    source, snapshot, recovered = (
        tmp_path / name for name in ("source", "backup", "restored")
    )
    initialize_database(source, migrations=MIGRATIONS[:2])
    with open_database(source) as db:
        db.execute("INSERT INTO uavs VALUES ('uav', 'Existing UAV')")
    run = str(uuid4())
    now = datetime.now(UTC)
    fingerprint = "a" * 64
    with open_identity(source) as identity, open_secure_store(source) as gateways:
        identity.bootstrap("admin", PASSWORD)
        token = identity.login("admin", PASSWORD)
        identity.register_user(token, "viewer", PASSWORD, "viewer")
        identity.assign_uav(token, "uav", "viewer")
        gateways.register(
            Registration(
                "gw",
                "uav",
                fingerprint,
                "sitl-signed",
                now + timedelta(hours=1),
                1,
                1,
                1,
                "old",
            )
        )
        assert gateways.hello(fingerprint, run, now).status == "ready"
        db = identity.db
        observation = _observation(db, run, "HEARTBEAT")
        db.execute(
            "INSERT INTO secure_observations VALUES (?, 1, ?, 42)", (run, observation)
        )
        db.execute(
            "INSERT INTO signing_replay_floors VALUES ('uav', 'old', 1, 1, 1, 42)"
        )
        db.execute("UPDATE secure_runs SET last_sequence = 1, last_digest = 'fixture'")
        backup(source, snapshot)
        with pytest.raises(FileExistsError):
            backup(source, snapshot)

    restore(snapshot, recovered)
    with open_identity(recovered) as identity, open_secure_store(recovered) as gateways:
        with pytest.raises(PermissionError):
            identity.observations(token, "uav")
        token = identity.login("admin", PASSWORD)
        assert identity.observations(token, "uav")[0]["signing_timestamp"] == 42
        with pytest.raises(PermissionError):
            identity.observations(identity.login("viewer", PASSWORD), "uav")
        assert gateways.hello(fingerprint, run, now).status == "rejected"
        assert identity.audit_history(token, action="restore")
        assert (
            identity.db.execute(
                "SELECT key_id FROM retired_signing_generations"
            ).fetchone()[0]
            == "old"
        )
        active_run = str(uuid4())
        _run(identity.db, active_run, "uav")
        _observation(identity.db, active_run, "HEARTBEAT")
        assert prune_telemetry(recovered, datetime.fromisoformat(STAMP)) == 0
        assert prune_telemetry(recovered, now) == 1
        assert len(identity.observations(token, "uav")) == 1
        assert (
            identity.db.execute(
                "SELECT signing_timestamp FROM signing_replay_floors"
            ).fetchone()[0]
            == 42
        )
        assert (
            identity.db.execute("SELECT last_sequence FROM secure_runs").fetchone()[0]
            == 1
        )
        assert identity.db.execute("PRAGMA foreign_key_check").fetchall() == []
    with open_database(source) as db:
        assert db.execute("SELECT ended_at_utc FROM simulation_runs").fetchone() == (
            None,
        )
        assert db.execute("SELECT count(*) FROM telemetry_observations").fetchone() == (
            1,
        )


def test_restore_rejects_inconsistent_backup_without_publishing(tmp_path: Path) -> None:
    source, destination = tmp_path / "source", tmp_path / "restore"
    initialize_database(source, migrations=MIGRATIONS)
    with open_database(source) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        _run(db, str(uuid4()), "missing")
    with pytest.raises(ValueError, match="foreign key"):
        restore(source, destination)
    assert not destination.exists()
