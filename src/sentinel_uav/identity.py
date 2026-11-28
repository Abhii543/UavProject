"""Local account and UAV authorization service."""

import argparse
import csv
import io
import math
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from getpass import getpass
from hashlib import sha256
from pathlib import Path
from secrets import token_bytes, token_urlsafe

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from sentinel_uav.communication import communication_evidence, transport_failures
from sentinel_uav.database import open_database, write_transaction
from sentinel_uav.ids import list_detections, security_overview
from sentinel_uav.monitoring import INCIDENT_STATUSES, SEVERITIES
from sentinel_uav.secure.store import prepare_store
from sentinel_uav.telemetry.store import MAX_HISTORY_LIMIT, _utc_string, chart_series

_ROLES = {"administrator", "operator", "viewer"}
_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_LIFETIME = timedelta(hours=8)
_ADMIN_ACTIONS = {
    "register_user",
    "register_uav",
    "assign_uav",
    "suspend_uav",
    "resume_uav",
    "list_users",
    "export_telemetry",
    "export_security",
    "global_audit",
    "communication_transport_events",
    "communication_lab",
}
_UAV_SECURITY_ACTIONS = {
    "security_events",
    "alerts",
    "incidents",
    "create_incident",
    "update_incident",
    "monitoring_summary",
    "ids_detections",
    "secure_communication",
}
_DUMMY_HASH = Argon2id(
    salt=token_bytes(16), length=32, iterations=2, lanes=1, memory_cost=19456
).derive_phc_encoded(token_bytes(32))


class SessionExpired(PermissionError):
    """The session is absent, expired, or revoked."""


