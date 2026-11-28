"""Train and load the advisory detector for the local synthetic test profile."""

import argparse
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from itertools import count, takewhile
from math import ceil, floor, isfinite, pi, sin
from pathlib import Path
from random import Random
from statistics import median
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Any, Protocol, cast

from sentinel_uav.ml.features import (
    FEATURE_SCHEMA,
    PROFILE_FEATURES,
    WINDOW_SECONDS,
    FeatureWindow,
    WindowObservation,
    extract_window,
)
from sentinel_uav.runtime import resolve_runtime_directory

_MESSAGES = ("HEARTBEAT", "GLOBAL_POSITION_INT", "SYS_STATUS")
# Base period in seconds for each message stream before drift and jitter.
_REGIMES = {
    "balanced": (0.30, 0.29, 0.31),
    "position-heavy": (0.51, 0.18, 0.70),
    "power-heavy": (0.43, 0.53, 0.29),
    "mixed": (0.35, 0.31, 0.41),
}
_SCENARIOS = (
    "interruption",
    "heartbeat_gap",
    "high_rate",
    "irregular_delivery",
    "sparse",
)
_BASELINE_REGIMES = ("balanced", "position-heavy", "power-heavy")
_PROFILE = "synthetic"
_SEED = 42
_WINDOWS_PER_RUN = 8
_VALIDATION_FPR = 0.05
_MAX_MANIFEST_BYTES = 16_384
_MAX_ARTIFACT_BYTES = 16 * 1024 * 1024


class _Estimator(Protocol):
    def score_samples(self, values: list[tuple[float, ...]], /) -> Sequence[float]: ...


@dataclass(frozen=True, slots=True)
class AnomalyModel:
    version: str
    profile: str
    threshold: float
    _estimator: _Estimator

    def score(self, window: FeatureWindow) -> float:
        """Return the isolation score, with higher values indicating rarity."""
        if (
            window.profile != self.profile
            or window.names != PROFILE_FEATURES[self.profile]
        ):
            raise ValueError("The anomaly model does not match the observation profile")
        if len(window.values) != len(window.names) or not all(
            map(isfinite, window.values)
        ):
            raise ValueError("The anomaly input has invalid feature values")
        return _score(self._estimator, window)


