const $ = id => document.getElementById(id);
const sections = ["overview", "services", "incidents", "system"];
const series = [["cpu", "CPU", "#77b9ff"], ["memory", "Memory", "#b19af8"], ["disk", "Disk", "#5bd2b2"]];
let section, range = "1h", filter = "all", page = 1;
let historyData, chart, previous, controller, nextHistory = 0;

function escapeText(value) {
  return String(value ?? "Unavailable").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}
const cap = text => text.charAt(0).toUpperCase() + text.slice(1);
const number = (n, unit = "", digits = 1) => n == null ? "N/A" : n.toFixed(digits) + unit;
const percent = n => number(n, "%");
const capacity = (used, total) => total ? `${(used / 2**30).toFixed(1)} / ${(total / 2**30).toFixed(1)} GiB` : "Unavailable";
const date = t => t ? new Date(t * 1000).toLocaleString("en-US", {month:"short", day:"numeric", hour:"2-digit", minute:"2-digit", hour12:false}) : "Unavailable";

function duration(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  if (s >= 86400) return `${Math.floor(s/86400)}d ${Math.floor(s/3600)%24}h`;
  if (s >= 3600) return `${Math.floor(s/3600)}h ${Math.floor(s/60)%60}m`;
  if (s >= 60) return `${Math.floor(s/60)}m ${s%60}s`;
  return s + "s";
}

function status(text, level) {
  const safe = /^[a-z]+$/.test(level) ? level : "unknown";
  return `<span class="${safe}">${escapeText(text)}</span>`;
}

