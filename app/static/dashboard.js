const COLOR_ACCENT = "#6366f1";
const COLOR_CYAN = "#22d3ee";
const COLOR_GREEN = "#22c55e";
const COLOR_RED = "#ef4444";
const COLOR_AMBER = "#f59e0b";

const chartInstances = {};

function destroyIfExists(canvasId) {
  if (chartInstances[canvasId]) {
    chartInstances[canvasId].destroy();
    delete chartInstances[canvasId];
  }
}

function baseScales() {
  return {
    x: { ticks: { color: "#8b96a8", maxTicksLimit: 6 }, grid: { color: "#212a38" } },
    y: { ticks: { color: "#8b96a8" }, grid: { color: "#212a38" }, beginAtZero: true },
  };
}

function lineChart(ctx, labels, data, label, color) {
  destroyIfExists(ctx.id);
  const chart = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [{
        label, data,
        borderColor: color,
        backgroundColor: color + "33",
        tension: 0.35,
        fill: true,
        pointRadius: 2,
        pointBackgroundColor: color,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: baseScales(),
      plugins: { legend: { display: false } },
    },
  });
  chartInstances[ctx.id] = chart;
  return chart;
}

function barChart(ctx, labels, datasets) {
  destroyIfExists(ctx.id);
  const chart = new Chart(ctx, {
    type: "bar",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: baseScales(),
      plugins: { legend: { labels: { color: "#8b96a8" } } },
    },
  });
  chartInstances[ctx.id] = chart;
  return chart;
}

function fmtTime(ts) {
  return ts ? ts.replace("T", " ").slice(0, 19) : "";
}

