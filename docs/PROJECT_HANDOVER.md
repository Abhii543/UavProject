# SENTINEL UAV project handover

## Problem and objectives

A ground station must distinguish current, authorized simulator observations from stale, synthetic, or rejected input. SENTINEL UAV demonstrates that distinction in a local B.Tech cybersecurity prototype. Its objectives are to receive civilian SITL telemetry, verify the selected signed source and gateway, preserve an auditable history, and restrict access to the resulting records. The website is receive-only. Flight scenarios run in local simulator tooling.

## Architecture and technology

ArduPilot Copter SITL sends original MAVLink 2 frames over loopback UDP 14550 to the Python gateway. The gateway forwards observations over TLS 1.3 mTLS on TCP 9443. Intake checks registry state, profile, source, signatures, freshness and replay state. SQLite commits the observation and receipt state before the gateway receives a committed acknowledgement. The same backend serves the GCS and scoped APIs over HTTPS on TCP 8443. [Architecture, flow diagram, schema and permission matrix](ARCHITECTURE.md) · [Threat model](THREAT_MODEL.md)

| Module | Technology and responsibility |
| --- | --- |
| Simulator and telemetry | Pinned ArduCopter on Ubuntu WSL2, pymavlink decoding, normalized observations and explicit source attribution. A deterministic synthetic profile supports the local fallback. |
| Gateway and intake | Python 3.11, Python TLS, cryptography-based local PKI, bounded buffering, per-UAV signature and replay verification, and certificate enrollment and revocation. |
| Identity and API | FastAPI and Uvicorn, Jinja2, Argon2id password hashes, secure revocable sessions, CSRF, roles and assignments. |
| Persistence and monitoring | SQLite migrations, observations, receipts, scoped history and CSV, events, audit, mission records, manually linked incidents, backup and offline restore. |
| Website and environment | HTML, CSS, JavaScript and bundled Plotly. `uv` pins the isolated environment. Ruff, mypy, Pytest and existing isolated Playwright tooling supplied validation evidence. |

## Methodology and phase results

Checks progressed from database and fixture tests to actual loopback SITL, signed intake, and a browser walkthrough. Controlled negative cases exercised validation and access policy. Live, fixture and recovery evidence refer to the documented revisions and environments.

| Phase | Observed evidence |
| --- | --- |
| 1 | Windows foundation suite passed 19 tests. Runtime smoke returned SQLite integrity `ok`. |
| 2 | Real SITL integration passed. The operator observed hover near 10 m, movement, landing and recovery with unverified authentication provenance. [Evidence](validation/PHASE_2_VALIDATION.md) |
| 3 | 492 signed observations committed and acknowledged. Ten TLS handshakes had 1.751 ms median and 4.738 ms P95. One hundred storage ACK samples had 8.947 ms median and 19.301 ms P95. [Evidence](validation/PHASE_3_VALIDATION.md) |
| 4 | Windows regression reported 92 passed and three skipped. Tests covered identity, assignment denial, session invalidation, and suspension on an existing connection. |
| 5 | Windows regression reported 95 passed and three skipped. Storage checks exercised history, retention, backup and offline restoration. |
| 6 | Six focused API checks passed, including loopback HTTPS and synthetic mTLS telemetry visible in the GCS. Regression reported 101 passed and three skipped. |
| 7 | Two monitoring checks passed. Regression reported 103 passed and three skipped. |
| 8 | Desktop and mobile Edge smoke used synthetic telemetry. Regression reported 104 passed and three skipped. |
| 9 | Ubuntu regression reported 105 passed and two skipped. Both opt-in live checks passed. Three signed runs reconciled 602 ACKs and verified rows. All six screenshots are preserved. [Evidence](validation/PHASE_9_VALIDATION.md) |
| 10 | Startup, demonstration and academic handover consolidated using the accepted evidence. |

In Phase 9, the signed integration run committed 492 rows. The two browser runs committed 54 and 56, both with zero internal sequence gaps and with drops recorded at teardown or revocation. The 100 integration ACK samples had 12.23 ms median and 24.65 ms P95. The controlled reconnect reached a new committed ACK in 64.84 ms from the first reconnect attempt. In the separate browser interruption check, Disconnected appeared by 5.18 s, Stale by 9.99 s, and Connected and Fresh returned within 4.91 s of gateway restart. Restoring offline to a separate directory retained 602 observations, 602 receipts and one incident, with integrity and foreign-key checks passing. [Phase 9 measurements and screenshots](validation/PHASE_9_VALIDATION.md)

## Limitations and future ML extension

Phase 9 used a stationary, disarmed simulator on one host. Phase 2 supplies separate flight-scenario observations. Timing samples characterize the tested lab, with browser polling and observation age influencing display transitions. The signed simulator hop authenticates messages while its payload remains readable. The gateway can lose buffered or unresolved observations at shutdown. Monitoring applies deterministic rules to recorded evidence. Raw lab logs and timing files stay in private runtime storage. [Validation limits](validation/PHASE_9_VALIDATION.md#evidence-and-limitations)

The major project can use authorized CSV fields and controlled scenario labels to build a research dataset. Preserve run identifiers, timestamps, units, missing values, and verification metadata. Split by run before evaluating models to avoid leakage across correlated observations. Candidate methods include Isolation Forest and Random Forest alongside the existing rule baseline. Dataset acquisition, training, evaluation, and deployment are deferred. [References and dataset candidates](REFERENCES.md) · [Project specification](../PROJECT_SPEC.md#major-project)

Use the [demo guide](DEMO.md) for the local walkthrough and the [storage architecture](ARCHITECTURE.md) for offline restoration.

## Signing-clock follow-up

At source revision `f25f55a`, the SITL-only signing-clock patch and backend-based observation age were checked in a ten-minute stationary run. The lab recorded 4,201 new verified observations, including 600 disarmed heartbeats, and zero new signing rejections. All 121 samples advanced, the oldest sampled latest observation was 0.405 seconds old, and sampled signing lag was 0–19 ms. Two targeted backend tests and six JavaScript freshness cases passed. The updated JavaScript was served over HTTPS. The browser freshness label was not directly observed during this follow-up. [Patched SITL startup](DEMO.md#2-start-four-ordinary-ubuntu-terminals)
