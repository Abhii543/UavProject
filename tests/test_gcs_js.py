import json
import shutil
import subprocess
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[1]
GCS_JS = ROOT / "src" / "sentinel_uav" / "static" / "gcs.js"


def test_security_landing_preserves_telemetry_and_role_separation() -> None:
    env = Environment(
        loader=FileSystemLoader(ROOT / "src" / "sentinel_uav" / "templates"),
        autoescape=select_autoescape(),
    )
    template = env.get_template("status.html")

    overview = template.render(page="/", role="operator", uavs=[])
    assert "<h1>Security overview</h1>" in overview
    assert 'id="ids-events"' in overview
    assert 'href="/telemetry"' in overview
    assert 'id="altitude"' not in overview

    viewer = template.render(page="/", role="viewer", uavs=[])
    assert 'href="/ml"' not in viewer
    assert 'href="/intrusion"' not in viewer
    assert 'id="ids-events"' not in viewer

    telemetry = template.render(page="/telemetry", role="viewer", uavs=[])
    assert 'id="altitude"' in telemetry
    assert 'id="chart"' in telemetry

    analytics = template.render(page="/ml", role="operator", uavs=[])
    assert "Recorded dataset replay" in analytics
    assert 'id="replay-next"' in analytics
    assert 'id="replay-outcome"' in analytics


def test_metric_freshness_negative_age_is_clock_mismatch_and_missing_field_is_unavailable() -> None:
    if shutil.which("node") is None:
        pytest.skip("Node.js is required for GCS JavaScript regression tests")
    source = GCS_JS.read_text(encoding="utf-8")
    start = source.index("function hasValue")
    end = source.index("function freshnessLabel")
    script = (
        "const freshMs = 15000;\n"
        + source[start:end]
        + "\nconst row = {received_at_utc: new Date(Date.now() + 1000).toISOString(), armed: false};\n"
        + "console.log(JSON.stringify([metricFreshness(row), metricFreshness(row, 'altitude_home_m'), metricFreshness({...row, age_ms: 500}, 'armed'), metricFreshness({...row, age_ms: null}, 'armed')]));\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(result.stdout) == ["clock_mismatch", "unavailable", "fresh", "unavailable"]


def test_battery_presentation_does_not_style_stale_or_unavailable_observations() -> None:
    if shutil.which("node") is None:
        pytest.skip("Node.js is required for GCS JavaScript regression tests")
    source = GCS_JS.read_text(encoding="utf-8")
    start = source.index("function freshnessLabel")
    end = source.index("function authentication")
    script = (
        source[start:end]
        + "\nconst battery = {battery_remaining_pct: 5};\n"
        + "console.log(JSON.stringify([batteryPresentation(battery, 'stale'), batteryPresentation(battery, 'fresh'), batteryPresentation({battery_remaining_pct: 0}, 'fresh'), batteryPresentation({battery_remaining_pct: 31}, 'fresh', 10.394), batteryPresentation({battery_remaining_pct: 90}, 'fresh', 9.4)]));\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        check=True,
        capture_output=True,
        text=True,
    )
    stale, fresh, zero, low_voltage, critical_voltage = json.loads(result.stdout)
    assert stale == {"pct": None, "state": "unavailable", "tone": "", "label": "Stale"}
    assert fresh["tone"] == "critical"
    assert zero["pct"] == 0
    assert zero["tone"] == "critical"
    assert zero["label"] == "Battery exhausted"
    assert low_voltage == {"pct": 31, "state": "low", "tone": "warning", "label": "Low battery voltage"}
    assert critical_voltage["label"] == "Critical battery voltage"


def test_replay_preserves_offline_known_and_predicted_labels() -> None:
    if shutil.which("node") is None:
        pytest.skip("Node.js is required for GCS JavaScript regression tests")
    source = GCS_JS.read_text(encoding="utf-8")
    start = source.index("function percent")
    end = source.index("function pauseReplay")
    script = (
        'const dash = "—";\n'
        + source[start:end]
        + "\nconsole.log(JSON.stringify([replayPresentation({known_label: 'Normal Traffic', "
        "predicted_label: 'Flooding Attack', confidence: 0.76, correct: false}), "
        "replayPresentation({known_label: 'Normal Traffic', predicted_label: 'Normal Traffic', "
        "confidence: null, correct: true})]));\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        check=True,
        capture_output=True,
        encoding="utf-8",
        text=True,
    )
    mismatch, match = json.loads(result.stdout)
    assert mismatch == {
        "known": "Normal Traffic",
        "predicted": "Flooding Attack",
        "confidence": "76.0%",
        "outcome": "Different from known label",
        "tone": "warning",
    }
    assert match["confidence"] == "—"
    assert match["outcome"] == "Matches known label"
