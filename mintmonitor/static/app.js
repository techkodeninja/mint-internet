"use strict";
const el = id => document.getElementById(id);
const set = (id, value) => { el(id).textContent = value; };
const fmt = (n, digits = 1, suffix = "") => typeof n === "number" && Number.isFinite(n) ? n.toFixed(digits) + suffix : "—";
const when = ts => ts ? new Date(ts * 1000).toLocaleString() : "—";
const state = {busy: false, charts: [], selection: null};
async function api(path) {
  const response = await fetch("/api/v1/" + path, {cache: "no-store",headers:{"X-Mint-Session":"required"}});
  if (response.status === 401) { location.replace("/login"); throw new Error("Session expired."); }
  if (!response.ok) throw new Error("API request failed (" + response.status + ").");
  return response.json();
}
function radio(type, info) {
  info = info || {};
  set("bands-" + type, info.bands?.length ? info.bands.join(" · ").toUpperCase() : "No band data");
  const list = el("radio-" + type);
  list.replaceChildren();
  for (const [key, label, unit] of [["rsrp","RSRP"," dBm"],["rsrq","RSRQ"," dB"],["sinr","SINR"," dB"],["rssi","RSSI"," dBm"],["bars","Bars",""],["pci","PCI",""]]) {
    const div = document.createElement("div"), dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label; dd.textContent = fmt(info[key], key === "bars" ? 1 : 0, unit);
    div.append(dt, dd); list.append(div);
  }
}
function chart(id, data, series, hours) {
  const canvas = el(id), rect = canvas.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
  const w = Math.max(rect.width, 220), h = Math.max(rect.height, 160);
  canvas.width = w * ratio; canvas.height = h * ratio;
  const ctx = canvas.getContext("2d"); ctx.scale(ratio, ratio);
  const vals = data.flatMap(row => series.map(s => s.get(row))).filter(Number.isFinite);
  const summary = el(id.replace("-chart", "-summary"));
  ctx.font = "11px system-ui"; ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim();
  if (!vals.length) {
    ctx.textAlign = "center"; ctx.fillText("No measurements in this window", w / 2, h / 2);
    summary.textContent = "Waiting for measurable data.";
    return;
  }
  let min = Math.min(...vals), max = Math.max(...vals);
  if (min === max) { min -= Math.max(1, Math.abs(min) * .05); max += Math.max(1, Math.abs(max) * .05); }
  else { const p = (max - min) * .1; min -= p; max += p; }
  const start = Date.now() / 1000 - hours * 3600, end = start + hours * 3600;
  const left = 43, right = w - 9, top = 10, bottom = h - 28;
  const x = t => left + (right - left) * Math.max(0, Math.min(1, (t - start) / (end - start)));
  const y = v => bottom - (bottom - top) * (v - min) / (max - min);
  ctx.textAlign = "right";
  for (let i = 0; i <= 4; i++) {
    const v = min + (max - min) * i / 4, py = y(v);
    ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim(); ctx.fillText(v.toFixed(max - min < 5 ? 1 : 0), left - 6, py + 4);
    ctx.strokeStyle = getComputedStyle(document.documentElement).getPropertyValue("--line").trim(); ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(right, py); ctx.stroke();
  }
  for (const s of series) {
    ctx.strokeStyle = s.color; ctx.fillStyle = s.color; ctx.lineWidth = 2; ctx.beginPath();
    let active = false;
    for (const row of data) {
      const value = s.get(row);
      if (!Number.isFinite(value)) { active = false; continue; }
      if (active) ctx.lineTo(x(row.ts), y(value)); else ctx.moveTo(x(row.ts), y(value));
      active = true;
    }
    ctx.stroke();
    for (const row of data) { const value = s.get(row); if (Number.isFinite(value)) { ctx.beginPath(); ctx.arc(x(row.ts), y(value), data.length < 100 ? 2.7 : 1.2, 0, Math.PI * 2); ctx.fill(); } }
  }
  ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim(); ctx.textAlign = "left";
  const timeLabel = t => new Date(t * 1000).toLocaleString([], hours > 24 ? {month:"short", day:"numeric"} : {hour:"2-digit", minute:"2-digit"});
  ctx.fillText(timeLabel(start), left, h - 5); ctx.textAlign = "right"; ctx.fillText(timeLabel(end), right, h - 5);
  summary.textContent = series.map(s => {
    const v = data.map(s.get).filter(Number.isFinite);
    return v.length ? s.label + ": " + fmt(v[v.length - 1]) + " latest · " + v.length + " samples" : s.label + ": no data";
  }).join(" | ");
}
function renderCharts() {
  for (const args of state.charts) chart(...args);
}
function renderEvents(items) {
  const list = el("event-list"); list.replaceChildren();
  if (!items.length) { const empty = document.createElement("li"); empty.textContent = "No events recorded."; empty.className = "muted"; list.append(empty); return; }
  for (const item of items) {
    const li = document.createElement("li"), label = document.createElement("span"), message = document.createElement("span"), time = document.createElement("time");
    label.className = "tag" + (item.kind === "outage" ? " outage" : "");
    label.textContent = item.kind.replaceAll("_", " "); message.textContent = item.message;
    time.textContent = when(item.ts); time.dateTime = new Date(item.ts * 1000).toISOString();
    li.append(label, message, time); list.append(li);
  }
}
async function refresh() {
  if (state.busy) return;
  state.busy = true; el("refresh").disabled = true; el("connection").disabled = true; el("hours").disabled = true;
  try {
    const result = await api("connections"), select = el("connection"), prior = state.selection || select.value;
    select.replaceChildren();
    for (const c of result.connections) { const opt = document.createElement("option"); opt.value = c.id; opt.textContent = c.name; select.append(opt); }
    const c = result.connections.find(item => item.id === prior) || result.connections[0];
    if (!c) throw new Error("No configured connections.");
    const overview=el("link-overview");overview.replaceChildren();overview.hidden=result.connections.length<=1;
    for(const link of result.connections){
      const button=document.createElement("button");button.type="button";button.className="link-summary";
      const name=document.createElement("strong"),detail=document.createElement("span");name.textContent=link.name;
      detail.textContent=(link.stale?"Stale":link.latest?.online?"Online":"Probes offline")+" · "+fmt(link.latest?.latency_ms,1," ms");
      button.setAttribute("aria-pressed",String(link.id===c.id));button.append(name,detail);
      button.addEventListener("click",()=>{state.selection=link.id;refresh();});overview.append(button);
    }
    select.value = c.id; state.selection = c.id;
    document.dispatchEvent(new CustomEvent("mint-connection", {detail:c}));
    const hours = Number(el("hours").value), base = "connections/" + encodeURIComponent(c.id) + "/";
    const [history, speeds, events] = await Promise.all([api(base + "history?hours=" + hours + "&limit=10000"),api(base + "speeds?hours=" + hours + "&limit=1000"),api(base + "events?limit=30")]);
    const last = c.latest, gateway = last?.gateway;
    set("name", c.name); set("online", c.stale ? "Awaiting current data" : last.online ? "Online" : "Probes offline");
    el("online-dot").className = "dot" + (c.stale ? " neutral" : last.online ? "" : " offline");
    set("updated", last ? "Last sample " + when(last.ts) + (c.stale ? " · stale" : "") : "Waiting for the first sample…");
    set("gateway", [gateway?.model, gateway?.firmware, c.gateway_url].filter(Boolean).join(" · ") || "Generic internet monitor");
    set("ip", last?.public_ip || "—"); set("latency", fmt(last?.latency_ms, 1, " ms"));
    set("ping-details", "Loss " + fmt(last?.packet_loss_percent,1,"%") + " · RTT variation " + fmt(last?.rtt_variation_ms,1," ms"));
    set("uptime", fmt(c.uptime_24h.percent, 2, "%")); set("sample-count", c.uptime_24h.samples + " samples in last 24h");
    set("download", fmt(c.speed?.download_mbps, 1, " Mbps")); set("upload", fmt(c.speed?.upload_mbps, 1, " Mbps"));
    for (const note of document.querySelectorAll(".speed-note")) note.textContent = c.speed ? (c.speed.provider==="ookla"?"Ookla":"iperf3") + " · " + when(c.speed.ts) : c.speed_enabled ? "Awaiting first test" : "Speed test disabled";
    set("gateway-note", gateway?.status === "available" ? "Read-only telemetry" + (gateway.uptime_seconds != null ? " · Uptime " + Math.floor(gateway.uptime_seconds / 3600) + "h" : "") : c.adapter === "none" ? "Gateway telemetry disabled." : "Telemetry unavailable or unsupported. Internet probes remain active.");
    radio("5g", gateway?.signal?.["5g"]); radio("4g", gateway?.signal?.["4g"]);
    state.charts = [
      ["latency-chart",history.items,[{get:r=>r.latency_ms,label:"Latency",color:getComputedStyle(document.documentElement).getPropertyValue("--mint").trim()}],hours],
      ["signal-chart",history.items,[{get:r=>r.gateway?.signal?.["5g"]?.rsrp,label:"5G RSRP",color:getComputedStyle(document.documentElement).getPropertyValue("--mint").trim()}],hours],
      ["speed-chart",speeds.items,[{get:r=>r.download_mbps,label:"Download",color:getComputedStyle(document.documentElement).getPropertyValue("--mint").trim()},{get:r=>r.upload_mbps,label:"Upload",color:getComputedStyle(document.documentElement).getPropertyValue("--blue").trim()}],hours]
    ];
    renderCharts(); renderEvents(events.items); el("error").hidden = true;
  } catch (error) {
    set("error", error.message + " Retrying automatically."); el("error").hidden = false;
  } finally { state.busy = false; el("refresh").disabled = false; el("connection").disabled = false; el("hours").disabled = false; }
}
el("refresh").addEventListener("click", refresh);
el("connection").addEventListener("change", () => { state.selection = el("connection").value; refresh(); });
el("hours").addEventListener("change", refresh);
window.addEventListener("resize", renderCharts);
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
refresh();
setInterval(refresh, 30000);
