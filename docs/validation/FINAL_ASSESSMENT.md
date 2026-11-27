## Final operational assessment

On 27 November 2026, the original stack at `92bf05a` reported a verified, disarmed LAND heartbeat and 0.065 m above home. MAVProxy reported zero unsigned packets and zero signature rejects. A three-minute read-only sample contained 1,225 verified observations and zero security events. The saved interactive flight and 904.499-second signing evidence summarized in the [README](../../README.md#latest-measured-validation) were examined and reused. Earlier Phase 9 evidence covers live certificate rejection, administrator and viewer browser access, filtered CSV, and backup/restore. [Phase 9 validation](PHASE_9_VALIDATION.md#live-signed-browser-demonstration)

| New check | Observed result |
| --- | --- |
| Startup | The launcher reported occupied ports before attempting a second stack. After the original services stopped, one command started the verified SITL executable, backend, receive-only gateway, and authenticated console. A duplicate start was refused with all original listeners intact. |
| Live browser | At rest, the baseline altitude axis spanned about 1.2 mm and the battery axis displayed 71–73%. Updated default live axes covered 0–1 m at rest and 0–100% battery. Chromium observed rendering of altitude, battery, coordinates, mode, armed status and verified transport. The window advanced by about one second and stayed exactly 60 seconds wide. There was one request at most and zero page navigations. |
| Gateway interruption | Chromium showed Disconnected after 0.91 s, Stale after 14.89 s, and Connected and Fresh on a new signed run 1.02 s after restart, all on the same page. |
| TLS and application permissions | An OpenSSL handshake using the enrolled client certificate negotiated TLS 1.3 with `TLS_AES_256_GCM_SHA384` and verified the intake certificate. Five targeted API cases passed for administrator, operator and viewer scope, security monitoring and incidents, and GCS routes and CSV. Operator access was tested through the API. |
| Shutdown and persistence | Confirmed 0.003 m above home and Disarmed before stopping the managed console, gateway, simulator and backend. WSL reported all four ports free and no matching simulator process. SQLite quick check and foreign-key check passed, with 29,909 observations and 29,909 secure receipt rows retained. The existing key files and prior evidence files matched their pre-shutdown checksums. |

The simulator stayed disarmed during the new launcher and browser check. The validated interactive flight was reused. The browser observations from this assessment are in `final-assessment-browser-20261127.jsonl` in the private handover runtime.

## Telemetry history chart follow-up

On 27 November 2026, Chromium used a temporary loopback preview to query the handover SQLite database while the existing stack continued to ingest live signed observations. The browser verified the three time presets and Full Run, historical refetch on zoom out, a fixed manual viewport during live polling, gaps in a stored run, and return to 60-second scrolling without a reload. The battery axis stayed locked to 0–100%. Full Run displayed 555 altitude points and 508 battery points for the stored interactive flight, retaining its 15.013 m peak. Each chart query retains actual endpoints and extrema in up to 240 buckets per metric. Changes smaller than the chart resolution remain available in raw history.

Administrator CSV pagination returned 15,070 distinct observations for the recorded flight, matching the SQLite count and retaining signing timestamp and gateway sequence fields. The viewer export request returned HTTP 403. The previous 15-minute signed experiment was reused.

### Battery and live History follow-up

The live SITL console captured 0% in both `SYS_STATUS` and primary `BATTERY_STATUS`. The production decoder and contemporaneous SQLite rows agreed. The stored interactive flight still ranged from 100% to 72% in both message types. Targeted decoder fixtures preserved legitimate zero readings and mapped the MAVLink unknown sentinel to null. Battery simulation parameters and stored measurements were kept intact.

Chromium verified advancing timestamps in the table and graph for All Types, `HEARTBEAT`, `GLOBAL_POSITION_INT`, `SYS_STATUS`, and `BATTERY_STATUS`. The two battery filters matched their API records, and the Overview card agreed at 0%. The recorded flight retained its 15.013 m peak and 72% low. All time presets worked, changing table pages preserved the graph, and manual zoom fetched recorded data. Pause and Follow worked without reloading, with at most one telemetry request outstanding. Viewer CSV remained forbidden. Six targeted API and decoder cases passed.
