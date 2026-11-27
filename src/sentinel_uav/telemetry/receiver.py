"""Bounded IPv4 loopback reads for local SITL telemetry."""

import socket
import sys
from collections.abc import Iterator
from contextlib import contextmanager


class LoopbackReceiver:
    def __init__(self, sock: socket.socket) -> None:
        self._socket = sock

    @property
    def port(self) -> int:
        port: int = self._socket.getsockname()[1]
        return port

    def read(self) -> bytes | None:
        try:
            # Read the full UDP payload so the decoder can reject oversized datagrams.
            data, _ = self._socket.recvfrom(65535)
        except TimeoutError:
            return None
        return data


@contextmanager
def open_receiver(port: int) -> Iterator[LoopbackReceiver]:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", port))
        sock.settimeout(0.2)
        yield LoopbackReceiver(sock)
