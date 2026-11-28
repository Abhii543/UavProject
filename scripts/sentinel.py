"""Setup and process ownership shared by the repository's shell entry points."""

import _thread
import argparse
import errno
import http.client
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from runpy import run_module
from threading import Event, Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

from sentinel_setup import (
    browser_context,
    check_registration,
    read_one,
    setup_lab,
    setup_models,
)

from sentinel_uav.ml.anomaly import load_anomaly_model
from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.pki import _make_directory

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
WINDOWS = sys.platform == "win32"
PROFILES = {"cyber": "synthetic", "sitl": "sitl-signed"}
SERVICES = ("backend", "gateway", "simulator")
PORT_SETTINGS = {"SENTINEL_HTTPS_PORT": 8443, "SENTINEL_INTAKE_PORT": 9443}
SITL_SETTINGS = (
    "SENTINEL_SITL_HOME", "SENTINEL_ARDUPILOT_DIR",
    "SENTINEL_ARDUPILOT_PYTHON", "SENTINEL_SITL_CACHE",
)


@dataclass(frozen=True)
class Run:
    directory: Path
    mode: str
    runtime: Path
    models: Path
    ports: tuple[int, int]
    sitl_settings: dict[str, str]


def state_root() -> Path:
    override = os.environ.get("SENTINEL_STATE_HOME")
    return resolve_runtime_directory(Path(override) if override else None)


def selected_paths(root: Path, mode: str) -> tuple[Path, Path]:
    runtime = Path(os.environ.get("SENTINEL_RUNTIME_DIR") or root / f"portable-{mode}")
    default_models = root / "portable-models"
    previous_models = root / "major-models"
    if not default_models.exists() and (previous_models / "synthetic-anomaly.json").is_file():
        default_models = previous_models
    models = Path(os.environ.get("SENTINEL_MODELS_DIR") or default_models)
    return resolve_runtime_directory(runtime), resolve_runtime_directory(models)


def tcp_ports() -> tuple[int, int]:
    https, intake = (int(os.environ.get(name) or default) for name, default in PORT_SETTINGS.items())
    if https == intake or any(not 1 <= port <= 65535 for port in (https, intake)):
        raise ValueError("Select two distinct TCP ports between 1 and 65535.")
    return https, intake


def gcs_url(port: int) -> str:
    return f"https://127.0.0.1:{port}/"


def signed_environment(runtime: Path, models: Path) -> dict[str, str]:
    default_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    https, intake = tcp_ports()
    return {
        **os.environ,
        "SENTINEL_RUNTIME_DIR": str(runtime),
        "SENTINEL_MODELS_DIR": str(models),
        "SENTINEL_HTTPS_PORT": str(https),
        "SENTINEL_INTAKE_PORT": str(intake),
        "SENTINEL_APP_PYTHON": sys.executable,
        "SENTINEL_SITL_HOME": os.environ.get("SENTINEL_SITL_HOME")
        or str(default_home / "sentinel-uav/sitl-toolchain"),
        "PYTHONUNBUFFERED": "1",
    }


@contextmanager
def claim(path: Path) -> Iterator[bool]:
    """An OS-owned lock is released automatically when the process exits."""
    with path.open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            def take() -> None:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def take() -> None:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        try:
            take()
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
        else:
            yield True


def active(directory: Path) -> bool:
    lock = directory / "supervisor.lock"
    if not lock.is_file():
        return False
    with claim(lock) as owned:
        return not owned


