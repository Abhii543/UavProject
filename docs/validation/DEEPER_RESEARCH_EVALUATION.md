# SENTINEL UAV deeper research evaluation

28 November 2026, Windows. Application baseline `e22cead`. This phase evaluates the local receive-only prototype with frozen-model replay and a separate loopback experiment. The historical baseline includes Random Forest binary and multiclass macro F1 of 99.19% and 95.21%, and Isolation Forest precision of 96.97%, recall of 80.00% including abstentions, and a 4.17% benign-window FPR. Those remain results for their original holdouts. [Original major validation](MAJOR_VALIDATION.md) · [Alignment audit](PROBLEM_STATEMENT_ALIGNMENT.md)

## Independent session replay

The test cohort consists of **160 independently seeded synthetic sessions**, 10 in each of 16 scenarios. It contains 80 benign and 80 positive sessions. Each has 180 seconds on the fixture clock and six aligned 30-second windows, giving **960 nested windows**. The test uses seeds `53000` through `53159`, disjoint from prior fitting, calibration, and evaluation. The independent trace generator varies per-stream base rate, drift, phase, jitter and omissions over the session. It models benign changes in composition, temporary gaps, low volume, sparse heartbeats, orderly close and idempotent retry. Positive labels come from the declared scenario and its onset before any predictions are computed.

The replay writes normalized observations, linked receipts and a few already-classified event records to a disposable database. It exercises the production `monitoring_alerts` view, `IdsMonitor` and the published ML episode view. Event fixtures represent the outcomes of earlier checks. No transport or physical-link detection rate can be inferred from them. The frozen model was `synthetic-if-3fe140453d01`, threshold `0.543916167218575`, with the artifact digest verified by the production loader. The rule mapping and model remained fixed throughout the primary comparison.

A positive session is detected when a detector alerts in a target window. Persistent patterns target their onset window and all subsequent windows. A standalone rule event targets only its containing window. Any alert in a benign session counts as a false positive for that endpoint, including informational records. Positive-session alerts outside target windows appear in the window analysis but cannot earn a true positive. Target labels use scheduled fixture times. A model advisory that happens to land in a denial-event window indicates temporal overlap and does not establish that ML observed the denial.

An unscored window counts as no alert in the end-to-end matrix, with coverage reported separately. Rules can evaluate the presence or absence of mapped durable evidence for every session. ML covers a case when it produces a score for an eligible window. Hybrid covers a case when either ML scores an eligible window or a rule supplies a positive result. A rule can cover a rejection with little or no visibility to ML. Conversely, receipt patterns may be visible to ML without triggering a rule. An empty interval alone leaves no durable availability signal. `null` in the runner means abstained.

The session proportions use two-sided 95% Wilson intervals for recall and benign false-positive rate. They describe sampling within this deliberately stratified generator. The windows share session histories and receive no independent-binomial intervals. Latency percentiles use nearest rank for p95 and condition on detection. [NIST binomial proportion intervals](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm)

### Frozen rules, ML and hybrid results

The runner generated **205,436 normalized observations**. Matrix rows represent actual negative and positive labels, and columns represent no alert and alert. FP includes every alert at this endpoint. FN includes abstentions without a matching rule.

| Whole-session method | Confusion matrix `[[TN, FP], [FN, TP]]` | Precision | Recall | F1 | FPR | FNR | Coverage |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Rules | `[[70, 10], [60, 20]]` | 66.7% | 25.0% | 36.4% | 12.5% | 75.0% | 100% |
| Isolation Forest | `[[16, 64], [18, 62]]` | 49.2% | 77.5% | 60.2% | 80.0% | 22.5% | 93.8% |
| Hybrid | `[[16, 64], [10, 70]]` | 52.2% | 87.5% | 65.4% | 80.0% | 12.5% | 93.8% |

