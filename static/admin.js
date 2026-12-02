"use strict";

const $ = (id) => document.getElementById(id);
const labels = {
  protection: {
    low: "Low-temperature warning (°F)", critical: "Critical temperature (°F)", emergency: "Emergency temperature (°F)",
    high: "High-temperature warning (°F)", alarm_hysteresis: "Alarm hysteresis (°F)",
    min_on: "Minimum heating duration (seconds)", min_off: "Minimum time between heating cycles (seconds)",
  },
  communication: {
    poll: "Polling interval (seconds)", timeout: "Request timeout (seconds)", retry_initial: "First retry delay (seconds)",
    retry_max: "Maximum retry delay (seconds)", warn_after: "Connection warning after (seconds)",
    critical_after: "Critical connection fault after (seconds)", verify: "Command verification window (seconds)",
    recover_cycles: "Healthy cycles required for recovery",
  },
  notification: {
    email_alerts: "Send automatic email alerts", auth_after: "Authentication alert delay (seconds)",
    reminder: "Critical alert reminder interval (seconds)", heartbeat_interval: "External heartbeat interval (seconds)",
  },
  data: {retention: "History retention (days)"},
  diagnostic: {property: "Property name"},
};
let latest, baseline, saving = false, before, eventGeneration = 0;

async function api(path, method = "GET", body) {
  const response = await fetch("/api/" + path, {
    method, headers: {"Content-Type": "application/json", "X-CSRF-Token": latest?.csrf || ""},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  if (response.status === 401 || response.status === 403 && method === "GET") location.assign("/admin/login");
  const data = await response.json();
  if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "Request failed");
  return data;
}

const date = (value) => value ? new Date(value * 1000).toLocaleString() : "Unavailable";
const gib = (value) => (value / 1024 ** 3).toFixed(1) + " GiB";

function pairs(id, data) {
  $(id).replaceChildren(...Object.entries(data).flatMap(([label, value]) => {
    const term = document.createElement("dt"), description = document.createElement("dd");
    term.textContent = label;
    description.textContent = value;
    return [term, description];
  }));
}

function fill() {
  baseline = {...latest.settings};
  for (const [section, fields] of Object.entries(labels)) {
    $(section + "-fields").replaceChildren(...Object.entries(fields).map(([key, text]) => {
      const label = document.createElement("label"), input = document.createElement("input");
      label.textContent = text;
      input.name = key;
      if (typeof baseline[key] === "boolean") {
        input.type = "checkbox";
        input.checked = baseline[key];
      } else {
        input.type = typeof baseline[key] === "number" ? "number" : "text";
        input.value = baseline[key];
        input.required = true;
        if (latest.limits[key]) [input.min, input.max] = latest.limits[key];
        input.step = ["recover_cycles", "retention"].includes(key) ? "1" : "any";
      }
      label.append(input);
      return label;
    }));
  }
  updateControls();
}

function edited() {
  const config = {...baseline};
  for (const input of $("advanced-settings").querySelectorAll("input")) {
    config[input.name] = input.type === "checkbox" ? input.checked : input.type === "number" ? input.valueAsNumber : input.value;
  }
  return config;
}

function hasChanges() {
  const values = edited();
  return baseline && Object.keys(values).some((key) => values[key] !== baseline[key]);
}

function updateControls() {
  const changed = hasChanges();
  $("save").disabled = saving || !changed;
  $("discard").disabled = saving || !changed;
}

async function refresh() {
  try {
    latest = await api("admin/status");
    $("connection").textContent = "";
    if (!baseline || !saving && !hasChanges() && JSON.stringify(baseline) !== JSON.stringify(latest.settings)) fill();
    const status = latest.heartbeat_configured ?
      (latest.faults.some((fault) => fault.code === "external_heartbeat") ? "Delivery failed" :
        latest.last_heartbeat ? "Last delivered " + date(latest.last_heartbeat) : "Waiting for first delivery") : "Disabled in service configuration";
    pairs("notification-status", {"Email delivery": latest.email_configured ? "Enabled in service configuration" : "Disabled in service configuration",
      "Last email sent": date(latest.last_email), "External heartbeat": status});
    $("test-email").disabled = !latest.email_configured;
    const db = latest.database;
    pairs("database", {"Database health": db.state, "Storage used": gib(db.total - db.free) + " of " + gib(db.total),
      "Free storage": gib(db.free), "Latest automatic backup": db.latest_backup || "Unavailable", "Automatic backups": db.backups});
    const services = {};
    for (const [name, info] of Object.entries(latest.services)) {
      const uptime = info.started && info.state === "Running" ? " · " + Math.max(0, ((latest.now - info.started) / 3600)).toFixed(1) + " h uptime" : "";
      services[name] = info.state + uptime + " · " + info.restarts + " restarts";
    }
    services["Last successful API communication"] = date(latest.last_api);
    pairs("services", services);
    $("faults").replaceChildren(...(latest.faults.length ? latest.faults.map((fault) =>
      `${["Information", "Warning", "Critical", "Emergency"][fault.severity]} · ${fault.code}: ${fault.description} · Since ${date(fault.first)} · ${fault.occurrences} observations`
    ) : ["No active faults"]).map((description) => {
      const item = document.createElement("li"); item.textContent = description; return item;
    }));
  } catch (error) {
    $("connection").textContent = error.message;
  }
}

$("advanced-settings").oninput = () => {
  updateControls();
  $("settings-message").textContent = hasChanges() ? "Unsaved changes" : "";
};
$("discard").onclick = () => { fill(); $("settings-message").textContent = "Changes discarded."; };
$("advanced-settings").onsubmit = async (event) => {
  event.preventDefault();
  if (saving || !hasChanges()) return;
  const settings = edited();
  saving = true;
  updateControls();
  const inputs = [...$("advanced-settings").querySelectorAll("input")];
  inputs.forEach((input) => { input.disabled = true; });
  try {
    latest.settings = await api("admin/settings", "PUT", {settings, expected: baseline, confirm_disable: false});
    fill();
    $("settings-message").textContent = "Advanced settings saved.";
  } catch (error) {
    $("settings-message").textContent = error.message + " Your edits are still here.";
  } finally {
    inputs.forEach((input) => { input.disabled = false; });
    saving = false;
    updateControls();
  }
};

$("test-email").onclick = async () => {
  try { await api("admin/test-email", "POST"); $("email-message").textContent = "Test email queued."; }
  catch (error) { $("email-message").textContent = error.message; }
};
$("logout").onclick = async () => {
  try { await api("logout", "POST"); location.assign("/"); }
  catch (error) { $("connection").textContent = error.message; }
};

async function events(append = false) {
  const generation = ++eventGeneration;
  try {
    const entries = await api("admin/events?category=" + encodeURIComponent($("category").value) +
      (append && before ? "&before=" + before : ""));
    if (generation !== eventGeneration) return;
    if (!append) $("events").replaceChildren();
    for (const entry of entries) {
      const item = document.createElement("li"), details = document.createElement("details");
      const summary = document.createElement("summary"), body = document.createElement("pre");
      summary.textContent = date(entry.ts) + " · " + entry.description;
      body.textContent = JSON.stringify(JSON.parse(entry.details), null, 2);
      details.append(summary, body);
      item.append(details);
      $("events").append(item);
    }
    if (!append && !entries.length) $("events").textContent = "No events in this category.";
    before = entries.at(-1)?.id;
    $("older").hidden = entries.length < 100;
  } catch (error) {
    if (generation === eventGeneration) $("events").textContent = error.message;
  }
}

$("category").onchange = () => events();
$("older").onclick = () => events(true);
document.querySelector(".admin-events").addEventListener("toggle", (event) => { if (event.target.open) events(); });
refresh();
setInterval(refresh, 10000);
