"""Measure the local synthetic IDS and secure intake without changing application code."""

import argparse
import json
import os
import socket
import ssl
import subprocess
import sys
from base64 import b64encode
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPSConnection
from itertools import cycle, islice
from math import ceil
from pathlib import Path
from sqlite3 import Connection
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter, process_time, sleep
from unittest.mock import patch
from uuid import uuid4

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from sentinel_uav import ids
from sentinel_uav.backend import create_app
from sentinel_uav.database import open_database, write_transaction
from sentinel_uav.identity import open_identity
from sentinel_uav.ml.anomaly import AnomalyModel, synthetic_schedule
from sentinel_uav.ml.features import FeatureWindow, WindowObservation, extract_window
from sentinel_uav.secure.gateway import connect_gateway
from sentinel_uav.secure.intake import IntakeServer
from sentinel_uav.secure.model import Record, Registration, Result
from sentinel_uav.secure.pki import (
    browser_credentials,
    initialize_browser_https,
    initialize_lab,
)
from sentinel_uav.secure.store import open_secure_store, prepare_store
from sentinel_uav.secure.verifier import verify
from sentinel_uav.secure.wire import LineReader, decode_reply, encode_record


def utc() -> datetime:
    return datetime.now(UTC)


def summarize(values: Sequence[float]) -> dict[str, int | float | None]:
    return {
        "n": len(values),
        "median": median(values) if values else None,
        "p95_nearest_rank": sorted(values)[ceil(0.95 * len(values)) - 1]
        if values
        else None,
        "max": max(values) if values else None,
    }


def setup(root: Path) -> str:
    fingerprint, expiry, _ = initialize_lab(root, signed=False)
    prepare_store(root)
    with open_secure_store(root) as store:
        store.register(
            Registration(
                "local-gateway",
                "local-uav",
                fingerprint,
                "synthetic",
                expiry,
                1,
                1,
                1,
                None,
            )
        )
    return fingerprint


@contextmanager
def backend(root: Path, models: Path | None) -> Iterator[tuple[int, int, Path, Path]]:
    ca = initialize_browser_https(root)
    cert, key = browser_credentials(root)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = create_app(root, port=port, intake_port=0, models_dir=models)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                port=port,
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
                log_level="error",
            )
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = perf_counter() + 8
            while (
                thread.is_alive() and not server.started and perf_counter() < deadline
            ):
                sleep(0.02)
            if not server.started:
                raise RuntimeError("Disposable backend did not start")
            yield port, app.state.intake.port, ca, cert
        finally:
            server.should_exit = True
            thread.join(12)
            if thread.is_alive():
                raise RuntimeError("Disposable backend did not stop")


@dataclass
class WindowTiming:
    poll_started_at: datetime
    feature_ms: float | None = None
    inference_ms: float | None = None
    persistence_ms: float | None = None
    committed_at: datetime | None = None


