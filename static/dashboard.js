"use strict";
const $ = (id) => document.getElementById(id);
const severity = ["Information", "Warning", "Critical", "Emergency"];
const modes = ["Off", "Heat", "Cool", "Auto", "Emergency heat"];
const labels = {
  property: "Property name", lower: "Lower threshold (°F)", upper: "Upper threshold (°F)",
  low: "Low warning (°F)", critical: "Critical low (°F)", emergency: "Emergency low (°F)",
  high: "High warning (°F)", alarm_hysteresis: "Alarm hysteresis (°F)", poll: "Poll interval (seconds)",
  timeout: "HTTP read timeout (seconds)", min_on: "Minimum heat-on seconds", min_off: "Minimum heat-off seconds",
  verify: "Verification window (seconds)", recover_cycles: "Recovery cycles", warn_after: "Stale warning seconds",
  critical_after: "Stale critical seconds", auth_after: "Authentication alert delay (seconds)",
  reminder: "Critical reminder interval (seconds)", heartbeat_interval: "External heartbeat seconds",
  retention: "History retention (days)"
};
let latest, draftBase, dirty = false, busy = false, chart, before, eventGeneration = 0, historyGeneration = 0;
const timestamp = (value) => value ? new Date(value * 1000).toLocaleString() : "Unavailable";
const temp = (value) => value == null ? "Unavailable" : value.toFixed(1) + " °F";
const hours = (value) => (value / 3600).toFixed(2) + " h";
async function api(path, method = "GET", body) {
  const response = await fetch("/api/" + path, {
    method, headers: {"Content-Type": "application/json", "X-CSRF-Token": latest?.csrf || ""},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  if (response.status === 401) location.reload();
  const result = await response.json();
  if (!response.ok) throw Error(typeof result.detail === "string" ? result.detail : "Request failed");
  return result;
}
function pairs(id, values) {
  $(id).replaceChildren(...Object.entries(values).flatMap(([key, value]) => {
    const label = document.createElement("dt"), text = document.createElement("dd");
    label.textContent = key; text.textContent = value;
    return [label, text];
  }));
}
function fill(config) {
  draftBase = {...config};
  $("fields").replaceChildren(...Object.entries(labels).map(([key, name]) => {
    const label = document.createElement("label"), input = document.createElement("input");
    label.textContent = name; input.name = key; input.required = true;
    input.type = key === "property" ? "text" : "number";
    input.step = "any"; input.value = config[key]; label.append(input);
    return label;
  }));
  dirty = false; $("save").disabled = true;
}
async function refresh() {
  try {
    latest = await api("status");
    const {settings, sample, stats, faults, stale} = latest;
    $("availability").textContent = "";
    $("property").textContent = settings.property;
    const banners = [];
    if (latest.simulation) banners.push(["Simulation mode", "warning"]);
    if (faults.length) banners.push([severity[faults[0].severity] + " · " + faults[0].description, severity[faults[0].severity].toLowerCase()]);
    if (latest.failsafe) banners.push(["Fail-safe heating active", "critical"]);
    if (latest.controller_missing) banners.push(["Controller unavailable", "critical"]);
    if (stale) banners.push(["Temperature data stale or unavailable", "warning"]);
    if (!settings.enabled) banners.push(["Automatic control disabled", "warning"]);
    if (!stale && !faults.length && !latest.controller_missing && !latest.failsafe) banners.push(["Monitoring healthy", ""]);
    $("banners").replaceChildren(...banners.map(([text, css]) => {
      const item = document.createElement("p"); item.className = "banner " + css; item.textContent = text; return item;
    }));
    $("temperature").textContent = temp(sample?.indoor);
    pairs("conditions", {
      "Outdoor": temp(sample?.outdoor), "Humidity": sample?.humidity == null ? "Unavailable" : sample.humidity + "%",
      "Thermostat mode": modes[sample?.mode] || "Unknown", "Equipment": sample?.equipment || "Unknown",
      "Last valid reading": timestamp(latest.last_temperature), "Last communication": timestamp(latest.last_api),
      "Communication age": latest.last_api ? Math.max(0, Math.round(latest.now - latest.last_api)) + " s" : "Unavailable"
    });
    pairs("stats", {
      Minimum: temp(stats.minimum), Maximum: temp(stats.maximum), Average: temp(stats.average),
      "Heat mode estimate": hours(stats.heat_seconds),
      "Heating runtime estimate": stats.known_equipment ? hours(stats.active_seconds) : "Unavailable",
      "Observed heating cycles": stats.known_equipment ? stats.cycles : "Unavailable",
      "Active faults": faults.length, Uptime: latest.started ? hours(latest.now - latest.started) : "Unavailable", Restarts: latest.restarts
    });
    $("faults").replaceChildren(...(faults.length ? faults.map((fault) =>
      severity[fault.severity] + " · " + fault.description + " · since " + timestamp(fault.first) + " · " + fault.occurrences + " observations"
    ) : ["No active faults"]).map((text) => {
      const li = document.createElement("li"); li.textContent = text; return li;
    }));
    $("toggle").textContent = settings.enabled ? "Disable automatic control" : "Enable automatic control";
    $("toggle").disabled = busy || latest.command_in_progress;
    $("threshold-summary").textContent = temp(settings.lower) + " to " + temp(settings.upper) +
      (latest.command_in_progress ? " · Thermostat operation in progress" : "");
    if (!dirty && !busy && (!draftBase || JSON.stringify(draftBase) !== JSON.stringify(settings))) fill(settings);
  } catch (error) {
    $("availability").textContent = error.message + ". Displayed readings may be stale.";
    $("temperature").textContent = "Unavailable";
    $("toggle").disabled = true;
  }
}
async function save(settings, expected, confirm, message) {
  if (busy) return;
  busy = true; $("toggle").disabled = true; $("save").disabled = true;
  try {
    const saved = await api("settings", "PUT", {settings, expected, confirm_disable: confirm});
    if (message === "settings-message" || !dirty) fill(saved);
    $(message).textContent = "Saved.";
  } catch (error) {
    $(message).textContent = error.message;
  } finally {
    busy = false; $("save").disabled = !dirty; await refresh();
  }
}
$("toggle").onclick = () => {
  const settings = latest.settings;
  if (settings.enabled && !window.confirm("Disable automatic control? The thermostat will remain in its current mode.")) return;
  save({...settings, enabled: !settings.enabled}, settings, settings.enabled, "control-message");
};
$("configuration").oninput = () => {
  dirty = true; $("save").disabled = busy; $("settings-message").textContent = "Unsaved changes";
};
$("configuration").onsubmit = (event) => {
  event.preventDefault();
  const edited = {...draftBase};
  for (const [key, value] of new FormData(event.currentTarget)) edited[key] = key === "property" ? value : Number(value);
  save(edited, draftBase, false, "settings-message");
};
$("reset").onclick = () => { if (latest) fill(latest.settings); $("settings-message").textContent = ""; };
$("logout").onclick = async () => { await api("logout", "POST"); location.reload(); };
$("test-email").onclick = async () => {
  try { await api("test-email", "POST"); $("email-message").textContent = "Test email queued."; }
  catch (error) { $("email-message").textContent = error.message; }
};
async function history() {
  const generation = ++historyGeneration;
  const period = $("period").value;
  const end = period === "custom" ? Date.parse($("end").value) / 1000 : Date.now() / 1000;
  const start = period === "custom" ? Date.parse($("start").value) / 1000 : end - Number(period) * 3600;
  if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end) {
    $("chart-message").textContent = "Choose a start and end time."; return;
  }
  try {
    const {gap_limit, points} = await api("history?start=" + start + "&end=" + end);
    if (generation !== historyGeneration) return;
    const data = [];
    for (const point of points) {
      if (data.length && point.ts - data.at(-1).latest > gap_limit) {
        data.push({ts: (point.ts + data.at(-1).latest) / 2});
      }
      const internalGap = point.largest_gap > gap_limit && point.latest - point.ts > gap_limit;
      data.push(point.valid === point.total && !internalGap ? point : {ts: point.ts, latest: point.latest});
    }
    const series = [["Indoor °F", "indoor", "#83e0c5"], ["Lower °F", "lower", "#a3adfa"], ["Upper °F", "upper", "#ffc27f"],
      ["Heat mode %", "heat", "#f59889"], ["Heating activity %", "activity", "#f6df78"]];
    const datasets = series.map(([label, key, borderColor], i) => ({
      label, borderColor, pointRadius: 0, yAxisID: i < 3 ? "temperature" : "percent",
      data: data.map((point) => ({x: point.ts * 1000, y: point[key] == null ? null : point[key] * (i < 3 ? 1 : 100)}))
    }));
    if (chart) chart.destroy();
    chart = new Chart($("chart"), {type: "line", data: {datasets}, options: {maintainAspectRatio: false, animation: false,
      color: "#d0e1dc", scales: {x: {type: "linear", min: start * 1000, max: end * 1000,
        ticks: {maxTicksLimit: 6, callback: (value) => new Date(value).toLocaleString()}},
        temperature: {position: "left"}, percent: {position: "right", min: 0, max: 100}}}});
    $("chart-message").textContent = points.length ? "" : "No readings in this range.";
  } catch (error) { if (generation === historyGeneration) $("chart-message").textContent = error.message; }
}
$("period").onchange = () => { $("custom").hidden = $("period").value !== "custom"; history(); };
$("range").onsubmit = (event) => { event.preventDefault(); history(); };
async function loadEvents(append = false) {
  const generation = ++eventGeneration;
  try {
    const entries = await api("events?category=" + encodeURIComponent($("category").value) +
      (append && before ? "&before=" + before : ""));
    if (generation !== eventGeneration) return;
    if (!append) $("events").replaceChildren();
    for (const entry of entries) {
      const li = document.createElement("li"), details = document.createElement("details"), summary = document.createElement("summary");
      summary.textContent = timestamp(entry.ts) + " · " + entry.description;
      const pre = document.createElement("pre"); pre.textContent = JSON.stringify(JSON.parse(entry.details), null, 2);
      details.append(summary, pre); li.append(details); $("events").append(li);
    }
    before = entries.at(-1)?.id;
    $("older").hidden = entries.length < 100;
  } catch (error) { if (generation === eventGeneration) $("events").textContent = error.message; }
}
$("category").onchange = () => loadEvents();
$("older").onclick = () => loadEvents(true);
refresh().then(() => { history(); loadEvents(); });
setInterval(refresh, 10000);
setInterval(() => { if ($("period").value !== "custom") history(); }, 60000);
