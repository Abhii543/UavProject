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
const telemetryPage = page === "/" || historyPage;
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

async function overview(id, signal) {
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
  const form = element("form");
  const status = element("select");
  status.setAttribute("aria-label", "Incident " + row.id + " status");
  for (const value of ["open", "acknowledged", "resolved"]) status.add(new Option(value, value));
  status.value = row.status;
  const note = element("input");
  note.setAttribute("aria-label", "Incident " + row.id + " note");
  note.placeholder = "Incident note";
  note.maxLength = 1000;
  note.value = row.note;
  const button = element("button", "Save");
  form.append(status, note, button);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    action(button, async () => {
      await api(url("/api/incidents/" + row.id, {uav_id: id}), {
        method: "PATCH", data: {status: status.value, note: note.value}
      });
      feedback("Incident saved.");
      refresh();
    });
  });
  return form;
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
    ["Last seen (UTC)", "last_seen_at"], ["UAV", "uav_id"], ["Rule", "kind"],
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

const loaders = {"/": overview, "/history": history, "/security": security, "/administration": admin};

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
  const timeout = telemetryPage ? setTimeout(() => {
    controller.abort(new DOMException("Telemetry request timed out.", "TimeoutError"));
  }, 5000) : undefined;
  try {
    await loaders[page](uav.value, controller.signal);
    controller.signal.throwIfAborted();
    if (telemetryPage && byId("feedback").dataset.error === "true") feedback();
  } catch (error) {
    if (controller.signal.aborted ? controller.signal.reason?.name !== "TimeoutError" : error.name === "AbortError") return;
    if (page === "/") {
      if (chartView) {
        text("connection", "Unknown", "warning");
        text("freshness", "Unavailable", "warning");
        for (const id of ["altitude", "battery", "coordinates", "mode", "armed"]) text(id, dash);
        byId("battery-warning").hidden = true;
      } else {
        resetOverview("Unknown", "Telemetry could not be refreshed.");
      }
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
  historyAnchor = undefined;
  feedback();
  if (page === "/") resetOverview("Loading…", "Loading telemetry…");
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

if (role) refresh();
if (role && telemetryPage) {
  setInterval(() => {
    if (!document.hidden && !pending && !historyPaused) refresh();
  }, pollMs);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !pending && !historyPaused) refresh();
  });
}