@contextmanager
def timed() -> Iterator[
    tuple[dict[tuple[str, datetime], WindowTiming], list[float], list[float]]
]:
    windows: dict[tuple[str, datetime], WindowTiming] = {}
    load_ms: list[float] = []
    intake_ms: list[float] = []
    current: ContextVar[tuple[str, datetime]] = ContextVar("assessment_window")
    assess = ids.IdsMonitor._assess
    score = AnomalyModel.score
    load = ids._load_model
    process = IntakeServer._process

    def feature(
        profile: str, start: datetime, rows: Sequence[WindowObservation]
    ) -> FeatureWindow | None:
        before = perf_counter()
        result = extract_window(profile, start, rows)
        windows[current.get()].feature_ms = (perf_counter() - before) * 1000
        return result

    def inference(model: AnomalyModel, window: FeatureWindow) -> float:
        before = perf_counter()
        result = score(model, window)
        windows[current.get()].inference_ms = (perf_counter() - before) * 1000
        return result

    @contextmanager
    def persist(db: Connection) -> Iterator[None]:
        before = perf_counter()
        with write_transaction(db):
            yield
        stages = windows[current.get()]
        stages.persistence_ms = (perf_counter() - before) * 1000
        stages.committed_at = utc()

    def assessment(
        monitor: ids.IdsMonitor,
        db: Connection,
        run: str,
        profile: str,
        start: datetime,
        model: AnomalyModel,
    ) -> None:
        key = run, start
        token = current.set(key)
        entry = windows.setdefault(key, WindowTiming(utc()))
        try:
            assess(monitor, db, run, profile, start, model)
        finally:
            current.reset(token)
            if entry.committed_at is None:
                windows.pop(key, None)

    def model_load(directory: Path, profile: str) -> AnomalyModel | None:
        before = perf_counter()
        model = load(directory, profile)
        load_ms.append((perf_counter() - before) * 1000)
        return model

    def intake(
        server: IntakeServer, fingerprint: str, record: Record, digest: str
    ) -> Result:
        before = perf_counter()
        result = process(server, fingerprint, record, digest)
        if result.status == "committed":
            intake_ms.append((perf_counter() - before) * 1000)
        return result

    with (
        patch.object(ids, "extract_window", feature),
        patch.object(AnomalyModel, "score", inference),
        patch.object(ids, "write_transaction", persist),
        patch.object(ids, "_load_model", model_load),
        patch.object(ids.IdsMonitor, "_assess", assessment),
        patch.object(IntakeServer, "_process", intake),
    ):
        yield windows, load_ms, intake_ms


def record(run: str, sequence: int, kind: str, at: datetime) -> Record:
    return Record(
        run,
        sequence,
        at,
        sample={"message_type": kind, "mavlink_version": 2, "frame_length": 32},
    )


def transmit(channel: ssl.SSLSocket, replies: LineReader, sample: Record) -> float:
    encoded = encode_record(sample)
    before = perf_counter()
    channel.sendall(encoded)
    reply = decode_reply(replies.read())
    elapsed = (perf_counter() - before) * 1000
    if reply[:3] != ("committed", sample.run_id, sample.sequence):
        raise RuntimeError(f"Synthetic observation did not commit: {reply!r}")
    return elapsed


def wait_until(deadline: float) -> None:
    sleep(max(0, deadline - perf_counter()))


