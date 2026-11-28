"""Start the local SITL console with the enrolled binary MAVLink key."""

import os
import runpy
import signal
import sqlite3
import sys
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Thread
from time import monotonic
from uuid import UUID


def enrollment(runtime: Path) -> tuple[str, int, int]:
    database = (runtime / "sentinel.sqlite3").as_uri()
    with closing(sqlite3.connect(database + "?mode=ro", uri=True)) as db:
        row = db.execute(
            """SELECT key_id, system_id, component_id FROM gateway_registrations
               WHERE gateway_id = 'sitl-gateway' AND profile = 'sitl-signed'
                 AND revoked_at_utc IS NULL"""
        ).fetchone()
    if row is None or row[0] is None:
        raise SystemExit("The signed SITL lab must already be provisioned.")
    return str(row[0]), int(row[1]), int(row[2])


def enrolled_key(runtime: Path) -> bytes:
    key_id, _, _ = enrollment(runtime)
    key = (runtime / "signing" / f"{UUID(key_id)}.key").read_bytes()
    if len(key) != 32:
        raise SystemExit("Invalid MAVLink signing key length.")

    return key


def init(mpstate):
    """Load the enrolled key after link creation and before MAVProxy starts I/O."""
    from MAVProxy.modules.lib.mp_module import MPModule

    signing = mpstate.module("signing")
    signing.saved_key = enrolled_key(Path(os.environ["SENTINEL_MAVPROXY_RUNTIME"]))
    for connection in mpstate.mav_master:
        signing.setup_signing_link(connection)
    if os.environ.get("SENTINEL_FLIGHT_MENU") == "1":
        from sentinel_flight import FlightSession, run_menu

        session = FlightSession(
            mpstate.functions.process_stdin,
            mpstate.settings.target_system,
            mpstate.settings.target_component,
        )

        class FlightModule(MPModule):
            requested_at = 0.0

            def mavlink_packet(self, message):
                session.receive(message)

            def idle_task(self):
                now = monotonic()
                if now - self.requested_at < 5 or session.latest("HEARTBEAT") is None:
                    return
                self.requested_at = now
                intervals = (
                    ("EXTENDED_SYS_STATE", 245), ("GLOBAL_POSITION_INT", 33),
                    ("GPS_RAW_INT", 24), ("EKF_STATUS_REPORT", 193),
                )
                for kind, message_id in intervals:
                    if session.latest(kind) is None:
                        # These are state requests on the console link, separate from GCS intake.
                        session.send(f"long SET_MESSAGE_INTERVAL {message_id} 500000")

        mpstate.settings.guided_use_reposition = True
        Thread(
            target=run_menu, args=(session, mpstate.status.stop_event), daemon=True,
            name="sentinel-flight-menu",
        ).start()
        return FlightModule(mpstate, "sentinel_signing", "signed SITL flight menu")
    return MPModule(mpstate, "sentinel_signing", "local SITL signing")


def main() -> None:
    os.environ["MAVLINK20"] = "1"
    runtime = Path(sys.argv[1]).resolve()
    os.environ["SENTINEL_MAVPROXY_RUNTIME"] = str(runtime)
    menu = sys.argv[2:] == ["flight"]
    sys.argv = [
        "mavproxy", "--mav20", "--master=udpin:127.0.0.1:14551",
        "--load-module=sentinel_signing",
    ]
    if not menu:
        os.environ.pop("SENTINEL_FLIGHT_MENU", None)
        runpy.run_module("MAVProxy.mavproxy", run_name="__main__", alter_sys=True)
        return

    from sentinel_flight import MENU_CLOSED, MENU_STOP

    _, system, component = enrollment(runtime)
    os.environ["SENTINEL_FLIGHT_MENU"] = "1"
    # The private working directory contains no user's MAVProxy startup scripts.
    os.environ["HOME"] = str(Path.cwd())
    sys.argv += ["--non-interactive", f"--target-system={system}", f"--target-component={component}"]
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: MENU_STOP.set())
    with Path("mavproxy.log").open("w", encoding="utf-8", buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                runpy.run_module("MAVProxy.mavproxy", run_name="__main__", alter_sys=True)
            except SystemExit:
                if MENU_CLOSED.is_set() or MENU_STOP.is_set():
                    return
                raise


if __name__ == "__main__":
    main()
