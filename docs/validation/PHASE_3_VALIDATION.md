# Phase 3 validation — signed SITL telemetry and mutual TLS

**Accepted.** The accepted Phase 2 baseline is `d6abd5479a6261b87b090adb40c7ad8eaa03f068`. The live experiment reused ArduCopter 4.8.0-dev at revision `6034266b5abffd36fb4b89f0bf61fb6db8aed85d`. [Phase 2 validation record](PHASE_2_VALIDATION.md) · [Live runbook](../PHASE3_SITL.md)

## Implemented controls

The receive-only gateway passes original MAVLink frames over a TLS 1.3 connection to the loopback intake. The intake validates server and client certificate roles through the local CA, binds the authenticated client fingerprint to a current gateway registration, and checks the authorization before resolving a duplicate receipt. Neither the running gateway nor intake loads the CA private key. The gateway has no signing-key dependency.

The intake uses separate signed, unsigned-development, and synthetic profiles. It checks the original frame's signature, source, signing link, clock, and durable replay floor in strict mode. An independent 30-second past and 5-second future bound applies to the gateway envelope. The configurable signing-clock future ceiling starts at 120 seconds in this lab. The pinned ArduPilot source advances loaded signing timestamps by 60 seconds. The live experiment records observed offsets to assess the ceiling. MAVLink signing provides message authentication and integrity. TLS provides encryption only on the gateway-to-intake connection.

SQLite migration 2 retains the Phase 2 migration and its rows. Verified observations, the latest receipt, and the signing stream floor commit in one transaction. A duplicate reply for the exact latest eligible submission confirms an existing commit. Failed verification and rolled-back transactions never advance committed state.

## Methodology

- Run the locked regression suite on Windows and Ubuntu. Use ephemeral local credentials and benign fixtures for signed, unsigned, malformed, stale, duplicate, rollback, and certificate tests.
- Run one opt-in stationary SITL experiment with 10 fresh authenticated TLS handshakes, a 10-second warm-up, and 60 seconds of telemetry. Measure up to 100 committed storage acknowledgement round trips and one controlled backend restart.
- Report milliseconds and actual sample sizes, median and nearest-rank 95th percentile. Report gateway and persisted counters independently. Treat disconnected records with no definitive acknowledgement as unresolved and report dropped and unsupported input separately.
- Save actual bindings, TLS negotiation, counters, timing samples and the run UUID in the private lab evidence file. Run history and evidence stay outside Git. Preserve a summary in this record for the final report and PPT.

## Results

On Windows Python 3.11.15, locked sync, Ruff, mypy (22 source files), and the full Pytest suite passed. Pytest reported **90 passed, 3 skipped** in 11.65 seconds. The skipped checks were the two live simulator tests and the POSIX-only permissions test. The Linux-target mypy check also passed from Windows.

On Ubuntu WSL2 with Python 3.11.15, locked sync, Ruff, and mypy (22 source files) passed. The full offline suite reported **91 passed, 2 skipped** in 6.57 seconds. Both platforms tested application checkpoint `9fba3f12dfa8fe61188ecc4aa1d4365d9e6f5b5b`. The private provisioning helper confirmed a signed heartbeat on channel 0. The direct-link test supplies separate acceptance evidence.

### Live stationary SITL

- **1 passed in 73.77 seconds** on Ubuntu 24.04.4 LTS, WSL2 kernel `6.6.87.2-microsoft-standard-WSL2`. Run `c7fb81bd-b25f-42f5-9107-4466fbf7c201` started at `2026-11-27T05:02:38.974839Z` and ended at `2026-11-27T05:04:01.375999Z`. Warm-up was 10.015 s and steady observation 60.000 s.
- Mutual authentication negotiated **TLS 1.3**, `TLS_AES_256_GCM_SHA384`. The observed listeners were UDP `127.0.0.1:14550` and TCP `127.0.0.1:9443`. ArduCopter's telemetry peers were on loopback and RC input used a Unix socket. Simulator and lab-port teardown was confirmed after the test.
- **492 verified signed observations were committed and acknowledged.** SQLite contained 71 heartbeats, 141 position observations, 140 battery-status observations, and 140 system-status observations. The gateway reported 2,132 received, 501 accepted for forwarding, 1,631 unsupported, and 9 dropped during recovery teardown. No rejected or unresolved events were recorded by the gateway counters during this run. The simulator stayed disarmed.

| Local measurement | Samples | Median | P95 |
|---|---:|---:|---:|
| Fresh authenticated TLS handshakes | 10 | 1.751 ms | 4.738 ms |
| Send to committed storage ACK | 100 | 8.947 ms | 19.301 ms |

The single controlled backend restart took 65.825 ms. From the first reconnect attempt to a new committed ACK took 58.794 ms. These intervals use different start points. Accepted signing clock offsets ranged from −13.962 s to +10.476 s across 492 observations (median −6.569 s, P95 +7.469 s). The positive offset supports allowing some future skew. This run does not establish that the entire configurable 120-second allowance is necessary. The simulator hop remained readable, and the single-host timing sample does not characterize a physical UAV network.

Raw timing samples and binding excerpts remain in the private WSL lab file `phase3-signed-sitl-c7fb81bd-b25f-42f5-9107-4466fbf7c201.json` under `~/.local/state/sentinel-uav/phase3-codex-9fba3f1/`. Production deployment, large-scale benchmarking, and advanced administration are deferred under the academic prototype scope.

## Acceptance checklist

- [x] Locked Windows and native Ubuntu offline checks pass.
- [x] Certificate trust and current authorization, signed rejection, duplicate handling, rollback, and replay across restart pass controlled tests.
- [x] Actual simulator sends verified signed MAVLink 2 on the selected local link through TLS 1.3 mutual authentication.
- [x] Committed live heartbeat and position rows, verified local bindings, and controlled backend recovery are observed.
- [x] Actual reliability counters, timing distributions, signing clock offsets, and limitations are preserved.

The live gate requires pinned simulator evidence. Fixture outcomes do not establish live reception or performance.
