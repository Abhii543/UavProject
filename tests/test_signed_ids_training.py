import sqlite3
from pathlib import Path
from runpy import run_path

import pytest

TRAINER = Path(__file__).resolve().parents[1] / "scripts" / "train_signed_ids.py"


def test_training_keeps_fit_calibration_and_holdout_runs_disjoint(tmp_path: Path) -> None:
    train = run_path(str(TRAINER))["train"]
    with pytest.raises(ValueError, match="different runs"):
        train(tmp_path, tmp_path / "models", ["same"], ["same"], ["other"])
    assert not (tmp_path / "models").exists()


@pytest.mark.parametrize("source, profile, closed", [
    ("synthetic", "synthetic", True),
    ("sitl", "sitl-signed", False),
])
def test_training_refuses_open_and_synthetic_runs(source: str, profile: str, closed: bool) -> None:
    windows = run_path(str(TRAINER))["recorded_windows"]
    with sqlite3.connect(":memory:") as db:
        db.executescript(
            """CREATE TABLE simulation_runs (id TEXT, source TEXT, started_at_utc TEXT, ended_at_utc TEXT);
               CREATE TABLE secure_runs (run_id TEXT, profile TEXT);"""
        )
        start, end = "2026-11-27T11:00:00Z", "2026-11-27T11:01:00Z" if closed else None
        db.execute("INSERT INTO simulation_runs VALUES ('run', ?, ?, ?)", (source, start, end))
        db.execute("INSERT INTO secure_runs VALUES ('run', ?)", (profile,))
        with pytest.raises(ValueError, match="completed signed SITL"):
            windows(db, "run")
