import socket
import ssl
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.client import HTTPSConnection
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pymavlink.dialects.v20 import ardupilotmega as mavlink

from sentinel_uav.database import open_database
from sentinel_uav.identity import open_identity
from sentinel_uav.secure.gateway import connect_gateway
from sentinel_uav.secure.model import Record, Registration
from sentinel_uav.secure.pki import initialize_lab, load_signing_key
from sentinel_uav.secure.store import open_secure_store, prepare_store
from sentinel_uav.secure.verifier import signing_ticks
from sentinel_uav.secure.wire import LineReader, decode_reply, encode_record
from sentinel_uav.telemetry.fixtures import fixture_heartbeat
from sentinel_uav.telemetry.store import _utc_string

pytestmark = pytest.mark.api
ORIGIN = "https://127.0.0.1:8443"
PASSWORD = "local fixture password"
COOKIE = "__Host-sentinel_session"


@pytest.fixture
def lab(tmp_path: Path) -> Path:
    fingerprint, expiry, key_id = initialize_lab(tmp_path, signed=False)
    prepare_store(tmp_path)
    with open_secure_store(tmp_path) as store:
        store.register(
            Registration(
                "gateway", "copter", fingerprint, "synthetic", expiry, 1, 1, 1, key_id
            )
        )
    with open_identity(tmp_path) as identity:
        identity.bootstrap("admin", PASSWORD)
        admin = identity.login("admin", PASSWORD)
        identity.register_uav(admin, "other")
        for role in ("operator", "viewer"):
            identity.register_user(admin, role, PASSWORD, role)
            identity.assign_uav(admin, "copter", role)
        identity.logout(admin)
    return tmp_path


@pytest.fixture
def browser(lab: Path) -> Iterator[TestClient]:
    from sentinel_uav.backend import create_app

    with TestClient(create_app(lab, intake_port=0), base_url=ORIGIN) as client:
        yield client


