"use strict";

const byId = (id) => document.getElementById(id);
const {page, role} = document.body.dataset;
const uav = byId("uav");
const logout = byId("logout");
const dash = "—";
const pageSize = 50;
const pollMs = 1000;
const freshMs = 15000;
const liveWindowMs = 60000;
const chartMetrics = [
  ["altitude_home_m", "Altitude above home", "#cbe86a", " m", "y", ["GLOBAL_POSITION_INT"]],
  ["battery_remaining_pct", "Battery remaining", "#f3b47e", "%", "y2", ["SYS_STATUS", "BATTERY_STATUS"]],
  ["armed", "Armed state", "#cbe86a", "", "y3", ["HEARTBEAT"]]
];
const historyPage = page === "/history";
const flightPage = page === "/telemetry";
const telemetryPage = flightPage || historyPage;
const securityOverviewPage = page === "/";
const communicationPage = page === "/secure-communication";
const detectionPageSize = 25;
let offset = 0;
let pending;
let refreshAgain = false;
let discardTelemetryResponse = false;
let liveChart;
let chartView;
let chartRunKey;
let knownRuns = [];
let plotting = false;
let historyFilters = {};
let historyPaused = false;
let historyRows;
let historyRun;
let historyAnchor;
let historyNewestId;
let incidentScope = "";
let detectionOffset = 0;
let detectionNextOffset = null;
let detectionFilters = {};
let idsChartKey;
let replayExamples = [];
let replayIndex = 0;
let replayTimer;

function display(value) {
  return value === null || value === undefined || value === "" ? dash : String(value);
}

function text(id, value, tone = "") {
  const element = byId(id);
  const content = display(value);
  if (element.textContent !== content) element.textContent = content;
  element.dataset.tone = tone;
}

function feedback(message = "", error = false) {
  byId("feedback").textContent = message;
  byId("feedback").dataset.error = String(error);
}

function url(path, filters = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== "" && value != null) search.set(key, value);
  }
  return search.size ? path + "?" + search : path;
}

async function api(path, {method = "GET", data, signal} = {}) {
  const headers = {};
  if (method !== "GET" && logout) headers["X-CSRF-Token"] = logout.dataset.csrf;
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method, headers, signal, body: data ? JSON.stringify(data) : undefined,
    credentials: "same-origin",
    redirect: "error"
  });
  if (response.status === 401 && logout) {
    location.replace("/");
    throw new DOMException("Session expired", "AbortError");
  }
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    const error = new Error(result.detail || "Request failed. Try again.");
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}

async function action(button, task) {
  button.disabled = true;
  feedback();
  try {
    await task();
  } catch (error) {
    if (error.name !== "AbortError") feedback(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function bindForm(id, task) {
  const form = byId(id);
  form?.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    action(event.submitter || form.querySelector("button"), () => task(data, form));
  });
}

function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = display(value);
  return node;
}

function table(id, rows, columns, empty) {
  const container = byId(id);
  if (!rows.length) {
    container.textContent = empty;
    return;
  }
  const grid = element("table");
  const heading = grid.createTHead().insertRow();
  for (const [label] of columns) {
    const cell = element("th", label);
    cell.scope = "col";
    heading.append(cell);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const [, key] of columns) {
      const cell = line.insertCell();
      const value = typeof key === "function" ? key(row) : row[key];
      if (value instanceof HTMLElement) cell.append(value);
      else cell.textContent = display(value);
    }
  }
  container.replaceChildren(grid);
}

function source(value) {
  return {sitl: "ArduPilot SITL", synthetic: "Synthetic fixture"}[value] || dash;
}

function profileLabel(value) {
  return {
    synthetic: "Synthetic fixture",
    "sitl-signed": "Signed SITL",
    "sitl-unsigned": "Unsigned SITL",
    "dataset-replay": "Recorded dataset replay",
    multiple: "Multiple profiles",
    mixed: "Multiple profiles"
  }[value] || value || "Unknown";
}

function indicator(value, labels, positive) {
  return [labels[value] || "Unknown", value === positive ? "good" : "warning"];
}

function mlHealth(value) {
  return indicator(value, {
    healthy: "Healthy", degraded: "Degraded", unavailable: "Unavailable", unknown: "Unknown"
  }, "healthy");
}

function percent(value) {
  return Number.isFinite(value) ? (100 * value).toFixed(1) + "%" : dash;
}

function replayPresentation(record) {
  return {
    known: record.known_label,
    predicted: record.predicted_label,
    confidence: percent(record.confidence),
    outcome: record.correct ? "Matches known label" : "Different from known label",
    tone: record.correct ? "good" : "warning"
  };
}

function pauseReplay() {
  clearInterval(replayTimer);
  replayTimer = undefined;
  byId("replay-play").textContent = "Play";
}

function drawReplay() {
  const example = replayExamples[replayIndex];
  if (!example) return;
  const view = replayPresentation(example);
  text("replay-known", view.known);
  text("replay-predicted", view.predicted);
  text("replay-confidence", view.confidence);
  text("replay-outcome", view.outcome, view.tone);
  text("replay-position", (replayIndex + 1) + " of " + replayExamples.length);
  byId("replay-previous").disabled = replayIndex === 0;
  byId("replay-next").disabled = replayIndex >= replayExamples.length - 1;
  byId("replay-play").disabled = replayExamples.length < 2;
}

function loadReplay(data) {
  pauseReplay();
  replayExamples = data.examples ?? [];
  replayIndex = 0;
  const available = replayExamples.length > 0;
  byId("replay-content").hidden = !available;
  text("replay-state", available ? "Offline replay" : "Unavailable", available ? "good" : "warning");
  text("replay-source", available
    ? [data.source, data.model_version, "Uncalibrated model confidence"].filter(Boolean).join(" · ")
    : data.state === "degraded" ? "Replay artifacts are incompatible or unreadable."
      : "Train the offline benchmark to generate held-out replay examples.");
  if (available) drawReplay();
}

// Per-metric freshness from actual observation timestamps. Missing != stale != unavailable.
function hasValue(value) {
  if (value === null || value === undefined || value === "") return false;
  if (typeof value === "number" && !Number.isFinite(value)) return false;
  return true;
}

function freshnessFromAge(age) {
  if (!Number.isFinite(age)) return "unavailable";
  if (age < 0) return "clock_mismatch";
  return age <= freshMs ? "fresh" : "stale";
}

function metricFreshness(row, field) {
  if (!row) return "unavailable";
  if (field !== undefined && !hasValue(row[field])) return "unavailable";
  if (row.age_ms !== undefined) return freshnessFromAge(row.age_ms);
  return freshnessFromAge(Date.now() - Date.parse(row.received_at_utc));
}

function freshnessLabel(freshness) {
  return {fresh: "Fresh", stale: "Stale", unavailable: "Unavailable", clock_mismatch: "Clock mismatch"}[freshness] || "Unavailable";
}

