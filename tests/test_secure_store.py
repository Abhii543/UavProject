import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from sentinel_uav.database import initialize_database, open_database
from sentinel_uav.secure.model import Record, Registration, Reject, Verified
from sentinel_uav.secure.store import open_secure_store, prepare_store
from sentinel_uav.telemetry.model import Observation
from sentinel_uav.telemetry.store import MIGRATIONS

pytestmark = pytest.mark.transport
NOW = datetime(2026, 11, 27, 12, tzinfo=UTC)
REG = Registration(
    gateway_id="gateway",
    uav_id="uav",
    fingerprint="a" * 64,
    profile="sitl-signed",
    expires_at=NOW + timedelta(days=1),
    system_id=1,
    component_id=1,
    link_id=1,
    key_id="key-one",
)
DIGEST = "d" * 64


def _validate(
    record: Record, registration: Registration, floor: int | None, now: datetime
) -> Verified:
    del now
    if floor is not None and record.sequence <= floor:
        raise Reject("replayed_timestamp")
    return Verified(
        Observation(
            message_type="HEARTBEAT",
            received_at=record.observed_at,
            system_id=registration.system_id,
            component_id=registration.component_id,
            mavlink_version=2,
            frame_length=34,
        ),
        record.sequence,
    )


@pytest.fixture
def run(tmp_path: Path) -> Record:
    prepare_store(tmp_path)
    record = Record(str(uuid4()), 1, NOW, frame=b"simulator fixture")
    with open_secure_store(tmp_path) as store:
        store.register(REG)
        assert store.hello(REG.fingerprint, record.run_id, NOW).status == "ready"
    return record


def test_upgrade_preserves_a_real_v1_observation(tmp_path: Path) -> None:
    assert initialize_database(tmp_path, migrations=MIGRATIONS[:1]) == 1
    with open_database(tmp_path) as conn:
        conn.execute("INSERT INTO uavs VALUES (?, ?)", ("existing", "Existing UAV"))
        conn.execute(
            """INSERT INTO simulation_runs (
                id, uav_id, source, system_id, component_id, started_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            ("old", "existing", "sitl", 1, 1, NOW.isoformat()),
        )
        conn.execute(
            """INSERT INTO telemetry_observations (
                run_id, message_type, received_at_utc, system_id, component_id,
                mavlink_version, frame_length, lat_deg
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ("old", "GLOBAL_POSITION_INT", NOW.isoformat(), 1, 1, 2, 40, 0.0),
        )
        previous = conn.execute("SELECT checksum FROM schema_migrations").fetchone()

    prepare_store(tmp_path)
    prepare_store(tmp_path)
    with open_database(tmp_path) as conn:
        assert conn.execute("SELECT version FROM schema_migrations").fetchall() == [
            (1,),
            (2,),
            (3,),
            (4,),
            (5,),
            (6,),
        ]
        assert (
            conn.execute(
                "SELECT checksum FROM schema_migrations WHERE version = 1"
            ).fetchone()
            == previous
        )
        assert conn.execute(
            """SELECT t.run_id, t.lat_deg, t.authentication, s.gateway_sequence
               FROM telemetry_observations t
               LEFT JOIN secure_observations s ON s.observation_id = t.id"""
        ).fetchall() == [("old", 0.0, "unverified", None)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_latest_retry_is_exact_and_fresh_and_never_revalidates(
    tmp_path: Path, run: Record
) -> None:
    def unexpected(*args: object) -> Verified:
        raise AssertionError("A retry should use only a matching authorized receipt")

    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "committed"
        )

    with open_secure_store(tmp_path) as store:
        assert store.hello(REG.fingerprint, run.run_id, NOW).status == "ready"
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, unexpected).status
            == "duplicate"
        )
        assert (
            store.accept(REG.fingerprint, run, "e" * 64, NOW, unexpected).status
            == "rejected"
        )
        assert (
            store.accept(
                REG.fingerprint, run, DIGEST, NOW + timedelta(seconds=31), unexpected
            ).status
            == "rejected"
        )
        assert (
            store.accept(
                REG.fingerprint,
                replace(run, observed_at=NOW + timedelta(seconds=6)),
                DIGEST,
                NOW,
                unexpected,
            ).status
            == "rejected"
        )
    with open_database(tmp_path) as conn:
        assert conn.execute(
            """SELECT s.gateway_sequence, t.authentication, s.signing_timestamp
               FROM telemetry_observations t
               JOIN secure_observations s ON s.observation_id = t.id"""
        ).fetchall() == [(1, "verified", 1)]