def login(browser: TestClient, username: str = "admin"):
    result = browser.post(
        "/api/login",
        json={"username": username, "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert result.status_code == 200
    return result


def test_sessions_and_csrf(browser: TestClient, lab: Path) -> None:
    assert browser.get("/api/uavs").status_code == 401
    assert "Sign in" in browser.get("/").text
    assert browser.get("/", headers={"Host": "example.test:8443"}).status_code == 400
    payload = {"username": "admin", "password": PASSWORD}
    assert browser.post("/api/login", json=payload).status_code == 403
    assert (
        browser.post(
            "/api/login", json=payload, headers={"Origin": "https://localhost:8443"}
        ).status_code
        == 403
    )
    invalid = browser.post(
        "/api/login",
        json={**payload, "password": "x" * 300},
        headers={"Origin": ORIGIN},
    )
    assert invalid.status_code == 422 and "x" * 300 not in invalid.text
    assert (
        browser.post(
            "/api/login",
            json={**payload, "password": "wrong"},
            headers={"Origin": ORIGIN},
        ).status_code
        == 401
    )
    result = login(browser)
    assert result.headers["cache-control"] == "no-store"
    cookie = result.headers["set-cookie"]
    for attribute in (COOKIE, "Secure", "HttpOnly", "SameSite=strict", "Path=/"):
        assert attribute in cookie
    token = browser.cookies[COOKIE]
    csrf = result.json()["csrf_token"]
    assert token not in result.text
    assert browser.get("/api/session").json()["csrf_token"] == csrf
    assert browser.post("/api/logout", headers={"Origin": ORIGIN}).status_code == 403
    assert browser.get("/api/users").status_code == 200
    headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
    assert browser.post("/api/logout", headers=headers).status_code == 204
    browser.cookies.set(COOKIE, token)
    assert browser.get("/api/users").status_code == 401
    login(browser)
    with open_database(lab) as db:
        db.execute("UPDATE app_sessions SET expires_at = '2000-01-01T00:00:00Z'")
    assert browser.get("/api/session").status_code == 401


def test_secure_communication_tracks_synthetic_transport_without_signing(
    browser: TestClient, lab: Path
) -> None:
    login(browser, "operator")
    path = "/api/uavs/copter/secure-communication"
    assert browser.get("/secure-communication").status_code == 200
    assert browser.get("/api/uavs/other/secure-communication").status_code == 403
    assert browser.get(path).json()["checks"]["tls"]["status"] == "idle"
    run_id = str(uuid4())
    channel, _ = connect_gateway(lab, browser.app.state.intake.port, run_id)
    with channel:
        ready = browser.get(path).json()
        assert ready["run"]["profile"] == "synthetic"
        assert ready["checks"]["tls"]["status"] == "active"
        assert ready["checks"]["mtls"]["status"] == "verified"
        assert ready["checks"]["signing"]["status"] == "not_applicable"
        assert ready["checks"]["position"]["status"] == "unavailable"

        now = datetime.now(UTC)
        sample = {"message_type": "GLOBAL_POSITION_INT", "mavlink_version": 2,
                  "frame_length": 40, "lat_deg": 0, "lon_deg": 0}
        replies = LineReader(channel)
        for sequence, at, expected in (
            (1, now - timedelta(seconds=20), "committed"),
            (2, now, "committed"),
            (3, now - timedelta(seconds=35), "rejected"),
        ):
            channel.sendall(encode_record(Record(run_id, sequence, at, sample=sample)))
            assert decode_reply(replies.read())[0] == expected
            if sequence == 1:
                assert browser.get(path).json()["checks"]["position"]["status"] == "stale"
        data = browser.get(path).json()
        assert data["counts"] == {"accepted": 2, "verified": 0, "rejected": 1}
        assert data["checks"]["signing"]["status"] == "not_applicable"
        assert data["checks"]["integrity"]["status"] == "verified"
        assert data["checks"]["position"]["status"] == "verified"
        assert data["checks"]["sequence"]["status"] == "rejected"
        assert data["checks"]["sequence"]["rejected"] == 1
        assert data["observations"][0]["authentication"] == "unverified"
        assert data["events"][0]["reason"] == "stale_record"
    assert browser.get("/api/secure-communication/transport-events").status_code == 403
    login(browser, "viewer")
    assert browser.get("/secure-communication").status_code == 403
    assert browser.get(path).status_code == 403


def test_secure_communication_uses_committed_signing_proof(tmp_path: Path) -> None:
    from sentinel_uav.backend import create_app

    fingerprint, expiry, key_id = initialize_lab(tmp_path, signed=True)
    assert key_id is not None
    prepare_store(tmp_path)
    with open_secure_store(tmp_path) as store:
        store.register(Registration(
            "signed-gateway", "copter", fingerprint, "sitl-signed", expiry, 1, 1, 1, key_id
        ))
    with open_identity(tmp_path) as identity:
        identity.bootstrap("admin", PASSWORD)
    run_id = str(uuid4())
    path = "/api/uavs/copter/secure-communication"
    with TestClient(create_app(tmp_path, intake_port=0), base_url=ORIGIN) as client:
        login(client)
        channel, _ = connect_gateway(tmp_path, client.app.state.intake.port, run_id)
        with channel:
            now = datetime.now(UTC)
            encoder = mavlink.MAVLink(None, srcSystem=1, srcComponent=1)
            encoder.signing.secret_key = load_signing_key(tmp_path, key_id)
            encoder.signing.link_id = 1
            encoder.signing.timestamp = signing_ticks(now)
            encoder.signing.sign_outgoing = True
            frame = bytes(fixture_heartbeat().pack(encoder))
            reader = LineReader(channel)
            channel.sendall(encode_record(Record(run_id, 1, now, frame=frame)))
            assert decode_reply(reader.read())[0] == "committed"
            verified = client.get(path).json()
            assert verified["run"]["profile"] == "sitl-signed"
            assert verified["counts"]["verified"] == 1
            assert verified["checks"]["signing"]["status"] == "verified"
            assert verified["observations"][0]["authentication"] == "verified"

            unsigned = bytes(fixture_heartbeat().pack(mavlink.MAVLink(None, srcSystem=1, srcComponent=1)))
            channel.sendall(encode_record(Record(run_id, 2, now, frame=unsigned)))
            assert decode_reply(reader.read()) == ("rejected", run_id, 2, "signature_required")
            denied = client.get(path).json()
            assert denied["counts"] == {"accepted": 1, "verified": 1, "rejected": 1}
            assert denied["checks"]["signing"]["status"] == "rejected"

            with open_secure_store(tmp_path) as store:
                store.revoke("signed-gateway")
            rejected = client.get(path).json()
            assert rejected["checks"]["authorization"]["status"] == "rejected"
            assert rejected["checks"]["policy"]["status"] == "rejected"
            assert rejected["counts"]["verified"] == 1


@pytest.mark.parametrize("check, reason", [
    ("certificate", "tls_handshake_failed"), ("unsigned", "signature_required"),
    ("replay", "signing_replay"), ("stale", "stale_record"),
])
def test_security_validation_lab_uses_isolated_checks(
    browser: TestClient, lab: Path, check: str, reason: str
) -> None:
    path = f"/api/secure-communication/lab/{check}"
    origin = {"Origin": ORIGIN}
    operator = login(browser, "operator").json()["csrf_token"]
    assert browser.post(path, headers={**origin, "X-CSRF-Token": operator}).status_code == 403
    admin = login(browser).json()["csrf_token"]
    assert browser.post(path, headers=origin).status_code == 403
    active_before = browser.get("/api/security-events").json()
    response = browser.post(path, headers={**origin, "X-CSRF-Token": admin})
    assert response.status_code == 200
    assert response.json()["passed"] is True
    assert response.json()["reason"] == reason
    assert response.json()["accepted"] == int(check == "replay")
    assert response.json()["rejected"] == 1
    assert browser.get("/api/security-events").json() == active_before
    with open_database(lab) as db:
        assert db.execute("SELECT count(*) FROM secure_runs").fetchone()[0] == 0


@pytest.mark.parametrize(
    "role, users, events",
    [
        ("administrator", 200, 200),
        ("operator", 403, 200),
        ("viewer", 403, 403),
    ],
)
def test_api_roles_and_uav_scope(
    browser: TestClient, role: str, users: int, events: int
) -> None:
    result = login(browser, "admin" if role == "administrator" else role)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": result.json()["csrf_token"]}
    visible = {item["uav_id"] for item in browser.get("/api/uavs").json()}
    assert visible == ({"copter", "other"} if role == "administrator" else {"copter"})
    assert browser.get("/api/users").status_code == users
    assert browser.get("/api/security-events?uav_id=copter").status_code == events
    assert browser.get("/api/security-events").status_code == users
    assert (
        browser.get("/api/devices?uav_id=copter").json()[0]["gateway_id"] == "gateway"
    )
    assert browser.get("/api/devices?uav_id=other").status_code == users
    for resource in ("latest", "history", "history?view=runs"):
        assert browser.get(f"/api/uavs/other/telemetry/{resource}").status_code == users
    assert browser.get(
        "/api/uavs/other/telemetry/history?view=chart&run_id=unknown"
    ).status_code == (404 if role == "administrator" else 403)
    assert (
        browser.get("/api/uavs/copter/telemetry/history?limit=1001").status_code == 422
    )
    create = browser.post(
        "/api/users",
        json={"username": "new-viewer", "role": "viewer", "password": PASSWORD},
        headers=headers,
    )
    assert create.status_code == (201 if role == "administrator" else 403)
    if role == "administrator":
        assert {"username": "new-viewer", "role": "viewer"} in browser.get(
            "/api/users"
        ).json()
    device = browser.post(
        "/api/devices", json={"uav_id": "new-copter"}, headers=headers
    )
    assert device.status_code == (201 if role == "administrator" else 403)
    assignment = browser.post(
        "/api/devices/other/assignments",
        json={"username": "operator"},
        headers=headers,
    )
    assert assignment.status_code == (204 if role == "administrator" else 403)
    if role == "administrator":
        login(browser, "operator")
        assert {item["uav_id"] for item in browser.get("/api/uavs").json()} == {
            "copter",
            "other",
        }


def test_backend_reads_gateway_commit_and_preserves_suspended_history(
    browser: TestClient, lab: Path
) -> None:
    run_id = str(uuid4())
    port = browser.app.state.intake.port
    channel, _ = connect_gateway(lab, port, run_id)
    with channel:
        login(browser, "operator")
        active = browser.get("/api/uavs/copter/telemetry/snapshot").json()
        assert active["connection"] == "connected" and active["latest"] is None
        assert active["latest_age_ms"] is None
        channel.sendall(
            encode_record(
                Record(
                    run_id=run_id,
                    sequence=1,
                    observed_at=datetime.now(UTC),
                    sample={
                        "message_type": "HEARTBEAT",
                        "mavlink_version": 2,
                        "frame_length": 21,
                        "armed": False,
                        "mode": "STABILIZE",
                        "mode_code": 0,
                    },
                )
            )
        )
        assert decode_reply(LineReader(channel).read())[:3] == ("committed", run_id, 1)
    with open_secure_store(lab) as store:
        store.event("fixture_notice", store.enrollment("gateway").fingerprint, run_id)
        store.event("unmapped_notice")

    sample = browser.get("/api/uavs/copter/telemetry/latest").json()
    assert sample["authentication"] == "unverified" and sample["source"] == "synthetic"
    assert sample["run_id"] == run_id and sample["gateway_sequence"] == 1
    assert browser.get(
        f"/api/uavs/copter/telemetry/history?run_id={run_id}"
    ).json() == [sample]
    assert (
        browser.get("/api/uavs/copter/telemetry/history?message_type=SYS_STATUS").json()
        == []
    )
    assert (
        browser.get("/api/uavs").json()[0]["last_received_at_utc"]
        == sample["received_at_utc"]
    )
    assert sample["received_at_utc"] in browser.get("/telemetry").text
    events = browser.get("/api/security-events?uav_id=copter").json()
    assert [
        event["reason"]
        for event in events
        if event["reason"] != "gateway_connection_closed"
    ] == ["fixture_notice", "secure_run_opened"]
    deadline = monotonic() + 2
    while not (
        closures := browser.get(
            "/api/alerts?uav_id=copter&severity=informational"
        ).json()
    ):
        assert monotonic() < deadline
        sleep(0.02)
    assert len(closures) == 1 and closures[0]["kind"] == "connection_loss"
    snapshot = browser.get("/api/uavs/copter/telemetry/snapshot").json()
    assert snapshot["connection"] == "disconnected"
    assert snapshot["source"] == "synthetic"
    assert snapshot["latest"] == snapshot["metrics"]["HEARTBEAT"] == sample
    assert 0 <= snapshot["latest_age_ms"] <= 15000
    assert "fingerprint" not in events[0]
    assert (
        browser.get("/api/security-events?uav_id=copter&reason=fixture_notice").json()
        == [event for event in events if event["reason"] == "fixture_notice"]
    )
    result = login(browser)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": result.json()["csrf_token"]}
    assert (
        browser.patch(
            "/api/devices/copter", json={"suspended": True}, headers=headers
        ).status_code
        == 204
    )
    login(browser, "operator")
    assert browser.get("/api/uavs/copter/telemetry/latest").status_code == 403
    assert browser.get("/api/uavs/copter/telemetry/history").json() == [sample]


def test_live_chart_window_and_cursor(browser: TestClient, lab: Path) -> None:
    login(browser, "viewer")
    run_id = str(uuid4())
    channel, _ = connect_gateway(lab, browser.app.state.intake.port, run_id)
    observed_at = datetime.now(UTC)
    position = {
        "message_type": "GLOBAL_POSITION_INT",
        "mavlink_version": 2,
        "frame_length": 40,
        "lat_deg": 1.0,
        "lon_deg": 2.0,
        "altitude_home_m": 0.0,
    }
    with channel:
        for sequence, sample in enumerate(
            (
                position,
                {**position, "altitude_home_m": 10.0},
                {
                    "message_type": "SYS_STATUS",
                    "mavlink_version": 2,
                    "frame_length": 40,
                    "battery_remaining_pct": 0,
                },
                {**position, "altitude_home_m": None},
            ),
            start=1,
        ):
            channel.sendall(
                encode_record(Record(run_id, sequence, observed_at, sample=sample))
            )
            assert decode_reply(LineReader(channel).read())[:3] == (
                "committed",
                run_id,
                sequence,
            )
        with open_database(lab) as db:
            db.execute(
                """UPDATE telemetry_observations SET received_at_utc = ?
                   WHERE id = (SELECT min(id) FROM telemetry_observations)""",
                (_utc_string(observed_at - timedelta(seconds=61)),),
            )
            db.commit()
        path = "/api/uavs/copter/telemetry/snapshot"
        snapshot = browser.get(path).json()
        altitude, battery, missing = snapshot["chart_samples"]
        assert altitude["altitude_home_m"] == 10.0
        assert altitude["battery_remaining_pct"] is None
        assert battery["altitude_home_m"] is None
        assert battery["battery_remaining_pct"] == 0
        assert missing["message_type"] == "GLOBAL_POSITION_INT"
        assert missing["altitude_home_m"] is None
        assert (
            altitude["received_at_utc"]
            == battery["received_at_utc"]
            == _utc_string(observed_at)
        )
        assert snapshot["sampled_at_ms"] >= observed_at.timestamp() * 1000
        assert browser.get(f"{path}?after_id={altitude['id']}").json()[
            "chart_samples"
        ] == [battery, missing]
        assert browser.get(f"{path}?include_chart=false").json()["chart_samples"] == []
        assert (
            browser.get(f"{path}?after_id={snapshot['latest']['id']}").json()[
                "chart_samples"
            ]
            == []
        )
        assert browser.get(f"{path}?after_id=-1").status_code == 422
        history = "/api/uavs/copter/telemetry/history"
        assert browser.get(f"{history}?view=runs").json()[0]["id"] == run_id
        chart = browser.get(f"{history}?view=chart&run_id={run_id}&seconds=300").json()
        points = chart["series"]["altitude_home_m"]
        assert [point["value"] for point in points] == [0.0, 10.0]
        assert points[0]["segment"] != points[1]["segment"]
        assert chart["series"]["battery_remaining_pct"][0]["value"] == 0
        filtered = browser.get(
            history, params={"view": "chart", "run_id": run_id, "message_type": "SYS_STATUS"}
        ).json()["series"]
        assert not filtered["altitude_home_m"]
        assert [point["value"] for point in filtered["battery_remaining_pct"]] == [0]
        manual = browser.get(
            history,
            params={
                "view": "chart",
                "run_id": run_id,
                "start": (observed_at - timedelta(seconds=10)).isoformat(),
                "end": observed_at.isoformat(),
            },
        ).json()
        assert [point["value"] for point in manual["series"]["altitude_home_m"]] == [
            10.0
        ]
        assert (
            browser.get(f"{history}?view=chart&run_id={run_id}&seconds=10").status_code
            == 422
        )
        assert browser.get(f"{history}?view=chart&run_id=missing").status_code == 404


def test_real_https_and_intake_shutdown(lab: Path) -> None:
    import uvicorn

    from sentinel_uav.backend import create_app
    from sentinel_uav.secure.pki import browser_credentials, initialize_browser_https

    ca = initialize_browser_https(lab)
    cert, key = browser_credentials(lab)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = create_app(lab, port=port, intake_port=0)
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
            deadline = monotonic() + 5
            while thread.is_alive() and not server.started and monotonic() < deadline:
                sleep(0.02)
            assert server.started
            intake_port = app.state.intake.port
            context = ssl.create_default_context(cafile=str(ca))
            connection = HTTPSConnection("127.0.0.1", port, context=context, timeout=3)
            try:
                connection.request("GET", "/")
                response = connection.getresponse()
                assert response.status == 200 and b"Sign in" in response.read()
            finally:
                connection.close()
            assert ca.read_bytes() != (lab / "pki" / "ca.pem").read_bytes()
        finally:
            server.should_exit = True
            thread.join(12)
    assert not thread.is_alive()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", intake_port), timeout=1)


@pytest.mark.monitoring
def test_monitoring_api(browser: TestClient, lab: Path) -> None:
    with open_database(lab) as db:
        db.executemany(
            "INSERT INTO security_events (at_utc, reason) VALUES (?, ?)",
            [
                ("2026-11-27T01:00:01Z", "signature_invalid"),
                ("2026-11-27T01:00:02Z", "signature_invalid"),
                ("2026-11-27T01:01:00Z", "signature_invalid"),
                ("2026-11-27T01:00:02Z", "signing_replay"),
                ("2026-11-27T01:00:02Z", "tls_handshake_failed"),
                ("2026-11-27T01:00:02Z", "run_not_authorized"),
                ("2026-11-27T01:00:02Z", "gateway_connection_closed"),
            ],
        )
    from sentinel_uav.telemetry.model import Transition
    from sentinel_uav.telemetry.store import TelemetryStore

    at = datetime.now(UTC)
    with open_database(lab) as db:
        store = TelemetryStore(db)
        run = store.start_run("copter", "synthetic", 1, 1, at)
        store.append(
            run, transition=Transition(at, "active", "timed_out", "heartbeat_lost")
        )

    assert browser.get("/api/alerts").status_code == 401
    login(browser, "viewer")
    assert browser.get("/api/alerts?uav_id=copter").status_code == 403
    assert browser.get("/api/incidents?uav_id=copter").status_code == 403

    session = login(browser, "operator")
    headers = {"Origin": ORIGIN, "X-CSRF-Token": session.json()["csrf_token"]}
    scope = "?uav_id=copter"
    assert browser.get("/api/alerts").status_code == 403
    assert browser.get("/api/audit").status_code == 403
    assert browser.get("/api/alerts?uav_id=other").status_code == 403
    alerts = browser.get("/api/alerts" + scope).json()
    [loss] = [alert for alert in alerts if alert["kind"] == "connection_loss"]
    payload = {"alert_id": loss["id"]}
    assert browser.post("/api/incidents" + scope, json=payload).status_code == 403
    created = browser.post("/api/incidents" + scope, headers=headers, json=payload)
    assert created.status_code == 201
    path = f"/api/incidents/{created.json()['id']}"
    assert (
        browser.post(
            "/api/incidents" + scope, headers=headers, json=payload
        ).status_code
        == 409
    )
    assert (
        browser.patch(
            path + scope,
            headers=headers,
            json={"status": "acknowledged", "note": "Reviewed"},
        ).status_code
        == 204
    )
    assert (
        browser.patch(
            path + scope, headers=headers, json={"status": "resolved"}
        ).status_code
        == 204
    )
    assert browser.get("/api/incidents?uav_id=other").status_code == 403
    [incident] = browser.get("/api/incidents" + scope).json()
    assert (incident["status"], incident["note"], incident["alert_id"]) == (
        "resolved",
        "Reviewed",
        payload["alert_id"],
    )
    summary = browser.get("/api/monitoring/summary" + scope).json()
    assert summary["incidents"] == {"open": 0, "acknowledged": 0, "resolved": 1}
    assert summary["alerts"] == {"informational": 0, "warning": 2, "critical": 0}

    assert (
        browser.post(
            "/api/incidents" + scope, headers=headers, json={"alert_id": "transport:2"}
        ).status_code
        == 404
    )
    assert (
        browser.patch(
            path + "?uav_id=other", headers=headers, json={"status": "open"}
        ).status_code
        == 403
    )

    login(browser)
    [disconnect] = browser.get("/api/alerts?severity=informational").json()
    assert disconnect["kind"] == "connection_loss"
    all_alerts = browser.get("/api/alerts").json()
    assert {alert["kind"] for alert in all_alerts} >= {
        "signature_failure",
        "replay_rejection",
        "authentication_failure",
        "unauthorized_access",
        "connection_loss",
    }
    assert sorted(
        alert["occurrences"]
        for alert in all_alerts
        if alert["kind"] == "signature_failure"
    ) == [1, 2]
    assert browser.get("/api/audit").status_code == 200
    with open_database(lab) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM security_events WHERE reason = 'signature_invalid'"
            ).fetchone()[0]
            == 3
        )


@pytest.mark.monitoring
def test_repeated_failed_login_alert(browser: TestClient) -> None:
    for _ in range(5):
        assert (
            browser.post(
                "/api/login",
                headers={"Origin": ORIGIN},
                json={"username": "operator", "password": "wrong"},
            ).status_code
            == 401
        )
    login(browser)
    alerts = browser.get("/api/alerts").json()
    repeated = [row for row in alerts if row["kind"] == "repeated_failed_logins"]
    assert len(repeated) == 1
    assert repeated[0]["severity"] == "critical"


@pytest.mark.browser
def test_gcs_routes_and_export(browser: TestClient) -> None:
    assert browser.get("/history", follow_redirects=False).status_code == 303
    assert browser.get("/static/gcs.css").status_code == 200
    assert browser.get("/static/plotly-basic.min.js").status_code == 200
    login(browser, "viewer")
    assert 'aria-current="page"' in browser.get("/history").text
    assert browser.get("/security").status_code == 403
    assert browser.get("/administration").status_code == 403
    assert browser.get("/api/uavs/copter/telemetry/export").status_code == 403
    assert browser.get("/api/uavs/other/telemetry/snapshot").status_code == 403
    snapshot = browser.get("/api/uavs/copter/telemetry/snapshot").json()
    assert snapshot["connection"] == "disconnected"
    assert snapshot["latest"] is None and snapshot["metrics"] == {}
    login(browser, "operator")
    assert browser.get("/security").status_code == 200
    assert browser.get("/api/uavs/copter/telemetry/export").status_code == 403
    login(browser)
    assert browser.get("/administration").status_code == 200
    exported = browser.get("/api/uavs/copter/telemetry/export?limit=1")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.headers["content-disposition"].startswith("attachment;")
    assert "authentication" in exported.text and "source" in exported.text
    assert browser.get("/api/uavs/copter/telemetry/export?limit=1001").status_code == 200
    assert browser.get("/api/uavs/copter/telemetry/export?limit=0").status_code == 422


def test_ids_routes_enforce_existing_roles_and_uav_assignments(browser: TestClient) -> None:
    overview = "/api/ids/overview?uav_id=copter"
    detections = "/api/ids/detections?uav_id=copter"
    assert browser.get(overview).status_code == 401
    assert browser.get("/api/ids/replay").status_code == 401

    login(browser, "viewer")
    response = browser.get(overview)
    assert response.status_code == 200
    assert response.json()["rejected_messages"] is None
    assert browser.get("/api/ids/overview?uav_id=other").status_code == 403
    assert browser.get(detections).status_code == 403
    assert browser.get("/api/ids/models").status_code == 403
    assert browser.get("/intrusion").status_code == 403
    assert browser.get("/ml").status_code == 403
    assert browser.get("/telemetry").status_code == 200

    login(browser, "operator")
    assert browser.get(detections).json() == {"rows": [], "next_offset": None}
    assert browser.get("/api/ids/detections").status_code == 403
    assert browser.get("/api/ids/detections?uav_id=other").status_code == 403
    assert browser.get("/api/ids/replay").json()["state"] == "unavailable"
    assert browser.get("/api/ids/models").json()["anomaly"] is None
    analytics = browser.get("/ml")
    assert analytics.status_code == 200
    assert "Held-out synthetic sessions" in analytics.text
    assert "The hybrid flagged 70 positive and 64 benign sessions" in analytics.text
    assert "Original window and event fixture comparison" in analytics.text

    login(browser)
    assert browser.get("/api/ids/overview").status_code == 200
    assert browser.get("/api/ids/detections").status_code == 200
