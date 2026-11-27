"""Local SQLite maintenance for a trusted runtime-directory owner."""

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from sentinel_uav.database import (
    _DATABASE_NAME,
    _check_database_files,
    open_database,
    write_transaction,
)
from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.store import prepare_store
from sentinel_uav.telemetry.store import _utc_string


def backup(source: Path, destination: Path) -> None:
    """Snapshot a runtime database, including committed WAL changes."""
    _copy(source, destination, recover=False)


def restore(source: Path, destination: Path) -> None:
    """Recover a trusted backup into a new runtime directory while offline."""
    _copy(source, destination, recover=True)


def _copy(source: Path, destination: Path, *, recover: bool) -> None:
    source = resolve_runtime_directory(source)
    destination = resolve_runtime_directory(destination)
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")
    database = source / _DATABASE_NAME
    _check_database_files(database)
    if not database.is_file():
        raise FileNotFoundError(database)

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary)
        with (
            closing(
                sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
            ) as original,
            open_database(staged) as copy,
        ):
            deadline = monotonic() + 5

            def check_busy(status: int, _remaining: int, _total: int) -> None:
                if (
                    status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                    and monotonic() >= deadline
                ):
                    raise TimeoutError("SQLite snapshot was busy")

            original.backup(copy, pages=128, progress=check_busy, sleep=0.05)
            _check_integrity(copy)
        if recover:
            prepare_store(staged)
            with open_database(staged) as copy, write_transaction(copy):
                _reset_access(copy)
                _check_integrity(copy)

        destination.mkdir(mode=0o700)
        try:
            (staged / _DATABASE_NAME).rename(destination / _DATABASE_NAME)
        except OSError:
            destination.rmdir()
            raise


def _check_integrity(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign key check failed")
    if not db.execute("SELECT 1 FROM schema_migrations LIMIT 1").fetchone():
        raise ValueError("Expected a migrated Sentinel database")


def _reset_access(db: sqlite3.Connection) -> None:
    at = _utc_string(datetime.now(UTC))
    db.execute("DELETE FROM app_sessions")
    db.execute("DELETE FROM uav_assignments")
    db.execute(
        "UPDATE simulation_runs SET ended_at_utc = ? WHERE ended_at_utc IS NULL", (at,)
    )
    db.execute(
        """INSERT OR IGNORE INTO retired_gateway_certificates
           SELECT fingerprint, ? FROM gateway_registrations""",
        (at,),
    )
    db.execute(
        """INSERT OR IGNORE INTO retired_signing_generations
           SELECT uav_id, key_id, ? FROM gateway_registrations WHERE key_id IS NOT NULL""",
        (at,),
    )
    db.execute(
        "UPDATE gateway_registrations SET revoked_at_utc = ? WHERE revoked_at_utc IS NULL",
        (at,),
    )
    db.execute(
        "INSERT INTO identity_audit (at_utc, action, allowed) VALUES (?, 'restore', 1)",
        (at,),
    )


def prune_telemetry(runtime_directory: Path, before: datetime) -> int:
    """Remove observations from closed runs strictly before the UTC cutoff."""
    cutoff = _utc_string(before)
    directory = resolve_runtime_directory(runtime_directory)
    if not (directory / _DATABASE_NAME).is_file():
        raise FileNotFoundError(directory / _DATABASE_NAME)
    with open_database(directory) as db, write_transaction(db):
        db.execute(
            """CREATE TEMP TABLE expired_observations AS
               SELECT o.id FROM telemetry_observations AS o JOIN simulation_runs AS r
               ON r.id = o.run_id WHERE r.ended_at_utc IS NOT NULL AND o.received_at_utc < ?""",
            (cutoff,),
        )
        db.execute(
            """DELETE FROM secure_observations
               WHERE observation_id IN (SELECT id FROM expired_observations)"""
        )
        return db.execute(
            "DELETE FROM telemetry_observations WHERE id IN (SELECT id FROM expired_observations)"
        ).rowcount


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "restore"):
        command = commands.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("destination", type=Path)
    prune = commands.add_parser("prune-telemetry")
    prune.add_argument("runtime_directory", type=Path)
    prune.add_argument("--before", required=True, type=datetime.fromisoformat)
    args = parser.parse_args()
    try:
        if args.command == "backup":
            backup(args.source, args.destination)
        elif args.command == "restore":
            restore(args.source, args.destination)
        else:
            print(
                f"Removed {prune_telemetry(args.runtime_directory, args.before)} observations"
            )
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
