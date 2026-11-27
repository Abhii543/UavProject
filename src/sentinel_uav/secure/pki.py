"""Protect lab keys and configure mutually authenticated TLS endpoints."""

import csv
import ipaddress
import os
import re
import secrets
import ssl
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from uuid import UUID, uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from sentinel_uav.runtime import resolve_runtime_directory

_CA_VALIDITY = timedelta(days=365)
_LEAF_VALIDITY = timedelta(days=30)
_SITL_PARAMS = (
    # MAVLink 2 on all used serial ports. SERIAL2_PROTOCOL defaults to MAVLink2;
    # set it explicitly for the authenticated MAVProxy console (serial2 -> UDP 14551).
    b"SERIAL0_PROTOCOL 2\nSERIAL1_PROTOCOL 2\nSERIAL2_PROTOCOL 2\n"
    b"MAV2_POSITION 2\nMAV2_EXT_STAT 2\nMAV2_EXTRA3 2\n"
)


def initialize_lab(
    runtime_dir: Path, *, signed: bool
) -> tuple[str, datetime, str | None]:
    """Create a new local CA, endpoint credentials and optional SITL key."""
    root = _make_directory(resolve_runtime_directory(runtime_dir), exists_ok=True)
    directories = tuple(root / name for name in ("authority", "pki", "signing", "sitl"))
    if any(path.exists() or path.is_symlink() for path in directories):
        raise FileExistsError("Secure lab state already exists")
    for path in directories:
        _make_directory(path)

    ca_key, ca = _make_ca()
    _write(root / "authority" / "ca.key", _key_bytes(ca_key))
    _write(root / "pki" / "ca.pem", ca.public_bytes(serialization.Encoding.PEM))
    _issue_leaf(root / "pki", ca_key, ca, name="server")
    client = _issue_leaf(root / "pki", ca_key, ca, name="gateway")
    battery = Path(__file__).with_name("sitl-battery.parm").read_bytes()
    _write(root / "sitl" / "phase3.parm", _SITL_PARAMS + battery)
    key_id = create_signing_key(root) if signed else None
    return client.fingerprint(hashes.SHA256()).hex(), client.not_valid_after_utc, key_id


def server_context(runtime_dir: Path) -> ssl.SSLContext:
    """Accept only clients authenticated under this lab's local CA."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.verify_mode = ssl.CERT_REQUIRED
    context.num_tickets = 0
    return _configure_tls(context, runtime_dir, "server")


def initialize_browser_https(runtime_dir: Path) -> Path:
    """Create a separate, private browser HTTPS CA and loopback leaf."""
    directory = _make_directory(_runtime_root(runtime_dir) / "browser-pki")
    ca_key, ca = _make_ca("Sentinel browser HTTPS CA")
    _write(directory / "ca.key", _key_bytes(ca_key))
    ca_path = directory / "ca.pem"
    _write(ca_path, ca.public_bytes(serialization.Encoding.PEM))
    _issue_leaf(directory, ca_key, ca, name="browser")
    return ca_path


def browser_credentials(runtime_dir: Path) -> tuple[Path, Path]:
    directory = _private(_runtime_root(runtime_dir) / "browser-pki", directory=True)
    return _private(directory / "browser.pem"), _private(directory / "browser.key")


def client_context(runtime_dir: Path) -> ssl.SSLContext:
    """Require the local CA and a verified server name or IP SAN."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.hostname_checks_common_name = False
    return _configure_tls(context, runtime_dir, "gateway")


def rotate_client_certificate(runtime_dir: Path) -> tuple[str, datetime]:
    """Issue a fresh gateway certificate. Call with the lab stopped."""
    root = _runtime_root(runtime_dir)
    pki = _private(root / "pki", directory=True)
    authority = _private(root / "authority", directory=True)
    ca = x509.load_pem_x509_certificate(_private(pki / "ca.pem").read_bytes())
    key = serialization.load_pem_private_key(
        _private(authority / "ca.key").read_bytes(), None
    )
    if (
        not isinstance(key, ec.EllipticCurvePrivateKey)
        or key.public_key() != ca.public_key()
    ):
        raise ValueError("Local CA key does not match the CA certificate")
    client = _issue_leaf(pki, key, ca, name="gateway", replace=True)
    return client.fingerprint(hashes.SHA256()).hex(), client.not_valid_after_utc


