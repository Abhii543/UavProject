# SENTINEL UAV architecture

Python 3.11 and a project-scoped `uv` environment provide the application foundation. See the [project handover](PROJECT_HANDOVER.md) for verified behavior, the [Phase 2 validation record](validation/PHASE_2_VALIDATION.md) for live results, and the [Phase 2 runbook](PHASE2_SITL.md) to reproduce the experiment.

## Major project intrusion detection

The existing secure intake commits telemetry, the receipt and any replay-floor update before acknowledging the gateway. A separate worker reads only committed receipts in complete 30-second windows, scoped to one UAV, secure run and profile. It waits 31 seconds for late arrivals and limits catch-up to six recent windows. Sparse nonempty windows record abstentions. Empty intervals have insufficient coverage to establish monitored silence.

The configured model directory stores only locally generated, trusted artifacts. The synthetic feature schema uses observable cadence and message-type composition. Signed SITL has separate feature names for verified MAVLink frame size and requires its own trained model. Rule outcomes remain independent evidence. The model supplies advisory scores only and cannot change acceptance, replay state, identity or authorization.

Migration 5 stores versioned window assessments and a stable alert for each contiguous anomaly episode. Migration 6 adds the actual write-time timestamp to new assessments. Older rows retain a null timestamp. A scoped read view combines advisory episodes with deterministic alerts, and an incident may link either source. Assessments identify ML as their origin and keep correlated events as context. The research page reads held-out Random Forest predictions and metrics from local JSON reports. It labels recorded research separately from runtime observations. [Dataset and profile definitions](MAJOR_DATASETS.md) · [Alignment audit](validation/PROBLEM_STATEMENT_ALIGNMENT.md)

## Phase 2 telemetry collector

The Phase 2 live setup uses two local ArduPilot Copter SITL links in WSL2. The scenario console connects MAVProxy on loopback UDP port 14551. A separate simulator serial endpoint sends directly to the receive-only SENTINEL collector on loopback UDP port 14550. The collector decodes supported MAVLink 1 or 2 frames, normalizes measurements, and stores observations and connection transitions in SQLite. A local CLI displays status and retrieves run history.

