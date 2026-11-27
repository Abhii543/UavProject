import json
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinel_uav.telemetry.collector import CollectionConfig, Collector
from sentinel_uav.telemetry.decoder import decode_datagram
from sentinel_uav.telemetry.fixtures import synthetic_datagrams
from sentinel_uav.telemetry.model import Observation
from sentinel_uav.telemetry.receiver import open_receiver
from sentinel_uav.telemetry.store import open_store

pytestmark = pytest.mark.simulator
START = datetime(2026, 11, 27, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def frame(message_type: str, seconds: float, **fields: Any) -> Observation:
    return Observation(message_type, at(seconds), 1, 1, 2, 24, **fields)


def test_initial_timeout_is_distinct_from_loss_of_established_feed(
    tmp_path: Path,
) -> None:
    with open_store(tmp_path) as store:
        collector = Collector(
            store, CollectionConfig("synthetic", "sim-copter"), START, 0.0
        )
        collector.consume(
            (frame("GLOBAL_POSITION_INT", 14, lat_deg=0.0),), at(14), 14.0
        )
        assert collector.state == "waiting"
        assert not collector.advance(at(14.9), 14.9)
        assert collector.advance(at(15), 15.0)
        assert collector.state == "initial_timeout"
        collector.close(at(15))

        history = store.history(collector.run_id, 10)
        assert history is not None
        assert [row["state"] for row in history["transitions"]] == [
            "stopped",
            "initial_timeout",
            "waiting",
        ]


def test_heartbeat_does_not_refresh_old_position_or_battery(tmp_path: Path) -> None:
    with open_store(tmp_path) as store:
        collector = Collector(
            store, CollectionConfig("synthetic", "sim-copter"), START, 0.0
        )
        collector.consume(
            (
                frame("HEARTBEAT", 0, armed=False),
                frame("GLOBAL_POSITION_INT", 0, lat_deg=0.0),
                frame("SYS_STATUS", 0, battery_voltage_v=12.5),
            ),
            START,
            0.0,
        )
        assert collector.snapshot(0)["telemetry"]["lat_deg"]["value"] == 0.0
        collector.consume((frame("HEARTBEAT", 4, armed=False),), at(4), 4.0)

        snapshot = collector.snapshot(5)
        assert snapshot["connection_state"] == "active"
        assert snapshot["telemetry"]["armed"]["freshness"] == "fresh"
        assert snapshot["telemetry"]["mode"]["freshness"] == "unavailable"
        assert snapshot["telemetry"]["lat_deg"]["value"] is None
        assert snapshot["telemetry"]["lat_deg"]["freshness"] == "stale"
        assert snapshot["telemetry"]["battery_voltage_v"]["value"] is None
        assert snapshot["telemetry"]["battery_voltage_v"]["received_at_utc"] == (
            "2026-11-27T00:00:00.000000Z"
        )
        assert snapshot["telemetry"]["battery_current_a"]["freshness"] == "unavailable"


def test_interrupted_feed_recovers_without_reusing_pre_recovery_values(
    tmp_path: Path,
) -> None:
    with open_store(tmp_path) as store:
        config = CollectionConfig("synthetic", "sim-copter", freshness=30)
        collector = Collector(store, config, START, 0.0)
        collector.consume((frame("HEARTBEAT", 0, armed=False),), START, 0.0)
        collector.consume((frame("GLOBAL_POSITION_INT", 4, lat_deg=1.0),), at(4), 4.0)
        assert collector.advance(at(5), 5.0)
        assert collector.state == "timed_out"
        assert not collector.advance(at(5.5), 5.5)
        collector.consume((frame("HEARTBEAT", 6, armed=True),), at(6), 6.0)
        assert collector.snapshot(6)["telemetry"]["lat_deg"]["freshness"] == "stale"
        collector.consume((frame("GLOBAL_POSITION_INT", 7, lat_deg=2.0),), at(7), 7.0)
        assert collector.snapshot(7)["telemetry"]["lat_deg"]["value"] == 2.0
        collector.close(at(8))

    with open_store(tmp_path) as store:
        history = store.history(collector.run_id, 10)
        assert history is not None
        assert [row["reason"] for row in history["transitions"]] == [
            "shutdown",
            "heartbeat_recovered",
            "heartbeat_lost",
            "first_heartbeat",
            "startup",
        ]


def test_synthetic_cli_preserves_history_across_processes(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "sentinel_uav.telemetry"]
    run = subprocess.run(
        [
            *command,
            "collect",
            "--source",
            "synthetic",
            "--duration",
            "0.6",
            "--runtime-dir",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    snapshots = [json.loads(line) for line in run.stdout.splitlines()]
    assert all(row["source"] == "synthetic" for row in snapshots)
    assert all(row["authentication"] == "unverified" for row in snapshots)
    assert any(row["connection_state"] == "active" for row in snapshots)
    assert snapshots[-1]["connection_state"] == "stopped"
    run_id = snapshots[0]["run_id"]

    query = subprocess.run(
        [*command, "history", "--run-id", run_id, "--runtime-dir", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    history = json.loads(query.stdout)
    assert history["run"]["source"] == "synthetic"
    assert history["observations"]
    assert history["transitions"][0]["state"] == "stopped"


def test_loopback_receiver_persists_fixture_datagrams_and_releases_port(
    tmp_path: Path,
) -> None:
    fixture = b"".join(synthetic_datagrams())
    with (
        open_receiver(0) as receiver,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender,
    ):
        port = receiver.port
        with pytest.raises(OSError), open_receiver(port):
            pytest.fail("A second collector unexpectedly bound the same port")
        sender.sendto(fixture, ("127.0.0.1", port))
        datagram = receiver.read()
        assert datagram == fixture
        decoded = decode_datagram(datagram, START, 1, 1)
        with open_store(tmp_path) as store:
            collector = Collector(
                store, CollectionConfig("synthetic", "sim-copter"), START, 0.0
            )
            assert collector.consume(
                tuple(frame.observation for frame in decoded.frames), START, 0
            )
            collector.close(START)
            recorded = store.history(collector.run_id, 10)
            assert recorded is not None
            assert recorded["run"]["source"] == "synthetic"
            assert {row["message_type"] for row in recorded["observations"]} == {
                "HEARTBEAT",
                "GLOBAL_POSITION_INT",
                "SYS_STATUS",
            }
    with open_receiver(port) as restarted:
        assert restarted.read() is None


@pytest.mark.parametrize(
    ("limit_flag", "recorded_state", "final_reason"),
    [
        ("--startup-timeout", "initial_timeout", "shutdown"),
        ("--duration", "waiting", "duration_elapsed_without_heartbeat"),
    ],
)
def test_cli_reports_initial_failure_and_releases_port(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    limit_flag: str,
    recorded_state: str,
    final_reason: str,
) -> None:
    from sentinel_uav.telemetry.cli import main

    with open_receiver(0) as reservation:
        port = reservation.port
    code = main(
        [
            "collect",
            "--source",
            "sitl",
            limit_flag,
            "0.1",
            "--port",
            str(port),
            "--runtime-dir",
            str(tmp_path),
        ]
    )
    assert code == 2
    snapshots = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert snapshots[-2]["connection_state"] == recorded_state
    assert snapshots[-1]["accepted_messages"] == {}
    with open_store(tmp_path) as store:
        recorded = store.history(snapshots[-1]["run_id"], 10)
        assert recorded is not None
        assert recorded["transitions"][0]["reason"] == final_reason
    with open_receiver(port) as restarted:
        assert restarted.port == port
