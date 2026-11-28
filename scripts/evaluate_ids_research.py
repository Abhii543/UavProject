"""Evaluate frozen SENTINEL detection and experimental window lengths on local fixtures."""

import argparse
import json
import platform
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain
from math import ceil, sin, sqrt
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import sklearn
from evaluate_ids_alignment import MESSAGES, START
from sklearn.ensemble import IsolationForest

from sentinel_uav.database import initialize_database, open_database, write_transaction
from sentinel_uav.ids import _LATE_GRACE, IdsMonitor
from sentinel_uav.ml.anomaly import _binary_metrics, load_anomaly_model
from sentinel_uav.ml.features import (
    WINDOW_SECONDS,
    FeatureWindow,
    WindowObservation,
    extract_window,
)
from sentinel_uav.telemetry.store import MIGRATIONS, _utc_string

DURATION = 180
REPLICATES = 10
TEST_SEED = 53000
FIT_SEED = 51000
CALIBRATION_SEED = 52000
SETTLEMENT = _LATE_GRACE.total_seconds()
METHODS = ("rules", "ml", "hybrid")


@dataclass(frozen=True)
class Scenario:
    name: str
    visibility: str = "benign"
    event: str | None = None


SCENARIOS = (
    Scenario("routine"),
    Scenario("changing_mix"),
    Scenario("delivery_jitter"),
    Scenario("legitimate_pause"),
    Scenario("low_volume_mode"),
    Scenario("sparse_healthy"),
    Scenario("orderly_close", event="gateway_connection_closed"),
    Scenario("ordinary_retry", event="duplicate_receipt"),
    Scenario("denial_evidence", "rule", "gateway_not_authorized"),
    Scenario("sustained_heartbeat_loss", "cadence"),
    Scenario("intermittent_delivery", "cadence"),
    Scenario("persistent_faster_cadence", "cadence"),
    Scenario("position_only", "cadence"),
    Scenario("sparse_interruption", "potentially insufficient"),
    Scenario("empty_session", "unobservable"),
    Scenario("combined_evidence", "both", "gateway_not_authorized"),
)


@dataclass(frozen=True)
class Session:
    scenario: Scenario
    seed: int
    onset: float | None
    event_at: float | None
    rows: list[tuple[float, str]]

    @property
    def name(self) -> str:
        return f"fixture-{self.seed}"

    def targeted(self, left: int, right: int) -> bool:
        if self.onset is None:
            return False
        if self.scenario.visibility == "rule":
            return left <= self.onset < right
        return right > self.onset


def make_session(scenario: Scenario, seed: int) -> Session:
    """Generate continuous normalized observations with per-stream parameters."""
    rng = Random(seed)
    name = scenario.name
    onset = round(rng.uniform(60, 115), 6) if scenario.visibility != "benign" else None
    event_at = (
        (onset if onset is not None else rng.uniform(75, 150))
        if scenario.event
        else None
    )
    change_at = onset if onset is not None else rng.uniform(45, 95)
    if name == "empty_session":
        return Session(scenario, seed, 0.0, event_at, [])

    rows: list[tuple[float, str]] = []
    amplitude = rng.uniform(0.06, 0.22)
    jitter = rng.uniform(0.08, 0.22)
    pause = rng.uniform(2, 7)
    sparse_period = rng.uniform(6.5, 9.5)
    for kind in MESSAGES:
        base = rng.uniform(0.25, 0.44)
        frequency = rng.uniform(30, 80)
        phase = rng.uniform(0, frequency)
        at = rng.uniform(0, base)
        while at < DURATION:
            period = base
            delivered = at
            keep = rng.random() > 0.02
            if name == "delivery_jitter" and int(at) % 21 in {4, 5, 6}:
                delivered += rng.uniform(0.08, 0.50)
            if at >= change_at:
                match name:
                    case "changing_mix":
                        period *= 0.55 if kind == "SYS_STATUS" else 1.55
                    case "legitimate_pause":
                        keep &= at >= change_at + pause
                    case "low_volume_mode":
                        period *= 2.4
                    case "sparse_healthy" | "sparse_interruption":
                        period = sparse_period
                        keep &= kind == "HEARTBEAT"
                    case "sustained_heartbeat_loss" | "combined_evidence":
                        keep &= kind != "HEARTBEAT"
                    case "intermittent_delivery":
                        delivered = ceil(at / 0.85) * 0.85 + rng.uniform(0, 0.03)
                    case "persistent_faster_cadence":
                        period *= 0.55
                    case "position_only":
                        keep &= kind == "GLOBAL_POSITION_INT"
            if name == "orderly_close" and event_at is not None and at >= event_at:
                break
            if keep and delivered < DURATION:
                # Match SQLite fixture precision and prevent rounding across the final edge.
                rows.append((min(round(delivered, 6), DURATION - 0.000001), kind))
            at += (
                period
                * (1 + amplitude * sin((at + phase) / frequency * 6.283185307))
                * (rng.uniform(1 - jitter, 1 + jitter))
            )
    return Session(scenario, seed, onset, event_at, sorted(rows))


