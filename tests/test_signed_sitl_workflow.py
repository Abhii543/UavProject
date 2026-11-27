from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "signed-sitl.sh"


def test_signed_sitl_primary_workflow_is_four_terminals_without_mandatory_tmux() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    assert "command -v tmux" not in script
    assert "tmux new-session" not in script
    assert "tmux attach-session" not in script
    assert "tmux kill-session" not in script
    assert "tmux send-keys" not in script
    for service in ("backend", "gateway", "simulator", "console"):
        assert f"$launcher {service}" in script
    assert "Four ordinary Ubuntu terminals; no tmux required." in script
    assert "Stop order:" in script
    assert "Restart:" in script
    assert "All four project ports are free." in script
    assert "Missing required tool:" in script
    assert "Missing ArduPilot Python interpreter:" in script
    assert "Missing signing-clock patch:" in script
