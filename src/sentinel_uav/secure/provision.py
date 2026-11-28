"""Install one signing key on the pinned SITL binary over its private Unix socket."""

import os
import socket
import stat
import struct
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.model import Record, Registration, Reject
from sentinel_uav.secure.verifier import signing_ticks, verify
from sentinel_uav.telemetry.decoder import decode_datagram


def provision_sitl(runtime_dir: Path, registration: Registration, key: bytes) -> None:
    """Use the dedicated local SITL provisioning endpoint once, with no frame logging."""
    if sys.platform != "linux":
        raise RuntimeError("SITL signing provisioning requires Linux")
    if (
        registration.profile != "sitl-signed"
        or registration.key_id is None
        or len(key) != 32
    ):
        raise RuntimeError(
            "SITL provisioning requires a signed registration and a 32-byte key"
        )

    state = resolve_runtime_directory(runtime_dir) / "sitl"
    endpoint = state / "phase3-provision.sock"
    info = state.lstat()
    uid = os.geteuid()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise RuntimeError("SITL provisioning requires a private simulator directory")
    info = endpoint.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != uid:
        raise RuntimeError("SITL provisioning requires the local simulator socket")

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(5.0)
        channel.connect(str(endpoint))
        peer_credentials = struct.Struct("@iII")
        peer = channel.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, peer_credentials.size
        )
        pid, peer_uid, _ = peer_credentials.unpack(peer)
        expected = (
            Path.home() / "src" / "ardupilot" / "build" / "sitl" / "bin" / "arducopter"
        )
        configured = os.environ.get("SENTINEL_SITL_PROVISION_BINARY")
        if configured:
            expected = Path(configured)
        if (
            pid <= 0
            or peer_uid != uid
            or not expected.is_absolute()
            or Path(f"/proc/{pid}/exe").resolve(strict=True)
            != expected.resolve(strict=True)
        ):
            raise RuntimeError(
                "SITL provisioning peer is not the configured local simulator"
            )
        _exchange(channel, registration, key, monotonic() + 15.0)


class _SocketWriter:
    def __init__(self, channel: socket.socket) -> None:
        self._channel = channel

    def write(self, data: bytes) -> int:
        self._channel.sendall(data)
        return len(data)


def _exchange(
    channel: socket.socket, registration: Registration, key: bytes, deadline: float
) -> None:
    target = replace(registration, link_id=0)
    heartbeats = _heartbeats(channel, deadline)
    for raw in heartbeats:
        now = datetime.now(UTC)
        decoded = decode_datagram(raw, now, target.system_id, target.component_id)
        if not decoded.frames:
            continue
        if decoded.frames[0].observation.armed is not False:
            raise RuntimeError("SITL simulator must be disarmed before provisioning")
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise RuntimeError("SITL provisioning timed out before sending the key")
        channel.settimeout(remaining)
        sender = mavlink.MAVLink(
            _SocketWriter(channel), srcSystem=255, srcComponent=190
        )
        sender.setup_signing_send(
            target.system_id, target.component_id, key, signing_ticks(now)
        )
        break
    else:
        raise RuntimeError("No matching disarmed SITL heartbeat was received")

    for raw in heartbeats:
        now = datetime.now(UTC)
        try:
            verified = verify(
                Record("provisioning", 1, now, frame=raw), target, None, now, key=key
            )
        except Reject:
            continue
        if verified.observation.armed is not False:
            raise RuntimeError("SITL simulator was armed during provisioning")
        return
    raise RuntimeError("SITL did not confirm signing on its provisioning link")


def _heartbeats(channel: socket.socket, deadline: float) -> Iterator[bytes]:
    parser = mavlink.MAVLink(None)
    parser.robust_parsing = True
    while (remaining := deadline - monotonic()) > 0:
        channel.settimeout(remaining)
        try:
            chunk = channel.recv(4096)
        except TimeoutError:
            return
        if not chunk:
            return
        for message in parser.parse_buffer(chunk) or ():
            if message.get_type() == "HEARTBEAT" and monotonic() < deadline:
                yield bytes(message.get_msgbuf())
