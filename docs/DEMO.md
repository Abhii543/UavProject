# Local demonstration

Start from the [README installation steps](../README.md#prerequisites-and-installation). The [Windows quick start](../README.md#quick-start-on-windows) provides the shortest demonstration and uses synthetic observations. Use signed SITL for the live verification walkthrough.

## Signed SITL on Ubuntu WSL2

In Ubuntu WSL2, open the updated application checkout. The launcher reuses `~/.local/state/sentinel-uav/handover-signed`, the pinned ArduPilot checkout, and its existing Python environment.

### Start an existing signed lab

From the application checkout, use the installed `tmux` to start all four services. The launcher builds the [SITL signing-clock patch](sitl-signing-clock.patch) when needed, verifies the cached executable, and checks the service ports before starting. The build restores the stock executable and source files.

```bash
bash scripts/signed-sitl.sh start
bash scripts/signed-sitl.sh status
```

Open the authenticated MAVProxy console. Press Ctrl+B, then D to detach while the stack keeps running.

```bash
tmux attach-session -t sentinel-signed
```

The backend serves HTTPS on TCP 8443 and accepts mTLS on TCP 9443. The gateway listens on loopback UDP 14550. MAVProxy uses the existing enrolled binary key on the separate signed loopback UDP 14551 link. Each console invocation creates a private log directory. The GCS displays telemetry and its security evidence.

### Provision a new signed lab once

For a new handover runtime, use [the Phase 3 provisioning steps](PHASE3_SITL.md#2-prepare-a-separate-lab-and-provision-the-simulator) with `~/.local/state/sentinel-uav/handover-signed` in place of `phase3-demo`. After the verified provisioning heartbeat, stop the provisioning simulator. From the application checkout, run the account and HTTPS setup once, then use the same launcher above.

```bash
state="$HOME/.local/state/sentinel-uav/handover-signed"
uv run --locked python -m sentinel_uav.identity --runtime-dir "$state" --username admin
uv run --locked python -m sentinel_uav.backend init-https --runtime-dir "$state"
```

## Trust the local browser CA

Record the SHA-256 file digest printed by `init-https`. Compare it with the digest of the public certificate file before using it.

```bash
state="$HOME/.local/state/sentinel-uav/handover-signed"
sha256sum "$state/browser-pki/ca.pem"
curl --fail --cacert "$state/browser-pki/ca.pem" https://127.0.0.1:8443/
```

```powershell
Get-FileHash -Algorithm SHA256 "$state/browser-pki/ca.pem"
curl.exe --fail --cacert "$state/browser-pki/ca.pem" https://127.0.0.1:8443/
```

Expect the sign-in page over certificate-verified HTTPS. For the browser, use an approved local trust setup for the verified public `browser-pki/ca.pem` only. Use a dedicated demo browser profile where supported and remove the lab CA trust afterward. For a Windows browser accessing the WSL2 lab, use the same loopback URL and transfer only the verified public browser CA if needed. The intake uses a separate CA under `pki`.

## Accounts and device credentials

The first administrator chooses a local password at the bootstrap prompt. In the GCS, open Administration, then use Users to create an operator or viewer with a distinct password and the Assign user form under UAV registry to grant access to the demo UAV. Unassigned UAV records are denied for both roles. Viewers have read access to assigned telemetry, history and mission records. Operators additionally handle assigned security events, incidents and eligible mission records. Administrators manage lab records, accounts, and exports. [Full permission matrix](ARCHITECTURE.md#browser-and-authorization)

The secure initialization command generates the lab mTLS certificates, gateway enrollment and signed-profile key material locally. Keep that material, database files, and all account credentials private. Record only public CA hashes and sanitized evidence in handover materials.

## Walkthrough and shutdown

1. Open [the GCS](https://127.0.0.1:8443/) and sign in. Select the demo UAV and check Overview. The signed profile should show Connected, Fresh, ArduPilot SITL, Verified MAVLink signature, and Accepted via TLS 1.3 mTLS. The altitude and battery chart follows the last 60 seconds. To review a flight, select a recent run and choose **Last 60 seconds**, **Last 5 minutes**, **Last 15 minutes**, or **Full Run**. These views end at the selected run's latest recorded observation. Zoom and pan to load other time spans. **Follow Live** returns to the current run and resumes scrolling. The synthetic profile shows synthetic provenance.
2. History follows the latest run when the Run ID is blank. Choose a recorded run or filter to a message type to inspect its measurements. **Pause Live** freezes the table and graph. A time preset, zoom, or pan can hold the chart while the table continues updating. **Follow Live** resumes one-second updates and keeps an explicitly selected run in scope. The chart covers the selected time range across table pages.
   As administrator, use CSV to export matching observations. For a complete export of a closed run that exceeds 1,000 rows, use the authorized `/api/uavs/{uav_id}/telemetry/export` endpoint with the run ID, `limit=1000`, and offsets `0, 1000, 2000, …` until the last page. Each page contains the original observations and provenance fields. Chart downsampling affects only the display. Assigned viewers can read history. Export requires administrator access.
3. With the simulator disarmed, use the gateway window in tmux if demonstrating service interruption. Expect Disconnected and then Stale as the observation age crosses the freshness threshold. A subsequent launch opens a new run. The [validation record](validation/PHASE_9_VALIDATION.md#live-signed-browser-demonstration) shows the observed transitions.
4. Use the [Phase 9 security incident screenshot](validation/evidence/phase-9/04-security-incident.png) to explain the recorded rejection and incident workflow. The [validation record](validation/PHASE_9_VALIDATION.md) includes the available evidence for all six screenshots.
5. Land and confirm Disarmed if you flew the simulator. Sign out, detach from the console, and run the shutdown and status commands from the same checkout. Status should report all four ports free.

```bash
bash scripts/signed-sitl.sh stop
bash scripts/signed-sitl.sh status
```