def create_signing_key(runtime_dir: Path) -> str:
    """Write a new, independent MAVLink signing key generation."""
    root = _runtime_root(runtime_dir)
    signing = _private(root / "signing", directory=True)
    key_id = str(uuid4())
    _write(signing / f"{key_id}.key", secrets.token_bytes(32))
    return key_id


def load_signing_key(runtime_dir: Path, key_id: str) -> bytes:
    """Load the registered key generation from private local storage."""
    if str(UUID(key_id)) != key_id:
        raise ValueError("Invalid signing key generation")
    root = _runtime_root(runtime_dir)
    signing = _private(root / "signing", directory=True)
    key = _private(signing / f"{key_id}.key").read_bytes()
    if len(key) != 32:
        raise ValueError("Invalid MAVLink signing key length")
    return key


def _configure_tls(
    context: ssl.SSLContext, runtime_dir: Path, name: str
) -> ssl.SSLContext:
    if not ssl.HAS_TLSv1_3:
        raise RuntimeError("The Python TLS library must support TLS 1.3")
    pki = _private(_runtime_root(runtime_dir) / "pki", directory=True)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.load_verify_locations(cafile=str(_private(pki / "ca.pem")))
    context.load_cert_chain(
        _private(pki / f"{name}.pem"), _private(pki / f"{name}.key")
    )
    return context


def _make_ca(
    common_name: str = "Sentinel Phase 3 lab CA",
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, common_name)]
    )
    now = datetime.now(UTC).replace(microsecond=0)
    cert = (
        _certificate(name, name, key, now, now + _CA_VALIDITY)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(ca=True), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _issue_leaf(
    pki: Path,
    ca_key: ec.EllipticCurvePrivateKey,
    ca: x509.Certificate,
    *,
    name: str,
    replace: bool = False,
) -> x509.Certificate:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC).replace(microsecond=0)
    expiry = min(now + _LEAF_VALIDITY, ca.not_valid_after_utc)
    if not ca.not_valid_before_utc <= now < expiry:
        raise ValueError("Local CA is outside its validity period")
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Sentinel {name}")])
    is_server = name in ("server", "browser")
    usage = (
        ExtendedKeyUsageOID.SERVER_AUTH
        if is_server
        else ExtendedKeyUsageOID.CLIENT_AUTH
    )
    builder = (
        _certificate(subject, ca.subject, key, now, expiry)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(ca=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
    )
    if is_server:
        names: list[x509.GeneralName] = [
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))
        ]
        if name == "browser":
            names.append(x509.DNSName("localhost"))
        builder = builder.add_extension(
            x509.SubjectAlternativeName(names),
            critical=False,
        )
    certificate = builder.sign(ca_key, hashes.SHA256())
    _write(pki / f"{name}.key", _key_bytes(key), replace=replace)
    _write(
        pki / f"{name}.pem",
        certificate.public_bytes(serialization.Encoding.PEM),
        replace=replace,
    )
    return certificate


def _certificate(
    subject: x509.Name,
    issuer: x509.Name,
    key: ec.EllipticCurvePrivateKey,
    now: datetime,
    expiry: datetime,
) -> x509.CertificateBuilder:
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(expiry)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
    )


def _key_usage(*, ca: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not ca,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=ca,
        crl_sign=ca,
        encipher_only=False,
        decipher_only=False,
    )


