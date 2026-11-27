import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GCS_JS = ROOT / "src" / "sentinel_uav" / "static" / "gcs.js"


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
