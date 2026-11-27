# Phase 9 final end-to-end validation

Tested application revision `5aa0842c6830c14e7ac1f9ce826ca0eb12b21393` on Ubuntu 24.04.4 LTS under WSL2 (`6.6.87.2-microsoft-standard-WSL2`), with Python 3.11.15 and the installed ArduCopter build at `6034266b5abffd36fb4b89f0bf61fb6db8aed85d`. The simulator stayed stationary and disarmed. This phase validates the existing application.

## Executed checks

| Check | Observed result |
| --- | --- |
| `uv sync --locked --python 3.11.15` | Passed with 38 locked packages resolved. |
| `uv run --locked ruff check .` and `uv run --locked mypy src` | Passed. Mypy checked 26 source files. |
| `uv run --locked pytest -q` | 105 passed and 2 opt-in tests skipped in 15.55 s. |
| `pytest -q -m 'sitl or signed_sitl' --run-sitl --run-signed-sitl --secure-runtime-dir="$state" --sitl-port=14550` | 2 passed and 105 deselected in 86.29 s against the pinned live simulator. The direct receiver records unverified provenance. The secure test verifies signatures in the intake. |

The signed test run `f987d32a-33f7-4b6a-9ce8-998f83060b7a` negotiated TLS 1.3 with `TLS_AES_256_GCM_SHA384`. Both the UDP receiver and TCP intake bound to loopback. Its 492 committed acknowledgements matched 492 verified MAVLink 2 SQLite rows (71 heartbeats, 141 position, 140 battery status, 140 system status). The gateway received 2,129 frames, including 1,628 unsupported frames, and dropped nine buffered observations during recovery teardown. The first reconnect attempt reached a new committed acknowledgement in 64.84 ms. The existing test sampled 100 committed ACK latencies (12.23 ms median, 24.65 ms P95). Accepted signing timestamp offsets ranged from −9.81 s to +53.30 s with the existing 120 s ceiling.

## Live signed browser demonstration

Playwright used the existing Ubuntu headless Chromium binary with the real loopback services. Both browser runs followed the complete path from pinned SITL over MAVLink 2, through the gateway and TLS 1.3 mTLS intake, into SQLite, and out through FastAPI HTTPS to the GCS. Together with the signed test above, the three signed runs produced 602 durable rows.

| Browser run | Run ID | Committed ACKs / verified rows | Gap evidence |
| --- | --- | --- | --- |
| Initial | `07e8a5c0-d4c2-4232-9e2a-4b8a99c18f85` | 54 / 54 | Zero internal sequence gaps. Two buffered observations dropped at shutdown. |
| After gateway restart | `7781adb4-7d74-4626-855d-04bdb038a90c` | 56 / 56 | Zero internal sequence gaps. At revocation and teardown the gateway reported one rejected, one unresolved, and nine dropped observations. |

| Acceptance check | Observed result and screenshot |
| --- | --- |
| Live values, graphs, provenance | Both runs displayed 0.0 m above home, 100% battery, coordinates −35.36326 / 149.16524, STABILIZE, Disarmed, and two Plotly traces. Mode and position matched the API. The GCS showed Fresh, ArduPilot SITL, Verified MAVLink signature, and Accepted via TLS 1.3 mTLS. [Live overview](evidence/phase-9/01-live-overview.png) |
| Interruption and recovery | With SITL and FastAPI still running, the display showed Disconnected 5.18 s after stopping the gateway and Stale 9.99 s after the stop. The visible age starts at the last stored observation. After gateway restart, Connected and Fresh with a new signed run and chart were visible within 4.91 s. [Interrupted](evidence/phase-9/02-disconnected-stale.png) · [Recovered](evidence/phase-9/03-recovered-overview.png) |
| Controlled rejection and incident | A local TLS client without a client certificate received `certificate_required`. The GCS showed `tls_handshake_failed` and a warning `authentication_failure`. The administrator linked and resolved incident 1 with a persisted note. Later, revoking the disposable lab gateway during intake produced `gateway_not_authorized` and an `unauthorized_access` alert. The run stayed at 56 stored rows after rejection. [Alert and incident](evidence/phase-9/04-security-incident.png) |
| History and CSV | The administrator filtered the earlier run to `GLOBAL_POSITION_INT`, saw verified SITL history and its altitude chart, and received a CSV attachment containing all 16 matching rows. Every exported row had the expected run, message type, source, and authentication. [Filtered history](evidence/phase-9/05-filtered-history.png) |
| Administrator and viewer | The administrator registered a second UAV and created and assigned a viewer to the live simulator. The viewer opened assigned history at 390 px. Direct security, administration, users, alerts, export and unassigned history requests each returned HTTP 403. Both logout actions invalidated their sessions. [Mobile viewer](evidence/phase-9/06-viewer-history-mobile.png) |
| Shutdown and restore | FastAPI completed graceful shutdown, ArduCopter exited, and listeners on 8443, 9443 and 14550 were released. Offline backup and restore to a separate private directory retained 602 observations, 602 secure receipt rows and one incident. SQLite 3.50.4 integrity and foreign-key checks passed. The restored copy had closed runs, revoked credentials, and empty sessions and assignments. |

