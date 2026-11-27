# Local demonstration

Start from the [README installation steps](../README.md#prerequisites-and-installation). The [Windows quick start](../README.md#quick-start-on-windows) provides the shortest demonstration and uses synthetic observations. Use signed SITL for the live verification walkthrough.

## Signed SITL on Ubuntu WSL2

Run the application commands from the delivery checkout in Ubuntu. Set the same absolute runtime path in every terminal. Use a fresh lab for first-time provisioning, or reuse an active, provisioned signed lab and go straight to service startup.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
state="$HOME/.local/state/sentinel-uav/handover-signed"
ap="$HOME/src/ardupilot"
test "$(git -C "$ap" rev-parse HEAD)" = 6034266b5abffd36fb4b89f0bf61fb6db8aed85d || exit 1
test -x "$ap/build/sitl/bin/arducopter" || exit 1
uv run --locked python -m sentinel_uav.secure admin init --runtime-dir "$state" --profile sitl-signed
```

Complete the private Unix socket launch and the `admin provision-sitl` command in [section 2 of the signed SITL runbook](PHASE3_SITL.md#2-prepare-a-separate-lab-and-provision-the-simulator), using the path above in place of `phase3-demo`. The helper must report a verified signed heartbeat. Stop the provisioning simulator with Ctrl+C and retain its state. The runbook includes the Phase 3 experiment checks.

For the stationary signed demo on WSL2, build the [SITL signing-clock patch](sitl-signing-clock.patch) once against the pinned ArduPilot revision. Simulated GPS time can lag host UTC. The patch advances the outgoing link's signing timestamp from host UTC before each heartbeat and preserves monotonicity.

```bash
(
  set -e
  cd "$HOME/src/ardupilot"
  test "$(git rev-parse HEAD)" = 6034266b5abffd36fb4b89f0bf61fb6db8aed85d
  patch="$HOME/src/sentinel-uav/docs/sitl-signing-clock.patch"
  source=libraries/GCS_MAVLink/GCS_Common.cpp
  binary=build/sitl/bin/arducopter
  test -z "$(git status --porcelain -- "$source")"
  git apply --check "$patch"
  cache="$HOME/.cache/sentinel-uav"
  mkdir -p "$cache"
  work=$(mktemp -d "$cache/sitl-build.XXXXXX")
  cp -p "$source" "$work/source"
  mv "$binary" "$work/stock"
  trap 'cp -p "$work/source" "$source"; mv -f "$work/stock" "$binary"' EXIT
  git apply "$patch"
  "$HOME/venv-ardupilot/bin/python" ./waf copter -j 3
  install -m 755 "$binary" "$work/patched"
  mv "$work/patched" "$cache/arducopter-sentinel"
)
```

In the simulator terminal, launch the patched build and keep it disarmed and stationary. If the signed gateway is already running on UDP 14550, leave it running.

```bash
cd "$HOME/src/ardupilot" || exit 1
state="$HOME/.local/state/sentinel-uav/handover-signed"
umask 077
env -u SITL_RITW_TERMINAL -u TMUX -u DISPLAY -u STY -u ZELLIJ TMPDIR="$state/sitl" \
  "$HOME/venv-ardupilot/bin/python" Tools/autotest/sim_vehicle.py -v ArduCopter \
  --no-rebuild --no-mavproxy --no-wsl2-network --use-dir "$state/sitl" \
  --vehicle-binary "$HOME/.cache/sentinel-uav/arducopter-sentinel" \
  --add-param-file "$state/sitl/phase3.parm" \
  -A '--serial0=udpclient:127.0.0.1:14551 --serial1=udpclient:127.0.0.1:14550 --serial2=none --rc-in-port=uds:rcin.sock'
```

In the backend terminal, run the first two `uv` commands once per lab. Wait for startup before launching the gateway. The integrated backend owns both HTTPS on TCP 8443 and mTLS intake on TCP 9443. Stop any standalone intake on that port before starting it.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
state="$HOME/.local/state/sentinel-uav/handover-signed"
uv run --locked python -m sentinel_uav.identity --runtime-dir "$state" --username admin
uv run --locked python -m sentinel_uav.backend init-https --runtime-dir "$state"
uv run --locked python -m sentinel_uav.backend serve --runtime-dir "$state"
```

In the gateway terminal, start the receive-only gateway on loopback UDP 14550.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
state="$HOME/.local/state/sentinel-uav/handover-signed"
uv run --locked python -m sentinel_uav.secure gateway --runtime-dir "$state" --profile sitl-signed
```

## Trust the local browser CA

Record the SHA-256 file digest printed by `init-https`. Compare it with the digest of the public certificate file before using it. These commands assume the same runtime variable as startup.

```bash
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

1. Open [the GCS](https://127.0.0.1:8443/) and sign in. Select the demo UAV and check Overview. The signed profile should show Connected, Fresh, ArduPilot SITL, Verified MAVLink signature, and Accepted via TLS 1.3 mTLS. Expect position and altitude traces as samples arrive. The synthetic profile shows synthetic provenance.
2. In History, choose a run and filter to `GLOBAL_POSITION_INT`. As administrator, use CSV to export matching observations. Sign in as the assigned viewer in a separate session. Assigned history should be visible and administrator routes should return HTTP 403.
3. Press Ctrl+C in the gateway terminal while the backend and simulator continue. Expect Disconnected and then Stale as the observation age crosses the freshness threshold on a poll. Repeat the gateway command and check for Connected, Fresh, and a new run.
4. Use the [Phase 9 security incident screenshot](validation/evidence/phase-9/04-security-incident.png) to explain the recorded rejection and incident workflow. The [validation record](validation/PHASE_9_VALIDATION.md) includes the available evidence for all six screenshots.
5. Sign out. Press Ctrl+C in the gateway terminal, then the backend terminal, then the simulator terminal if used. In Ubuntu, the following commands should show no demo listeners and no ArduCopter process.

```bash
ss -H -lntu '( sport = :8443 or sport = :9443 or sport = :14550 )'
pgrep -ax arducopter
```

For offline storage recovery, see the [storage architecture](ARCHITECTURE.md) and run `uv run --locked python -m sentinel_uav.storage --help` for the available commands.
