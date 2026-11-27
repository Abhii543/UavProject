# Local demonstration

Start from the [README installation steps](../README.md#prerequisites-and-installation). The [Windows quick start](../README.md#quick-start-on-windows) provides the shortest demonstration and uses synthetic observations. Use signed SITL for the live verification walkthrough.

## Signed SITL on Ubuntu WSL2

In Ubuntu WSL2, open the updated application checkout. The launcher reuses `~/.local/state/sentinel-uav/handover-signed`, the pinned ArduPilot checkout, and its existing Python environment.

### Start an existing signed lab

From the application checkout, build the [SITL signing-clock patch](sitl-signing-clock.patch) once. The launcher checks the cached executable against its recorded checksum and requires a new build when the patch changes. The build restores the stock executable and source files.

```bash
bash scripts/signed-sitl.sh build
```

Run each command from the application checkout in its own Ubuntu terminal. Wait for the backend to report startup before starting the gateway.

```bash
bash scripts/signed-sitl.sh backend
bash scripts/signed-sitl.sh gateway
bash scripts/signed-sitl.sh simulator
bash scripts/signed-sitl.sh console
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

1. Open [the GCS](https://127.0.0.1:8443/) and sign in. Select the demo UAV and check Overview. The signed profile should show Connected, Fresh, ArduPilot SITL, Verified MAVLink signature, and Accepted via TLS 1.3 mTLS. The altitude and battery chart follows the last 60 seconds. Use **Follow live** after zooming or panning to resume the scrolling view. The synthetic profile shows synthetic provenance.
2. In History, choose a run and filter to `GLOBAL_POSITION_INT`. As administrator, use CSV to export matching observations. Sign in as the assigned viewer in a separate session. Assigned history should be visible and administrator routes should return HTTP 403.
3. Press Ctrl+C in the gateway terminal while the backend and simulator continue. Expect Disconnected and then Stale as the observation age crosses the freshness threshold on a poll. Repeat the gateway command and check for Connected, Fresh, and a new run.
4. Use the [Phase 9 security incident screenshot](validation/evidence/phase-9/04-security-incident.png) to explain the recorded rejection and incident workflow. The [validation record](validation/PHASE_9_VALIDATION.md) includes the available evidence for all six screenshots.
5. Land and confirm Disarmed if you flew the simulator. Sign out and press Ctrl+C in the MAVProxy, gateway, backend, and simulator terminals. In Ubuntu, the following commands should show no demo listeners and no matching simulator process.

```bash
ss -H -lntu '( sport = :8443 or sport = :9443 or sport = :14550 or sport = :14551 )'
pgrep -af '/arducopter-sentinel-[0-9a-f]{64} '
```
