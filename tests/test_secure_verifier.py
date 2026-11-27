import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic

import pytest
from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.secure.model import Record, Registration, Reject
from sentinel_uav.secure.provision import _exchange
from sentinel_uav.secure.verifier import signing_ticks, verify

pytestmark = pytest.mark.transport

NOW = datetime(2026, 11, 26, 20, tzinfo=UTC)
KEY = b"s" * 32
REGISTRATION = Registration(
    "gateway",
    "sim",
    "test-fingerprint",
    "sitl-signed",
    NOW + timedelta(days=1),
    1,
    1,
    1,
    "key",
)


def heartbeat(
    tick: int | None,
    *,
    key: bytes = KEY,
    source: int = 1,
    component: int = 1,
    link: int = 1,
    armed: bool = False,
) -> bytes:
    encoder = mavlink.MAVLink(None, srcSystem=source, srcComponent=component)
    if tick is not None:
        encoder.signing.secret_key = key
        encoder.signing.sign_outgoing = True
        encoder.signing.link_id = link
        encoder.signing.timestamp = tick
    mode_flags = mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
    if armed:
        mode_flags |= mavlink.MAV_MODE_FLAG_SAFETY_ARMED
    return bytes(
        mavlink.MAVLink_heartbeat_message(
            mavlink.MAV_TYPE_QUADROTOR,
            mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA,
            mode_flags,
            0,
            mavlink.MAV_STATE_STANDBY,
            3,
        ).pack(encoder)
    )


def signed_record(frame: bytes, *, run_id: str = "run", sequence: int = 1) -> Record:
    return Record(run_id, sequence, NOW, frame=frame)


def test_signed_heartbeat_verifies_and_preserves_normalized_values() -> None:
    tick = signing_ticks(NOW)
    record = signed_record(heartbeat(tick))

    result = verify(record, REGISTRATION, None, NOW, key=KEY)

    assert result.signing_timestamp == tick
    assert result.observation.armed is False
    assert result.observation.mode_code == 0
    assert result.observation.mode == "STABILIZE"
    assert result.observation.received_at == NOW


def test_invalid_signature_does_not_poison_next_frame() -> None:
    floor = signing_ticks(NOW) - 1
    future = heartbeat(floor + 10)
    damaged_signature = future[:-1] + bytes((future[-1] ^ 1,))

    with pytest.raises(Reject, match="signature_invalid"):
        verify(signed_record(damaged_signature), REGISTRATION, floor, NOW, key=KEY)

    result = verify(
        signed_record(heartbeat(floor + 1)), REGISTRATION, floor, NOW, key=KEY
    )
    assert result.signing_timestamp == floor + 1


def test_committed_floor_survives_new_run_and_backward_receiver_clock() -> None:
    tick = signing_ticks(NOW)
    record = signed_record(heartbeat(tick), run_id="new-run", sequence=1)

    with pytest.raises(Reject, match="signing_replay"):
        verify(record, REGISTRATION, tick, NOW - timedelta(seconds=5), key=KEY)


def test_stale_frame_is_rejected_with_or_without_an_existing_floor() -> None:
    tick = signing_ticks(NOW - timedelta(seconds=61))
    for floor in (None, tick - 1):
        with pytest.raises(Reject, match="signing_stale"):
            verify(signed_record(heartbeat(tick)), REGISTRATION, floor, NOW, key=KEY)


def test_simulator_startup_advance_respects_configurable_future_bound() -> None:
    tick = signing_ticks(NOW + timedelta(seconds=60))
    record = signed_record(heartbeat(tick))

    assert verify(record, REGISTRATION, None, NOW, key=KEY).signing_timestamp == tick
    with pytest.raises(Reject, match="signing_future"):
        verify(record, REGISTRATION, None, NOW, key=KEY, future_limit=59.5)

    beyond_limit = signed_record(heartbeat(signing_ticks(NOW + timedelta(seconds=121))))
    with pytest.raises(Reject, match="signing_future"):
        verify(beyond_limit, REGISTRATION, None, NOW, key=KEY)


def test_forward_clock_change_rejects_stale_frame_without_resetting_floor() -> None:
    tick = signing_ticks(NOW)
    new_packet = signed_record(heartbeat(tick + 1))

    with pytest.raises(Reject, match="signing_stale"):
        verify(new_packet, REGISTRATION, tick, NOW + timedelta(seconds=65), key=KEY)

    assert (
        verify(new_packet, REGISTRATION, tick, NOW, key=KEY).signing_timestamp
        == tick + 1
    )


