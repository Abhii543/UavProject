"""Local TLS intake with bounded admission and one SQLite writer."""

import hashlib
import socket
import sqlite3
import ssl
import sys
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock, Semaphore, Thread
from time import monotonic
from types import TracebackType
from typing import TypeVar

from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.model import Record, Registration, Reject, Result, Verified
from sentinel_uav.secure.pki import load_signing_key, server_context
from sentinel_uav.secure.store import SecureStore, open_secure_store, prepare_store
from sentinel_uav.secure.verifier import verify
from sentinel_uav.secure.wire import (
    IDLE_TIMEOUT,
    IO_TIMEOUT,
    LineReader,
    decode_hello,
    decode_record,
    encode_reply,
)

_T = TypeVar("_T")
MAX_CONNECTIONS = 8
MAX_DATABASE_JOBS = 64


class IntakeServer:
    def __init__(
        self, runtime_dir: Path, *, port: int = 9443, future_limit: float = 120.0
    ) -> None:
        self.runtime_dir = resolve_runtime_directory(runtime_dir)
        self.port = port
        self._future_limit = future_limit
        self._stop = Event()
        self.failed = Event()
        self._guards = Lock()
        self._clients: set[str] = set()
        self._active_runs: dict[str, tuple[str, datetime]] = {}
        self._connection_slots = Semaphore(MAX_CONNECTIONS)
        self._database_slots = Semaphore(MAX_DATABASE_JOBS)
        self._handlers = ThreadPoolExecutor(max_workers=MAX_CONNECTIONS)
        self._database = ThreadPoolExecutor(max_workers=1)
        self._keys: dict[str, bytes] = {}
        self._listener: socket.socket | None = None
        self._thread: Thread | None = None

    def run_connected(self, run_id: str) -> bool:
        with self._guards:
            return any(active == run_id for active, _ in self._active_runs.values())

    def active_channels(self) -> dict[str, datetime]:
        """Snapshot admitted TLS 1.3 channels and their handshake times by run."""
        with self._guards:
            return dict(self._active_runs.values())

    def __enter__(self) -> "IntakeServer":
        self._context = server_context(self.runtime_dir)
        prepare_store(self.runtime_dir)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", self.port))
            listener.listen(MAX_CONNECTIONS)
            listener.settimeout(0.2)
        except BaseException:
            listener.close()
            raise
        self.port = listener.getsockname()[1]
        self._listener = listener
        self._thread = Thread(
            target=self._accept, args=(listener,), name="secure-intake"
        )
        self._thread.start()
        return self

    def __exit__(
        self,
        _kind: type[BaseException] | None,
        _error: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        deadline = monotonic() + 10.0
        if self._thread is not None:
            self._thread.join()
        if self._listener is not None:
            self._listener.close()
        # Each handler closes its own TLS socket. Concurrent close during SSL_read
        # can terminate the Windows process with an invalid native handle.
        self._handlers.shutdown(wait=True, cancel_futures=True)
        barrier = self._database.submit(lambda: None)
        wait((barrier,), timeout=max(0.0, deadline - monotonic()))
        self._database.shutdown(wait=barrier.done(), cancel_futures=True)
        if barrier.done():
            self._keys.clear()

    def _accept(self, listener: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                if not self._stop.is_set():
                    self.failed.set()
                    self._event("listener_failure")
                return
            if not self._connection_slots.acquire(blocking=False):
                conn.close()
                self._event("connection_capacity")
                continue
            self._handlers.submit(self._client, conn)

    def _client(self, raw: socket.socket) -> None:
        tls: ssl.SSLSocket | None = None
        claimed = fingerprint = run_id = None
        try:
            with raw:
                raw.settimeout(IO_TIMEOUT)
                try:
                    tls = self._context.wrap_socket(
                        raw, server_side=True, do_handshake_on_connect=False
                    )
                    if self._stop.is_set():
                        return
                    tls.do_handshake()
                    peer = tls.getpeercert(binary_form=True)
                    if not peer or tls.version() != "TLSv1.3":
                        raise ssl.SSLError
                    fingerprint = hashlib.sha256(peer).hexdigest()
                    handshake_at = _utc_now()
                except OSError:
                    if not self._stop.is_set():
                        self._event("tls_handshake_failed")
                    return

                reader = LineReader(tls, self._stop)
                run_id = decode_hello(reader.read())
                with self._guards:
                    if fingerprint not in self._clients:
                        claimed = fingerprint
                        self._clients.add(claimed)
                if claimed is None:
                    self._reply(tls, Result("retry", "gateway_connection_busy"), run_id)
                    return
                result = self._submit(
                    lambda store: store.hello(fingerprint, run_id, _utc_now)
                )
                if result.status == "ready":
                    with self._guards:
                        self._active_runs[claimed] = (run_id, handshake_at)
                self._reply(tls, result, run_id)
                if result.status != "ready":
                    return
                while not self._stop.is_set():
                    try:
                        line = reader.read(idle=IDLE_TIMEOUT)
                    except (EOFError, OSError):
                        with self._guards:
                            self._active_runs.pop(claimed, None)
                        if not self._stop.is_set():
                            self._event("gateway_connection_closed", fingerprint, run_id)
                        return
                    record = decode_record(line)
                    if record.run_id != run_id:
                        raise Reject("run_mismatch")
                    digest = hashlib.sha256(line).hexdigest()
                    result = self._process(fingerprint, record, digest)
                    if self._stop.is_set():
                        return
                    self._reply(tls, result, run_id, record.sequence)
                    if result.status == "retry" or result.reason in (
                        "gateway_not_authorized",
                        "run_not_authorized",
                    ):
                        return
        except Reject as error:
            self._event(error.reason, fingerprint, run_id)
            if tls is not None and fingerprint is not None:
                try:
                    self._reply(tls, Result("rejected", error.reason), run_id)
                except OSError:
                    pass
        except (sqlite3.Error, TimeoutError):
            if not self._stop.is_set():
                self._event("intake_timeout_or_storage", fingerprint, run_id)
        except (EOFError, OSError):
            pass
        finally:
            if tls is not None:
                tls.close()
            with self._guards:
                if claimed is not None:
                    self._clients.discard(claimed)
                    self._active_runs.pop(claimed, None)
            self._connection_slots.release()

    def _process(self, fingerprint: str, record: Record, digest: str) -> Result:
        try:
            return self._submit(
                lambda store: store.accept(
                    fingerprint, record, digest, _utc_now, self._verify
                )
            )
        except (sqlite3.Error, TimeoutError):
            self._event("storage_retry", fingerprint, record.run_id)
            return Result("retry", "storage_retry")

    def _verify(
        self,
        record: Record,
        registration: Registration,
        floor: int | None,
        now: datetime,
    ) -> Verified:
        key = None
        if registration.key_id is not None:
            generation = registration.key_id
            try:
                if generation not in self._keys:
                    self._keys[generation] = load_signing_key(
                        self.runtime_dir, generation
                    )
                key = self._keys[generation]
            except (OSError, ValueError):
                raise Reject("signing_key_unavailable") from None
        return verify(
            record, registration, floor, now, key=key, future_limit=self._future_limit
        )

    def _submit(self, operation: Callable[[SecureStore], _T]) -> _T:
        return self._enqueue(operation).result(timeout=IO_TIMEOUT)

    def _enqueue(self, operation: Callable[[SecureStore], _T]) -> Future[_T]:
        if not self._database_slots.acquire(blocking=False):
            raise TimeoutError
        try:
            future = self._database.submit(self._with_store, operation)
        except BaseException:
            self._database_slots.release()
            raise
        future.add_done_callback(lambda _future: self._database_slots.release())
        return future

    def _with_store(self, operation: Callable[[SecureStore], _T]) -> _T:
        with open_secure_store(self.runtime_dir) as store:
            return operation(store)

    def _event(
        self, reason: str, fingerprint: str | None = None, run_id: str | None = None
    ) -> None:
        try:
            future = self._enqueue(
                lambda store: store.event(reason, fingerprint, run_id)
            )
        except (RuntimeError, TimeoutError):
            print(f"Secure intake event: {reason}", file=sys.stderr)
        else:
            future.add_done_callback(lambda event: _event_fallback(event, reason))

    @staticmethod
    def _reply(
        sock: ssl.SSLSocket,
        result: Result,
        run_id: str | None,
        sequence: int | None = None,
    ) -> None:
        sock.settimeout(IO_TIMEOUT)
        sock.sendall(encode_reply(result.status, run_id, sequence, result.reason))


def _event_fallback(event: Future[None], reason: str) -> None:
    if event.cancelled() or event.exception() is not None:
        print(f"Secure intake event: {reason}", file=sys.stderr)


def _utc_now() -> datetime:
    return datetime.now(UTC)
