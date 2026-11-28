"""Fixed defensive checks on a disposable loopback intake."""

import socket
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.database import open_database
from sentinel_uav.secure.gateway import connect_gateway
from sentinel_uav.secure.intake import IntakeServer
from sentinel_uav.secure.model import Record, Registration
from sentinel_uav.secure.pki import initialize_lab, load_signing_key
from sentinel_uav.secure.store import open_secure_store, prepare_store
from sentinel_uav.secure.verifier import signing_ticks
from sentinel_uav.secure.wire import IO_TIMEOUT, LineReader, decode_reply, encode_record
from sentinel_uav.telemetry.fixtures import fixture_heartbeat, synthetic_datagrams
from sentinel_uav.telemetry.store import _utc_string

LabCheck = Literal["certificate", "unsigned", "replay", "stale"]
_EXPECTED = {
    "certificate": "tls_handshake_failed",
    "unsigned": "signature_required",
    "replay": "signing_replay",
    "stale": "stale_record",
}


def run_validation(check: LabCheck) -> dict[str, object]:
    """Return observed results from the production intake on temporary state."""
    with TemporaryDirectory(prefix="sentinel-validation-") as temporary:
        runtime = Path(temporary)
        fingerprint, expiry, key_id = initialize_lab(runtime, signed=True)
        assert key_id is not None
        prepare_store(runtime)
        with open_secure_store(runtime) as store:
            store.register(
                Registration(
                    "lab-gateway",
                    "lab-uav",
                    fingerprint,
                    "sitl-signed",
                    expiry,
                    1,
                    1,
                    1,
                    key_id,
                )
            )
        run_id = str(uuid4())
        with IntakeServer(runtime, port=0) as intake:
            if check == "certificate":
                # A valid control connection confirms the isolated listener is reachable.
                control, _ = connect_gateway(runtime, intake.port, run_id)
                control.close()
                _try_without_client_certificate(runtime, intake.port)
                replies: list[tuple[str, str | None]] = []
            else:
                replies = _exercise_records(check, runtime, intake.port, run_id, key_id)
        with open_database(runtime) as db:
            accepted = db.execute(
                "SELECT count(*) FROM secure_observations"
            ).fetchone()[0]
            events = db.execute(
                """SELECT reason, at_utc FROM security_events
                   WHERE reason NOT IN ('gateway_enrolled', 'secure_run_opened',
                                        'gateway_connection_closed') ORDER BY id""",
            ).fetchall()

    expected = _EXPECTED[check]
    expected_replies = (
        []
        if check == "certificate"
        else [("committed", None), ("rejected", expected)]
        if check == "replay"
        else [("rejected", expected)]
    )
    return {
        "check": check,
        "passed": (
            accepted == int(check == "replay")
            and [reason for reason, _ in events] == [expected]
            and replies == expected_replies
        ),
        "reason": events[-1][0] if events else None,
        "at_utc": events[-1][1] if events else _utc_string(datetime.now(UTC)),
        "accepted": accepted,
        "rejected": (
            sum(reason == "tls_handshake_failed" for reason, _ in events)
            if check == "certificate"
            else sum(status == "rejected" for status, _ in replies)
        ),
    }


def _try_without_client_certificate(runtime: Path, port: int) -> None:
    context = ssl.create_default_context(cafile=str(runtime / "pki" / "ca.pem"))
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    with socket.create_connection(("127.0.0.1", port), timeout=IO_TIMEOUT) as raw:
        try:
            with context.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
                # With TLS 1.3 the peer's alert can arrive on the first read.
                tls.recv(1)
        except ssl.SSLError:
            pass


def _exercise_records(
    check: Literal["unsigned", "replay", "stale"],
    runtime: Path,
    port: int,
    run_id: str,
    key_id: str,
) -> list[tuple[str, str | None]]:
    channel, _ = connect_gateway(runtime, port, run_id)
    with channel:
        now = datetime.now(UTC)
        if check == "unsigned":
            frame = synthetic_datagrams()[0]
        else:
            encoder = mavlink.MAVLink(None, srcSystem=1, srcComponent=1)
            encoder.signing.secret_key = load_signing_key(runtime, key_id)
            encoder.signing.link_id = 1
            encoder.signing.timestamp = signing_ticks(now)
            encoder.signing.sign_outgoing = True
            frame = bytes(fixture_heartbeat().pack(encoder))
        observed_at = now - timedelta(seconds=35) if check == "stale" else now
        reader = LineReader(channel)
        replies = []
        for sequence in (1, 2) if check == "replay" else (1,):
            channel.sendall(
                encode_record(Record(run_id, sequence, observed_at, frame=frame))
            )
            status, _, _, reason = decode_reply(reader.read())
            replies.append((status, reason))
        return replies
