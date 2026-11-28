import json
import shutil
import subprocess
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[1]
GCS_JS = ROOT / "src" / "sentinel_uav" / "static" / "gcs.js"


@pytest.mark.parametrize(
    ("saved_theme", "expected"),
    [
        (None, ["dark", "true", "light", "false", "light", "dark", "true", "dark"]),
        ("light", ["light", "false", "dark", "true", "dark", "light", "false", "light"]),
        ("dark", ["dark", "true", "light", "false", "light", "dark", "true", "dark"]),
        ("invalid", ["dark", "true", "light", "false", "light", "dark", "true", "dark"]),
        ("blocked", ["dark", "true", "light", "false", "blocked", "dark", "true", "blocked"]),
    ],
)
def test_theme_toggle_restores_and_saves_the_browser_preference(
    saved_theme: str | None, expected: list[str]
) -> None:
    if shutil.which("node") is None:
        pytest.skip("Node.js is required for GCS JavaScript regression tests")
    theme_js = GCS_JS.with_name("theme.js")
    script = """
const fs = require("node:fs");
let saved = JSON.parse(process.argv[2]);
const blocked = saved === "blocked";
const localStorage = {
  getItem() { if (blocked) throw new Error("Storage blocked"); return saved; },
  setItem(_, value) { if (blocked) throw new Error("Storage blocked"); saved = value; }
};
const button = new EventTarget();
button.setAttribute = (_, value) => { button.pressed = value; };
const document = new EventTarget();
document.documentElement = {dataset: {}};
document.getElementById = () => button;
eval(fs.readFileSync(process.argv[1], "utf8"));
const result = [document.documentElement.dataset.theme];
document.dispatchEvent(new Event("DOMContentLoaded"));
result.push(button.pressed);
for (let click = 0; click < 2; click++) {
  button.dispatchEvent(new Event("click"));
  result.push(document.documentElement.dataset.theme, button.pressed, saved);
}
console.log(JSON.stringify(result));
"""
    result = subprocess.run(
        ["node", "-e", script, str(theme_js), json.dumps(saved_theme)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


def test_security_landing_preserves_telemetry_and_role_separation() -> None:
    env = Environment(
        loader=FileSystemLoader(ROOT / "src" / "sentinel_uav" / "templates"),
        autoescape=select_autoescape(),
    )
    template = env.get_template("status.html")

    overview = template.render(page="/", role="operator", uavs=[])
    assert '<html lang="en" data-theme="dark">' in overview
    assert '<html lang="en" data-theme="dark">' in template.render(page="/", role=None)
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


def test_incident_edit_opens_on_demand_and_cancel_discards_draft() -> None:
    if shutil.which("node") is None:
        pytest.skip("Node.js is required for GCS JavaScript regression tests")
    script = """
const assert = require("node:assert/strict");
const source = require("node:fs").readFileSync(process.argv[1], "utf8");
const start = source.indexOf("function incidentEditor");
const end = source.indexOf("async function security", start);
class Control extends EventTarget {
  constructor(tag, textContent) {
    super();
    Object.assign(this, {tag, textContent, hidden: false, children: [], dataset: {}});
  }
  append(...children) { this.children.push(...children); }
  add() {}
  focus() {}
  setAttribute() {}
  find(test) {
    if (test(this)) return this;
    return this.children.map((child) => child.find(test)).find(Boolean);
  }
}
const element = (tag, text) => new Control(tag, text);
const byId = () => null;
const Option = class {};
const url = (path) => path;
const writes = [];
const api = async (path, options) => writes.push([path, options]);
const feedback = () => {};
const refresh = async () => {};
let saved;
const action = (_, task) => { saved = task(); };
const render = eval(source.slice(start, end) + "\\nincidentEditor");
const record = render({id: 2, status: "open", note: "Original note"}, "sitl-copter");
const form = record.find((node) => node.tag === "form");
const button = (text) => record.find((node) => node.tag === "button" && node.textContent === text);
const click = (node) => node.dispatchEvent(new Event("click"));
assert.equal(form.hidden, true, "saved incidents should start in read mode");
click(button("Edit"));
assert.equal(form.hidden, false);
const note = form.find((node) => node.tag === "textarea");
const status = form.find((node) => node.tag === "select");
note.value = "Discard me";
status.value = "resolved";
click(button("Cancel"));
assert.equal(form.hidden, true);
assert.equal(writes.length, 0);
click(button("Edit"));
assert.equal(note.value, "Original note");
assert.equal(status.value, "open");
note.value = "Updated note";
status.value = "acknowledged";
form.dispatchEvent(new Event("submit"));
saved.then(() => assert.deepEqual(writes, [["/api/incidents/2", {
  method: "PATCH", data: {status: "acknowledged", note: "Updated note"}
}]]));
"""
    result = subprocess.run(
        ["node", "-e", script, str(GCS_JS)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
