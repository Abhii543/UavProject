from datetime import UTC, datetime

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.telemetry.decoder import MAX_DATAGRAM_BYTES, decode_datagram
from sentinel_uav.telemetry.fixtures import synthetic_datagrams

pytestmark = pytest.mark.simulator

RECEIVED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def heartbeat(
    *,
    system: int = 1,
    component: int = 1,
    force_v1: bool = False,
    vehicle: int = mavlink.MAV_TYPE_QUADROTOR,
) -> bytes:
    message = mavlink.MAVLink_heartbeat_message(
        vehicle,
        mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA,
        mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED | mavlink.MAV_MODE_FLAG_SAFETY_ARMED,
        4,
        mavlink.MAV_STATE_ACTIVE,
        3,
    )
    return message.pack(
        mavlink.MAVLink(None, srcSystem=system, srcComponent=component),
        force_mavlink1=force_v1,
    )


@pytest.mark.parametrize(("force_v1", "wire_version"), [(False, 2), (True, 1)])
def test_preserves_original_heartbeat_and_wire_version(
    force_v1: bool, wire_version: int
) -> None:
    datagram = heartbeat(force_v1=force_v1)

    result = decode_datagram(datagram, RECEIVED_AT, 1, 1)

    (frame,) = result.frames
    assert frame.raw_frame == datagram
    assert isinstance(frame.raw_frame, bytes)
    assert frame.observation.received_at == RECEIVED_AT
    assert frame.observation.mavlink_version == wire_version
    assert frame.observation.frame_length == len(datagram)
    assert frame.observation.armed is True
    assert frame.observation.mode == "GUIDED"
    assert frame.observation.mode_code == 4
    assert frame.observation.lat_deg is None


@pytest.mark.parametrize(("force_v1", "payload_length"), [(True, 8), (False, 0)])
def test_checksum_valid_frames_with_illegal_payload_lengths_are_rejected(
    force_v1: bool, payload_length: int
) -> None:
    frame = heartbeat(force_v1=force_v1)
    header_size = 6 if force_v1 else 10
    shortened = bytearray(frame[: header_size + payload_length])
    shortened[1] = payload_length
    checksum = mavlink.x25crc(shortened[1:] + bytes((50,))).crc
    shortened.extend(checksum.to_bytes(2, "little"))

    result = decode_datagram(bytes(shortened), RECEIVED_AT, 1, 1)

    assert result.frames == ()
    assert result.malformed == 1


def test_rejects_wrong_source_and_non_copter_heartbeats() -> None:
    datagram = (
        heartbeat(system=9)
        + heartbeat(component=9)
        + heartbeat(vehicle=mavlink.MAV_TYPE_FIXED_WING)
    )

    result = decode_datagram(datagram, RECEIVED_AT, 1, 1)

    assert result.frames == ()
    assert result.wrong_source == 3


def test_normalizes_position_and_preserves_zero() -> None:
    datagram = mavlink.MAVLink_global_position_int_message(
        20, 0, -1_200_000_000, -3210, 0, 300, -400, 0, 0
    ).pack(mavlink.MAVLink(None, srcSystem=1, srcComponent=1))

    result = decode_datagram(datagram, RECEIVED_AT, 1, 1)

    (frame,) = result.frames
    observation = frame.observation
    assert observation.lat_deg == 0.0
    assert observation.lon_deg == -120.0
    assert observation.altitude_msl_m == -3.21
    assert observation.altitude_home_m == 0.0
    assert observation.groundspeed_m_s == 5.0
    assert observation.source_boot_ms == 20
    assert observation.battery_voltage_v is None


def test_out_of_range_coordinates_are_null() -> None:
    datagram = mavlink.MAVLink_global_position_int_message(
        0, 910_000_000, -1_810_000_000, 0, 0, 0, 0, 0, 0
    ).pack(mavlink.MAVLink(None, srcSystem=1, srcComponent=1))

    (frame,) = decode_datagram(datagram, RECEIVED_AT, 1, 1).frames

    assert frame.observation.lat_deg is None
    assert frame.observation.lon_deg is None
    assert frame.observation.source_boot_ms == 0
    assert frame.observation.groundspeed_m_s == 0.0


