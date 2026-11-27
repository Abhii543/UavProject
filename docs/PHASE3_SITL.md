# Phase 3 live signed SITL runbook

Run this procedure in Ubuntu WSL2 from the public application checkout. It provisions a separate local lab, verifies original signed MAVLink 2 frames through TLS 1.3 mutual authentication, and records the timing and reliability evidence. The operator keeps the simulator disarmed and stationary for this experiment. See the [Phase 3 validation record](validation/PHASE_3_VALIDATION.md) for observed results and outstanding acceptance checks.

## 1. Prepare the application checkout

Use the public checkout at `~/src/sentinel-uav` on the Ubuntu WSL2 filesystem, outside the ArduPilot virtual environment. Record the revision before running the checks. The historical tested revision is listed in the validation record.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
git rev-parse HEAD
uv sync --locked --python 3.11.15 || exit 1
uv run --locked ruff check . || exit 1
uv run --locked mypy src || exit 1
uv run --locked pytest -m 'foundation or simulator or transport'
```

Keep the existing ArduPilot checkout and virtual environment. The signed test checks the pinned revision, the running ArduCopter executable, and loopback transport bindings.

## 2. Prepare a separate lab and provision the simulator

Stop any Phase 2 diagnostic collector or other Phase 3 gateway using UDP 14550. The receivers require exclusive ownership of that port. Stop any previous simulator or intake for this lab before provisioning. The initialization command creates the private state directories, certificates, signing key and parameter file. Use the dedicated WSL home path below to keep them outside Git and OneDrive.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
state="$HOME/.local/state/sentinel-uav/phase3-demo"
ap="$HOME/src/ardupilot"
test "$(git -C "$ap" rev-parse HEAD)" = 6034266b5abffd36fb4b89f0bf61fb6db8aed85d || exit 1
test -x "$ap/build/sitl/bin/arducopter" || exit 1
uv run --locked python -m sentinel_uav.secure admin init \
  --runtime-dir "$state" --uav-id sitl-copter --gateway-id sitl-gateway \
  --system-id 1 --component-id 1 --link-id 1
```

In a separate Ubuntu simulator terminal, launch the compiled simulator on a private Unix socket. Keep MAVProxy, telemetry logging and the normal telemetry channel disconnected during setup. The launcher flags reuse the pinned binary.

```bash
cd "$HOME/src/ardupilot" || exit 1
state="$HOME/.local/state/sentinel-uav/phase3-demo"
umask 077
env -u SITL_RITW_TERMINAL -u TMUX -u DISPLAY -u STY -u ZELLIJ TMPDIR="$state/sitl" \
  "$HOME/venv-ardupilot/bin/python" Tools/autotest/sim_vehicle.py -v ArduCopter \
  --no-rebuild --no-mavproxy --no-wsl2-network --use-dir "$state/sitl" \
  --add-param-file "$state/sitl/phase3.parm" \
  -A '--serial0=uds:phase3-provision.sock:wait --serial1=none --serial2=none --rc-in-port=uds:rcin.sock'
```

Back in the SENTINEL terminal, provision the disarmed simulator. Stop the provisioning instance with Ctrl+C only after the helper reports a verified signed heartbeat. Keep the state directory and its signing material private.

```bash
uv run --locked python -m sentinel_uav.secure admin provision-sitl --runtime-dir "$state"
```

If the helper fails, record the diagnostic and preserve the lab state. An unsigned development run cannot satisfy this gate.

## 3. Run one live experiment

Relaunch the simulator from its terminal with the same state directory. The channel beginning at UDP 14551 is reserved for the separate local scenario console. Leave that console disconnected for the stationary experiment.

```bash
cd "$HOME/src/ardupilot" || exit 1
state="$HOME/.local/state/sentinel-uav/phase3-demo"
umask 077
env -u SITL_RITW_TERMINAL -u TMUX -u DISPLAY -u STY -u ZELLIJ TMPDIR="$state/sitl" \
  "$HOME/venv-ardupilot/bin/python" Tools/autotest/sim_vehicle.py -v ArduCopter \
  --no-rebuild --no-mavproxy --no-wsl2-network --use-dir "$state/sitl" \
  --add-param-file "$state/sitl/phase3.parm" \
  -A '--serial0=udpclient:127.0.0.1:14551 --serial1=udpclient:127.0.0.1:14550 --serial2=none --rc-in-port=uds:rcin.sock'
```

Run the opt-in test from the SENTINEL terminal. It starts and stops its own gateway and intake listeners. The secure gateway must have UDP 14550 to itself, and the intake must have TCP 9443 to itself.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
state="$HOME/.local/state/sentinel-uav/phase3-demo"
uv run --locked pytest -c pyproject.toml -s tests/test_secure_sitl.py --run-signed-sitl \
  --secure-runtime-dir="$state" --sitl-port=14550 --signing-future-seconds=120
```

The test measures ten fresh admitted TLS 1.3 handshakes, allows ten seconds for warm-up, and observes the stationary feed for sixty seconds. It measures up to the first 100 successful storage acknowledgements during the observation window. The latency includes local transport and processing through the durable acknowledgement, with samples in milliseconds, a median and a nearest-rank 95th percentile. After a controlled backend restart, it measures from the first reconnect attempt to the first new committed acknowledgement. Backend restart operation time is recorded separately. Gateway event counts and persisted observation counts describe different parts of the pipeline. The result file retains individual timing samples for later analysis.

The test records the configured future signing timestamp ceiling and the offsets of the verified, committed frames. Each offset is the MAVLink signing time minus the gateway's recorded UTC receipt time. The report includes the minimum, median, 95th percentile and maximum in seconds. A positive offset describes a signing clock ahead of the gateway at receipt. The configured 120-second ceiling is a lab setting. Use the observed offsets to describe clock behavior during this run. Establishing a minimum necessary ceiling would require evidence beyond this accepted sample.

The test fails if it cannot confirm the pinned ArduPilot revision or the actual local simulator process, the expected loopback and Unix socket bindings, or committed signed telemetry containing at least three heartbeats and one position observation. It writes a private result file named `phase3-signed-sitl-<run-id>.json` under the lab directory. Use the reported sample sizes and distinguish these local lab measurements from performance on physical UAV networks.

When the test finishes, stop the stationary simulator with Ctrl+C. The live test owns its application sockets and closes them during teardown. Use `ss -ltnup` and `ss -lxnp` if you need to confirm that the simulator and lab listeners have exited.
