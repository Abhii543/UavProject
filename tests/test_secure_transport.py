import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from queue import Queue
from threading import Event, Semaphore, Timer
from uuid import uuid4

import pytest

from sentinel_uav.secure import gateway
from sentinel_uav.secure.gateway import connect_gateway, run_gateway
from sentinel_uav.secure.intake import MAX_CONNECTIONS, IntakeServer
from sentinel_uav.secure.model import Record, Registration, Result
from sentinel_uav.secure.pki import client_context, initialize_lab
from sentinel_uav.secure.store import open_secure_store, prepare_store
from sentinel_uav.secure.wire import LineReader, decode_reply, encode_record
from sentinel_uav.telemetry.receiver import open_receiver
from sentinel_uav.telemetry.store import open_store

pytestmark = pytest.mark.transport


@pytest.fixture
def synthetic_lab(tmp_path: Path) -> Path:
    fingerprint, expiry, key_id = initialize_lab(tmp_path, signed=False)
    prepare_store(tmp_path)
    with open_secure_store(tmp_path) as store:
        store.register(
            Registration(
                gateway_id="fixture-gateway",
                uav_id="fixture-uav",
                fingerprint=fingerprint,
                profile="synthetic",
                expires_at=expiry,
                system_id=1,
                component_id=1,
                link_id=1,
                key_id=key_id,
            )
        )
    return tmp_path


def test_synthetic_gateway_commits_over_tls_and_closes(
    synthetic_lab: Path,
) -> None:
    stopped = Event()
    delivered = Event()
    run_id = str(uuid4())
    committed = 0
    handshakes: list[float] = []

    def observe(event: str, elapsed_ms: float | None) -> None:
        nonlocal committed
        if event == "handshake" and elapsed_ms is not None:
            handshakes.append(elapsed_ms)
        if event == "committed":
            committed += 1
            if committed == 3:
                delivered.set()

    with (
        IntakeServer(synthetic_lab, port=0) as intake,
        ThreadPoolExecutor(max_workers=1) as tasks,
    ):
        gateway = tasks.submit(
            run_gateway,
            synthetic_lab,
            "synthetic",
            intake_port=intake.port,
            stop=stopped,
            run_id=run_id,
            on_event=observe,
        )
        try:
            assert delivered.wait(10) or gateway.done()
        finally:
            stopped.set()
        gateway.result(timeout=15)

    assert committed >= 3
    assert handshakes
    with open_store(synthetic_lab) as store:
        history = store.history(run_id, 100)
    assert history is not None
    assert history["run"]["source"] == "synthetic"
    assert len(history["observations"]) == committed
    assert {row["authentication"] for row in history["observations"]} == {"unverified"}
    assert {row["message_type"] for row in history["observations"]} >= {
        "HEARTBEAT",
        "GLOBAL_POSITION_INT",
    }


def test_tls_handshake_rejects_wrong_server_identity(synthetic_lab: Path) -> None:
    with IntakeServer(synthetic_lab, port=0) as intake:
        context = client_context(synthetic_lab)
        with socket.create_connection(("127.0.0.1", intake.port), timeout=5) as raw:
            with pytest.raises(ssl.SSLCertVerificationError):
                context.wrap_socket(raw, server_hostname="localhost.invalid")


def test_oversized_record_is_rejected_after_tls_admission(synthetic_lab: Path) -> None:
    run_id = str(uuid4())
    with IntakeServer(synthetic_lab, port=0) as intake:
        channel, _ = connect_gateway(synthetic_lab, intake.port, run_id)
        with channel:
            assert channel.version() == "TLSv1.3"
            channel.settimeout(5)
            try:
                channel.sendall(b" " * 8193 + b"\n")
                reply = channel.recv(4096)
            except (ConnectionResetError, BrokenPipeError, ssl.SSLEOFError):
                reply = b""
            if reply:
                assert decode_reply(reply.removesuffix(b"\n"))[0] == "rejected"

    with open_store(synthetic_lab) as store:
        history = store.history(run_id, 10)
    assert history is not None and history["observations"] == []


def test_duplicate_receipt_rechecks_revocation_on_admitted_channel(
    synthetic_lab: Path,
) -> None:
    run_id = str(uuid4())
    encoded = _heartbeat(run_id)
    with IntakeServer(synthetic_lab, port=0) as intake:
        channel, _ = connect_gateway(synthetic_lab, intake.port, run_id)
        with channel:
            assert channel.version() == "TLSv1.3"
            replies = LineReader(channel)
            channel.sendall(encoded)
            assert decode_reply(replies.read())[:3] == ("committed", run_id, 1)
            channel.sendall(encoded)
            assert decode_reply(replies.read())[:3] == ("duplicate", run_id, 1)
            with open_secure_store(synthetic_lab) as store:
                store.revoke("fixture-gateway")
            channel.sendall(encoded)
            assert decode_reply(replies.read())[0] == "rejected"

    with open_store(synthetic_lab) as store:
        history = store.history(run_id, 10)
    assert history is not None and len(history["observations"]) == 1