def test_normalizes_battery_and_preserves_sentinels_and_zero() -> None:
    mav = mavlink.MAVLink(None, srcSystem=1, srcComponent=1)
    system = mavlink.MAVLink_sys_status_message(
        0, 0, 0, 0, 65535, 0, -1, 0, 0, 0, 0, 0, 0
    ).pack(mav)
    primary = mavlink.MAVLink_battery_status_message(
        0, 0, 0, 32767, [65535] * 10, 123, -1, -1, 0
    ).pack(mav)
    secondary = mavlink.MAVLink_battery_status_message(
        1, 0, 0, 32767, [65535] * 10, 444, -1, -1, 21
    ).pack(mav)
    depleted_system = mavlink.MAVLink_sys_status_message(
        0, 0, 0, 0, 12312, 2875, 0, 0, 0, 0, 0, 0, 0
    ).pack(mav)
    unknown_battery = mavlink.MAVLink_battery_status_message(
        0, 0, 0, 32767, [65535] * 10, -1, -1, -1, -1
    ).pack(mav)

    result = decode_datagram(
        system + primary + secondary + depleted_system + unknown_battery,
        RECEIVED_AT, 1, 1,
    )

    status, battery, depleted, unknown = [frame.observation for frame in result.frames]
    assert status.battery_voltage_v is None
    assert status.battery_current_a == 0.0
    assert status.battery_remaining_pct is None
    assert battery.battery_current_a == 1.23
    assert battery.battery_remaining_pct == 0
    assert depleted.battery_voltage_v == 12.312
    assert depleted.battery_remaining_pct == 0
    assert unknown.battery_remaining_pct is None
    assert unknown.battery_current_a is None
    assert result.unsupported == 1


def test_keeps_complete_frames_before_truncated_tail() -> None:
    first = heartbeat(force_v1=True)
    second = heartbeat()

    result = decode_datagram(first + second + first[:8], RECEIVED_AT, 1, 1)

    assert [frame.raw_frame for frame in result.frames] == [first, second]
    assert result.truncated == 1
    assert result.malformed == 0


def test_does_not_reassemble_frames_across_datagrams() -> None:
    frame = heartbeat()

    assert decode_datagram(frame[:8], RECEIVED_AT, 1, 1).truncated == 1
    assert decode_datagram(frame[8:], RECEIVED_AT, 1, 1).frames == ()
    assert len(decode_datagram(frame, RECEIVED_AT, 1, 1).frames) == 1


def test_recovers_valid_frame_after_corruption() -> None:
    frame = heartbeat()
    bad_crc = frame[:-1] + bytes([frame[-1] ^ 0x80])

    result = decode_datagram(b"bad prefix" + bad_crc + frame, RECEIVED_AT, 1, 1)

    assert [message.raw_frame for message in result.frames] == [frame]
    assert result.malformed >= 2
    assert result.truncated == 0


def test_bad_checksum_is_rejected_when_pymavlink_crc_bypass_is_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mavlink, "MAVLINK_IGNORE_CRC", "1")
    frame = heartbeat()
    bad_crc = frame[:-1] + bytes([frame[-1] ^ 0x80])

    result = decode_datagram(bad_crc + frame, RECEIVED_AT, 1, 1)

    assert [message.raw_frame for message in result.frames] == [frame]
    assert result.malformed == 1


def test_rejects_an_oversized_datagram_even_if_its_prefix_is_valid() -> None:
    frame = heartbeat()
    oversized = frame + bytes(MAX_DATAGRAM_BYTES - len(frame) + 1)

    result = decode_datagram(oversized, RECEIVED_AT, 1, 1)

    assert result.frames == ()
    assert result.oversized == 1


def test_synthetic_datagrams_are_deterministic_and_use_the_same_decoder() -> None:
    datagrams = synthetic_datagrams()

    assert datagrams == synthetic_datagrams()
    assert {
        frame.observation.message_type
        for data in datagrams
        for frame in decode_datagram(data, RECEIVED_AT, 1, 1).frames
    } == {"HEARTBEAT", "GLOBAL_POSITION_INT", "SYS_STATUS"}
