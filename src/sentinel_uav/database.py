"""SQLite connections and transactional schema migrations."""

import hashlib
import json
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep

from sentinel_uav.runtime import resolve_runtime_directory

_DATABASE_NAME = "sentinel.sqlite3"
_MIGRATION_LEDGER = "schema_migrations"
_BUSY_TIMEOUT_SECONDS = 5
_MIGRATION_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS main.schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    applied_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""
_BLOCKED_MIGRATION_ACTIONS = {
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_ATTACH,
    sqlite3.SQLITE_DETACH,
    sqlite3.SQLITE_PRAGMA,
}


@dataclass(frozen=True)
class Migration:
    """A numbered schema change made from repository-owned SQL statements."""

    version: int
    name: str
    statements: tuple[str, ...]


@contextmanager
def open_database(runtime_directory: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Open and close a connection in the application runtime directory."""
    directory = resolve_runtime_directory(runtime_directory)
    database = directory / _DATABASE_NAME
    _check_database_files(database)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = sqlite3.connect(database, timeout=0, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        _enable_wal(connection)
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_SECONDS * 1000}")
        connection.execute("PRAGMA synchronous = FULL")
        yield connection
    finally:
        connection.close()


def _check_database_files(database: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        destination = database.with_name(database.name + suffix)
        try:
            info = destination.lstat()
        except FileNotFoundError:
            continue
        attributes = getattr(info, "st_file_attributes", 0)
        if (
            not stat.S_ISREG(info.st_mode)
            or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_nlink > 1
        ):
            raise ValueError(f"Expected a regular, unlinked SQLite file: {destination}")


def _enable_wal(connection: sqlite3.Connection) -> None:
    # A journal-mode change can report busy immediately during concurrent first opens.
    deadline = monotonic() + _BUSY_TIMEOUT_SECONDS
    while True:
        try:
            mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()
            break
        except sqlite3.OperationalError as error:
            # The low byte is the primary code, including for SQLITE_BUSY_RECOVERY.
            if (error.sqlite_errorcode & 0xFF) != sqlite3.SQLITE_BUSY or monotonic() >= deadline:
                raise
            sleep(0.02)
    if mode != ("wal",):
        raise RuntimeError("SQLite could not enable WAL for the runtime database")


@contextmanager
def write_transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Reserve the write lock and commit on success or roll back on error."""
    connection.execute("BEGIN IMMEDIATE")
    with connection:
        yield


def initialize_database(
    runtime_directory: Path | None = None, *, migrations: tuple[Migration, ...] = ()
) -> int:
    """Create the ledger and atomically apply ordered migrations. Return the schema version."""
    expected: list[tuple[int, str, str]] = []
    for version, migration in enumerate(migrations, start=1):
        if migration.version != version:
            raise ValueError("Migration versions must be consecutive, starting at 1")
        checksum = hashlib.sha256(json.dumps(migration.statements).encode("utf-8")).hexdigest()
        expected.append((version, migration.name, checksum))

    with open_database(runtime_directory) as connection, write_transaction(connection):
        connection.execute(_MIGRATION_LEDGER_SQL)
        applied = connection.execute(
            "SELECT version, name, checksum FROM main.schema_migrations ORDER BY version"
        ).fetchall()
        if applied != expected[: len(applied)]:
            raise ValueError("Database migration history does not match the supplied migrations")

        for migration, entry in zip(
            migrations[len(applied) :], expected[len(applied) :], strict=True
        ):
            connection.set_authorizer(_authorize_migration_sql)
            try:
                for statement in migration.statements:
                    connection.execute(statement)
            finally:
                connection.set_authorizer(None)
            connection.execute(
                "INSERT INTO main.schema_migrations (version, name, checksum) VALUES (?, ?, ?)",
                entry,
            )

    return len(expected)


def _authorize_migration_sql(
    action: int,
    first: str | None,
    second: str | None,
    _database: str | None,
    _source: str | None,
) -> int:
    if action in _BLOCKED_MIGRATION_ACTIONS:
        return sqlite3.SQLITE_DENY
    if any(name and name.casefold() == _MIGRATION_LEDGER for name in (first, second)):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK
