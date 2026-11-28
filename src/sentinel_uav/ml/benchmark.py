"""Train and evaluate the offline UAVIDS-2025 classifiers."""

import argparse
import csv
import hashlib
import io
import json
import math
import platform
import random
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

from sentinel_uav.runtime import resolve_runtime_directory

SOURCE = "UAVIDS-2025"
PROFILE = "dataset-replay"
SEED = 42
MD5 = "ec84ed5390d5de42b07e8a011709ff82"
SHA256 = "d50d339f68be7b23f0bf089dd438b20a1835c13182d8641220538121440164d0"
NORMAL = "Normal Traffic"
LABELS = ("Blackhole Attack", "Flooding Attack", NORMAL, "Sybil Attack", "Wormhole Attack")
FEATURES = (
    "FlowDuration/s",
    "TxPackets",
    "RxPackets",
    "LostPackets",
    "TxBytes",
    "RxBytes",
    "TxPacketRate/s",
    "RxPacketRate/s",
    "TxByteRate/s",
    "RxByteRate/s",
    "MeanDelay/s",
    "MeanJitter/s",
    "Throughput/Kbps",
    "MeanPacketSize",
    "PacketDropRate",
    "AverageHopCount",
)
HEADER = ("FlowID", FEATURES[0], "SrcAddr", "SrcPort", "DstAddr", "DstPort",
          "Protocol", *FEATURES[1:], "label")

Pair = tuple[str, str]
Vector = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class Flow:
    source: str
    destination: str
    features: Vector
    label: str

    @property
    def pair(self) -> Pair:
        return (min(self.source, self.destination), max(self.source, self.destination))


def load_uavids(path: Path) -> list[Flow]:
    """Verify the release before parsing a finite, ordered feature vector."""
    raw = path.read_bytes()
    if (hashlib.md5(raw, usedforsecurity=False).hexdigest() != MD5
            or hashlib.sha256(raw).hexdigest() != SHA256):
        raise ValueError("UAVIDS-2025 dataset fingerprint does not match the audited release")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    if tuple(reader.fieldnames or ()) != HEADER:
        raise ValueError("Unexpected UAVIDS-2025 header")
    flows = []
    for row in reader:
        values = tuple(float(row[name]) for name in FEATURES)
        if row["label"] not in LABELS or not all(map(math.isfinite, values)):
            raise ValueError(f"Invalid label or feature at CSV line {reader.line_num}")
        flows.append(Flow(row["SrcAddr"], row["DstAddr"], values, row["label"]))
    return flows


def split_flows(flows: list[Flow]) -> dict[str, list[Flow]]:
    """Assign connected components of endpoint pairs and predictor vectors."""
    parents: dict[Pair, Pair] = {flow.pair: flow.pair for flow in flows}
    first_pair: dict[Vector, Pair] = {}

    def find(pair: Pair) -> Pair:
        while pair != parents[pair]:
            parents[pair] = parents[parents[pair]]
            pair = parents[pair]
        return pair

    for flow in flows:
        left = find(flow.pair)
        right = find(first_pair.setdefault(flow.features, flow.pair))
        if left != right:
            parents[max(left, right)] = min(left, right)

    splits: dict[str, list[Flow]] = {"train": [], "validation": [], "test": []}
    component_splits: dict[Pair, str] = {}
    for flow in flows:
        component = find(flow.pair)
        if component not in component_splits:
            digest = hashlib.sha256(f"{SEED}|{component}".encode()).hexdigest()
            bucket = int(digest[:8], 16) % 100
            component_splits[component] = (
                "train" if bucket < 60 else "validation" if bucket < 80 else "test"
            )
        splits[component_splits[component]].append(flow)
    return splits


def deduplicate(flows: list[Flow]) -> list[Flow]:
    """Keep one observation for each vector without masking label conflicts."""
    distinct: dict[Vector, Flow] = {}
    for flow in flows:
        first = distinct.setdefault(flow.features, flow)
        if first.label != flow.label:
            raise ValueError("Identical predictors have conflicting labels")
    return list(distinct.values())


