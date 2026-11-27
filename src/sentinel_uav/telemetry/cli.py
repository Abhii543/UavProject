"""Command-line status and history for the local telemetry collector."""

import argparse
import json
import signal
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from itertools import cycle
from math import isfinite
from pathlib import Path
from threading import Event
from time import monotonic, sleep

from sentinel_uav.telemetry.collector import CollectionConfig, Collector
from sentinel_uav.telemetry.decoder import decode_datagram
from sentinel_uav.telemetry.fixtures import synthetic_datagrams
from sentinel_uav.telemetry.model import Source
from sentinel_uav.telemetry.receiver import open_receiver
from sentinel_uav.telemetry.store import open_store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser(
        "collect", help="Collect a local SITL or synthetic feed"
    )
    collect.add_argument("--source", choices=("sitl", "synthetic"), required=True)
    collect.add_argument("--uav-id", type=_uav_id)
    collect.add_argument(
        "--system-id", type=int, choices=range(1, 256), default=1, metavar="1–255"
    )
    collect.add_argument(
        "--component-id", type=int, choices=range(1, 256), default=1, metavar="1–255"
    )
    collect.add_argument("--port", type=_port, default=14550)
    collect.add_argument("--startup-timeout", type=_seconds, default=15.0)
    collect.add_argument("--heartbeat-timeout", type=_seconds, default=5.0)
    collect.add_argument("--freshness", type=_seconds, default=5.0)
    collect.add_argument("--duration", type=_seconds)
    collect.add_argument("--runtime-dir", type=Path)

    history = commands.add_parser(
        "history", help="Read observations and transitions for a run"
    )
    history.add_argument("--run-id", required=True)
    history.add_argument(
        "--limit", type=int, choices=range(1, 101), default=20, metavar="1–100"
    )
    history.add_argument("--runtime-dir", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "collect":
            if args.source == "synthetic" and (args.system_id, args.component_id) != (
                1,
                1,
            ):
                parser.error(
                    "The synthetic fixture uses system ID 1 and component ID 1"
                )
            return _collect(args)
        with open_store(args.runtime_dir) as store:
            recorded = store.history(args.run_id, args.limit)
        if recorded is None:
            print(f"Unknown run: {args.run_id}", file=sys.stderr)
            return 1
        print(json.dumps(recorded, allow_nan=False))
        return 0
    except (OSError, RuntimeError, sqlite3.Error, ValueError) as error:
        print(f"Telemetry error: {error}", file=sys.stderr)
        return 1


def _collect(args: argparse.Namespace) -> int:
    source: Source = args.source
    config = CollectionConfig(
        source,
        args.uav_id or ("sitl-copter" if source == "sitl" else "synthetic-demo"),
        args.system_id,
        args.component_id,
        args.startup_timeout,
        args.heartbeat_timeout,
        args.freshness,
    )
    stopped = Event()
    with ExitStack() as stack:
        for name in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(name, lambda *_: stopped.set())
            stack.callback(signal.signal, name, previous)

        receive: Callable[[], bytes | None]
        if source == "sitl":
            receive = stack.enter_context(open_receiver(args.port)).read
        else:
            receive = _synthetic_reader()
        store = stack.enter_context(open_store(args.runtime_dir))
        start = monotonic()
        collector = Collector(store, config, datetime.now(UTC), start)
        try:
            code = _receive_loop(
                collector, config, receive, stopped, start, args.duration
            )
        except (OSError, RuntimeError, sqlite3.Error, ValueError):
            # Preserve the original failure if the database also rejects the close.
            try:
                collector.close(datetime.now(UTC), reason="collection_error")
            except (OSError, RuntimeError, sqlite3.Error, ValueError):
                pass
            raise
        return code


def _receive_loop(
    collector: Collector,
    config: CollectionConfig,
    receive: Callable[[], bytes | None],
    stopped: Event,
    start: float,
    duration: float | None,
) -> int:
    issues: Counter[str] = Counter(
        dict.fromkeys(
            ("malformed", "truncated", "oversized", "unsupported", "wrong_source"), 0
        )
    )
    accepted: Counter[str] = Counter()

    def report(tick: float) -> None:
        snapshot = collector.snapshot(tick)
        snapshot.update(input_issues=dict(issues), accepted_messages=dict(accepted))
        print(json.dumps(snapshot, allow_nan=False), flush=True)

    report(start)
    last_report = start
    while not stopped.is_set() and (duration is None or monotonic() - start < duration):
        datagram = receive()
        if stopped.is_set():
            break
        timestamp = datetime.now(UTC)
        tick = monotonic()
        if collector.advance(timestamp, tick):
            report(tick)
            last_report = tick
        if collector.state == "initial_timeout":
            break

        changed = False
        if datagram is not None:
            result = decode_datagram(
                datagram, timestamp, config.system_id, config.component_id
            )
            issues.update(
                malformed=result.malformed,
                truncated=result.truncated,
                oversized=result.oversized,
                unsupported=result.unsupported,
                wrong_source=result.wrong_source,
            )
            observations = tuple(frame.observation for frame in result.frames)
            changed = collector.consume(observations, timestamp, tick)
            accepted.update(observation.message_type for observation in observations)
        report_tick = monotonic()
        if changed or report_tick - last_report >= 1.0:
            report(report_tick)
            last_report = report_tick

    ended_without_heartbeat = collector.state == "waiting" and not stopped.is_set()
    code = 2 if collector.state == "initial_timeout" or ended_without_heartbeat else 0
    reason = (
        "duration_elapsed_without_heartbeat" if ended_without_heartbeat else "shutdown"
    )
    collector.close(datetime.now(UTC), reason=reason)
    report(monotonic())
    return code


def _synthetic_reader() -> Callable[[], bytes]:
    frames = cycle(synthetic_datagrams())

    def read() -> bytes:
        sleep(0.1)
        return next(frames)

    return read


def _seconds(value: str) -> float:
    seconds = float(value)
    if not isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError(
            "Expected a finite number of seconds greater than zero"
        )
    return seconds


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Expected a UDP port from 1 to 65535")
    return port


def _uav_id(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("Expected a nonempty UAV ID")
    return value
