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
  ["altitude_home_m", "Altitude above home", "#67e5ed", " m", "y"],
  ["battery_remaining_pct", "Battery remaining", "#ffd17e", "%", "y2"]
];
let offset = 0;
let pending;
let liveChart;
let liveControlsBound = false;
let historyFilters = {};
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

function chartTrace(rows, [field, name, color, suffix, axis], runLabel = "") {
  const samples = rows.filter((row) => Number.isFinite(row[field]))
    .sort((a, b) => Date.parse(a.received_at_utc) - Date.parse(b.received_at_utc) || a.id - b.id);
  return {
    type: "scatter", mode: "lines+markers", name: name + runLabel,
    x: samples.map((row) => plotTime(row.received_at_utc)),
    y: samples.map((row) => row[field]),
    yaxis: axis, line: {color, width: 2}, marker: {size: 5},
    hovertemplate: "%{x} UTC<br>%{y:.1f}" + suffix + "<extra>%{fullData.name}</extra>"
  };
}

function plotChart(plot, traces, revision, range) {
  return window.Plotly.react(plot, traces, {
    paper_bgcolor: "transparent", plot_bgcolor: "transparent",
    font: {color: "#a3b5c9", family: "Segoe UI, sans-serif", size: 11},
    margin: {l: 45, r: 42, t: 27, b: 47},
    xaxis: {title: {text: "Observation time · UTC"}, type: "date", gridcolor: "#27394e", range},
    yaxis: {ticksuffix: " m", gridcolor: "#27394e", zeroline: false,
      ...(range ? {rangemode: "tozero", autorangeoptions: {include: 1}} : {})},
    yaxis2: {ticksuffix: "%", overlaying: "y", side: "right", showgrid: false, zeroline: false,
      ...(range ? {range: [0, 100]} : {})},
    showlegend: true, legend: {orientation: "h", y: 1.15}, uirevision: revision
  }, {responsive: true, displaylogo: false, modeBarButtonsToRemove: ["toImage", "lasso2d", "select2d"],
    ...(range ? {doubleClick: "autosize"} : {})});
}

async function drawChart(rows, revision) {
  const plot = byId("chart");
  const runs = new Map();
  for (const row of rows) {
    if (!runs.has(row.run_id)) runs.set(row.run_id, []);
    runs.get(row.run_id).push(row);
  }
  const traces = [...runs].flatMap(([run, samples]) => chartMetrics.map((metric) =>
    chartTrace(samples, metric, runs.size === 1 ? "" : " · " + run.slice(0, 8))
  )).filter((trace) => trace.x.length);
  if (!traces.length) {
    chartMessage("No altitude or battery samples in these observations.");
    return;
  }
  if (!window.Plotly) {
    chartMessage("Chart library unavailable.");
    return;
  }
  plot.hidden = false;
  byId("chart-state").hidden = true;
  try {
    await plotChart(plot, traces, revision);
  } catch {
    chartMessage("Unable to render telemetry chart.");
  }
}

