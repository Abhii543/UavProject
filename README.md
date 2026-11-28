# SENTINEL UAV

SENTINEL UAV is a local B.Tech prototype for Zero-Trust UAV communications. The security dashboard brings together authenticated gateway status, deterministic rejection evidence, advisory anomaly scores, incidents and offline ML evaluation. The ground station remains receive-only. [Dataset audit](docs/MAJOR_DATASETS.md) · [Optional signed SITL demonstration](docs/DEMO.md)

## Install and run on Ubuntu or WSL2

Clone the repository or extract its ZIP and open a terminal in the project folder. First-time setup needs internet access to GitHub, Astral's release service, and PyPI. Ubuntu 24.04 LTS is the tested WSL distribution. Windows users can install it from an administrator PowerShell using `wsl --install -d Ubuntu-24.04` if WSL2 is required by their workflow.

```bash
git clone https://github.com/Abhii543/UavProject.git
cd UavProject
```

For cybersecurity mode, setup installs the locked Python 3.11 application and ML dependencies, provisions the private lab, and prompts for the initial `admin` password twice. The gateway runs the existing, labeled synthetic cybersecurity demonstration.

```bash
bash scripts/setup.sh
bash scripts/start.sh
```

For signed ArduCopter flight simulation, use Ubuntu or Ubuntu WSL2. In WSL, clone under your Ubuntu home directory for faster builds. Setup fetches and builds the pinned simulator, installs MAVProxy in its own environment, and commissions the signing key over a private Unix socket. It asks before installing Ubuntu system packages. Allow time and disk space for the initial build and its Git submodules.

```bash
bash scripts/setup.sh sitl
bash scripts/start.sh sitl
bash scripts/stop.sh
```

The modes use the same local listeners. Stop the active mode before starting the other. Startup reports when browser HTTPS and the first authenticated heartbeat are ready. Signed mode requires a fresh verified MAVLink heartbeat committed through the mTLS intake.

Run `stop.sh` after the flight and after choosing **Exit**, or from a second terminal. Signed startup opens **SENTINEL UAV — FLIGHT OPERATIONS** in a new terminal when supported and in the current terminal when it is interactive. To reopen the menu later, run the following command.

```bash
bash scripts/console.sh tui
```

Use ↑ and ↓ to select an operation, Enter to confirm, and Esc to go back. Wait for GPS and EKF initialization, then select **Arm** and **Takeoff**. Enter altitude in metres above home. **Move** asks for a compass direction and a distance in metres. The menu shows the command and ArduCopter's acknowledgement or confirmed mode. Watch progress, altitude, battery, and signed communication on the website. Land and confirm the simulator is on the ground before using **Disarm**.

Choose **Exit** to close the menu. To use the full MAVProxy prompt, close the menu and run the following command in Ubuntu. The menu and raw console share one signed connection. [Manual flight and foreground service guide](docs/DEMO.md)

```bash
bash scripts/console.sh
```

```bash
bash scripts/status.sh
bash scripts/stop.sh
bash scripts/restart.sh
bash scripts/doctor.sh
bash scripts/doctor.sh sitl
```

`restart.sh` reopens the most recently launched mode. Use `restart.sh sitl` to explicitly select signed mode. Status prints the private log locations. Set `SENTINEL_NO_TERMINALS=1` to suppress automatic terminal opening. Stop closes the managed console and services and preserves the runtime. To use different loopback TCP ports, set `SENTINEL_HTTPS_PORT` and `SENTINEL_INTAKE_PORT` before starting and use the URL printed by the launcher.

## Run cybersecurity mode on native Windows

Use PowerShell 5.1 or later from the project folder. If a downloaded ZIP marked scripts as internet files, review the scripts and unblock the ZIP before extracting again. Follow your administrator's execution policy on managed computers. Native Windows supports cybersecurity mode. Run signed SITL and MAVProxy in Ubuntu WSL2.

```powershell
.\scripts\setup.ps1
.\scripts\start.ps1
.\scripts\status.ps1
.\scripts\stop.ps1
.\scripts\restart.ps1
.\scripts\doctor.ps1
```

## Open the GCS

Setup creates a browser-only CA, a loopback HTTPS certificate, and a signed revocation list. It prints the public files and SHA-256 hashes. Verify those files and approve their import through your browser or current Windows user's certificate store. Then open the GCS and sign in with the account created during setup. [GCS](https://127.0.0.1:8443/) · [Browser trust and CRL instructions](docs/BROWSER_HTTPS.md#trust-a-portable-runtime)

**Intrusion detection** shows advisory scores and deterministic security evidence. A window covers 30 seconds and allows up to 31 additional seconds for late arrivals. **ML analytics** shows locally available model evaluations and replay. **Telemetry** and **History** show the original receive-only charts and CSV export.

## Models and optional research replay

Setup trains the bundled synthetic Isolation Forest baseline once and reuses compatible artifacts on later runs. It preserves incompatible existing files and tells you how to select a new directory. An existing `major-models` directory with a synthetic manifest is selected when the portable model directory has not been created. Configure an alternate trusted directory with `SENTINEL_MODELS_DIR` before setup and startup. Model serialization requires trusted locally produced files.

