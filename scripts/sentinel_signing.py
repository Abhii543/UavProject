"""Start the local SITL console with the enrolled binary MAVLink key."""

import os
import runpy
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import UUID


def enrolled_key(runtime: Path) -> bytes:
    database = (runtime / "sentinel.sqlite3").as_uri()
    with closing(sqlite3.connect(database + "?mode=ro", uri=True)) as db:
        row = db.execute(
            """SELECT key_id FROM gateway_registrations
               WHERE gateway_id = 'sitl-gateway' AND profile = 'sitl-signed'
                 AND revoked_at_utc IS NULL"""
        ).fetchone()
    if row is None or row[0] is None:
        raise SystemExit("The signed SITL lab must already be provisioned.")
    key = (runtime / "signing" / f"{UUID(row[0])}.key").read_bytes()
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
    return MPModule(mpstate, "sentinel_signing", "local SITL signing")


if __name__ == "__main__":
    os.environ["MAVLINK20"] = "1"
    os.environ["SENTINEL_MAVPROXY_RUNTIME"] = str(Path(sys.argv[1]).resolve())
    sys.argv = [
        "mavproxy", "--mav20", "--master=udpin:127.0.0.1:14551",
        "--load-module=sentinel_signing",
    ]
    runpy.run_module("MAVProxy.mavproxy", run_name="__main__", alter_sys=True)
