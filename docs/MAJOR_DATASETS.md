# Major project dataset audit

Read-only audit on 28 November 2026. The audit used source copies held outside the checkout. File hashes were calculated locally and the two published MD5s were checked against Zenodo. Counts below describe the inspected files before model preprocessing. The repository now includes the publisher's unchanged [UAVIDS-2025 benchmark CSV](../datasets/README.md).

## Provenance and fingerprints

| Local file | Source and rights | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| `UAV-NIDD.zip` | Hadi et al., real UAV network testbed, Zenodo v1. CC BY 4.0. Listed as `UAV-NDD CSV.zip`. [Record](https://zenodo.org/records/15125851) · [Paper](https://doi.org/10.1109/TNSE.2025.3553442) | 302,353,406 | `edc69bea34bd8fa096a1b69d05b7f6c078e92d2fba03cee19f1999399b7de6b1` |
| `Cyber-Physical-UAV.csv` | Hassler, Mughal, and Ismail UAV testbed. The project owner sourced the local copy from the authors’ `Dataset_T-ITS.csv`. The publisher repository carries the MIT license. [Dataset entry](https://github.com/uamughal/UAVs-Dataset-Under-Normal-and-Cyberattacks/blob/main/Dataset_T-ITS.csv) · [License](https://github.com/uamughal/UAVs-Dataset-Under-Normal-and-Cyberattacks/blob/main/LICENSE) · [Paper](https://doi.org/10.1109/TITS.2023.3339728) | 6,148,114 | `cae41d8cd6107f7ec1d6ea6ddcebc64b9e80574a15ee538dd2f9968821dc3421` |
| `UAVIDS-2025.csv` | Zeng, Bashir, and Nait-Abdesselam, NS-3.24 UAV swarm simulation, Zenodo v1. CC BY 4.0. [Record](https://zenodo.org/records/15336998) · [Paper](https://doi.org/10.1109/CNS66487.2025.11194990) | 20,054,667 | `d50d339f68be7b23f0bf089dd438b20a1835c13182d8641220538121440164d0` |

MD5 `75bce40dd1d24dce8e4622bb87fb9147` matches the UAV-NIDD record. All three extracted members match the ZIP directory’s recorded sizes and CRCs. MD5 `ec84ed5390d5de42b07e8a011709ff82` matches the UAVIDS-2025 record. The Cyber-Physical local Git blob fingerprint is `9bc09a67cf1f786ea072a35b49590d6db80d5793`. Retain source attribution with research outputs.

## UAVIDS-2025 · primary offline benchmark

The CSV has 122,171 rows and 23 columns. Observed labels are Normal Traffic 26,172, Blackhole Attack 26,110, Wormhole Attack 26,086, Sybil Attack 24,077, and Flooding Attack 19,726. Column families are connection identifiers, integer packet and byte counts, numeric duration/delay/jitter in seconds, rates in packets or bytes per second, throughput in Kbps, mean packet size in bytes, drop rate, and hop count. No standard missing or infinite values were found. [Author feature descriptions](https://github.com/QingliZeng/UAV--IDS2025)

Exclude `FlowID`, source and destination addresses and ports, and protocol from model input. Flow IDs are unique but associated with collection order. The file contains class runs and regions of interleaving. Protocol is always UDP and each port column has two distinct values. There are 8,205 duplicate rows after excluding `FlowID`. The 16 retained numeric features have 8,219 duplicate rows beyond the first instance, with zero conflicting labels among identical feature vectors.

The implemented split uses seed `42` and disjoint endpoint-pair components, connecting pairs that share identical retained feature vectors. The release contains no reliable capture, run, or time-group column. The resulting benchmark measures performance within the published simulation release under those split constraints. [Realized partitions and scores](validation/MAJOR_VALIDATION.md)

## UAV-NIDD · three distinct capture views

| Member | Parsed data | Features and quality |
| --- | --- | --- |
| `UAV-Case1-Label.csv` | 860,652 rows × 45. The strict CSV prefix ends at byte offset 156,831,212. The remaining bytes are an unidentified binary tail. | UAV-side packet frame lengths in bytes, timing fields in seconds, channel frequency, received signal in dBm, WLAN and protocol metadata. `Label` is the target. Mixed numeric and textual values, no standard missing or infinite values, and 11,591 exact duplicate rows beyond the first instance. |
| `Access Point Case2 Label.xlsx` | 631,356 × 51. Excel workbook. The target column is named `Normal`. | Access-point packet fields with additional protocol-specific columns, including HTTP metadata. Mixed numeric and text values, no standard missing or infinite values or Excel errors, and 117 exact duplicate rows beyond the first instance. |
| `GSC Case3 Label .csv` | 823,632 × 85. Excel workbook by file signature. `Class` is the target. | Bidirectional flow duration, rates, interarrival time statistics, flags, payload and header size, active/idle periods and window sizes. Numeric features with textual identifiers and labels. There are 60 missing durations, one missing forward bulk packet count, no infinity or Excel errors, and 449,741 exact duplicate rows beyond the first instance. Verify exporter units before interpreting timing or size values across sources. |

- **UAV.** Normal 17,949, ICMP Flooding 47,544, UDP Flooding 152,775, DoS 6,424, Scanning 9,030, `Reconnassiance` 6, BruteForce 175,925, MITM 151,586, De-authentication 14,606, FakeLanding 24,050, replay 25,977, Jamming 41,600, and DDoS 193,180. Normal occupies one source block. There are 439,356 adjacent timestamp reversals in file order.
- **Access point.** Normal 129,541, Scanning 70,319, Reconnaissance 40, De-authentication 155,564, Brute-Force 172,509, DoS 23,612, DDoS 31,612, Fake Landing 24,584, Replay 8,525, `Ewil Twin` 10,034, and MITM 5,016. Each class occupies one source block. There are 195,051 adjacent timestamp reversals.
- **GCS.** Benign 109, Reconnaissance 14,329, Bruteforce 10,161, Evil Twin 142, MITM 3,312, Scanning 44,552, Fake Landing 595 across two spellings that differ in trailing whitespace, De-authentication 1,321, DoS 556,285, and DDoS 192,826. Benign occupies one block. The entire workbook contains 42 distinct `uid` values. Removing its identifiers, endpoint columns and target leaves only 12,681 distinct vectors, of which 693 have conflicting source labels.

Zeros are pervasive, including in protocol-specific fields, and their meaning depends on the exporter. Retain the original spelling of labels in provenance. Exclude targets, specific endpoint identities, absolute timestamps, capture counters and payloads from any modeling. These three views remain audit-only in the initial benchmark. Their row order, time resets and repeated identifiers do not establish independent collections. Evaluate each view separately if verified capture groups and adequate per-class support become available.

## Cyber-Physical UAV · mixed packet and physical sections

The 38-field CSV container embeds nine more section headers and pads shorter layouts on the right. Parsing each section by its own header yields 54,774 observations under ten headers. Class appears in positions 17, 22, 32, 35, or 38. Reading the entire file with the outer header yields 21,679 apparent missing targets because shorter sections store the target earlier. Within the declared sections there are no standard missing or infinite values, and the Evil Twin physical section has 11 repeated rows beyond the first instance. Globally there are 15 repeated rows beyond the first instance, including repeated section headers.

| Class | Cyber observations | Physical observations |
| --- | ---: | ---: |
| Benign | 9,425 | 4,290 |
| DoS | 11,671 | 973 |
| Replay | 12,006 | 973 |
| Evil Twin | 5,683 | 5,473 |
| FDI | 3,473 | 807 |

Cyber sections have either 38 or 35 fields. They include packet timestamps and byte lengths, WLAN/radiotap state or IP/TCP/UDP metadata, with mixed numeric and text encodings. Some sections include raw packet data. Physical sections have 17, 22, or 32 fields and carry different combinations of height, velocity, attitude, battery, pressure, acceleration, and controller estimates or residuals. Column names and layouts vary by condition. Some radio headers declare dBm or dB. Physical units, coordinate frames, clock alignment, and the applicability of identically named fields require an explicit per-section mapping before any comparison. Use the authors’ block boundaries to parse the file. [Source block description](https://github.com/uamughal/UAVs-Dataset-Under-Normal-and-Cyberattacks#dataset-details)

Each condition has one labeled block per modality. Block structure, available columns and recording configuration can disclose the class. There is no verified common flight identifier or record-level join between packet and physical modalities. Keep this dataset audit-only in the initial benchmark. A future secondary evaluation requires documented units and independent flights or captures within the selected modality. Exclude raw payloads, direct identifiers, condition-specific schema cues, and controller residual fields unless a consistent contract and scientific rationale are established.

## Runtime compatibility

| Feature family | Public datasets | SENTINEL availability |
| --- | --- | --- |
| RF, packet headers, transport, bidirectional flows, link loss and routing | UAV-NIDD and Cyber-Physical include captured metadata. UAVIDS-2025 includes flow aggregates and hop count. | Unavailable in the current observation contract across signed, synthetic and replay modes. These features require a separate measurement source with matching capture semantics. |
| Message type, frame length, cadence and heartbeat gaps | Public files contain packet or flow lengths and timing at different observation layers. | Synthetic uses committed gateway observation timestamps and message types for rates (Hz), fractions and gaps (ms or s). Its frame metadata describes the fixture encoding and is excluded from the model. Signed SITL can additionally derive signed MAVLink frame lengths in bytes from signature-verified receipts. UAVIDS-2025 replay uses the recorded flow vectors and has no runtime message timestamps. |
| Altitude, position, speed and battery | The Cyber-Physical physical sections contain partial conceptual overlap. | Available only when the corresponding accepted message supplies the field. SENTINEL stores position in degrees, altitude in metres, ground speed in metres per second and battery percentage where reported. Motion features require unit and frame alignment before any comparison with a public physical dataset. |
| Signing, replay protection, certificate and access outcomes | The public target labels describe the authors’ respective study conditions. | SENTINEL records sanitized rule outcomes where observed. Use outcomes for independent evidence and incident context. Synthetic or replay evidence keeps its original provenance and carries no claim of a verified MAVLink signature. Leave rule outcomes out of the anomaly vector. |

Telemetry and security outcomes occupy separate SQLite tables. Accepted-message rates measure application observations. The runtime extractor abstains on sparse or incompatible windows. The shipped training command calibrates one synthetic Isolation Forest and evaluates independently seeded benign and controlled anomalous fixture sessions. Signed scoring requires a separate compatible evaluated artifact. The Random Forest replay stays outside the runtime scorer.

Minor release validation previously counted 51,062 preserved observations. The documented WSL runtime was inaccessible during this audit, and the targeted Windows search found no native copy. The current row count, observed run mix, and labels remain unverified. Historical accepted rows have no automatic normal label. [Release validation](RELEASE_VALIDATION.md)
