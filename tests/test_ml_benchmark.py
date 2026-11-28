from pathlib import Path

import pytest

from sentinel_uav.ml.benchmark import Flow, deduplicate, load_uavids, split_flows


def test_split_keeps_transitive_endpoint_and_predictor_groups_together() -> None:
    flows = [
        Flow("a", "b", (1.0,), "Normal Traffic"),
        Flow("b", "a", (2.0,), "Blackhole Attack"),
        Flow("c", "d", (2.0,), "Blackhole Attack"),
        Flow("d", "c", (3.0,), "Normal Traffic"),
        *[Flow("x", str(i), (float(i),), "Normal Traffic") for i in range(4, 40)],
    ]

    splits = split_flows(flows)

    reversed_splits = split_flows(list(reversed(flows)))
    assert {name: set(rows) for name, rows in splits.items()} == {
        name: set(rows) for name, rows in reversed_splits.items()
    }
    assert sum(map(len, splits.values())) == len(flows)
    assert all(splits.values())
    assert len({name for name, records in splits.items() if set(flows[:4]) & set(records)}) == 1
    pairs_seen: set[tuple[str, str]] = set()
    vectors_seen: set[tuple[float, ...]] = set()
    for records in splits.values():
        pairs = {flow.pair for flow in records}
        vectors = {flow.features for flow in records}
        assert not pairs_seen & pairs
        assert not vectors_seen & vectors
        pairs_seen.update(pairs)
        vectors_seen.update(vectors)


def test_deduplication_drops_replicates_and_rejects_conflicting_labels() -> None:
    first = Flow("a", "b", (1.0,), "Normal Traffic")
    duplicate = Flow("c", "d", (1.0,), "Normal Traffic")
    conflict = Flow("b", "c", (1.0,), "Flooding Attack")

    assert deduplicate([first, duplicate]) == [first]
    with pytest.raises(ValueError, match="conflicting labels"):
        deduplicate([first, conflict])


def test_changed_dataset_is_rejected_before_parsing(tmp_path: Path) -> None:
    dataset = tmp_path / "UAVIDS-2025.csv"
    dataset.write_text("unrecognized release", encoding="utf-8")

    with pytest.raises(ValueError, match="fingerprint"):
        load_uavids(dataset)
