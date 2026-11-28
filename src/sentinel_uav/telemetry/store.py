"""SQLite records for local simulation runs and telemetry history."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sentinel_uav.database import (
    Migration,
    initialize_database,
    open_database,
    write_transaction,
)
from sentinel_uav.ids import IDS_ASSESSMENT_TIME_MIGRATION, IDS_MIGRATION
from sentinel_uav.monitoring import MONITORING_MIGRATION
from sentinel_uav.telemetry.model import Observation, Source, Transition

MAX_HISTORY_LIMIT = 1000
CHART_FIELDS = {
    "HEARTBEAT": "armed",
    "GLOBAL_POSITION_INT": "altitude_home_m",
    "SYS_STATUS": "battery_remaining_pct",
    "BATTERY_STATUS": "battery_remaining_pct",
}


def chart_series(
    rows: Iterator[sqlite3.Row], start: datetime, end: datetime
) -> dict[str, list[dict[str, object]]]:
    """Keep actual endpoints and extrema in at most 240 buckets per metric."""
    series: dict[str, list[dict[str, object]]] = {
        field: [] for field in CHART_FIELDS.values()
    }
    buckets: dict[tuple[str, int], list[tuple[float, int, str, int]]] = {}
    previous: dict[str, tuple[datetime, int]] = {}
    width = max((end - start).total_seconds() / 240, 0.001)
    for row in rows:
        field = CHART_FIELDS[row["message_type"]]
        timestamp = row["received_at_utc"]
        at = datetime.fromisoformat(timestamp)
        value = row[field]
        last, segment = previous.get(field, (at, 0))
        if value is None or (at - last).total_seconds() > 5:
            segment += 1
        previous[field] = at, segment
        if value is None:
            continue
        point = (value, row["id"], timestamp, segment)
        bucket = min(239, int((at - start).total_seconds() / width))
        points = buckets.setdefault((field, bucket), [point] * 4)
        points[1] = min(points[1], point)
        points[2] = max(points[2], point)
        points[3] = point
    for (field, _), points in buckets.items():
        series[field].extend(
            {"id": row_id, "received_at_utc": at, "value": value, "segment": segment}
            for value, row_id, at, segment in sorted(
                set(points), key=lambda point: (point[2], point[1])
            )
        )
    return series


# Application migrations are registered in order. Existing statements are immutable.
MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "simulation_telemetry",
        (
            """CREATE TABLE main.uavs (
                id TEXT PRIMARY KEY NOT NULL CHECK (length(trim(id)) > 0),
                display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0)
            )""",
            """CREATE TABLE main.simulation_runs (
                id TEXT PRIMARY KEY NOT NULL,
                uav_id TEXT NOT NULL REFERENCES uavs(id),
                source TEXT NOT NULL CHECK (source IN ('sitl', 'synthetic')),
                system_id INTEGER NOT NULL CHECK (system_id BETWEEN 1 AND 255),
                component_id INTEGER NOT NULL CHECK (component_id BETWEEN 1 AND 255),
                started_at_utc TEXT NOT NULL,
                ended_at_utc TEXT,
                UNIQUE (id, system_id, component_id)
            )""",
            """CREATE TABLE main.telemetry_observations (
                id INTEGER PRIMARY KEY,
                run_id TEXT NOT NULL,
                message_type TEXT NOT NULL CHECK (length(trim(message_type)) > 0),
                received_at_utc TEXT NOT NULL,
                system_id INTEGER NOT NULL,
                component_id INTEGER NOT NULL,
                mavlink_version INTEGER NOT NULL CHECK (mavlink_version IN (1, 2)),
                authentication TEXT NOT NULL DEFAULT 'unverified',
                frame_length INTEGER NOT NULL CHECK (frame_length BETWEEN 8 AND 280),
                lat_deg REAL CHECK (lat_deg BETWEEN -90 AND 90),
                lon_deg REAL CHECK (lon_deg BETWEEN -180 AND 180),
                altitude_msl_m REAL,
                altitude_home_m REAL,
                groundspeed_m_s REAL CHECK (groundspeed_m_s >= 0),
                source_boot_ms INTEGER CHECK (source_boot_ms BETWEEN 0 AND 4294967295),
                mode TEXT,
                mode_code INTEGER CHECK (mode_code BETWEEN 0 AND 4294967295),
                armed INTEGER CHECK (armed IN (0, 1)),
                battery_voltage_v REAL CHECK (battery_voltage_v >= 0),
                battery_current_a REAL,
                battery_remaining_pct INTEGER CHECK (battery_remaining_pct BETWEEN 0 AND 100),
                FOREIGN KEY (run_id, system_id, component_id)
                    REFERENCES simulation_runs(id, system_id, component_id)
            )""",
            """CREATE TABLE main.connection_transitions (
                id INTEGER PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES simulation_runs(id),
                at_utc TEXT NOT NULL,
                previous TEXT CHECK (previous IN ('waiting', 'active', 'initial_timeout',
                                                   'timed_out')),
                state TEXT NOT NULL CHECK (state IN ('waiting', 'active', 'initial_timeout',
                                                     'timed_out', 'stopped')),
                reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
                CHECK ((previous IS NULL) = (state = 'waiting'))
            )""",
            "CREATE INDEX main.telemetry_observations_run_id ON telemetry_observations (run_id, id)",
            "CREATE INDEX main.connection_transitions_run_id ON connection_transitions (run_id, id)",
        ),
    ),
    Migration(
        2,
        "secure_telemetry",
        (
            """CREATE TABLE main.gateway_registrations (
                gateway_id TEXT PRIMARY KEY NOT NULL,
                uav_id TEXT NOT NULL REFERENCES uavs(id),
                fingerprint TEXT NOT NULL UNIQUE,
                profile TEXT NOT NULL
                    CHECK (profile IN ('sitl-signed', 'sitl-unsigned-dev', 'synthetic')),
                expires_at_utc TEXT NOT NULL,
                system_id INTEGER NOT NULL CHECK (system_id BETWEEN 1 AND 255),
                component_id INTEGER NOT NULL CHECK (component_id BETWEEN 1 AND 255),
                link_id INTEGER NOT NULL CHECK (link_id BETWEEN 0 AND 255),
                key_id TEXT,
                revoked_at_utc TEXT,
                CHECK ((profile = 'sitl-signed') = (key_id IS NOT NULL))
            )""",
            """CREATE TABLE main.retired_gateway_certificates (
                fingerprint TEXT PRIMARY KEY NOT NULL,
                retired_at_utc TEXT NOT NULL
            )""",
            """CREATE TABLE main.retired_signing_generations (
                uav_id TEXT NOT NULL REFERENCES uavs(id),
                key_id TEXT NOT NULL,
                retired_at_utc TEXT NOT NULL,
                PRIMARY KEY (uav_id, key_id)
            )""",
            """CREATE TABLE main.secure_runs (
                run_id TEXT PRIMARY KEY NOT NULL REFERENCES simulation_runs(id),
                gateway_id TEXT NOT NULL REFERENCES gateway_registrations(gateway_id),
                fingerprint TEXT NOT NULL,
                profile TEXT NOT NULL,
                key_id TEXT,
                last_sequence INTEGER CHECK (last_sequence > 0),
                last_digest TEXT,
                CHECK ((last_sequence IS NULL) = (last_digest IS NULL))
            )""",
            "CREATE INDEX main.secure_runs_gateway ON secure_runs (gateway_id, run_id)",
            """CREATE TABLE main.signing_replay_floors (
                uav_id TEXT NOT NULL REFERENCES uavs(id),
                key_id TEXT NOT NULL,
                link_id INTEGER NOT NULL CHECK (link_id BETWEEN 0 AND 255),
                system_id INTEGER NOT NULL CHECK (system_id BETWEEN 1 AND 255),
                component_id INTEGER NOT NULL CHECK (component_id BETWEEN 1 AND 255),
                signing_timestamp INTEGER NOT NULL
                    CHECK (signing_timestamp BETWEEN 1 AND 281474976710655),
                PRIMARY KEY (uav_id, key_id, link_id, system_id, component_id)
            )""",
            """CREATE TABLE main.security_events (
                id INTEGER PRIMARY KEY,
                at_utc TEXT NOT NULL,
                reason TEXT NOT NULL,
                fingerprint TEXT,
                run_id TEXT
            )""",
            """CREATE TABLE main.secure_observations (
                run_id TEXT NOT NULL REFERENCES secure_runs(run_id),
                gateway_sequence INTEGER NOT NULL CHECK (gateway_sequence > 0),
                observation_id INTEGER NOT NULL UNIQUE REFERENCES telemetry_observations(id),
                signing_timestamp INTEGER
                    CHECK (signing_timestamp BETWEEN 1 AND 281474976710655),
                PRIMARY KEY (run_id, gateway_sequence)
            )""",
        ),
    ),
)

MIGRATIONS += (
    Migration(
        3,
        "identity",
        (
            """CREATE TABLE main.app_users (
            username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('administrator', 'operator', 'viewer')))""",
            """CREATE TABLE main.app_sessions (
            token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES app_users(username),
            expires_at TEXT NOT NULL)""",
            """CREATE TABLE main.uav_assignments (
            username TEXT NOT NULL REFERENCES app_users(username),
            uav_id TEXT NOT NULL REFERENCES uavs(id), PRIMARY KEY (username, uav_id))""",
            """CREATE TABLE main.suspended_uavs (uav_id TEXT PRIMARY KEY REFERENCES uavs(id))""",
            """CREATE TABLE main.identity_audit (
            id INTEGER PRIMARY KEY, at_utc TEXT NOT NULL, actor TEXT,
            action TEXT NOT NULL, resource TEXT, allowed INTEGER NOT NULL CHECK (allowed IN (0,1)))""",
        ),
    ),
)

MIGRATIONS += (MONITORING_MIGRATION, IDS_MIGRATION, IDS_ASSESSMENT_TIME_MIGRATION)

_INSERT_OBSERVATION = """INSERT INTO main.telemetry_observations (
    run_id, message_type, received_at_utc, system_id, component_id, mavlink_version, frame_length,
    lat_deg, lon_deg, altitude_msl_m, altitude_home_m, groundspeed_m_s, source_boot_ms,
    mode, mode_code, armed, battery_voltage_v, battery_current_a, battery_remaining_pct
) VALUES (
    :run_id, :message_type, :received_at_utc, :system_id, :component_id, :mavlink_version, :frame_length,
    :lat_deg, :lon_deg, :altitude_msl_m, :altitude_home_m, :groundspeed_m_s, :source_boot_ms,
    :mode, :mode_code, :armed, :battery_voltage_v, :battery_current_a, :battery_remaining_pct
)"""


class TelemetryStore:
    """Persist telemetry batches alongside any connection state change they cause."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def start_run(
        self,
        uav_id: str,
        source: Source,
        system_id: int,
        component_id: int,
        at: datetime,
    ) -> str:
        run_id = str(uuid4())
        with write_transaction(self._connection):
            self._connection.execute(
                "INSERT INTO main.uavs (id, display_name) VALUES (?, ?) ON CONFLICT (id) DO NOTHING",
                (uav_id, uav_id),
            )
            self._connection.execute(
                """INSERT INTO main.simulation_runs (
                    id, uav_id, source, system_id, component_id, started_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, uav_id, source, system_id, component_id, _utc_string(at)),
            )
            self._insert_transition(run_id, Transition(at, None, "waiting", "startup"))
        return run_id

    def append(
        self,
        run_id: str,
        observations: tuple[Observation, ...] = (),
        transition: Transition | None = None,
    ) -> None:
        if not observations and transition is None:
            return
        if transition is not None and transition.state in ("waiting", "stopped"):
            raise ValueError("Use start_run or stop to record this transition")

        with write_transaction(self._connection):
            self._require_open_run(run_id)
            self._connection.executemany(
                _INSERT_OBSERVATION,
                (
                    {
                        **asdict(observation),
                        "run_id": run_id,
                        "received_at_utc": _utc_string(observation.received_at),
                    }
                    for observation in observations
                ),
            )
            if transition is not None:
                self._insert_transition(run_id, transition)

    def stop(self, run_id: str, transition: Transition) -> None:
        if transition.state != "stopped":
            raise ValueError("The closing transition must set the stopped state")

        with write_transaction(self._connection):
            result = self._connection.execute(
                "UPDATE main.simulation_runs SET ended_at_utc = ? "
                "WHERE id = ? AND ended_at_utc IS NULL",
                (_utc_string(transition.at), run_id),
            )
            if result.rowcount != 1:
                raise ValueError(f"Unknown or closed simulation run: {run_id}")
            self._insert_transition(run_id, transition)

    def history(self, run_id: str, limit: int) -> dict[str, object] | None:
        if not 1 <= limit <= MAX_HISTORY_LIMIT:
            raise ValueError(f"History limit must be between 1 and {MAX_HISTORY_LIMIT}")

        self._connection.execute("BEGIN")
        with self._connection:
            run = self._connection.execute(
                "SELECT * FROM main.simulation_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if run is None:
                return None
            observations = [
                dict(row)
                for row in self._connection.execute(
                    "SELECT * FROM main.telemetry_observations WHERE run_id = ? "
                    "ORDER BY id DESC LIMIT ?",
                    (run_id, limit),
                )
            ]
            transitions = [
                dict(row)
                for row in self._connection.execute(
                    "SELECT * FROM main.connection_transitions WHERE run_id = ? "
                    "ORDER BY id DESC LIMIT ?",
                    (run_id, limit),
                )
            ]
        for observation in observations:
            if observation["armed"] is not None:
                observation["armed"] = bool(observation["armed"])
        return {
            "run": dict(run),
            "observations": observations,
            "transitions": transitions,
        }

    def _require_open_run(self, run_id: str) -> None:
        result = self._connection.execute(
            "SELECT 1 FROM main.simulation_runs WHERE id = ? AND ended_at_utc IS NULL",
            (run_id,),
        ).fetchone()
        if result is None:
            raise ValueError(f"Unknown or closed simulation run: {run_id}")

    def _insert_transition(self, run_id: str, transition: Transition) -> None:
        self._connection.execute(
            """INSERT INTO main.connection_transitions (run_id, at_utc, previous, state, reason)
               VALUES (?, ?, ?, ?, ?)""",
            (
                run_id,
                _utc_string(transition.at),
                transition.previous,
                transition.state,
                transition.reason,
            ),
        )


@contextmanager
def open_store(runtime_directory: Path | None = None) -> Iterator[TelemetryStore]:
    """Apply registered migrations and open a connection scoped to the caller."""
    initialize_database(runtime_directory, migrations=MIGRATIONS)
    with open_database(runtime_directory) as connection:
        connection.row_factory = sqlite3.Row
        yield TelemetryStore(connection)


def _utc_string(at: datetime) -> str:
    if at.utcoffset() is None:
        raise ValueError("Telemetry timestamps must carry a timezone")
    return at.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