def _split_report(
    splits: dict[str, list[Flow]], unique: dict[str, list[Flow]]
) -> dict[str, object]:
    pairs_seen: set[Pair] = set()
    vectors_seen: set[Vector] = set()
    report: dict[str, object] = {
        "method": "60/20/20 hash buckets of linked unordered endpoint pairs and predictor vectors",
        "seed": SEED,
    }
    for name, flows in splits.items():
        pairs = {flow.pair for flow in flows}
        vectors = {flow.features for flow in flows}
        if pairs_seen & pairs or vectors_seen & vectors:
            raise ValueError("Endpoint pair or predictor vector crossed a split")
        pairs_seen.update(pairs)
        vectors_seen.update(vectors)
        counts = Counter(flow.label for flow in unique[name])
        if set(counts) != set(LABELS):
            raise ValueError(f"The {name} split does not cover all dataset classes")
        report[name] = {
            "rows": len(unique[name]),
            "source_rows": len(flows),
            "endpoint_pairs": len(pairs),
            "class_counts": dict(counts),
        }
    report["endpoint_pair_overlap"] = 0
    report["predictor_vector_overlap"] = 0
    return report


def _evaluate(
    estimator: Any,
    training: list[Flow],
    test: list[Flow],
    *,
    binary: bool,
) -> tuple[dict[str, object], Any, Any]:
    import numpy as np
    from sklearn.metrics import (
        accuracy_score,
        auc,
        average_precision_score,
        classification_report,
        confusion_matrix,
        precision_recall_curve,
    )

    def target(flow: Flow) -> str:
        return "Attack" if binary and flow.label != NORMAL else flow.label

    x_train = np.asarray([flow.features for flow in training], dtype=np.float64)
    x_test = np.asarray([flow.features for flow in test], dtype=np.float64)
    y_train = [target(flow) for flow in training]
    y_test = [target(flow) for flow in test]
    before = perf_counter()
    estimator.fit(x_train, y_train)
    elapsed = perf_counter() - before
    predictions = estimator.predict(x_test)
    probabilities = estimator.predict_proba(x_test)
    labels = estimator.classes_.tolist()
    summary = classification_report(
        y_test, predictions, labels=labels, output_dict=True, zero_division=0
    )
    matrix = confusion_matrix(y_test, predictions, labels=labels).tolist()
    positive = np.asarray(y_test) != NORMAL
    predicted_positive = predictions != NORMAL
    # Rates collapse attack classes into one detection outcome.
    false_positive = np.count_nonzero(~positive & predicted_positive)
    false_negative = np.count_nonzero(positive & ~predicted_positive)
    pr_aucs = {}
    average_precisions = {}
    known = np.asarray(y_test)
    for i, label in enumerate(labels):
        actual, probability = known == label, probabilities[:, i]
        precision, recall, _ = precision_recall_curve(actual, probability)
        pr_aucs[label] = float(auc(recall, precision))
        average_precisions[label] = float(average_precision_score(actual, probability))
    latencies = []
    for row in np.linspace(0, len(x_test) - 1, num=min(40, len(x_test)), dtype=int):
        sample = x_test[row : row + 1]
        before = perf_counter()
        estimator.predict(sample)
        latencies.append((perf_counter() - before) * 1_000)
    # sklearn's impurity importance is descriptive and is not used for feature selection.
    importance = getattr(estimator, "feature_importances_", None)
    return {
        "accuracy": float(accuracy_score(y_test, predictions)),
        "precision": summary["macro avg"]["precision"],
        "recall": summary["macro avg"]["recall"],
        "macro_f1": summary["macro avg"]["f1-score"],
        "weighted_f1": summary["weighted avg"]["f1-score"],
        "false_positive_rate": float(false_positive / np.count_nonzero(~positive)),
        "false_negative_rate": float(false_negative / np.count_nonzero(positive)),
        "pr_auc": pr_aucs["Attack"] if binary else sum(pr_aucs.values()) / len(pr_aucs),
        "per_class_pr_auc": pr_aucs,
        "average_precision": (
            average_precisions["Attack"] if binary
            else sum(average_precisions.values()) / len(average_precisions)
        ),
        "per_class_average_precision": average_precisions,
        "labels": labels,
        "confusion_matrix": matrix,
        "per_class": {label: summary[label] for label in labels},
        "feature_importance": (
            dict(zip(FEATURES, importance.tolist(), strict=True)) if importance is not None else {}
        ),
        "feature_importance_method": "mean decrease in impurity" if importance is not None else None,
        "inference_latency_ms": float(np.median(latencies)),
        "inference_latency_p95_ms": float(np.percentile(latencies, 95)),
        "training_seconds": elapsed,
    }, predictions, probabilities


