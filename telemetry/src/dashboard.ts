// Owner dashboard: one static page, data from /admin/api/*. With Cloudflare Access the browser is already
// signed in; otherwise the page asks for the ADMIN_TOKEN once and keeps it in sessionStorage (this tab only).

export function dashboardHtml(): string {
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>League Remote telemetry</title>
<style>
body{margin:0;font:13px/1.4 -apple-system,Segoe UI,Inter,sans-serif;background:#0b1220;color:#e8e2d0}
header{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:12px 16px;border-bottom:1px solid #3a3320;background:#0f1828}
h1{font-size:15px;margin:0 12px 0 0;color:#c8aa6e;font-weight:600}
nav button,select,input,.btn{background:#152033;color:#e8e2d0;border:1px solid #3a3320;border-radius:4px;padding:5px 9px;font:inherit}
nav button.on{border-color:#c8aa6e;color:#f0e6d2}
main{padding:16px}
table{border-collapse:collapse;width:100%;margin:8px 0 20px}
th,td{padding:5px 8px;border-bottom:1px solid #1e2a3d;text-align:left;vertical-align:top;white-space:nowrap}
th{color:#c8aa6e;font-weight:600;position:sticky;top:0;background:#0b1220;cursor:pointer}
td.n{text-align:right;font-variant-numeric:tabular-nums}
tr:hover td{background:#111c2e}
a{color:#c8aa6e}
pre{background:#0f1828;border:1px solid #1e2a3d;padding:8px;overflow:auto;max-height:340px;white-space:pre-wrap}
.muted{color:#8a8f99}.bad{color:#e0645a}.warn{color:#e3b35a}
p.help{max-width:900px;color:#a9a49a}
</style></head><body>
<header><h1>League Remote telemetry</h1>
<nav id="tabs"></nav>
<label>days <select id="days"><option>1</option><option selected>7</option><option>30</option><option>90</option></select></label>
<label>app <select id="app"><option value="">both</option><option>mobile</option><option>desktop</option></select></label>
<label>platform <select id="platform"><option value="">all</option><option>ios</option><option>android</option><option>macos</option><option>windows</option></select></label>
<label>version <input id="version" size="8" placeholder="all"></label>
</header><main id="main"><p class="muted">Loading…</p></main>
<script>
const TABS = {
  overview: ["Overview", "overview", "Active installs per version, crash-free installs (no fatal error that day) and crash-free sessions (needs performance summaries)."],
  errors: ["Errors", "errors", "Error groups: identical errors counted together. Fatal first, then by count. Click a row for samples."],
  screens: ["Screens", "screens?by=screen", "Per screen. cost = hours × (jank % + hot % + battery %/h): the top rows are what to optimize first. Frame times in ms from merged histograms."],
  devices: ["Devices", "screens?by=device", "Per device model and OS: which devices struggle (jank, heat, drain)."],
  os: ["OS", "screens?by=os", "Per platform and OS major version."],
  versions: ["Versions", "screens?by=version", "Per app version: did a release make it faster or slower?"],
  requests: ["Requests", "requests", "Latency per endpoint. phone = phone→PC, api = desktop handler, lcu = desktop→League client, remote = desktop→internet. total_s ≈ waiting time caused."],
  requestsOs: ["Requests by OS", "requests?by=os", "Same, split by platform and OS."],
  process: ["Desktop process", "process", "Desktop CPU and memory, app start time, session length per OS and version."],
};
let tab = (location.hash.match(/tab=(\\w+)/) || [])[1] || "overview";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function headers() { const t = sessionStorage.getItem("tok"); return t ? { authorization: "Bearer " + t } : {}; }
function qs() {
  const p = new URLSearchParams({ days: $("days").value });
  for (const k of ["app", "platform", "version"]) if ($(k).value) p.set(k, $(k).value);
  return p.toString();
}
async function api(path) {
  const r = await fetch("/admin/api/" + path + (path.includes("?") ? "&" : "?") + qs(), { headers: headers() });
  if (r.status === 401) {
    const t = prompt("Admin token (kept for this tab only)");
    if (t) { sessionStorage.setItem("tok", t.trim()); return api(path); }
    throw new Error("unauthorized");
  }
  return r.json();
}
function table(rows, onClick) {
  if (!rows.length) return '<p class="muted">No data in this window.</p>';
  const cols = Object.keys(rows[0]).filter((c) => c !== "fp");
  const fmt = (c, v) => {
    if (c === "issue_url" && v) return '<a href="' + esc(v) + '" target="_blank" rel="noopener">issue</a>';
    if ((c === "first_seen" || c === "last_seen" || c === "received") && typeof v === "number") return new Date(v * 1000).toISOString().slice(0, 16).replace("T", " ");
    return esc(v);
  };
  let h = "<table><thead><tr>" + cols.map((c) => "<th>" + esc(c) + "</th>").join("") + "</tr></thead><tbody>";
  rows.forEach((r, i) => {
    h += '<tr data-i="' + i + '"' + (onClick ? ' style="cursor:pointer"' : "") + ">" +
      cols.map((c) => '<td class="' + (typeof r[c] === "number" ? "n" : "") + (c === "fatal" && r[c] ? " bad" : "") + '">' + fmt(c, r[c]) + "</td>").join("") + "</tr>";
  });
  return h + "</tbody></table>";
}
async function showError(fp) {
  const d = await api("error?fp=" + fp);
  if (!d.group) { $("main").innerHTML = '<p class="bad">Not found</p>'; return; }
  const g = d.group;
  let h = '<p><a href="#tab=errors">← errors</a></p><h2>' + esc(g.kind + ": " + g.type) + "</h2><p>" + esc(g.title) + "</p>" +
    "<pre>" + esc(g.frames) + "</pre><h3>Where</h3>" + table(d.byDim) + "<h3>Per day</h3>" + table(d.trend) + "<h3>Samples</h3>";
  for (const s of d.samples) {
    h += "<p class=muted>" + esc(new Date(s.received * 1000).toISOString() + " · " + s.version + " · " + s.platform + " " + s.os + " · " + s.device) + "</p>" +
      "<pre>" + esc(s.message + "\\n\\n" + s.stack) + "</pre><pre>" + esc(JSON.stringify(s.context, null, 1)) + "</pre>" +
      (s.log.length ? "<pre>" + esc(s.log.join("\\n")) + "</pre>" : "");
  }
  $("main").innerHTML = h;
}
async function load() {
  const m = location.hash.match(/error=([0-9a-f]{20})/);
  if (m) return showError(m[1]);
  const [title, path, help] = TABS[tab];
  $("tabs").innerHTML = Object.entries(TABS).map(([k, v]) => '<button class="' + (k === tab ? "on" : "") + '" data-t="' + k + '">' + v[0] + "</button>").join(" ");
  try {
    const rows = await api(path);
    $("main").innerHTML = '<p class="help">' + esc(help) + "</p>" + table(rows, tab === "errors");
    if (tab === "errors") $("main").querySelectorAll("tr[data-i]").forEach((tr) => tr.onclick = () => { location.hash = "error=" + rows[tr.dataset.i].fp; });
  } catch (e) { $("main").innerHTML = '<p class="bad">' + esc(e.message) + "</p>"; }
}
$("tabs").onclick = (e) => { const t = e.target.dataset.t; if (t) { tab = t; location.hash = "tab=" + t; } };
for (const k of ["days", "app", "platform", "version"]) $(k).onchange = load;
window.onhashchange = () => { const t = (location.hash.match(/tab=(\\w+)/) || [])[1]; if (t && TABS[t]) tab = t; load(); };
load();
</script></body></html>`;
}
