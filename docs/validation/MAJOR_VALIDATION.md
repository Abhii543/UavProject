# Major project validation

The [problem statement alignment audit](PROBLEM_STATEMENT_ALIGNMENT.md) records the later artifact replay, independent held-out comparison, and simulator-independent verification. The [deeper research evaluation](DEEPER_RESEARCH_EVALUATION.md) reports the expanded whole-session holdout, window sensitivity, and instrumented runtime measurements. The comparison below remains evidence for the original fixture method.

Windows, 28 November 2026. The base was minor-release checkpoint `819d60e`. Training used the project Python 3.11.15 environment with scikit-learn 1.9.1, NumPy 2.4.6 and Joblib 1.6.0. Models, metrics, replay and disposable runtime state were generated outside the checkout and OneDrive. The original datasets were read from the existing local dataset directory. [Provenance and schema audit](../MAJOR_DATASETS.md)

## Offline Random Forest

The seed-42 holdout groups unordered endpoint pairs and joins groups that share an identical 16-feature predictor vector. Verification found zero endpoint-pair overlap and zero predictor-vector overlap across the raw assigned partitions. It also found no additional collisions at the forest’s float32 input precision. Deduplication removed 8,219 rows after grouping.

| Partition | Raw rows | Unique predictors | Endpoint pairs | Normal | Blackhole | Flooding | Sybil | Wormhole |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Train | 74,173 | 69,133 | 5,791 | 15,999 | 15,998 | 7,343 | 13,708 | 16,085 |
| Validation | 23,756 | 22,092 | 1,863 | 5,072 | 4,940 | 2,322 | 4,934 | 4,824 |
| Test | 24,242 | 22,727 | 1,917 | 5,101 | 5,172 | 2,111 | 5,166 | 5,177 |

| Test metric | Binary RF | Multiclass RF |
| --- | ---: | ---: |
| Accuracy | 99.43% | 94.86% |
| Macro precision / recall | 99.03% / 99.35% | 95.38% / 95.25% |
| Macro / weighted F1 | 99.19% / 99.43% | 95.21% / 94.86% |
| False-positive / false-negative rate | 0.80% / 0.50% | 1.06% / 0.39% |
| PR-AUC / average precision | 0.999923 / 0.999918 | 0.986378 / 0.986347 |
| Fit time | 9.73 s | 16.76 s |
| Single-row inference median / p95 | 37.16 / 39.40 ms | 37.53 / 47.12 ms |
| Serialized model size | 1,964,375 bytes | 9,524,362 bytes |

Multiclass false-positive and false-negative rates collapse to benign versus attack. Multiclass PR metrics average per-class values. The prior-class dummy macro F1 was 43.68% for binary and 7.42% for multiclass. Blackhole and Wormhole had the lowest multiclass F1 at 90.33% and 89.90%. The full reports include confusion matrices, per-class performance, impurity feature importance and baseline results.

The dashboard replay contains four held-out examples from each class, selected without access to prediction correctness. Eighteen of the twenty predictions matched their known labels. Reloading the saved model reproduced all displayed predictions and vote scores. The sample supports demonstration. The full holdout provides the reported performance estimate.

The published export lacks trustworthy simulation-run IDs. Endpoints can recur individually across partitions, and the same simulator and collection setup underlie all partitions. UAV-NIDD and Cyber-Physical UAV were audited. Their available group and schema evidence did not support a defensible secondary benchmark.

## Synthetic Isolation Forest and hybrid comparison

The Isolation Forest fit 15 benign sessions and calibrated its threshold of 0.543916 on six other benign sessions. The sessions vary independent message cadence, composition, drift, jitter and occasional missing messages. Test sessions use distinct seeds and include a held-out benign cadence regime. Controlled anomalous sessions cover interruption, high rate, heartbeat gaps, irregular delivery and sparse observations.

On 32 held-out sessions, 224 of 256 windows were scorable. The observed confusion matrix was `[[92, 4], [0, 128]]` in benign, anomalous order. Scored windows yielded 98.21% accuracy, 96.97% precision, 100% recall, 98.46% F1, 4.17% benign false positives and PR-AUC 0.998565. The model abstained on all 32 sparse windows. Counting those as missed alarms gives 80.00% recall at 87.50% coverage. Fit time was 0.208 seconds, single-window inference median/p95 was 10.16/14.82 ms, and the model was 265,081 bytes.

| Method | Coverage | Recall including abstentions | False-positive rate | F1 | Decision p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rules only | 100% | 2.44% | 0.00% | 4.76% | <0.01 ms |
| Isolation Forest only | 84.85% | 78.05% | 4.00% | 86.49% | 14.79 ms |
| Hybrid | 100% | 80.49% | 4.00% | 88.00% | 14.79 ms |

The comparison uses the 256 shared observation windows plus eight preassigned sanitized rule outcomes. The four positive rule outcomes exercise composition. The latency measures fixture decision and model scoring, excluding transport verification and the runtime window delay. These are controlled, same-generator results. Signed SITL inference requires separately evaluated signed data. The historical WSL state was unavailable for this validation.

## Simulator-independent integration

Tested application checkpoint `1b25c35` on Windows using the real HTTPS backend, mTLS synthetic gateway, generated artifacts, and Chromium at 1366 × 900 and 390 × 844. The lab used an isolated database and CA. The HTTP validation client verified the CA and the browser pinned the disposable server key.

- The overview showed one authenticated synthetic gateway, zero signature-verified messages, and one sanitized deterministic rejection fixture. The seeded gateway run then produced two normal scores (0.424020 and 0.435445) and one advisory anomaly (0.611125) against threshold 0.543916. The chart and Intrusion Detection displayed the assessed windows. A linked incident returned HTTP 201 and its note was read back through both the API and the browser field.
- ML Analytics rendered both model reports and advanced through held-out replay examples. A viewer could sign in and read assigned telemetry, and the replay API returned HTTP 403. The administrator exported a telemetry row as CSV. The checked desktop and mobile pages fit within the viewport and produced no page errors.
- Both services stopped cleanly. The Windows event loop observed ten TLS close notifications during browser navigation. The application requests and browser assertions passed.
- The non-SITL Pytest suite passed 129 tests, with one POSIX-only permission test skipped and two live SITL tests deselected. Ruff, strict mypy, JavaScript syntax, dependency-lock consistency, and Git whitespace checks passed. The base application and synthetic scheduler also imported with optional ML packages suppressed.

## Reproduction

Use the [training and two-terminal walkthrough](../../README.md). The focused checks cover migration and historical preservation, scoring parity, sparse windows, secure receipt attribution, restart deduplication, independent rule alerts, access scope, telemetry export and recorded replay. The signed-SITL workflow is available separately with its existing [minor-project evidence](../RELEASE_VALIDATION.md).
