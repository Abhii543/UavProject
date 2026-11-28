import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sentinel.py"


def test_status_and_stop_leave_an_unprovisioned_state_alone(tmp_path):
    state = tmp_path / "state with spaces"
    env = {**os.environ, "SENTINEL_STATE_HOME": str(state)}
    for action in ("status", "stop"):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), action],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert "stopped" in result.stdout.lower()
    assert not state.exists()


def test_start_requires_setup_and_preserves_existing_state(tmp_path):
    state = tmp_path / "local state"
    state.mkdir()
    history = state / "existing.log"
    history.write_text("preserve this", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "start"],
        cwd=tmp_path,
        env={**os.environ, "SENTINEL_STATE_HOME": str(state), "SENTINEL_RUNTIME_DIR": ""},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "setup" in result.stderr.lower()
    assert history.read_text(encoding="utf-8") == "preserve this"
    assert not (state / "portable-cyber").exists()