function batteryPresentation(battery, batteryFreshness, voltage) {
  const measured = battery?.battery_remaining_pct;
  const pct = batteryFreshness === "fresh" && Number.isInteger(measured) && measured >= 0 && measured <= 100
    ? measured : null;
  // These voltage limits belong to the signed demo's 3S pack.
  const validVoltage = Number.isFinite(voltage) && voltage > 0;
  const criticalVoltage = validVoltage && voltage <= 9.5;
  const lowVoltage = validVoltage && voltage <= 10.5;
  let state = pct == null ? "unavailable" : "ok";
  let label = pct == null ? freshnessLabel(batteryFreshness) : "";
  if (pct != null && pct <= 10) {
    state = "critical";
    label = pct === 0 ? "Battery exhausted" : "Critical battery";
  } else if (criticalVoltage) {
    state = "critical";
    label = "Critical battery voltage";
  } else if (pct != null && pct <= 20) {
    state = "low";
    label = "Low battery";
  } else if (lowVoltage) {
    state = "low";
    label = "Low battery voltage";
  }
  const tone = state === "critical" ? "critical" : state === "low" ? "warning" : "";
  return {pct, state, tone, label};
}

function authentication(value) {
  return {verified: "Verified MAVLink signature", unverified: "Unverified MAVLink"}[value] || "No observation";
}

function telemetryPath(id, name) {
  return "/api/uavs/" + encodeURIComponent(id) + "/telemetry/" + name;
}

function chartMessage(message) {
  byId("chart").hidden = true;
  byId("chart-state").hidden = false;
  text("chart-state", message);
}

function plotTime(timestamp) {
  return timestamp.replace("T", " ").replace(/Z$/, "");
}

function visibleMetrics() {
  const type = historyFilters.message_type;
  return chartMetrics.filter((metric) => type ? metric[5].includes(type) : metric[0] !== "armed");
}

function chartTrace(rows, [field, name, color, suffix, axis, kinds], sampled = false) {
  const samples = sampled ? rows : rows.filter((row) => kinds.includes(row.message_type)
    && (!historyFilters.message_type || row.message_type === historyFilters.message_type))
    .sort((a, b) => Date.parse(a.received_at_utc) - Date.parse(b.received_at_utc) || a.id - b.id);
  const x = [];
  const y = [];
  let previous;
  for (const row of samples) {
    const time = plotTime(row.received_at_utc);
    if (previous && (sampled ? row.segment !== previous.segment
      : Date.parse(row.received_at_utc) - Date.parse(previous.received_at_utc) > 5000)) {
      x.push(time);
      y.push(null);
    }
    const value = sampled ? row.value : row[field];
    x.push(time);
    y.push(Number.isFinite(value) ? value : null);
    previous = row;
  }
  return {
    type: "scatter", mode: "lines+markers", name,
    x, y, connectgaps: false,
    yaxis: axis, line: {color, width: 2, shape: field === "armed" ? "hv" : "linear"},
    marker: {size: 5},
    ...(field === "armed" ? {text: y.map((value) => value === null ? null : value === 1 ? "Armed" : "Disarmed")} : {}),
    hovertemplate: "%{x} UTC<br>" + (field === "armed" ? "%{text}" : "%{y:.1f}" + suffix)
      + "<extra>%{fullData.name}</extra>"
  };
}

function plotChart(plot, traces, revision, range) {
  const altitude = traces.some((trace) => trace.yaxis === "y");
  return window.Plotly.react(plot, traces, {
    paper_bgcolor: "transparent", plot_bgcolor: "transparent",
    font: {color: "#e4e4e4", family: "Inter, system-ui, sans-serif", size: 11},
    margin: {l: 45, r: 42, t: 27, b: 47},
    xaxis: {title: {text: "Observation time · UTC"}, type: "date", gridcolor: "#454741", range},
    yaxis: {visible: altitude, ticksuffix: " m", gridcolor: "#454741", zeroline: false,
      fixedrange: true, rangemode: "tozero", autorangeoptions: {include: 1}},
    yaxis2: {ticksuffix: "%", ...(altitude ? {overlaying: "y"} : {}),
      side: "right", showgrid: false, zeroline: false,
      fixedrange: true, range: [0, 100]},
    yaxis3: {fixedrange: true, range: [-0.15, 1.15], tickvals: [0, 1],
      ticktext: ["Disarmed", "Armed"], showgrid: false, zeroline: false},
    showlegend: true, legend: {orientation: "h", y: 1.15}, uirevision: revision
  }, {responsive: true, displaylogo: false, modeBarButtonsToRemove: ["toImage", "lasso2d", "select2d"],
    ...(range ? {doubleClick: "autosize"} : {})});
}

function selectedChartRun() {
  return historyFilters.run_id || byId("chart-run")?.value || chartView?.run || chartRunKey;
}

function chooseChartView(kind, range, run = selectedChartRun()) {
  if (!run) return;
  chartView = {kind, range, run};
  byId("chart-range").value = kind;
  if (byId("chart-run")) byId("chart-run").value = run;
  byId("chart-follow").disabled = false;
  text("chart-view", "Loading run history…");
  refresh();
}

function utcRange(range) {
  const times = range.map((value) => typeof value === "number" ? value
    : Date.parse(value ? value.replace(" ", "T").replace(/Z?$/, "Z") : ""));
  if (Number.isFinite(times[0]) && Number.isFinite(times[1]) && times[0] < times[1]) {
    return times.map((value) => new Date(value).toISOString());
  }
}

function chartRelayout(event) {
  if (plotting) return;
  const run = chartView?.run || liveChart?.run;
  if (event["xaxis.autorange"] === true) return chooseChartView("full", undefined, run);
  const range = utcRange(event["xaxis.range"] || [event["xaxis.range[0]"], event["xaxis.range[1]"]]);
  if (range) chooseChartView("custom", range, run);
}

async function renderTelemetryChart(traces, range) {
  if (!window.Plotly) return chartMessage("Chart library unavailable.");
  const plot = byId("chart");
  plot.hidden = false;
  byId("chart-state").hidden = true;
  const dates = range.map(plotTime);
  if (dates[0] === dates[1]) dates[1] = plotTime(new Date(Date.parse(range[1]) + 1000).toISOString());
  plotting = true;
  try {
    const initial = !plot.data;
    const metrics = traces.map((trace) => trace.yaxis).join();
    if (initial || plot.data.map((trace) => trace.yaxis).join() !== metrics) {
      await plotChart(plot, traces, metrics, dates);
      if (initial) plot.on("plotly_relayout", chartRelayout);
    } else {
      await window.Plotly.update(plot, {
        x: traces.map((trace) => trace.x), y: traces.map((trace) => trace.y),
        text: traces.map((trace) => trace.text || [])
      }, {"xaxis.range": dates, "xaxis.autorange": false});
    }
  } finally {
    plotting = false;
  }
}

async function drawLiveChart({run_id: run, latest, chart_samples, sampled_at_ms}) {
  if (liveChart?.run !== run) liveChart = {run, samples: new Map(), afterId: 0};
  const chart = liveChart;
  const cutoff = sampled_at_ms - liveWindowMs;
  chart.afterId = latest.id;
  for (const row of chart_samples) chart.samples.set(row.id, row);
  for (const [id, row] of chart.samples) {
    if (Date.parse(row.received_at_utc) < cutoff) chart.samples.delete(id);
  }
  const rows = [...chart.samples.values()];
  const traces = visibleMetrics().map((metric) => chartTrace(rows, metric));
  text("chart-view", "Live · Last 60 seconds");
  if (!traces.some((trace) => trace.y.some(Number.isFinite))) {
    return chartMessage("No measurements for this filter in the last 60 seconds.");
  }
  await renderTelemetryChart(traces, [cutoff, sampled_at_ms].map((time) => new Date(time).toISOString()));
}

