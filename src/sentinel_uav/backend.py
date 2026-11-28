"""Run the local HTTPS and secure telemetry backend."""

import argparse
import asyncio
import json
import logging
import sqlite3
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal, TypeVar

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as ApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import AwareDatetime, BaseModel, Field

from sentinel_uav.identity import (
    SESSION_LIFETIME,
    Identity,
    SessionExpired,
    open_identity,
)
from sentinel_uav.ids import IdsMonitor
from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.intake import IntakeServer
from sentinel_uav.secure.lab import LabCheck, run_validation
from sentinel_uav.secure.pki import browser_credentials, initialize_browser_https
from sentinel_uav.telemetry.store import MAX_HISTORY_LIMIT

_T = TypeVar("_T")
_COOKIE = "__Host-sentinel_session"
_LIMIT = Annotated[int, Query(ge=1, le=MAX_HISTORY_LIMIT)]
_EXPORT_LIMIT = Annotated[int | None, Query(ge=1, lt=1 << 63)]
_THROUGH_ID = Annotated[int | None, Query(ge=1, lt=1 << 63)]
_OFFSET = Annotated[int, Query(ge=0, lt=1 << 63)]
_FILTER = Annotated[str | None, Query(min_length=1, max_length=128)]
_LABEL = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
_TEMPLATES = Jinja2Templates(directory=Path(__file__).with_name("templates"))
_REPORT_LIMIT_BYTES = 2 * 1024 * 1024
_LOG = logging.getLogger(__name__)


class Login(BaseModel):
    username: _LABEL
    password: Annotated[str, Field(min_length=1, max_length=256)]


class NewUser(Login):
    role: Literal["administrator", "operator", "viewer"]


class NewDevice(BaseModel):
    uav_id: _LABEL


class Assignment(BaseModel):
    username: _LABEL


class DeviceState(BaseModel):
    suspended: Annotated[bool, Field(strict=True)]


_IncidentNote = Annotated[str, Field(max_length=1000)]


class NewIncident(BaseModel):
    alert_id: Annotated[
        str, Field(pattern=r"^(transport|identity|telemetry|ml):[1-9][0-9]{0,18}$")
    ]
    note: _IncidentNote = ""


class IncidentUpdate(BaseModel):
    status: Literal["open", "acknowledged", "resolved"]
    note: _IncidentNote | None = None


def _csrf(token: str) -> str:
    return sha256(b"sentinel-uav csrf\0" + token.encode()).hexdigest()


def _session_token(request: Request) -> str:
    token = request.cookies.get(_COOKIE)
    if not token:
        raise HTTPException(401, "Sign in required")
    return token


def _write_token(
    request: Request, token: Annotated[str, Depends(_session_token)]
) -> str:
    headers = request.headers.getlist("x-csrf-token")
    if len(headers) != 1 or not compare_digest(
        headers[0].encode(), _csrf(token).encode()
    ):
        raise HTTPException(403, "Invalid CSRF token")
    return token


_Session = Annotated[str, Depends(_session_token)]
_WriteSession = Annotated[str, Depends(_write_token)]


def _reject_nonfinite(value: str) -> None:
    raise ValueError(f"Nonfinite JSON number: {value}")


def _research_report(
    directory: Path | None, name: str, profile: str
) -> tuple[str, dict[str, object] | None]:
    if directory is None:
        return "unavailable", None
    try:
        with (directory / name).open("rb") as source:
            content = source.read(_REPORT_LIMIT_BYTES + 1)
        if len(content) > _REPORT_LIMIT_BYTES:
            return "degraded", None
        report = json.loads(content, parse_constant=_reject_nonfinite)
    except FileNotFoundError:
        return "unavailable", None
    except (OSError, ValueError, RecursionError):
        return "degraded", None
    if (
        not isinstance(report, dict)
        or report.get("schema_version") != 1
        or report.get("profile") != profile
        or not isinstance(report.get("model_version"), str)
    ):
        return "degraded", None
    return "healthy", report


