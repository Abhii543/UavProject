from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sentinel_uav.ml.anomaly import (
    load_anomaly_model,
    synthetic_schedule,
    train_synthetic,
)
from sentinel_uav.ml.features import PROFILE_FEATURES, WindowObservation, extract_window

START = datetime(2026, 11, 1, tzinfo=UTC)


def test_window_features_are_scoped_and_use_profile_specific_units() -> None:
    samples = [
        WindowObservation(
            START + timedelta(seconds=i),
            "HEARTBEAT" if i % 2 else "GLOBAL_POSITION_INT",
            40,
        )
        for i in range(10)
    ]
    samples.extend(
        (
            WindowObservation(START - timedelta(seconds=1), "HEARTBEAT", 200),
            WindowObservation(START + timedelta(seconds=30), "HEARTBEAT", 200),
        )
    )
    synthetic = extract_window("synthetic", START, list(reversed(samples)))
    signed = extract_window("sitl-signed", START, samples)
    assert synthetic is not None and signed is not None
    assert synthetic.observation_count == 10
    assert synthetic.end == START + timedelta(seconds=30)
    features = dict(zip(synthetic.names, synthetic.values, strict=True))
    assert features["message_rate_hz"] == pytest.approx(10 / 30)
    assert features["heartbeat_rate_hz"] == pytest.approx(5 / 30)
    assert features["median_interarrival_ms"] == 1000
    assert features["max_observed_heartbeat_gap_s"] == 21
    assert "mean_signed_frame_bytes" not in features
    assert (
        dict(zip(signed.names, signed.values, strict=True))["mean_signed_frame_bytes"]
        == 40
    )
    assert extract_window("dataset-replay", START, samples) is None
    assert extract_window("synthetic", START, samples[:2]) is None


def test_missing_signed_length_has_no_synthetic_dependency() -> None:
    observations = [
        WindowObservation(START + timedelta(seconds=i), "GLOBAL_POSITION_INT")
        for i in range(12)
    ]
    synthetic = extract_window("synthetic", START, observations)
    assert synthetic is not None
    assert synthetic.values[synthetic.names.index("heartbeat_rate_hz")] == 0
    assert extract_window("sitl-signed", START, observations) is None


def test_synthetic_schedules_are_reproducible_variable_and_bounded() -> None:
    schedule = synthetic_schedule(123, windows=2)
    assert schedule == synthetic_schedule(123, windows=2)
    assert schedule != synthetic_schedule(124, windows=2)
    assert set(message for _, message in schedule) == {
        "HEARTBEAT",
        "GLOBAL_POSITION_INT",
        "SYS_STATUS",
    }
    assert all(0 <= offset < 60 for offset, _ in schedule)
    assert schedule == tuple(sorted(schedule))
    assert (
        len(
            {
                round(following[0] - current[0], 3)
                for current, following in zip(schedule, schedule[1:])
            }
        )
        > 20
    )
    interruption = synthetic_schedule(123, "interruption", windows=2)
    assert 16 < len(interruption) < len(schedule)
    with pytest.raises(ValueError, match="scenario"):
        synthetic_schedule(123, "unknown")


def test_training_uses_disjoint_whole_runs_and_scores_real_holdouts(
    tmp_path: Path,
) -> None:
    pytest.importorskip("sklearn")
    pytest.importorskip("joblib")
    report = train_synthetic(tmp_path)
    groups = [set(report["split_runs"][key]) for key in ("train", "validation", "test")]
    assert all(groups)
    assert sum(map(len, groups)) == len(set.union(*groups))
    assert set(report["per_scenario"]) >= {"benign", "interruption", "heartbeat_gap"}
    assert report["metrics"]["coverage"] < 1
    assert report["metrics"]["abstained"] == report["metrics"]["unscored_windows"]
    assert 0 <= report["metrics"]["average_precision"] <= 1
    assert report["metrics"]["confusion_matrix"][1][1] > 0
    assert report["metrics"]["confusion_matrix"][0][0] > 0
    assert 0 <= report["validation_false_positive_rate"] <= 0.05
    assert report["feature_names"] == list(PROFILE_FEATURES["synthetic"])
    assert report["schema_version"] == 1 and report["profile"] == "synthetic"
    comparison = report["comparison"]
    assert comparison["rule_only"]["coverage"] == 1
    assert comparison["ml_only"]["coverage"] < 1
    assert comparison["hybrid"]["confusion_matrix"][1][1] == (
        comparison["ml_only"]["confusion_matrix"][1][1] + 4
    )
    model = load_anomaly_model(tmp_path, "synthetic")
    assert model is not None and model.version == report["model_version"]
    observations = [
        WindowObservation(START + timedelta(seconds=at), message)
        for at, message in synthetic_schedule(17, windows=1)
    ]
    synthetic = extract_window("synthetic", START, observations)
    assert synthetic is not None
    assert 0 < model.score(synthetic) < 1
    assert load_anomaly_model(tmp_path, "sitl-signed") is None

    (tmp_path / "synthetic-anomaly.joblib").write_bytes(b"damaged model")
    assert load_anomaly_model(tmp_path, "synthetic") is None
