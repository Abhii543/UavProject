import json
import math
import os
import platform
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from threading import Event, Lock
from uuid import uuid4

import pytest

from sentinel_uav.database import open_database
from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.gateway import connect_gateway, run_gateway
from sentinel_uav.secure.intake import IntakeServer

_SITL_REVISION = "6034266b5abffd36fb4b89f0bf61fb6db8aed85d"
_HANDSHAKES = 10
_WARMUP_SECONDS = 10
_OBSERVATION_SECONDS = 60
_ACK_SAMPLE_LIMIT = 100
_INTAKE_PORT = 9443
_MAVLINK_EPOCH = datetime(2015, 1, 1, tzinfo=UTC)


class Measurements:
    def __init__(self) -> None:
        self._lock = Lock()
        self._phase = "warmup"
        self.counts: dict[str, Counter[str]] = {}
        self.ack_ms: list[float] = []
        self.reconnect_at: float | None = None
        self.recovered_at: float | None = None
        self.recovered = Event()

    def phase(self, name: str) -> None:
        with self._lock:
            self._phase = name

    def observe(self, event: str, elapsed_ms: float | None) -> None:
        with self._lock:
            phase = self._phase
            self.counts.setdefault(phase, Counter())[event] += 1
            if (
                phase == "steady"
                and event == "committed"
                and elapsed_ms is not None
                and len(self.ack_ms) < _ACK_SAMPLE_LIMIT
            ):
                self.ack_ms.append(elapsed_ms)
            if phase in ("restart", "recovery"):
                if event == "connect_start" and self.reconnect_at is None:
                    self.reconnect_at = time.monotonic()
                if (
                    phase == "recovery"
                    and event == "committed"
                    and self.recovered_at is None
                ):
                    self.recovered_at = time.monotonic()
                    self.recovered.set()


def _command(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=10).strip()


def _checked_sitl() -> tuple[int, str]:
    assert sys.platform == "linux", "The signed SITL experiment runs inside Ubuntu WSL2"
    release = Path("/proc/sys/kernel/osrelease").read_text(encoding="utf-8").strip()
    assert "wsl2" in release.casefold(), "Expected the local WSL2 kernel"
    checkout = Path.home() / "src/ardupilot"
    revision = _command("git", "-C", str(checkout), "rev-parse", "HEAD")
    assert revision == _SITL_REVISION, (
        "The installed ArduPilot revision differs from the pin"
    )
    binary = (checkout / "build/sitl/bin/arducopter").resolve(strict=True)
    pids = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdecimal():
            try:
                if (entry / "exe").resolve(strict=True) == binary:
                    pids.append(int(entry.name))
            except (OSError, RuntimeError):
                continue
    assert len(pids) == 1, (
        "Start exactly one local instance of the pinned ArduCopter binary"
    )
    return pids[0], release


def _capture_bindings(sitl_pid: int, udp_port: int) -> list[str]:
    sockets = _command("ss", "-H", "-antup").splitlines()
    unix_sockets = _command("ss", "-H", "-axp").splitlines()
    owner = f"pid={sitl_pid},"
    simulator = [line for line in sockets if owner in line]
    expected = {"udp": f"127.0.0.1:{udp_port}", "tcp": f"127.0.0.1:{_INTAKE_PORT}"}
    listeners = []
    for kind, address in expected.items():
        port = address.rsplit(":", 1)[-1]
        matches = [
            line
            for line in sockets
            if (fields := line.split())[0] == kind
            and fields[4].rsplit(":", 1)[-1] == port
        ]
        assert matches and all(line.split()[4] == address for line in matches), (
            f"Expected exclusive IPv4 loopback binding for {kind} port {port}"
        )
        listeners.extend(matches)
    assert simulator and all(
        line.split()[4].startswith("127.0.0.1:") for line in simulator
    )
    assert any(line.split()[5] == expected["udp"] for line in simulator), (
        "The pinned simulator did not own the direct UDP feed"
    )
    private_rc = [
        line for line in unix_sockets if owner in line and "rcin.sock" in line
    ]
    assert private_rc, "Expected the simulator RC input to use the local Unix socket"
    return [*listeners, *simulator, *private_rc]