| Whole-session method | Recall 95% interval | FPR 95% interval | Detection count | Earliest eligible onset-to-alert, median / p95 |
| --- | ---: | ---: | ---: | ---: |
| Rules | 16.8–35.5% | 6.9–21.5% | 20 | 0.00 / 0.00 s |
| Isolation Forest | 67.2–85.3% | 70.0–87.3% | 62 | 52.52 / 61.95 s |
| Hybrid | 78.5–93.1% | 70.0–87.3% | 70 | 47.24 / 61.95 s |

The zero rule delay follows from injecting the mapped outcome at its labeled onset. It does not measure the time to verify, commit or display a real rejection. Model and hybrid replay delays use the first eligible settled window. The hybrid median combines different types of detection.

| Correlated window method | Confusion matrix `[[TN, FP], [FN, TP]]` | Precision | Recall | F1 | FPR | FNR | Coverage |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Rules | `[[665, 10], [265, 20]]` | 66.7% | 7.0% | 12.7% | 1.5% | 93.0% | 100% |
| Isolation Forest | `[[490, 185], [101, 184]]` | 49.9% | 64.6% | 56.3% | 27.4% | 35.4% | 86.0% |
| Hybrid | `[[490, 185], [93, 192]]` | 50.9% | 67.4% | 58.0% | 27.4% | 32.6% | 86.0% |

The 960 windows include 480 from benign sessions, 285 target windows from positive sessions and 195 other windows from positive sessions. Of **134 unscored**, 76 had no observations and 58 were insufficient. The corresponding counts are 16 empty and 30 insufficient in benign sessions, and 60 empty and 28 insufficient in target windows. All ten empty sessions were missed. All ten sparse-interruption sessions were detected in their transition window, even though later sparse windows could abstain.

| Scenario | Label and evidence | Rules / 10 | ML / 10 | Hybrid / 10 |
| --- | --- | ---: | ---: | ---: |
| Routine | Benign, per-stream cadence variation | 0 | 7 | 7 |
| Changing mix | Benign, more power reports | 0 | 10 | 10 |
| Delivery jitter | Benign, short delivery delays | 0 | 1 | 1 |
| Legitimate pause | Benign, temporary interruption | 0 | 10 | 10 |
| Low-volume mode | Benign, legitimate lower rates | 0 | 10 | 10 |
| Sparse healthy | Benign, transition to sparse heartbeats | 0 | 10 | 10 |
| Orderly close | Benign, informational closure | 10 | 10 | 10 |
| Ordinary retry | Benign, accepted idempotent retry | 0 | 6 | 6 |
| Denial evidence | Positive, stored rule evidence | 10 | 2 | 10 |
| Sustained heartbeat loss | Positive, changed receipt pattern | 0 | 10 | 10 |
| Intermittent delivery | Positive, batched receipt pattern | 0 | 10 | 10 |
| Persistent faster cadence | Positive, changed receipt pattern | 0 | 10 | 10 |
| Position only | Positive, changed message mix | 0 | 10 | 10 |
| Sparse interruption | Positive, transition to sparse receipts | 0 | 10 | 10 |
| Empty session | Positive, no available receipts | 0 | 0 | 0 |
| Combined evidence | Positive, mapped denial and cadence change | 10 | 10 | 10 |

Of 80 positives, 12 were flagged by both methods, eight by rules alone and 50 by ML alone. The hybrid added eight detections beyond ML, all from the denial cohort, and 50 beyond rules, all from receipt-pattern scenarios. Of 80 benign sessions, 54 were ML-only flags and 10 had both an informational closure and an ML warning. The hybrid added 54 benign flags beyond rules and zero beyond ML on this cohort. The 80% benign session FPR corresponds to 149 flags in 480 benign windows (31.0%). Six opportunities to generate a session flag and deliberate changes in otherwise legitimate traffic contribute to the high session rate. Compared with the earlier one-window challenge, the cohort and the unit of decision both changed. The trained model cannot distinguish some benign cadence and composition changes from unusual communication. In particular, rare scores in the retry cohort do not implicate retries.

## Historical false-positive investigation

Re-executing the original 68-case evaluator reproduced 11/24 benign flags at the hybrid any-alert endpoint. The session IDs below are the original evaluator names. All nine ML flags had source `ml`, kind `communication_anomaly` and severity `warning`. Those advisory scores reflect statistical rarity in timing or composition. They do not establish an intrusion.