class Identity:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def bootstrap(self, username: str, password: str) -> None:
        password_hash = _password_hash(password)
        with write_transaction(self.db):
            if self.db.execute("SELECT 1 FROM app_users LIMIT 1").fetchone():
                raise ValueError("Administrator already provisioned")
            self._user(username, password_hash, "administrator")
            self._audit(username, "bootstrap", None, True)

    def login(self, username: str, password: str) -> str:
        with write_transaction(self.db):
            row = self.db.execute(
                "SELECT password_hash FROM app_users WHERE username = ?", (username,)
            ).fetchone()
            allowed = False
            recent = self.db.execute(
                """SELECT COUNT(*) FROM identity_audit WHERE actor = ? AND action = 'login'
                   AND allowed = 0 AND at_utc > ? AND id >
                   COALESCE((SELECT MAX(id) FROM identity_audit
                             WHERE actor = ? AND action = 'login' AND allowed = 1), 0)""",
                (
                    username,
                    _utc_string(datetime.now(UTC) - timedelta(minutes=1)),
                    username,
                ),
            ).fetchone()[0]
            if recent >= 5:
                self._audit(username, "login_throttled", None, False)
            elif len(password) <= 256:
                try:
                    Argon2id.verify_phc_encoded(
                        password.encode(), row[0] if row is not None else _DUMMY_HASH
                    )
                    allowed = row is not None
                except InvalidKey:
                    pass
            if recent < 5:
                self._audit(
                    username if row is not None else None, "login", None, allowed
                )
            if not allowed and row is not None and recent == 4:
                self._audit(username, "login_failure_threshold", None, False)
            if allowed:
                token = token_urlsafe(32)
                self.db.execute(
                    "INSERT INTO app_sessions VALUES (?, ?, ?)",
                    (
                        _digest(token),
                        username,
                        _utc_string(datetime.now(UTC) + SESSION_LIFETIME),
                    ),
                )
                return token
        raise PermissionError("Invalid credentials")

    def logout(self, token: str) -> None:
        with self._authorized(token, "logout"):
            self.db.execute(
                "DELETE FROM app_sessions WHERE token_hash = ?", (_digest(token),)
            )

    def session(self, token: str) -> tuple[str, str]:
        with self._authorized(token, "session") as session:
            return session

    def register_user(
        self, token: str, username: str, password: str, role: str
    ) -> None:
        with self._authorized(token, "register_user"):
            self._user(username, _password_hash(password), role)

    def register_uav(self, token: str, uav_id: str) -> None:
        with self._authorized(token, "register_uav"):
            _check_label(uav_id)
            self.db.execute(
                "INSERT INTO uavs (id, display_name) VALUES (?, ?)", (uav_id, uav_id)
            )

    def assign_uav(self, token: str, uav_id: str, username: str) -> None:
        with self._authorized(token, "assign_uav", uav_id):
            self.db.execute(
                "INSERT OR IGNORE INTO uav_assignments VALUES (?, ?)",
                (username, uav_id),
            )

    def suspend_uav(self, token: str, uav_id: str, *, suspended: bool = True) -> None:
        with self._authorized(
            token, "suspend_uav" if suspended else "resume_uav", uav_id
        ):
            if suspended:
                self.db.execute(
                    "INSERT OR IGNORE INTO suspended_uavs VALUES (?)", (uav_id,)
                )
            else:
                self.db.execute(
                    "DELETE FROM suspended_uavs WHERE uav_id = ?", (uav_id,)
                )

    def observations(
        self,
        token: str,
        uav_id: str,
        *,
        live: bool = False,
        run_id: str | None = None,
        message_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
        through_id: int | None = None,
    ) -> list[dict[str, object]]:
        with self._authorized(token, "live" if live else "history", uav_id):
            _page(limit, offset)
            return _records(
                self._observations(uav_id, run_id, message_type, limit, offset, through_id)
            )

    def _observations(
        self,
        uav_id: str,
        run_id: str | None,
        message_type: str | None,
        limit: int | None,
        offset: int,
        through_id: int | None = None,
    ) -> sqlite3.Cursor:
        clauses = ["r.uav_id = ?"]
        params: list[str | int] = [uav_id]
        for clause, value in (
            ("o.run_id = ?", run_id),
            ("o.message_type = ?", message_type),
            ("o.id <= ?", through_id),
        ):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        where = " AND ".join(clauses)
        return self.db.execute(
            f"""SELECT o.*, r.uav_id, r.source, s.profile, v.gateway_sequence, v.signing_timestamp
                FROM telemetry_observations AS o
                JOIN simulation_runs AS r ON r.id = o.run_id
                LEFT JOIN secure_runs AS s ON s.run_id = o.run_id
                LEFT JOIN secure_observations AS v ON v.observation_id = o.id
                WHERE {where} ORDER BY o.id DESC LIMIT ? OFFSET ?""",
            (*params, -1 if limit is None else limit, offset),
        )

    def telemetry_runs(self, token: str, uav_id: str) -> list[dict[str, object]]:
        with self._authorized(token, "history", uav_id):
            return _records(
                self.db.execute(
                    """SELECT id, started_at_utc, ended_at_utc FROM simulation_runs WHERE uav_id = ?
                       ORDER BY started_at_utc DESC, id DESC LIMIT 100""",
                    (uav_id,),
                )
            )

    def telemetry_chart(
        self,
        token: str,
        uav_id: str,
        run_id: str,
        *,
        message_type: str | None,
        seconds: int | None,
        start: datetime | None,
        end: datetime | None,
    ) -> dict[str, object] | None:
        with self._authorized(token, "history", uav_id):
            bounds = self.db.execute(
                """SELECT min(o.received_at_utc), max(o.received_at_utc)
                   FROM simulation_runs AS r LEFT JOIN telemetry_observations AS o
                   ON o.run_id = r.id WHERE r.uav_id = ? AND r.id = ? GROUP BY r.id""",
                (uav_id, run_id),
            ).fetchone()
            if bounds is None:
                return None
            first, last = bounds
            if first is None:
                return {"range": None, "series": {}}
            end = end or datetime.fromisoformat(last)
            if seconds is not None:
                start = end - timedelta(seconds=seconds)
            start = start or datetime.fromisoformat(first)
            rows = self.db.execute(
                """SELECT id, received_at_utc, message_type, armed, altitude_home_m,
                          battery_remaining_pct
                   FROM telemetry_observations WHERE run_id = ?
                     AND received_at_utc BETWEEN ? AND ?
                     AND message_type IN ('HEARTBEAT', 'GLOBAL_POSITION_INT', 'SYS_STATUS', 'BATTERY_STATUS')
                     AND (? IS NULL OR message_type = ?)
                   ORDER BY received_at_utc, id""",
                (run_id, _utc_string(start), _utc_string(end), message_type, message_type),
            )
            return {
                "range": [_utc_string(start), _utc_string(end)],
                "series": chart_series(rows, start, end),
            }

    def users(self, token: str) -> list[dict[str, object]]:
        with self._authorized(token, "list_users"):
            return _records(
                self.db.execute(
                    "SELECT username, role FROM app_users ORDER BY username"
                )
            )

    def uav_status(self, token: str) -> list[dict[str, object]]:
        with self._authorized(token, "status") as (actor, role):
            return _records(
                self.db.execute(
                    """SELECT u.id AS uav_id, u.display_name, s.uav_id IS NOT NULL AS suspended,
                              r.id AS run_id, r.source, r.started_at_utc, r.ended_at_utc,
                              o.received_at_utc AS last_received_at_utc, o.authentication
                       FROM uavs AS u
                       LEFT JOIN suspended_uavs AS s ON s.uav_id = u.id
                       LEFT JOIN simulation_runs AS r ON r.id = (
                           SELECT run.id FROM simulation_runs AS run WHERE run.uav_id = u.id
                           ORDER BY run.started_at_utc DESC, run.id DESC LIMIT 1
                       )
                       LEFT JOIN telemetry_observations AS o ON o.id = (
                           SELECT id FROM telemetry_observations WHERE run_id = r.id
                           ORDER BY id DESC LIMIT 1
                       )
                       WHERE ? = 'administrator' OR EXISTS (
                           SELECT 1 FROM uav_assignments WHERE username = ? AND uav_id = u.id
                       )
                       ORDER BY u.id""",
                    (role, actor),
                )
            )

    def telemetry_snapshot(
        self, token: str, uav_id: str, *, after_id: int = 0, include_chart: bool = True
    ) -> dict[str, object]:
        with self._authorized(token, "live", uav_id):
            now = datetime.now(UTC)
            run = self.db.execute(
                """SELECT id, source, ended_at_utc FROM simulation_runs WHERE uav_id = ?
                   ORDER BY started_at_utc DESC, id DESC LIMIT 1""",
                (uav_id,),
            ).fetchone()
            if run is None:
                return {
                    "run_id": None,
                    "source": None,
                    "latest": None,
                    "latest_age_ms": None,
                    "metrics": {},
                    "metric_ages_ms": {},
                    "battery_state": "unavailable",
                    "sampled_at_ms": now.timestamp() * 1000,
                    "chart_samples": [],
                }
            samples = [
                row
                for kind in (
                    "HEARTBEAT",
                    "GLOBAL_POSITION_INT",
                    "SYS_STATUS",
                    "BATTERY_STATUS",
                )
                for row in self._observations(uav_id, run["id"], kind, 1, 0)
            ]
            latest = self._observations(uav_id, run["id"], None, 1, 0).fetchone()
            chart_samples = (
                _records(
                    self.db.execute(
                        """SELECT * FROM (
                               SELECT id, received_at_utc, message_type, armed, altitude_home_m,
                                  battery_remaining_pct
                           FROM telemetry_observations
                           WHERE run_id = ? AND id > ?
                           ORDER BY id DESC LIMIT ?
                       )
                       WHERE received_at_utc >= ?
                             AND message_type IN ('HEARTBEAT', 'GLOBAL_POSITION_INT', 'SYS_STATUS', 'BATTERY_STATUS')
                       ORDER BY id""",
                        (
                            run["id"],
                            after_id,
                            MAX_HISTORY_LIMIT,
                            _utc_string(now - timedelta(seconds=60)),
                        ),
                    )
                )
                if include_chart
                else []
            )
            return {
                "run_id": run["id"],
                "source": run["source"],
                "ended_at_utc": run["ended_at_utc"],
                "latest": None if latest is None else dict(latest),
                "latest_age_ms": None if latest is None else _age_ms(latest["received_at_utc"], now),
                "metrics": {row["message_type"]: dict(row) for row in samples},
                "metric_ages_ms": {
                    row["message_type"]: _age_ms(row["received_at_utc"], now) for row in samples
                },
                "battery_state": _battery_state(
                    max(
                        (
                            metric
                            for metric in (
                                _metric(dict(row), now)
                                for row in samples
                                if row["message_type"] in ("SYS_STATUS", "BATTERY_STATUS")
                            )
                            if _battery_is_valid(metric)
                        ),
                        key=_observation_key,
                        default=None,
                    )
                ),
                "sampled_at_ms": now.timestamp() * 1000,
                "chart_samples": chart_samples,
            }

    def secure_communication(
        self, token: str, uav_id: str, channels: dict[str, datetime]
    ) -> dict[str, object]:
        with self._authorized(token, "secure_communication", uav_id):
            return communication_evidence(
                self.db, uav_id, channels, position_freshness_ms=_FRESHNESS_MS
            )

    def communication_transport_events(self, token: str) -> dict[str, object]:
        with self._authorized(token, "communication_transport_events"):
            return transport_failures(self.db)

    def authorize_communication_lab(self, token: str) -> None:
        with self._authorized(token, "communication_lab"):
            pass

    def devices(self, token: str, uav_id: str) -> list[dict[str, object]]:
        with self._authorized(token, "registry", uav_id):
            return _records(
                self.db.execute(
                    """SELECT u.id AS uav_id, u.display_name, s.uav_id IS NOT NULL AS suspended,
                          g.gateway_id, g.profile, g.expires_at_utc, g.revoked_at_utc
                   FROM uavs AS u LEFT JOIN gateway_registrations AS g ON g.uav_id = u.id
                   LEFT JOIN suspended_uavs AS s ON s.uav_id = u.id
                   WHERE u.id = ? ORDER BY g.gateway_id""",
                    (uav_id,),
                )
            )

    def security_events(
        self,
        token: str,
        *,
        uav_id: str | None = None,
        reason: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, object]]:
        with self._authorized(token, "security_events", uav_id):
            return _records(self._security_events(uav_id, reason, limit, offset))

    def _security_events(
        self,
        uav_id: str | None,
        reason: str | None,
        limit: int,
        offset: int,
    ) -> sqlite3.Cursor:
        return self.db.execute(
            """SELECT e.id, e.at_utc, e.reason, e.run_id, r.uav_id
               FROM security_events AS e
               LEFT JOIN secure_runs AS s ON s.run_id = e.run_id AND s.fingerprint = e.fingerprint
               LEFT JOIN simulation_runs AS r ON r.id = s.run_id
               WHERE (? IS NULL OR r.uav_id = ?) AND (? IS NULL OR e.reason = ?)
               ORDER BY e.id DESC LIMIT ? OFFSET ?""",
            (uav_id, uav_id, reason, reason, *_page(limit, offset)),
        )

    def _export_security_events(
        self, uav_id: str | None, reason: str | None, limit: int | None, offset: int
    ) -> sqlite3.Cursor:
        _export_page(limit, offset)
        base = """SELECT e.id, e.at_utc, e.reason, e.run_id, r.uav_id
                  FROM security_events AS e
                  LEFT JOIN secure_runs AS s ON s.run_id = e.run_id AND s.fingerprint = e.fingerprint
                  LEFT JOIN simulation_runs AS r ON r.id = s.run_id
                  WHERE (? IS NULL OR r.uav_id = ?) AND (? IS NULL OR e.reason = ?)
                  ORDER BY e.id DESC"""
        params = (uav_id, uav_id, reason, reason)
        if limit is None:
            return self.db.execute(base + " LIMIT -1 OFFSET ?", (*params, offset))
        return self.db.execute(base + " LIMIT ? OFFSET ?", (*params, limit, offset))

    def alerts(
        self,
        token: str,
        uav_id: str | None,
        limit: int,
        offset: int,
        severity: str | None,
    ) -> list[dict[str, object]]:
        with self._authorized(token, "alerts", uav_id):
            return _records(
                self.db.execute(
                    """SELECT * FROM all_monitoring_alerts WHERE (? IS NULL OR uav_id = ?)
                   AND (? IS NULL OR severity = ?)
                   ORDER BY last_seen_at DESC, id DESC LIMIT ? OFFSET ?""",
                    (uav_id, uav_id, severity, severity, *_page(limit, offset)),
                )
            )

    def incidents(
        self, token: str, uav_id: str | None, limit: int, offset: int
    ) -> list[dict[str, object]]:
        with self._authorized(token, "incidents", uav_id):
            return _records(
                self.db.execute(
                    """SELECT * FROM incidents WHERE (? IS NULL OR uav_id = ?)
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                    (uav_id, uav_id, *_page(limit, offset)),
                )
            )

    def monitoring_summary(
        self, token: str, uav_id: str | None
    ) -> dict[str, dict[str, int]]:
        with self._authorized(token, "monitoring_summary", uav_id):
            alerts = dict.fromkeys(SEVERITIES, 0)
            incidents = dict.fromkeys(INCIDENT_STATUSES, 0)
            alerts.update(
                self.db.execute(
                    """SELECT severity, count(*) FROM all_monitoring_alerts
                   WHERE (? IS NULL OR uav_id = ?) GROUP BY severity""",
                    (uav_id, uav_id),
                ).fetchall()
            )
            incidents.update(
                self.db.execute(
                    """SELECT status, count(*) FROM incidents
                   WHERE (? IS NULL OR uav_id = ?) GROUP BY status""",
                    (uav_id, uav_id),
                ).fetchall()
            )
            return {"alerts": alerts, "incidents": incidents}

    def ids_overview(
        self, token: str, uav_id: str | None, is_connected: Callable[[str], bool]
    ) -> dict[str, object]:
        with self._authorized(token, "registry", uav_id) as (_, role):
            return security_overview(
                self.db, uav_id=uav_id, is_connected=is_connected,
                include_security=role in {"administrator", "operator"},
            )

    def ids_detections(
        self, token: str, uav_id: str | None, run_id: str | None,
        status: str | None, limit: int, offset: int,
    ) -> dict[str, object]:
        with self._authorized(token, "ids_detections", uav_id):
            return list_detections(
                self.db, uav_id=uav_id, run_id=run_id, status=status, limit=limit, offset=offset,
            )

    def ids_research(self, token: str) -> None:
        with self._authorized(token, "ids_research"):
            pass

    def create_incident(
        self, token: str, uav_id: str | None, alert_id: str, note: str
    ) -> int | None:
        with self._authorized(token, "create_incident", uav_id):
            at = _utc_string(datetime.now(UTC))
            row = self.db.execute(
                """INSERT INTO incidents (alert_id, uav_id, note, created_at, updated_at)
                   SELECT id, uav_id, ?, ?, ? FROM all_monitoring_alerts
                   WHERE id = ? AND (? IS NULL OR uav_id = ?) RETURNING id""",
                (note, at, at, alert_id, uav_id, uav_id),
            ).fetchone()
            return None if row is None else int(row[0])

    def update_incident(
        self,
        token: str,
        uav_id: str | None,
        incident_id: int,
        status: str,
        note: str | None,
    ) -> bool:
        with self._authorized(token, "update_incident", uav_id):
            return (
                self.db.execute(
                    """UPDATE incidents SET status = ?, note = COALESCE(?, note), updated_at = ?
                   WHERE id = ? AND (? IS NULL OR uav_id = ?)""",
                    (
                        status,
                        note,
                        _utc_string(datetime.now(UTC)),
                        incident_id,
                        uav_id,
                        uav_id,
                    ),
                ).rowcount
                == 1
            )

    def audit_history(
        self,
        token: str,
        *,
        action: str | None = None,
        limit: int = 20,
        offset: int = 0,
        global_audit: bool = False,
    ) -> list[dict[str, object]]:
        action_name = "global_audit" if global_audit else "audit_history"
        with self._authorized(token, action_name) as (actor, role):
            return _records(
                self.db.execute(
                    """SELECT id, at_utc, actor, action, resource, allowed FROM identity_audit
                   WHERE (? = 'administrator' OR actor = ?) AND (? IS NULL OR action = ?)
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                    (role, actor, action, action, *_page(limit, offset)),
                )
            )

    def export_telemetry(
        self,
        token: str,
        uav_id: str,
        *,
        run_id: str | None = None,
        message_type: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        through_id: int | None = None,
    ) -> str:
        with self._authorized(token, "export_telemetry", uav_id):
            _export_page(limit, offset)
            rows = self._observations(uav_id, run_id, message_type, limit, offset, through_id)
        # Hold a WAL read snapshot during serialization, after the audit commits.
        try:
            return _csv(rows)
        finally:
            rows.close()

    def export_security(
        self,
        token: str,
        *,
        uav_id: str | None = None,
        reason: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> str:
        with self._authorized(token, "export_security", uav_id):
            return _csv(self._export_security_events(uav_id, reason, limit, offset))

    @contextmanager
    def _authorized(
        self, token: str, action: str, uav_id: str | None = None
    ) -> Iterator[tuple[str, str]]:
        with write_transaction(self.db):
            row = self.db.execute(
                """SELECT u.username, u.role FROM app_sessions s JOIN app_users u
                   ON u.username = s.username WHERE s.token_hash = ? AND s.expires_at > ?""",
                (
                    _digest(token) if _TOKEN.fullmatch(token) else "",
                    _utc_string(datetime.now(UTC)),
                ),
            ).fetchone()
            actor, role = (None, None) if row is None else (row[0], row[1])
            allowed = role in _ROLES and (
                action in ("logout", "audit_history", "session", "status")
                or (action == "ids_research" and role in {"administrator", "operator"})
                or (
                    role == "administrator"
                    and (action in _ADMIN_ACTIONS or action in _UAV_SECURITY_ACTIONS)
                )
                or (
                    (
                        action in ("history", "live", "registry")
                        or (
                            action in _UAV_SECURITY_ACTIONS
                            and role == "operator"
                            and uav_id is not None
                        )
                    )
                    and (
                        role == "administrator"
                        or self.db.execute(
                            "SELECT 1 FROM uav_assignments WHERE username = ? AND uav_id = ?",
                            (actor, uav_id),
                        ).fetchone()
                        is not None
                    )
                )
            )
            if allowed and uav_id is not None:
                allowed = (
                    self.db.execute(
                        "SELECT 1 FROM uavs WHERE id = ?", (uav_id,)
                    ).fetchone()
                    is not None
                )
                if allowed and action == "live":
                    allowed = (
                        self.db.execute(
                            "SELECT 1 FROM suspended_uavs WHERE uav_id = ?", (uav_id,)
                        ).fetchone()
                        is None
                    )
            if allowed and row is not None:
                yield row[0], row[1]
            self._audit(
                actor,
                action,
                uav_id if uav_id and _LABEL.fullmatch(uav_id) else None,
                allowed,
            )
        if not allowed:
            if row is None:
                raise SessionExpired("Access denied")
            raise PermissionError("Access denied")

    def _user(self, username: str, password_hash: str, role: str) -> None:
        _check_label(username)
        if role not in _ROLES:
            raise ValueError("Invalid role")
        self.db.execute(
            "INSERT INTO app_users VALUES (?, ?, ?)", (username, password_hash, role)
        )

    def _audit(
        self, actor: str | None, action: str, resource: str | None, allowed: bool
    ) -> None:
        self.db.execute(
            "INSERT INTO identity_audit (at_utc, actor, action, resource, allowed) VALUES (?, ?, ?, ?, ?)",
            (_utc_string(datetime.now(UTC)), actor, action, resource, allowed),
        )


@contextmanager
def open_identity(path: Path) -> Iterator[Identity]:
    prepare_store(path)
    with open_database(path) as db:
        db.row_factory = sqlite3.Row
        yield Identity(db)


_FRESHNESS_MS = 15_000.0
_BATTERY_LOW_PCT = 20
_BATTERY_CRITICAL_PCT = 10


def _metric(row: dict[str, object], now: datetime) -> dict[str, object]:
    """Per-metric freshness from actual observation timestamps (no fabricated values)."""
    message_type = row.get("message_type")
    measured_fields = {
        "HEARTBEAT": ("armed", "mode", "mode_code"),
        "GLOBAL_POSITION_INT": (
            "lat_deg",
            "lon_deg",
            "altitude_msl_m",
            "altitude_home_m",
            "groundspeed_m_s",
        ),
        "SYS_STATUS": (
            "battery_voltage_v",
            "battery_current_a",
            "battery_remaining_pct",
        ),
        "BATTERY_STATUS": ("battery_current_a", "battery_remaining_pct"),
    }.get(message_type if isinstance(message_type, str) else "", ())
    measured = any(_is_measured(row.get(field)) for field in measured_fields)
    age_ms = _age_ms(row.get("received_at_utc"), now)
    if not measured or age_ms is None:
        freshness = "unavailable"
    elif age_ms < 0:
        freshness = "clock_mismatch"
    elif age_ms <= _FRESHNESS_MS:
        freshness = "fresh"
    else:
        freshness = "stale"
    return {
        **row,
        "age_ms": age_ms,
        "freshness": freshness,
    }


def _is_measured(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str) and value == "":
        return False
    return not (isinstance(value, float) and not math.isfinite(value))


def _age_ms(received: object, now: datetime) -> float | None:
    if not isinstance(received, str) or now.tzinfo is None or now.utcoffset() is None:
        return None
    try:
        observed = datetime.fromisoformat(received.replace("Z", "+00:00"))
        if observed.tzinfo is None or observed.utcoffset() is None:
            return None
        age_ms = (now - observed.astimezone(UTC)).total_seconds() * 1000
    except (TypeError, ValueError, OverflowError):
        return None
    return age_ms if math.isfinite(age_ms) else None


def _battery_state(row: dict[str, object] | None) -> str:
    """Read-only app warning; not a claim that ArduPilot failsafe has fired."""
    if not _battery_is_valid(row):
        return "unavailable"
    pct = row.get("battery_remaining_pct") if row is not None else None
    if not isinstance(pct, int) or isinstance(pct, bool):
        return "unavailable"
    if pct <= _BATTERY_CRITICAL_PCT:
        return "critical"
    if pct <= _BATTERY_LOW_PCT:
        return "low"
    return "ok"


def _battery_is_valid(row: dict[str, object] | None) -> bool:
    if row is None or row.get("freshness") != "fresh":
        return False
    pct = row.get("battery_remaining_pct")
    return isinstance(pct, int) and not isinstance(pct, bool) and 0 <= pct <= 100


def _observation_key(row: dict[str, object]) -> tuple[str, int]:
    row_id = row.get("id")
    return (
        str(row.get("received_at_utc") or ""),
        row_id if isinstance(row_id, int) and not isinstance(row_id, bool) else 0,
    )


def _page(limit: int, offset: int) -> tuple[int, int]:
    if type(limit) is not int or not 1 <= limit <= MAX_HISTORY_LIMIT:
        raise ValueError(f"Limit must be between 1 and {MAX_HISTORY_LIMIT}")
    if type(offset) is not int or not 0 <= offset < 1 << 63:
        raise ValueError("Offset must be a nonnegative SQLite integer")
    return limit, offset


def _export_page(limit: int | None, offset: int) -> None:
    if limit is not None and (type(limit) is not int or not 1 <= limit < 1 << 63):
        raise ValueError("Limit must be a positive SQLite integer")
    if type(offset) is not int or not 0 <= offset < 1 << 63:
        raise ValueError("Offset must be a nonnegative SQLite integer")


def _records(cursor: sqlite3.Cursor) -> list[dict[str, object]]:
    return [dict(row) for row in cursor]


def _csv(cursor: sqlite3.Cursor) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(column[0] for column in cursor.description)
    for row in cursor:
        writer.writerow(
            "'" + value
            if isinstance(value, str)
            and (
                value.startswith(("\t", "\r", "\n"))
                or value.lstrip().startswith(("=", "+", "-", "@"))
            )
            else value
            for value in row
        )
    return output.getvalue()


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _check_label(value: str) -> None:
    if _LABEL.fullmatch(value) is None:
        raise ValueError("Invalid account or UAV identifier")


def _password_hash(password: str) -> str:
    if not 12 <= len(password) <= 256:
        raise ValueError("Password must contain 12 to 256 characters")
    return Argon2id(
        salt=token_bytes(16), length=32, iterations=2, lanes=1, memory_cost=19456
    ).derive_phc_encoded(password.encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Provision the first local administrator"
    )
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    password = getpass("Initial administrator password: ")
    if password != getpass("Repeat password: "):
        parser.error("Passwords differ")
    with open_identity(args.runtime_dir) as identity:
        identity.bootstrap(args.username, password)