function table(headings, rows, empty = "No data available") {
  if (!rows.length) return `<p class="empty">${empty}</p>`;
  return `<div class="table"><table><thead><tr>${headings.map(h => `<th>${h}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(row => `<tr>${row.map(c => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function panel(title, body) {
  return `<article><h2>${title}</h2>${body}</article>`;
}

function list(items) {
  return items.map(([k, v]) => `<div class="line pair"><span class="muted">${escapeText(k)}</span><span>${escapeText(v)}</span></div>`).join("");
}

function serviceTable(rows, compact) {
  return table(compact ? ["Name", "Status", "Checked"] : ["Name", "Status", "Auto restart", "Last action", "Checked"],
    (rows || []).map(row => [escapeText(row.name), status(cap(row.status), row.status),
      ...(compact ? [] : [row.auto_restart ? "Enabled" : "Disabled", escapeText(row.action || "None")]),
      date(row.checked_at)]), "No services reported");
}

function showServices(data) {
  $("services").innerHTML = panel("Services", serviceTable(data.services, false)) +
    panel("Listening ports", table(["Port", "Protocol", "Status"], (data.ports || []).map(p =>
      [escapeText(p.port), "TCP", p.listening ? status("Listening", "normal") : status("Not listening", "critical")]),
      "No ports reported"));
}

function showIncidents(data, now) {
  $("records").innerHTML = data.items.map(row => {
    const end = row.resolved_at;
    const stats = [["Initial", row.initial_value], ["Peak", row.peak_value], ["Threshold", row.threshold],
                   ["Final", row.resolved_value]].filter(([,v]) => v != null)
                   .map(([k,v]) => k + " " + v + row.unit).join("  ·  ");
    return `<div><div class="line"><strong>${escapeText(row.name)}</strong>
      ${status(cap(row.severity) + " / " + cap(row.status), end ? "muted" : row.severity)}</div>
      <p>${date(row.started_at)} — ${end ? date(end) : "Ongoing"} · ${duration((end ?? now) - row.started_at)}</p>
      <p>${escapeText(stats || row.detail || "")}</p></div>`;
  }).join("") || '<p class="empty">No incidents in this view</p>';
  $("paging").hidden = page === 1 && !data.more;
  $("prev").disabled = page === 1;
  $("next").disabled = !data.more;
  $("page").textContent = "Page " + page;
}

function showSystem(data, now) {
  const s = data.system, security = data.security, trend = data.forecast;
  const processes = key => table(["Process", "PID", "CPU", "Memory"], (s.processes?.[key] || []).map(p =>
    [escapeText(p.name), escapeText(p.pid), percent(p.cpu), percent(p.memory)]));
  $("system").innerHTML = `<div class="grid two">` +
    panel("Host", list([["Operating system", s.os], ["Kernel", s.kernel], ["Uptime", duration(now-s.boot)],
      ["Logical CPUs", s.cores], ["Load average (1 min)", s.load_average], ["Temperature", number(s.temp, " °C")]])) +
    panel("Resources", list([["Swap usage", percent(s.swap)], ["Inodes", percent(s.inode)],
      ["File descriptors", percent(s.file_descriptor)], ["Zombie processes", s.zombie],
      ["Disk available", number(s.disk_free / 2**30, " GiB")],
      ["Disk forecast", trend ? (trend.days == null ? "Stable" : number(trend.days," days to full")) : "Collecting history"]])) +
    panel("Top CPU processes", processes("cpu")) + panel("Top memory processes", processes("memory")) +
    panel("Security updates", list([["Pending packages", security?.count ?? security?.status], ["Last checked", date(data.security_at)]])) +
    panel("TLS certificates", data.certificates?.length ? list(data.certificates.map(r => [r.host, r.detail])) :
      '<p class="empty">No certificates reported</p>') + "</div>";
}

function spark(key, color) {
  const values = (historyData?.samples || []).map(r => r[key]).filter(v => v != null);
  if (values.length < 2) return "";
  const low = Math.min(...values), span = Math.max(Math.max(...values)-low, 5);
  const points = values.map((v,i) => `${i*140/(values.length-1)},${39-(v-low)*33/span}`).join(" ");
  return `<svg class="spark" aria-hidden="true" viewBox="0 0 140 44" preserveAspectRatio="none">
    <defs><linearGradient id="fill-${key}" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".22"/>
    <stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
    <polygon points="0,44 ${points} 140,44" fill="url(#fill-${key})"/>
    <polyline points="${points}" fill="none" stroke="${color}" vector-effect="non-scaling-stroke" stroke-width="1.5"/></svg>`;
}

function showOverview(data) {
  const s = data.system, l = data.live;
  const details = [s.cores + " logical cores", capacity(l.memory_used, l.memory_total), capacity(s.disk_used, s.disk_total)];
  $("cards").innerHTML = series.map(([key,label,color],i) => `<article class="card">
    <h2>${label} usage</h2><strong>${percent(l[key] ?? s[key])}</strong>${spark(key,color)}
    <small>${escapeText(details[i])}</small></article>`).join("");
  const total = (a,b) => a == null && b == null ? null : (a || 0) + (b || 0);
  const rates = rows => '<div class="labels">' + rows.map(([k,v]) =>
    `<div><small>${k}</small><strong>${number(v,"",2)}${v == null ? "" : "<small>MB/s</small>"}</strong></div>`).join("") + "</div>";
  $("throughput").innerHTML = panel("Network", rates([["Upload",l.tx],["Download",l.rx]])) +
    panel("Disk I/O", rates([["Read",total(l.hdd_read,l.ssd_read)],["Write",total(l.hdd_write,l.ssd_write)]]));
  $("compact-services").innerHTML = serviceTable(data.services?.slice(0,4), true);
  $("recent").innerHTML = table(["Incident", "Severity", "Status"], data.incidents.map(r =>
    [escapeText(r.name), status(cap(r.severity),r.severity), status(cap(r.status), r.resolved_at ? "muted" : r.severity)]),
    "No incidents recorded");
}

function drawChart() {
  chart?.destroy();
  chart = null;
  const el = $("plot");
  el.replaceChildren();
  $("chart-time").textContent = "";
  const {samples, start, end, bucket} = historyData;
  const labels = (row) => {
    $("legend").innerHTML = series.map(([key,label,color]) =>
      `<span style="border-color:${color}">${label} ${row ? percent(row[key]) : ""}</span>`).join("");
    $("chart-time").textContent = row ? date(row.timestamp) : "";
  };
  labels(null);
  if (samples.length < 2) {
    el.innerHTML = '<p>Waiting for two one-minute samples</p>';
    return;
  }
  const rows = [];
  for (const sample of samples) {
    if (rows.length && sample.timestamp - rows[rows.length-1].timestamp > 2*bucket)
      rows.push({timestamp: sample.timestamp - bucket});
    rows.push(sample);
  }
  const axis = {stroke:"#959da9", grid:{stroke:"#272b31",width:1}, ticks:{show:false},
                font:"11px Segoe UI, Arial", gap:9};
  const compact = el.clientWidth < 500;
  const options = {
    width: el.clientWidth, height: 230, padding:[12,compact?18:26,0,0],
    cursor:{drag:{x:false,y:false},y:false}, legend:{show:false},
    scales:{x:{range:() => [start,end]},y:{range:[0,100]}},
    axes:[
      {...axis, grid:{show:false}, size:30, space:compact?75:105,
        values:(_,ticks) => ticks.map(t => new Date(t*1000).toLocaleString("en-GB",
          range==="7d" ? {day:"numeric",month:"short"} : {hour:"2-digit",minute:"2-digit"}))},
      {...axis,size:44,splits:() => [0,25,50,75,100],values:(_,ticks) => ticks.map(t => t+"%")}
    ],
    series:[{},...series.map(([,label,color]) => ({label,stroke:color,width:1.8,points:{show:false}}))],
    hooks:{setCursor:[plot => labels(rows[plot.cursor.idx])]}
  };
  chart = new uPlot(options, [rows.map(r=>r.timestamp),...series.map(([k])=>rows.map(r=>r[k] ?? null))], el);
}

new ResizeObserver(() => {
  const width = $("plot").clientWidth;
  if (width && chart && chart.width !== width) drawChart();
}).observe($("plot"));

async function refresh() {
  controller?.abort();
  controller = new AbortController();
  const {signal} = controller;
  const get = async path => {
    const response = await fetch("/api/" + path, {signal});
    if (!response.ok) throw Error("Unable to load collector data");
    return response.json();
  };
  try {
    const needHistory = section === "overview" && Date.now() >= nextHistory;
    let request;
    if (needHistory) request = get("metrics?range=" + range);
    if (section === "system") request = get("system");
    if (section === "incidents") request = get(`incidents?status=${filter}&page=${page}`);
    const [data, details] = await Promise.all([get("overview"), request]);
    if (signal.aborted) return;
    const s = data.system;
    $("status").textContent = cap(data.status);
    $("status").className = data.status;
    $("hostname").textContent = s?.hostname ?? "Server overview";
    $("subtitle").textContent = s ? `${s.os}  ·  Uptime ${duration(data.now-s.boot)}  ·  ${data.active_incidents} active incidents` : "";
    $("freshness").textContent = data.live_at ? "Updated " + duration(data.now-data.live_at) + " ago" : "Connecting";
    $("notice").hidden = !data.stale.length;
    $("notice").textContent = "Waiting for fresh data from " + data.stale.join(", ") + ".";
    if (!s || !data.live) return;
    $(section).hidden = false;
    if (section === "overview") {
      if (needHistory) {
        historyData = details;
        nextHistory = Date.now() + 60000;
      }
      showOverview(data);
      if (needHistory || !chart) drawChart();
    } else if (section === "services") showServices(data);
    else if (section === "system") showSystem(details, data.now);
    else showIncidents(details, data.now);
    previous = section;
  } catch (error) {
    if (signal.aborted) return;
    $("freshness").textContent = "Disconnected";
    $("status").className = "offline";
    $("status").textContent = "Offline";
    $("notice").hidden = false;
    $("notice").textContent = previous ? "Update failed. Displayed readings may be outdated." :
      "Waiting for the collector. Data will appear automatically when the database is ready.";
    console.warn(error.message);
  }
}

function navigate() {
  const target = location.hash.slice(1);
  section = sections.includes(target) ? target : "overview";
  document.querySelectorAll("nav a").forEach(a => {
    if (a.hash === "#" + section) a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
  });
  for (const id of sections) $(id).hidden = true;
  nextHistory = 0;
  refresh();
}

function toggle(id, action) {
  $(id).addEventListener("click", e => {
    if (!e.target.matches("button")) return;
    for (const b of $(id).children) b.setAttribute("aria-pressed", b === e.target);
    action(e.target.dataset[id]);
    refresh();
  });
}

toggle("range", value => { range = value; nextHistory = 0; });
toggle("filter", value => { filter = value; page = 1; });
$("prev").onclick = () => { page--; refresh(); };
$("next").onclick = () => { page++; refresh(); };
window.addEventListener("hashchange", navigate);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); }, 10000);
navigate();