def seed_session(db: sqlite3.Connection, session: Session) -> None:
    """Write only disposable post-intake observations and sanitized outcomes."""
    run = session.name
    fingerprint = f"{session.seed:064x}"
    db.execute("INSERT INTO uavs VALUES (?, ?)", (run, run))
    db.execute(
        """INSERT INTO gateway_registrations
           (gateway_id, uav_id, fingerprint, profile, expires_at_utc, system_id,
            component_id, link_id) VALUES (?, ?, ?, 'synthetic', ?, 1, 1, 1)""",
        (run, run, fingerprint, _utc_string(START + timedelta(days=1))),
    )
    db.execute(
        "INSERT INTO simulation_runs VALUES (?, ?, 'synthetic', 1, 1, ?, NULL)",
        (run, run, _utc_string(START)),
    )
    db.execute(
        """INSERT INTO secure_runs (run_id, gateway_id, fingerprint, profile)
           VALUES (?, ?, ?, 'synthetic')""",
        (run, run, fingerprint),
    )
    for sequence, (at, kind) in enumerate(session.rows, start=1):
        cursor = db.execute(
            """INSERT INTO telemetry_observations
               (run_id, message_type, received_at_utc, system_id, component_id,
                mavlink_version, frame_length, authentication)
               VALUES (?, ?, ?, 1, 1, 2, 32, 'unverified')""",
            (run, kind, _utc_string(START + timedelta(seconds=at))),
        )
        db.execute(
            "INSERT INTO secure_observations VALUES (?, ?, ?, NULL)",
            (run, sequence, cursor.lastrowid),
        )
    if session.event_at is not None:
        db.execute(
            "INSERT INTO security_events (at_utc, reason, fingerprint, run_id) VALUES (?, ?, ?, ?)",
            (
                _utc_string(START + timedelta(seconds=session.event_at)),
                session.scenario.event,
                fingerprint,
                run,
            ),
        )


@dataclass(frozen=True)
class Window:
    left: int
    right: int
    targeted: bool
    ml_status: str
    ml_score: float | None
    rule_times: tuple[float, ...] = ()

    def decisions(self) -> tuple[bool, bool | None, bool | None]:
        ml = None if self.ml_score is None else self.ml_status == "anomaly"
        return bool(self.rule_times), ml, True if self.rule_times else ml


@dataclass(frozen=True)
class Outcome:
    session: Session
    windows: list[Window]
    rule_alerts: list[tuple[float, str, str]]

    @property
    def eligible(self) -> list[Window]:
        return [w for w in self.windows if self.session.onset is None or w.targeted]

    def decisions(self) -> tuple[bool | None, ...]:
        return tuple(
            True if True in values else False if False in values else None
            for values in zip(*(w.decisions() for w in self.eligible), strict=True)
        )

    def delays(self) -> dict[str, float | None]:
        onset = self.session.onset
        if onset is None:
            return dict.fromkeys(METHODS)
        rule = min(
            chain.from_iterable(w.rule_times for w in self.eligible), default=None
        )
        ml = min(
            (w.right + SETTLEMENT for w in self.eligible if w.ml_status == "anomaly"),
            default=None,
        )
        delays = [at - onset for at in (rule, ml) if at is not None]
        return {
            "rules": None if rule is None else rule - onset,
            "ml": None if ml is None else ml - onset,
            "hybrid": min(delays, default=None),
        }


