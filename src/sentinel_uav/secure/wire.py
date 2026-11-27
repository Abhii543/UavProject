"""Bounded JSON Lines records over the authenticated transport."""

import base64
import binascii
import json
import socket
from datetime import datetime
from threading import Event
from time import monotonic
from uuid import UUID

from sentinel_uav.secure.model import Record, Reject

MAX_LINE = 8192
IO_TIMEOUT = 5.0
IDLE_TIMEOUT = 15.0
VERSION = 1
_STATUSES = {"ready", "committed", "duplicate", "rejected", "retry"}


class LineReader:
    def __init__(self, sock: socket.socket, stop: Event | None = None) -> None:
        self._socket = sock
        self._stop = stop
        self._buffer = bytearray()

    def read(self, idle: float = IO_TIMEOUT) -> bytes:
        """Read a bounded line, with distinct idle and partial-record deadlines."""
        waiting = not self._buffer and idle > IO_TIMEOUT
        deadline = monotonic() + (idle if waiting else IO_TIMEOUT)
        while True:
            if self._stop is not None and self._stop.is_set():
                raise EOFError
            end = self._buffer.find(b"\n")
            if 0 <= end <= MAX_LINE:
                line = bytes(self._buffer[:end])
                del self._buffer[: end + 1]
                return line
            if len(self._buffer) > MAX_LINE:
                raise Reject("oversized_line")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            self._socket.settimeout(
                min(0.2, remaining) if self._stop is not None else remaining
            )
            try:
                chunk = self._socket.recv(min(4096, MAX_LINE + 1 - len(self._buffer)))
            except TimeoutError:
                if self._stop is None:
                    raise
                continue
            if not chunk:
                if self._buffer:
                    raise Reject("incomplete_line")
                raise EOFError
            if waiting:
                waiting = False
                deadline = monotonic() + IO_TIMEOUT
            self._buffer.extend(chunk)


def encode_hello(run_id: str) -> bytes:
    return _encode({"type": "hello", "version": VERSION, "run_id": run_id})


def encode_record(record: Record) -> bytes:
    values: dict[str, object] = {
        "type": "telemetry",
        "run_id": record.run_id,
        "sequence": record.sequence,
        "observed_at_utc": record.observed_at.isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z"),
    }
    if record.frame is not None and record.sample is None:
        values["frame"] = base64.b64encode(record.frame).decode("ascii")
    elif record.frame is None and record.sample is not None:
        values["sample"] = record.sample
    else:
        raise Reject("invalid_payload")
    return _encode(values)


def encode_reply(
    status: str, run_id: str | None, sequence: int | None, reason: str | None
) -> bytes:
    return _encode(
        {
            "type": "ack",
            "status": status,
            "run_id": run_id,
            "sequence": sequence,
            "reason": reason,
        }
    )


def decode_hello(line: bytes) -> str:
    values = _decode(line)
    if values.keys() != {"type", "version", "run_id"} or values["type"] != "hello":
        raise Reject("invalid_hello")
    version = values["version"]
    if type(version) is not int or version != VERSION:
        raise Reject("unsupported_version")
    return _run_id(values["run_id"])


def decode_record(line: bytes) -> Record:
    values = _decode(line)
    common = {"type", "run_id", "sequence", "observed_at_utc"}
    if values.keys() not in (common | {"frame"}, common | {"sample"}):
        raise Reject("invalid_record")
    if values["type"] != "telemetry":
        raise Reject("invalid_record")
    run_id = _run_id(values["run_id"])
    sequence = _sequence(values["sequence"])
    stamp = values["observed_at_utc"]
    if not isinstance(stamp, str) or not stamp.endswith("Z") or "T" not in stamp:
        raise Reject("invalid_timestamp")
    try:
        observed_at = datetime.fromisoformat(stamp)
    except ValueError:
        raise Reject("invalid_timestamp") from None

    if "sample" in values:
        sample = values["sample"]
        if not isinstance(sample, dict):
            raise Reject("invalid_payload")
        return Record(run_id, sequence, observed_at, sample=sample)

    encoded = values["frame"]
    if not isinstance(encoded, str) or not 1 <= len(encoded) <= 376:
        raise Reject("invalid_payload")
    try:
        frame = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise Reject("invalid_payload") from None
    if not 1 <= len(frame) <= 280:
        raise Reject("invalid_payload")
    return Record(run_id, sequence, observed_at, frame=frame)


def decode_reply(line: bytes) -> tuple[str, str | None, int | None, str | None]:
    values = _decode(line)
    if values.keys() != {"type", "status", "run_id", "sequence", "reason"}:
        raise Reject("invalid_ack")
    status, run_id, sequence, reason = (
        values["status"],
        values["run_id"],
        values["sequence"],
        values["reason"],
    )
    if (
        values["type"] != "ack"
        or not isinstance(status, str)
        or status not in _STATUSES
        or (reason is not None and not isinstance(reason, str))
    ):
        raise Reject("invalid_ack")
    return (
        status,
        _run_id(run_id) if run_id is not None else None,
        _sequence(sequence) if sequence is not None else None,
        reason,
    )


def _run_id(value: object) -> str:
    if isinstance(value, str) and len(value) == 36:
        try:
            if str(UUID(value)) == value:
                return value
        except ValueError:
            pass
    raise Reject("invalid_run")


def _sequence(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise Reject("invalid_sequence")
    return value


def _encode(values: dict[str, object]) -> bytes:
    line = json.dumps(values, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(line) > MAX_LINE:
        raise Reject("oversized_line")
    return line + b"\n"


def _decode(line: bytes) -> dict[str, object]:
    if len(line) > MAX_LINE:
        raise Reject("oversized_line")
    try:
        values = json.loads(
            line.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_invalid_constant,
        )
    except (ValueError, RecursionError):
        raise Reject("invalid_json") from None
    if not isinstance(values, dict):
        raise Reject("invalid_json")
    return values


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _invalid_constant(_token: str) -> None:
    raise ValueError