UAVIDS-2025 replay uses the locally trained Random Forest and needs an audited local CSV, which is obtained separately. The anomaly model for signed SITL requires matching signed training data and a compatible artifact. The synthetic model covers the cybersecurity profile. [Dataset provenance and access](docs/MAJOR_DATASETS.md)

### Enable live ML scoring for signed SITL

Use completed, known-normal ArduCopter runs from **Telemetry history**. Choose separate runs for fitting, calibration, and evaluation. The trainer uses verified signed receipts and stores the model in your private model directory.

```bash
read -r -p 'Fit run IDs, separated by spaces: ' -a fit
read -r -p 'Calibration run IDs, separated by spaces: ' -a calibration
read -r -p 'Evaluation run IDs, separated by spaces: ' -a holdout
.venv-sentinel-linux/bin/python scripts/train_signed_ids.py \
  --source-runtime "$HOME/.local/state/sentinel-uav/portable-sitl" \
  --output "$HOME/.local/state/sentinel-uav/portable-models" \
  --fit-run "${fit[@]}" --calibration-run "${calibration[@]}" --holdout-run "${holdout[@]}"
```

After landing and exiting the flight menu, run `bash scripts/restart.sh sitl` to load the model. Allow about a minute of fresh signed telemetry for the first assessment. [Local signed-model evidence](docs/validation/PORTABLE_DEPLOYMENT.md#local-signed-model-follow-up)

### Enable recorded dataset replay

To add dataset replay after setup, run the existing benchmark once with your CSV. Its outputs will appear in **ML analytics**. The following examples use the default portable model directory.

```bash
read -r -p 'Path to UAVIDS-2025.csv: ' dataset
.venv-sentinel-linux/bin/python -m sentinel_uav.ml.benchmark --dataset "$dataset" \
  --output "$HOME/.local/state/sentinel-uav/portable-models"
```

```powershell
$dataset = Read-Host 'Path to UAVIDS-2025.csv'
.\.venv-sentinel-windows\Scripts\python.exe -m sentinel_uav.ml.benchmark --dataset "$dataset" `
  --output (Join-Path $env:LOCALAPPDATA 'SentinelUav\portable-models')
```

## Local state and existing installations

The separate project environments are `.venv-sentinel-linux` and `.venv-sentinel-windows`. Bootstrapped tools are under `.sentinel-tools`. The private state root is `~/.local/state/sentinel-uav` in Ubuntu or `%LOCALAPPDATA%\SentinelUav` in Windows. The managed labs use `portable-cyber` and `portable-sitl` subdirectories, each with its own account and credentials.

Set `SENTINEL_STATE_HOME` to use an alternate absolute private state root. Set `SENTINEL_RUNTIME_DIR` to reuse a compatible lab for the selected mode. Within WSL, keep the runtime on the Linux filesystem. In a new shell, set the same state-root override before operating that lab. A managed restart uses the previous run's paths unless you override them.

New signed installations use `${XDG_DATA_HOME:-$HOME/.local/share}/sentinel-uav/sitl-toolchain`. For an existing pinned build, you can set `SENTINEL_ARDUPILOT_DIR`, `SENTINEL_ARDUPILOT_PYTHON`, and `SENTINEL_SITL_CACHE` to its checkout, MAVProxy interpreter, and checksum-verified signed cache. Set them before setup and start. Existing signing state, registrations, passwords, and model artifacts are reused. [Upstream Ubuntu build requirements](https://ardupilot.org/dev/docs/building-setup-linux.html)

## Telemetry charts and history

Telemetry and History support selecting a run and time range, loading more data by zooming, and following live data. Administrators can export every original row using [complete CSV export](docs/DEMO.md#5-review-history-and-optionally-show-recovery).

## Latest measured validation

The [portable deployment validation](docs/validation/PORTABLE_DEPLOYMENT.md) records the signed flight, Windows restart, and remaining installation coverage. The [problem statement alignment audit](docs/validation/PROBLEM_STATEMENT_ALIGNMENT.md) and [major validation](docs/validation/MAJOR_VALIDATION.md) preserve the model and research results. The [minor release validation](docs/RELEASE_VALIDATION.md) records the earlier signed flight and recovery.

## Accounts and local state

The administrator can create operators and viewers and assign UAVs in the GCS. Operators can work with assigned UAV records and incidents. Viewers can read assigned telemetry and history. [Permission matrix](docs/ARCHITECTURE.md#browser-and-authorization)

Keep SQLite, backups, signing material, certificates and private keys, credentials, and sensitive logs outside the checkout and OneDrive. The default runtime roots are `%LOCALAPPDATA%\SentinelUav` and `~/.local/state/sentinel-uav`. The demo commands use dedicated subdirectories.

[Architecture](docs/ARCHITECTURE.md) · [Phase 2 validation](docs/validation/PHASE_2_VALIDATION.md) · [Phase 3 validation](docs/validation/PHASE_3_VALIDATION.md) · [Phase 9 screenshots](docs/validation/PHASE_9_VALIDATION.md#live-signed-browser-demonstration)


## Third-party attribution

The bundled Plotly.js distribution retains its [MIT license](src/sentinel_uav/static/PLOTLY-LICENSE.txt). The SITL signing-clock patch targets code maintained by the ArduPilot contributors. ArduPilot is distributed under GPL-3.0-or-later. [ArduPilot license and source](https://github.com/ArduPilot/ardupilot)