## Evidence and limitations

- The fresh Ubuntu regression includes controlled fixtures for signature rejection, replay, credential checks, audit rules and storage recovery. The Phase 8 desktop and mobile smoke used synthetic telemetry.
- The prior Phase 2 operator run supplies hover, movement and landing evidence. Phase 3 supplies the earlier detailed signed-transport timing sample. These are local observations from separate tested revisions. [Phase 2 validation](PHASE_2_VALIDATION.md) · [Phase 3 validation](PHASE_3_VALIDATION.md)
- This stationary lab verifies local message, storage and browser behavior. The local timings do not characterize a physical network. Connection is the admitted gateway socket state. Freshness uses a 15-second observation age and five-second visible-tab polling. Independent telemetry samples can have different timestamps.
- The disposable browser context accepted the lab's HTTPS certificate. A separate HTTPS request verified the server against the lab browser CA. Playwright ran in an isolated tool environment. The application and its locked dependencies remain at the tested revision.
- Raw evidence was retained in the private Ubuntu runtime directory. It includes the signed-test JSON with raw samples, `browser-results.json`, `browser.py`, gateway logs, `shutdown.log` and `restore-results.log`. Keep the runtime and database private.

## Final demonstration checklist

Use a fresh private lab. Follow provisioning and the patched direct UDP launch in the [signed SITL demo guide](../DEMO.md#2-start-four-ordinary-ubuntu-terminals), using the same lab path in each terminal. Keep SITL disarmed. Run the backend and gateway in separate Ubuntu terminals. The backend owns the mTLS intake.

```bash
cd "$HOME/src/sentinel-uav"
state="$HOME/.local/state/sentinel-uav/phase9-demo"
uv run --locked python -m sentinel_uav.identity --runtime-dir "$state" --username admin
uv run --locked python -m sentinel_uav.backend init-https --runtime-dir "$state"
uv run --locked python -m sentinel_uav.backend serve --runtime-dir "$state"
# Separate terminal, with the same state value.
uv run --locked python -m sentinel_uav.secure gateway --runtime-dir "$state" --profile sitl-signed
```

- [x] Open the [loopback GCS](https://127.0.0.1:8443/) in a browser profile that trusts the fingerprint-verified lab CA. Check live telemetry, both chart traces, Fresh, and the signed mTLS provenance.
- [x] Create and assign a viewer. Confirm assigned history is available and direct privileged and unassigned routes return 403.
- [x] Stop the gateway, wait for Disconnected and Stale, then restart it and confirm Fresh with a new run ID.
- [x] Make the certificate check below. Check the authentication warning and create, update and resolve its incident. If demonstrating revocation, revoke the disposable gateway after checking history.
- [x] Filter to an earlier run and message type, compare history and administrator CSV provenance, and sign both users out.
- [x] Stop gateway, backend, and SITL. Confirm no demo listeners remain with `ss -H -lntu '( sport = :8443 or sport = :9443 or sport = :14550 )'` and no simulator is running with `pgrep -ax arducopter`.

```bash
timeout 5 openssl s_client -quiet -connect 127.0.0.1:9443 -tls1_3 \
  -CAfile "$state/pki/ca.pem" -verify_ip 127.0.0.1 -verify_return_error </dev/null
# Optional, last security check in the disposable lab.
uv run --locked python -m sentinel_uav.secure admin revoke-gateway --runtime-dir "$state"
```
