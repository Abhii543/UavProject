"""Forward original local telemetry with bounded stop-and-wait delivery."""

import logging
import socket
import ssl
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict
from datetime import UTC, datetime
from itertools import cycle
from pathlib import Path
from queue import Empty, Full, Queue
from secrets import randbits
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from sentinel_uav.ml.anomaly import synthetic_schedule
from sentinel_uav.ml.features import WINDOW_SECONDS
from sentinel_uav.secure.model import Profile, Record, Reject
from sentinel_uav.secure.pki import client_context
from sentinel_uav.secure.wire import (
    IO_TIMEOUT,
    LineReader,
    decode_reply,
    encode_hello,
    encode_record,
)
from sentinel_uav.telemetry.decoder import decode_datagram
from sentinel_uav.telemetry.fixtures import synthetic_datagrams
from sentinel_uav.telemetry.receiver import open_receiver

MAX_GATEWAY_BUFFER = 128
_MAX_RECORD_AGE = 30.0
_SIGNED_FLAG = 0x01
_LOG = logging.getLogger(__name__)


def connect_gateway(
    runtime_dir: Path, intake_port: int, run_id: str
) -> tuple[ssl.SSLSocket, float]:
    context = client_context(runtime_dir)
    raw = socket.create_connection(("127.0.0.1", intake_port), timeout=IO_TIMEOUT)
    tls = None
    try:
        tls = context.wrap_socket(
            raw, server_hostname="127.0.0.1", do_handshake_on_connect=False
        )
        time_start = monotonic()
        tls.do_handshake()
        handshake_ms = (monotonic() - time_start) * 1000
        if tls.version() != "TLSv1.3":
            raise ssl.SSLError("Unexpected TLS protocol")
        tls.settimeout(IO_TIMEOUT)
        tls.sendall(encode_hello(run_id))
        status, response_run, seq, reason = decode_reply(LineReader(tls).read())
        if status == "retry":
            raise ConnectionError(f"Intake requested a reconnect: {reason!r}")
        if status == "rejected":
            raise Reject(f"Intake denied gateway admission: {reason!r}")
        if status != "ready" or response_run != run_id or seq is not None:
            raise Reject("gateway_not_admitted")
        return tls, handshake_ms
    except BaseException:
        if tls is not None:
            tls.close()
        raw.close()
        raise


def run_gateway(
    runtime_dir: Path,
    profile: Profile,
    *,
    stop: Event,
    sitl_port: int = 14550,
    intake_port: int = 9443,
    run_id: str | None = None,
    on_event: Callable[[str, float | None], None] | None = None,
    system_id: int = 1,
    component_id: int = 1,
    demo_traffic: str | None = None,
    demo_seed: int | None = None,
) -> dict[str, int]:
    """Run one gateway generation and return its observed delivery counters."""
    if demo_traffic is not None and profile != "synthetic":
        raise ValueError("Demonstration timing requires the synthetic gateway profile")
    active_run = run_id or str(uuid4())
    waiting: Queue[Record] = Queue(MAX_GATEWAY_BUFFER)
    counters: Counter[str] = Counter()
    guard = Lock()
    producer_stop = Event()
    failures: list[Exception] = []

    def note(event: str, elapsed_ms: float | None = None) -> None:
        with guard:
            counters[event] += 1
        if on_event is not None:
            on_event(event, elapsed_ms)

    def receive(read: Callable[[], bytes | None]) -> None:
        try:
            _collect(
                read,
                producer_stop,
                waiting,
                profile,
                active_run,
                system_id,
                component_id,
                note,
            )
        except Exception as error:
            failures.append(error)
            stop.set()

    with ExitStack() as stack:
        reader: Callable[[], bytes | None]
        if demo_traffic is not None:
            reader = _demo_reader(producer_stop, demo_traffic, demo_seed)
        elif profile == "synthetic":
            data = cycle(synthetic_datagrams())

            def reader() -> bytes | None:
                return None if producer_stop.wait(0.1) else next(data)

        else:
            try:
                reader = stack.enter_context(open_receiver(sitl_port)).read
            except OSError:
                raise RuntimeError(
                    f"Cannot bind telemetry on 127.0.0.1:{sitl_port}. "
                    "Stop the Phase 2 diagnostic collector or the other gateway first."
                ) from None
        producer = Thread(target=receive, args=(reader,), name="local-telemetry")
        producer.start()
        try:
            _send(runtime_dir, intake_port, active_run, stop, waiting, note)
        finally:
            producer_stop.set()
            producer.join()
        for _ in range(waiting.qsize()):
            note("dropped")
    if failures:
        raise failures[0]
    return dict(counters)


