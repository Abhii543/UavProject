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

Sign out, then press Ctrl+C in the gateway terminal and the backend terminal, in that order. For SITL, press Ctrl+C in the simulator terminal last. Keep runtime state in the private local directory.

## Quick start for signed SITL on Ubuntu WSL2

From the repository root, use the existing signed lab or follow the [one-time provisioning instructions](docs/DEMO.md#provision-a-new-signed-lab-once). Build the patched simulator once.

```bash
bash scripts/signed-sitl.sh build
```

Run these commands from the repository root in four separate WSL terminals. Wait for the backend to report startup before starting the gateway.

```bash
bash scripts/signed-sitl.sh backend
bash scripts/signed-sitl.sh gateway
bash scripts/signed-sitl.sh simulator
bash scripts/signed-sitl.sh console
```

Open the [local dashboard](https://127.0.0.1:8443/) after completing the [browser CA setup](docs/DEMO.md#trust-the-local-browser-ca). The receive-only dashboard polls once per second and plots altitude and battery over the last 60 seconds of recorded observations. MAVProxy provides the separate signed console.

## Latest measured validation

The 27 November 2026 Ubuntu WSL2 run sustained 15 minutes 4.5 seconds of signed telemetry. It committed 6,155 verified observations with zero signing rejections and a longest heartbeat gap of 2.22 seconds. Playwright observed a 10 m takeoff, over 75 seconds of hover, a climb to 15.01 m, roughly 21 m of movement, and landing and disarm. Both charts and the telemetry cards updated without a page refresh. The regression suite reported 105 passed and three opt-in tests skipped.

## Accounts and local state

Bootstrap the first administrator with the prompted command above. The administrator can create operators and viewers and assign UAVs in the GCS. Operators can work with assigned UAV records and incidents. Viewers can read assigned telemetry and history. See the [permission matrix](docs/ARCHITECTURE.md#browser-and-authorization) and [credential instructions](docs/DEMO.md#accounts-and-device-credentials).

Keep SQLite, backups, signing material, certificates and private keys, credentials, and sensitive logs outside the checkout and OneDrive. The default runtime roots are `%LOCALAPPDATA%\SentinelUav` and `~/.local/state/sentinel-uav`. The demo commands use dedicated subdirectories.

[Architecture](docs/ARCHITECTURE.md) · [Phase 2 validation](docs/validation/PHASE_2_VALIDATION.md) · [Phase 3 validation](docs/validation/PHASE_3_VALIDATION.md) · [Phase 9 screenshots](docs/validation/PHASE_9_VALIDATION.md#live-signed-browser-demonstration)


## Third-party attribution

The bundled Plotly.js distribution retains its [MIT license](src/sentinel_uav/static/PLOTLY-LICENSE.txt). The SITL signing-clock patch targets code maintained by the ArduPilot contributors. ArduPilot is distributed under GPL-3.0-or-later. [ArduPilot license and source](https://github.com/ArduPilot/ardupilot)
