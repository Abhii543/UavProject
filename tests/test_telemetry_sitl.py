import json
import uuid
from pathlib import Path

import pytest

from sentinel_uav.telemetry.cli import main
from sentinel_uav.telemetry.store import open_store


@pytest.mark.sitl
def test_live_sitl_requires_real_heartbeats_and_position(
    pytestconfig: pytest.Config, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "collect",
            "--source",
            "sitl",
            "--port",
            str(pytestconfig.getoption("--sitl-port")),
            "--runtime-dir",
            str(tmp_path),
            "--startup-timeout",
            "10",
            "--duration",
            "12",
        ],
    )
    output = capsys.readouterr()
    assert code == 0, "Direct SITL collection failed: " + output.err + output.out
    snapshots = [json.loads(line) for line in output.out.splitlines()]
    assert any(row["connection_state"] == "active" for row in snapshots)
    final = snapshots[-1]
    assert uuid.UUID(final["run_id"])
    assert final["source"] == "sitl"
    assert final["authentication"] == "unverified"
    assert final["connection_state"] == "stopped"
    assert final["accepted_messages"].get("HEARTBEAT", 0) >= 3
    assert final["accepted_messages"].get("GLOBAL_POSITION_INT", 0) >= 1

    with open_store(tmp_path) as store:
        recorded = store.history(final["run_id"], 100)
        assert recorded is not None
        assert recorded["run"]["source"] == "sitl"
        assert any(
            row["message_type"] == "HEARTBEAT" for row in recorded["observations"]
        )
        assert any(
            row["message_type"] == "GLOBAL_POSITION_INT" and row["lat_deg"] is not None
            for row in recorded["observations"]
        )