async function drawLiveChart({run_id: run, latest, chart_samples, sampled_at_ms}, signal) {
  if (liveChart?.run !== run) {
    liveChart = {run, samples: new Map(), afterId: 0, follow: true, plotted: false};
    byId("chart-follow").disabled = true;
  }
  const chart = liveChart;
  const cutoff = sampled_at_ms - liveWindowMs;
  chart.afterId = latest.id;
  let changed = false;
  for (const row of chart_samples) {
    if (chart.samples.has(row.id)) continue;
    chart.samples.set(row.id, row);
    changed = true;
  }
  for (const [id, row] of chart.samples) {
    if (Date.parse(row.received_at_utc) >= cutoff) continue;
    chart.samples.delete(id);
    changed = true;
  }
  const empty = "No altitude or battery samples in the last 60 seconds.";
  if (!chart.samples.size && (!chart.plotted || !changed)) return chartMessage(empty);
  if (!window.Plotly) return chartMessage("Chart library unavailable.");

  const plot = byId("chart");
  const range = [cutoff, sampled_at_ms].map((time) => plotTime(new Date(time).toISOString()));
  const rows = [...chart.samples.values()];
  try {
    plot.hidden = false;
    if (!chart.plotted) {
      await plotChart(plot, chartMetrics.map((metric) => chartTrace(rows, metric)), run, range);
      if (signal.aborted) return;
      chart.plotted = true;
      if (!liveControlsBound) {
        plot.on("plotly_relayout", (event) => {
          if (!liveChart) return;
          if (event["xaxis.autorange"] === true) liveChart.follow = true;
          else if ("xaxis.range[0]" in event || "xaxis.range" in event) liveChart.follow = false;
          byId("chart-follow").disabled = liveChart.follow;
        });
        liveControlsBound = true;
      }
    } else if (changed || chart.follow) {
      const traces = changed ? chartMetrics.map((metric) => chartTrace(rows, metric)) : [];
      const data = changed ? {x: traces.map((trace) => trace.x), y: traces.map((trace) => trace.y)} : {};
      await window.Plotly.update(plot, data, chart.follow ? {"xaxis.range": range, "xaxis.autorange": false} : {});
    }
    if (signal.aborted) return;
    if (!chart.samples.size) return chartMessage(empty);
    byId("chart-state").hidden = true;
  } catch {
    if (signal.aborted) return;
    chart.plotted = false;
    chartMessage("Unable to render telemetry chart.");
  }
}

function resetOverview(connection, explanation) {
  for (const id of ["freshness", "source", "received", "altitude", "battery", "coordinates", "mode", "armed",
    "authentication", "transport", "profile", "run"]) text(id, dash);
  text("connection", connection, connection === "Loading…" ? "" : "warning");
  chartMessage(explanation);
  liveChart = undefined;
  byId("chart-follow").disabled = true;
}

async function overview(id, signal) {
  if (!id) return resetOverview("Unavailable", "No UAVs are available to this account.");
  const option = uav.selectedOptions[0];
  let snapshot;
  try {
    if (option.dataset.suspended !== "1") {
      snapshot = await api(url(telemetryPath(id, "snapshot"), {after_id: liveChart?.afterId}), {signal});
    }
  } catch (error) {
    if (error.status !== 403) throw error;
  }
  if (!snapshot) {
    const rows = await api("/api/uavs", {signal});
    if (signal.aborted) return;
    const current = rows.find((row) => row.uav_id === id);
    if (!current) return resetOverview("Unavailable", "This UAV is no longer available.");
    option.dataset.suspended = current.suspended ? "1" : "0";
    option.textContent = current.display_name + (current.suspended ? " (suspended)" : "");
    if (current.suspended) {
      return resetOverview("Suspended", "Stored observations are available in telemetry history.");
    }
    snapshot = await api(telemetryPath(id, "snapshot"), {signal});
  }
  if (signal.aborted) return;
  const {latest, metrics, run_id: run} = snapshot;
  const connected = snapshot.connection === "connected";
  const position = metrics.GLOBAL_POSITION_INT;
  const heartbeat = metrics.HEARTBEAT;
  const batteries = [metrics.SYS_STATUS, metrics.BATTERY_STATUS]
    .filter((row) => Number.isFinite(row?.battery_remaining_pct))
    .sort((a, b) => Date.parse(b.received_at_utc) - Date.parse(a.received_at_utc) || b.id - a.id);
  const age = snapshot.latest_age_ms;
  const freshness = !latest ? "No observations" : age < 0 ? "Clock mismatch"
    : Number.isFinite(age) && age <= freshMs ? "Fresh" : "Stale";
  text("connection", connected ? "Connected" : "Disconnected", connected ? "good" : "warning");
  text("freshness", freshness, freshness === "Fresh" ? "good" : "warning");
  text("source", source(snapshot.source));
  text("received", latest?.received_at_utc);
  text("altitude", position?.altitude_home_m?.toFixed(1));
  text("battery", batteries[0]?.battery_remaining_pct);
  text("coordinates", position?.lat_deg != null && position?.lon_deg != null
    ? position.lat_deg.toFixed(5) + " / " + position.lon_deg.toFixed(5) : dash);
  text("mode", heartbeat?.mode);
  text("armed", heartbeat?.armed == null ? dash : heartbeat.armed ? "Armed" : "Disarmed");
  text("authentication", authentication(latest?.authentication), latest?.authentication === "verified" ? "good" : "");
  text("transport", latest?.gateway_sequence != null ? "Accepted via TLS 1.3 mTLS" : "No committed mTLS observation");
  text("profile", latest?.profile);
  text("run", run);
  if (!latest) {
    liveChart = undefined;
    byId("chart-follow").disabled = true;
    return chartMessage("No observations in the selected UAV’s current run.");
  }
  await drawLiveChart(snapshot, signal);
}

