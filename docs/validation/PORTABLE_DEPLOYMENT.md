# Portable deployment validation

Validation used Windows and Ubuntu 24.04 on WSL2 on 28 November 2026. The test labs used isolated state, the locked application dependencies, and CPython 3.11.15. Native Windows used alternate loopback ports. The Ubuntu flight used an isolated loopback network and a private copy of the checksum-verified signed ArduCopter executable. The pinned upstream revision was `6034266b5abffd36fb4b89f0bf61fb6db8aed85d`.

## Install and service checks

| Check | Observed result |
|---|---|
| Clean dependency setup | Ubuntu downloaded and verified uv, downloaded managed Python, and installed the locked application and ML dependencies. Windows installed the locked dependencies in a fresh environment and verified the uv and managed Python downloads separately. |
| Private lab setup | Ubuntu created both mode runtimes and prompted for each initial administrator. One run trained the synthetic model and the other reused it. Setup produced the browser CA and signed CRL, and OpenSSL verified the list. |
| Cybersecurity lifecycle | Ubuntu verified the CA and CRL against the live HTTPS endpoint and passed start, status, restart, and stop. Native Windows passed start, restart, and stop with ML enabled. Its alternate loopback ports were free after shutdown. |
| Signed setup | The existing pinned stock simulator commissioned the new signing state and returned a verified heartbeat on the private setup link. |

## Consolidated live flight

The menu queued the built-in commands through the enrolled MAVProxy console. ArduCopter acknowledged Arm, Takeoff, Change altitude, and Move. A signed heartbeat confirmed armed state before takeoff. The authenticated telemetry API returned the real SITL source and verified heartbeat evidence after mTLS intake. The telemetry page referenced Plotly and the live chart feed included both altitude and battery samples.

| Stage | Actual dashboard observation |
|---|---|
| Takeoff to 5 m | 4.953 m above home and 12.234 V |
| Change altitude to 8 m | 8.009 m above home and 12.161 V |
| Move 10 m north | Position advanced more than 5 m north. Altitude was 7.967 m and battery voltage was 12.112 V. |
| Land | Altitude was 0.056 m above home. A signed heartbeat confirmed the aircraft had disarmed. |

The menu refused an airborne disarm. It confirmed Loiter and RTL from signed heartbeats, then confirmed Land. The validation selected Land after the RTL mode confirmation and did not wait for an autonomous return to finish.

A stationary follow-up verified that **Exit** returned status 0 and released the console. Raw MAVProxy detected the simulator, received 1,436 parameters, and answered the interactive `mode` command. The managed stop command closed the console and all four isolated project listeners.

The public application baseline reported 132 passing tests and three opt-in skips on Windows. The final targeted launcher, flight menu, and signed-workflow tests reported seven passes. Ruff, strict mypy, the dependency lock check, and the staged whitespace check passed.

## Local signed-model follow-up

The signed anomaly scorer uses a separate profile from the synthetic demo. The optional [signed model trainer](../../scripts/train_signed_ids.py) reads only complete windows from selected closed ArduCopter runs with verified receipts. Fitting, calibration, and holdout use disjoint runs. The reference filter keeps windows with at least 0.5 heartbeat per second and a maximum five-second observed heartbeat gap.

The local model used 221 fit windows, 103 calibration windows and 16 holdout windows. It flagged three holdout windows. This is an advisory baseline from one simulator installation. The holdout is a reference sample without signed attack labels. The runtime caches the model lookup and reads the new model at the next launcher restart.

On 28 November 2026, the published scorer loaded the artifact on a private snapshot of the active signed database and produced six normal assessments. The verified model was installed locally while the managed simulator stayed ready. Seven focused tests, Ruff and mypy passed.

The running dashboard had cached its model lookup before installation. After verifying fresh signed telemetry showed the simulator landed and disarmed, a managed restart restored the dashboard and signed gateway. The new run committed 417 verified signed observations and its first assessment from the locally trained model.

## Reproduce the manual check

1. In Ubuntu run `bash scripts/setup.sh sitl`, then `bash scripts/start.sh sitl`. If the menu is closed, reopen it with `bash scripts/console.sh tui`.
2. Approve browser trust using the public CA and CRL. Sign in and open the GCS overview or telemetry page. Verify that position, altitude and battery values continue updating with signed SITL as their source. [Browser trust instructions](../BROWSER_HTTPS.md#trust-a-portable-runtime)
3. Wait for GPS and EKF initialization, then select **Arm** and **Takeoff**. Enter a small altitude above home. Check the command result in the menu and the altitude on the website. Check **Change altitude**, **Move**, **Hover**, **Return to launch**, and **Land**. Check that an airborne disarm is denied and that a landed simulator can disarm.
4. Choose **Exit** and run `bash scripts/console.sh` to verify the raw signed MAVProxy prompt. Run `bash scripts/stop.sh` and `bash scripts/status.sh` to confirm the managed services stopped.

## Remaining coverage

The clean ArduPilot checkout fetched the pinned revision and submodules, installed the pinned MAVProxy environment, and completed Waf configuration. The isolated stock build was interrupted at task 476 of 1,443 to reserve resources for the live check. The full stock and signed rebuild from scratch, Ubuntu package installation on a machine missing compiler packages, a separate physical laptop, and desktop terminal auto-opening remain unverified. Browser trust-store import is an operator step. The test used HTTPS and the authenticated dashboard API without modifying any host trust store.