function esc(s) {
  return (s ?? "").toString().replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function loadHistory(metric) {
  const res = await fetch(`/api/switches/${switchId}/history?metric=${metric}`);
  const rows = await res.json();
  return {
    labels: rows.map(r => fmtTime(r.collected_at).slice(5)),
    values: rows.map(r => r.metric_value),
  };
}

function renderStatCards(summary) {
  const grid = document.getElementById("stat-grid");
  const up = summary.uptime || {};
  const ntp = summary.ntp_status || {};
  const alarms = summary.chassis_alarms || {};
  const bgp = summary.bgp_summary || {};

  const ntpClass = ntp.synchronized ? "ok" : "bad";
  const ntpValue = ntp.synchronized ? "Synchronized" : "Not Synced";
  const alarmClass = (alarms.alarm_count || 0) > 0 ? "bad" : "ok";
  const bgpClass = (bgp.peers_down || 0) > 0 ? "bad" : "ok";

  const cards = [
    ["Uptime", up.uptime_text || "-", ""],
    ["NTP Status", ntpValue, ntpClass],
    ["NTP Stratum", ntp.stratum != null ? ntp.stratum : "-", ""],
    ["Chassis Alarms", alarms.alarm_count != null ? alarms.alarm_count : "-", alarmClass],
    ["BGP Established", bgp.peers_established != null ? bgp.peers_established : "-", "ok"],
    ["BGP Down", bgp.peers_down != null ? bgp.peers_down : "-", bgpClass],
  ];

  grid.innerHTML = cards.map(([label, value, cls]) =>
    `<div class="stat-card"><div class="label">${label}</div><div class="value ${cls}">${esc(value)}</div></div>`
  ).join("");
}

async function renderCharts() {
  const [stratum, offset, established, down, alarmCount] = await Promise.all([
    loadHistory("ntp_stratum"),
    loadHistory("ntp_offset_ms"),
    loadHistory("bgp_peers_established"),
    loadHistory("bgp_peers_down"),
    loadHistory("alarm_count"),
  ]);

  lineChart(document.getElementById("chart-stratum"), stratum.labels, stratum.values, "Stratum", COLOR_ACCENT);
  lineChart(document.getElementById("chart-offset"), offset.labels, offset.values, "Offset (ms)", COLOR_CYAN);

  barChart(document.getElementById("chart-bgp"), established.labels, [
    { label: "Established", data: established.values, backgroundColor: COLOR_GREEN },
    { label: "Down", data: down.values, backgroundColor: COLOR_RED },
  ]);

  barChart(document.getElementById("chart-alarms"), alarmCount.labels, [
    { label: "Alarms", data: alarmCount.values, backgroundColor: COLOR_AMBER },
  ]);
}

function renderAlarms(alarms) {
  const box = document.getElementById("alarms-box");
  const list = alarms.alarms || [];
  if (!list.length && (alarms.alarm_count || 0) === 0) {
    box.innerHTML = `<span class="ok-text">No active alarms</span>`;
    return;
  }
  box.innerHTML = list.map(a => `<div class="alarm-pill">${esc(a)}</div>`).join("") ||
    `<div class="alarm-pill">${alarms.alarm_count} alarm(s) active</div>`;
}

function renderNtpTable(ntpAssoc) {
  const tbody = document.querySelector("#ntp-table tbody");
  const peers = ntpAssoc.peers || [];
  if (!peers.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted">No NTP peers found</td></tr>`;
    return;
  }
  tbody.innerHTML = peers.map(p => `
    <tr>
      <td>${p.selected ? '<span class="selected-star">&#9733;</span>' : ""}</td>
      <td>${esc(p.remote)}</td>
      <td>${esc(p.refid)}</td>
      <td>${p.stratum}</td>
      <td>${p.reach}</td>
      <td>${p.delay}</td>
      <td>${p.offset}</td>
      <td>${p.jitter}</td>
    </tr>
  `).join("");
}

function renderBgpTable(bgp) {
  const tbody = document.querySelector("#bgp-table tbody");
  const peers = bgp.peers || [];
  if (!peers.length) {
    tbody.innerHTML = `<tr><td colspan="3" class="muted">No BGP peers found</td></tr>`;
    return;
  }
  tbody.innerHTML = peers.map(p => `
    <tr>
      <td>${esc(p.peer)}</td>
      <td>${esc(p.asn)}</td>
      <td class="${p.established ? 'state-established' : 'state-down'}">${esc(p.state)}</td>
    </tr>
  `).join("");
}

function renderHardwareTable(hw) {
  const tbody = document.querySelector("#hardware-table tbody");
  const rows = hw.rows || [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No hardware inventory parsed</td></tr>`;
    return;
  }
  tbody.innerHTML = rows.map(cols => {
    const padded = [...cols, "", "", "", "", ""].slice(0, 5);
    return `<tr>${padded.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`;
  }).join("");
}

async function renderSummary() {
  const res = await fetch(`/api/switches/${switchId}/summary`);
  const data = await res.json();
  const statusBanner = document.getElementById("status-banner");
  const issuesBanner = document.getElementById("issues-banner");

  if (data.status === "no_data") {
    statusBanner.style.display = "block";
    statusBanner.className = "status-banner info";
    statusBanner.textContent = "No data collected yet. Click 'Execute Now' to run the first check.";
    issuesBanner.style.display = "none";
    return;
  }

  if (data.status === "error") {
    statusBanner.style.display = "block";
    statusBanner.className = "status-banner error";
    statusBanner.textContent = `Last check failed: ${data.error_message}`;
  } else {
    statusBanner.style.display = "none";
  }

  if (data.issues && data.issues.length) {
    issuesBanner.style.display = "block";
    issuesBanner.innerHTML = `<b>${data.issues.length} issue(s) detected:</b> ${data.issues.map(esc).join(" &middot; ")}`;
  } else {
    issuesBanner.style.display = "none";
  }

  const summary = data.summary || {};
  renderStatCards(summary);
  renderAlarms(summary.chassis_alarms || {});
  renderNtpTable(summary.ntp_associations || {});
  renderBgpTable(summary.bgp_summary || {});
  renderHardwareTable(summary.chassis_hardware || {});
}

async function renderHistoryTable() {
  const res = await fetch(`/api/switches/${switchId}/collections`);
  const rows = await res.json();
  const tbody = document.querySelector("#history-table tbody");
  tbody.innerHTML = rows.map(r =>
    `<tr><td>${fmtTime(r.collected_at)}</td><td>${esc(r.status)}</td><td>${esc(r.error_message || "")}</td></tr>`
  ).join("");
}

document.getElementById("collect-now").addEventListener("click", async () => {
  const btn = document.getElementById("collect-now");
  const icon = document.getElementById("collect-icon");
  btn.disabled = true;
  icon.classList.add("spin");
  showToast("Running checks on the switch...", "info");
  try {
    await fetch(`/switches/${switchId}/collect`, { method: "POST" });
  } catch (e) {}
  setTimeout(async () => {
    await init();
    btn.disabled = false;
    icon.classList.remove("spin");
    showToast("Check complete.", "success");
  }, 9000);
});

async function init() {
  await renderSummary();
  await renderCharts();
  await renderHistoryTable();
}

init();
