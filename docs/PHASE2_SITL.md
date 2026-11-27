# Phase 2 live SITL runbook

These steps reproduce the Phase 2 experiment with the pinned simulator. The completed operator run and test outcomes are available in the [Phase 2 validation record](validation/PHASE_2_VALIDATION.md).

## 1. Match the source revision and Python environments

Use the public checkout at `~/src/sentinel-uav` on the Ubuntu WSL2 filesystem. The [validation record](validation/PHASE_2_VALIDATION.md) identifies the historical tested revision. Record the revision of your checkout when repeating the procedure. Deactivate any ArduPilot or Conda environment in this terminal before running the application commands.

```bash
cd "$HOME/src/sentinel-uav" || exit 1
cat /etc/os-release
git rev-parse HEAD
command -v uv
uv --version
uv python find --system 3.11.15
```

If Ubuntu has no `uv`, use the official user-scoped installation instructions before continuing. If the preferred interpreter is unavailable, `uv python install --no-config --no-bin 3.11.15` installs a separate managed interpreter while leaving Ubuntu's Python and ArduPilot environment in place. If the exact patch version is unavailable, use `uv python find --system 3.11` to select an existing compatible interpreter and record the patch version used. [uv installation](https://docs.astral.sh/uv/getting-started/installation/) · [uv Python install guide](https://docs.astral.sh/uv/guides/install-python/)

```bash
uv sync --locked --python 3.11.15
uv run --locked python --version
uv run --locked pytest -m 'foundation or simulator'
```

If using another 3.11 patch version, pass `--python 3.11` in the sync command. Keep the application checkout and its `.venv` on the Linux home filesystem.

## 2. Check the pinned simulator and prepare local state

Use two separate Ubuntu terminals with the already installed ArduPilot virtual environment active, one for ArduPilot and one for MAVProxy. Keep the SENTINEL terminal outside that environment.

```bash
cd "$HOME/src/ardupilot" || exit 1
test "$(git rev-parse HEAD)" = 6034266b5abffd36fb4b89f0bf61fb6db8aed85d || exit 1
git rev-parse HEAD
test -x build/sitl/bin/arducopter || exit 1
printf 'ArduPilot environment: %s\n' "${VIRTUAL_ENV:-unset}"
command -v mavproxy.py
python Tools/autotest/sim_vehicle.py --help
build/sitl/bin/arducopter --help
mavproxy.py --help
```