async function drawRunChart(id, signal) {
  const view = chartView;
  if (view.loaded) return;
  const [start, end] = view.range || [];
  const seconds = ["60", "300", "900"].includes(view.kind) ? view.kind : undefined;
  try {
    const data = await api(url(telemetryPath(id, "history"), {
      view: "chart", run_id: view.run, message_type: historyFilters.message_type, seconds, start, end
    }), {signal});
    if (signal.aborted || discardTelemetryResponse || view !== chartView) return;
    view.loaded = true;
    if (!data.range) return chartMessage("No observations in this run.");
    const traces = visibleMetrics().map((metric) => chartTrace(data.series[metric[0]], metric, true));
    await renderTelemetryChart(traces, data.range);
    text("chart-view", traces.some((trace) => trace.y.length) ? "Stored observations · Scrolling paused"
      : "No measurements in this range");
  } catch {
    if (signal.aborted || discardTelemetryResponse || view !== chartView) return;
    view.loaded = true;
    text("chart-view", "Unable to load run history. Select a range to retry.");
  }
}

function resetChart() {
  liveChart = undefined;
  chartView = undefined;
  chartRunKey = undefined;
  knownRuns = [];
  byId("chart-run")?.replaceChildren(new Option("Current run", ""));
  byId("history-runs")?.replaceChildren();
  byId("chart-range").value = "60";
  byId("chart-follow").disabled = true;
}

function resetOverview(connection, explanation) {
  for (const id of ["freshness", "source", "received", "altitude", "battery", "coordinates", "mode", "armed",
    "authentication", "transport", "profile", "run"]) text(id, dash);
  byId("battery-warning").hidden = true;
  text("connection", connection, connection === "Loading…" ? "" : "warning");
  chartMessage(explanation);
  resetChart();
}

async function refreshRunChoices(id, run, signal) {
  if (chartRunKey === run) return;
  const runs = await api(url(telemetryPath(id, "history"), {view: "runs"}), {signal});
  if (signal.aborted || discardTelemetryResponse) return;
  knownRuns = runs;
  chartRunKey = run;
  const label = (item) => plotTime(item.started_at_utc).slice(0, 19) + " UTC · " + item.id.slice(0, 8);
  if (historyPage) {
    byId("history-runs").replaceChildren(...runs.map((item) => new Option(label(item), item.id)));
  } else {
    byId("chart-run").replaceChildren(new Option("Current run", ""), ...runs.map((item) =>
      new Option(label(item), item.id)
    ));
    byId("chart-run").value = chartView?.run || "";
  }
}

async function telemetry(id, signal) {
  if (!id) return resetOverview("Unavailable", "No UAVs are available to this account.");
  const option = uav.selectedOptions[0];
  let snapshot;
  try {
    if (option.dataset.suspended !== "1") {
      snapshot = await api(url(telemetryPath(id, "snapshot"), {
        after_id: chartView ? undefined : liveChart?.afterId, include_chart: !chartView
      }), {signal});
    }
  } catch (error) {
    if (error.status !== 403) throw error;
  }
  if (!snapshot) {
    const rows = await api("/api/uavs", {signal});
    if (signal.aborted || discardTelemetryResponse) return;
    const current = rows.find((row) => row.uav_id === id);
    if (!current) return resetOverview("Unavailable", "This UAV is no longer available.");
    option.dataset.suspended = current.suspended ? "1" : "0";
    option.textContent = current.display_name + (current.suspended ? " (suspended)" : "");
    if (current.suspended) {
      return resetOverview("Suspended", "Stored observations are available in telemetry history.");
    }
    snapshot = await api(telemetryPath(id, "snapshot"), {signal});
  }
  if (signal.aborted || discardTelemetryResponse) return;
  const {latest, metrics, run_id: run} = snapshot;
  const connected = snapshot.connection === "connected";
  const metric = (kind) => metrics[kind] && {...metrics[kind], age_ms: snapshot.metric_ages_ms?.[kind]};
  const position = metric("GLOBAL_POSITION_INT");
  const heartbeat = metric("HEARTBEAT");
  const power = metric("SYS_STATUS");
  const batteries = [power, metric("BATTERY_STATUS")]
    .filter((row) => Number.isInteger(row?.battery_remaining_pct) && row.battery_remaining_pct >= 0 && row.battery_remaining_pct <= 100)
    .sort((a, b) => Date.parse(b.received_at_utc) - Date.parse(a.received_at_utc) || b.id - a.id);
  const battery = batteries.find((row) => metricFreshness(row) === "fresh") ?? batteries[0];
  const altitudeFreshness = metricFreshness(position, "altitude_home_m");
  const batteryFreshness = metricFreshness(battery);
  const latestFreshness = freshnessFromAge(snapshot.latest_age_ms);
  const heartbeatFreshness = metricFreshness(heartbeat);
  const freshnesses = [latestFreshness, altitudeFreshness, batteryFreshness, heartbeatFreshness];
  const freshness = !latest ? "No observations"
    : freshnesses.includes("clock_mismatch") ? "Clock mismatch"
    : freshnesses.includes("stale") ? "Stale"
    : freshnesses.includes("unavailable") ? "Unavailable"
    : "Fresh";
  text("connection", connected ? "Connected" : "Disconnected", connected ? "good" : "warning");
  text("freshness", freshness, freshness === "Fresh" ? "good" : "warning");
  text("source", source(snapshot.source));
  text("received", latest?.received_at_utc);
  text("altitude", altitudeFreshness === "fresh" ? position?.altitude_home_m?.toFixed(1) : dash);
  const voltage = latest?.profile === "sitl-signed" && metricFreshness(power, "battery_voltage_v") === "fresh"
    ? power.battery_voltage_v : undefined;
  const batteryView = batteryPresentation(battery, batteryFreshness, voltage);
  text("battery", batteryView.pct, batteryView.tone);
  byId("battery-warning").hidden = !batteryView.label;
  text("battery-warning", batteryView.label, batteryView.tone);
  text("coordinates", metricFreshness(position, "lat_deg") === "fresh" && metricFreshness(position, "lon_deg") === "fresh"
    ? position.lat_deg.toFixed(5) + " / " + position.lon_deg.toFixed(5) : dash);
  text("mode", heartbeatFreshness === "fresh" ? heartbeat.mode : dash);
  text("armed", heartbeatFreshness !== "fresh" || heartbeat.armed == null ? dash : heartbeat.armed ? "Armed" : "Disarmed");
  text("authentication", authentication(latest?.authentication), latest?.authentication === "verified" ? "good" : "");
  text("transport", latest?.gateway_sequence != null ? "Accepted via TLS 1.3 mTLS" : "No committed mTLS observation");
  text("profile", latest?.profile);
  text("run", run);
  await refreshRunChoices(id, run, signal);
  if (signal.aborted || discardTelemetryResponse) return;
  if (chartView) return drawRunChart(id, signal);
  if (!latest) {
    liveChart = undefined;
    byId("chart-follow").disabled = true;
    return chartMessage("No observations in the selected UAV’s current run.");
  }
  await drawLiveChart(snapshot);
}