| Historical benign case | ML score(s) | Attribution |
| --- | --- | --- |
| `routine-3`, `routine-4` | 0.557844, 0.561990 | ML only. Ordinary variation crossed the frozen threshold. |
| `legitimate_power_mix-1` through `-4` | 0.595898, 0.599880, 0.625161, 0.552387 | ML only. The four sessions had roughly 54–56% power messages and 20–22% position messages. This supports an association with the changed cadence and mix. |
| `orderly_close-1`, `orderly_close-2` | 0.552685, 0.547029 | Both an informational `connection_loss` rule event and an ML warning. The close event was context only for ML. |
| `orderly_close-3`, `orderly_close-4` | 0.537013, 0.537015 | Informational rule only, with ML below threshold. |
| `duplicate_receipt-3` | 0.545948 | ML only. The accepted idempotent receipt was neither a mapped alert nor a model predictor. |

Seven cases were ML-only, two were informational rule-only, and two had both. The union introduced no additional alert source. Grouping records by alert or contiguous advisory episode can change alert counts. With one window per historical case it could not create another flagged case. A descriptive warning-or-critical endpoint leaves **9/24** benign flags and **36/44** positives. The original 11/24 result remains the primary historical any-alert result. An orderly close is informational. A loss of telemetry can be an operational warning. A mapped authentication or integrity rejection is security evidence. The advisory score on its own cannot resolve these causes. No suppression policy was applied.

## Window sensitivity method

Three experimental Isolation Forests used the same production feature formulas and minimum count of eight, with extraction configured for 10, 30 or 60 seconds. Each forest used 128 trees, seed 42 and the same fitting settings. They used the same 24 separate benign fit sessions (seeds `51000`–`51023`) and 16 separate benign calibration sessions (seeds `52000`–`52015`). The benign development mix includes the declared legitimate patterns and uses distinct whole-session seeds. Each threshold allows at most 5% of scorable calibration windows to exceed it. The reported test cohort was held out from fitting and calibration. These experimental models stay in memory and are never deployed. The new 30-second fit is an experimental control for changed development data. The frozen 30-second row preserves the baseline. [scikit-learn Isolation Forest](https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.IsolationForest.html)

Window replay latency is measured on the fixture clock. A rule is visible at the supplied event time and an ML assessment is first eligible at window end plus the unchanged 31-second settlement delay. These are lower bounds. Runtime scheduling, processing and browser refresh are measured separately. No latency is imputed for missed cases.

| ML model | Scored fit windows | Cal. alerts / scored | Threshold | Window coverage | Session coverage | Session recall | Session FPR | ML eligibility median / p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen 30 s | Historical | 2 / 48 | 0.543916 | 86.0% | 93.8% | 62/80 (77.5%) | 64/80 (80.0%) | 52.52 / 61.95 s |
| Experimental 10 s | 380 | 12 / 255 | 0.568880 | 84.9% | 93.1% | 53/80 (66.3%) | 26/80 (32.5%) | 39.16 / 54.60 s |
| Experimental 30 s | 128 | 4 / 86 | 0.582795 | 86.0% | 93.8% | 38/80 (47.5%) | 18/80 (22.5%) | 56.10 / 72.44 s |
| Experimental 60 s | 67 | 0 / 48 | 0.745617 | 90.6% | 93.8% | 0/80 (0.0%) | 1/80 (1.3%) | No true positives |

The three runs evaluated 2,880, 960 and 480 correlated windows at 10, 30 and 60 seconds. The strict greater-than threshold and ties at the upper end of the 60-second calibration scores resulted in zero calibration alerts. The 60-second configuration increased scorable coverage while losing all ML detections of target windows on this cohort. The 10-second configuration offered the shortest delay and highest recall among the three comparable experimental fits, with a ten-point higher session FPR than the experimental 30-second model. The paired hybrid outcomes yielded 63/80, 48/80 and 20/80 positives at 10, 30 and 60 seconds, with 30/80, 22/80 and 11/80 benign flags. At 10 and 30 seconds rules added four informational-close flags over each corresponding experimental ML-only result. The differing number of windows per session affects the any-alert FPR even at similar calibrated per-window rates. At 60 seconds the hybrid added one ML false flag beyond rules and detected the same positives as rules. The 10-second model offered the best trade-off when latency and recall took priority, but still flagged almost one in three benign sessions and would assess more windows per unit time. Its live resource cost was not measured. The deployed configuration was retained.

