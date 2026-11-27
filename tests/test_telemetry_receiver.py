from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from sentinel_uav.telemetry import receiver

pytestmark = pytest.mark.simulator


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_receiver_configures_exclusive_loopback_socket_for_platform(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    transport = MagicMock()
    transport.__enter__.return_value = transport
    socket_api = SimpleNamespace(
        AF_INET=receiver.socket.AF_INET,
        SOCK_DGRAM=receiver.socket.SOCK_DGRAM,
        SOL_SOCKET=receiver.socket.SOL_SOCKET,
        socket=Mock(return_value=transport),
    )
    expected = []
    if platform == "win32":
        socket_api.SO_EXCLUSIVEADDRUSE = exclusive_option = object()
        expected.append(call.setsockopt(socket_api.SOL_SOCKET, exclusive_option, 1))

    monkeypatch.setattr(receiver, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(receiver, "socket", socket_api)
    with receiver.open_receiver(14550):
        socket_api.socket.assert_called_once_with(socket_api.AF_INET, socket_api.SOCK_DGRAM)
        assert transport.method_calls == [
            *expected,
            call.bind(("127.0.0.1", 14550)),
            call.settimeout(0.2),
        ]