def _wait_while_running(gateway: Future[dict[str, int]], seconds: float) -> None:
    if wait((gateway,), timeout=seconds).done:
        gateway.result()
        pytest.fail("The gateway stopped before the observation window ended")


def _sample_summary(samples: list[float], unit: str) -> dict[str, float | int | None]:
    ordered = sorted(samples)
    return {
        "samples": len(ordered),
        f"median_{unit}": median(ordered) if ordered else None,
        f"p95_{unit}": ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None,
    }


def _persisted(
    runtime_dir: Path, run_id: str
) -> tuple[str, dict[str, int], int, int, list[float]]:
    with open_database(runtime_dir) as connection:
        run = connection.execute(
            "SELECT source FROM simulation_runs WHERE id = ?", (run_id,)
        ).fetchone()
        assert run is not None
        rows = connection.execute(
            """
            SELECT message_type, COUNT(*) FROM telemetry_observations
            WHERE run_id = ? AND authentication = 'verified' AND mavlink_version = 2
            GROUP BY message_type
            """,
            (run_id,),
        ).fetchall()
        total, armed = connection.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(CASE WHEN armed = 1 THEN 1 ELSE 0 END), 0)
            FROM telemetry_observations WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        clocks = connection.execute(
            """
            SELECT secure.signing_timestamp, observation.received_at_utc
            FROM secure_observations AS secure
            JOIN telemetry_observations AS observation ON observation.id = secure.observation_id
            WHERE secure.run_id = ? AND secure.signing_timestamp IS NOT NULL
                AND observation.authentication = 'verified'
            ORDER BY secure.gateway_sequence
            """,
            (run_id,),
        ).fetchall()

    offsets = []
    for signing_ticks, received_at_utc in clocks:
        since_epoch = datetime.fromisoformat(received_at_utc) - _MAVLINK_EPOCH
        received_us = (
            since_epoch.days * 86400 + since_epoch.seconds
        ) * 1_000_000 + since_epoch.microseconds
        offsets.append((signing_ticks * 10 - received_us) / 1_000_000)
    return run[0], dict(rows), total, armed, offsets