async function drawAnomalyChart(windows) {
  const chart = byId("ids-chart");
  const state = byId("ids-chart-state");
  const rows = windows.filter((row) => Number.isFinite(row.score))
    .sort((a, b) => a.window_end.localeCompare(b.window_end));
  if (!rows.length || !window.Plotly) {
    idsChartKey = undefined;
    chart.hidden = true;
    state.hidden = false;
    text("ids-chart-state", "No scored windows in this scope.");
    return;
  }
  const key = JSON.stringify(rows.map(({id, score, threshold}) => [id, score, threshold]));
  if (idsChartKey === key) return;
  state.hidden = true;
  chart.hidden = false;
  const x = rows.map((row) => plotTime(row.window_end));
  await window.Plotly.react(chart, [
    {
      x, y: rows.map((row) => row.score), name: "Score", type: "scatter", mode: "markers",
      text: rows.map((row) => profileLabel(row.profile)),
      marker: {size: 8, color: rows.map((row) => row.status === "anomaly" ? "#ffaf7b" : "#cbe86a")},
      hovertemplate: "%{text}<br>Score %{y:.3f}<extra></extra>"
    },
    {
      x, y: rows.map((row) => row.threshold), name: "Advisory threshold", type: "scatter", mode: "markers",
      marker: {size: 7, color: "#a5b3a8", symbol: "line-ew"},
      hovertemplate: "Threshold %{y:.3f}<extra></extra>"
    }
  ], {
    paper_bgcolor: "#1b1c18", plot_bgcolor: "#1b1c18", font: {color: "#d4d5cd"},
    margin: {l: 50, r: 18, t: 16, b: 55}, legend: {orientation: "h"},
    xaxis: {type: "date", title: {text: "Window end (UTC)"}, gridcolor: "#3b4038"},
    yaxis: {gridcolor: "#3b4038", zerolinecolor: "#3b4038"}
  }, {responsive: true, displayModeBar: false});
  idsChartKey = key;
}

async function securityOverview(id, signal) {
  const summary = role !== "administrator" && !id ? {} :
    await api(url("/api/ids/overview", {uav_id: id}), {signal});
  signal.throwIfAborted();
  text("ids-connection", ...indicator(summary.connection, {
    connected: "Connected", disconnected: "Disconnected", suspended: "Suspended"
  }, "connected"));
  text("ids-profile", profileLabel(summary.profile));
  text("ids-gateways", summary.authenticated_gateways);
  text("ids-accepted", summary.accepted_messages);
  text("ids-verified", summary.verified_messages);
  if (role === "viewer") return;
  text("ids-health", ...mlHealth(summary.ml_state));
  text("ids-rejected", summary.rejected_messages);
  text("ids-anomalies", summary.anomalies);
  text("ids-open", summary.open_incidents);
  for (const level of ["critical", "warning", "informational"]) {
    text("ids-" + level, summary.alert_counts?.[level], level);
  }
  table("ids-events", summary.recent_events ?? [], [
    ["Time (UTC)", "at_utc"], ["UAV", "uav_id"], ["Reason", "reason"], ["Run", "run_id"]
  ], id || role === "administrator" ? "No security events recorded in this scope." : "No UAV is assigned.");
  await drawAnomalyChart(summary.recent_windows ?? []);
}

function detectionEvidence(row) {
  const details = element("details");
  details.className = "detection-evidence";
  details.append(element("summary", "View evidence"));
  const list = element("dl");
  for (const [name, value] of Object.entries(row.feature_values ?? {})) {
    list.append(element("dt", name.replaceAll("_", " ")), element("dd", Number.isFinite(value) ? value.toFixed(3) : value));
  }
  if (row.alert_id) list.append(element("dt", "Alert"), element("dd", row.alert_id));
  for (const event of row.evidence ?? []) {
    list.append(element("dt", "Security event " + event.event_id), element("dd", event.reason + " · " + event.at_utc));
  }
  if (!list.childElementCount) list.append(element("dd", "No additional evidence."));
  details.append(list);
  return details;
}

async function intrusion(id, signal) {
  const result = role === "operator" && !id ? {rows: []} : await api(url("/api/ids/detections", {
    ...detectionFilters, uav_id: id, offset: detectionOffset, limit: detectionPageSize
  }), {signal});
  signal.throwIfAborted();
  detectionNextOffset = result.next_offset ?? null;
  text("detection-page", "Page " + (detectionOffset / detectionPageSize + 1));
  byId("detection-previous").disabled = detectionOffset === 0;
  byId("detection-next").disabled = detectionNextOffset === null;
  table("detections", result.rows, [
    ["Window end (UTC)", "window_end"], ["UAV", "uav_id"], ["Run", "run_id"],
    ["Profile", (row) => profileLabel(row.profile)],
    ["Assessment", (row) => ({normal: "Normal", anomaly: "Anomaly", insufficient: "Insufficient observations"})[row.status]],
    ["Source", (row) => ({ml: "ML advisory", hybrid: "Rule and ML evidence"})[row.detection_source]],
    ["Severity", "severity"],
    ["Score / threshold", (row) => Number.isFinite(row.score)
      ? row.score.toFixed(3) + " / " + (Number.isFinite(row.threshold) ? row.threshold.toFixed(3) : dash) : dash],
    ["Model", "model_version"], ["Evidence", detectionEvidence]
  ], id || role === "administrator" ? "No communication assessments match these filters." : "No UAV is assigned.");
}