def test_clock_is_sampled_after_acquiring_write_transaction(
    tmp_path: Path, run: Record
) -> None:
    clock_calls = 0

    def locked_time() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        with closing(
            sqlite3.connect(tmp_path / "sentinel.sqlite3", timeout=0)
        ) as competitor:
            with pytest.raises(sqlite3.OperationalError, match="database is locked"):
                competitor.execute("BEGIN IMMEDIATE")
        return NOW

    with open_secure_store(tmp_path) as store:
        assert store.hello(REG.fingerprint, run.run_id, locked_time).status == "ready"
        assert (
            store.accept(REG.fingerprint, run, DIGEST, locked_time, _validate).status
            == "committed"
        )

    assert clock_calls == 2


def test_expired_and_revoked_credentials_cannot_read_receipt(
    tmp_path: Path, run: Record
) -> None:
    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "committed"
        )
        at_expiry = replace(run, observed_at=REG.expires_at)
        assert (
            store.accept(
                REG.fingerprint, at_expiry, DIGEST, REG.expires_at, _validate
            ).status
            == "rejected"
        )
        store.revoke(REG.gateway_id)
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "rejected"
        )
        assert store.hello(REG.fingerprint, run.run_id, NOW).status == "rejected"
        with pytest.raises(ValueError):
            store.replace_registration(REG)


def test_concurrent_retry_creates_exactly_one_telemetry_row(
    tmp_path: Path, run: Record
) -> None:
    def issue() -> str:
        with open_secure_store(tmp_path) as store:
            return store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = [workers.submit(issue), workers.submit(issue)]
        assert sorted(job.result(timeout=10) for job in outcomes) == [
            "committed",
            "duplicate",
        ]
    with open_database(tmp_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM telemetry_observations"
        ).fetchone() == (1,)


def test_failed_receipt_write_rolls_back_observation_and_floor(
    tmp_path: Path, run: Record
) -> None:
    with open_database(tmp_path) as conn:
        conn.execute(
            """CREATE TRIGGER fail_receipt BEFORE UPDATE OF last_sequence ON secure_runs
               BEGIN SELECT RAISE(ABORT, 'fixture receipt failure'); END"""
        )
    with open_secure_store(tmp_path) as store, pytest.raises(sqlite3.IntegrityError):
        store.accept(REG.fingerprint, run, DIGEST, NOW, _validate)
    with open_database(tmp_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM telemetry_observations"
        ).fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM secure_observations").fetchone() == (
            0,
        )
        assert conn.execute(
            "SELECT COUNT(*) FROM signing_replay_floors"
        ).fetchone() == (0,)
        assert conn.execute("SELECT last_sequence FROM secure_runs").fetchone() == (
            None,
        )
        conn.execute("DROP TRIGGER fail_receipt")
    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "committed"
        )


def test_replay_floor_outlives_run_and_certificate_replacement(
    tmp_path: Path, run: Record
) -> None:
    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "committed"
        )
        new_cert = replace(REG, fingerprint="b" * 64)
        store.replace_registration(new_cert)

    with open_secure_store(tmp_path) as store:
        next_run = replace(run, run_id=str(uuid4()))
        assert store.hello(new_cert.fingerprint, run.run_id, NOW).status == "rejected"
        assert store.hello(new_cert.fingerprint, next_run.run_id, NOW).status == "ready"
        assert (
            store.accept(new_cert.fingerprint, next_run, DIGEST, NOW, _validate).status
            == "rejected"
        )
        assert (
            store.accept(
                new_cert.fingerprint,
                replace(next_run, sequence=2),
                "e" * 64,
                NOW,
                _validate,
            ).status
            == "committed"
        )
        with pytest.raises(ValueError):
            store.replace_registration(REG)


def test_rejected_verification_leaves_sequence_available_to_valid_data(
    tmp_path: Path, run: Record
) -> None:
    def invalid(*args: object) -> Verified:
        raise Reject("invalid_signature")

    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, invalid).status
            == "rejected"
        )

    with open_database(tmp_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM telemetry_observations"
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT COUNT(*) FROM signing_replay_floors"
        ).fetchone() == (0,)
        assert conn.execute("SELECT last_sequence FROM secure_runs").fetchone() == (
            None,
        )

    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "committed"
        )


def test_new_signing_generation_preserves_and_retires_old_floor(
    tmp_path: Path, run: Record
) -> None:
    with open_secure_store(tmp_path) as store:
        assert (
            store.accept(REG.fingerprint, run, DIGEST, NOW, _validate).status
            == "committed"
        )
        replacement = replace(REG, key_id="key-two")
        store.replace_registration(replacement)
        next_run = replace(run, run_id=str(uuid4()))
        assert store.hello(REG.fingerprint, next_run.run_id, NOW).status == "ready"
        assert (
            store.accept(REG.fingerprint, next_run, DIGEST, NOW, _validate).status
            == "committed"
        )
        with pytest.raises(ValueError, match="retired signing generation"):
            store.replace_registration(REG)

    with open_database(tmp_path) as conn:
        assert conn.execute(
            "SELECT key_id, signing_timestamp FROM signing_replay_floors ORDER BY key_id"
        ).fetchall() == [("key-one", 1), ("key-two", 1)]
