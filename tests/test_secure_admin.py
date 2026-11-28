from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from sentinel_uav.secure import __main__ as cli
from sentinel_uav.secure.model import Registration
from sentinel_uav.secure.store import open_secure_store

pytestmark = pytest.mark.transport


def test_demonstration_timing_is_restricted_to_synthetic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([
        "gateway", "--runtime-dir", str(tmp_path), "--profile", "sitl-signed",
        "--demo-traffic", "interruption",
    ]) == 1
    assert "requires the synthetic gateway profile" in capsys.readouterr().err


def test_init_applies_private_path_before_opening_database(tmp_path: Path) -> None:
    runtime = tmp_path / "lab"
    args = ["admin", "init", "--runtime-dir", str(runtime)]

    assert cli.main(args) == 0
    with open_secure_store(runtime) as store:
        reg = store.enrollment("sitl-gateway")
        assert reg is not None and reg.key_id
    assert (runtime / "sitl" / "phase3.parm").is_file()
    assert (runtime / "pki" / "ca.pem").is_file()
    assert not (runtime / "pki" / "ca.key").exists()
    assert cli.main(args) == 1
    with open_secure_store(runtime) as store:
        assert store.enrollment("sitl-gateway") == reg


def test_signing_rotation_activates_new_key_and_client_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / "lab"
    options = ["--runtime-dir", str(runtime)]
    assert cli.main(["admin", "init", *options]) == 0
    with open_secure_store(runtime) as store:
        before = store.enrollment("sitl-gateway")
        assert before is not None

    installed: list[str | None] = []

    def provision(path: Path, registration: Registration, key: bytes) -> None:
        assert path == runtime.resolve()
        assert len(key) == 32
        installed.append(registration.key_id)

    monkeypatch.setattr(cli, "provision_sitl", provision)
    assert cli.main(["admin", "rotate-signing", *options]) == 0
    with open_secure_store(runtime) as store:
        after = store.enrollment("sitl-gateway")
        assert after is not None
        assert [after.key_id] == installed
        assert after.key_id != before.key_id and after.fingerprint != before.fingerprint
        run_id = str(uuid4())
        now = datetime.now(UTC)
        assert store.hello(before.fingerprint, run_id, now).status == "rejected"
        assert store.hello(after.fingerprint, run_id, now).status == "ready"
