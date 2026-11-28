"""Build a local advisory model from selected, completed signed SITL runs."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO
from itertools import groupby, islice
from math import ceil
from pathlib import Path
from typing import Any, cast

import joblib
import sklearn
from sklearn.ensemble import IsolationForest

from sentinel_uav.ids import _MAX_WINDOW_OBSERVATIONS
from sentinel_uav.ml.anomaly import _Estimator, _score, load_anomaly_model
from sentinel_uav.ml.features import (
    FEATURE_SCHEMA,
    PROFILE_FEATURES,
    WINDOW_SECONDS,
    FeatureWindow,
    WindowObservation,
    extract_window,
)
from sentinel_uav.runtime import resolve_runtime_directory
from sentinel_uav.secure.pki import _make_directory, _write

PROFILE = "sitl-signed"
WINDOW = timedelta(seconds=WINDOW_SECONDS)


def recorded_windows(db: sqlite3.Connection, run: str) -> list[FeatureWindow]:
    times = db.execute(
        """SELECT r.started_at_utc, r.ended_at_utc
           FROM simulation_runs AS r JOIN secure_runs AS s ON s.run_id = r.id
           WHERE r.id = ? AND r.source = 'sitl' AND s.profile = ?
             AND r.ended_at_utc IS NOT NULL""",
        (run, PROFILE),
    ).fetchone()
    if times is None:
        raise ValueError(f"Select a completed signed SITL run: {run}")
    origin, end = (datetime.fromisoformat(at) for at in times)
    complete = (end - origin) // WINDOW
    receipts = db.execute(
        """SELECT t.received_at_utc, t.message_type, t.frame_length
           FROM secure_observations AS s
           JOIN telemetry_observations AS t ON t.id = s.observation_id AND t.run_id = s.run_id
           WHERE s.run_id = ? AND s.signing_timestamp IS NOT NULL
             AND t.authentication = 'verified'
           ORDER BY t.received_at_utc, t.id""",
        (run,),
    )
    observations = (
        WindowObservation(datetime.fromisoformat(at), kind, length)
        for at, kind, length in receipts
    )
    windows = []
    for offset, samples in groupby(observations, lambda sample: (sample.at - origin) // WINDOW):
        if not 0 <= offset < complete:
            continue
        limited = list(islice(samples, _MAX_WINDOW_OBSERVATIONS + 1))
        if len(limited) > _MAX_WINDOW_OBSERVATIONS:
            continue
        features = extract_window(PROFILE, origin + offset * WINDOW, limited)
        if features is None:
            continue
        values = dict(zip(features.names, features.values, strict=True))
        if values["heartbeat_rate_hz"] >= 0.5 and values["max_observed_heartbeat_gap_s"] <= 5:
            windows.append(features)
    return windows


def train(
    runtime: Path, output: Path, fit: list[str], calibration: list[str],
    holdout: list[str], fit_range: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    selected = fit + calibration + holdout
    if len(selected) != len(set(selected)):
        raise ValueError("Fit, calibration, and holdout must use different runs.")
    if fit_range is not None:
        begin, end = fit_range
        if begin.utcoffset() is None or end.utcoffset() is None or begin >= end:
            raise ValueError("The fit range needs increasing timestamps with time zones.")
    runtime, output = map(resolve_runtime_directory, (runtime, output))
    manifest_path = output / f"{PROFILE}-anomaly.json"
    artifact_path = output / f"{PROFILE}-anomaly.joblib"
    if any(path.exists() or path.is_symlink() for path in (manifest_path, artifact_path)):
        raise FileExistsError("Signed model files already exist. Select a fresh output directory.")
    splits = {"fit": fit, "calibration": calibration, "holdout": holdout}
    database = (runtime / "sentinel.sqlite3").as_uri()
    with closing(sqlite3.connect(f"{database}?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        by_run = {run: recorded_windows(db, run) for run in selected}
    if fit_range is not None:
        by_run[fit[0]] = [
            w for w in by_run[fit[0]] if fit_range[0] <= w.start and w.end <= fit_range[1]
        ]
    windows = {purpose: [w for run in runs for w in by_run[run]] for purpose, runs in splits.items()}
    counts = {purpose: len(group) for purpose, group in windows.items()}
    for purpose, minimum in (("fit", 12), ("calibration", 4), ("holdout", 4)):
        if counts[purpose] < minimum:
            raise ValueError(f"Need at least {minimum} complete, scorable {purpose} windows; found {counts[purpose]}.")

    forest = IsolationForest(n_estimators=128, random_state=123, n_jobs=1)
    forest.fit([window.values for window in windows["fit"]])
    estimator = cast(_Estimator, forest)
    scores = sorted(_score(estimator, window) for window in windows["calibration"])
    threshold = scores[ceil(0.95 * len(scores)) - 1]
    flagged = sum(_score(estimator, window) > threshold for window in windows["holdout"])
    buffer = BytesIO()
    joblib.dump(forest, buffer, compress=3)
    artifact = buffer.getvalue()
    digest = hashlib.sha256(artifact).hexdigest()
    report = {
        "schema_version": 1, "profile": PROFILE, "feature_schema": FEATURE_SCHEMA,
        "window_seconds": WINDOW_SECONDS, "feature_names": list(PROFILE_FEATURES[PROFILE]),
        "model_version": f"signed-sitl-local-{digest[:12]}", "artifact_sha256": digest,
        "sklearn_version": sklearn.__version__, "threshold": threshold,
        "source": "Locally recorded, signature-verified ArduCopter SITL receipts",
        "reference_filter": "Complete 30s windows with at least 0.5 heartbeat/s and no heartbeat gap over 5s.",
        "split_runs": splits, "split_windows": counts, "holdout_flagged": flagged,
        "fit_range": [at.isoformat() for at in fit_range] if fit_range else None,
        "limitations": "Local advisory baseline evaluated on reference runs only; no signed attack labels.",
    }
    _make_directory(output, exists_ok=True)
    _write(artifact_path, artifact)
    try:
        _write(manifest_path, (json.dumps(report, indent=2, allow_nan=False) + "\n").encode())
    except OSError:
        artifact_path.unlink()
        raise
    if load_anomaly_model(output, PROFILE) is None:
        raise RuntimeError("The saved model did not pass the existing signed-profile loader.")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fit-run", required=True, nargs="+")
    parser.add_argument("--calibration-run", required=True, nargs="+")
    parser.add_argument("--holdout-run", required=True, nargs="+")
    parser.add_argument(
        "--fit-range", nargs=2, type=datetime.fromisoformat, metavar=("START", "END"),
        help="Use only complete windows in this interval for the first fit run.",
    )
    args = parser.parse_args()
    try:
        fit_range = tuple(args.fit_range) if args.fit_range else None
        report = train(args.source_runtime, args.output, args.fit_run, args.calibration_run, args.holdout_run, fit_range)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
