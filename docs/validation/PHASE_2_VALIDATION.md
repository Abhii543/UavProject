# Phase 2 validation — live SITL telemetry

**Disposition:** Accepted. The evidence covers the Phase 2 receive-only telemetry, local networking, recovery, persistence, and regression gates. The live observations and Ubuntu test results below are operator-reported for the tested revisions. The Windows offline result was recorded in the project workspace.

## Environment and method

| Item | Tested configuration |
|---|---|
| Live environment | Ubuntu 24.04.4 LTS under WSL2 |
| Application interpreter | Python 3.11.15 |
| Simulator | ArduCopter 4.8.0-dev |
| ArduPilot revision | `6034266b5abffd36fb4b89f0bf61fb6db8aed85d` |
| Application checkpoint | `d96c6b3280ca89a4bcf301f6f25d07e4734de622` |
| Phase 1 baseline | `44e325e5a3cb406115ff19152a332fb54b1d14e6` |
| Manual SITL run UUID | `51b8b766-51bb-4722-ba3b-912c41253a16` |
| Run start (UTC) | `2026-11-26T22:47:50.741381Z` |
| Run end (UTC) | `2026-11-26T23:04:41.913755Z` |

The operator connected the local MAVProxy console to the pinned SITL instance and used SENTINEL's separate receive-only loopback feed to observe stationary, takeoff, hover, movement, and landing telemetry. The operator inspected process sockets and checked Windows-to-WSL TCP reachability with an HTTP probe. After landing, the operator stopped and restarted the simulator while the collector stayed running, then retrieved the original run from a new application process. The opt-in automated integration test exercised the real SITL feed separately. [Live runbook](../PHASE2_SITL.md)

## Automated results

| Environment | Check and repository command | Observed result |
|---|---|---|
| Windows | `uv run --locked pytest` | 49 passed, one live test skipped |
| Ubuntu WSL2 | `uv run --locked pytest -m "foundation or simulator"` | 49 passed, one deselected in 2.62 seconds |
| Ubuntu WSL2 | `uv run --locked ruff check .` | Passed |
| Ubuntu WSL2 | `uv run --locked mypy src` | Passed, 12 source files checked |
| Ubuntu WSL2 with actual SITL | `uv run --locked pytest -m sitl --run-sitl --sitl-port 14550` | 1 passed, 49 deselected in 12.25 seconds |

The Ubuntu results come from the operator's summary. The commands above are the repository's reproduction commands. The passing live test covers a successful collector return code, an active connection, at least three heartbeats, at least one position message, a final `stopped` snapshot, and persisted heartbeat and position observations. The message counts in the assertions are test thresholds. Offline fixture results provide separate regression evidence. [Live test implementation](../../tests/test_telemetry_sitl.py)

## Live telemetry and local network

| Observation | Reported result |
|---|---|
| Simulator and console | Actual ArduPilot SITL and MAVProxy connection established. MAVProxy received 1,436 vehicle parameters. |
| Collector input | SENTINEL received MAVLink 2 telemetry from the running simulator. Authentication status was `unverified`. |
| Stationary | Altitude above home −0.006 m, remaining battery 100%, battery voltage 12.6 V. |
| Simulated takeoff and hover | Target 10 m. Observed hover altitudes were 9.998 m, 10.000 m, and 10.001 m. |
| Mode and arming | `STABILIZE` → `GUIDED` → `LAND`. Armed status became true during flight. |
| Horizontal movement | Changed coordinates showed horizontal displacement. A displacement distance was not supplied. |
| Landing | Reported altitude −0.007 m. Battery remaining 73%. Current reached 0 A at ground level. |
| Disarm observation | Disarmed state was observed after simulator restart. |

The socket inspection showed SENTINEL on `127.0.0.1:14550`, MAVProxy on `127.0.0.1:14551`, ArduPilot telemetry connections on loopback, and RC input on a local Unix socket. The operator observed no simulator wildcard input listeners during the inspection. The Windows-to-WSL HTTP probe returned HTTP 200 with the body `sentinel-wsl-loopback`.

## Interruption, recovery, and persistence

- Before the interruption capture, the collector showed **759 accepted heartbeats** and **1,513 accepted position messages**.
- After the simulator stopped, the collector entered `timed_out`. Measurements were marked stale, and stale values displayed as `null`.
- After the manual restart, the collector returned to `active` and fresh values resumed under the same run UUID. The recovery capture showed **786 accepted heartbeats** and **three malformed messages**. Wrong-source, truncated, and oversized counters were zero in that capture. The counters describe the supplied snapshots. Whole-run totals were not supplied.
- A new application process retrieved **20 historical observations** with a history limit of 20. All five reported connection transitions were persisted.

| Sequence | State | Timestamp (UTC) |
|---:|---|---|
| 1 | `waiting` | `2026-11-26T22:47:50.741381Z` |
| 2 | `active` | `2026-11-26T22:47:50.958312Z` |
| 3 | `timed_out` | `2026-11-26T23:01:40.046946Z` |
| 4 | `active` | `2026-11-26T23:03:22.515819Z` |
| 5 | `stopped` | `2026-11-26T23:04:41.913755Z` |

The elapsed time between `timed_out` and the recovered `active` transition was **102.468873 seconds** (approximately **102.47 seconds**). This is the observed interval including the manual restart delay. Algorithmic recovery latency was not measured.

### Shutdown evidence

The reported `stopped` transition and matching run-end timestamp, recovered by a new process, verify that the manual collector run was closed durably. Storage writes both values in one transaction. The operator-reported live test pass also verifies successful return and a final `stopped` snapshot in the automated collector run. The manual stop reason and final ArduPilot and MAVProxy process or socket teardown output were not supplied. [Shutdown transaction](../../src/sentinel_uav/telemetry/store.py)

## Acceptance checklist

- [x] Pinned application and ArduPilot revisions, Ubuntu version, and Python interpreter identified.
- [x] Actual ArduPilot heartbeat and MAVLink 2 telemetry observed. The live integration test passed.
- [x] Loopback telemetry and console bindings, local Unix RC input, and Windows-to-WSL HTTP reachability observed.
- [x] Hover, movement, landing, flight mode changes, and armed status demonstrated in simulation.
- [x] Feed interruption, stale-value handling, and recovery under the same run UUID observed.
- [x] Collector run closure and observation and transition history verified across processes.
- [x] Windows and Ubuntu offline regression results recorded, including native Ubuntu Ruff and mypy results.

## Limitations and academic use

- Pre-restart disarming is **unverified**. The underlying WSL history was not accessible from this documentation session, and the supplied summary records disarming only after restart.
- The cause of the three malformed messages in the recovery capture is **unverified**. Raw simulator logs, screenshots, full telemetry history, and final external process teardown output were not available in this documentation session. This document preserves the supplied measurements and test statistics.
- Phase 2 demonstrates reception, freshness, loss detection, and durable history on the observed local setup. MAVLink 2 framing and checksum validation leave authentication unverified. Verified signed MAVLink 2 remains a mandatory Phase 3 gate.
- Use this record as the source for the final report, PPT, and research notes. Attribute the live results to the recorded SITL run, keep the automated test result separate, and preserve the qualifiers on the counters and manual restart interval.