The decoder preserves original received frame bytes at the adapter boundary for future verification. The database saves normalized observations and frame metadata. Phase 2 checks framing, checksums, and configured source IDs. Cryptographic authentication remains unverified. Phase 3 must verify signed MAVLink 2 from real SITL on the selected live link. [MAVLink serialization](https://mavlink.io/en/guide/serialization.html)

| Message | Measurements and units |
|---|---|
| `HEARTBEAT` | Armed state, mode code, and mode name when recognized. Source system and component IDs identify the configured simulation feed. |
| `GLOBAL_POSITION_INT` | Latitude and longitude in degrees, altitude above mean sea level and above home in meters, and horizontal ground speed in meters per second derived from north and east velocities. Vehicle boot time, when present, is in milliseconds. |
| `SYS_STATUS` | Battery pack voltage in volts, current in amps, and remaining charge as a percentage. |
| `BATTERY_STATUS` | Current in amps and remaining charge as a percentage for battery ID 0. The latest fresh current and percentage report from either battery message takes precedence. Pack voltage comes from `SYS_STATUS`. |

Each observation uses its own UTC receive timestamp. Vehicle boot time stays separate. Unavailable measurements use null and valid zero readings are preserved. Each CLI field includes its value, UTC receive time, and freshness. A heartbeat can advance link state while position or battery readings remain stale after the default five seconds. The collector starts in `waiting`. A missing first heartbeat produces `initial_timeout` after 15 seconds and exits with code 2 after closing the run. A shorter requested duration that ends without a heartbeat also exits with code 2. Loss of an established heartbeat produces `timed_out` after five seconds, and the collector stays available for recovery. The next matching heartbeat restores `active`. Clean shutdown closes the run and releases the socket. An abrupt exit may leave an unfinished run in history. History displays rows newest first with a default limit of 20, configurable from 1 to 100.

The deterministic fixture source follows the same decode and storage path and records `synthetic` provenance. The live source records `sitl` provenance. The live integration test is opt-in and requires the external simulator feed.

## Secure telemetry pipeline

Phase 3 implements the gateway and GCS-side intake as local CLI processes. The gateway receives the existing direct SITL stream and retains the original frame bytes for the backend. The backend validates and normalizes each admitted record. The browser and user policy in the diagram remain scheduled for later phases. [Phase 3 lab runbook](PHASE3_SITL.md) · [Validation evidence](validation/PHASE_3_VALIDATION.md)

```mermaid
flowchart LR
    subgraph Simulation["Local simulation"]
        T["Local SITL scenario tools"] --> S["ArduPilot Copter SITL"]
        F["Synthetic fixture"]
    end
    S -->|"Loopback MAVLink 2"| G["Python telemetry gateway"]
    F -->|"Synthetic profile"| G
    G <-->|"TLS 1.3 mTLS / records and acknowledgements"| I
    subgraph Backend["One FastAPI / Uvicorn process"]
        I["Bounded intake listener"] --> V["Device policy, MAVLink validation, normalization"]
        V -->|"Atomic telemetry and replay-state commit"| DB[("SQLite")]
        W["GCS, sessions, and user policy"] --> DB
    end
    B["Browser"] <-->|"Loopback HTTPS"| W
    W -->|"Authorized export and schema manifest"| R["Future research"]
```

## Communication boundaries

| Link or identity | Design |
|---|---|
| SITL source | Forward the original MAVLink 2 frame from the loopback link. The backend uses `pymavlink` to check source IDs, signing integrity and freshness, and the per-UAV signing stream. Signing authenticates possession of the shared key. The local payload remains readable. Phase 3 requires verified signed frames from actual SITL. The unsigned development profile is explicit and rejects invalid signatures. |
| Gateway transport | TLS 1.3 protects traffic and authenticates both peers. The backend maps the verified client certificate fingerprint to one active gateway registration, UAV, and allowed source profile. It checks credential and UAV state on every submission. |
| Browser transport | Loopback HTTPS authenticates the server. Application sessions establish user identity. Backend role, assignment, and UAV-state checks decide user access. |
| Local storage | Backend and explicit maintenance operations own SQLite access. OS permissions protect the runtime directory. [Threat model](THREAT_MODEL.md) |

### Gateway protocol v1

- Use UTF-8 JSON Lines with an 8 KiB maximum line size. A `hello` supplies the protocol version and a run UUID generated at gateway startup. Each `telemetry` record supplies the run UUID, a positive increasing sequence, UTC observation time, and one original MAVLink frame encoded as base64 or a typed synthetic sample. The verified registry supplies gateway, UAV, and profile identity.
- Reject unknown versions or fields, malformed or oversized records, unregistered identities, closed runs, wrong profiles, timestamps older than 30 seconds, and timestamps more than 5 seconds ahead. Independently verify the MAVLink source and signature, normalize supported messages, and preserve unavailable fields as null.
- Respond with `committed`, `duplicate`, `rejected`, or `retry`, including run and sequence when available. A successful new acknowledgement follows one SQLite commit of the telemetry row, gateway cursor and record digest, and applicable MAVLink replay state. An identical retry of the latest committed sequence returns `duplicate` without reinserting. Reject conflicting payloads at the same sequence and older sequences.
- Bound connections to one per gateway and eight total, with one outstanding record per connection. Set a 5-second connect and handshake limit, 5-second record and acknowledgement limits, and a 15-second idle timeout. Reconnect with capped exponential backoff from 1 to 10 seconds. Retry an eligible outstanding record unchanged. A backend restart preserves the run and cursor. A gateway restart creates a new run and closes the previous one. The MAVLink replay floor persists across runs.
- Bound the shared database queue to 64 jobs and the gateway waiting buffer to 128 records. Signal retry when possible, drop expired or excess buffered observations, and record coverage gaps. A gateway restart can lose unacknowledged in-memory samples.
- Check current gateway and run authorization and the envelope timestamp under the SQLite write lock before looking up duplicate receipts. Verify each signed record with disposable pymavlink state. Commit its replay floor only together with the observation and receipt. The signed profile remains independent of the explicitly unsigned and synthetic profiles.

### Service lifecycle and credentials

Use one Uvicorn worker with reload disabled in integrated runs. FastAPI lifespan starts a dedicated database worker and a separate bounded listener thread inside the process after configuration and migrations pass. Explicit TLS handshakes allow errors before identification to be recorded. Startup failures prevent readiness. Fatal listener or database failures mark the process unhealthy and initiate shutdown. Stop admission, drain accepted work for up to 10 seconds, then close connections and storage.

Use separate local CAs for browser HTTPS and mTLS and separate leaf certificates for their server and gateway roles. Approve any Windows trust-store change before importing the fingerprint-verified public browser CA certificate. Keep the mTLS CA in application trust files. Use `https://localhost:8443` for the browser and `127.0.0.1:9443` for intake. Provision gateway registrations through a local admin command in Phase 3. Proposed lab leaf validity is 30 days. Rotation replaces the active fingerprint and closes the old connection. Expiry, revocation, and UAV suspension block further intake. Keep signing keys and TLS private keys in protected local files.

Phase 3 uses 30-day local mTLS leaves. The issuing CA's private key is kept in the lab's separate authority directory and loaded only by administration. The connected gateway uses its own leaf and public CA trust file, while the intake loads the signer key for the enrolled generation. Signing-key rotation also issues a fresh client certificate after retirement of the previous registration. The lab's signing clock future ceiling defaults to 120 seconds and is separate from the five-second gateway envelope limit.

## Browser and authorization

Use FastAPI, Jinja2 and locally bundled Plotly, with same-origin data endpoints. Check the current user, session expiry, role, assignment, and relevant UAV state on the backend. Deny unspecified permissions. Use Argon2id, hashed opaque session tokens, secure cookies, CSRF checks, persistent per-account login throttling, and session invalidation on logout. Preserve authorized historical reads after UAV suspension.

| Action | Administrator | Operator | Viewer |
|---|---|---|---|
| View telemetry, history, communication status, and registry details | All UAVs | Assigned UAVs | Assigned UAVs |
| Register, assign, activate, suspend, or revoke UAVs or gateways | Allowed | Denied | Denied |
| List and register accounts with an initial role | Allowed | Denied | Denied |
| Change an existing role, disable an account, or revoke another user's session | Unimplemented | Unimplemented | Unimplemented |
| View security events and incidents | All | Assigned UAVs | Denied |
| Create or update mission records | Active UAVs | Assigned active UAVs | Denied |
| View mission history | All UAVs | Assigned UAVs | Assigned UAVs |
| Create incidents, change status, and add notes | Allowed | Assigned UAVs, including suspended UAVs | Denied |
| View authorization decisions | All | Own decisions | Own decisions |
| View global audit or export research data | Allowed | Denied | Denied |
| View project references and sign out | Allowed | Allowed | Allowed |

## Storage and operational records

Use Python's `sqlite3` with context-managed connections and explicit write transactions. Phase 1 enables foreign keys, a five-second busy timeout, WAL, and full synchronization. Initial WAL activation retries transient busy results within the same five-second budget. The runner reserves `schema_migrations` and atomically commits the pending batch and its ledger entries. The ledger records each version, name, SQL checksum, and UTC application time. Phase 2 uses the same append-only migration list in every application entry point and upgrades the ledger-only foundation from version 0 to version 1. When the backend is introduced, a dedicated worker owns the operational connection and processes short transactions off the web event loop. Keep history and export queries paginated.

| Phase | Schema responsibilities |
|---|---|
| 1 | Migration infrastructure and the `schema_migrations` ledger. |
| 2 | Migration 1 adds `main.uavs`, `main.simulation_runs`, `main.telemetry_observations`, and `main.connection_transitions`. A UAV owns runs, and each run owns its observations and transitions. The run records provenance. |
| 3 | Gateway registrations and certificate lifecycle, intake cursors, MAVLink signing replay state, communication records, and security events. |
| 4 | Users, roles, sessions, unique UAV assignments, login-throttle records, authorization decisions, and audit records. |
| 5–7 | History indexes and retention, mission records, incidents, linked events, and investigation notes. |

Record connection and heartbeat transitions when first observed, and start recording validation, identity, and authorization outcomes when those capabilities are introduced. Include UTC time, typed reasons and correlation identifiers. Keep live source, recorded source, synthetic provenance, recency, and availability explicit. Export run IDs, observation times, units, meanings, missing-value semantics, and validation metadata. Only use a ground-truth label from an explicitly controlled and documented scenario.

Keep replay state independent of telemetry retention. Use a local maintenance command and SQLite's backup API. Restore offline into a separate database and check integrity and foreign keys before activation. Invalidate sessions, close runs, reapprove assignments and reissue gateway credentials and SITL signing keys before resuming intake.
