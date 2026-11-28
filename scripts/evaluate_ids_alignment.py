"""Evaluate installed SENTINEL detectors on held-out observations and sanitized events."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random
from sqlite3 import Connection
from tempfile import TemporaryDirectory
from time import perf_counter

from sentinel_uav.database import initialize_database, open_database, write_transaction
from sentinel_uav.ids import IdsMonitor
from sentinel_uav.ml.anomaly import _binary_metrics, load_anomaly_model
from sentinel_uav.ml.features import WINDOW_SECONDS
from sentinel_uav.telemetry.store import MIGRATIONS, _utc_string

START = datetime(2026, 1, 1, tzinfo=UTC)
MESSAGES = ("HEARTBEAT", "GLOBAL_POSITION_INT", "SYS_STATUS")
REPLICATES = 4


@dataclass(frozen=True)
class Scenario:
    name: str
    positive: bool
    expected: str
    traffic: str = "steady"
    event: str | None = None


SCENARIOS = (
    Scenario("routine", False, "no alert"),
    Scenario("legitimate_bursts", False, "no alert", "bursty"),
    Scenario("legitimate_power_mix", False, "no alert", "power_mix"),
    Scenario("legitimate_low_volume", False, "no alert", "sparse"),
    Scenario("orderly_close", False, "informational close", event="gateway_connection_closed"),
    Scenario("duplicate_receipt", False, "idempotent receipt", event="duplicate_receipt"),
    Scenario("identity_denial", True, "rule alert", event="gateway_not_authorized"),
    Scenario("certificate_denial", True, "rule alert", event="tls_handshake_failed"),
    Scenario("integrity_denial", True, "rule alert", event="signature_invalid"),
    Scenario("freshness_denial", True, "rule alert", event="replayed_timestamp"),
    Scenario("high_cadence", True, "advisory", "rapid"),
    Scenario("heartbeat_interruption", True, "advisory", "heartbeat_gap"),
    Scenario("irregular_delivery", True, "advisory", "batches"),
    Scenario("position_only", True, "advisory", "position_only"),
    Scenario("sparse_interruption", True, "insufficient ML input", "sparse"),
    Scenario("total_silence", True, "no observable ML input", "silent"),
    Scenario("cadence_and_denial", True, "rule alert and advisory", "rapid", "run_mismatch"),
)


def observations(traffic: str, seed: int) -> list[tuple[float, str]]:
    """Make normalized timestamp traces using a scheduler independent of training."""
    rng = Random(seed)
    if traffic == "silent":
        return []
    if traffic == "sparse":
        return [(rng.uniform(i, i + 1), MESSAGES[i % 3]) for i in range(0, WINDOW_SECONDS, 6)]
    periods = {
        "power_mix": (0.53, 0.67, 0.25),
        "rapid": (0.15, 0.12, 0.16),
    }.get(traffic, (0.33, 0.32, 0.35))
    rows: list[tuple[float, str]] = []
    for kind, period in zip(MESSAGES, periods, strict=True):
        if traffic == "position_only" and kind != "GLOBAL_POSITION_INT":
            continue
        period *= rng.uniform(0.88, 1.12)
        at = rng.uniform(0, period)
        while at < WINDOW_SECONDS:
            if traffic != "heartbeat_gap" or kind != "HEARTBEAT" or not 3 <= at < 22:
                delivered = at
                if traffic == "batches":
                    delivered = int(at) + rng.uniform(0.75, 0.80)
                elif traffic == "bursty" and 8 <= at < 15:
                    delivered += rng.uniform(0, 0.35)
                rows.append((delivered, kind))
            at += period * rng.triangular(0.72, 1.40, 0.98)
    return sorted(rows)


def seed_case(db: Connection, run: str, scenario: Scenario, seed: int) -> int:
    """Load post-intake fixture evidence into a disposable database."""
    fingerprint = f"{seed:064x}"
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
    rows = observations(scenario.traffic, seed)
    for sequence, (offset, kind) in enumerate(rows, start=1):
        cursor = db.execute(
            """INSERT INTO telemetry_observations
               (run_id, message_type, received_at_utc, system_id, component_id,
                mavlink_version, frame_length, authentication)
               VALUES (?, ?, ?, 1, 1, 2, 32, 'unverified')""",
            (run, kind, _utc_string(START + timedelta(seconds=offset))),
        )
        db.execute(
            "INSERT INTO secure_observations VALUES (?, ?, ?, NULL)",
            (run, sequence, cursor.lastrowid),
        )
    if scenario.event is not None:
        db.execute(
            "INSERT INTO security_events (at_utc, reason, fingerprint, run_id) VALUES (?, ?, ?, ?)",
            (_utc_string(START + timedelta(seconds=29)), scenario.event, fingerprint, run),
        )
    return len(rows)


def evaluate(runtime: Path, models: Path) -> dict[str, object]:
    model = load_anomaly_model(models, "synthetic")
    if model is None:
        raise ValueError("A compatible trusted synthetic model is required")
    initialize_database(runtime, migrations=MIGRATIONS)
    cases: dict[str, tuple[Scenario, int]] = {}
    with open_database(runtime) as db, write_transaction(db):
        for scenario in SCENARIOS:
            for replicate in range(REPLICATES):
                run = f"{scenario.name}-{replicate + 1}"
                # Reserve a separate seed range from the fit, calibration and original holdout.
                count = seed_case(db, run, scenario, 9200 + len(cases))
                cases[run] = (scenario, count)

    with open_database(runtime) as db:
        started = perf_counter()
        rules = dict(db.execute("SELECT uav_id, kind FROM monitoring_alerts"))
        rule_query_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        now = START + timedelta(seconds=62)
        IdsMonitor(runtime, models).poll(now, lambda _run: True)
        scoring_batch_ms = (perf_counter() - started) * 1000
        assessments = {
            run: (status, score)
            for run, status, score in db.execute("SELECT run_id, status, score FROM ids_assessments")
        }
        anomaly_alerts = {
            uav_id for (uav_id,) in db.execute("SELECT uav_id FROM all_monitoring_alerts WHERE source = 'ml'")
        }
        decisions: dict[str, list[bool | None]] = {key: [] for key in ("rules", "ml", "hybrid")}
        details: list[dict[str, object]] = []
        labels: list[bool] = []
        for run, (scenario, count) in cases.items():
            status, score = assessments.get(run, ("unobserved", None))
            rule = run in rules
            ml = run in anomaly_alerts if score is not None else None
            if (status == "anomaly") != (ml is True):
                raise RuntimeError(f"Assessment and published alert disagree for {run}")
            hybrid = True if rule else ml
            labels.append(scenario.positive)
            for key, value in zip(decisions, (rule, ml, hybrid), strict=True):
                decisions[key].append(value)
            details.append({
                "id": run, "label": scenario.positive, "expected": scenario.expected,
                "count": count, "rule": rules.get(run), "ml_status": status,
                "score": score, "hybrid": hybrid,
            })
        before = db.execute("SELECT id, assessed_at FROM ids_assessments ORDER BY id").fetchall()
        IdsMonitor(runtime, models).poll(now, lambda _run: True)
        after = db.execute("SELECT id, assessed_at FROM ids_assessments ORDER BY id").fetchall()
        if before != after:
            raise RuntimeError("Restart changed the existing assessment population")
    return {
        "model": model.version, "threshold": model.threshold, "cases": details,
        "comparison": {key: _binary_metrics(labels, values) for key, values in decisions.items()},
        "statuses": Counter(case["ml_status"] for case in details),
        "rule_query_ms": rule_query_ms, "scoring_batch_ms_including_load": scoring_batch_ms,
        "restart_kept_assessments": len(before),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-dir", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="sentinel-alignment-") as runtime:
        report = evaluate(Path(runtime), args.models_dir)
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