@pytest.mark.signed_sitl
def test_signed_sitl_acceptance(pytestconfig: pytest.Config) -> None:
    selected = pytestconfig.getoption("--secure-runtime-dir")
    assert selected, "Pass the dedicated lab path with --secure-runtime-dir"
    runtime_dir = resolve_runtime_directory(Path(selected))
    udp_port = int(pytestconfig.getoption("--sitl-port"))
    future_limit = float(pytestconfig.getoption("--signing-future-seconds"))
    assert math.isfinite(future_limit) and future_limit >= 0, (
        "Invalid future clock ceiling"
    )
    assert not _command("git", "status", "--porcelain"), (
        "Use the reviewed application checkpoint"
    )
    simulator_pid, release = _checked_sitl()
    run_id = str(uuid4())
    started_at = datetime.now(UTC).isoformat()
    evidence = Measurements()
    stop = Event()
    handshake_ms = []
    ciphers = set()
    with ThreadPoolExecutor(max_workers=1) as tasks, ExitStack() as listener:
        listener.enter_context(
            IntakeServer(runtime_dir, port=_INTAKE_PORT, future_limit=future_limit)
        )
        for _ in range(_HANDSHAKES):
            channel, elapsed_ms = connect_gateway(runtime_dir, _INTAKE_PORT, run_id)
            with channel:
                assert channel.version() == "TLSv1.3"
                assert channel.getpeername()[0] == "127.0.0.1"
                assert not channel.session_reused
                cipher = channel.cipher()
                assert cipher is not None
                ciphers.add(cipher[0])
                handshake_ms.append(elapsed_ms)
            # Let the listener release the prior admission before the next probe.
            time.sleep(0.15)
        warmup_at = time.monotonic()
        gateway = tasks.submit(
            run_gateway,
            runtime_dir,
            "sitl-signed",
            sitl_port=udp_port,
            intake_port=_INTAKE_PORT,
            stop=stop,
            run_id=run_id,
            on_event=evidence.observe,
        )
        try:
            _wait_while_running(gateway, _WARMUP_SECONDS)
            bindings = _capture_bindings(simulator_pid, udp_port)
            steady_at = time.monotonic()
            evidence.phase("steady")
            _wait_while_running(gateway, _OBSERVATION_SECONDS)
            evidence.phase("restart")
            restart_at = time.monotonic()
            listener.close()
            evidence.phase("recovery")
            listener.enter_context(
                IntakeServer(runtime_dir, port=_INTAKE_PORT, future_limit=future_limit)
            )
            ready_at = time.monotonic()
            recovered = evidence.recovered.wait(20)
        finally:
            stop.set()
        gateway_counts = gateway.result(timeout=15)

    source, signed_counts, committed_rows, armed, signing_clock_offsets = _persisted(
        runtime_dir, run_id
    )
    recovery_ms = None
    if evidence.reconnect_at is not None and evidence.recovered_at is not None:
        recovery_ms = (evidence.recovered_at - evidence.reconnect_at) * 1000
    report = {
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "application_revision": _command("git", "rev-parse", "HEAD"),
        "ardupilot_revision": _SITL_REVISION,
        "python": platform.python_version(),
        "distribution": platform.freedesktop_os_release().get("PRETTY_NAME"),
        "linux_kernel": release,
        "simulator_pid": simulator_pid,
        "run_id": run_id,
        "source": source,
        "bindings": bindings,
        "tls_version": "TLSv1.3",
        "tls_ciphers": sorted(ciphers),
        "warmup_seconds": _WARMUP_SECONDS,
        "warmup_elapsed_seconds": steady_at - warmup_at,
        "steady_observation_seconds": _OBSERVATION_SECONDS,
        "steady_observation_elapsed_seconds": restart_at - steady_at,
        "handshake": _sample_summary(handshake_ms, "ms"),
        "committed_ack_latency": _sample_summary(evidence.ack_ms, "ms"),
        "reconnect_attempt_to_new_commit_ack_ms": recovery_ms,
        "backend_restart_operation_ms": (ready_at - restart_at) * 1000,
        "gateway_counts": gateway_counts,
        "observed_events_by_window": {
            name: dict(counts) for name, counts in evidence.counts.items()
        },
        "committed_rows": committed_rows,
        "signed_observations_by_type": signed_counts,
        "configured_signing_future_ceiling_seconds": future_limit,
        "accepted_signing_clock_offsets": {
            **_sample_summary(signing_clock_offsets, "seconds"),
            "min_seconds": min(signing_clock_offsets, default=None),
            "max_seconds": max(signing_clock_offsets, default=None),
        },
        "armed_observations": armed,
    }
    output = runtime_dir / f"phase3-signed-sitl-{run_id}.json"
    with os.fdopen(
        os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as handle:
        json.dump(
            {
                **report,
                "handshake_samples_ms": handshake_ms,
                "committed_ack_samples_ms": evidence.ack_ms,
                "accepted_signing_clock_offset_samples_seconds": signing_clock_offsets,
            },
            handle,
            indent=2,
        )
        handle.write("\n")
    print(f"Signed SITL evidence: {output}")
    print(json.dumps(report, indent=2))

    assert source == "sitl"
    assert signed_counts.get("HEARTBEAT", 0) >= 3
    assert signed_counts.get("GLOBAL_POSITION_INT", 0) >= 1
    assert sum(signed_counts.values()) == committed_rows
    assert len(signing_clock_offsets) == committed_rows
    assert armed == 0, "The stationary test run should remain disarmed"
    assert evidence.ack_ms, (
        "No successful storage ACK was measured during the steady window"
    )
    assert recovered and recovery_ms is not None and recovery_ms >= 0
