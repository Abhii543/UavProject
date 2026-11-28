"""Deterministic, in-memory MAVLink fixtures for the synthetic profile."""

from pymavlink.dialects.v20 import ardupilotmega as mavlink


def fixture_heartbeat() -> mavlink.MAVLink_heartbeat_message:
    return mavlink.MAVLink_heartbeat_message(
        mavlink.MAV_TYPE_QUADROTOR,
        mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA,
        mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
        mavlink.COPTER_MODE_STABILIZE,
        mavlink.MAV_STATE_STANDBY,
        3,
    )


def synthetic_datagrams() -> tuple[bytes, ...]:
    """Build known samples without creating a network or serial transport."""
    mav = mavlink.MAVLink(None, srcSystem=1, srcComponent=1)
    messages = (
        fixture_heartbeat(),
        mavlink.MAVLink_global_position_int_message(1000, 0, 0, 5000, 0, 0, 0, 0, 0),
        mavlink.MAVLink_sys_status_message(0, 0, 0, 0, 12000, 0, 60, 0, 0, 0, 0, 0, 0),
    )
    datagrams: list[bytes] = []
    for sequence, message in enumerate(messages):
        mav.seq = sequence
        datagrams.append(bytes(message.pack(mav)))
    return tuple(datagrams)