def create_app(
    runtime_dir: Path,
    *,
    port: int = 8443,
    intake_port: int = 9443,
    on_intake_failure: Callable[[], None] | None = None,
    models_dir: Path | None = None,
) -> FastAPI:
    runtime = resolve_runtime_directory(runtime_dir)
    models_dir = resolve_runtime_directory(models_dir) if models_dir is not None else None
    authorities = {
        host if port == 443 else f"{host}:{port}" for host in ("localhost", "127.0.0.1")
    }
    database: ThreadPoolExecutor
    identity: Identity
    intake: IntakeServer
    lab_task: asyncio.Task[dict[str, object]] | None = None
    ids = IdsMonitor(runtime, models_dir)
    ml_poll_failed = False

    async def monitor() -> None:
        while not intake.failed.is_set():
            await asyncio.sleep(0.25)
        if on_intake_failure is not None:
            on_intake_failure()

    async def score_windows() -> None:
        nonlocal ml_poll_failed
        while True:
            try:
                await asyncio.to_thread(ids.poll, datetime.now(UTC), intake.run_connected)
            except (OSError, sqlite3.Error, RuntimeError, ValueError):
                if not ml_poll_failed:
                    _LOG.warning("Runtime anomaly monitoring is temporarily unavailable")
                ml_poll_failed = True
            else:
                ml_poll_failed = False
            await asyncio.sleep(2)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal database, identity, intake
        loop = asyncio.get_running_loop()
        with (
            IntakeServer(runtime, port=intake_port) as intake,
            ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="backend-db"
            ) as database,
        ):
            context = open_identity(runtime)
            identity = await loop.run_in_executor(database, context.__enter__)
            app.state.intake = intake
            watcher = asyncio.create_task(monitor())
            scorer = asyncio.create_task(score_windows()) if models_dir is not None else None
            try:
                yield
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                if scorer is not None:
                    scorer.cancel()
                    await asyncio.gather(scorer, return_exceptions=True)
                await loop.run_in_executor(database, context.__exit__, None, None, None)

    async def call(operation: Callable[[Identity], _T]) -> _T:
        try:
            return await asyncio.get_running_loop().run_in_executor(
                database, operation, identity
            )
        except SessionExpired as error:
            raise HTTPException(401, "Sign in required") from error
        except PermissionError as error:
            raise HTTPException(403, "Access denied") from error
        except sqlite3.IntegrityError as error:
            raise HTTPException(409, "Record conflicts with existing data") from error
        except sqlite3.Error as error:
            raise HTTPException(503, "Local storage unavailable") from error
        except ValueError as error:
            raise HTTPException(422, "Invalid request") from error

    app = FastAPI(
        title="Sentinel UAV",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")))

    @app.middleware("http")
    async def browser_boundary(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        hosts = request.headers.getlist("host")
        host = hosts[0].lower() if len(hosts) == 1 else ""
        response: Response
        if request.url.scheme != "https" or host not in authorities:
            response = JSONResponse(
                {"detail": "Loopback HTTPS required"}, status_code=400
            )
        elif request.method not in ("GET", "HEAD", "OPTIONS") and (
            request.headers.getlist("origin") != [f"https://{host}"]
        ):
            response = JSONResponse(
                {"detail": "Same-origin request required"}, status_code=403
            )
        elif intake.failed.is_set():
            response = JSONResponse(
                {"detail": "Local intake unavailable"}, status_code=503
            )
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        _request: Request, _error: RequestValidationError
    ) -> JSONResponse:
        # FastAPI's default validation response can include submitted passwords.
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    @app.get("/", response_class=HTMLResponse)
    @app.get("/telemetry", response_class=HTMLResponse)
    @app.get("/intrusion", response_class=HTMLResponse)
    @app.get("/ml", response_class=HTMLResponse)
    @app.get("/history", response_class=HTMLResponse)
    @app.get("/security", response_class=HTMLResponse)
    @app.get("/secure-communication", response_class=HTMLResponse)
    @app.get("/administration", response_class=HTMLResponse)
    async def status_page(request: Request) -> Response:
        token = request.cookies.get(_COOKIE)
        account = None
        if token:
            try:
                account = await call(lambda service: service.session(token))
            except HTTPException as error:
                if error.status_code != 401:
                    raise
        page = request.url.path
        if account is None and page != "/":
            return RedirectResponse("/", status_code=303)
        username, role = account or ("", "")
        if (
            page in {"/security", "/secure-communication", "/intrusion", "/ml"}
            and role == "viewer"
        ) or (page == "/administration" and role != "administrator"):
            raise HTTPException(403, "Access denied")
        uavs = (
            await call(lambda service: service.uav_status(token))
            if token and account
            else []
        )
        response = _TEMPLATES.TemplateResponse(
            request=request,
            name="status.html",
            context={
                "uavs": uavs,
                "username": username,
                "role": role,
                "page": page,
                "csrf": _csrf(token) if token and account else "",
            },
        )
        plotly_styles = (
            " 'unsafe-inline'" if role and page in {"/", "/telemetry", "/history"} else ""
        )
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'self'; style-src 'self'{plotly_styles}; "
            "connect-src 'self'; img-src 'self' data:; font-src 'self'; "
            "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.post("/api/login")
    async def login(body: Login, response: Response) -> dict[str, str]:
        try:
            token = await call(
                lambda service: service.login(body.username, body.password)
            )
        except HTTPException as error:
            if error.status_code == 403:
                raise HTTPException(401, "Invalid credentials") from error
            raise
        response.set_cookie(
            _COOKIE,
            token,
            max_age=int(SESSION_LIFETIME.total_seconds()),
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return {"csrf_token": _csrf(token)}

    @app.get("/api/session")
    async def session(token: _Session) -> dict[str, str]:
        username, role = await call(lambda service: service.session(token))
        return {"username": username, "role": role, "csrf_token": _csrf(token)}

    @app.post("/api/logout", status_code=204)
    async def logout(token: _WriteSession) -> Response:
        await call(lambda service: service.logout(token))
        response = Response(status_code=204)
        response.delete_cookie(
            _COOKIE, path="/", secure=True, httponly=True, samesite="strict"
        )
        return response

    @app.get("/api/uavs")
    async def uav_status(token: _Session) -> list[dict[str, object]]:
        return await call(lambda service: service.uav_status(token))

    @app.get("/api/uavs/{uav_id}/telemetry/latest")
    async def latest(token: _Session, uav_id: str) -> dict[str, object] | None:
        rows = await call(
            lambda service: service.observations(token, uav_id, live=True, limit=1)
        )
        return next(iter(rows), None)

    @app.get("/api/uavs/{uav_id}/telemetry/history")
    async def history(
        token: _Session,
        uav_id: str,
        run_id: _FILTER = None,
        message_type: _FILTER = None,
        limit: _LIMIT = 20,
        offset: _OFFSET = 0,
        through_id: _THROUGH_ID = None,
        view: Literal["rows", "runs", "chart"] = "rows",
        seconds: int | None = None,
        start: AwareDatetime | None = None,
        end: AwareDatetime | None = None,
    ) -> list[dict[str, object]] | dict[str, object]:
        if view == "runs":
            return await call(lambda service: service.telemetry_runs(token, uav_id))
        if view == "chart":
            if (
                run_id is None
                or seconds not in (None, 60, 300, 900)
                or (start is None) != (end is None)
                or (
                    start is not None
                    and (end is None or start >= end or seconds is not None)
                )
            ):
                raise HTTPException(
                    422, "Provide a run and either a duration or a time range"
                )
            chart = await call(
                lambda service: service.telemetry_chart(
                    token, uav_id, run_id, message_type=message_type, seconds=seconds,
                    start=start, end=end
                )
            )
            if chart is None:
                raise HTTPException(404, "Unknown run")
            return chart
        return await call(
            lambda service: service.observations(
                token,
                uav_id,
                run_id=run_id,
                message_type=message_type,
                limit=limit,
                offset=offset,
                through_id=through_id,
            )
        )

    @app.get("/api/uavs/{uav_id}/telemetry/snapshot")
    async def snapshot(
        token: _Session, uav_id: str, after_id: _OFFSET = 0, include_chart: bool = True
    ) -> dict[str, object]:
        data = await call(
            lambda service: service.telemetry_snapshot(
                token, uav_id, after_id=after_id, include_chart=include_chart
            )
        )
        run_id = data["run_id"]
        connected = (
            isinstance(run_id, str)
            and data.get("ended_at_utc") is None
            and intake.run_connected(run_id)
        )
        return {**data, "connection": "connected" if connected else "disconnected"}

    @app.get("/api/uavs/{uav_id}/telemetry/export")
    async def export_history(
        token: _Session,
        uav_id: str,
        run_id: _FILTER = None,
        message_type: _FILTER = None,
        limit: _EXPORT_LIMIT = None,
        offset: _OFFSET = 0,
        through_id: _THROUGH_ID = None,
    ) -> Response:
        csv = await call(
            lambda service: service.export_telemetry(
                token,
                uav_id,
                run_id=run_id,
                message_type=message_type,
                limit=limit,
                offset=offset,
                through_id=through_id,
            )
        )
        return Response(
            csv,
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="sentinel-telemetry.csv"'
            },
        )

    @app.get("/api/users")
    async def users(token: _Session) -> list[dict[str, object]]:
        return await call(lambda service: service.users(token))

    @app.post("/api/users", status_code=201)
    async def register_user(token: _WriteSession, body: NewUser) -> dict[str, str]:
        await call(
            lambda service: service.register_user(
                token,
                body.username,
                body.password,
                body.role,
            )
        )
        return {"username": body.username, "role": body.role}

    @app.get("/api/devices")
    async def devices(
        token: _Session, uav_id: Annotated[str, Query(min_length=1, max_length=128)]
    ) -> list[dict[str, object]]:
        return await call(lambda service: service.devices(token, uav_id))

    @app.post("/api/devices", status_code=201)
    async def register_device(token: _WriteSession, body: NewDevice) -> dict[str, str]:
        await call(lambda service: service.register_uav(token, body.uav_id))
        return {"uav_id": body.uav_id}

    @app.post("/api/devices/{uav_id}/assignments", status_code=204)
    async def assign(token: _WriteSession, uav_id: str, body: Assignment) -> Response:
        await call(lambda service: service.assign_uav(token, uav_id, body.username))
        return Response(status_code=204)

    @app.patch("/api/devices/{uav_id}", status_code=204)
    async def set_device_state(
        token: _WriteSession, uav_id: str, body: DeviceState
    ) -> Response:
        await call(
            lambda service: service.suspend_uav(token, uav_id, suspended=body.suspended)
        )
        return Response(status_code=204)

    @app.get("/api/security-events")
    async def security_events(
        token: _Session,
        uav_id: _FILTER = None,
        reason: _FILTER = None,
        limit: _LIMIT = 20,
        offset: _OFFSET = 0,
    ) -> list[dict[str, object]]:
        return await call(
            lambda service: service.security_events(
                token,
                uav_id=uav_id,
                reason=reason,
                limit=limit,
                offset=offset,
            )
        )

    @app.get("/api/uavs/{uav_id}/secure-communication")
    async def secure_communication(token: _Session, uav_id: str) -> dict[str, object]:
        return await call(
            lambda service: service.secure_communication(
                token, uav_id, intake.active_channels()
            )
        )

    @app.get("/api/secure-communication/transport-events")
    async def communication_transport_events(token: _Session) -> dict[str, object]:
        return await call(lambda service: service.communication_transport_events(token))

    @app.post("/api/secure-communication/lab/{check}")
    async def communication_lab(token: _WriteSession, check: LabCheck) -> dict[str, object]:
        nonlocal lab_task
        await call(lambda service: service.authorize_communication_lab(token))
        if lab_task is not None and not lab_task.done():
            raise HTTPException(409, "A validation check is already running")
        lab_task = asyncio.create_task(asyncio.to_thread(run_validation, check))
        try:
            return await asyncio.shield(lab_task)
        except (OSError, EOFError, RuntimeError, ValueError, sqlite3.Error) as error:
            _LOG.warning("Isolated communication validation failed: %s", type(error).__name__)
            raise HTTPException(503, "The isolated validation check could not complete") from error

    @app.get("/api/alerts")
    async def alerts(
        token: _Session,
        uav_id: _FILTER = None,
        limit: _LIMIT = 20,
        offset: _OFFSET = 0,
        severity: Literal["informational", "warning", "critical"] | None = None,
    ) -> list[dict[str, object]]:
        return await call(
            lambda service: service.alerts(token, uav_id, limit, offset, severity)
        )

    @app.get("/api/incidents")
    async def incidents(
        token: _Session, uav_id: _FILTER = None, limit: _LIMIT = 20, offset: _OFFSET = 0
    ) -> list[dict[str, object]]:
        return await call(
            lambda service: service.incidents(token, uav_id, limit, offset)
        )

    @app.get("/api/monitoring/summary")
    async def monitoring_summary(
        token: _Session, uav_id: _FILTER = None
    ) -> dict[str, dict[str, int]]:
        return await call(lambda service: service.monitoring_summary(token, uav_id))

    @app.get("/api/ids/overview")
    async def ids_overview(token: _Session, uav_id: _FILTER = None) -> dict[str, object]:
        overview = await call(
            lambda service: service.ids_overview(token, uav_id, intake.run_connected)
        )
        profile = overview.get("profile")
        overview["ml_state"] = (
            "degraded" if ml_poll_failed
            else ids.state(profile if isinstance(profile, str) else None)
        )
        return overview

    @app.get("/api/ids/detections")
    async def ids_detections(
        token: _Session,
        uav_id: _FILTER = None,
        run_id: _FILTER = None,
        status: Literal["normal", "anomaly", "insufficient"] | None = None,
        limit: _LIMIT = 20,
        offset: _OFFSET = 0,
    ) -> dict[str, object]:
        return await call(
            lambda service: service.ids_detections(token, uav_id, run_id, status, limit, offset)
        )

    @app.get("/api/ids/models")
    async def ids_models(token: _Session) -> dict[str, object]:
        await call(lambda service: service.ids_research(token))
        benchmark_state, benchmark = await asyncio.to_thread(
            _research_report, models_dir, "uavids-metrics.json", "dataset-replay"
        )
        anomaly_state, anomaly = await asyncio.to_thread(
            _research_report, models_dir, "synthetic-metrics.json", "synthetic"
        )
        states = {benchmark_state, anomaly_state}
        state = "degraded" if "degraded" in states else (
            "healthy" if "healthy" in states else "unavailable"
        )
        return {"state": state, "benchmark": benchmark, "anomaly": anomaly}

    @app.get("/api/ids/replay")
    async def ids_replay(token: _Session) -> dict[str, object]:
        await call(lambda service: service.ids_research(token))
        state, replay = await asyncio.to_thread(
            _research_report, models_dir, "uavids-replay.json", "dataset-replay"
        )
        if replay is not None:
            _, benchmark = await asyncio.to_thread(
                _research_report, models_dir, "uavids-metrics.json", "dataset-replay"
            )
            if (
                benchmark is None
                or benchmark.get("model_version") != replay["model_version"]
                or replay.get("source") != "UAVIDS-2025"
                or not isinstance(replay.get("examples"), list)
            ):
                state, replay = "degraded", None
        return {**(replay or {}), "state": state}

    @app.post("/api/incidents", status_code=201)
    async def create_incident(
        body: NewIncident, token: _WriteSession, uav_id: _FILTER = None
    ) -> dict[str, int]:
        incident_id = await call(
            lambda service: service.create_incident(
                token, uav_id, body.alert_id, body.note
            )
        )
        if incident_id is None:
            raise HTTPException(404, "Alert not found")
        return {"id": incident_id}

    @app.patch("/api/incidents/{incident_id}", status_code=204)
    async def update_incident(
        incident_id: Annotated[int, ApiPath(gt=0, lt=1 << 63)],
        body: IncidentUpdate,
        token: _WriteSession,
        uav_id: _FILTER = None,
    ) -> Response:
        updated = await call(
            lambda service: service.update_incident(
                token, uav_id, incident_id, body.status, body.note
            )
        )
        if not updated:
            raise HTTPException(404, "Incident not found")
        return Response(status_code=204)

    @app.get("/api/audit")
    async def audit(
        token: _Session, action: _FILTER = None, limit: _LIMIT = 20, offset: _OFFSET = 0
    ) -> list[dict[str, object]]:
        return await call(
            lambda service: service.audit_history(
                token, action=action, limit=limit, offset=offset, global_audit=True
            )
        )

    return app


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port must be between 1 and 65535")
    return port


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser(
        "init-https", help="Create private browser HTTPS credentials"
    )
    init.add_argument("--runtime-dir", type=Path, required=True)
    serve = commands.add_parser("serve", help="Start HTTPS and mTLS intake together")
    serve.add_argument("--runtime-dir", type=Path, required=True)
    serve.add_argument("--port", type=_port, default=8443)
    serve.add_argument("--intake-port", type=_port, default=9443)
    serve.add_argument("--models-dir", type=Path, help="Locally trained models and evaluation reports")
    args = parser.parse_args()
    try:
        runtime = resolve_runtime_directory(args.runtime_dir)
        if args.command == "init-https":
            ca = initialize_browser_https(runtime)
            print(f"Browser CA: {ca}\nSHA-256: {sha256(ca.read_bytes()).hexdigest()}")
            return 0
        cert, key = browser_credentials(runtime)
        intake_failed = False

        def stop_on_failure() -> None:
            nonlocal intake_failed
            intake_failed = True
            print("Local intake listener failed", file=sys.stderr)
            server.should_exit = True

        app = create_app(
            runtime,
            port=args.port,
            intake_port=args.intake_port,
            on_intake_failure=stop_on_failure,
            models_dir=args.models_dir,
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=args.port,
                workers=1,
                reload=False,
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
                proxy_headers=False,
                limit_concurrency=32,
                timeout_graceful_shutdown=10,
            )
        )
        server.run()
        return 0 if server.started and not intake_failed else 1
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Backend error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