Confirm that the local help supports the following launch options, including the Unix socket form of `--rc-in-port`. A missing option, dependency, or compatible binary is a blocker to record. Preserve the installed build. [ArduPilot launcher source](https://raw.githubusercontent.com/ArduPilot/ardupilot/master/Tools/autotest/sim_vehicle.py) · [SITL executable options](https://raw.githubusercontent.com/ArduPilot/ardupilot/master/libraries/AP_HAL_SITL/SITL_cmdline.cpp)

```bash
state="$HOME/.local/state/sentinel-uav/phase2-demo"
realpath -m "$state"
install -d -m 700 "$state/sitl" "$state/mavproxy"
```

The resolved state path should be on the Linux home filesystem outside both source checkouts. Keep simulator state, logs, and the demo database under this directory.

## 3. Start the simulator, scenario console, and collector

In the **ArduPilot terminal**, create a fresh private simulator working directory. Set the rate prefix for the second MAVLink channel. Use `MAV2` on ArduPilot 4.7 and later and `SR1` on earlier builds, after confirming the parameter family in the pinned checkout. Record a blocker if the pinned build cannot support the local feed. These parameters apply to the dedicated SITL run only. [ArduPilot stream rates and parameter names](https://ardupilot.org/dev/docs/mavlink-requesting-data.html)

```bash
cd "$HOME/src/ardupilot" || exit 1
state="$HOME/.local/state/sentinel-uav/phase2-demo"
sitl_run="$(mktemp -d "$state/sitl/run.XXXXXX")"
stream_prefix=MAV2   # Use SR1 only if the pinned build uses the older naming.
printf 'SERIAL0_PROTOCOL 2\nSERIAL1_PROTOCOL 2\n%s_POSITION 2\n%s_EXT_STAT 2\n%s_EXTRA3 2\n' \
  "$stream_prefix" "$stream_prefix" "$stream_prefix" > "$sitl_run/sentinel-telemetry.parm"
env -u SITL_RITW_TERMINAL -u TMUX -u DISPLAY -u STY -u ZELLIJ TMPDIR="$sitl_run" \
  python Tools/autotest/sim_vehicle.py -v ArduCopter \
  --no-rebuild --no-mavproxy --no-wsl2-network --use-dir "$sitl_run" \
  --add-param-file "$sitl_run/sentinel-telemetry.parm" \
  -A '--serial0=udpclient:127.0.0.1:14551 --serial1=udpclient:127.0.0.1:14550 --serial2=none --rc-in-port=uds:rcin.sock'
```

In the **MAVProxy terminal**, connect the local scenario console. The collector gets its feed directly from the second SITL channel. Leave MAVProxy's generic UDP output disabled because a loopback destination can still leave its local socket bound to a wildcard. [MAVProxy startup options](https://ardupilot.org/mavproxy/docs/getting_started/starting.html) · [Pymavlink UDP implementation](https://github.com/ArduPilot/pymavlink/blob/master/mavutil.py)

```bash
state="$HOME/.local/state/sentinel-uav/phase2-demo"
cd "$state/mavproxy" || exit 1
mavproxy.py --master=udpin:127.0.0.1:14551 \
  --state-basedir "$state/mavproxy" --logfile "mav-$(date -u +%Y%m%dT%H%M%SZ).tlog" \
  --streamrate=2
```

In the **SENTINEL terminal**, start collection after MAVProxy sees the simulator.

```bash
cd "$HOME/src/sentinel-uav"
state="$HOME/.local/state/sentinel-uav/phase2-demo"
uv run --locked python -m sentinel_uav.telemetry collect \
  --source sitl --uav-id sitl-copter --system-id 1 --component-id 1 \
  --port 14550 --runtime-dir "$state"
```

In a fourth Ubuntu terminal, capture actual bindings and peers.

```bash
ss -ltnup
ss -uanp
ss -lxnp
```

Check the ArduPilot, MAVProxy, and SENTINEL sockets by process. The telemetry listener on UDP 14550 and MAVProxy input on UDP 14551 should be loopback, and the simulator RC input should use a local Unix socket. Stop the demo and record a blocker if an application or simulator input listens on a wildcard or non-local address. A rebuild, reinstall, firewall change, or exposure beyond loopback requires separate approval.

## 4. Observe real telemetry, link recovery, and history

1. Record the collector run UUID and at least three matching ArduCopter heartbeats. Check that the status becomes `active`, source provenance is `sitl`, and `accepted_messages.HEARTBEAT` reaches 3 or more. Each field under `telemetry` has a value, UTC receive time, and freshness status.
2. Use the authorized local SITL MAVProxy console for hover, movement, and landing. Observe changes in altitude and either position or ground speed. Record mode and armed state. Record battery fields only when SITL reports them. [ArduPilot Copter SITL tutorial](https://ardupilot.org/dev/docs/copter-sitl-mavproxy-tutorial.html)
3. After landing, keep the collector running and stop the local SITL instance in its own terminal. Confirm its process-owned sockets have closed and observe `timed_out` after the default five seconds without a matching heartbeat. Restart the same compiled simulator with the same launch arguments and `sitl_run` directory. Observe `active` recovery and record the timestamps of refreshed measurements.
4. Stop the collector with Ctrl+C and record the clean stop. Retrieve the original run from a new application process using the UUID captured in step 1.

```bash
cd "$HOME/src/sentinel-uav"
state="$HOME/.local/state/sentinel-uav/phase2-demo"
read -r -p 'Recorded SITL run UUID: ' run_id
uv run --locked python -m sentinel_uav.telemetry history \
  --runtime-dir "$state" --run-id "$run_id" --limit 20
```

Check that the returned run, observations, and transitions correspond to the original collection. History lists newer rows first. If the first heartbeat is absent for the default 15 seconds, the collector records `initial_timeout`, closes the run, and exits with code 2.

## 5. Verify Windows loopback TCP and run the live test

In an Ubuntu terminal, start a temporary loopback-only HTTP probe serving one known marker.

```bash
probe_dir="$(mktemp -d)"
printf 'sentinel-wsl-loopback\n' > "$probe_dir/index.html"
python3 -m http.server 8765 --bind 127.0.0.1 --directory "$probe_dir"
```

From Windows PowerShell, check the response. Stop the Ubuntu probe with Ctrl+C after the check. This tests the future browser route. The MAVLink UDP feed remains entirely within WSL2. [Microsoft WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking)

```powershell
curl.exe --fail http://127.0.0.1:8765/
```

Expect `sentinel-wsl-loopback`. If the response is missing, record the exact failure without changing the host networking mode.

With the collector stopped and SITL plus MAVProxy still running, execute the live test from the Linux application checkout. The test owns UDP port 14550 and uses temporary database state.

```bash
cd "$HOME/src/sentinel-uav"
uv run --locked pytest -m sitl --run-sitl --sitl-port 14550
```

Capture the test result and then stop MAVProxy and ArduPilot with Ctrl+C in their respective terminals. Recheck the socket listing for any sockets still owned by these demonstration processes.

## Acceptance record

Add the application and simulator Git hashes, Ubuntu and Python versions, observed bindings, Windows probe response, live Pytest result, run UUID and historical data, and loss and recovery observations to your local experiment notes. Record any missing evidence or blocker explicitly. The offline synthetic suite verifies application behavior. Live acceptance requires the pinned simulator and actual observations.
