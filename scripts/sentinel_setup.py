"""Provision and check private state for the portable launch commands."""

import sqlite3
import ssl
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ec import (
    EllipticCurvePrivateKey,
    EllipticCurvePublicKey,
)

from sentinel_uav.ml.anomaly import load_anomaly_model, train_synthetic
from sentinel_uav.secure.pki import (
    _make_directory,
    _private,
    _write,
    browser_credentials,
    client_context,
    initialize_browser_https,
    load_signing_key,
    server_context,
)

SYNTHETIC_ARTIFACTS = (
    "synthetic-anomaly.json",
    "synthetic-anomaly.joblib",
    "synthetic-metrics.json",
)


def read_one(runtime: Path, sql: str, parameters: tuple[object, ...] = ()) -> Any:
    uri = (runtime / "sentinel.sqlite3").as_uri()
    with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=1)) as db:
        return db.execute(sql, parameters).fetchone()


def setup_lab(runtime: Path, profile: str) -> None:
    database = runtime / "sentinel.sqlite3"
    if not database.is_file():
        subprocess.run(
            [
                sys.executable, "-m", "sentinel_uav.secure", "admin", "init",
                "--runtime-dir", str(runtime), "--profile", profile,
            ],
            check=True,
        )
    check_registration(runtime, profile)
    if not read_one(runtime, "SELECT 1 FROM app_users LIMIT 1"):
        if not sys.stdin.isatty():
            raise RuntimeError("Run setup in a terminal to set the initial administrator password.")
        subprocess.run(
            [
                sys.executable, "-m", "sentinel_uav.identity", "--runtime-dir",
                str(runtime), "--username", "admin",
            ],
            check=True,
        )
    if not (runtime / "browser-pki").exists():
        with TemporaryDirectory(prefix=".browser-init-", dir=runtime) as staging:
            temp = Path(staging)
            initialize_browser_https(temp)
            pki = temp / "browser-pki"
            create_browser_crl(pki)
            pki.rename(runtime / "browser-pki")
    browser_context(runtime)
    for name in ("ca.pem", "browser-ca.crl"):
        public_file = runtime / "browser-pki" / name
        print(f"SHA-256 {sha256(public_file.read_bytes()).hexdigest()}  {public_file}")


def check_registration(runtime: Path, profile: str) -> None:
    _private(runtime, directory=True)
    gateway_cert = _private(runtime / "pki" / "gateway.pem")
    fingerprint = x509.load_pem_x509_certificate(gateway_cert.read_bytes()).fingerprint(
        hashes.SHA256()
    ).hex()
    registration = read_one(
        runtime,
        """SELECT profile, revoked_at_utc, key_id FROM gateway_registrations
           WHERE gateway_id = 'sitl-gateway' AND fingerprint = ?""",
        (fingerprint,),
    )
    if registration is None or registration[:2] != (profile, None):
        raise RuntimeError(f"This runtime needs an active {profile} gateway registration.")
    if profile == "sitl-signed":
        load_signing_key(runtime, registration[2])
    for name in ("gateway", "server"):
        cert = x509.load_pem_x509_certificate((runtime / "pki" / f"{name}.pem").read_bytes())
        if not cert.not_valid_before_utc <= datetime.now(UTC) < cert.not_valid_after_utc:
            raise RuntimeError(f"The mTLS {name} certificate needs renewal. See docs/THREAT_MODEL.md.")
    server_context(runtime)
    client_context(runtime)


def create_browser_crl(pki: Path) -> None:
    """Issue the first revocation list for a newly created browser-only CA."""
    ca = x509.load_pem_x509_certificate((pki / "ca.pem").read_bytes())
    key = serialization.load_pem_private_key((pki / "ca.key").read_bytes(), None)
    if not isinstance(key, EllipticCurvePrivateKey) or key.public_key() != ca.public_key():
        raise ValueError("The browser CA key does not match its certificate.")
    now = datetime.now(UTC)
    crl = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(ca.subject)
        .last_update(max(now - timedelta(minutes=5), ca.not_valid_before_utc))
        .next_update(ca.not_valid_after_utc)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
        .add_extension(x509.CRLNumber(1), False)
        .sign(key, hashes.SHA256())
    )
    _write(pki / "browser-ca.crl", crl.public_bytes(serialization.Encoding.DER))


def browser_context(runtime: Path) -> ssl.SSLContext:
    leaf, _ = browser_credentials(runtime)
    directory = leaf.parent
    ca_pem = _private(directory / "ca.pem").read_bytes()
    ca = x509.load_pem_x509_certificate(ca_pem)
    cert = x509.load_pem_x509_certificate(leaf.read_bytes())
    now = datetime.now(UTC)
    if not ca.not_valid_before_utc <= now < ca.not_valid_after_utc or not (
        cert.not_valid_before_utc <= now < cert.not_valid_after_utc
    ):
        raise RuntimeError("The browser certificate or CA needs renewal. See docs/BROWSER_HTTPS.md.")
    cert.verify_directly_issued_by(ca)
    crl_path = directory / "browser-ca.crl"
    if not crl_path.is_file():
        raise RuntimeError("The browser CRL is missing. See docs/BROWSER_HTTPS.md.")
    crl = x509.load_der_x509_crl(_private(crl_path).read_bytes())
    key = ca.public_key()
    if (
        not isinstance(key, EllipticCurvePublicKey)
        or crl.issuer != ca.subject
        or not crl.is_signature_valid(key)
        or crl.next_update_utc is None
        or not crl.last_update_utc <= now < crl.next_update_utc
        or crl.get_revoked_certificate_by_serial_number(cert.serial_number) is not None
    ):
        raise RuntimeError("The browser revocation list or leaf is invalid. See docs/BROWSER_HTTPS.md.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca_pem.decode("ascii"))
    return context


def setup_models(models: Path) -> None:
    if load_anomaly_model(models, "synthetic") is not None:
        print(f"Reusing the compatible synthetic model in {models}")
        return
    if any((models / name).exists() or (models / name).is_symlink() for name in SYNTHETIC_ARTIFACTS):
        raise RuntimeError(
            f"Existing synthetic artifacts in {models} are incomplete or incompatible. "
            "They were preserved. Set SENTINEL_MODELS_DIR to a new directory."
        )
    _make_directory(models, exists_ok=True)
    print(f"Training the bundled synthetic baseline once in {models}", flush=True)
    train_synthetic(models)
    if load_anomaly_model(models, "synthetic") is None:
        raise RuntimeError("The generated synthetic model failed its compatibility check.")