function drawModelAnalytics(benchmark, anomaly) {
  text("benchmark-description", benchmark
    ? [benchmark.source, benchmark.model_version].filter(Boolean).join(" · ")
    : "No offline benchmark results are available.");
  text("anomaly-description", anomaly
    ? [profileLabel(anomaly.profile), anomaly.model_version].filter(Boolean).join(" · ")
    : "No runtime anomaly evaluation is available.");

  const metricColumns = [
    ["Accuracy", (row) => percent(row.accuracy)], ["Precision", (row) => percent(row.precision)],
    ["Recall", (row) => percent(row.recall)],
    ["False positives", (row) => percent(row.false_positive_rate)],
    ["False negatives", (row) => percent(row.false_negative_rate)],
    ["PR-AUC", (row) => percent(row.pr_auc)],
    ["p95 inference (ms)", (row) => (row.inference_latency_p95_ms ?? row.inference_latency_ms?.p95)?.toFixed(3)]
  ];
  const modelMetrics = [];
  for (const task of ["binary", "multiclass"]) {
    for (const [key, label] of [["random_forest", "Random Forest"], ["baseline", "Dummy"]]) {
      const metrics = benchmark?.[task]?.[key];
      if (metrics) modelMetrics.push({model: label, task, ...metrics});
    }
  }
  table("benchmark-metrics", modelMetrics, [
    ["Model", "model"], ["Task", "task"], ...metricColumns,
    ["Macro F1", (row) => percent(row.macro_f1)], ["Weighted F1", (row) => percent(row.weighted_f1)],
    ["Training (s)", (row) => row.training_seconds?.toFixed(2)], ["Model bytes", "model_size_bytes"]
  ], "Train the benchmark to see measured results.");

  const multiclass = benchmark?.multiclass?.random_forest;
  byId("benchmark-details").hidden = !multiclass;
  if (multiclass) {
    const split = benchmark.split;
    const partitions = ["train", "validation", "test"].filter((key) => split?.[key])
      .map((key) => ({partition: key, ...split[key]}));
    text("benchmark-split-description", split
      ? "Shared endpoint pairs " + display(split.endpoint_pair_overlap)
        + " · Shared predictor vectors " + display(split.predictor_vector_overlap)
      : "Split information is unavailable.");
    table("benchmark-split", partitions, [
      ["Partition", "partition"], ["Rows", "rows"], ["Endpoint pairs", "endpoint_pairs"],
      ...multiclass.labels.map((label) => [label, (row) => row.class_counts?.[label]])
    ], "Split sizes are unavailable.");
    const classes = Array.isArray(multiclass.per_class) ? multiclass.per_class :
      Object.entries(multiclass.per_class ?? {}).map(([label, stats]) => ({label, ...stats}));
    table("benchmark-classes", classes, [
      ["Class", "label"], ["Precision", (row) => percent(row.precision)], ["Recall", (row) => percent(row.recall)],
      ["F1", (row) => percent(row.f1 ?? row["f1-score"])], ["Support", "support"]
    ], "Per-class results are unavailable.");
    const labels = multiclass.labels ?? [];
    const matrix = (multiclass.confusion_matrix ?? []).map((counts, index) => ({label: labels[index], counts}));
    table("benchmark-confusion", matrix, [
      ["Known ↓ / predicted →", "label"], ...labels.map((label, index) => [label, (row) => row.counts[index]])
    ], "Confusion matrix is unavailable.");
    const importances = Array.isArray(multiclass.feature_importance) ? multiclass.feature_importance :
      Object.entries(multiclass.feature_importance ?? {}).map(([feature, importance]) => ({feature, importance}));
    table("benchmark-importance", importances.sort((a, b) => (b.importance ?? b.mean) - (a.importance ?? a.mean)).slice(0, 8), [
      ["Feature", "feature"], ["Importance", (row) => (row.importance ?? row.mean)?.toFixed(4)]
    ], "Feature importance is unavailable.");
  }

  const anomalyRows = anomaly?.metrics ? [{...anomaly.metrics, inference_latency_ms: anomaly.inference_latency_ms}] : [];
  table("anomaly-metrics", anomalyRows, [
    ...metricColumns, ["F1", (row) => percent(row.f1)], ["Coverage", (row) => percent(row.coverage)],
    ["Recall incl. unscored windows", (row) => percent(row.recall_including_unscored)]
  ], "Train the synthetic anomaly model to see measured results.");
  const scenarios = Array.isArray(anomaly?.per_scenario) ? anomaly.per_scenario :
    Object.entries(anomaly?.per_scenario ?? {}).map(([scenario, values]) => ({scenario, ...values}));
  table("anomaly-scenarios", scenarios, [
    ["Held-out scenario", "scenario"], ["Windows", (row) => row.windows ?? row.total],
    ["Scored", "scored_windows"], ["Flagged", "detected_windows"], ["Sessions", "sessions"]
  ], "No per-scenario results are available.");
  const comparison = anomaly?.comparison;
  byId("anomaly-comparison").hidden = !comparison;
  if (comparison) {
    text("anomaly-comparison-scope", comparison.scope);
    const methods = [["rule_only", "Rules only"], ["ml_only", "ML only"], ["hybrid", "Hybrid"]];
    table("anomaly-comparison-results", methods.map(([key, label]) => ({
      label, ...comparison[key], inference_latency_ms: comparison[key]?.decision_latency_ms
    })), [
      ["Method", "label"], ...metricColumns.filter(([label]) => label !== "PR-AUC"),
      ["Coverage", (row) => percent(row.coverage)]
    ], "No detection comparison is available.");
  }
}

async function analytics(_id, signal) {
  const [models, replay] = await Promise.all([
    api("/api/ids/models", {signal}), api("/api/ids/replay", {signal})
  ]);
  signal.throwIfAborted();
  drawModelAnalytics(models.benchmark, models.anomaly);
  loadReplay(replay);
}

async function history(id, signal) {
  const exportLink = byId("export");
  if (!id) {
    if (exportLink) exportLink.hidden = true;
    byId("history").textContent = "No UAVs are available to this account.";
    return chartMessage("No observations to plot.");
  }
  let snapshot;
  const selected = historyFilters.run_id;
  if (uav.selectedOptions[0].dataset.suspended !== "1") {
    try {
      snapshot = await api(url(telemetryPath(id, "snapshot"), {
        after_id: liveChart?.afterId,
        include_chart: !chartView && (!selected || !chartRunKey || selected === chartRunKey)
      }), {signal});
    } catch (error) {
      if (error.status !== 403) throw error;
    }
  }
  if (signal.aborted || discardTelemetryResponse) return;
  await refreshRunChoices(id, snapshot?.run_id ?? null, signal);
  if (signal.aborted || discardTelemetryResponse) return;
  const run = selected || snapshot?.run_id || knownRuns[0]?.id;
  if (run !== historyRun) {
    historyRun = run;
    offset = 0;
    historyAnchor = undefined;
  }
  const rows = run ? await api(url(telemetryPath(id, "history"), {
    ...historyFilters, run_id: run, offset, through_id: historyAnchor, limit: pageSize + 1
  }), {signal}) : [];
  if (signal.aborted || discardTelemetryResponse) return;
  if (offset === 0) historyNewestId = rows[0]?.id;
  const displayed = rows.slice(0, pageSize);
  text("page-number", "Page " + (offset / pageSize + 1));
  byId("previous").disabled = offset === 0;
  byId("next").disabled = rows.length <= pageSize;
  if (exportLink) {
    exportLink.href = url(telemetryPath(id, "export"), {
      ...historyFilters, run_id: run, through_id: historyAnchor
    });
    exportLink.hidden = !run;
  }
  const key = JSON.stringify([id, run, historyFilters.message_type, displayed.map((row) => row.id)]);
  if (historyRows !== key) {
    historyRows = key;
    const type = historyFilters.message_type;
    const position = [["Altitude (m)", "altitude_home_m"], ["Groundspeed (m/s)", "groundspeed_m_s"],
      ["Latitude", "lat_deg"], ["Longitude", "lon_deg"]];
    const power = [["Battery (%)", "battery_remaining_pct"], ["Current (A)", "battery_current_a"]];
    const heartbeat = [["Mode", "mode"], ["Armed", (row) => row.armed == null ? dash : row.armed ? "Yes" : "No"]];
    table("history", displayed, [
      ["Observed (UTC)", "received_at_utc"], ["Run", "run_id"], ["Source", (row) => source(row.source)],
      ["Message", "message_type"],
      ...(!type || type === "GLOBAL_POSITION_INT" ? position : []),
      ...(!type || type === "SYS_STATUS" || type === "BATTERY_STATUS" ? power : []),
      ...(!type || type === "SYS_STATUS" ? [["Voltage (V)", "battery_voltage_v"]] : []),
      ...(!type || type === "HEARTBEAT" ? heartbeat : []),
      ["MAVLink", "authentication"]
    ], "No observations match these filters.");
  }
  if (!run) return chartMessage("No observations to plot.");
  if (!chartView && (run !== snapshot?.run_id || snapshot?.ended_at_utc || historyPaused)) {
    chartView = {kind: "full", run};
    byId("chart-range").value = "full";
    byId("chart-follow").disabled = false;
  }
  if (chartView) return drawRunChart(id, signal);
  if (snapshot.latest) await drawLiveChart(snapshot);
  else chartMessage("Waiting for the current run's first observation.");
}

