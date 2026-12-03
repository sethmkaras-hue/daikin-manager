"use strict";

const $ = (id) => document.getElementById(id);
const page = location.pathname.slice(1) || "home";
const degrees = (value) => value == null ? "—" : `${Number(value.toFixed(2))}°F`;
const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
let status, baseline, draft, saving = false, conflict = false, chart, historyRequest = 0, statusRequest = 0;

document.title = page[0].toUpperCase() + page.slice(1) + " · Daikin Manager";
$(page + "-page").hidden = false;
document.querySelector(`.navigation a[href="${location.pathname}"]`).setAttribute("aria-current", "page");

async function api(path, method = "GET", data) {
  const response = await fetch("/api/" + path, {
    method,
    headers: {"Content-Type": "application/json", "X-CSRF-Token": status?.csrf || ""},
    body: data === undefined ? undefined : JSON.stringify(data)
  });
  if (response.status === 401) location.assign("/");
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(typeof result.detail === "string" ? result.detail : "Something went wrong. Please try again.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function showText(id, text, style = "") {
  const element = $(id);
  element.textContent = text;
  element.dataset.state = style;
}

function renderHome() {
  if (!status) return;
  const {settings, temperature, heating, warnings, connection_lost, command_in_progress} = status;
  $("temperature").textContent = temperature == null ? "—" : temperature.toFixed(1) + "°";
  $("temperature-status").textContent = connection_lost ? "Connection lost" : temperature == null ? "Temperature unavailable" : "Fahrenheit";
  $("protection-status").textContent = "Away protection " + (settings.enabled ? "enabled" : "disabled");
  $("toggle").setAttribute("aria-checked", String(settings.enabled));
  $("toggle").disabled = saving || command_in_progress;
  $("heating").textContent = heating == null ? "Heating status unavailable" : heating ? "Heating" : "Not heating";
  $("heating-dot").classList.toggle("active", heating === true);
  $("home-range").textContent = degrees(settings.lower) + " to " + degrees(settings.upper);
  $("warnings").hidden = !warnings.length;
  $("fault-list").replaceChildren(...warnings.slice().sort((a, b) => b.severity - a.severity).map(({message, severity}) => {
    const item = document.createElement("li");
    item.className = severity >= 2 ? "critical" : "warning";
    item.textContent = message;
    return item;
  }));
}

function thresholds(config) {
  return {lower: config.lower, upper: config.upper};
}

function changed() {
  return draft && (draft.lower !== baseline.lower || draft.upper !== baseline.upper);
}

function allowed(values) {
  if (!status || !values) return false;
  const {lower, upper} = values;
  return upper - lower >= 2 && Object.keys(values).every((key) =>
    values[key] >= status.limits[key][0] && values[key] <= status.limits[key][1]
  );
}

function renderSettings() {
  if (!draft) return;
  for (const key of ["lower", "upper"]) {
    $(key).textContent = degrees(draft[key]);
    for (const [direction, delta] of [["minus", -1], ["plus", 1]]) {
      $(key + "-" + direction).disabled = saving || !allowed({...draft, [key]: draft[key] + delta});
    }
  }
  const minimum = status.limits.lower[0], maximum = status.limits.upper[1];
  const point = (value) => String(10 + 280 * (value - minimum) / (maximum - minimum));
  $("range-low").setAttribute("cx", point(draft.lower));
  $("range-high").setAttribute("cx", point(draft.upper));
  $("range-band").setAttribute("x1", point(draft.lower));
  $("range-band").setAttribute("x2", point(draft.upper));
  $("range-caption").textContent = `${degrees(draft.lower)} to ${degrees(draft.upper)} · Keep at least 2°F between settings.`;
  $("save").disabled = saving || conflict || !changed() || !allowed(draft);
  $("review-settings").hidden = !conflict;
}

async function refresh() {
  const generation = ++statusRequest;
  try {
    const incoming = await api("status");
    if (generation !== statusRequest) return;
    status = incoming;
    $("property").textContent = status.property;
    if (status.administrator && !$("admin-navigation")) {
      const link = document.createElement("a");
      link.id = "admin-navigation";
      link.href = "/admin";
      link.textContent = "Administration";
      document.querySelector(".navigation").append(link);
    } else if (!status.administrator) {
      $("admin-navigation")?.remove();
    }
    $("simulation").hidden = !status.simulation;
    $("availability").hidden = true;
    if (page === "home") {
      renderHome();
      if (incoming.command_in_progress && !saving) showText("control-message", "The thermostat is updating. Please wait.");
      else if ($("control-message").textContent.startsWith("The thermostat is updating")) showText("control-message", "");
    }
    if (page === "history") $("history-range-label").textContent = "Current away range: " + degrees(status.settings.lower) + " to " + degrees(status.settings.upper);
    if (page === "settings") {
      if ((!draft || !changed()) && !saving && !conflict) baseline = draft = thresholds(status.settings);
      renderSettings();
    }
  } catch (error) {
    if (generation !== statusRequest) return;
    $("availability").hidden = false;
    showText("availability", "Connection lost. Reconnecting…", "error");
    if (page === "home") {
      $("temperature").textContent = "—";
      $("temperature-status").textContent = "Temperature unavailable";
      $("heating").textContent = "Heating status unavailable";
      $("toggle").disabled = true;
    }
  }
}

function saveSettings(settings, expected, confirmDisable = false) {
  return api("settings", "PUT", {settings, expected, confirm_disable: confirmDisable});
}

$("toggle").onclick = () => {
  if (!status || saving) return;
  if (status.settings.enabled) {
    $("confirm-disable").returnValue = "cancel";
    $("confirm-disable").showModal();
  } else changeProtection(false);
};

$("confirm-disable").addEventListener("close", () => {
  if ($("confirm-disable").returnValue === "disable") changeProtection(true);
});

async function changeProtection(disable) {
  saving = true;
  $("toggle").disabled = true;
  showText("control-message", "Saving…");
  try {
    status.settings = await saveSettings({enabled: !disable}, {enabled: disable}, disable);
    showText("control-message", disable ? "Away protection is off." : "Away protection is on.", "success");
  } catch (error) {
    showText("control-message", error.message, "error");
  } finally {
    saving = false;
    await refresh();
  }
}

for (const key of ["lower", "upper"]) {
  for (const [direction, delta] of [["minus", -1], ["plus", 1]]) {
    $(key + "-" + direction).onclick = () => {
      const next = {...draft, [key]: draft[key] + delta};
      if (!allowed(next)) return;
      draft = next;
      showText("settings-message", changed() ? "Unsaved changes" : "");
      renderSettings();
    };
  }
}

$("save").onclick = async () => {
  if (!changed() || saving || conflict || !allowed(draft)) return;
  saving = true;
  renderSettings();
  showText("settings-message", "Saving…");
  try {
    status.settings = await saveSettings(draft, baseline);
    baseline = draft = thresholds(status.settings);
    showText("settings-message", "Temperature settings saved.", "success");
  } catch (error) {
    conflict = error.status === 409 && error.message.startsWith("These settings changed");
    showText("settings-message", error.message + " Your changes are still here.", "error");
  } finally {
    saving = false;
    renderSettings();
    await refresh();
  }
};

$("review-settings").onclick = async () => {
  $("review-settings").disabled = true;
  try {
    status = await api("status");
    baseline = thresholds(status.settings);
    conflict = false;
    showText("settings-message", `Currently saved: ${degrees(baseline.lower)} to ${degrees(baseline.upper)}. Review your changes before saving.`);
  } catch (error) {
    showText("settings-message", error.message, "error");
  } finally {
    $("review-settings").disabled = false;
    renderSettings();
  }
};

$("logout").onclick = async () => {
  try { await api("logout", "POST"); location.assign("/"); }
  catch (error) {
    $("availability").hidden = false;
    showText("availability", error.message, "error");
  }
};

function renderChart(id, start, end, {points, gap_limit}, full) {
  const data = [];
  let last;
  for (const reading of points) {
    if (last && reading.ts - last.latest > gap_limit) data.push({ts: (reading.ts + last.latest) / 2});
    const internalGap = reading.largest_gap > gap_limit && reading.latest - reading.ts > gap_limit;
    data.push(reading.valid === reading.total && !internalGap ? reading : {ts: reading.ts});
    last = reading;
  }
  const series = [["Indoor temperature", "indoor", "#7fe5cc"]];
  if (full) series.push(["Turn heat on", "lower", "#8fa9ff"], ["Turn heat off", "upper", "#e9b880"],
    ["Heating activity", "activity", "#ffa980"], ["Heat mode enabled", "heat", "#b6a2ef"]);
  const datasets = series.map(([label, key, color]) => {
    const percent = key === "heat" || key === "activity";
    return {label, borderColor: color, backgroundColor: color, pointRadius: 0,
      borderWidth: key === "indoor" ? 3 : 1.5, borderDash: key === "heat" ? [4, 4] : [],
      yAxisID: percent ? "percent" : "temperature", fill: false,
      data: data.map((point) => ({x: point.ts * 1000, y: point[key] == null ? null : point[key] * (percent ? 100 : 1)}))};
  });
  const ticks = {color: "#a5b8ba", maxTicksLimit: 5};
  const grid = {color: "#263c40"};
  const scales = {
    x: {type: "linear", min: start * 1000, max: end * 1000, grid,
      ticks: {...ticks, callback: (value) => new Intl.DateTimeFormat(undefined,
        end - start > 172800 ? {month: "short", day: "numeric"} : {hour: "numeric", minute: "2-digit"}).format(value)}},
    temperature: {position: "left", grid, ticks: {...ticks, callback: (value) => value + "°"}},
  };
  if (full) scales.percent = {position: "right", min: 0, max: 100, grid: {drawOnChartArea: false},
    ticks: {...ticks, callback: (value) => value + "%"}};
  if (chart) chart.destroy();
  chart = new Chart($(id), {type: "line", data: {datasets}, options: {
    responsive: true, maintainAspectRatio: false, animation: false, interaction: {mode: "nearest", intersect: false},
    scales, plugins: {legend: {display: full, labels: {color: "#dbe8e7", usePointStyle: true}},
      tooltip: {callbacks: {title: (items) => new Date(items[0].parsed.x).toLocaleString(),
        label: (item) => item.dataset.label + ": " + (item.dataset.yAxisID === "percent" ?
          Math.round(item.parsed.y) + "%" : degrees(item.parsed.y))}}},
  }});
}

function renderDaily(daily) {
  $("daily-empty").textContent = daily.length ? "" : "No daily readings in this range.";
  $("daily").hidden = !daily.length;
  $("daily").tBodies[0].replaceChildren(...daily.map((day) => {
    const row = document.createElement("tr");
    const date = new Date(day.day + "T12:00:00").toLocaleDateString(undefined, {month: "short", day: "numeric", year: "numeric"});
    for (const [index, value] of [date, degrees(day.minimum), degrees(day.maximum), degrees(day.average)].entries()) {
      const cell = document.createElement(index === 0 ? "th" : "td");
      if (index === 0) cell.scope = "row";
      cell.textContent = value;
      row.append(cell);
    }
    return row;
  }));
}

async function history() {
  const generation = ++historyRequest;
  const full = page === "history";
  const period = full ? $("period").value : "24";
  const message = full ? "history-message" : "home-chart-message";
  const end = period === "custom" ? Date.parse($("end").value) / 1000 : Date.now() / 1000;
  const start = period === "custom" ? Date.parse($("start").value) / 1000 : end - Number(period) * 3600;
  if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end) {
    showText(message, "Choose a start and an end time.", "error");
    return;
  }
  try {
    const values = await api("history?" + new URLSearchParams({start, end, zone}));
    if (generation !== historyRequest) return;
    renderChart(full ? "history-chart" : "home-chart", start, end, values, full);
    showText(message, values.points.length ? "" : "No temperature readings for this time yet.");
    if (full) renderDaily(values.daily);
  } catch (error) {
    if (generation === historyRequest) showText(message, error.message, "error");
  }
}

$("period").onchange = () => {
  $("custom").hidden = $("period").value !== "custom";
  if ($("custom").hidden) history();
};
$("history-range").onsubmit = (event) => { event.preventDefault(); history(); };
refresh().then(() => { if (page !== "settings") history(); });
setInterval(refresh, 10000);
if (page !== "settings") setInterval(() => { if ($("period").value !== "custom") history(); }, 60000);
