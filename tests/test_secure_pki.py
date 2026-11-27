import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from sentinel_uav.secure.pki import (
    client_context,
    create_signing_key,
    initialize_lab,
    load_signing_key,
    rotate_client_certificate,
    server_context,
)

pytestmark = pytest.mark.transport


@pytest.fixture
def lab(tmp_path: Path) -> Path:
    state = tmp_path / "lab"
    initialize_lab(state, signed=True)
    return state


def _handshake(
    server: ssl.SSLContext, client: ssl.SSLContext, hostname: str = "127.0.0.1"
) -> tuple[str | None, bytes]:
    left, right = socket.socketpair()
    with left, right, ThreadPoolExecutor(max_workers=1) as pool:
        left.settimeout(3)
        right.settimeout(3)

        def accept() -> bytes:
            with server.wrap_socket(left, server_side=True) as stream:
                assert stream.version() == "TLSv1.3"
                peer = stream.getpeercert(binary_form=True)
                stream.sendall(b"1")
                return peer

        completed = pool.submit(accept)
        with client.wrap_socket(right, server_hostname=hostname) as stream:
            acknowledgement = stream.recv(1)
            peer = completed.result()
            assert acknowledgement == b"1"
            return stream.version(), peer


def test_provisions_separate_keys_and_verified_tls13(lab: Path) -> None:
    assert (lab / "authority" / "ca.key").is_file()
    assert not (lab / "pki" / "ca.key").exists()
    leaf = x509.load_pem_x509_certificate((lab / "pki" / "gateway.pem").read_bytes())
    assert (
        timedelta(days=29)
        < leaf.not_valid_after_utc - datetime.now(UTC)
        <= timedelta(days=30)
    )
    version, peer = _handshake(server_context(lab), client_context(lab))
    assert version == "TLSv1.3"
    assert x509.load_der_x509_certificate(peer).fingerprint(
        hashes.SHA256()
    ) == leaf.fingerprint(hashes.SHA256())
    assert "MAV2_POSITION 2" in (lab / "sitl" / "phase3.parm").read_text(
        encoding="ascii"
    )


def test_sitl_params_include_mavlink2_and_finite_armed_battery_policy(lab: Path) -> None:
    params = dict(
        line.split(b" ", 1)
        for line in (lab / "sitl" / "phase3.parm").read_bytes().splitlines()
        if line and not line.startswith(b"#")
    )
    assert params[b"SERIAL0_PROTOCOL"] == b"2"
    assert params[b"SERIAL1_PROTOCOL"] == b"2"
    assert params[b"SERIAL2_PROTOCOL"] == b"2"
    assert params[b"BATT_MONITOR"] == b"4"
    assert params[b"BATT_CAPACITY"] == b"3300"
    assert params[b"SIM_BATT_CAP_AH"] == b"3.3"
    assert params[b"SIM_BATT_VOLTAGE"] == b"12.6"
    assert params[b"BATT_LOW_VOLT"] == b"10.5"
    assert params[b"BATT_CRT_VOLT"] == b"9.5"
    assert params[b"BATT_LOW_MAH"] == b"660"
    assert params[b"BATT_CRT_MAH"] == b"330"
    assert params[b"BATT_LOW_TIMER"] == b"10"
    assert params[b"BATT_FS_LOW_ACT"] == b"1"
    assert params[b"BATT_FS_CRT_ACT"] == b"1"
    assert params[b"BATT_ARM_VOLT"] == b"11.0"
    assert params[b"BATT_ARM_MAH"] == b"330"
    assert params[b"SIM_BATT_CAP_AH"] != b"0"


def test_refuses_client_without_certificate_and_wrong_host(lab: Path) -> None:
    no_leaf = ssl.create_default_context(cafile=str(lab / "pki" / "ca.pem"))
    with pytest.raises(ssl.SSLError):
        _handshake(server_context(lab), no_leaf)
    with pytest.raises(ssl.SSLError):
        _handshake(server_context(lab), client_context(lab), "127.0.0.2")


def test_refuses_client_issued_by_a_different_ca(lab: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    initialize_lab(other, signed=False)
    client = ssl.create_default_context(cafile=str(lab / "pki" / "ca.pem"))
    client.load_cert_chain(other / "pki" / "gateway.pem", other / "pki" / "gateway.key")
    with pytest.raises(ssl.SSLError):
        _handshake(server_context(lab), client)


def test_refuses_an_expired_client_leaf_issued_by_the_local_ca(lab: Path) -> None:
    gateway = lab / "pki" / "gateway.pem"
    existing = x509.load_pem_x509_certificate(gateway.read_bytes())
    ca_key = serialization.load_pem_private_key(
        (lab / "authority" / "ca.key").read_bytes(), None
    )
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(existing.subject)
        .issuer_name(existing.issuer)
        .public_key(existing.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now - timedelta(days=1))
    )
    for extension in existing.extensions:
        builder = builder.add_extension(extension.value, critical=extension.critical)
    expired = builder.sign(ca_key, hashes.SHA256())
    gateway.write_bytes(expired.public_bytes(serialization.Encoding.PEM))
    with pytest.raises(ssl.SSLError):
        _handshake(server_context(lab), client_context(lab))


def test_client_rotation_preserves_server_and_changes_gateway_fingerprint(
    lab: Path,
) -> None:
    version, old_cert = _handshake(server_context(lab), client_context(lab))
    assert version == "TLSv1.3"
    old_server = (lab / "pki" / "server.pem").read_bytes()
    fingerprint, expires = rotate_client_certificate(lab)
    _, new_cert = _handshake(server_context(lab), client_context(lab))
    assert new_cert != old_cert
    parsed = x509.load_der_x509_certificate(new_cert)
    assert fingerprint == parsed.fingerprint(hashes.SHA256()).hex()
    assert expires == parsed.not_valid_after_utc
    assert (lab / "pki" / "server.pem").read_bytes() == old_server


def test_signing_keys_use_unique_generations_and_validate_paths(lab: Path) -> None:
    (original,) = (lab / "signing").glob("*.key")
    new_id = create_signing_key(lab)
    assert len(load_signing_key(lab, new_id)) == 32
    assert load_signing_key(lab, new_id) != load_signing_key(lab, original.stem)
    with pytest.raises(ValueError):
        load_signing_key(lab, "../authority/ca")
    with pytest.raises(FileExistsError):
        initialize_lab(lab, signed=False)
    with pytest.raises(ValueError, match="OneDrive"):
        initialize_lab(lab.parent / "OneDrive" / "lab", signed=True)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission mode check")
def test_signing_does_not_load_a_group_readable_key(lab: Path) -> None:
    (key,) = (lab / "signing").glob("*.key")
    assert key.stat().st_mode & 0o777 == 0o600
    key.chmod(0o640)
    with pytest.raises(PermissionError):
        load_signing_key(lab, key.stem)