function incidentEditor(row, id) {
  const statuses = {open: "Open", acknowledged: "Acknowledged", resolved: "Resolved"};
  const record = element("div");
  record.className = "incident-record";
  const summary = element("div");
  summary.className = "incident-summary";
  const badge = element("span", statuses[row.status]);
  badge.className = "pill";
  badge.dataset.tone = {open: "warning", acknowledged: "informational", resolved: "good"}[row.status];
  const preview = element("p", row.note || "No note yet");
  preview.className = row.note ? "incident-note" : "incident-note muted";
  const edit = element("button", "Edit");
  edit.type = "button";
  edit.id = "edit-incident-" + row.id;
  edit.setAttribute("aria-label", "Edit incident " + row.id);
  summary.append(badge, edit, preview);

  const form = element("form");
  form.className = "incident-edit";
  form.hidden = true;
  const statusLabel = element("label", "Status");
  const status = element("select");
  status.setAttribute("aria-label", "Incident " + row.id + " status");
  for (const [value, label] of Object.entries(statuses)) status.add(new Option(label, value));
  statusLabel.append(status);
  const noteLabel = element("label", "Note");
  const note = element("textarea");
  note.setAttribute("aria-label", "Incident " + row.id + " note");
  note.maxLength = 1000;
  note.rows = 3;
  noteLabel.append(note);
  const controls = element("div");
  controls.className = "incident-actions";
  const save = element("button", "Save changes");
  save.type = "submit";
  save.className = "primary";
  const cancel = element("button", "Cancel");
  cancel.type = "button";
  controls.append(save, cancel);
  form.append(statusLabel, noteLabel, controls);

  edit.addEventListener("click", () => {
    status.value = row.status;
    note.value = row.note ?? "";
    summary.hidden = true;
    form.hidden = false;
    note.focus();
  });
  cancel.addEventListener("click", () => {
    form.hidden = true;
    summary.hidden = false;
    edit.focus();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (save.disabled) return;
    action(save, async () => {
      const data = {status: status.value, note: note.value};
      cancel.disabled = status.disabled = note.disabled = true;
      try {
        await api(url("/api/incidents/" + row.id, {uav_id: id}), {method: "PATCH", data});
        feedback("Incident saved.");
        await refresh();
        byId(edit.id)?.focus();
      } finally {
        cancel.disabled = status.disabled = note.disabled = false;
      }
    });
  });
  record.append(summary, form);
  return record;
}

async function security(id, signal) {
  const scope = {uav_id: id};
  const levels = ["critical", "warning", "informational"];
  for (const level of levels) text(level, dash, level);
  for (const item of ["alerts", "incidents", "events"]) text(item, "Loading…");
  if (role === "operator" && !id) {
    for (const item of ["alerts", "incidents", "events"]) text(item, "No UAV is assigned.");
    return;
  }
  const [summary, alerts, incidents, events] = await Promise.all([
    api(url("/api/monitoring/summary", scope), {signal}),
    api(url("/api/alerts", {...scope, severity: byId("severity").value}), {signal}),
    api(url("/api/incidents", scope), {signal}),
    api(url("/api/security-events", scope), {signal})
  ]);
  if (signal.aborted) return;
  for (const level of levels) text(level, summary.alerts[level], level);
  const linked = new Set(incidents.map((row) => row.alert_id));
  table("alerts", alerts, [
    ["Last seen (UTC)", "last_seen_at"], ["UAV", "uav_id"], ["Category", "kind"],
    ["Severity", (row) => {
      const badge = element("span", row.severity);
      badge.className = "pill";
      badge.dataset.tone = row.severity;
      return badge;
    }],
    ["Occurrences", "occurrences"], ["Action", (row) => {
      if (linked.has(row.id)) return "Incident linked";
      const button = element("button", "Open incident");
      button.type = "button";
      button.addEventListener("click", () => {
        const form = byId("incident-form");
        form.reset();
        form.elements.alert_id.value = row.id;
        incidentScope = id;
        form.hidden = false;
        form.elements.note.focus();
      });
      return button;
    }]
  ], "No alerts in this scope.");
  table("incidents", incidents, [
    ["ID", "id"], ["Alert", "alert_id"], ["UAV", "uav_id"], ["Updated (UTC)", "updated_at"],
    ["Status and note", (row) => incidentEditor(row, id)]
  ], "No incidents in this scope.");
  table("events", events, [
    ["Time (UTC)", "at_utc"], ["UAV", "uav_id"], ["Reason", "reason"], ["Run", "run_id"]
  ], "No recorded transport events in this scope.");
}

async function admin(id, signal) {
  byId("assign-uav").hidden = true;
  byId("suspend").hidden = true;
  text("devices", "Loading…");
  const [users, devices] = await Promise.all([
    api("/api/users", {signal}), id ? api(url("/api/devices", {uav_id: id}), {signal}) : []
  ]);
  if (signal.aborted) return;
  table("users", users, [["Username", "username"], ["Role", "role"]], "No local users.");
  table("devices", devices, [
    ["UAV", "uav_id"], ["Gateway", "gateway_id"], ["Profile", "profile"], ["Expires (UTC)", "expires_at_utc"],
    ["Revoked (UTC)", "revoked_at_utc"], ["Registry state", (row) => row.suspended ? "Suspended" : "Enabled"]
  ], "No UAV registered.");
  if (!devices.length) return;
  const assignment = byId("assign-uav");
  assignment.elements.username.replaceChildren(...users.map((row) => new Option(row.username, row.username)));
  assignment.hidden = false;
  const suspend = byId("suspend");
  suspend.hidden = false;
  suspend.dataset.next = String(!devices[0].suspended);
  suspend.textContent = devices[0].suspended ? "Resume UAV" : "Suspend UAV";
}

const communicationChecks = ["signing", "tls", "mtls", "replay", "sequence", "integrity",
  "authorization", "position", "policy"];
const communicationStates = {
  active: ["Active", "good"],
  verified: ["Verified", "good"],
  rejected: ["Rejected", "critical"],
  stale: ["Stale", "warning"],
  unavailable: ["Unavailable", "warning"],
  idle: ["Idle", ""],
  not_applicable: ["Not applicable", ""]
};
const communicationProfiles = {
  "sitl-signed": "Signed ArduCopter SITL",
  "sitl-unsigned-dev": "Unsigned ArduCopter SITL (development)",
  synthetic: "Synthetic observations (unsigned)"
};
const communicationEventColumns = [["Time (UTC)", "at_utc"], ["Reason", "reason"]];

function communicationState(id, state) {
  text(id, ...(communicationStates[state] ?? communicationStates.unavailable));
}