@dataclass(frozen=True, slots=True)
class _Session:
    seed: int
    regime: str
    scenario: str = "benign"

    @property
    def run_id(self) -> str:
        return f"synthetic-{self.seed}"

    @property
    def is_anomalous(self) -> bool:
        return self.scenario != "benign"

    def features(self) -> list[FeatureWindow | None]:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        windows: list[list[WindowObservation]] = [[] for _ in range(_WINDOWS_PER_RUN)]
        schedule = synthetic_schedule(
            self.seed, self.scenario, _WINDOWS_PER_RUN, self.regime
        )
        for at, message in schedule:
            windows[int(at // WINDOW_SECONDS)].append(
                WindowObservation(start + timedelta(seconds=at), message)
            )
        return [
            extract_window(
                _PROFILE, start + timedelta(seconds=i * WINDOW_SECONDS), samples
            )
            for i, samples in enumerate(windows)
        ]


@dataclass(frozen=True, slots=True)
class _Finding:
    known_anomalous: bool
    rule_alert: bool
    model_alert: bool | None
    model_latency_ms: float = 0.0


def synthetic_schedule(
    seed: int,
    scenario: str = "benign",
    windows: int = _WINDOWS_PER_RUN,
    regime: str | None = None,
) -> tuple[tuple[float, str], ...]:
    """Return timed, in-memory fixture observations for a single local run.

    The scheduler varies message cadences independently and adds continuous
    drift, bursts of jitter and occasional missing measurements. The offset
    schedule contains only relative times and normalized message names.
    """
    if scenario not in ("benign", *_SCENARIOS):
        raise ValueError("Unknown synthetic observation scenario")
    if not 1 <= windows <= 120:
        raise ValueError("Synthetic schedule requires 1 to 120 windows")
    rng = Random(seed)
    if regime is None:
        regime = rng.choice(_BASELINE_REGIMES)
    if regime not in _REGIMES:
        raise ValueError("Unknown synthetic cadence regime")

    duration = windows * WINDOW_SECONDS
    events: list[tuple[float, str]] = []
    for message, period in zip(_MESSAGES, _REGIMES[regime], strict=True):
        events.extend(
            (at, message) for at in _message_times(rng, period, duration, scenario)
        )
    events = _apply_scenario(rng, scenario, duration, events)
    return tuple(sorted(events))


def _message_times(
    rng: Random, period: float, duration: int, scenario: str
) -> list[float]:
    if scenario == "high_rate":
        period *= rng.uniform(0.35, 0.60)
    period *= rng.uniform(0.87, 1.13)
    phase = rng.uniform(0, 2 * pi)
    drift_period = rng.uniform(23, 72)
    jitter = rng.uniform(0.07, 0.21)
    missing = rng.uniform(0, 0.04)
    t = rng.uniform(0, period)
    samples: list[float] = []
    while t < duration:
        if rng.random() >= missing:
            samples.append(t)
        drift = 1 + 0.18 * sin(2 * pi * t / drift_period + phase)
        factor = rng.uniform(1 - jitter, 1 + jitter)
        if rng.random() < 0.035:
            factor += rng.uniform(0.25, 1.60)
        t += period * drift * factor
    return samples


def _apply_scenario(
    rng: Random, scenario: str, duration: int, events: list[tuple[float, str]]
) -> list[tuple[float, str]]:
    if scenario == "interruption":
        cycle = rng.uniform(24, 33)
        gap = rng.uniform(10, 16)
        phase = rng.uniform(0, cycle)
        return [(at, message) for at, message in events if (at + phase) % cycle >= gap]
    if scenario == "heartbeat_gap":
        gap = rng.uniform(6, 11)
        phase = rng.uniform(0, 17)
        return [
            (at, message)
            for at, message in events
            if message != "HEARTBEAT" or (at + phase) % 17 >= gap
        ]
    if scenario == "irregular_delivery":
        batch_period = rng.uniform(0.5, 1.1)
        batches = (
            (ceil(at / batch_period) * batch_period, message) for at, message in events
        )
        return [(at, message) for at, message in batches if at < duration]
    if scenario == "sparse":
        times = takewhile(lambda at: at < duration, count(1.0, rng.uniform(12, 18)))
        return [(at, "HEARTBEAT") for at in times]
    return events


def _sessions() -> dict[str, list[_Session]]:
    training = [_Session(100 + i, _BASELINE_REGIMES[i % 3]) for i in range(15)]
    validation = [_Session(200 + i, _BASELINE_REGIMES[i % 3]) for i in range(6)]
    testing = [
        _Session(300 + i, regime) for i, regime in enumerate(tuple(_REGIMES) * 3)
    ]
    testing.extend(
        _Session(400 + 10 * scenario_index + regime_index, regime, scenario)
        for scenario_index, scenario in enumerate(_SCENARIOS)
        for regime_index, regime in enumerate(_REGIMES)
    )
    return {"train": training, "validation": validation, "test": testing}


def _score(estimator: _Estimator, window: FeatureWindow) -> float:
    score = -float(estimator.score_samples([window.values])[0])
    if not isfinite(score):
        raise ValueError("The anomaly estimator returned a non-finite score")
    return score


def train_synthetic(directory: Path) -> dict[str, Any]:
    """Fit on benign runs, calibrate on separate benign runs, and report test results."""
    import joblib
    import sklearn
    from sklearn.ensemble import IsolationForest

    directory = resolve_runtime_directory(directory)
    directory.mkdir(parents=True, exist_ok=True)
    splits = _sessions()
    training = [
        window.values
        for session in splits["train"]
        for window in session.features()
        if window is not None
    ]
    validation = [
        window
        for session in splits["validation"]
        for window in session.features()
        if window is not None
    ]
    start = perf_counter()
    forest = IsolationForest(
        n_estimators=128, max_samples="auto", random_state=_SEED, n_jobs=1
    )
    forest.fit(training)
    training_seconds = perf_counter() - start
    estimator = cast(_Estimator, forest)
    validation_scores = sorted(_score(estimator, window) for window in validation)
    allowed_false_positives = floor(len(validation_scores) * _VALIDATION_FPR)
    threshold = validation_scores[len(validation_scores) - allowed_false_positives - 1]
    report = _evaluate(estimator, threshold, splits["test"])

    buffer = BytesIO()
    joblib.dump(forest, buffer, compress=3)
    artifact = buffer.getvalue()
    fingerprint = hashlib.sha256(artifact).hexdigest()
    manifest = {
        "schema_version": 1,
        "profile": _PROFILE,
        "feature_schema": FEATURE_SCHEMA,
        "window_seconds": WINDOW_SECONDS,
        "feature_names": list(PROFILE_FEATURES[_PROFILE]),
        "model_version": f"synthetic-if-{fingerprint[:12]}",
        "artifact_sha256": fingerprint,
        "sklearn_version": sklearn.__version__,
        "threshold": threshold,
    }
    report.update(manifest)
    report.update(
        {
            "source": "SENTINEL controlled synthetic observation sessions",
            "dataset": "SENTINEL controlled synthetic observation sessions",
            "algorithm": "Isolation Forest",
            "seed": _SEED,
            "split_runs": {
                key: [session.run_id for session in sessions]
                for key, sessions in splits.items()
            },
            "split_windows": {
                "train": len(training),
                "validation": len(validation),
                "test": len(splits["test"]) * _WINDOWS_PER_RUN,
            },
            "session_manifest": {
                session.run_id: {
                    "seed": session.seed,
                    "regime": session.regime,
                    "scenario": session.scenario,
                    "anomalous": session.is_anomalous,
                }
                for sessions in splits.values()
                for session in sessions
            },
            "validation_false_positive_target": _VALIDATION_FPR,
            "validation_false_positive_rate": (
                sum(score > threshold for score in validation_scores)
                / len(validation_scores)
            ),
            "training_seconds": training_seconds,
            "artifact_bytes": len(artifact),
            "limitations": (
                "Controlled synthetic timing and availability changes. "
                "No measurements of signed SITL or field detection performance."
            ),
        }
    )
    _atomic_write(directory / "synthetic-anomaly.joblib", artifact)
    _atomic_write(directory / "synthetic-metrics.json", _json_bytes(report))
    _atomic_write(directory / "synthetic-anomaly.json", _json_bytes(manifest))
    return report


def _evaluate(
    estimator: _Estimator, threshold: float, sessions: list[_Session]
) -> dict[str, Any]:
    from sklearn.metrics import (
        auc,
        average_precision_score,
        classification_report,
        precision_recall_curve,
    )

    labels: list[bool] = []
    scores: list[float] = []
    latencies: list[float] = []
    findings: list[_Finding] = []
    per_scenario: dict[str, dict[str, int]] = {}
    runs: list[dict[str, object]] = []
    for session in sessions:
        raw = _WINDOWS_PER_RUN
        scored = detected = 0
        for window in session.features():
            if window is None:
                findings.append(_Finding(session.is_anomalous, False, None))
                continue
            start = perf_counter()
            score = _score(estimator, window)
            latency = (perf_counter() - start) * 1000
            latencies.append(latency)
            labels.append(session.is_anomalous)
            scores.append(score)
            alert = score > threshold
            findings.append(_Finding(session.is_anomalous, False, alert, latency))
            scored += 1
            detected += alert
        summary = per_scenario.setdefault(
            session.scenario,
            {
                "sessions": 0,
                "detected_sessions": 0,
                "windows": 0,
                "scored_windows": 0,
                "detected_windows": 0,
            },
        )
        summary["sessions"] += 1
        summary["detected_sessions"] += detected > 0
        summary["windows"] += raw
        summary["scored_windows"] += scored
        summary["detected_windows"] += detected
        runs.append(
            {
                "run_id": session.run_id,
                "regime": session.regime,
                "scenario": session.scenario,
                "known_anomalous": session.is_anomalous,
                "windows": raw,
                "scored_windows": scored,
                "detected_windows": detected,
            }
        )

    predictions = [score > threshold for score in scores]
    metrics = _binary_metrics(labels, predictions)
    details = classification_report(
        labels,
        predictions,
        target_names=["benign", "anomalous"],
        output_dict=True,
        zero_division=0,
    )
    raw_windows = len(sessions) * _WINDOWS_PER_RUN
    precision_curve, recall_curve, _ = precision_recall_curve(labels, scores)
    mixed_benchmark = _compare_findings(findings)
    return {
        "metrics": {
            **metrics,
            "macro_f1": details["macro avg"]["f1-score"],
            "weighted_f1": details["weighted avg"]["f1-score"],
            "class_metrics": {key: details[key] for key in ("benign", "anomalous")},
            "pr_auc": float(auc(recall_curve, precision_curve)),
            "average_precision": float(average_precision_score(labels, scores)),
            "coverage": len(labels) / raw_windows,
            "abstained": raw_windows - len(labels),
            "recall_including_unscored": (
                sum(
                    label and decision
                    for label, decision in zip(labels, predictions, strict=True)
                )
                / sum(finding.known_anomalous for finding in findings)
            ),
            "scored_windows": len(labels),
            "unscored_windows": raw_windows - len(labels),
        },
        "inference_latency_ms": _latency_summary(latencies),
        "test_sessions": runs,
        "per_scenario": per_scenario,
        "comparison": mixed_benchmark,
    }


def _binary_metrics(
    labels: Sequence[bool], predictions: Sequence[bool | None]
) -> dict[str, Any]:
    """Count end-to-end abstentions as no alert and report them separately."""
    counts = {(a, b): 0 for a in (False, True) for b in (False, True)}
    for label, prediction in zip(labels, predictions, strict=True):
        counts[label, prediction is True] += 1
    tn, fp, fn, tp = counts.values()
    covered = sum(prediction is not None for prediction in predictions)
    return {
        "accuracy": (tp + tn) / len(labels),
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "recall": tp / (tp + fn),
        "f1": 2 * tp / (2 * tp + fp + fn),
        "false_positive_rate": fp / (fp + tn),
        "false_negative_rate": fn / (fn + tp),
        "confusion_matrix": [[tn, fp], [fn, tp]],
        "coverage": covered / len(labels),
        "abstained": len(labels) - covered,
    }


def _latency_summary(latencies: list[float]) -> dict[str, float]:
    return {
        "p50": median(latencies),
        "p95": sorted(latencies)[ceil(len(latencies) * 0.95) - 1],
    }


def _compare_findings(windows: list[_Finding]) -> dict[str, Any]:
    # Preassigned sanitized outcomes exercise policy composition. The transport
    # verifier itself is covered by the existing defensive regression tests.
    fixture_outcomes = {
        "signature_invalid": True,
        "replayed_timestamp": True,
        "tls_handshake_failed": True,
        "gateway_not_authorized": True,
        "verified": False,
        "authorized": False,
        "duplicate_receipt": False,
        "healthy_connection": False,
    }
    records = [
        *windows,
        *(_Finding(flag, flag, None) for flag in fixture_outcomes.values()),
    ]
    labels = [record.known_anomalous for record in records]
    decisions: dict[str, list[bool | None]] = {
        "rule_only": [],
        "ml_only": [],
        "hybrid": [],
    }
    timings: dict[str, list[float]] = {method: [] for method in decisions}
    for record in records:
        at = perf_counter()
        decisions["rule_only"].append(record.rule_alert)
        timings["rule_only"].append((perf_counter() - at) * 1000)
        at = perf_counter()
        decisions["ml_only"].append(record.model_alert)
        timings["ml_only"].append(
            record.model_latency_ms + (perf_counter() - at) * 1000
        )
        at = perf_counter()
        decisions["hybrid"].append(record.rule_alert or record.model_alert is True)
        timings["hybrid"].append(record.model_latency_ms + (perf_counter() - at) * 1000)
    return {
        **{
            method: {
                **_binary_metrics(labels, predictions),
                "decision_latency_ms": _latency_summary(timings[method]),
            }
            for method, predictions in decisions.items()
        },
        "observation_windows": len(windows),
        "deterministic_fixture_outcomes": fixture_outcomes,
        "scope": (
            "Same held-out observation windows and preset sanitized rule outcomes. "
            "Observation windows contain no deterministic rejection signal. Rule outcomes "
            "test decision composition only. Latency is for post-input scoring and decision."
        ),
    }


def load_anomaly_model(directory: Path, profile: str) -> AnomalyModel | None:
    """Load only the configured local artifact for the requested source profile."""
    names = PROFILE_FEATURES.get(profile)
    if names is None:
        return None
    try:
        directory = resolve_runtime_directory(directory)
        manifest_file = directory / f"{profile}-anomaly.json"
        artifact_file = directory / f"{profile}-anomaly.joblib"
        if manifest_file.is_symlink() or artifact_file.is_symlink():
            return None
        with manifest_file.open("rb") as stream:
            document = stream.read(_MAX_MANIFEST_BYTES + 1)
        if len(document) > _MAX_MANIFEST_BYTES:
            return None
        info = json.loads(document)
        if not isinstance(info, dict):
            return None
        threshold = info.get("threshold")
        version = info.get("model_version")
        if (
            info.get("schema_version") != 1
            or info.get("profile") != profile
            or info.get("feature_schema") != FEATURE_SCHEMA
            or info.get("window_seconds") != WINDOW_SECONDS
            or info.get("feature_names") != list(names)
            or isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not isfinite(threshold)
            or not 0 < threshold < 1
            or not isinstance(version, str)
            or not version
            or len(version) > 100
        ):
            return None
        with artifact_file.open("rb") as stream:
            artifact = stream.read(_MAX_ARTIFACT_BYTES + 1)
        if len(artifact) > _MAX_ARTIFACT_BYTES or hashlib.sha256(
            artifact
        ).hexdigest() != info.get("artifact_sha256"):
            return None

        import joblib
        import sklearn
        from sklearn.ensemble import IsolationForest

        if info.get("sklearn_version") != sklearn.__version__:
            return None
        estimator = joblib.load(BytesIO(artifact))
        if not isinstance(
            estimator, IsolationForest
        ) or estimator.n_features_in_ != len(names):
            return None
        return AnomalyModel(
            version, profile, float(threshold), cast(_Estimator, estimator)
        )
    except Exception:
        # An unavailable or broken optional artifact does not affect intake.
        return None


def _json_bytes(document: dict[str, Any]) -> bytes:
    return (
        json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode()


def _atomic_write(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
        except OSError:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Absolute trusted local model directory outside the checkout and OneDrive",
    )
    args = parser.parse_args()
    try:
        report = train_synthetic(args.output)
    except (ImportError, OSError, ValueError) as error:
        parser.error(str(error))
    print(
        json.dumps(
            {"model_version": report["model_version"], "metrics": report["metrics"]},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