def _heartbeat(run_id: str) -> bytes:
    return encode_record(
        Record(
            run_id=run_id,
            sequence=1,
            observed_at=datetime.now(UTC),
            sample={
                "message_type": "HEARTBEAT",
                "mavlink_version": 2,
                "frame_length": 21,
                "armed": False,
                "mode": "STABILIZE",
                "mode_code": 0,
            },
        )
    )


def test_lost_storage_ack_replays_exact_record_after_backend_restart(
    synthetic_lab: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = Event()
    actual_reply = IntakeServer._reply

    def drop_first_commit(
        channel: ssl.SSLSocket,
        result: Result,
        run_id: str | None,
        sequence: int | None = None,
    ) -> None:
        if result.status == "committed" and not lost.is_set():
            lost.set()
            # Intake has already returned a committed transaction result here.
            raise ConnectionResetError
        actual_reply(channel, result, run_id, sequence)

    monkeypatch.setattr(IntakeServer, "_reply", staticmethod(drop_first_commit))
    run_id = str(uuid4())
    encoded = _heartbeat(run_id)
    with IntakeServer(synthetic_lab, port=0) as initial:
        channel, _ = connect_gateway(synthetic_lab, initial.port, run_id)
        with channel:
            channel.sendall(encoded)
            with pytest.raises((EOFError, ConnectionResetError, ssl.SSLEOFError)):
                LineReader(channel).read()
    assert lost.is_set()

    with open_store(synthetic_lab) as store:
        committed = store.history(run_id, 10)
    assert committed is not None and len(committed["observations"]) == 1

    # A fresh ephemeral TCP port avoids Windows exclusive-bind TIME_WAIT.
    with IntakeServer(synthetic_lab, port=0) as restarted:
        channel, _ = connect_gateway(synthetic_lab, restarted.port, run_id)
        with channel:
            channel.sendall(encoded)
            assert decode_reply(LineReader(channel).read())[:3] == (
                "duplicate",
                run_id,
                1,
            )

    with open_store(synthetic_lab) as store:
        assert store.history(run_id, 10) == committed


def test_intake_drops_connection_exceeding_handshake_capacity(
    synthetic_lab: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = Semaphore(0)
    finished = Event()
    actual_client = IntakeServer._client

    def observe_handler(intake: IntakeServer, raw: socket.socket) -> None:
        started.release()
        try:
            actual_client(intake, raw)
        finally:
            finished.set()

    monkeypatch.setattr(IntakeServer, "_client", observe_handler)
    with IntakeServer(synthetic_lab, port=0) as intake, ExitStack() as peers:
        peers_in_handshake = [
            peers.enter_context(
                socket.create_connection(("127.0.0.1", intake.port), timeout=2)
            )
            for _ in range(MAX_CONNECTIONS)
        ]
        assert all(started.acquire(timeout=2) for _ in peers_in_handshake)
        with socket.create_connection(("127.0.0.1", intake.port), timeout=1) as excess:
            # Timeout is a failure: an extra queued socket does not count as rejection.
            try:
                assert excess.recv(1) == b""
            except ConnectionResetError:
                pass
        peers_in_handshake[0].close()
        assert finished.wait(2), "Closing a peer should free a handshake slot"
        admitted, _ = connect_gateway(synthetic_lab, intake.port, str(uuid4()))
        with admitted:
            assert admitted.version() == "TLSv1.3"


def test_signed_gateway_respects_phase_two_udp_ownership(tmp_path: Path) -> None:
    stop = Event()
    deadline = Timer(1.0, stop.set)
    deadline.start()
    try:
        with (
            open_receiver(0) as diagnostic,
            pytest.raises(RuntimeError, match="Stop the Phase 2 diagnostic collector"),
        ):
            run_gateway(
                tmp_path,
                "sitl-signed",
                sitl_port=diagnostic.port,
                stop=stop,
            )
    finally:
        deadline.cancel()


def test_gateway_overflow_retains_newest_unsent_records() -> None:
    from sentinel_uav.secure.model import Record

    waiting: Queue[Record] = Queue(2)
    now = datetime.now(UTC)
    run = str(uuid4())
    assert not gateway._queue_latest(waiting, Record(run, 1, now))
    assert not gateway._queue_latest(waiting, Record(run, 2, now))
    assert gateway._queue_latest(waiting, Record(run, 3, now))
    assert [waiting.get_nowait().sequence for _ in range(2)] == [2, 3]


def test_gateway_drops_excess_telemetry_during_unavailability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def disconnected(*_args: object) -> None:
        raise ConnectionRefusedError

    stop = Event()
    overflow = Event()

    def observe(event: str, _elapsed_ms: float | None) -> None:
        if event == "dropped" and not stop.is_set():
            overflow.set()
            stop.set()

    monkeypatch.setattr(gateway, "MAX_GATEWAY_BUFFER", 1)
    monkeypatch.setattr(gateway, "connect_gateway", disconnected)
    deadline = Timer(3.0, stop.set)
    deadline.start()
    try:
        counts = run_gateway(tmp_path, "synthetic", stop=stop, on_event=observe)
    finally:
        deadline.cancel()
    assert overflow.is_set()
    assert "Intake unavailable, retrying" in caplog.text
    assert "ConnectionRefusedError" in caplog.text
    assert counts["dropped"] >= 1
    assert counts.get("acknowledged", 0) == 0