def frozen_outcomes(
    runtime: Path, models: Path, sessions: list[Session]
) -> list[Outcome]:
    initialize_database(runtime, migrations=MIGRATIONS)
    with open_database(runtime) as db, write_transaction(db):
        for session in sessions:
            seed_session(db, session)

    # All six windows have settled at this virtual instant. This is batch replay.
    monitor = IdsMonitor(runtime, models)
    monitor.poll(START + timedelta(seconds=DURATION + SETTLEMENT), lambda _run: True)
    results = []
    with open_database(runtime) as db:
        for session in sessions:
            rules = [
                ((datetime.fromisoformat(at) - START).total_seconds(), kind, severity)
                for at, kind, severity in db.execute(
                    "SELECT first_seen_at, kind, severity FROM monitoring_alerts WHERE uav_id = ?",
                    (session.name,),
                )
            ]
            assessments = {
                int((datetime.fromisoformat(at) - START).total_seconds()): (
                    status,
                    score,
                )
                for at, status, score in db.execute(
                    "SELECT window_start, status, score FROM ids_assessments WHERE run_id = ?",
                    (session.name,),
                )
            }
            occupied = {
                int(at // WINDOW_SECONDS) * WINDOW_SECONDS for at, _ in session.rows
            }
            if set(assessments) != occupied:
                raise ValueError(f"Assessment windows differ from observations for {session.name}")
            episodes = db.execute(
                "SELECT COALESCE(sum(occurrences), 0) FROM all_monitoring_alerts "
                "WHERE source = 'ml' AND uav_id = ?",
                (session.name,),
            ).fetchone()[0]
            if episodes != sum(
                status == "anomaly" for status, _ in assessments.values()
            ):
                raise ValueError(f"Published episode counts differ for {session.name}")
            windows = []
            for left in range(0, DURATION, WINDOW_SECONDS):
                right = left + WINDOW_SECONDS
                status, score = assessments.get(left, ("empty", None))
                windows.append(
                    Window(
                        left,
                        right,
                        session.targeted(left, right),
                        status,
                        score,
                        tuple(at for at, _, _ in rules if left <= at < right),
                    )
                )
            results.append(Outcome(session, windows, rules))
    if monitor.state("synthetic") != "healthy":
        raise ValueError("Frozen synthetic scorer did not stay available")
    return results


def session_features(session: Session, seconds: int) -> list[FeatureWindow | None]:
    windows: list[list[WindowObservation]] = [[] for _ in range(DURATION // seconds)]
    for at, kind in session.rows:
        windows[int(at // seconds)].append(
            WindowObservation(START + timedelta(seconds=at), kind)
        )
    # Scope the duration override to the research process. Use identical formulas and minimum counts.
    with patch("sentinel_uav.ml.features.WINDOW_SECONDS", seconds):
        return [
            extract_window(
                "synthetic", START + timedelta(seconds=index * seconds), rows
            )
            for index, rows in enumerate(windows)
        ]


def window_experiment(frozen: list[Outcome], seconds: int) -> dict[str, Any]:
    benign = [s for s in SCENARIOS if s.visibility == "benign"]
    fit = [make_session(benign[i % len(benign)], FIT_SEED + i) for i in range(24)]
    calibration = [
        make_session(benign[i % len(benign)], CALIBRATION_SEED + i) for i in range(16)
    ]
    train_values = [
        w.values for s in fit for w in session_features(s, seconds) if w is not None
    ]
    calibration_values = [
        w.values
        for s in calibration
        for w in session_features(s, seconds)
        if w is not None
    ]
    estimator = IsolationForest(
        n_estimators=128, max_samples="auto", random_state=42, n_jobs=1
    )
    estimator.fit(train_values)
    scores = sorted(
        float(-score) for score in estimator.score_samples(calibration_values)
    )
    threshold = scores[len(scores) - len(scores) // 20 - 1]
    results = []
    for outcome in frozen:
        session = outcome.session
        features = session_features(session, seconds)
        values = [w.values for w in features if w is not None]
        scored = iter(estimator.score_samples(values) if values else ())
        windows = []
        for index, feature in enumerate(features):
            left, right = index * seconds, (index + 1) * seconds
            if feature is None:
                status = "unscored"
                score = None
            else:
                score = float(-next(scored))
                status = "anomaly" if score > threshold else "normal"
            if seconds == WINDOW_SECONDS and (score is None) != (
                outcome.windows[index].ml_score is None
            ):
                raise ValueError(
                    f"Research extraction and runtime score availability differ for {session.name}"
                )
            windows.append(
                Window(
                    left,
                    right,
                    session.targeted(left, right),
                    status,
                    score,
                    tuple(at for at, _, _ in outcome.rule_alerts if left <= at < right),
                )
            )
        results.append(Outcome(session, windows, outcome.rule_alerts))
    return {
        "fit_sessions": len(fit),
        "fit_windows": len(train_values),
        "calibration_sessions": len(calibration),
        "calibration_windows": len(scores),
        "calibration_alerts": sum(score > threshold for score in scores),
        "threshold": threshold,
        "results": summarize(results),
    }


def wilson(count: int, total: int) -> tuple[float, float]:
    z = 1.95996398454
    p = count / total
    center = p + z * z / (2 * total)
    radius = z * sqrt((p * (1 - p) + z * z / (4 * total)) / total)
    denominator = 1 + z * z / total
    return max(0.0, (center - radius) / denominator), min(
        1.0, (center + radius) / denominator
    )


def summarize(outcomes: list[Outcome]) -> dict[str, Any]:
    session_labels = [o.session.onset is not None for o in outcomes]
    window_labels = [w.targeted for o in outcomes for w in o.windows]
    session_metrics = {}
    window_metrics = {}
    latency = {}
    for index, method in enumerate(METHODS):
        sessions = [o.decisions()[index] for o in outcomes]
        windows = [w.decisions()[index] for o in outcomes for w in o.windows]
        report = _binary_metrics(session_labels, sessions)
        (tn, fp), (fn, tp) = report["confusion_matrix"]
        report["recall_ci_95"] = wilson(tp, tp + fn)
        report["fpr_ci_95"] = wilson(fp, fp + tn)
        session_metrics[method] = report
        window_metrics[method] = _binary_metrics(window_labels, windows)
        delays = sorted(
            delay for o in outcomes if (delay := o.delays()[method]) is not None
        )
        if len(delays) != tp or (delays and delays[0] < 0):
            raise ValueError(f"Inconsistent true-positive latency count for {method}")
        latency[method] = {
            "n": len(delays),
            "median_s": median(delays) if delays else None,
            "p95_s": delays[ceil(len(delays) * 0.95) - 1] if delays else None,
        }
    return {
        "sessions": session_metrics,
        "windows": window_metrics,
        "latency_from_onset_s": latency,
        "window_statuses": {
            label: {
                status: sum(w.ml_status == status for w in rows)
                for status in sorted({w.ml_status for w in rows})
            }
            for label, rows in {
                "benign": [
                    w for o in outcomes if o.session.onset is None for w in o.windows
                ],
                "positive": [w for o in outcomes for w in o.windows if w.targeted],
                "other": [
                    w
                    for o in outcomes
                    if o.session.onset is not None
                    for w in o.windows
                    if not w.targeted
                ],
            }.items()
        },
        "cases": [
            {
                "id": o.session.name,
                "scenario": o.session.scenario.name,
                "seed": o.session.seed,
                "visibility": o.session.scenario.visibility,
                "onset_s": o.session.onset,
                "observations": len(o.session.rows),
                "alerts": o.rule_alerts,
                "outcomes": dict(zip(METHODS, o.decisions(), strict=True)),
                "latency_s": o.delays(),
                "windows": [
                    {
                        "start_s": w.left,
                        "targeted": w.targeted,
                        "status": w.ml_status,
                        "score": w.ml_score,
                        "rule": bool(w.rule_times),
                    }
                    for w in o.windows
                ],
            }
            for o in outcomes
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-dir", required=True, type=Path)
    args = parser.parse_args()
    model = load_anomaly_model(args.models_dir, "synthetic")
    if model is None:
        parser.error("A compatible trusted synthetic model is required")
    sessions = [
        make_session(scenario, TEST_SEED + index * REPLICATES + replicate)
        for index, scenario in enumerate(SCENARIOS)
        for replicate in range(REPLICATES)
    ]
    with TemporaryDirectory(prefix="sentinel-research-") as runtime:
        frozen = frozen_outcomes(Path(runtime), args.models_dir, sessions)
    report = {
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "sklearn": sklearn.__version__,
        },
        "model": model.version,
        "threshold": model.threshold,
        "session_duration_s": DURATION,
        "total_observations": sum(len(session.rows) for session in sessions),
        "settlement_s": SETTLEMENT,
        "frozen": summarize(frozen),
        "experimental": {
            seconds: window_experiment(frozen, seconds) for seconds in (10, 30, 60)
        },
    }
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