def test_record_cannot_bundle_multiple_valid_frames() -> None:
    tick = signing_ticks(NOW)
    record = signed_record(heartbeat(tick) + heartbeat(tick + 1))
    with pytest.raises(Reject, match="malformed_frame"):
        verify(record, REGISTRATION, None, NOW, key=KEY)


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"key": b"x" * 32}, "signature_invalid"),
        ({"source": 2}, "wrong_source"),
        ({"component": 2}, "wrong_source"),
        ({"link": 0}, "wrong_link"),
    ],
)
def test_signature_scope_is_enforced(kwargs: dict[str, object], reason: str) -> None:
    record = signed_record(heartbeat(signing_ticks(NOW), **kwargs))
    with pytest.raises(Reject, match=reason):
        verify(record, REGISTRATION, None, NOW, key=KEY)


def test_profiles_never_fall_back() -> None:
    unsigned = signed_record(heartbeat(None))
    with pytest.raises(Reject, match="signature_required"):
        verify(unsigned, REGISTRATION, None, NOW, key=KEY)

    development = replace(REGISTRATION, profile="sitl-unsigned-dev", key_id=None)
    assert verify(unsigned, development, None, NOW).signing_timestamp is None
    with pytest.raises(Reject, match="profile_mismatch"):
        verify(signed_record(heartbeat(signing_ticks(NOW))), development, None, NOW)

    synthetic = replace(REGISTRATION, profile="synthetic", key_id=None)
    with pytest.raises(Reject, match="profile_mismatch"):
        verify(unsigned, synthetic, None, NOW)


def test_synthetic_samples_are_typed_and_preserve_zero_and_null() -> None:
    synthetic = replace(REGISTRATION, profile="synthetic", key_id=None)
    sample: dict[str, object] = {
        "message_type": "GLOBAL_POSITION_INT",
        "mavlink_version": 2,
        "frame_length": 32,
        "lat_deg": 0,
        "lon_deg": None,
        "altitude_home_m": 0,
    }
    record = Record("run", 1, NOW, sample=sample)

    result = verify(record, synthetic, None, NOW)

    assert result.observation.lat_deg == 0.0
    assert result.observation.lon_deg is None
    assert result.observation.altitude_home_m == 0.0
    assert result.signing_timestamp is None
    for invalid in (
        {**sample, "lat_deg": True},
        {**sample, "lat_deg": float("nan")},
        {**sample, "lat_deg": 91},
        {**sample, "mode_code": 1},
        {**sample, "unknown_field": None},
    ):
        with pytest.raises(Reject, match="invalid_sample"):
            verify(replace(record, sample=invalid), synthetic, None, NOW)


def test_unsupported_incompatibility_flags_are_rejected() -> None:
    raw = bytearray(heartbeat(signing_ticks(NOW)))
    raw[2] |= 0x80
    with pytest.raises(Reject, match="malformed_frame"):
        verify(signed_record(bytes(raw)), REGISTRATION, None, NOW, key=KEY)


def test_one_shot_provisioning_exchange_confirms_bootstrap_link_signature() -> None:
    app, simulator = socket.socketpair()
    with app, simulator, ThreadPoolExecutor(max_workers=1) as worker:
        simulator.settimeout(2)
        result = worker.submit(_exchange, app, REGISTRATION, KEY, monotonic() + 2)

        simulator.sendall(heartbeat(None))
        parser = mavlink.MAVLink(None)
        incoming = None
        while incoming is None:
            chunk = simulator.recv(4096)
            assert chunk
            incoming = parser.parse_char(chunk)
        assert incoming.get_type() == "SETUP_SIGNING"
        assert (incoming.target_system, incoming.target_component) == (1, 1)
        assert bytes(incoming.secret_key) == KEY

        simulator.sendall(heartbeat(signing_ticks(datetime.now(UTC)), link=0))
        result.result(timeout=2)

        simulator.settimeout(0.05)
        with pytest.raises(TimeoutError):
            simulator.recv(4096)


def test_provisioning_refuses_armed_simulator_without_sending() -> None:
    app, simulator = socket.socketpair()
    with app, simulator:
        simulator.sendall(heartbeat(None, armed=True))
        with pytest.raises(RuntimeError, match="must be disarmed"):
            _exchange(app, REGISTRATION, KEY, monotonic() + 2)

        simulator.settimeout(0.05)
        with pytest.raises(TimeoutError):
            simulator.recv(4096)