## Live loopback latency

The historical warning took **62.364 seconds** from the start of its window to assessment. The worker waited 30 seconds for the window to close and another 31 seconds before assessing it. The acceptance path allows up to 30 seconds of envelope age, so the additional second gives late receipts time to arrive and commit. The remaining 1.364 seconds include waiting for the worker's two-second polling cycle and processing. The historical browser displayed the result 2.813 seconds after the persisted assessment timestamp.

The follow-up used the deployed 30-second model and three independent seeded traces. Each isolated backend received legitimate synthetic mTLS telemetry at paced wall-clock intervals. A 15-second scheduled heartbeat pause began at three different offsets while position and power messages continued. Instrumentation bracketed feature extraction, one score, the assessment write transaction through commit, and the first visible overview anomaly-count update in Chromium. The fresh challenge measures onset relative to the scheduled local pause and uses the actual SQLite commit boundary. Browser and backend ran on the same host.

| Measurement | Seed 29001 | Seed 29002 | Seed 29003 |
| --- | ---: | ---: | ---: |
| Nominal pause onset after sender start | 3 s | 8 s | 13 s |
| Completed observation window | 30.000 s | 30.000 s | 30.000 s |
| Observation accumulation after onset | 26.934 s | 21.961 s | 16.926 s |
| Settlement allowance | 31.000 s | 31.000 s | 31.000 s |
| Assessment scheduling after settlement | 0.874 s | 0.992 s | 0.947 s |
| Feature extraction | 12.538 ms | 0.807 ms | 0.740 ms |
| Model inference | 365.010 ms | 312.493 ms | 303.211 ms |
| Assessment persistence through commit | 9.810 ms | 20.855 ms | 7.145 ms |
| Window start to commit | 62.277 s | 62.341 s | 62.277 s |
| Scheduled onset to commit | 59.212 s | 54.303 s | 49.204 s |
| Commit to updated dashboard count | 0.707 s | 0.704 s | 0.708 s |
| Scheduled onset to updated dashboard count | 59.919 s | 55.007 s | 49.912 s |
| Observations in first alert window | 203 | 242 | 181 |
| First alert score at threshold 0.543916 | 0.672912 | 0.578759 | 0.673665 |

All three first windows produced an advisory. The three backends and browsers ran concurrently, so component timings include local scheduling contention. Row fetching and dispatch outside the instrumented functions are included in total elapsed time. From the window start to commit, the 61-second window and settlement account for about 98% of elapsed time. The overview refreshes every five seconds. A separate repeat observed 4.485–4.541 seconds from commit to the DOM update, consistent with the phase of the refresh cycle. The frontend timing applies to an open Overview. The Intrusion Detection detail page updates on navigation and filter changes.

## Computational overhead

The benchmark used four fresh processes in off/on/on/off order. Each sent 200 synthetic records through the actual mTLS intake at 10 records/s, with a matched benign history becoming eligible for one score in the first 12 seconds. The last eight seconds measure the same traffic after the enabled workers loaded their model. No second window settles in that interval. Process CPU includes the in-process sender, HTTPS service, intake, SQLite and scorer. The reported percentage uses one logical core as 100%. Memory is sampled process working set. The intake timer encloses authorization, validation, queue wait and SQLite commit. The sender timer includes loopback TLS and the acknowledged response on an existing authenticated connection.