def _replay(test: list[Flow], predictions: Any, probabilities: Any) -> list[dict[str, object]]:
    randomizer = random.Random(SEED)
    sample = []
    for label in LABELS:
        indices = [i for i, flow in enumerate(test) if flow.label == label]
        sample.extend(randomizer.sample(indices, min(4, len(indices))))
    # The selection uses only the known class. No confidence or correctness filter is applied.
    randomizer.shuffle(sample)
    return [
        {
            "id": f"holdout-{row + 1}",
            "known_label": test[row].label,
            "predicted_label": str(predictions[row]),
            "confidence": float(max(probabilities[row])),
            "correct": bool(test[row].label == predictions[row]),
        }
        for row in sample
    ]


def run_benchmark(dataset_path: Path, output_path: Path) -> dict[str, object]:
    import joblib
    import numpy as np
    import sklearn
    from sklearn.dummy import DummyClassifier
    from sklearn.ensemble import RandomForestClassifier

    output = resolve_runtime_directory(output_path)
    if output.is_relative_to(dataset_path.resolve().parent):
        raise ValueError("The output directory must be outside the source dataset directory")
    flows = load_uavids(dataset_path)
    splits = split_flows(flows)
    unique = {name: deduplicate(rows) for name, rows in splits.items()}
    split_report = _split_report(splits, unique)
    model_version = f"uavids-rf-v1-{SHA256[:12]}-sklearn-{sklearn.__version__}"
    provenance = {
        "schema_version": 1,
        "source": SOURCE,
        "profile": PROFILE,
        "model_version": model_version,
    }
    parameters = {
        "n_estimators": 100,
        "max_depth": 20,
        "min_samples_leaf": 2,
        "class_weight": "balanced_subsample",
        "n_jobs": 2,
        "random_state": SEED,
    }
    report: dict[str, object] = {
        **provenance,
        "dataset": {
            "sha256": SHA256,
            "md5": MD5,
            "rows": len(flows),
            "features": list(FEATURES),
            "class_counts": dict(Counter(flow.label for flow in flows)),
            "duplicate_rows_removed": len(flows) - sum(map(len, unique.values())),
        },
        "split": split_report,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "numpy": np.__version__,
            "sklearn": sklearn.__version__,
            "joblib": joblib.__version__,
        },
        "training": {
            "seed": SEED, "random_forest_parameters": parameters, "dummy_strategy": "prior",
            "preprocessing": "Finite float conversion in the fixed feature order. No fitted transform.",
            "validation_use": "Reserved. Forest and baseline settings were fixed before evaluation.",
        },
        "limitations": [
            "The export has no independent simulation-run identifiers.",
            "Endpoint grouping does not establish capture or simulation independence.",
            "The capture-level flow fields are unavailable in SENTINEL's live telemetry.",
        ],
    }
    output.mkdir(parents=True, exist_ok=True)
    replay: list[dict[str, object]] = []
    for task in ("binary", "multiclass"):
        results = {}
        for name, model in (
            ("random_forest", RandomForestClassifier(**parameters)),
            ("baseline", DummyClassifier(strategy="prior", random_state=SEED)),
        ):
            numbers, predictions, probabilities = _evaluate(
                model, unique["train"], unique["test"], binary=task == "binary"
            )
            prefix = f"uavids-{task}-{name.replace('_', '-')}"
            artifact = output / f"{prefix}.joblib"
            temporary = artifact.with_suffix(".joblib.tmp")
            joblib.dump({**provenance, "features": FEATURES, "model": model}, temporary, compress=3)
            temporary.replace(artifact)
            numbers["model_size_bytes"] = artifact.stat().st_size
            results[name] = numbers
            if task == "multiclass" and name == "random_forest":
                replay = _replay(unique["test"], predictions, probabilities)
        report[task] = results

    for path, content in (
        (output / "uavids-metrics.json", report),
        (output / "uavids-replay.json", {**provenance, "examples": replay}),
    ):
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(content, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(path)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path, help="Existing UAVIDS-2025 CSV")
    parser.add_argument("--output", required=True, type=Path, help="Absolute local artifact directory")
    args = parser.parse_args()
    try:
        report = run_benchmark(args.dataset, args.output)
    except ModuleNotFoundError as error:
        parser.error(f"Install the optional ml extra before training ({error.name})")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
