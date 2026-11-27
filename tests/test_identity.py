from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from sentinel_uav.database import initialize_database, open_database
from sentinel_uav.identity import _battery_state, _metric, open_identity
from sentinel_uav.secure.model import Record, Registration
from sentinel_uav.secure.store import open_secure_store
from sentinel_uav.telemetry.store import MIGRATIONS

pytestmark = pytest.mark.identity
PASSWORD = "academic-fixture-password"


def test_metric_freshness_preserves_values_and_distinguishes_missing() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    observed = now - timedelta(seconds=5)
    timestamp = observed.isoformat().replace("+00:00", "Z")

    def row(**overrides: object) -> dict[str, object]:
        return {
            "message_type": "GLOBAL_POSITION_INT",
            "received_at_utc": timestamp,
            "lat_deg": 1.0,
            "lon_deg": 2.0,
            "altitude_msl_m": 3.0,
            "altitude_home_m": 4.0,
            "groundspeed_m_s": 5.0,
            "source_boot_ms": 6,
            **overrides,
        }

    assert _metric(row(), now)["freshness"] == "fresh"
    assert _metric(row(), now)["age_ms"] == 5000.0
    assert _metric(row(altitude_home_m=0), now)["freshness"] == "fresh"
    assert _metric(row(altitude_home_m=None), now)["freshness"] == "fresh"
    assert _metric(row(altitude_home_m=None, lat_deg=None, lon_deg=None, altitude_msl_m=None, groundspeed_m_s=None), now)["freshness"] == "unavailable"
    assert _metric(row(source_boot_ms=6, lat_deg=None, lon_deg=None, altitude_msl_m=None, altitude_home_m=None, groundspeed_m_s=None), now)["freshness"] == "unavailable"
    assert _metric(row(received_at_utc=(now + timedelta(milliseconds=1)).isoformat().replace("+00:00", "Z")), now)["freshness"] == "clock_mismatch"
    assert _metric(row(received_at_utc=(now - timedelta(seconds=16)).isoformat()), now)["freshness"] == "stale"
    assert _metric(row(received_at_utc="not-a-timestamp"), now)["freshness"] == "unavailable"
    assert _metric(row(received_at_utc=observed.replace(tzinfo=None).isoformat()), now)["freshness"] == "unavailable"
    assert _metric(row(received_at_utc=None), now)["freshness"] == "unavailable"


def test_metric_freshness_preserves_zero_and_false_measurements() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    timestamp = now.isoformat()
    heartbeat = _metric({"message_type": "HEARTBEAT", "received_at_utc": timestamp, "armed": False, "mode": "STABILIZE", "mode_code": 0}, now)
    status = _metric({"message_type": "SYS_STATUS", "received_at_utc": timestamp, "battery_voltage_v": 0.0, "battery_current_a": 0.0, "battery_remaining_pct": 0}, now)
    assert heartbeat["freshness"] == "fresh"
    assert heartbeat["armed"] is False
    assert heartbeat["mode_code"] == 0
    assert status["freshness"] == "fresh"
    assert status["battery_remaining_pct"] == 0


def test_battery_state_requires_fresh_valid_observation() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    timestamp = now.isoformat()

    def battery(pct: object, *, freshness: str = "fresh") -> dict[str, object]:
        return {"message_type": "SYS_STATUS", "received_at_utc": timestamp, "battery_remaining_pct": pct, "freshness": freshness}

    assert _battery_state(battery(0)) == "critical"
    assert _battery_state(battery(10)) == "critical"
    assert _battery_state(battery(20)) == "low"
    assert _battery_state(battery(100)) == "ok"
    assert _battery_state(battery(50, freshness="stale")) == "unavailable"
    assert _battery_state(battery(50, freshness="unavailable")) == "unavailable"
    assert _battery_state(battery(None)) == "unavailable"
    assert _battery_state(battery(True)) == "unavailable"
    assert _battery_state(battery(101)) == "unavailable"
    assert _battery_state(None) == "unavailable"


def test_empty_run_reports_unavailable_battery(tmp_path: Path) -> None:
    with open_identity(tmp_path) as service:
        service.bootstrap("admin", PASSWORD)
        token = service.login("admin", PASSWORD)
        service.register_uav(token, "copter")
        snapshot = service.telemetry_snapshot(token, "copter")
    assert snapshot["latest"] is None
    assert snapshot["metrics"] == {}
    assert snapshot["battery_state"] == "unavailable"


def test_login_logout_expiry_and_audit(tmp_path: Path) -> None:
    with open_identity(tmp_path) as service:
        service.bootstrap("admin", PASSWORD)
        with pytest.raises(ValueError, match="already"):
            service.bootstrap("another", PASSWORD)
        for name in ("admin", "unknown"):
            with pytest.raises(PermissionError, match="Invalid credentials"):
                service.login(name, "bad")
        token = service.login("admin", PASSWORD)
        assert (
            service.db.execute("SELECT password_hash FROM app_users")
            .fetchone()[0]
            .startswith("$argon2id$")
        )
        assert (
            service.db.execute("SELECT token_hash FROM app_sessions").fetchone()[0]
            != token
        )
        service.logout(token)
        with pytest.raises(PermissionError):
            service.register_uav(token, "denied")
        token = service.login("admin", PASSWORD)
        service.db.execute(
            "UPDATE app_sessions SET expires_at = '2000-01-01T00:00:00Z'"
        )
        with pytest.raises(PermissionError):
            service.register_uav(token, "denied")
        assert (
            service.db.execute(
                "SELECT COUNT(*) FROM identity_audit WHERE allowed=0"
            ).fetchone()[0]
            == 4
        )


def test_roles_assignments_and_suspension_on_existing_gateway_run(
    tmp_path: Path,
) -> None:
    initialize_database(tmp_path, migrations=MIGRATIONS[:2])
    with open_database(tmp_path) as db:
        db.execute("INSERT INTO uavs VALUES ('old', 'Existing UAV')")
    now = datetime.now(UTC)
    reg = Registration(
        "gw", "old", "a" * 64, "sitl-signed", now + timedelta(hours=1), 1, 1, 1, "key"
    )
    run_id = str(uuid4())
    with open_identity(tmp_path) as service, open_secure_store(tmp_path) as gateway:
        service.bootstrap("admin", PASSWORD)
        admin = service.login("admin", PASSWORD)
        service.register_uav(admin, "other")
        for role in ("operator", "viewer"):
            service.register_user(admin, role, PASSWORD, role)
            token = service.login(role, PASSWORD)
            with pytest.raises(PermissionError):
                service.observations(token, "old")
            service.assign_uav(admin, "old", role)
            assert service.observations(token, "old") == []
            with pytest.raises(PermissionError):
                service.observations(token, "other")
            with pytest.raises(PermissionError):
                service.suspend_uav(token, "old")
        gateway.register(reg)
        assert gateway.hello(reg.fingerprint, run_id, now).status == "ready"
        service.suspend_uav(admin, "old")
        with pytest.raises(PermissionError):
            service.observations(admin, "old", live=True)
        assert service.observations(admin, "old") == []
        assert gateway.hello(reg.fingerprint, run_id, now).status == "rejected"

        def unexpected_verification(*_args: object) -> None:
            pytest.fail("A suspended UAV reached verification")

        assert (
            gateway.accept(
                reg.fingerprint,
                Record(run_id, 1, now, frame=b"fixture"),
                "d" * 64,
                now,
                unexpected_verification,
            ).status
            == "rejected"
        )
