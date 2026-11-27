# SENTINEL UAV

SENTINEL UAV is a local B.Tech cybersecurity prototype. Its receive-only Ground Control Station (GCS) displays simulated aircraft telemetry, communication evidence, history, and security events. The [demo guide](docs/DEMO.md) covers both signed ArduPilot SITL and a synthetic fallback. The [project handover](docs/PROJECT_HANDOVER.md) brings together the design, results, and limitations.

## Prerequisites and installation

- Install Git, Python 3.11, and `uv`. The project uses a locked, project-scoped `.venv`. Initial dependency installation needs access to the package index.
- Use native Windows PowerShell for the commands below. On Linux, run the same application commands from the checkout and set `state="$HOME/.local/state/sentinel-uav/handover-synthetic"` in each terminal. For signed SITL, place the application checkout at `~/src/sentinel-uav` in Ubuntu WSL2 (or adjust that path in the runbooks) and use the ArduPilot build at `~/src/ardupilot` pinned to revision `6034266b5abffd36fb4b89f0bf61fb6db8aed85d` with its `~/venv-ardupilot`. Phase 9 used Ubuntu 24.04.4 LTS and Python 3.11.15.
- Open a terminal at the repository root. Use a browser that can trust the lab's public browser CA through an approved local setup.

```sh
uv --version
uv sync --locked
uv run --locked python --version
```

## Quick start on Windows

In PowerShell, from the repository root, provision a disposable synthetic lab once. Choose a fresh directory for a new lab. The administrator command prompts for a password.

```powershell
$state = Join-Path $env:LOCALAPPDATA 'SentinelUav\handover-synthetic'
uv run --locked python -m sentinel_uav.secure admin init --runtime-dir "$state" --profile synthetic
uv run --locked python -m sentinel_uav.identity --runtime-dir "$state" --username admin
uv run --locked python -m sentinel_uav.backend init-https --runtime-dir "$state"
uv run --locked python -m sentinel_uav.backend serve --runtime-dir "$state"
```

In a second PowerShell terminal at the repository root, start the secure gateway.

```powershell
$state = Join-Path $env:LOCALAPPDATA 'SentinelUav\handover-synthetic'
uv run --locked python -m sentinel_uav.secure gateway --runtime-dir "$state" --profile synthetic
```

Follow the [HTTPS trust instructions](docs/DEMO.md#trust-the-local-browser-ca), then sign in at [the local GCS](https://127.0.0.1:8443/). The backend serves the website and runs the mTLS intake in the same process. Expect synthetic provenance and stored observations after the gateway connects. For actual signed telemetry, use the [Ubuntu SITL startup commands](docs/DEMO.md#signed-sitl-on-ubuntu-wsl2).

Sign out, then press Ctrl+C in the gateway terminal and the backend terminal, in that order. Keep runtime state in the private local directory.

## Quick start for signed SITL on Ubuntu WSL2

From the repository root, use the existing signed lab or follow the [one-time provisioning instructions](docs/DEMO.md#provision-a-new-signed-lab-once). The launcher uses tmux and builds the patched simulator when needed.

```bash
bash scripts/signed-sitl.sh start
bash scripts/signed-sitl.sh status
tmux attach-session -t sentinel-signed
```

Open the [local dashboard](https://127.0.0.1:8443/) after completing the [browser CA setup](docs/DEMO.md#trust-the-local-browser-ca). The receive-only dashboard polls every second and plots a rolling 60-second window. MAVProxy provides the separate authenticated console.

To shut down, confirm Disarmed and detach with Ctrl+B, then D. From the repository root, run:

```bash
bash scripts/signed-sitl.sh stop
bash scripts/signed-sitl.sh status
```

## Telemetry charts and history

Overview and Telemetry History update once per second. Select a run and a time range from 60 seconds to Full Run, or zoom to load recorded observations. History updates the table independently of the chart and provides Pause Live and Follow Live. The battery axis stays at 0–100%. Administrators can export every original row using [CSV pagination](docs/DEMO.md#walkthrough-and-shutdown).

## Latest measured validation

The 27 November 2026 Ubuntu WSL2 run sustained 15 minutes 4.5 seconds of signed telemetry. It committed 6,155 verified observations with zero signing rejections and a longest heartbeat gap of 2.22 seconds. Playwright observed a 10 m takeoff, over 75 seconds of hover, a climb to 15.01 m, roughly 21 m of movement, and landing and disarm. Both charts and the telemetry cards updated without a page refresh. The regression suite reported 105 passed and three opt-in tests skipped.

The [final operational assessment](docs/validation/FINAL_ASSESSMENT.md) records the startup, live axis, gateway recovery, and shutdown checks.

## Accounts and local state

Bootstrap the first administrator with the prompted command above. The administrator can create operators and viewers and assign UAVs in the GCS. Operators can work with assigned UAV records and incidents. Viewers can read assigned telemetry and history. See the [permission matrix](docs/ARCHITECTURE.md#browser-and-authorization) and [credential instructions](docs/DEMO.md#accounts-and-device-credentials).

Keep SQLite, backups, signing material, certificates and private keys, credentials, and sensitive logs outside the checkout and OneDrive. The default runtime roots are `%LOCALAPPDATA%\SentinelUav` and `~/.local/state/sentinel-uav`. The demo commands use dedicated subdirectories.

[Architecture](docs/ARCHITECTURE.md) · [Phase 2 validation](docs/validation/PHASE_2_VALIDATION.md) · [Phase 3 validation](docs/validation/PHASE_3_VALIDATION.md) · [Phase 9 screenshots](docs/validation/PHASE_9_VALIDATION.md#live-signed-browser-demonstration)


## Third-party attribution

The bundled Plotly.js distribution retains its [MIT license](src/sentinel_uav/static/PLOTLY-LICENSE.txt). The SITL signing-clock patch targets code maintained by the ArduPilot contributors. ArduPilot is distributed under GPL-3.0-or-later. [ArduPilot license and source](https://github.com/ArduPilot/ardupilot)