def current(directory: Path) -> Run | None:
    try:
        js = json.loads((directory / "current.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return Run(
        directory / UUID(js["id"]).hex, js["mode"], Path(js["runtime"]),
        Path(js["models"]), tuple(js.get("ports", PORT_SETTINGS.values())),
        {key: js["sitl"].get(key, "") for key in SITL_SETTINGS},
    )


def publish(path: Path, data: str) -> None:
    temporary = path.with_name(f".{path.name}-{uuid4().hex}")
    temporary.write_text(data, encoding="utf-8")
    try:
        # Readers on Windows can hold the old file briefly without delete sharing.
        for _ in range(20):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                sleep(0.025)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run_signed(action: str, runtime: Path, models: Path) -> None:
    subprocess.run(
        ["bash", str(ROOT / "scripts/setup-sitl.sh"), *([action] if action != "setup" else [])],
        cwd=ROOT,
        env=signed_environment(runtime, models),
        check=True,
    )


def check_lab(runtime: Path, mode: str) -> None:
    if not (runtime / "sentinel.sqlite3").is_file():
        raise RuntimeError(f"Run setup{' sitl' if mode == 'sitl' else ''} first. Runtime: {runtime}")
    check_registration(runtime, PROFILES[mode])
    if not read_one(runtime, "SELECT 1 FROM app_users WHERE role = 'administrator' LIMIT 1"):
        raise RuntimeError("Run setup in a terminal to finish administrator provisioning.")
    browser_context(runtime)
    if mode == "sitl" and not (runtime / "sitl/eeprom.bin").is_file():
        raise RuntimeError("Run setup sitl to finish commissioning the signed simulator.")


def wait_for(ready: Callable[[], bool], seconds: float, failure: str) -> None:
    deadline = monotonic() + seconds
    while not ready():
        if monotonic() >= deadline:
            raise RuntimeError(failure)
        sleep(0.2)


def port_available(port: int, kind: socket.SocketKind) -> bool:
    with socket.socket(socket.AF_INET, kind) as sock:
        if WINDOWS:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif kind == socket.SOCK_STREAM:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def check_ports(mode: str) -> None:
    ports = [(port, socket.SOCK_STREAM) for port in tcp_ports()]
    if mode == "sitl":
        ports.extend([(14550, socket.SOCK_DGRAM), (14551, socket.SOCK_DGRAM)])
    for port, kind in ports:
        if not port_available(port, kind):
            raise RuntimeError(f"Local port {port} is busy. Stop its owner in its original terminal.")


def service_module(name: str, runtime: Path, models: Path) -> list[str]:
    https, intake = tcp_ports()
    if name == "backend":
        return [
            "sentinel_uav.backend", "serve", "--runtime-dir", str(runtime),
            "--models-dir", str(models), "--port", str(https), "--intake-port", str(intake),
        ]
    return [
        "sentinel_uav.secure", "gateway", "--runtime-dir", str(runtime),
        "--profile", "synthetic", "--demo-traffic", "interruption", "--demo-seed", "123",
        "--intake-port", str(intake),
    ]


def start_child(
    name: str, mode: str, runtime: Path, models: Path, logs: Path,
) -> subprocess.Popen[bytes]:
    if mode == "sitl":
        command = ["bash", str(ROOT / "scripts/signed-sitl.sh"), name]
    else:
        args = service_module(name, runtime, models)
        command = (
            [sys.executable, "-u", str(SCRIPT), "_worker", *args]
            if WINDOWS else [sys.executable, "-u", "-m", *args]
        )
    # The existing simulator launcher owns its main log and rotates it itself.
    output = logs / ("simulator-launcher.log" if name == "simulator" else f"{name}.log")
    with output.open("ab", buffering=0) as log:
        return subprocess.Popen(
            command,
            cwd=ROOT,
            env=signed_environment(runtime, models) if mode == "sitl" else None,
            stdin=subprocess.PIPE if WINDOWS else subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def stop_child(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is None:
        with suppress(ProcessLookupError, BrokenPipeError):
            if child.stdin is not None:
                child.stdin.close()
            else:
                child.terminate()
        try:
            child.wait(timeout=12)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    if child.stdin is not None:
        child.stdin.close()


def supervise(directory: Path, run: Path, mode: str, runtime: Path, models: Path) -> None:
    with claim(directory / "supervisor.lock") as owned:
        if not owned:
            raise RuntimeError("A SENTINEL supervisor is already running.")
        shutdown = Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: shutdown.set())
        children: dict[str, subprocess.Popen[bytes]] = {}
        request = run / "stop"
        phase = run / "phase"
        https, intake = tcp_ports()
        publish(
            directory / "current.json",
            json.dumps({
                "id": run.name, "mode": mode, "runtime": str(runtime), "models": str(models),
                "ports": [https, intake],
                "sitl": {key: os.environ.get(key, "") for key in SITL_SETTINGS},
            }),
        )

        def running() -> None:
            if shutdown.is_set() or request.exists():
                raise InterruptedError("Stop requested.")
            for name, child in children.items():
                if child.poll() is not None:
                    raise RuntimeError(f"{name} exited with status {child.returncode}. See {run}.")

        try:
            publish(phase, "Starting backend")
            check_ports(mode)
            profile = PROFILES[mode]
            baseline = read_one(runtime, "SELECT COALESCE(MAX(id),0) FROM telemetry_observations")[0]
            context = browser_context(runtime)
            children["backend"] = start_child("backend", mode, runtime, models, run)

            def https_ready() -> bool:
                running()
                connection = http.client.HTTPSConnection("127.0.0.1", https, context=context, timeout=1)
                try:
                    connection.request("GET", "/")
                    return connection.getresponse().status == 200
                except (OSError, http.client.HTTPException):
                    return False
                finally:
                    connection.close()

            wait_for(https_ready, 45, "Browser HTTPS did not become ready.")
            publish(phase, "Starting gateway")
            children["gateway"] = start_child("gateway", mode, runtime, models, run)
            if mode == "sitl":
                def gateway_listening() -> bool:
                    running()
                    return not port_available(14550, socket.SOCK_DGRAM)

                wait_for(gateway_listening, 15, "The gateway did not bind UDP 14550.")
                publish(phase, "Starting ArduCopter")
                children["simulator"] = start_child("simulator", mode, runtime, models, run)

            def intake_ready() -> bool:
                running()
                return read_one(
                    runtime,
                    """SELECT 1 FROM secure_observations AS s
                       JOIN secure_runs AS r ON r.run_id = s.run_id
                       JOIN telemetry_observations AS t ON t.id = s.observation_id
                       WHERE s.observation_id > ? AND r.profile = ?
                       AND t.message_type = 'HEARTBEAT'
                       AND (? = 'synthetic' OR s.signing_timestamp IS NOT NULL)
                       LIMIT 1""",
                    (baseline, profile, profile),
                ) is not None

            wait_for(intake_ready, 55, "No fresh heartbeat was committed by the secure intake.")
            publish(phase, "Ready")
            while True:
                running()
                sleep(0.25)
        except InterruptedError:
            publish(phase, "Stopping")
        except Exception as error:
            print(error, file=sys.stderr, flush=True)
            publish(phase, f"Failed: {error}")
        finally:
            request.touch()
            if (run / "console.lock").exists():
                with suppress(RuntimeError):
                    wait_for(
                        lambda: console_is_free(run), 12,
                        "The console did not release its terminal.",
                    )
            for child in reversed(children.values()):
                stop_child(child)
            if phase.read_text(encoding="utf-8") == "Stopping":
                publish(phase, "Stopped")


def console_is_free(run: Path) -> bool:
    with claim(run / "console.lock") as owned:
        return owned


def console(directory: Path, *, flight: bool = False) -> None:
    record = current(directory)
    if record is None or record.mode != "sitl" or not active(directory):
        raise RuntimeError("Start the signed stack first with bash scripts/start.sh sitl.")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Open a regular Ubuntu terminal and run bash scripts/console.sh.")
    run = record.directory
    with claim(run / "console.lock") as owned:
        stop = run / "stop"
        if not owned:
            raise RuntimeError("MAVProxy already has a terminal. Exit it before switching views.")
        if stop.exists() or (run / "phase").read_text(encoding="utf-8") != "Ready":
            raise RuntimeError("The signed stack is not ready for the interactive console.")
        # Inherit stdin, stdout and the terminal's foreground process group.
        env = signed_environment(record.runtime, record.models)
        for key, value in record.sitl_settings.items():
            if value:
                env[key] = value
            elif key != "SENTINEL_SITL_HOME":
                env.pop(key, None)
        previous = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            child = subprocess.Popen(
                ["bash", str(ROOT / "scripts/signed-sitl.sh"), "flight" if flight else "console"],
                cwd=ROOT, env=env,
            )
            try:
                while child.poll() is None and not stop.exists():
                    sleep(0.2)
            finally:
                stop_child(child)
            if child.returncode and not stop.exists():
                raise RuntimeError(f"MAVProxy exited with status {child.returncode}.")
        finally:
            signal.signal(signal.SIGINT, previous)


def open_terminal(title: str, args: list[str]) -> bool:
    command = [sys.executable, str(SCRIPT), *args]
    distro = os.environ.get("WSL_DISTRO_NAME")
    if WINDOWS:
        target = command
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE")
    elif distro and (wt := shutil.which("wt.exe")):
        target = [
            wt, "-w", "new", "new-tab", "--title", title, "wsl.exe",
            "--distribution", distro, "--cd", str(ROOT), "--", *command,
        ]
        flags = 0
    elif (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and (
        terminal := shutil.which("x-terminal-emulator")
    ):
        target = [terminal, "-e", *command]
        flags = 0
    else:
        return False
    try:
        subprocess.Popen(target, cwd=ROOT, creationflags=flags)
    except OSError:
        return False
    return True


def tail(path: Path, run: Path, title: str) -> None:
    print(f"{title}\n{path}\nPress Ctrl+C to close this log view.", flush=True)
    with path.open(encoding="utf-8", errors="replace") as stream:
        while True:
            for line in stream:
                print(line, end="", flush=True)
            if (run / "stop").exists():
                return
            sleep(0.25)


def stop_stack(directory: Path) -> None:
    if not active(directory):
        print("SENTINEL is stopped.")
        return
    record = current(directory)
    if record is None:
        raise RuntimeError("The supervisor is starting. Retry stop in a moment.")
    (record.directory / "stop").touch()
    wait_for(lambda: not active(directory), 60, "Services have not stopped. Check the private logs.")
    print("SENTINEL is stopped.")


def start_stack(directory: Path, mode: str, runtime: Path, models: Path) -> bool:
    if active(directory):
        raise RuntimeError("SENTINEL is already running. Use status or stop first.")
    run = _make_directory(directory / uuid4().hex)
    command = [
        sys.executable, "-u", str(SCRIPT), "_supervise",
        str(directory), str(run), mode, str(runtime), str(models),
    ]
    flags = getattr(subprocess, "DETACHED_PROCESS") if WINDOWS else 0
    with (run / "supervisor.log").open("ab", buffering=0) as log:
        parent = subprocess.Popen(
            command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, creationflags=flags, start_new_session=not WINDOWS,
            env=signed_environment(runtime, models) if mode == "sitl" else None,
        )

    def ready() -> bool:
        if parent.poll() is not None:
            raise RuntimeError(f"The supervisor exited. See {run / 'supervisor.log'}.")
        phase = run / "phase"
        if not phase.exists():
            return False
        state = phase.read_text(encoding="utf-8")
        if state.startswith("Failed"):
            raise RuntimeError(state)
        return state == "Ready"

    try:
        print(f"Starting SENTINEL {mode}. Service logs: {run}", flush=True)
        wait_for(ready, 125, "Startup timed out. Check the service logs.")
    except (Exception, KeyboardInterrupt):
        (run / "stop").touch()
        parent.wait(timeout=60)
        raise
    print(f"SENTINEL {mode} is ready at {gcs_url(tcp_ports()[0])}")
    if mode == "sitl":
        print("Flight menu: bash scripts/console.sh tui. Raw MAVProxy: bash scripts/console.sh.")
    if os.environ.get("SENTINEL_NO_TERMINALS") == "1":
        return False
    for name in SERVICES if mode == "sitl" else SERVICES[:2]:
        output = runtime / "sitl/ArduCopter.log" if name == "simulator" else run / f"{name}.log"
        open_terminal(f"SENTINEL {name}", ["_tail", str(output), str(run), f"SENTINEL {name}"])
    return (
        mode == "sitl"
        and not open_terminal("SENTINEL Flight Operations", ["_flight", str(directory)])
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )


def status(directory: Path) -> None:
    record = current(directory)
    running = active(directory)
    if record is None:
        print("SENTINEL is stopped." if not running else "SENTINEL is starting.")
        return
    run, mode = record.directory, record.mode
    phase = run / "phase"
    detail = phase.read_text(encoding="utf-8") if phase.exists() else "Starting"
    print(f"SENTINEL {mode}: {detail if running else 'Stopped (' + detail + ')'}")
    print(f"Runtime: {record.runtime}")
    print(f"Service logs: {run}")
    if mode == "sitl":
        print(f"ArduCopter log: {record.runtime / 'sitl/ArduCopter.log'}")
    if running and detail == "Ready":
        print(gcs_url(record.ports[0]))


def doctor(runtime: Path, models: Path, mode: str) -> None:
    print(f"Python: {sys.executable}\nRuntime: {runtime}\nModels: {models}", flush=True)
    failures = []
    checks: list[Callable[[], object]] = [lambda: check_lab(runtime, mode)]
    if mode == "sitl":
        checks.append(lambda: run_signed("doctor", runtime, models))
    for check in checks:
        try:
            check()
        except (OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, ValueError) as error:
            failures.append(str(error))
    if load_anomaly_model(models, "synthetic") is None:
        failures.append("The compatible synthetic baseline is missing. Run setup or check SENTINEL_MODELS_DIR.")
    if mode == "sitl" and load_anomaly_model(models, "sitl-signed") is None:
        print("A compatible signed-SITL ML model is optional and unavailable.")
    if failures:
        raise RuntimeError("\n".join(failures))
    print("The selected runtime and required dependencies are ready.")


def dispatch_internal(argv: list[str]) -> bool:
    match argv:
        case ["_worker", module, *args]:
            def observe_controller() -> None:
                sys.stdin.buffer.read(1)
                _thread.interrupt_main(signal.SIGINT)

            if module == "sentinel_uav.backend":
                # Initialize numerical libraries before Windows starts intake and IDS threads.
                import_module("sklearn.ensemble")
            Thread(target=observe_controller, daemon=True).start()
            sys.argv = [module, *args]
            run_module(module, run_name="__main__", alter_sys=True)
        case ["_supervise", directory, run, mode, runtime, models]:
            supervise(Path(directory), Path(run), mode, Path(runtime), Path(models))
        case ["_tail", path, run, title]:
            tail(Path(path), Path(run), title)
        case ["_flight", directory]:
            console(Path(directory), flight=True)
        case _:
            return False
    return True


def main() -> None:
    if dispatch_internal(sys.argv[1:]):
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "start", "console", "status", "stop", "restart", "doctor"))
    parser.add_argument("mode", choices=(*PROFILES, "tui"), nargs="?")
    args = parser.parse_args()
    if args.mode and args.action in {"console", "stop", "status"}:
        if args.action != "console" or args.mode != "tui":
            parser.error(f"Invalid mode for {args.action}")
    if args.mode == "tui" and args.action != "console":
        parser.error("The tui option is only available with console")
    root = state_root()
    directory = root / "launcher"
    action = args.action
    last = current(directory) if action == "restart" else None
    mode = args.mode or (last.mode if last else "cyber")
    if WINDOWS and (mode == "sitl" or action == "console"):
        raise RuntimeError("Signed ArduCopter and MAVProxy require Ubuntu or Ubuntu WSL2.")
    if action == "status":
        status(directory)
        return
    if action == "stop" and not directory.exists():
        stop_stack(directory)
        return
    if action == "stop":
        with claim(directory / "operation.lock") as owned:
            if not owned:
                raise RuntimeError("Another SENTINEL setup or service operation is in progress.")
            stop_stack(directory)
        return
    if action == "console":
        console(directory, flight=args.mode == "tui")
        return
    runtime, models = selected_paths(root, mode)
    if last and mode == last.mode:
        if not os.environ.get("SENTINEL_RUNTIME_DIR"):
            runtime = last.runtime
        if not os.environ.get("SENTINEL_MODELS_DIR"):
            models = last.models
        for key, value in last.sitl_settings.items():
            if value:
                os.environ.setdefault(key, value)
        for key, port in zip(PORT_SETTINGS, last.ports, strict=True):
            os.environ.setdefault(key, str(port))
    if action == "doctor":
        doctor(runtime, models, mode)
        return
    if action == "start":
        check_lab(runtime, mode)
    _make_directory(directory, exists_ok=True)
    flight_here = False
    with claim(directory / "operation.lock") as owned:
        if not owned:
            raise RuntimeError("Another SENTINEL setup or service operation is in progress.")
        if action == "restart":
            check_lab(runtime, mode)
            stop_stack(directory)
        if action == "setup":
            if active(directory):
                raise RuntimeError("Stop SENTINEL before running setup.")
            setup_lab(runtime, PROFILES[mode])
            setup_models(models)
            if mode == "sitl":
                run_signed("setup", runtime, models)
            print(f"Setup complete. Runtime: {runtime}")
        if action in {"start", "restart"}:
            flight_here = start_stack(directory, mode, runtime, models)
    if flight_here:
        console(directory, flight=True)


if __name__ == "__main__":
    if not WINDOWS:
        os.umask(0o077)
    try:
        main()
    except (OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, ValueError) as error:
        print(f"SENTINEL: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