def read_overview(port: int, ca: Path, password: str, run: str) -> datetime | None:
    origin = f"https://127.0.0.1:{port}"
    connection = HTTPSConnection(
        "127.0.0.1", port, timeout=5, context=ssl.create_default_context(cafile=str(ca))
    )
    try:
        connection.request(
            "POST",
            "/api/login",
            json.dumps({"username": "admin", "password": password}),
            {"Origin": origin, "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        response.read()
        cookie = response.getheader("Set-Cookie")
        if response.status != 200 or cookie is None:
            raise RuntimeError("Disposable dashboard login failed")
        deadline = perf_counter() + 75
        while perf_counter() < deadline:
            before = perf_counter()
            connection.request(
                "GET", "/api/ids/overview", headers={"Cookie": cookie.split(";", 1)[0]}
            )
            response = connection.getresponse()
            data = json.loads(response.read())
            if response.status != 200:
                raise RuntimeError("Dashboard overview API failed")
            if any(
                row["run_id"] == run and row["status"] == "anomaly"
                for row in data["recent_windows"]
            ):
                return utc()
            wait_until(before + 5)
        return None
    finally:
        connection.close()


BROWSER_PROBE = """
const fs = require('node:fs');
const options = JSON.parse(fs.readFileSync(0, 'utf8'));
const {chromium} = require(options.playwright);
(async () => {
  const browser = await chromium.launch({
    executablePath: options.executable,
    args: ['--ignore-certificate-errors-spki-list=' + options.spki]
  });
  try {
    const page = await browser.newPage();
    await page.goto(options.origin);
    const status = await page.evaluate(async (password) => {
      const response = await fetch('/api/login', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({username: 'admin', password})
      });
      return response.status;
    }, options.password);
    if (status !== 200) throw new Error('Local sign-in failed');
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#ids-anomalies')?.textContent === '0');
    const renderedAt = await page.evaluate(() => new Promise((resolve) => {
      const metric = document.querySelector('#ids-anomalies');
      const observer = new MutationObserver(() => {
        if (Number(metric.textContent) > 0) {
          observer.disconnect();
          resolve(new Date().toISOString());
        }
      });
      observer.observe(metric, {childList: true, subtree: true, characterData: true});
      setTimeout(() => resolve(null), 75000);
    }));
    console.log(JSON.stringify(renderedAt));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
"""


def dashboard(
    port: int,
    ca: Path,
    cert: Path,
    password: str,
    run: str,
    playwright: Path | None,
    chromium: Path | None,
) -> datetime | None:
    if playwright is None:
        return read_overview(port, ca, password, run)
    public_key = x509.load_pem_x509_certificate(cert.read_bytes()).public_key()
    spki = public_key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    completed = subprocess.run(
        ["node", "-e", BROWSER_PROBE],
        input=json.dumps(
            {
                "playwright": str(playwright),
                "origin": f"https://127.0.0.1:{port}",
                "spki": b64encode(sha256(spki).digest()).decode(),
                "password": password,
                **({"executable": str(chromium)} if chromium else {}),
            }
        ),
        capture_output=True,
        text=True,
        check=True,
        timeout=85,
    )
    value = json.loads(completed.stdout)
    return datetime.fromisoformat(value) if value else None


def latency(
    root: Path,
    models: Path,
    seed: int,
    onset_s: int,
    playwright: Path | None,
    chromium: Path | None,
    windows: dict[tuple[str, datetime], WindowTiming],
) -> dict[str, object]:
    setup(root)
    password = uuid4().hex
    with open_identity(root) as identity:
        identity.bootstrap("admin", password)
    run = str(uuid4())
    onset = None
    with (
        backend(root, models) as (port, intake_port, ca, cert),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        visible = pool.submit(
            dashboard, port, ca, cert, password, run, playwright, chromium
        )
        channel, _ = connect_gateway(root, intake_port, run)
        with channel:
            replies = LineReader(channel)
            begin = perf_counter()
            trace = [
                (at, kind)
                for at, kind in synthetic_schedule(seed, windows=3)
                if kind != "HEARTBEAT" or not onset_s <= at < onset_s + 15
            ]
            for seq, (at, kind) in enumerate(trace, 1):
                if visible.done():
                    break
                if onset is None and at >= onset_s:
                    wait_until(begin + onset_s)
                    onset = utc()
                wait_until(begin + at)
                transmit(channel, replies, record(run, seq, kind, utc()))
            rendered = visible.result()
        with open_database(root) as db:
            first = db.execute(
                """SELECT window_start, window_end, assessed_at, observation_count, score,
                          threshold, model_version FROM ids_assessments
                   WHERE run_id = ? AND status = 'anomaly' ORDER BY window_start LIMIT 1""",
                (run,),
            ).fetchone()
    if first is None:
        return {
            "seed": seed,
            "alert": False,
            "onset_utc": onset.isoformat() if onset else None,
        }
    start, end, assessed = (datetime.fromisoformat(value) for value in first[:3])
    stages = windows[run, start]
    commit = stages.committed_at
    if onset is None or commit is None:
        raise RuntimeError("Missing fixture onset or observed commit time")
    return {
        "seed": seed,
        "alert": True,
        "model": first[6],
        "observations": first[3],
        "score": first[4],
        "threshold": first[5],
        "window_start_utc": start.isoformat(),
        "onset_utc": onset.isoformat(),
        "assessed_at_utc": assessed.isoformat(),
        "committed_at_utc": commit.isoformat(),
        "dashboard_at_utc": rendered.isoformat() if rendered else None,
        "observation_window_s": (end - start).total_seconds(),
        "onset_to_window_end_s": (end - onset).total_seconds(),
        "settlement_s": ids._LATE_GRACE.total_seconds(),
        "scorer_scheduling_after_settlement_s": (
            stages.poll_started_at - end - ids._LATE_GRACE
        ).total_seconds(),
        "feature_ms": stages.feature_ms,
        "inference_ms": stages.inference_ms,
        "persistence_ms": stages.persistence_ms,
        "window_start_to_commit_s": (commit - start).total_seconds(),
        "onset_to_commit_s": (commit - onset).total_seconds(),
        "commit_to_dashboard_s": (rendered - commit).total_seconds()
        if rendered
        else None,
        "onset_to_dashboard_s": (rendered - onset).total_seconds()
        if rendered
        else None,
    }


def latency_trials(
    root: Path, models: Path, playwright: Path | None, chromium: Path | None
) -> dict[str, object]:
    cases = ((29001, 3), (29002, 8), (29003, 13))
    with timed() as (windows, _, _), ThreadPoolExecutor(max_workers=len(cases)) as pool:
        jobs = [
            pool.submit(
                latency,
                root / str(seed),
                models,
                seed,
                onset,
                playwright,
                chromium,
                windows,
            )
            for seed, onset in cases
        ]
        details = [job.result() for job in jobs]
    return {
        "dashboard_observer": "Chromium DOM mutation"
        if playwright
        else "five-second HTTPS API poll",
        "cases": details,
    }


def resident_mib() -> float | None:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MemoryCounters(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t)
                for name in (
                    "peak_ws",
                    "working_set",
                    "peak_paged",
                    "paged",
                    "peak_nonpaged",
                    "nonpaged",
                    "page",
                    "peak_page",
                )
            ]

        process = ctypes.windll.kernel32.GetCurrentProcess
        process.restype = wintypes.HANDLE
        memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
        memory_info.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(MemoryCounters),
            wintypes.DWORD,
        ]
        counters = MemoryCounters()
        counters.size = ctypes.sizeof(counters)
        if not memory_info(process(), ctypes.byref(counters), counters.size):
            raise ctypes.WinError()
        return int(counters.working_set) / 2**20
    if sys.platform == "linux":
        resident_pages = int(Path("/proc/self/statm").read_text().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE") / 2**20
    return None


def overhead(root: Path, models: Path | None) -> dict[str, object]:
    cold_records, steady_records = 120, 80
    fingerprint = setup(root)
    run = str(uuid4())
    with (
        timed() as (windows, load_ms, intake_ms),
        backend(root, models) as (_, intake_port, _, _),
    ):
        # Reuse production acceptance at the fixture's logical clock to provide prior committed history.
        # The measurement itself transmits current records through the real mTLS listener.
        start = utc() - timedelta(seconds=54)
        prior = synthetic_schedule(29501, windows=1)
        with open_secure_store(root) as store:
            if store.hello(fingerprint, run, start).status != "ready":
                raise RuntimeError("Failed to establish benchmark history")
            for sequence, (offset, kind) in enumerate(prior, 1):
                at = start + timedelta(seconds=offset)
                sample = record(run, sequence, kind, at)
                digest = sha256(encode_record(sample)).hexdigest()
                if (
                    store.accept(fingerprint, sample, digest, at, verify).status
                    != "committed"
                ):
                    raise RuntimeError("Failed to store benchmark history")
        channel, handshake = connect_gateway(root, intake_port, run)
        ack: list[float] = []
        rss: list[float] = []
        with channel:
            replies = LineReader(channel)
            started, cpu_call = perf_counter(), process_time()
            steady_cpu_start = cpu_call
            steady_wall_start = started
            first_score_ready = False
            population = ("HEARTBEAT", "GLOBAL_POSITION_INT", "SYS_STATUS")
            for index, kind in enumerate(
                islice(cycle(population), cold_records + steady_records)
            ):
                wait_until(started + index / 10)
                if index == cold_records:
                    steady_wall_start, steady_cpu_start = perf_counter(), process_time()
                    first_score_ready = any(
                        row.committed_at is not None for row in windows.values()
                    )
                sample = record(run, len(prior) + index + 1, kind, utc())
                ack.append(transmit(channel, replies, sample))
                if index % 10 == 0 or index == cold_records + steady_records - 1:
                    resident = resident_mib()
                    if resident is not None:
                        rss.append(resident)
            wait_until(started + (cold_records + steady_records) / 10)
            finished, cpu_finished = perf_counter(), process_time()
        if len(ack) != len(intake_ms) or len(windows) != (models is not None):
            raise RuntimeError("Unexpected secure record or warm window count")
        with open_database(root) as db:
            commits = db.execute(
                "SELECT count(*) FROM secure_observations WHERE run_id = ?", (run,)
            ).fetchone()[0]
            if commits != len(prior) + len(ack):
                raise RuntimeError("Acknowledgements disagree with stored observations")
    return {
        "ml_enabled": models is not None,
        "wall_s": finished - started,
        "cpu_s": cpu_finished - cpu_call,
        "cpu_pct_one_core": 100 * (cpu_finished - cpu_call) / (finished - started),
        "working_set_initial_mib": rss[0] if rss else None,
        "working_set_final_mib": rss[-1] if rss else None,
        "working_set_max_sample_mib": max(rss) if rss else None,
        "tls_handshake_ms": handshake,
        "scored_windows": len(windows),
        "model_load_ms": summarize(load_ms),
        "inference_ms": summarize(
            [
                row.inference_ms
                for row in windows.values()
                if row.inference_ms is not None
            ]
        ),
        "cold_interval": {
            "wall_s": steady_wall_start - started,
            "cpu_s": steady_cpu_start - cpu_call,
            "cpu_pct_one_core": 100
            * (steady_cpu_start - cpu_call)
            / (steady_wall_start - started),
            "ack_ms": summarize(ack[:cold_records]),
            "intake_processing_ms": summarize(intake_ms[:cold_records]),
        },
        "later_interval": {
            "first_score_committed_before_interval": first_score_ready,
            "wall_s": finished - steady_wall_start,
            "cpu_s": cpu_finished - steady_cpu_start,
            "cpu_pct_one_core": 100
            * (cpu_finished - steady_cpu_start)
            / (finished - steady_wall_start),
            "ack_ms": summarize(ack[cold_records:]),
            "intake_processing_ms": summarize(intake_ms[cold_records:]),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-dir", type=Path, required=True)
    parser.add_argument("--experiment", choices=("latency", "overhead"), required=True)
    parser.add_argument(
        "--playwright",
        type=Path,
        help="Optional JavaScript Playwright package directory",
    )
    parser.add_argument(
        "--chromium", type=Path, help="Optional installed Chromium executable"
    )
    parser.add_argument(
        "--overhead-trial", choices=("enabled", "disabled"), help=argparse.SUPPRESS
    )
    args = parser.parse_args()
    models = args.models_dir.resolve()
    if args.experiment == "overhead" and args.overhead_trial is None:
        results = []
        for trial in ("disabled", "enabled", "enabled", "disabled"):
            child = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    "--models-dir",
                    str(models),
                    "--experiment",
                    "overhead",
                    "--overhead-trial",
                    trial,
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if child.returncode:
                raise RuntimeError(child.stderr)
            results.append(json.loads(child.stdout))
        print(json.dumps({"trials": results}, indent=2, allow_nan=False))
        return
    with TemporaryDirectory(prefix="sentinel-runtime-research-") as temporary:
        root = Path(temporary)
        outcome = (
            latency_trials(root, models, args.playwright, args.chromium)
            if args.experiment == "latency"
            else overhead(
                root / "runtime", models if args.overhead_trial == "enabled" else None
            )
        )
    print(json.dumps(outcome, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
