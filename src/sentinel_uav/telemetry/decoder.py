"""Decode and normalize locally received MAVLink frames without sending messages."""

from dataclasses import dataclass, replace
from datetime import datetime
from math import hypot

from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.telemetry.model import Observation, ReceivedFrame

MAX_DATAGRAM_BYTES = 4096
_MAVLINK1_PAYLOAD_LENGTH = {
    "HEARTBEAT": 9,
    "SYS_STATUS": 31,
    "GLOBAL_POSITION_INT": 28,
    "BATTERY_STATUS": 36,
}
_COPTER_TYPES = frozenset(
    {
        mavlink.MAV_TYPE_QUADROTOR,
        mavlink.MAV_TYPE_COAXIAL,
        mavlink.MAV_TYPE_HELICOPTER,
        mavlink.MAV_TYPE_HEXAROTOR,
        mavlink.MAV_TYPE_OCTOROTOR,
        mavlink.MAV_TYPE_TRICOPTER,
        mavlink.MAV_TYPE_DECAROTOR,
        mavlink.MAV_TYPE_DODECAROTOR,
    }
)


@dataclass(frozen=True, slots=True)
class DecodeResult:
    frames: tuple[ReceivedFrame, ...] = ()
    malformed: int = 0
    truncated: int = 0
    oversized: int = 0
    unsupported: int = 0
    wrong_source: int = 0


def decode_datagram(
    data: bytes, received_at: datetime, system_id: int, component_id: int
) -> DecodeResult:
    """Accept complete supported frames and count rejected or ignored input."""
    if len(data) > MAX_DATAGRAM_BYTES:
        return DecodeResult(oversized=1)
    if not data:
        return DecodeResult(malformed=1)

    parser = mavlink.MAVLink(None)
    parser.robust_parsing = True
    frames: list[ReceivedFrame] = []
    malformed = unsupported = wrong_source = 0
    for message in parser.parse_buffer(data) or ():
        message_type = message.get_type()
        if message_type == "BAD_DATA":
            malformed += 1
            continue
        if message_type not in _MAVLINK1_PAYLOAD_LENGTH:
            unsupported += 1
            continue

        raw_frame = bytes(message.get_msgbuf())
        wire_version = 1 if raw_frame[0] == mavlink.PROTOCOL_MARKER_V1 else 2
        # MAVLink 2 allows trailing zero truncation but retains one payload byte
        # for these message types. MAVLink 1 has a fixed payload size.
        if raw_frame[1] == 0 or (
            wire_version == 1 and raw_frame[1] != _MAVLINK1_PAYLOAD_LENGTH[message_type]
        ):
            malformed += 1
            continue
        if mavlink.MAVLINK_IGNORE_CRC and not _checksum_matches(message, raw_frame):
            malformed += 1
            continue
        if (
            message.get_srcSystem() != system_id
            or message.get_srcComponent() != component_id
            or (
                message_type == "HEARTBEAT"
                and (
                    message.autopilot != mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA
                    or message.type not in _COPTER_TYPES
                )
            )
        ):
            wrong_source += 1
            continue
        if message_type == "BATTERY_STATUS" and message.id != 0:
            unsupported += 1
            continue

        observation = Observation(
            message_type=message_type,
            received_at=received_at,
            system_id=system_id,
            component_id=component_id,
            mavlink_version=wire_version,
            frame_length=len(raw_frame),
        )
        frames.append(ReceivedFrame(_normalize(message, observation), raw_frame))

    return DecodeResult(
        frames=tuple(frames),
        malformed=malformed,
        truncated=int(parser.buf_len() > 0),
        unsupported=unsupported,
        wrong_source=wrong_source,
    )


def _checksum_matches(message: mavlink.MAVLink_message, raw: bytes) -> bool:
    # Pymavlink normally validates CRC during decoding. Its environment override
    # must not allow a corrupt frame to be recorded.
    signed = (
        raw[0] == mavlink.PROTOCOL_MARKER_V2 and raw[2] & mavlink.MAVLINK_IFLAG_SIGNED
    )
    checksum_at = len(raw) - 2 - (mavlink.MAVLINK_SIGNATURE_BLOCK_LEN if signed else 0)
    checksum = mavlink.x25crc(raw[1:checksum_at] + bytes((message.crc_extra,))).crc
    return bool(
        checksum == int.from_bytes(raw[checksum_at : checksum_at + 2], "little")
    )


def _normalize(
    message: mavlink.MAVLink_message, observation: Observation
) -> Observation:
    if observation.message_type == "HEARTBEAT":
        mode = None
        if message.base_mode & mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED:
            entry = mavlink.enums["COPTER_MODE"].get(message.custom_mode)
            if entry is not None and not entry.name.endswith("_ENUM_END"):
                mode = entry.name.removeprefix("COPTER_MODE_")
        return replace(
            observation,
            mode=mode,
            mode_code=message.custom_mode,
            armed=bool(message.base_mode & mavlink.MAV_MODE_FLAG_SAFETY_ARMED),
        )
    if observation.message_type == "GLOBAL_POSITION_INT":
        return replace(
            observation,
            lat_deg=message.lat / 1e7 if abs(message.lat) <= 900_000_000 else None,
            lon_deg=message.lon / 1e7 if abs(message.lon) <= 1_800_000_000 else None,
            altitude_msl_m=message.alt / 1000,
            altitude_home_m=message.relative_alt / 1000,
            groundspeed_m_s=hypot(message.vx, message.vy) / 100,
            source_boot_ms=message.time_boot_ms,
        )

    voltage = None
    if observation.message_type == "SYS_STATUS" and message.voltage_battery != 65535:
        voltage = message.voltage_battery / 1000
    return replace(
        observation,
        battery_voltage_v=voltage,
        battery_current_a=None
        if message.current_battery == -1
        else message.current_battery / 100,
        battery_remaining_pct=(
            message.battery_remaining if 0 <= message.battery_remaining <= 100 else None
        ),
    )
