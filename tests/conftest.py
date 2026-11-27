import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-sitl", action="store_true", help="Require the real local SITL feed"
    )
    parser.addoption(
        "--sitl-port", type=int, default=14550, help="Loopback UDP port for live SITL"
    )
    parser.addoption(
        "--run-signed-sitl",
        action="store_true",
        help="Require the real local SITL feed and verify its MAVLink 2 signatures",
    )
    parser.addoption(
        "--secure-runtime-dir",
        help="Dedicated Phase 3 lab directory prepared by the secure admin CLI",
    )
    parser.addoption(
        "--signing-future-seconds",
        type=float,
        default=120.0,
        help="Maximum positive MAVLink signing clock offset for the local signed SITL experiment",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    for marker, option in (
        ("sitl", "--run-sitl"),
        ("signed_sitl", "--run-signed-sitl"),
    ):
        if not config.getoption(option):
            skip = pytest.mark.skip(reason=f"Requires actual local SITL and {option}")
            for item in items:
                if item.get_closest_marker(marker) is not None:
                    item.add_marker(skip)