| Trial | Whole-run CPU | First 12 s CPU | Last 8 s CPU | Initial / max sampled working set | Model load | First inference |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1, ML off | 9.77% | 10.16% | 9.18% | 72.91 / 73.27 MiB | — | — |
| 2, ML on | 35.23% | 46.61% | 18.17% | 73.04 / 161.46 MiB | 4,254.53 ms | 17.40 ms |
| 3, ML on | 26.17% | 33.07% | 15.82% | 73.11 / 161.36 MiB | 2,406.95 ms | 30.60 ms |
| 4, ML off | 11.56% | 11.46% | 11.72% | 72.81 / 73.08 MiB | — | — |

| Trial | First 120 ACKs, median / p95 | First 120 intake operations, median / p95 | Final 80 ACKs, median / p95 | Final 80 intake operations, median / p95 |
| --- | ---: | ---: | ---: | ---: |
| 1, ML off | 9.15 / 16.04 ms | 8.20 / 14.92 ms | 7.74 / 13.67 ms | 6.94 / 12.55 ms |
| 2, ML on | 12.86 / 42.30 ms | 11.71 / 32.63 ms | 12.93 / 31.07 ms | 11.93 / 29.34 ms |
| 3, ML on | 13.84 / 30.27 ms | 12.86 / 24.30 ms | 12.30 / 23.53 ms | 11.32 / 21.77 ms |
| 4, ML off | 12.03 / 19.30 ms | 11.13 / 18.41 ms | 12.31 / 17.80 ms | 11.30 / 16.44 ms |

All **800/800** records received a committed acknowledgement and reconciled against SQLite. Enabled trials used about **88 MiB** more sampled working set and more CPU in both intervals. Both enabled runs had higher p95 intake and acknowledgement times than either disabled run. Median times varied, with overlap in the last eight seconds. Model loading and its dependencies add material resource use on this host. There was no observed loss of throughput at 10 Hz. The run count is too small to isolate a precise cost attributable to ML, and the final interval does not estimate the cost of repeated inference. The live latency study ran three scorers and browsers concurrently, which explains why those inference wall times cannot be compared directly with the isolated process measurements.

## Signed SITL and generalization limits

The optional experiment did not run. WSL inventory returned `Wsl/E_ACCESSDENIED`. Readable checkpointed Windows databases contained synthetic profiles. The active Windows database had a changing WAL and could not serve as a conclusive current inventory. No independent labeled signed cohort was established. Earlier signed flights verify transport and signature handling, and the existing signed feature schema also requires verified lengths. The frozen synthetic model was never applied to signed records. [Signed release evidence](../RELEASE_VALIDATION.md)

- Session seeds are independent draws within a scripted scenario family. Development and test traces for the duration comparison share generator structure. The intervals do not account for uncertainty from a different simulator, capture site, operator or flight.
- Benign and positive prevalence was fixed at 50% each. Precision and session FPR cannot be extrapolated to hours of actual telemetry or real incident rates. The deterministic rule comparison uses declared event outcomes. Its coverage measures rule evaluation on the available evidence, not the completeness of upstream security logging.
- Labeling the onset window as positive includes earlier normal observations. For a denial, an advisory in the same window can be coincidental. Sparse or missing readings can arise from operational interruptions, and total silence needs an independently recorded liveness signal.
- The duration comparison varies both the feature distributions and the number of chances to alert per session. It covers only one model seed and one split. A prospective session-level operating point and an independent signed or field cohort would be needed for deployment decisions.
- The loopback trials cover one source per backend, three live latency samples, and two overhead runs per mode. They leave long-run alert rates, saturation, signed verification costs and physical-link timing open. The runtime experiments and page checks ran in the working tree with pre-existing GCS theme work present.

## Assessment of the seven AI objectives