def _key_bytes(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _runtime_root(path: Path) -> Path:
    return _private(resolve_runtime_directory(path), directory=True)


def _make_directory(path: Path, *, exists_ok: bool = False) -> Path:
    try:
        path.mkdir(mode=0o700, parents=exists_ok)
    except FileExistsError:
        if not exists_ok:
            raise
    else:
        if sys.platform == "win32":
            _protect_windows(path, directory=True)
    return _private(path, directory=True)


def _write(path: Path, data: bytes, *, replace: bool = False) -> None:
    target = path
    if replace:
        _private(path)
        target = path.with_name(f".{path.name}-{uuid4().hex}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(target, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            if sys.platform == "win32":
                _protect_windows(target, directory=False)
            _private(target)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            target.replace(path)
    finally:
        if replace:
            target.unlink(missing_ok=True)


def _private(path: Path, *, directory: bool = False) -> Path:
    info = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected_type(info.st_mode)
        or (not directory and info.st_nlink != 1)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise PermissionError("Secure lab files must be ordinary local paths")
    if sys.platform == "win32":
        _check_windows_access(path)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Secure lab paths must be accessible only to their owner")
    return path


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    @cache
    def _windows_sid() -> str:
        whoami = Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe"
        try:
            answer = subprocess.run(
                [str(whoami), "/user", "/fo", "csv", "/nh"],
                check=True,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
            )
            _, sid = next(csv.reader(answer.stdout.splitlines()))
            if not re.fullmatch(r"S-1-\d+(?:-\d+)+", sid):
                raise ValueError("Unexpected security identifier")
        except (
            OSError,
            subprocess.SubprocessError,
            StopIteration,
            ValueError,
        ) as error:
            raise PermissionError(
                "Cannot determine the Windows credential owner"
            ) from error
        return sid

    def _protect_windows(path: Path, *, directory: bool) -> None:
        icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
        access = "(OI)(CI)F" if directory else "F"
        try:
            subprocess.run(
                [
                    str(icacls),
                    str(path),
                    "/inheritance:r",
                    "/grant:r",
                    f"*{_windows_sid()}:{access}",
                ],
                check=True,
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise PermissionError("Cannot protect a Windows credential path") from error

    @cache
    def _windows_libraries() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
        security = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        security.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        security.GetNamedSecurityInfoW.restype = wintypes.DWORD
        security.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPWSTR),
            ctypes.c_void_p,
        ]
        security.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = (
            wintypes.BOOL
        )
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p
        return security, kernel

    def _check_windows_access(path: Path) -> None:
        security, kernel = _windows_libraries()
        descriptor = ctypes.c_void_p()
        string = wintypes.LPWSTR()
        # SE_FILE_OBJECT (1), OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION (5).
        if security.GetNamedSecurityInfoW(
            str(path), 1, 5, None, None, None, None, ctypes.byref(descriptor)
        ):
            raise PermissionError("Cannot read the Windows credential access list")
        try:
            if not security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, 1, 5, ctypes.byref(string), None
            ):
                raise PermissionError(
                    "Cannot inspect the Windows credential access list"
                )
            sddl = string.value or ""
        finally:
            if string:
                kernel.LocalFree(string)
            kernel.LocalFree(descriptor)

        sid = _windows_sid()
        prefix = f"O:{sid}D:"
        # Administrators and SYSTEM already have host-level access. Owner Rights
        # (OW) represents the verified owner and is used by restricted Windows hosts.
        trusted = {"SY", "BA", "OW", "S-1-5-18", "S-1-5-32-544", "S-1-3-4", sid}
        dacl = sddl.removeprefix(prefix)
        if not sddl.startswith(prefix) or not re.fullmatch(
            r"(?:P|AI|AR)*(?:\([^()]+\))+", dacl
        ):
            raise PermissionError("Windows credentials require a private access list")
        for ace in re.findall(r"\(([^()]+)\)", dacl):
            fields = ace.split(";")
            if len(fields) != 6 or fields[0] != "A" or fields[5] not in trusted:
                raise PermissionError("Windows credential access is too broad")
