from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from sentinel_uav.database import initialize_database, open_database
from sentinel_uav.identity import open_identity
from sentinel_uav.secure.model import Record, Registration
from sentinel_uav.secure.store import open_secure_store
from sentinel_uav.telemetry.store import MIGRATIONS

pytestmark = pytest.mark.identity
PASSWORD = "academic-fixture-password"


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
