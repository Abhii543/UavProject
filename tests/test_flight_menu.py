from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sentinel_flight.py"


def test_move_targets_follow_compass_direction_and_preserve_longitude_range():
    destination = run_path(str(SCRIPT))["destination"]
    lat, lon = destination(0, 179.99995, "E", 10)
    assert lat == pytest.approx(0)
    assert lon == pytest.approx(-179.9999602)
    with pytest.raises(ValueError, match="direction"):
        destination(0, 0, "; ARM", 10)


def test_menu_numeric_input_rejects_nonfinite_and_command_text():
    distance = run_path(str(SCRIPT))["bounded_number"]
    for value in ("NaN", "infinity", "5; arm throttle", "0", "121"):
        with pytest.raises(ValueError, match="2.*120"):
            distance(value, 2, 120)
    assert distance("15.5", 2, 120) == 15.5


def test_unsigned_telemetry_cannot_authorize_a_flight_command():
    session_type = run_path(str(SCRIPT))["FlightSession"]
    sent = []
    session = session_type(sent.append, 1, 1)
    session.receive(SimpleNamespace(get_signed=lambda: False))
    with pytest.raises(RuntimeError, match="signed simulator heartbeat"):
        session.operation("Arm", [], sent.append)
    assert sent == []


def test_airborne_disarm_is_rejected_before_dispatch():
    module = run_path(str(SCRIPT))
    protocol = module["mavutil"].mavlink
    sent = []
    session = module["FlightSession"](sent.append, 1, 1)

    def signed(kind, **fields):
        return SimpleNamespace(
            get_signed=lambda: True, get_srcSystem=lambda: 1, get_srcComponent=lambda: 1,
            get_type=lambda: kind, **fields,
        )

    session.receive(signed("HEARTBEAT", base_mode=protocol.MAV_MODE_FLAG_SAFETY_ARMED))
    session.receive(signed("EXTENDED_SYS_STATE", landed_state=protocol.MAV_LANDED_STATE_IN_AIR))
    with pytest.raises(RuntimeError, match="Land before disarming"):
        session.operation("Disarm", [], sent.append)
    assert sent == []
