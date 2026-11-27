# SENTINEL UAV

SENTINEL UAV is a local B.Tech cybersecurity prototype. Its receive-only Ground Control Station (GCS) displays simulated aircraft telemetry, communication evidence, history, and security events. The [demo guide](docs/DEMO.md) covers the signed ArduPilot SITL demonstration. The [project handover](docs/PROJECT_HANDOVER.md) brings together the design, results, and limitations.

## Prerequisites and installation

- Install Git, Python 3.11, and `uv`. The project uses a locked, project-scoped `.venv`. Initial dependency installation needs access to the package index.
- Use native Windows PowerShell for the commands below. On Linux, run the same application commands from the checkout and set `state="$HOME/.local/state/sentinel-uav/handover-synthetic"` in each terminal. For signed SITL, open the application checkout in Ubuntu WSL2 and use the ArduPilot build at `~/src/ardupilot` pinned to revision `6034266b5abffd36fb4b89f0bf61fb6db8aed85d` with its `~/venv-ardupilot`. Phase 9 used Ubuntu 24.04.4 LTS and Python 3.11.15.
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

Verify the browser CA against the digest from `init-https` and trust that public certificate through your approved local browser setup. Then sign in at [the local GCS](https://127.0.0.1:8443/). The backend serves the website and runs the mTLS intake in the same process. Expect synthetic provenance and stored observations after the gateway connects. For actual signed telemetry, use the [Ubuntu SITL startup commands](docs/DEMO.md#2-start-four-ordinary-ubuntu-terminals).

Sign out, then press Ctrl+C in the gateway terminal and the backend terminal, in that order. Keep runtime state in the private local directory.

## Signed SITL on Ubuntu WSL2

Use the [four-terminal demonstration](docs/DEMO.md) for setup, flight, browser checks, shutdown and restart.

## Telemetry charts and history

Overview and Telemetry History update once per second. Select a run and a time range from 60 seconds to Full Run, or zoom to load recorded observations. History updates the table independently of the chart and provides Pause Live and Follow Live. The battery axis stays at 0–100%. Administrators can export every original row using [complete CSV export](docs/DEMO.md#5-review-history-and-optionally-show-recovery).

## Latest measured validation

See the [release validation](docs/RELEASE_VALIDATION.md) for the live signed flight, browser results, outage recovery and regression checks.

## Accounts and local state

Bootstrap the first administrator with the prompted command above. The administrator can create operators and viewers and assign UAVs in the GCS. Operators can work with assigned UAV records and incidents. Viewers can read assigned telemetry and history. See the [permission matrix](docs/ARCHITECTURE.md#browser-and-authorization) and [credential instructions](docs/DEMO.md#1-prepare-the-lab).

Keep SQLite, backups, signing material, certificates and private keys, credentials, and sensitive logs outside the checkout and OneDrive. The default runtime roots are `%LOCALAPPDATA%\SentinelUav` and `~/.local/state/sentinel-uav`. The demo commands use dedicated subdirectories.

[Architecture](docs/ARCHITECTURE.md) · [Phase 2 validation](docs/validation/PHASE_2_VALIDATION.md) · [Phase 3 validation](docs/validation/PHASE_3_VALIDATION.md) · [Phase 9 screenshots](docs/validation/PHASE_9_VALIDATION.md#live-signed-browser-demonstration)


## Third-party attribution

The bundled Plotly.js distribution retains its [MIT license](src/sentinel_uav/static/PLOTLY-LICENSE.txt). The SITL signing-clock patch targets code maintained by the ArduPilot contributors. ArduPilot is distributed under GPL-3.0-or-later. [ArduPilot license and source](https://github.com/ArduPilot/ardupilot)