function drawCommunication(data, missingMessage) {
  const run = data?.run;
  const profile = run?.profile;
  const configured = data?.configured_profiles.map((item) => communicationProfiles[item]);
  text("comm-source", communicationProfiles[profile]
    ?? (configured?.length ? "Configured · " + configured.join(", ")
      : missingMessage || "No secure run recorded."));
  text("comm-run", run?.run_id);
  text("comm-gateway", run?.gateway_id);
  text("comm-sampled", data?.sampled_at_utc);
  communicationState("comm-connection", data?.connection);
  for (const key of ["accepted", "verified", "rejected"]) text("comm-" + key, data?.counts[key]);

  text("comm-signing-detail", profile === "synthetic"
    ? "Synthetic observations contain no signed MAVLink frames."
    : profile === "sitl-unsigned-dev"
      ? "This development profile admits unsigned MAVLink frames."
      : "Verifies the original signed MAVLink 2 frames.");
  text("comm-integrity-detail", {
    "sitl-signed": "Checks frame structure, MAVLink checksum and cryptographic signature.",
    "sitl-unsigned-dev": "Checks frame structure and MAVLink checksum over the protected channel.",
    synthetic: "Checks sample fields and types. TLS protects the gateway-to-backend payload in transit."
  }[profile] ?? "Validation depends on the communication profile.");

  for (const key of communicationChecks) {
    const check = data?.checks[key];
    communicationState("comm-" + key + "-state", check?.status);
    const proof = byId("comm-" + key + "-proof");
    const denial = byId("comm-" + key + "-denial");
    if (key === "position") {
      proof.textContent = check?.observed_at_utc ? "Observed " + check.observed_at_utc : "";
      denial.textContent = check?.age_ms == null ? "" : check.age_ms < 0
        ? "The observation timestamp is ahead of the backend clock."
        : (check.age_ms / 1000).toFixed(1) + " s old · limit " + check.max_age_ms / 1000 + " s";
      continue;
    }
    const transport = key === "tls" || key === "mtls";
    proof.textContent = transport
      ? check?.last_verified_at_utc ? "Handshake " + check.last_verified_at_utc : ""
      : check ? check.verified + " accepted"
        + (check.last_verified_at_utc ? " · latest evidence " + check.last_verified_at_utc : "") : "";
    denial.textContent = !transport && check ? check.rejected + " rejected"
      + (check.last_rejected_at_utc ? " · latest " + check.last_rejected_at_utc : "") : "";
    if (data?.registration_denied && (key === "authorization" || key === "policy")) {
      denial.textContent += " · run certificate is no longer authorized";
    }
  }
  table("comm-observations", data?.observations ?? [], [
    ["Observed (UTC)", "received_at_utc"], ["Sequence", "gateway_sequence"],
    ["Message", "message_type"], ["MAVLink signing", (row) => row.authentication === "verified"
      ? "Verified" : profile === "sitl-signed" ? "Unverified" : "Not applicable"]
  ], missingMessage || "No observations committed for this run.");
  table("comm-events", data?.events ?? [], communicationEventColumns,
    missingMessage || "No events attributed to this run.");
  table("comm-runs", data?.runs ?? [], [
    ["Run ID", "run_id"], ["Source", (row) => communicationProfiles[row.profile]],
    ["Gateway", "gateway_id"], ["Opened (UTC)", "started_at_utc"],
    ["Closed (UTC)", "ended_at_utc"], ["Last sequence", "last_sequence"]
  ], missingMessage || "No secure runs recorded for this UAV.");
}

async function secureCommunication(id, signal) {
  const [data, system] = await Promise.all([
    id ? api("/api/uavs/" + encodeURIComponent(id) + "/secure-communication", {signal}) : null,
    role === "administrator" ? api("/api/secure-communication/transport-events", {signal}) : null
  ]);
  signal.throwIfAborted();
  drawCommunication(data, id ? "" : "No UAV selected.");
  if (system) {
    text("comm-transport-count", system.rejected + " recorded",
      system.rejected ? "warning" : "");
    table("comm-transport-events", system.events, communicationEventColumns,
      "No handshake failures recorded.");
  }
}

const loaders = {
  "/": securityOverview, "/intrusion": intrusion, "/ml": analytics,
  "/telemetry": telemetry, "/history": history, "/security": security, "/administration": admin,
  "/secure-communication": secureCommunication
};

async function refresh() {
  if (telemetryPage && pending) {
    refreshAgain = true;
    discardTelemetryResponse = true;
    return;
  }
  pending?.abort();
  const controller = new AbortController();
  pending = controller;
  discardTelemetryResponse = false;
  const timeout = telemetryPage || securityOverviewPage || communicationPage ? setTimeout(() => {
    controller.abort(new DOMException("Refresh timed out.", "TimeoutError"));
  }, 5000) : undefined;
  try {
    await loaders[page](uav?.value ?? "", controller.signal);
    controller.signal.throwIfAborted();
    if ((telemetryPage || securityOverviewPage || communicationPage) && byId("feedback").dataset.error === "true") feedback();
  } catch (error) {
    if (controller.signal.aborted ? controller.signal.reason?.name !== "TimeoutError" : error.name === "AbortError") return;
    if (flightPage) {
      if (chartView) {
        text("connection", "Unknown", "warning");
        text("freshness", "Unavailable", "warning");
        for (const id of ["altitude", "battery", "coordinates", "mode", "armed"]) text(id, dash);
        byId("battery-warning").hidden = true;
      } else {
        resetOverview("Unknown", "Telemetry could not be refreshed.");
      }
    }
    if (securityOverviewPage) {
      text("ids-connection", "Unknown", "warning");
      if (byId("ids-health")) text("ids-health", "Unknown", "warning");
    }
    if (communicationPage) {
      drawCommunication(null, "Communication evidence unavailable.");
      if (role === "administrator") {
        text("comm-transport-count", "Unavailable", "warning");
        text("comm-transport-events", "Handshake history unavailable.");
      }
    }
    if (page === "/intrusion") text("detections", "Could not load communication assessments.");
    if (page === "/ml") {
      drawModelAnalytics(null, null);
      loadReplay({examples: []});
    }
    if (historyPage) feedback("Could not refresh history. The last loaded observations are shown.", true);
    if (page === "/security") for (const item of ["alerts", "incidents", "events"]) text(item, "Could not load records.");
    if (page === "/administration") text("devices", "Could not load registry.");
    if (!historyPage) feedback(error.message, true);
  } finally {
    clearTimeout(timeout);
    if (pending === controller) {
      pending = undefined;
      if (refreshAgain) {
        refreshAgain = false;
        refresh();
      }
    }
  }
}

function refreshUavs(selected) {
  return api("/api/uavs").then((rows) => {
    uav.replaceChildren(...rows.map((row) => {
      const option = new Option(row.display_name + (row.suspended ? " (suspended)" : ""), row.uav_id);
      option.dataset.suspended = row.suspended ? "1" : "0";
      return option;
    }));
    uav.value = selected;
    refresh();
  });
}

