"""Verify the original telemetry bytes against the registered simulator profile."""

from datetime import UTC, datetime
from math import isfinite

from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.secure.model import Record, Registration, Reject, Verified
from sentinel_uav.telemetry.decoder import decode_datagram
from sentinel_uav.telemetry.model import Observation

_SIGNING_EPOCH = datetime(2015, 1, 1, tzinfo=UTC)
_TICKS_PER_SECOND = 100_000
_MAX_SIGNING_AGE = 60 * _TICKS_PER_SECOND
_SAMPLE_METADATA = {"message_type", "mavlink_version", "frame_length"}
_SAMPLE_FIELDS = {
    "HEARTBEAT": {"mode", "mode_code", "armed"},
    "GLOBAL_POSITION_INT": {
        "lat_deg",
        "lon_deg",
        "altitude_msl_m",
        "altitude_home_m",
        "groundspeed_m_s",
        "source_boot_ms",
    },
    "SYS_STATUS": {"battery_voltage_v", "battery_current_a", "battery_remaining_pct"},
    "BATTERY_STATUS": {"battery_current_a", "battery_remaining_pct"},
}
_MEASUREMENT_FIELDS = set().union(*_SAMPLE_FIELDS.values())


def signing_ticks(at: datetime) -> int:
    """Convert a wall clock value to the protocol's 10-microsecond units."""
    elapsed = at - _SIGNING_EPOCH
    return (
        elapsed.days * 86400 + elapsed.seconds
    ) * _TICKS_PER_SECOND + elapsed.microseconds // 10


def verify(
    record: Record,
    registration: Registration,
    floor: int | None,
    now: datetime,
    *,
    key: bytes | None = None,
    future_limit: float = 120.0,
) -> Verified:
    """Return a normalized observation and candidate floor without mutating replay state."""
    raw = record.frame
    if registration.profile == "synthetic":
        if raw is not None or record.sample is None:
            raise Reject("profile_mismatch")
        return Verified(
            _synthetic_observation(record.sample, record.observed_at, registration)
        )
    if raw is None or record.sample is not None:
        raise Reject("profile_mismatch")

    signed = _signed_frame(raw)
    if registration.profile == "sitl-signed":
        if not signed:
            raise Reject("signature_required")
    elif registration.profile != "sitl-unsigned-dev" or signed:
        raise Reject("profile_mismatch")

    observation = _decode_observation(raw, record.observed_at, registration)
    if not signed:
        return Verified(observation)
    if key is None or len(key) != 32 or registration.key_id is None:
        raise Reject("signing_key_unavailable")
    if not isfinite(future_limit) or future_limit < 0:
        raise Reject("invalid_signing_clock_policy")

    # The signature block ends the exact MAVLink 2 packet received from SITL.
    link = raw[-mavlink.MAVLINK_SIGNATURE_BLOCK_LEN]
    if link != registration.link_id:
        raise Reject("wrong_link")
    stamp = int.from_bytes(raw[-12:-6], "little")
    clock = signing_ticks(now)
    if floor is not None and stamp <= floor:
        raise Reject("signing_replay")
    if stamp < clock - _MAX_SIGNING_AGE:
        raise Reject("signing_stale")
    if stamp - clock > future_limit * _TICKS_PER_SECOND:
        raise Reject("signing_future")

    # Pymavlink modifies the stream timestamp even when a signature is invalid.
    # Never reuse this verifier. The store persists a new floor only after commit.
    verifier = mavlink.MAVLink(None)
    verifier.signing.secret_key = key
    verifier.signing.timestamp = clock
    if floor is not None:
        verifier.signing.stream_timestamps[
            (link, registration.system_id, registration.component_id)
        ] = floor
    try:
        authenticated = verifier.decode(bytearray(raw))
    except mavlink.MAVError:
        raise Reject("signature_invalid") from None
    if not authenticated.get_signed():
        raise Reject("signature_invalid")
    return Verified(observation, stamp)