def _demo_reader(stop: Event, scenario: str, seed: int | None) -> Callable[[], bytes | None]:
    frames = dict(zip(
        ("HEARTBEAT", "GLOBAL_POSITION_INT", "SYS_STATUS"), synthetic_datagrams(), strict=True,
    ))
    selected_seed = randbits(64) if seed is None else seed
    if scenario == "interruption":
        lead_seconds = 2 * WINDOW_SECONDS
        schedule = iter((
            *synthetic_schedule(selected_seed, windows=2),
            *((lead_seconds + at, kind) for at, kind in
              synthetic_schedule(selected_seed, scenario, windows=6)),
        ))
    else:
        schedule = iter(synthetic_schedule(selected_seed, scenario))
    started: float | None = None

    def read() -> bytes | None:
        nonlocal started
        if started is None:
            started = monotonic()
        item = next(schedule, None)
        if item is None:
            stop.wait()
            return None
        offset, message_type = item
        return None if stop.wait(max(0, started + offset - monotonic())) else frames[message_type]

    return read


def _collect(
    read: Callable[[], bytes | None],
    stop: Event,
    waiting: Queue[Record],
    profile: Profile,
    run_id: str,
    system_id: int,
    component_id: int,
    note: Callable[[str, float | None], None],
) -> None:
    sequence = 0
    while not stop.is_set():
        datagram = read()
        if datagram is None:
            continue
        at = datetime.now(UTC)
        result = decode_datagram(datagram, at, system_id, component_id)
        for _ in range(result.unsupported):
            note("received", None)
            note("unsupported", None)
        for _ in range(
            result.malformed + result.truncated + result.oversized + result.wrong_source
        ):
            note("received", None)
            note("rejected", None)
        for frame in result.frames:
            note("received", None)
            if profile != "synthetic":
                signed = frame.observation.mavlink_version == 2 and bool(
                    frame.raw_frame[2] & _SIGNED_FLAG
                )
                if signed != (profile == "sitl-signed"):
                    note("rejected", None)
                    continue
            note("accepted", None)
            sequence += 1
            if profile == "synthetic":
                sample = asdict(frame.observation)
                for key in ("received_at", "system_id", "component_id"):
                    sample.pop(key)
                record = Record(run_id, sequence, at, sample=sample)
            else:
                record = Record(run_id, sequence, at, frame=frame.raw_frame)
            if _queue_latest(waiting, record):
                note("dropped", None)


def _queue_latest(waiting: Queue[Record], record: Record) -> bool:
    try:
        waiting.put_nowait(record)
    except Full:
        # Single producer. The sender may already have freed a slot.
        try:
            waiting.get_nowait()
        except Empty:
            waiting.put_nowait(record)
            return False
        waiting.put_nowait(record)
        return True
    return False


def _send(
    runtime_dir: Path,
    intake_port: int,
    run_id: str,
    stop: Event,
    waiting: Queue[Record],
    note: Callable[[str, float | None], None],
) -> None:
    pending = None
    line: bytes = b""
    attempted = False
    delay = 1.0
    conn: ssl.SSLSocket | None = None
    reader: LineReader | None = None
    last_disconnect: str | None = None
    last_rejection: str | None = None
    try:
        while not stop.is_set():
            if pending is None:
                try:
                    pending = waiting.get(timeout=0.2)
                except Empty:
                    continue
                line = encode_record(pending)
                attempted = False
            if (
                datetime.now(UTC) - pending.observed_at
            ).total_seconds() > _MAX_RECORD_AGE:
                note("unresolved" if attempted else "dropped", None)
                pending = None
                continue
            try:
                if conn is None or reader is None:
                    note("connect_start", None)
                    conn, handshake_ms = connect_gateway(
                        runtime_dir, intake_port, run_id
                    )
                    reader = LineReader(conn)
                    note("handshake", handshake_ms)
                conn.settimeout(IO_TIMEOUT)
                time_start = monotonic()
                attempted = True
                conn.sendall(line)
                status, received_run, sequence, reason = decode_reply(reader.read())
                if received_run != run_id or sequence != pending.sequence:
                    raise ConnectionError("Unmatched acknowledgement")
                if status in ("committed", "duplicate"):
                    note(status, (monotonic() - time_start) * 1000)
                    note("acknowledged", None)
                    last_rejection = None
                    if last_disconnect is not None:
                        _LOG.info("Intake recovered and acknowledged telemetry")
                        last_disconnect = None
                elif status == "rejected":
                    note("rejected", None)
                    if (reason or "unspecified") != last_rejection:
                        _LOG.warning("Intake rejected telemetry: %.160r", reason)
                        last_rejection = reason or "unspecified"
                else:
                    raise ConnectionError(f"Intake requested a retry: {reason!r}")
                pending = None
                delay = 1.0
            except (OSError, EOFError, Reject) as error:
                description = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
                if description != last_disconnect:
                    _LOG.warning("Intake unavailable, retrying: %.160r", description)
                    last_disconnect = description
                if conn is not None:
                    conn.close()
                    conn = None
                reader = None
                stop.wait(delay)
                delay = min(delay * 2, 10.0)
    finally:
        if pending is not None:
            note("unresolved" if attempted else "dropped", None)
        if conn is not None:
            conn.close()