| Objective | Status in the approved scope | Evidence and boundary |
| --- | --- | --- |
| AI-01. Study and compare intrusion datasets | Satisfied | The dataset audit compared three datasets and justified using UAVIDS-2025 for offline modeling. [Dataset audit](../MAJOR_DATASETS.md) |
| AI-02. Develop and verify Isolation Forest and Random Forest | Satisfied | The audit reproduced historical Isolation Forest and binary and multiclass RF predictions. The new replay uses the same installed synthetic artifact. RF stays offline. [Alignment audit](PROBLEM_STATEMENT_ALIGNMENT.md#dataset-suitability-and-random-forest) |
| AI-03. Create labeled controlled cases | Satisfied | The expanded cohort contains 160 newly seeded whole sessions with declared label, scope and onset. |
| AI-04. Compare rules, ML and hybrid on common cases | Satisfied | Both levels report confusion matrices, coverage, visibility and paired overlap. The strongest method depends on whether recall or benign alerts take priority. |
| AI-05. Integrate detection into the live GCS | Satisfied | Synthetic mTLS supplies committed observations to the scorer and the local HTTPS overview. ML Analytics displays the frozen session counts and retains the fixture comparison. |
| AI-06. Emit timely advisory alerts with evidence | Satisfied within the measured cadence | The historic audit verified incident linking. Repeated loopback trials attribute most of the elapsed time to observation, settlement and polling. |
| AI-07. Conduct deeper reproducible experiments | Satisfied within the academic evaluation | The expanded replay, false-positive attribution, duration experiment, live latency and matched ML-on/off comparison are reproducible. Signed and field efficacy remain unverified. |

## Reproduction checklist

Use the project `.venv` with the installed ML extra and the trusted artifact named above. Set `$models` to its actual directory outside the checkout. Run from the repository root in PowerShell. Run the computational workloads sequentially to reduce contention. The scripts use disposable runtime directories, print JSON and leave the established runtime and model files in place.

```powershell
$models = (Join-Path $env:LOCALAPPDATA 'SentinelUav\major-models')
.\.venv\Scripts\python.exe scripts/evaluate_ids_alignment.py --models-dir "$models"
.\.venv\Scripts\python.exe scripts/evaluate_ids_research.py --models-dir "$models"
.\.venv\Scripts\python.exe scripts/measure_ids_runtime.py --models-dir "$models" --experiment latency
.\.venv\Scripts\python.exe scripts/measure_ids_runtime.py --models-dir "$models" --experiment overhead
```

The latency command above polls the authenticated overview API. To reproduce the rendered browser measurement, append `--playwright "$playwrightDir" --chromium "$chromiumExe"`, where the variables point to the installed JavaScript Playwright package directory and Chromium executable. The recorded browser used Playwright 1.60.0 with Chromium revision 1223 and Node 25.8.0. Its certificate pin is scoped to the disposable loopback server. The test host was Windows build 26300 x64 with an Intel Core i5-1235U and 12 logical CPUs, Python 3.11.15, SQLite 3.53.1, OpenSSL 3.5.7, scikit-learn 1.9.1, NumPy 2.4.6 and Joblib 1.6.0.

The alignment evaluator should reproduce the original historical matrices `[[20,4],[24,20]]`, `[[15,9],[19,25]]`, and `[[13,11],[8,36]]`. The expanded runner prints the threshold, fixture IDs and seed, observations, window statuses, alert sources and timing for every session. Check the frozen and experimental rows against the tables above. Local wall-clock measurements vary with machine, browser and load.

In ML Analytics, sign in as an authorized operator and open the runtime anomaly evaluation panel. Check the recorded 160-session counts and the original fixture comparison. The latter depends on the installed historical reports. A viewer remains denied access to `/ml` and the research API.

```powershell
.\.venv\Scripts\python.exe -m pytest -q --tb=short tests/test_backend.py::test_ids_routes_enforce_existing_roles_and_uav_assignments tests/test_backend.py::test_gcs_routes_and_export
.\.venv\Scripts\python.exe -m ruff check scripts/evaluate_ids_research.py scripts/measure_ids_runtime.py tests/test_backend.py
.\.venv\Scripts\python.exe -m mypy src scripts/evaluate_ids_research.py scripts/measure_ids_runtime.py
git diff --check
```

Phase acceptance evidence includes the historical replay, a full expanded rerun with frozen and experimental matrix checks, three measured Chromium alerts, all four overhead trials, two targeted backend tests, Ruff, strict mypy and Git whitespace checks. The local benchmark state and runtime credentials were disposable.