bindForm("login", async (data) => {
  try {
    await api("/api/login", {method: "POST", data});
    location.replace("/");
  } finally {
    byId("login").elements.password.value = "";
  }
});
logout?.addEventListener("click", () => action(logout, async () => {
  await api("/api/logout", {method: "POST"});
  location.replace("/");
}));
uav?.addEventListener("change", () => {
  offset = 0;
  detectionOffset = 0;
  historyAnchor = undefined;
  feedback();
  if (flightPage) resetOverview("Loading…", "Loading telemetry…");
  if (communicationPage) drawCommunication(null, "Loading communication evidence…");
  if (securityOverviewPage) {
    for (const id of ["ids-profile", "ids-gateways", "ids-accepted", "ids-verified", "ids-rejected",
      "ids-anomalies", "ids-open", "ids-critical", "ids-warning", "ids-informational"]) {
      if (byId(id)) text(id, dash);
    }
    text("ids-connection", "Checking…");
    if (byId("ids-health")) text("ids-health", "Checking…");
    if (byId("ids-events")) {
      text("ids-events", "Loading…");
      drawAnomalyChart([]);
    }
  }
  if (historyPage) {
    historyFilters.run_id = "";
    byId("filters").elements.run_id.value = "";
    historyRows = undefined;
    resetChart();
    chartMessage("Loading…");
  }
  if (page === "/security") byId("incident-form").hidden = true;
  refresh();
});
byId("chart-follow")?.addEventListener("click", (event) => {
  historyPaused = false;
  offset = 0;
  historyAnchor = undefined;
  if (byId("chart-pause")) byId("chart-pause").disabled = false;
  chartView = undefined;
  liveChart = undefined;
  if (byId("chart-run")) byId("chart-run").value = "";
  byId("chart-range").value = "60";
  event.currentTarget.disabled = true;
  refresh();
});
byId("chart-pause")?.addEventListener("click", (event) => {
  historyPaused = true;
  refreshAgain = false;
  discardTelemetryResponse = true;
  event.currentTarget.disabled = true;
  byId("chart-follow").disabled = false;
  if (!chartView && liveChart?.run) {
    const range = utcRange(byId("chart").layout?.xaxis?.range || []);
    if (range) chartView = {kind: "custom", range, run: liveChart.run, loaded: true};
  }
  text("chart-view", "Live updates paused");
});
byId("chart-run")?.addEventListener("change", () => chooseChartView("full"));
byId("chart-range")?.addEventListener("change", (event) => chooseChartView(event.currentTarget.value));
bindForm("filters", (data) => {
  const run = data.run_id.trim();
  if (run !== (historyFilters.run_id || "")) {
    chartView = undefined;
    liveChart = undefined;
    byId("chart-range").value = "60";
  } else if (chartView) {
    chartView = {...chartView, loaded: false};
  }
  historyFilters = {...data, run_id: run};
  offset = 0;
  historyAnchor = undefined;
  return refresh();
});
byId("previous")?.addEventListener("click", () => {
  offset -= pageSize;
  if (!offset) historyAnchor = undefined;
  refresh();
});
byId("next")?.addEventListener("click", () => {
  if (!offset) historyAnchor = historyNewestId;
  offset += pageSize;
  refresh();
});
byId("severity")?.addEventListener("change", refresh);
bindForm("detection-filters", (data) => {
  detectionFilters = {...data, run_id: data.run_id.trim()};
  detectionOffset = 0;
  return refresh();
});
byId("detection-previous")?.addEventListener("click", () => {
  detectionOffset = Math.max(0, detectionOffset - detectionPageSize);
  refresh();
});
byId("detection-next")?.addEventListener("click", () => {
  if (detectionNextOffset === null) return;
  detectionOffset = detectionNextOffset;
  refresh();
});
byId("replay-previous")?.addEventListener("click", () => {
  pauseReplay();
  replayIndex = Math.max(0, replayIndex - 1);
  drawReplay();
});
byId("replay-next")?.addEventListener("click", () => {
  pauseReplay();
  replayIndex = Math.min(replayExamples.length - 1, replayIndex + 1);
  drawReplay();
});
byId("replay-play")?.addEventListener("click", () => {
  if (replayTimer !== undefined) return pauseReplay();
  if (replayIndex >= replayExamples.length - 1) {
    replayIndex = 0;
    drawReplay();
  }
  byId("replay-play").textContent = "Pause";
  replayTimer = setInterval(() => {
    replayIndex++;
    drawReplay();
    if (replayIndex >= replayExamples.length - 1) pauseReplay();
  }, 1400);
});
bindForm("incident-form", async (data, form) => {
  await api(url("/api/incidents", {uav_id: incidentScope}), {method: "POST", data});
  form.hidden = true;
  feedback("Incident created.");
  refresh();
});
byId("audit")?.parentElement.addEventListener("toggle", (event) => {
  if (!event.currentTarget.open) return;
  api("/api/audit").then((rows) => table("audit", rows, [
    ["Time (UTC)", "at_utc"], ["Actor", "actor"], ["Action", "action"], ["Resource", "resource"],
    ["Decision", (row) => row.allowed ? "Allowed" : "Denied"]
  ], "No audit records.")).catch(() => text("audit", "Unable to load audit records."));
});
bindForm("create-user", async (data, form) => {
  try {
    await api("/api/users", {method: "POST", data});
    form.reset();
    feedback("User created.");
    refresh();
  } finally {
    form.elements.password.value = "";
  }
});
bindForm("create-uav", async (data, form) => {
  await api("/api/devices", {method: "POST", data});
  form.reset();
  await refreshUavs(data.uav_id);
  feedback("UAV registered.");
});
bindForm("assign-uav", async (data) => {
  await api("/api/devices/" + encodeURIComponent(uav.value) + "/assignments", {method: "POST", data});
  feedback("Assignment saved.");
});
byId("suspend")?.addEventListener("click", (event) => {
  const button = event.currentTarget;
  const id = uav.value;
  action(button, async () => {
    const suspended = button.dataset.next === "true";
    await api("/api/devices/" + encodeURIComponent(id), {method: "PATCH", data: {suspended}});
    await refreshUavs(uav.value);
    feedback(suspended ? "UAV suspended." : "UAV resumed.");
  });
});

const labResults = new Map();
byId("comm-lab")?.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-check]");
  if (!button || button.disabled) return;
  const buttons = event.currentTarget.querySelectorAll("button");
  for (const item of buttons) item.disabled = true;
  text("comm-lab-status", "Running " + button.textContent.toLowerCase() + " check…");
  try {
    const result = await api("/api/secure-communication/lab/" + button.dataset.check, {method: "POST"});
    labResults.set(result.check, {...result, label: button.textContent});
    table("comm-lab-results", [...labResults.values()], [
      ["Check", "label"], ["Result", (row) => row.passed ? "Passed" : "Unexpected outcome"],
      ["Observed reason", "reason"], ["Committed", "accepted"], ["Rejected", "rejected"],
      ["Time (UTC)", "at_utc"]
    ], "No checks run on this page yet.");
    text("comm-lab-status", result.passed ? "Expected rejection confirmed." : "Unexpected outcome.",
      result.passed ? "good" : "warning");
  } catch (error) {
    if (error.name !== "AbortError") text("comm-lab-status", error.message, "warning");
  } finally {
    for (const item of buttons) item.disabled = false;
  }
});

if (role) refresh();
if (role && (securityOverviewPage || communicationPage)) {
  setInterval(() => {
    if (!document.hidden && !pending) refresh();
  }, 5000);
}
if (role && telemetryPage) {
  setInterval(() => {
    if (!document.hidden && !pending && !historyPaused) refresh();
  }, pollMs);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !pending && !historyPaused) refresh();
  });
}