def _signed_frame(raw: bytes) -> bool:
    if len(raw) < 8:
        raise Reject("malformed_frame")
    if raw[0] == mavlink.PROTOCOL_MARKER_V1:
        if len(raw) != raw[1] + 8:
            raise Reject("malformed_frame")
        return False
    if len(raw) < 12 or raw[0] != mavlink.PROTOCOL_MARKER_V2:
        raise Reject("malformed_frame")
    if raw[2] & ~mavlink.MAVLINK_IFLAG_SIGNED:
        raise Reject("malformed_frame")
    signed = bool(raw[2] & mavlink.MAVLINK_IFLAG_SIGNED)
    signature_length = mavlink.MAVLINK_SIGNATURE_BLOCK_LEN if signed else 0
    if len(raw) != raw[1] + 12 + signature_length:
        raise Reject("malformed_frame")
    return signed


def _decode_observation(
    raw: bytes, at: datetime, registration: Registration
) -> Observation:
    decoded = decode_datagram(
        raw, at, registration.system_id, registration.component_id
    )
    if decoded.wrong_source:
        raise Reject("wrong_source")
    if decoded.unsupported:
        raise Reject("unsupported_message")
    if (
        decoded.malformed
        or decoded.truncated
        or decoded.oversized
        or len(decoded.frames) != 1
        or decoded.frames[0].raw_frame != raw
    ):
        raise Reject("malformed_frame")
    return decoded.frames[0].observation


def _synthetic_observation(
    sample: dict[str, object], at: datetime, registration: Registration
) -> Observation:
    message = sample.get("message_type")
    if not isinstance(message, str) or message not in _SAMPLE_FIELDS:
        raise Reject("invalid_sample")
    if sample.keys() - _SAMPLE_METADATA - _MEASUREMENT_FIELDS:
        raise Reject("invalid_sample")
    if any(
        sample.get(field) is not None
        for field in _MEASUREMENT_FIELDS - _SAMPLE_FIELDS[message]
    ):
        raise Reject("invalid_sample")
    wire_version = _sample_int(sample, "mavlink_version", 1, 2)
    frame_length = _sample_int(sample, "frame_length", 8, 280)
    mode = sample.get("mode")
    armed = sample.get("armed")
    if (
        wire_version is None
        or frame_length is None
        or (
            mode is not None
            and (
                not isinstance(mode, str)
                or not mode.isascii()
                or not mode.isidentifier()
                or len(mode) > 32
            )
        )
        or (armed is not None and not isinstance(armed, bool))
    ):
        raise Reject("invalid_sample")
    return Observation(
        message_type=message,
        received_at=at,
        system_id=registration.system_id,
        component_id=registration.component_id,
        mavlink_version=wire_version,
        frame_length=frame_length,
        lat_deg=_sample_number(sample, "lat_deg", -90, 90),
        lon_deg=_sample_number(sample, "lon_deg", -180, 180),
        altitude_msl_m=_sample_number(
            sample, "altitude_msl_m", -2147483.648, 2147483.647
        ),
        altitude_home_m=_sample_number(
            sample, "altitude_home_m", -2147483.648, 2147483.647
        ),
        groundspeed_m_s=_sample_number(sample, "groundspeed_m_s", 0, 464),
        source_boot_ms=_sample_int(sample, "source_boot_ms", 0, 0xFFFFFFFF),
        mode=mode,
        mode_code=_sample_int(sample, "mode_code", 0, 0xFFFFFFFF),
        armed=armed,
        battery_voltage_v=_sample_number(sample, "battery_voltage_v", 0, 65.534),
        battery_current_a=_sample_number(sample, "battery_current_a", -327.68, 327.67),
        battery_remaining_pct=_sample_int(sample, "battery_remaining_pct", 0, 100),
    )


def _sample_int(
    sample: dict[str, object], name: str, low: int, high: int
) -> int | None:
    value = sample.get(name)
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not low <= value <= high
    ):
        raise Reject("invalid_sample")
    return value


def _sample_number(
    sample: dict[str, object], name: str, low: float, high: float
) -> float | None:
    value = sample.get(name)
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not low <= value <= high
    ):
        raise Reject("invalid_sample")
    return float(value)
