# SENTINEL UAV signed demonstration

Use this procedure in Ubuntu WSL2. The GCS is receive-only. All flight commands operate on the local ArduCopter simulator in MAVProxy.

## 1. Prepare the lab

Open the experimental checkout in Ubuntu. If you use the Windows checkout under /mnt/c, give Ubuntu its own virtual environment so the two operating systems keep their existing Python installations.

```bash
export PATH="$HOME/.local/bin:$PATH"
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/sentinel-uav/venv-opencode"
uv sync --locked --python 3.11.15
```

The default lab is ~/.local/state/sentinel-uav/handover-signed. Use the same lab in all four terminals. Existing enrolled credentials, simulator signing state and runs are reused. To select a separate enrolled lab, export SENTINEL_RUNTIME_DIR to its absolute Ubuntu path in each terminal.

If a lab has never been provisioned, follow the [private signing setup](PHASE3_SITL.md#2-prepare-a-separate-lab-and-provision-the-simulator). Set the runtime path consistently during provisioning. After the setup command verifies the signed heartbeat, stop the provisioning simulator. From the application checkout, create the local account and browser certificate once.

```bash
state="${SENTINEL_RUNTIME_DIR:-$HOME/.local/state/sentinel-uav/handover-signed}"
uv run --locked python -m sentinel_uav.identity --runtime-dir "$state" --username admin
uv run --locked python -m sentinel_uav.backend init-https --runtime-dir "$state"
```

Keep account credentials, key files and the private runtime outside the checkout and OneDrive.

Verify the existing patched simulator and make sure the ports are free.

```bash
bash scripts/signed-sitl.sh build
bash scripts/signed-sitl.sh start
```

The **build** command reuses a cached, checksum-verified executable for the pinned ArduPilot revision when available. A cache miss builds from that revision and restores the stock executable and source files afterward. The **start** command checks the lab, executable and ports and prints the four terminal commands.

## 2. Start four ordinary Ubuntu terminals

Run each command from the same checkout. Set UV_PROJECT_ENVIRONMENT in terminals 1 and 2 if using the shared Windows checkout. Let each service reach its readiness point before starting the next.

| Terminal | Command | Readiness |
| --- | --- | --- |
| 1 Backend | `bash scripts/signed-sitl.sh backend` | HTTPS on 127.0.0.1:8443 and mTLS intake on 127.0.0.1:9443 |
| 2 Gateway | `bash scripts/signed-sitl.sh gateway` | The receive-only gateway prints its startup message and binds UDP 14550 |
| 3 Simulator | `bash scripts/signed-sitl.sh simulator` | The launcher identifies the private ArduCopter.log |
| 4 Console | `bash scripts/signed-sitl.sh console` | MAVProxy receives the simulated heartbeat on UDP 14551 and shows a prompt |

```bash
bash scripts/signed-sitl.sh status
```

Expect the signed executable checksum to read OK and the four project listeners to belong to this stack. The simulator logs and MAVProxy telemetry logs are under the private lab runtime.

## 3. Open and verify the GCS

Follow the [one-time Windows HTTPS setup](BROWSER_HTTPS.md) to verify the public browser CA, install its signed revocation list, and check both subject alternative names. The same guide covers troubleshooting and renewal. The browser CA and CRL persist across restarts.

Open [the GCS](https://127.0.0.1:8443/) and sign in. On Overview, confirm **Connected**, **Fresh**, **ArduPilot SITL**, **Verified MAVLink signature**, and **Accepted via TLS 1.3 mTLS**. The chart and observation timestamp update automatically. A fresh simulator should start around 100% and 12.6 V.

### Demonstrate secure communication

Open **Secure Communication** as an administrator or an operator assigned to the UAV. The page shows an active secure run when one is available and the latest recorded secure run otherwise. For signed ArduCopter SITL, confirm **TLS 1.3** is active, **mutual TLS** is verified, and the MAVLink signature count advances. For a synthetic gateway, confirm **Synthetic observations (unsigned)**, **Not applicable** for MAVLink signing, and zero verified signatures. The same synthetic session can still provide TLS, certificate, gateway-envelope, and sample-validation evidence.

The totals cover retained receipts and rejections attributed to the displayed run. A retransmission that receives a duplicate acknowledgement adds neither a receipt nor a rejection. Rejections can affect several indicators. Times use UTC. A TLS or mTLS badge describes the current session, while verification timestamps on other checks can describe retained observations. Position becomes stale after 15 seconds, based on the backend clock and the latest committed position with coordinates. An exact timestamp comparison between a gateway observation and a backend event can be affected by clock skew.

Administrators can inspect system-wide handshake failures and use **Security Validation Lab**. Run the four checks and confirm each expected reason appears. They are `tls_handshake_failed`, `signature_required`, `signing_replay`, and `stale_record`. The replay check commits its first record and rejects the repeated signing timestamp in a new envelope. The other checks commit zero records. Each check uses a fresh temporary database, credentials, fixtures, and an ephemeral loopback listener. Results are displayed for the current page visit. The active UAV's history and counters receive no lab records.

If the battery is unexpected, run `param show BATT_*` and `param show SIM_BATT*` in MAVProxy. Compare with the [signed demo battery defaults](../src/sentinel_uav/secure/sitl-battery.parm). ArduPilot gives parameters saved in EEPROM priority over default files. If the existing lab has battery overrides, use a separately provisioned demo runtime with the checked-in defaults. Keep the existing EEPROM and history.

## 4. Fly the local demonstration

Wait for GPS and home to initialize. The console should report that the EKF is using GPS before arming. At the MAVProxy prompt enter these commands one at a time. Check that the GCS shows **GUIDED** and **Armed** before issuing takeoff.

```text
mode guided
arm throttle
takeoff 10
```

Confirm altitude settles near 10 m. Hold for about 20 seconds, then use the following reposition command if the simulator started at the default location near -35.36326 / 149.16524. It climbs to 15 m and moves about 20 m north.

```text
guided -35.3630820 149.1652376 15
```

Watch the altitude, coordinates and battery graph advance. When finished, enter `mode land`. Wait for **Disarmed** and altitude close to zero. If a battery warning appears during the demo, land and review the readings. The dashboard reports current percentage and voltage warnings. MAVProxy reports the flight controller's actual failsafe action. A low-voltage failsafe can trigger with more than 20% remaining.

## 5. Review history and optionally show recovery

1. Open **Telemetry history**. With **Run ID** blank, the table follows the latest run. Select a run and try **Last 60 seconds**, **Last 5 minutes**, **Last 15 minutes**, and **Full Run**. Zoom or pan to inspect the plotted interval. **Pause Live** freezes updates. **Follow Live** resumes them. Test **HEARTBEAT**, **GLOBAL_POSITION_INT**, **SYS_STATUS** and **BATTERY_STATUS** in the message filter.
2. As administrator, use **Export CSV**. The complete selected run and message filter are exported, including provenance, even for runs exceeding 1,000 rows. An assigned viewer can read the history and receives HTTP 403 for export. On **Security**, inspect events, alerts and audit. On **Administration**, review local users, registry state and assignments. [Role permissions](ARCHITECTURE.md#browser-and-authorization)
3. With the simulator disarmed, press Ctrl+C in terminal 2. Overview shows **Disconnected** and then **Stale** as observations age. Restart the gateway with the same command. Fresh verified observations should return on a new run without reloading the page. The previous run remains in History.

## 6. Stop and restart

Confirm the simulator is disarmed. Sign out. Press **Ctrl+D at the MAVProxy prompt** in terminal 4, then **Ctrl+C** in terminals 3, 2 and 1, in that order. Verify shutdown from any terminal.

```bash
bash scripts/signed-sitl.sh stop
```

The command reports which ports or launchers remain active. Stop their owning terminals, then check again. When all four ports are free, repeat section 2 to restart. Old runs remain available in **Telemetry history**.

| Symptom | Check |
| --- | --- |
| A port is occupied | Use `bash scripts/signed-sitl.sh status` to identify the listener. Stop its owning terminal before retrying. |
| Signed executable checksum is missing | Run `bash scripts/signed-sitl.sh build` from the checkout, then check status. |
| Intake unavailable | Check terminal 1 for the server error and terminal 2 for the retry reason. The gateway retries when the backend returns. |
| Connected but data stale | Check terminal 3 and the simulator log. Confirm terminal 2 is the signed gateway and terminal 4 receives flight updates. Check Ubuntu UTC and the signed binary status if the gateway reports signing timestamps being rejected. |
| PreArm message | Read the reason in MAVProxy. Wait for home and GPS, or restart from a healthy simulated battery. Keep the arming checks enabled. |