async function history(id, signal) {
  const exportLink = byId("export");
  if (exportLink) exportLink.hidden = true;
  byId("previous").disabled = true;
  byId("next").disabled = true;
  byId("history").textContent = "Loading…";
  chartMessage("Loading…");
  if (!id) {
    byId("history").textContent = "No UAVs are available to this account.";
    return chartMessage("No observations to plot.");
  }
  const rows = await api(url(telemetryPath(id, "history"), {...historyFilters, offset, limit: pageSize + 1}), {signal});
  if (signal.aborted) return;
  const displayed = rows.slice(0, pageSize);
  text("page-number", "Page " + (offset / pageSize + 1));
  byId("previous").disabled = offset === 0;
  byId("next").disabled = rows.length <= pageSize;
  if (exportLink) {
    exportLink.href = url(telemetryPath(id, "export"), historyFilters);
    exportLink.hidden = false;
  }
  table("history", displayed, [
    ["Observed (UTC)", "received_at_utc"], ["Run", "run_id"], ["Source", (row) => source(row.source)],
    ["Message", "message_type"], ["Altitude (m)", "altitude_home_m"], ["Battery (%)", "battery_remaining_pct"],
    ["Latitude", "lat_deg"], ["Longitude", "lon_deg"], ["Mode", "mode"],
    ["Armed", (row) => row.armed == null ? dash : row.armed ? "Yes" : "No"],
    ["MAVLink", "authentication"]
  ], "No observations match these filters.");
  await drawChart(displayed, JSON.stringify([id, offset, historyFilters]));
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
  if (page === "/" && pending) {
    pending.abort();
    return;
  }
  pending?.abort();
  const controller = new AbortController();
  pending = controller;
  const timeout = page === "/" ? setTimeout(() => {
    controller.abort(new DOMException("Telemetry request timed out.", "TimeoutError"));
  }, 5000) : undefined;
  try {
    await loaders[page](uav.value, controller.signal);
    controller.signal.throwIfAborted();
    if (page === "/" && byId("feedback").dataset.error === "true") feedback();
  } catch (error) {
    if (controller.signal.aborted ? controller.signal.reason?.name !== "TimeoutError" : error.name === "AbortError") return;
    if (page === "/") resetOverview("Disconnected", "Telemetry could not be refreshed.");
    if (page === "/history") {
      text("history", "Could not load observations.");
      chartMessage("Unable to load chart data.");
    }
    if (page === "/security") for (const item of ["alerts", "incidents", "events"]) text(item, "Could not load records.");
    if (page === "/administration") text("devices", "Could not load registry.");
    feedback(error.message, true);
  } finally {
    clearTimeout(timeout);
    if (pending === controller) pending = undefined;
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
  feedback();
  if (page === "/") resetOverview("Loading…", "Loading telemetry…");
  if (page === "/security") byId("incident-form").hidden = true;
  refresh();
});
byId("chart-follow")?.addEventListener("click", (event) => {
  if (!liveChart) return;
  liveChart.follow = true;
  event.currentTarget.disabled = true;
});
bindForm("filters", (data) => {
  historyFilters = {...data, run_id: data.run_id.trim()};
  offset = 0;
  return refresh();
});
byId("previous")?.addEventListener("click", () => { offset -= pageSize; refresh(); });
byId("next")?.addEventListener("click", () => { offset += pageSize; refresh(); });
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
if (role && page === "/") {
  setInterval(() => {
    if (!document.hidden && !pending) refresh();
  }, pollMs);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !pending) refresh();
  });
}
