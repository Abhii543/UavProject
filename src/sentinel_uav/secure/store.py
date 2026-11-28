"""Durable intake authorization, receipts, and MAVLink replay floors."""

import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from pathlib import Path
from typing import cast
from uuid import UUID

from sentinel_uav.database import initialize_database, open_database, write_transaction
from sentinel_uav.secure.model import (
    Profile,
    Record,
    Registration,
    Reject,
    Result,
    Verified,
)
from sentinel_uav.telemetry.store import _INSERT_OBSERVATION, MIGRATIONS, _utc_string

_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_REASON = re.compile(r"[a-z][a-z0-9_]{0,47}")
_MAX_RECORD_AGE = timedelta(seconds=30)
_MAX_RECORD_FUTURE = timedelta(seconds=5)
_MAX_SIGNING_TIMESTAMP = (1 << 48) - 1


def prepare_store(path: Path) -> None:
    initialize_database(path, migrations=MIGRATIONS)


@contextmanager
def open_secure_store(path: Path) -> Iterator["SecureStore"]:
    with open_database(path) as connection:
        connection.row_factory = sqlite3.Row
        yield SecureStore(connection)


class SecureStore:
    """Give callers a successful result only after the intake transaction commits."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def register(self, reg: Registration) -> None:
        with write_transaction(self._db):
            self._check_enrollment(reg)
            self._db.execute(
                "INSERT INTO main.uavs (id, display_name) VALUES (?, ?) ON CONFLICT (id) DO NOTHING",
                (reg.uav_id, reg.uav_id),
            )
            self._db.execute(
                """INSERT INTO main.gateway_registrations (
                    gateway_id, uav_id, fingerprint, profile, expires_at_utc,
                    system_id, component_id, link_id, key_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    reg.gateway_id,
                    reg.uav_id,
                    reg.fingerprint,
                    reg.profile,
                    _utc_string(reg.expires_at),
                    reg.system_id,
                    reg.component_id,
                    reg.link_id,
                    reg.key_id,
                ),
            )
            self.event("gateway_enrolled", reg.fingerprint)

    def enrollment(self, gateway_id: str) -> Registration | None:
        row = self._db.execute(
            "SELECT * FROM main.gateway_registrations WHERE gateway_id = ?",
            (gateway_id,),
        ).fetchone()
        return None if row is None else _registration(row)

    def replace_registration(self, reg: Registration) -> None:
        with write_transaction(self._db):
            prior = self.enrollment(reg.gateway_id)
            if prior is None:
                raise ValueError("Unknown gateway registration")
            if (
                reg.uav_id,
                reg.profile,
                reg.system_id,
                reg.component_id,
                reg.link_id,
            ) != (
                prior.uav_id,
                prior.profile,
                prior.system_id,
                prior.component_id,
                prior.link_id,
            ):
                raise ValueError("Rotation cannot change the gateway source binding")
            if (reg.fingerprint, reg.key_id) == (prior.fingerprint, prior.key_id):
                raise ValueError(
                    "Rotation requires a new certificate or signing generation"
                )
            self._check_enrollment(reg)
            at = _utc_string(datetime.now(UTC))
            if reg.fingerprint != prior.fingerprint:
                self._retire_certificate(prior.fingerprint, at)
            if reg.key_id != prior.key_id:
                self._db.execute(
                    """INSERT INTO main.retired_signing_generations
                       (uav_id, key_id, retired_at_utc) VALUES (?, ?, ?)""",
                    (prior.uav_id, prior.key_id, at),
                )
            self._close_runs(reg.gateway_id, at)
            self._db.execute(
                """UPDATE main.gateway_registrations
                   SET fingerprint = ?, expires_at_utc = ?, key_id = ?, revoked_at_utc = NULL
                   WHERE gateway_id = ?""",
                (
                    reg.fingerprint,
                    _utc_string(reg.expires_at),
                    reg.key_id,
                    reg.gateway_id,
                ),
            )
            self.event("gateway_rotated", reg.fingerprint)

    def revoke(self, gateway_id: str) -> None:
        with write_transaction(self._db):
            reg = self.enrollment(gateway_id)
            if reg is None:
                raise ValueError("Unknown gateway registration")
            at = _utc_string(datetime.now(UTC))
            self._retire_certificate(reg.fingerprint, at)
            self._close_runs(gateway_id, at)
            self._db.execute(
                """UPDATE main.gateway_registrations SET revoked_at_utc = ?
                   WHERE gateway_id = ?""",
                (at, gateway_id),
            )
            self.event("gateway_revoked", reg.fingerprint)

    def hello(
        self, fingerprint: str, run_id: str, now: datetime | Callable[[], datetime]
    ) -> Result:
        with write_transaction(self._db):
            now = now() if callable(now) else now
            reg = self.authorized_registration(fingerprint, now)
            if reg is None:
                return self._reject("gateway_not_authorized", fingerprint, run_id)
            if not _is_run_id(run_id):
                return self._reject("invalid_run_id", fingerprint, run_id)
            run = self._run(run_id)
            if run is not None:
                if _matches(run, reg):
                    return Result("ready")
                return self._reject("run_not_authorized", fingerprint, run_id)
            at = _utc_string(now)
            self._close_runs(reg.gateway_id, at)
            self._db.execute(
                """INSERT INTO main.simulation_runs
                   (id, uav_id, source, system_id, component_id, started_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    reg.uav_id,
                    "synthetic" if reg.profile == "synthetic" else "sitl",
                    reg.system_id,
                    reg.component_id,
                    at,
                ),
            )
            self._db.execute(
                """INSERT INTO main.secure_runs
                   (run_id, gateway_id, fingerprint, profile, key_id) VALUES (?, ?, ?, ?, ?)""",
                (run_id, reg.gateway_id, reg.fingerprint, reg.profile, reg.key_id),
            )
            self.event("secure_run_opened", fingerprint, run_id)
        return Result("ready")

    def accept(
        self,
        fingerprint: str,
        record: Record,
        digest: str,
        now: datetime | Callable[[], datetime],
        validate: Callable[[Record, Registration, int | None, datetime], Verified],
    ) -> Result:
        with write_transaction(self._db):
            now = now() if callable(now) else now
            reg = self.authorized_registration(fingerprint, now)
            if reg is None:
                return self._reject(
                    "gateway_not_authorized", fingerprint, record.run_id
                )
            run = self._run(record.run_id)
            if run is None or not _matches(run, reg):
                return self._reject("run_not_authorized", fingerprint, record.run_id)
            if (
                type(record.sequence) is not int
                or not 0 < record.sequence < 1 << 63
                or _FINGERPRINT.fullmatch(digest) is None
                or record.observed_at.utcoffset() is None
            ):
                return self._reject("invalid_record", fingerprint, record.run_id)
            if (
                reg.profile == "synthetic"
                and (record.sample is None or record.frame is not None)
            ) or (
                reg.profile != "synthetic"
                and (record.frame is None or record.sample is not None)
            ):
                return self._reject("wrong_profile", fingerprint, record.run_id)
            age = now - record.observed_at
            if age > _MAX_RECORD_AGE:
                return self._reject("stale_record", fingerprint, record.run_id)
            if age < -_MAX_RECORD_FUTURE:
                return self._reject("future_record", fingerprint, record.run_id)
            last = cast(int | None, run["last_sequence"])
            if last is not None and record.sequence <= last:
                if record.sequence == last and compare_digest(
                    digest, run["last_digest"]
                ):
                    return Result("duplicate")
                return self._reject("sequence_conflict", fingerprint, record.run_id)

            floor = self._floor(reg)
            try:
                verified = validate(record, reg, floor, now)
                timestamp = verified.signing_timestamp
                if reg.profile == "sitl-signed":
                    if (
                        type(timestamp) is not int
                        or not 0 < timestamp <= _MAX_SIGNING_TIMESTAMP
                    ):
                        raise Reject("missing_signing_proof")
                    if floor is not None and timestamp <= floor:
                        raise Reject("replayed_timestamp")
                elif timestamp is not None:
                    raise Reject("wrong_profile")
                if (
                    verified.observation.system_id,
                    verified.observation.component_id,
                ) != (reg.system_id, reg.component_id):
                    raise Reject("wrong_source")
            except Reject as error:
                return self._reject(str(error), fingerprint, record.run_id)
            self._commit_observation(record, digest, reg, verified)
        return Result("committed")

    def event(
        self, reason: str, fingerprint: str | None = None, run_id: str | None = None
    ) -> None:
        self._db.execute(
            "INSERT INTO main.security_events (at_utc, reason, fingerprint, run_id) VALUES (?, ?, ?, ?)",
            (
                _utc_string(datetime.now(UTC)),
                _reason(reason),
                fingerprint
                if fingerprint is not None and _FINGERPRINT.fullmatch(fingerprint)
                else None,
                run_id if run_id is not None and _is_run_id(run_id) else None,
            ),
        )

    def authorized_registration(self, fingerprint: str, now: datetime) -> Registration | None:
        row = self._db.execute(
            """SELECT * FROM main.gateway_registrations AS g
               WHERE fingerprint = ? AND revoked_at_utc IS NULL AND expires_at_utc > ?
               AND NOT EXISTS (SELECT 1 FROM main.suspended_uavs WHERE uav_id = g.uav_id)
               AND NOT EXISTS (
                   SELECT 1 FROM main.retired_signing_generations AS k
                   WHERE k.uav_id = g.uav_id AND k.key_id = g.key_id
               )""",
            (fingerprint, _utc_string(now)),
        ).fetchone()
        return None if row is None else _registration(row)

    def _run(self, run_id: str) -> sqlite3.Row | None:
        return cast(
            sqlite3.Row | None,
            self._db.execute(
                """SELECT r.*, s.ended_at_utc, s.uav_id, s.system_id, s.component_id
                   FROM main.simulation_runs AS s
                   LEFT JOIN main.secure_runs AS r ON r.run_id = s.id WHERE s.id = ?""",
                (run_id,),
            ).fetchone(),
        )

    def _floor(self, reg: Registration) -> int | None:
        if reg.key_id is None:
            return None
        row = self._db.execute(
            """SELECT signing_timestamp FROM main.signing_replay_floors
               WHERE uav_id = ? AND key_id = ? AND link_id = ?
               AND system_id = ? AND component_id = ?""",
            (reg.uav_id, reg.key_id, reg.link_id, reg.system_id, reg.component_id),
        ).fetchone()
        return None if row is None else int(row[0])

    def _commit_observation(
        self, record: Record, digest: str, reg: Registration, verified: Verified
    ) -> None:
        observed = verified.observation
        row_id = self._db.execute(
            _INSERT_OBSERVATION,
            {
                **asdict(observed),
                "run_id": record.run_id,
                "received_at_utc": _utc_string(observed.received_at),
            },
        ).lastrowid
        if reg.profile == "sitl-signed":
            self._db.execute(
                "UPDATE main.telemetry_observations SET authentication = 'verified' WHERE id = ?",
                (row_id,),
            )
        self._db.execute(
            """INSERT INTO main.secure_observations
               (run_id, gateway_sequence, observation_id, signing_timestamp)
               VALUES (?, ?, ?, ?)""",
            (record.run_id, record.sequence, row_id, verified.signing_timestamp),
        )
        if verified.signing_timestamp is not None:
            self._db.execute(
                """INSERT INTO main.signing_replay_floors
                   (uav_id, key_id, link_id, system_id, component_id, signing_timestamp)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (uav_id, key_id, link_id, system_id, component_id)
                   DO UPDATE SET signing_timestamp = excluded.signing_timestamp""",
                (
                    reg.uav_id,
                    reg.key_id,
                    reg.link_id,
                    reg.system_id,
                    reg.component_id,
                    verified.signing_timestamp,
                ),
            )
        self._db.execute(
            """UPDATE main.secure_runs SET last_sequence = ?, last_digest = ?
               WHERE run_id = ?""",
            (record.sequence, digest, record.run_id),
        )

    def _check_enrollment(self, reg: Registration) -> None:
        if (
            _FINGERPRINT.fullmatch(reg.fingerprint) is None
            or _IDENTIFIER.fullmatch(reg.gateway_id) is None
            or _IDENTIFIER.fullmatch(reg.uav_id) is None
            or (reg.key_id is not None and _IDENTIFIER.fullmatch(reg.key_id) is None)
        ):
            raise ValueError("Invalid enrollment identifiers")
        if self._db.execute(
            "SELECT 1 FROM main.retired_gateway_certificates WHERE fingerprint = ?",
            (reg.fingerprint,),
        ).fetchone():
            raise ValueError("A retired certificate cannot be enrolled again")
        if self._db.execute(
            "SELECT 1 FROM main.retired_signing_generations WHERE uav_id = ? AND key_id = ?",
            (reg.uav_id, reg.key_id),
        ).fetchone():
            raise ValueError("A retired signing generation cannot be enrolled again")

    def _retire_certificate(self, fingerprint: str, at: str) -> None:
        self._db.execute(
            """INSERT INTO main.retired_gateway_certificates (fingerprint, retired_at_utc)
               VALUES (?, ?) ON CONFLICT (fingerprint) DO NOTHING""",
            (fingerprint, at),
        )

    def _close_runs(self, gateway_id: str, at: str) -> None:
        self._db.execute(
            """UPDATE main.simulation_runs SET ended_at_utc = ? WHERE ended_at_utc IS NULL
               AND id IN (SELECT run_id FROM main.secure_runs WHERE gateway_id = ?)""",
            (at, gateway_id),
        )

    def _reject(self, reason: str, fingerprint: str, run_id: str) -> Result:
        self.event(reason, fingerprint, run_id)
        return Result("rejected", _reason(reason))


def _matches(run: sqlite3.Row, reg: Registration) -> bool:
    return run["ended_at_utc"] is None and (
        run["gateway_id"],
        run["uav_id"],
        run["fingerprint"],
        run["profile"],
        run["key_id"],
        run["system_id"],
        run["component_id"],
    ) == (
        reg.gateway_id,
        reg.uav_id,
        reg.fingerprint,
        reg.profile,
        reg.key_id,
        reg.system_id,
        reg.component_id,
    )


def _registration(row: sqlite3.Row) -> Registration:
    return Registration(
        gateway_id=row["gateway_id"],
        uav_id=row["uav_id"],
        fingerprint=row["fingerprint"],
        profile=cast(Profile, row["profile"]),
        expires_at=datetime.fromisoformat(row["expires_at_utc"]),
        system_id=row["system_id"],
        component_id=row["component_id"],
        link_id=row["link_id"],
        key_id=row["key_id"],
    )


def _is_run_id(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _reason(value: str) -> str:
    return value if _REASON.fullmatch(value) is not None else "validation_failed"
