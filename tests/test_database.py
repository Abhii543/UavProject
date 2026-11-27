import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from sentinel_uav.database import (
    Migration,
    initialize_database,
    open_database,
    write_transaction,
)

pytestmark = pytest.mark.foundation

FIRST_MIGRATION = Migration(1, "create_samples", ("CREATE TABLE samples (value INTEGER)",))


def test_fresh_project_initializes_the_migration_ledger(tmp_path: Path) -> None:
    assert initialize_database(tmp_path) == 0

    with open_database(tmp_path) as connection:
        assert connection.execute("SELECT version FROM schema_migrations").fetchall() == []


def test_repeated_initialization_preserves_existing_data(tmp_path: Path) -> None:
    assert initialize_database(tmp_path, migrations=(FIRST_MIGRATION,)) == 1
    with open_database(tmp_path) as connection, write_transaction(connection):
        connection.execute("INSERT INTO samples VALUES (?)", (14,))

    assert initialize_database(tmp_path, migrations=(FIRST_MIGRATION,)) == 1

    with open_database(tmp_path) as connection:
        assert connection.execute("SELECT value FROM samples").fetchall() == [(14,)]
        assert connection.execute("SELECT version FROM schema_migrations").fetchall() == [(1,)]


def test_failing_migration_rolls_back_ddl_dml_and_ledger(tmp_path: Path) -> None:
    initialize_database(tmp_path, migrations=(FIRST_MIGRATION,))
    failing_migration = Migration(
        2,
        "broken",
        (
            "CREATE TABLE partial (value INTEGER)",
            "INSERT INTO samples VALUES (50)",
            "INSERT INTO missing_table VALUES (1)",
        ),
    )

    with pytest.raises(sqlite3.OperationalError, match="missing_table"):
        initialize_database(tmp_path, migrations=(FIRST_MIGRATION, failing_migration))

    with open_database(tmp_path) as connection:
        assert connection.execute("SELECT value FROM samples").fetchall() == []
        assert connection.execute("SELECT version FROM schema_migrations").fetchall() == [(1,)]
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name = 'partial'"
        ).fetchone() is None

    fixed_migration = Migration(2, "create_extra", ("CREATE TABLE extra (id INTEGER)",))
    assert initialize_database(tmp_path, migrations=(FIRST_MIGRATION, fixed_migration)) == 2


def test_migration_cannot_commit_its_own_transaction(tmp_path: Path) -> None:
    migration = Migration(
        1, "unsafe", ("CREATE TABLE partial (value INTEGER)", "COMMIT")
    )

    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        initialize_database(tmp_path, migrations=(migration,))

    with open_database(tmp_path) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('partial', 'schema_migrations')"
        ).fetchall() == []


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM schema_migrations",
        "CREATE TEMP TABLE schema_migrations (version INTEGER, name TEXT, checksum TEXT)",
    ],
)
def test_migration_cannot_modify_or_shadow_the_ledger(tmp_path: Path, statement: str) -> None:
    initialize_database(tmp_path, migrations=(FIRST_MIGRATION,))
    migration = Migration(2, "ledger_collision", (statement,))

    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        initialize_database(tmp_path, migrations=(FIRST_MIGRATION, migration))

    assert initialize_database(tmp_path, migrations=(FIRST_MIGRATION,)) == 1


def test_concurrent_first_initialization_preserves_one_ledger_entry(tmp_path: Path) -> None:
    with ThreadPoolExecutor(max_workers=4) as pool:
        for index in range(8):
            directory = tmp_path / str(index)
            start = Barrier(4)

            def initialize() -> int:
                start.wait(timeout=10)
                return initialize_database(directory, migrations=(FIRST_MIGRATION,))

            futures = [pool.submit(initialize) for _ in range(4)]
            assert [future.result() for future in futures] == [1, 1, 1, 1]
            with open_database(directory) as connection:
                assert connection.execute("SELECT version FROM schema_migrations").fetchall() == [
                    (1,)
                ]


def test_missing_or_altered_migration_history_is_rejected(tmp_path: Path) -> None:
    initialize_database(tmp_path, migrations=(FIRST_MIGRATION,))
    edited = Migration(1, "create_samples", ("CREATE TABLE samples (value TEXT)",))

    for migrations in ((), (edited,)):
        with pytest.raises(ValueError, match="history"):
            initialize_database(tmp_path, migrations=migrations)


def test_migration_list_cannot_skip_a_version(tmp_path: Path) -> None:
    migration = Migration(2, "out_of_order", ("CREATE TABLE extra (value INTEGER)",))

    with pytest.raises(ValueError, match="consecutive"):
        initialize_database(tmp_path, migrations=(migration,))

    assert list(tmp_path.iterdir()) == []


def test_connections_enforce_foreign_keys_and_enable_wal(tmp_path: Path) -> None:
    with open_database(tmp_path) as connection:
        connection.execute("CREATE TABLE parents (id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE children (parent_id INTEGER REFERENCES parents(id))")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("INSERT INTO children VALUES (99)")

        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA synchronous").fetchone() == (2,)
        assert connection.execute("PRAGMA busy_timeout").fetchone() == (5000,)

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def test_write_transaction_rolls_back_application_errors(tmp_path: Path) -> None:
    with open_database(tmp_path) as connection:
        connection.execute("CREATE TABLE samples (value INTEGER)")
        with pytest.raises(RuntimeError, match="stop"):
            with write_transaction(connection):
                connection.execute("INSERT INTO samples VALUES (1)")
                raise RuntimeError("stop")

        assert connection.execute("SELECT value FROM samples").fetchall() == []


def test_database_never_opens_in_onedrive(tmp_path: Path) -> None:
    synced = tmp_path / "OneDrive"

    with pytest.raises(ValueError, match="OneDrive"):
        initialize_database(synced / "would-be-runtime")

    assert not synced.exists()
