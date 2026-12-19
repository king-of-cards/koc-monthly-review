// KOC Monthly Review dashboard.
// In production the backend replaces the __KOC_DATA__ placeholder in index.html with the data
// object (see backend/src/koc_review/analysis/dashboard.py for its shape). In dev (npm run dev)
// the bundled sample data is used: real structure, random numbers.
// Every number on the page follows the From-To period and the Compare choice; the rules live in
// analysis.js (a port of the backend's period.py).
import "./styles.css";
import {
  analyzePeriod, compareRange, periodValue, state as kpiState, scoreText, pct, better,
  POINTS, STATE_LABELS, baselineOutlier, trustText, addTrust,
} from "./analysis.js";

async function loadData() {
  const raw = document.getElementById("data").textContent.trim();
  if (raw && raw !== "__KOC_DATA__") return JSON.parse(raw);
  if (import.meta.env.DEV) return (await import("./sample-data.json")).default;
  throw new Error("No report data found in the page.");
}

const D = await loadData();
const NM = D.months.length;
const FB = D.fb || {};
const DEF = D.default || { from: NM - 1, to: NM - 1, compare: "prev" };
const CMP_LABEL = { prev: "previous period", ly: "same period last year", target: "target", custom: "custom range" };
const S = {
  view: "overview", from: DEF.from, to: DEF.to, cmp: DEF.compare || "prev", cfrom: null, cto: null,
  range: 12, status: "all", q: "", depts: new Set(D.depts.map(d => d.name)), sort: { key: "sev", dir: 1 },
};
let R = null; // analysis of the current selection
const $ = s => document.querySelector(s);
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

// ---------- numbers ----------
function fmt(v, k) {
  if (v == null || isNaN(v)) return "—";
  switch (k) {
    case "currency": return "₹" + inr.format(v);
    case "percent": return (v * 100).toFixed(1) + "%";
    case "days": return v.toFixed(1) + " days";
    case "hours": return v.toFixed(1) + " hrs";
    case "minutes": return v.toFixed(1) + " min";
    default: return Math.abs(v) < 100 && !Number.isInteger(v) ? v.toFixed(1) : inr.format(v);
  }
}
// a value that may be missing: missing is "no data", never 0
const fmtv = (v, k) => v == null ? `<span class="nd">no data</span>` : esc(fmt(v, k));
function short(v, k) {
  if (v == null || isNaN(v)) return "—";
  if (k === "percent") return (v * 100).toFixed(Math.abs(v) < 0.2 ? 1 : 0) + "%";
  const p = k === "currency" ? "₹" : "", a = Math.abs(v);
  if (a >= 1e7) return p + (v / 1e7).toFixed(1) + "Cr";
  if (a >= 1e5) return p + (v / 1e5).toFixed(1) + "L";
  if (a >= 1e3) return p + (v / 1e3).toFixed(1) + "k";
  return p + (a < 10 ? v.toFixed(1) : Math.round(v));
}
const SCORED = ["good", "watch", "bad"];
const isScored = st => SCORED.includes(st);
const cls = st => isScored(st) ? st : st === "to_confirm" ? "conf" : st === "error" ? "err" : "none";
const dotCls = st => isScored(st) ? st : "none";
const sev = st => st === "bad" ? 0 : st === "watch" ? 1 : st === "good" ? 3 : 2;
const hcls = s => s == null ? "none" : s >= 75 ? "good" : s >= 50 ? "watch" : "bad";
const hlabel = s => s == null ? "Not scored yet" : s >= 75 ? "Healthy" : s >= 50 ? "Needs attention" : "At risk";
// a department score that rests on fewer than LOW_CONF KPIs is shown grey, "Low confidence"
// (it still counts toward the overall score)
const LOW_CONF = 3;
const lowConf = s => s != null && s.score != null && s.count < LOW_CONF;
const basedOn = s => s.score == null ? "" : `based on ${s.count} KPI${s.count === 1 ? "" : "s"}`;
const scoreBased = s => s.score == null ? "—" : `${s.score} · ${basedOn(s)}`;
const lcTag = s => lowConf(s) ? ` <span class="lctag" title="Only ${s.count} KPI${s.count === 1 ? "" : "s"} scored: read with caution">Low confidence</span>` : "";
const dhcls = s => lowConf(s) ? "none" : hcls(s.score);   // health colour class, grey when low confidence
const ptsText = st => st in POINTS ? `${POINTS[st]} pt` : "not scored";
const monthState = (k, i) => kpiState(k, periodValue(k, i, i), baselineOutlier(k, D.month_keys) != null);
const mval = (k, i) => periodValue(k, i, i).value;

// ---------- the selection ----------
function periodLabel(a, b, short_) {
  const m = short_ ? D.months : D.months_full;
  if (a == null || b == null || a < 0 || b >= NM || a > b) return "before the data starts";
  return a === b ? m[a] : `${m[a]} – ${m[b]}`;
}
function customRange() {
  if (S.cmp !== "custom") return null;
  const n = S.to - S.from + 1;
  if (S.cfrom == null) { S.cfrom = Math.max(0, S.from - n); S.cto = Math.max(0, S.from - 1); }
  return [Math.min(S.cfrom, S.cto), Math.max(S.cfrom, S.cto)];
}
function cmpText() {
  const rng = compareRange(S.cmp, S.from, S.to, customRange());
  return S.cmp === "target" ? "vs target" : `vs ${CMP_LABEL[S.cmp]} (${periodLabel(rng[0], rng[1], true)})`;
}
const cmpShort = () => S.cmp === "target" ? "vs target" : S.cmp === "prev" ? "vs prev. period" : S.cmp === "ly" ? "vs last year" : "vs custom";
const isDefaultSel = () => S.from === DEF.from && S.to === DEF.to && S.cmp === (DEF.compare || "prev");
function analyze() { R = analyzePeriod(D, S.from, S.to, S.cmp, customRange()); }

// rows: one per KPI with its analysis
function allRows() {
  const rows = [];
  D.depts.forEach((d, di) => d.kpis.forEach((k, ki) => {
    const r = R.depts[di].kpis[ki];
    rows.push({ d, di, k, ki, r, st: r.state });
  }));
  return rows;
}
const statusMatch = st => S.status === "all" || (S.status === "other" ? !isScored(st) : st === S.status);
function filtered(ignoreStatus, onlyDept) {
  const q = S.q.trim().toLowerCase();
  return allRows().filter(x => (onlyDept == null ? S.depts.has(x.d.name) : x.di === onlyDept)
    && (ignoreStatus || statusMatch(x.st))
    && (!q || x.k.name.toLowerCase().includes(q) || x.d.name.toLowerCase().includes(q) || (x.k.page || "").toLowerCase().includes(q)));
}
function countSt(states) {
  const c = { good: 0, watch: 0, bad: 0, other: 0 };
  states.forEach(s => isScored(s) ? c[s]++ : c.other++);
  return c;
}
function sumScore(list) { // combine score objects of several departments
  const pts = list.reduce((a, s) => a + s.points, 0), n = list.reduce((a, s) => a + s.count, 0);
  return { points: pts, count: n, score: n ? Math.floor(100 * pts / n + 0.5) : null };
}
const selScore = () => sumScore(R.depts.filter((_, di) => S.depts.has(D.depts[di].name)).map(x => x.score));
const selBase = () => { const b = R.depts.filter((x, di) => S.depts.has(D.depts[di].name) && x.base_score).map(x => x.base_score); return b.length ? sumScore(b) : null; };

// ---------- small html pieces ----------
// momentum (indicator only): ▲ improving / ▼ worsening for 2+ months in a row
const momTag = r => r && r.momentum ? `<span class="mom ${r.momentum.dir}" title="${esc(r.momentum.dir)} ${r.momentum.months} months in a row (indicator only, not in the score)">${r.momentum.dir === "improving" ? "▲" : "▼"} ${r.momentum.months} months</span>` : "";
const momCounts = m => m && (m.improving || m.worsening) ? `<span class="momc" title="KPIs improving / worsening 2+ months in a row"><b class="mom improving">▲ ${m.improving}</b> <b class="mom worsening">▼ ${m.worsening}</b></span>` : "";
const selTrust = () => { const t = R.depts.filter((_, di) => S.depts.has(D.depts[di].name)).map(x => x.trust); return t.length ? t.reduce(addTrust) : null; };
const pill = st => `<span class="pill ${cls(st)}"><i></i>${esc(STATE_LABELS[st])}</span>`;
function chip(k, r, label) {
  if (S.cmp === "target" && r.base == null) return `<span class="chip flat nd">no target${label ? ` <em>${label}</em>` : ""}</span>`;
  if (r.delta_pct == null) return `<span class="chip flat nd">no data${label ? ` <em>${label}</em>` : ""}</span>`;
  const p = r.delta_pct, b = better(k.dir, p), c = b == null ? "flat" : b > 0.05 ? "up" : b < -0.05 ? "down" : "flat";
  return `<span class="chip ${c}">${p >= 0 ? "▲" : "▼"} ${Math.abs(p).toFixed(1)}%${label ? ` <em>${label}</em>` : ""}</span>`;
}
function chipP(k, p, label) { // plain % change chip (tooltips)
  if (p == null) return `<span class="chip flat nd">no data${label ? ` <em>${label}</em>` : ""}</span>`;
  const b = better(k.dir, p), c = b == null ? "flat" : b > 0.05 ? "up" : b < -0.05 ? "down" : "flat";
  return `<span class="chip ${c}">${p >= 0 ? "▲" : "▼"} ${Math.abs(p).toFixed(1)}%${label ? ` <em>${label}</em>` : ""}</span>`;
}
function gauge(score, size, gcls, low) {
  const r = 56, c = 2 * Math.PI * r, f = score == null ? 0 : Math.max(0, Math.min(1, score / 100));
  const col = low ? "var(--text3)" : `var(--${hcls(score)})`;
  return `<svg class="${gcls || ""}" viewBox="0 0 140 140" width="${size}" height="${size}" role="img" aria-label="Health score ${score == null ? "not available" : score + " out of 100"}">
    <circle cx="70" cy="70" r="${r}" fill="none" stroke="${gcls ? "var(--track)" : "rgba(255,255,255,.12)"}" stroke-width="12"/>
    <circle cx="70" cy="70" r="${r}" fill="none" stroke="${col}" stroke-width="12" stroke-linecap="round"
      stroke-dasharray="${(c * f).toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 70 70)"/>
    <text x="70" y="66" text-anchor="middle" dominant-baseline="central" class="g-num">${score == null ? "—" : score}</text>
    <text x="70" y="94" text-anchor="middle" class="g-sub">HEALTH / 100</text></svg>`;
}
function spark(k, end, n) {
  const s = Math.max(0, end - n + 1), v = [];
  for (let i = s; i <= end; i++) v.push(mval(k, i));
  const nums = v.filter(x => x != null);
  if (nums.length < 2) return nums.length ? "" : `<span class="nd">no data</span>`;
  let lo = Math.min(...nums), hi = Math.max(...nums); if (lo === hi) { lo -= 1; hi += 1; }
  const W = 96, H = 28, X = j => 3 + j * (W - 8) / (v.length - 1), Y = q => 4 + (hi - q) * (H - 8) / (hi - lo);
  let d = "", pen = false;
  v.forEach((q, j) => { if (q == null) { pen = false; return; } d += (pen ? "L" : "M") + X(j).toFixed(1) + "," + Y(q).toFixed(1); pen = true; });
  const last = v[v.length - 1], st = monthState(k, end);
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true"><path d="${d}" fill="none" stroke="var(--series)" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round"/>` +
    (last != null ? `<circle cx="${X(v.length - 1).toFixed(1)}" cy="${Y(last).toFixed(1)}" r="3.2" fill="var(--${isScored(st) ? st : "series"})" stroke="var(--card)" stroke-width="1.5"/>` : "") + `</svg>`;
}
function niceTicks(lo, hi, count) {
  const span = hi - lo; if (span <= 0) return [lo];
  const raw = span / count, mag = Math.pow(10, Math.floor(Math.log10(raw))), r = raw / mag;
  const step = (r < 1.5 ? 1 : r < 3 ? 2 : r < 7 ? 5 : 10) * mag, out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi + step * 1e-6; t += step) out.push(+t.toFixed(10));
  return out;
}
function srcLine(d, k) {
  const s = k.src || {};
  const date = s.date_column ? `${esc(s.date_column)}${s.date_guessed ? " <em>(guessed)</em>" : ""}` : "";
  const filt = (s.filters || []).length ? ` · where ${esc(s.filters.join(" and "))}` : "";
  return `<div class="src" title="Where this number comes from"><span>${esc(d.report)}</span> › <span>${esc(k.page || "—")}</span> › <code>${esc(s.detail || "—")}</code>${filt}${date ? ` · by ${date}` : ""}</div>`;
}
function whyNot(k, r) { // one line on why a KPI isn't scored
  switch (r.state) {
    case "no_source": return "No Power BI source yet" + (k.note ? `: ${k.note}` : ".");
    case "error": return `Error in source: ${k.error}`;
    case "to_confirm": return k.verified ? "Verified against Power BI, but not scored until an agreed target is set." : "To confirm against Power BI before it is scored.";
    case "info": return "Shown for information, not scored.";
    case "neutral": return "Neither higher nor lower is better, so it isn't scored.";
    case "not_scored": return "Not scored by config.";
    case "no_data": return "No data in this period.";
    case "not_settled": return `Not settled yet: ${D.months_full[k.settled_to + 1]} is scored once it is ${k.settle} month${k.settle > 1 ? "s" : ""} old (statuses are as of today, so recent months are understated).`;
    case "no_target": return "No target set yet (config/kpis.yaml).";
    case "baseline_unreliable": { const o = baselineOutlier(k, D.month_keys);
      return o ? `Baseline target unreliable: ${D.months_full[o.month]} (${fmt(o.value, k.format)}) is more than twice the other months (${o.others.map(x => fmt(x, k.format)).join(", ")}). Shown, not scored, until a target is agreed.` : "Baseline target unreliable, not scored."; }
    default: return "";
  }
}
const tbadge = k => k.target_source === "baseline" && k.target != null
  ? ` <span class="tbadge" title="Baseline target: ${esc(k.target_basis || "recent average")}, until an agreed target is set">baseline</span>`
  : k.target_source === "agreed" && k.target != null ? ` <span class="tbadge agreed" title="${esc(k.target_basis || "agreed target")}">agreed</span>` : "";
const keyb = k => k.priority ? `<span class="keyb" title="Key KPI for this department (listed first; no effect on the score)">Key</span>` : "";
const vbadge = k => k.verified ? `<span class="vbadge" title="Checked against Power BI by hand">✓ Verified</span>` : "";
function partial(d) { // the source's first month is partial: is it inside the selection?
  if (!d.data_starts) return null;
  const i = D.month_keys.indexOf(d.data_starts.slice(0, 7)), day = +d.data_starts.slice(8, 10);
  if (i < 0 || day <= 1 || i < S.from || i > S.to) return null;
  const dt = new Date(d.data_starts + "T00:00:00");
  return `${D.months_full[i]} is a partial month: data starts ${dt.getDate()} ${dt.toLocaleString("en-GB", { month: "short" })} ${dt.getFullYear()}`;
}
const pbadge = d => partial(d) ? `<span class="pbadge" title="${esc(partial(d))}">partial month</span>` : "";
const judgeable = (k, st) => !(k.confirm || k.info || k.unavailable || k.error) && !["to_confirm", "info", "no_source", "error", "not_settled"].includes(st);
const haveText = r => r.n > 1 && r.value != null && r.have < r.n ? ` · ${r.have} of ${r.n} months have data` : "";

// ---------- tooltip ----------
const tip = $("#tip");
function showTip(html, x, y) {
  tip.innerHTML = html; tip.style.opacity = 1;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let left = x + 14, top = y - h - 12;
  if (left + w > innerWidth - 8) left = x - w - 14;
  if (top < 8) top = y + 16;
  tip.style.left = left + "px"; tip.style.top = top + "px";
}
const hideTip = () => { tip.style.opacity = 0; };

// ---------- interactive line chart (monthly values; the selected period is shaded) ----------
function drawLine(el) {
  const k = D.depts[+el.dataset.d].kpis[+el.dataset.k];
  const end = S.to, s = Math.max(0, Math.min(S.from, S.range === "all" ? 0 : end - S.range + 1));
  const v = [], lab = [];
  for (let i = s; i <= end; i++) { v.push(mval(k, i)); lab.push(D.months[i]); }
  const W = Math.max(220, el.clientWidth), H = el.clientHeight || 156, P = { l: 46, r: 14, t: 14, b: 24 };
  const nums = v.filter(x => x != null); if (k.target) nums.push(k.target);
  if (!v.some(x => x != null)) { el.innerHTML = '<div class="empty">No data in these months</div>'; return; }
  let lo = Math.min(...nums), hi = Math.max(...nums);
  if (lo === hi) { const a = Math.abs(lo) * 0.1 || 1; lo -= a; hi += a; }
  const pad = (hi - lo) * 0.16; const minData = Math.min(...nums); lo -= pad; hi += pad; if (minData >= 0 && lo < 0) lo = 0;
  const n = v.length, step = n < 2 ? 0 : (W - P.l - P.r) / (n - 1);
  const X = j => P.l + (n < 2 ? (W - P.l - P.r) / 2 : j * step), Y = q => P.t + (hi - q) * (H - P.t - P.b) / (hi - lo);
  const gid = "g" + el.dataset.d + "_" + el.dataset.k;
  let g = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(k.name)} trend">
    <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--series)" stop-opacity=".16"/><stop offset="1" stop-color="var(--series)" stop-opacity="0"/></linearGradient></defs>`;
  const band = (a, b, fill) => {
    const ja = Math.max(a, s) - s, jb = Math.min(b, end) - s; if (jb < ja || b < s) return "";
    const x1 = n < 2 ? P.l : X(ja) - step / 2, x2 = n < 2 ? W - P.r : X(jb) + step / 2;
    return `<rect x="${Math.max(P.l - 6, x1).toFixed(1)}" y="${P.t - 6}" width="${(Math.min(W - P.r + 6, x2) - Math.max(P.l - 6, x1)).toFixed(1)}" height="${H - P.t - P.b + 6}" fill="${fill}" rx="4"/>`;
  };
  const rng = R.compare_range;
  if (rng) g += band(rng[0], rng[1], "var(--cmpband)");
  g += band(S.from, S.to, "var(--selband)");
  niceTicks(lo, hi, 3).forEach(t => { if (t < lo || t > hi) return;
    g += `<line x1="${P.l}" x2="${W - P.r}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--line2)"/>
        <text x="${P.l - 8}" y="${Y(t)}" text-anchor="end" dominant-baseline="central" font-size="10.5" fill="var(--text3)">${short(t, k.format)}</text>`; });
  const ticks = n <= 3 ? [...Array(n).keys()] : [0, Math.floor((n - 1) / 2), n - 1];
  ticks.forEach(j => { g += `<text x="${X(j)}" y="${H - 6}" text-anchor="${j === 0 && n > 1 ? "start" : j === n - 1 && n > 1 ? "end" : "middle"}" font-size="10.5" fill="var(--text3)">${esc(lab[j])}</text>`; });
  if (k.target) {
    const ty = Y(k.target);
    g += `<line x1="${P.l}" x2="${W - P.r}" y1="${ty}" y2="${ty}" stroke="var(--target)" stroke-width="1.3" stroke-dasharray="5 4"/>
        <text x="${P.l + 4}" y="${ty - 6}" font-size="10" fill="var(--text3)" font-weight="600" stroke="var(--card)" stroke-width="3" paint-order="stroke">Monthly target ${short(k.target, k.format)}</text>`;
  }
  let d = "", pen = false, first = null, lastX = null;
  v.forEach((q, j) => { if (q == null) { pen = false; return; } const c = X(j).toFixed(1) + "," + Y(q).toFixed(1);
    d += (pen ? "L" : "M") + c; pen = true; if (first == null) first = j; lastX = j; });
  if (first != null && lastX > first && !v.slice(first, lastX + 1).includes(null)) {
    g += `<path d="${d}L${X(lastX).toFixed(1)},${H - P.b}L${X(first).toFixed(1)},${H - P.b}Z" fill="url(#${gid})" stroke="none"/>`;
  }
  g += `<path d="${d}" fill="none" stroke="var(--series)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  v.forEach((q, j) => { // dots for isolated months, so single points are visible
    if (q != null && v[j - 1] == null && v[j + 1] == null) g += `<circle cx="${X(j)}" cy="${Y(q)}" r="3" fill="var(--series)"/>`; });
  const last = v[n - 1];
  if (last != null) {
    const st = monthState(k, end);
    g += `<circle cx="${X(n - 1)}" cy="${Y(last)}" r="5" fill="var(--${isScored(st) ? st : "series"})" stroke="var(--card)" stroke-width="2"/>`;
  }
  g += `<g class="hv" style="display:none"><line y1="${P.t}" y2="${H - P.b}" stroke="var(--text3)" stroke-dasharray="2 3"/>
      <circle r="5" fill="var(--card)" stroke="var(--series)" stroke-width="2"/></g>
      <rect x="${P.l - 10}" y="0" width="${W - P.l - P.r + 20}" height="${H}" fill="transparent" style="cursor:crosshair"/></svg>`;
  el.innerHTML = g;
  const svg = el.querySelector("svg"), hv = svg.querySelector(".hv"), ln = hv.querySelector("line"), dot = hv.querySelector("circle");
  svg.addEventListener("pointermove", e => {
    const rc = svg.getBoundingClientRect(), mx = e.clientX - rc.left;
    const j = n < 2 ? 0 : Math.max(0, Math.min(n - 1, Math.round((mx - P.l) / step)));
    const q = v[j], gi = s + j;
    if (q == null) { hv.style.display = "none"; showTip(`<b>${esc(D.months_full[gi])}</b>no data`, e.clientX, e.clientY); return; }
    hv.style.display = ""; ln.setAttribute("x1", X(j)); ln.setAttribute("x2", X(j)); dot.setAttribute("cx", X(j)); dot.setAttribute("cy", Y(q));
    const st = monthState(k, gi), pv = mval(k, gi - 1);
    showTip(`<b>${esc(D.months_full[gi])}</b>${esc(fmt(q, k.format))}
      <div class="m">${k.target ? `Monthly target ${esc(fmt(k.target, k.format))} · ${esc(STATE_LABELS[st])}` : esc(STATE_LABELS[st])}</div>
      <div class="m">${chipP(k, pct(q, pv))} vs previous month</div>`, e.clientX, e.clientY);
  });
  svg.addEventListener("pointerleave", () => { hideTip(); hv.style.display = "none"; });
}
function drawCharts() { document.querySelectorAll(".lc").forEach(drawLine); }

// ---------- feedback helpers ----------
const deptFb = d => (FB.sections || {})[d.name] || {};
const ulist = a => (a && a.length) ? a.map(x => `<li>${esc(x)}</li>`).join("") : `<li class="muted">Nothing to add.</li>`;
function probNotice() { // reports or KPIs that failed in this run (set by `koc_review run`)
  const ps = D.problems || [];
  if (!ps.length) return "";
  return `<div class="notice bad"><b>${ps.length} problem${ps.length === 1 ? "" : "s"} in this run</b>: the numbers below leave these out.<ul>${ps.map(p => `<li>${esc(p)}</li>`).join("")}</ul></div>`;
}
function fbNotice() {
  if (isDefaultSel() || !FB.period) return probNotice();
  return probNotice() + `<div class="notice">Numbers, statuses and scores follow your selection: <b>${esc(periodLabel(S.from, S.to))}</b> ${esc(cmpText())}.
    The written feedback, priorities and action plan describe <b>${esc(FB.period)}</b> vs the previous period.</div>`;
}
function computedSummary(rows, c, sc) {
  const p = periodLabel(S.from, S.to);
  if (sc.score == null) return `${p}: ${rows.length} KPIs shown, none scored yet (a KPI needs a target, data, and no to-confirm flag). Changes are ${cmpText()}.`;
  return `${p}: health ${sc.score}/100 (${scoreText(sc)}). ${c.good} on track, ${c.watch} watch, ${c.bad} off track; ${c.other} shown but not scored.`;
}

// ---------- "How the score works" ----------
function howScore(scope) {
  const scored = scope.rows.filter(x => isScored(x.st));
  const notScored = {};
  scope.rows.filter(x => !isScored(x.st)).forEach(x => { notScored[x.st] = (notScored[x.st] || 0) + 1; });
  const ns = Object.entries(notScored).map(([st, n]) => `${n} ${STATE_LABELS[st].toLowerCase()}`).join(" · ");
  const working = scope.score.score == null
    ? `<p class="hw-res">Nothing is scored for ${esc(periodLabel(S.from, S.to))}: no KPI here has both a target and data without a to-confirm flag.</p>`
    : `<p class="hw-res">${esc(scope.label)}: <b>${esc(scoreText(scope.score))}</b>/100</p>`;
  const parts = scope.parts ? `<table class="hw-t">${scope.parts.map(([n, s]) => `<tr><td>${esc(n)}</td><td class="num">${s.score == null ? '<span class="muted">not scored</span>' : esc(scoreText(s))}</td></tr>`).join("")}</table>`
    : scored.length ? `<table class="hw-t">${scored.map(x => `<tr><td>${esc(x.k.name)}</td><td>${pill(x.st)}</td><td class="num">${POINTS[x.st]} pt</td></tr>`).join("")}</table>` : "";
  return `<details class="card hw mt" ${scope.open ? "open" : ""}><summary class="ct">ⓘ How the score works <small>${scope.score.score == null ? "nothing scored yet" : esc(scoreText(scope.score))}</small></summary>
    <div class="hw-b">
      <ul>
        <li>Each scored KPI earns points: <b>On track 1</b> · <b>Watch ½</b> · <b>Off track 0</b>.</li>
        <li><b>On track</b> = target met. <b>Watch</b> = short of target by no more than the KPI's margin (usually 10%; shown on each card as "Watch within …%"). <b>Off track</b> = further off.</li>
        <li>Score = points ÷ scored KPIs × 100, e.g. 4.5 of 6 = 75. ≥ 75 healthy, ≥ 50 needs attention, below at risk.</li>
        <li><b>Low confidence</b>: a department score that rests on fewer than 3 scored KPIs is shown in grey with "based on N KPIs" (one KPI can swing it from 0 to 100). It still counts toward the overall score.</li>
        <li>For a period of several months, monthly values combine per KPI: counts and amounts add up, rates are recomputed from their totals, averages are averaged, balances take the last month. Months without data are skipped, never counted as 0. Monthly targets of summed KPIs are multiplied by the months that have data.</li>
        <li>Shown but <b>never scored</b>: to confirm, info only, neutral, no source, error in source, no target, no data.</li>
        <li><b>Not settled yet</b>: some statuses (e.g. Amazon delivered) are as of today, so the latest month is understated while orders are still in transit. Those KPIs are scored only once the month is old enough.</li>
        <li><b>Baseline targets</b> = last 3 months' average until department heads agree real targets. They are marked <span class="tbadge">baseline</span>; agreed ones <span class="tbadge agreed">agreed</span>.</li>
      </ul>
      ${working}${parts}
      ${ns ? `<p class="muted hw-ns">Not scored here: ${esc(ns)}.</p>` : ""}
    </div></details>`;
}

// ---------- views ----------
function viewOverview() {
  const rows = filtered(true), c = countSt(rows.map(x => x.st));
  const sc = selScore(), base = selBase();
  const bc = countSt(rows.map(x => x.r.base_state).filter(x => x != null));
  const dch = (base == null || base.score == null || sc.score == null) ? (S.cmp === "target" ? "" : `No score to compare ${cmpText()}`)
    : (sc.score === base.score ? `No change ${cmpText()}` : `${sc.score > base.score ? "▲" : "▼"} ${Math.abs(sc.score - base.score)} pts ${cmpText()}`);
  const summary = isDefaultSel() && FB.overall_summary ? FB.overall_summary : computedSummary(rows, c, sc);

  const statCard = (key, label) => {
    const diff = c[key] - bc[key], showDiff = S.cmp !== "target" && rows.some(x => x.r.base_state != null);
    return `<div class="card stat ${S.status === key ? "on" : ""}" data-status="${key}">
      <div class="lab"><span class="dot ${key === "other" ? "none" : key}"></span>${label}</div>
      <div class="n">${c[key]}</div>
      <div class="sub">${!showDiff ? (key === "other" ? "shown, not scored" : "&nbsp;") : diff === 0 ? "Same as comparison" : (diff > 0 ? "+" : "") + diff + " " + esc(cmpShort())}</div></div>`;
  };

  const depts = D.depts.map((d, di) => ({ d, di, a: R.depts[di] })).filter(x => S.depts.has(x.d.name))
    .sort((a, b) => (a.a.score.score ?? 999) - (b.a.score.score ?? 999));
  const dcards = depts.map(x => {
    const st = x.a.kpis.map(r => r.state), cc = countSt(st);
    const worst = x.a.kpis.map((r, ki) => ({ k: x.d.kpis[ki], r })).filter(o => o.r.state === "bad" || o.r.state === "watch")
      .sort((a, b) => sev(a.r.state) - sev(b.r.state) || ((a.r.value - a.r.target) / Math.abs(a.r.target || 1)) - ((b.r.value - b.r.target) / Math.abs(b.r.target || 1)))[0];
    const seg = ["good", "watch", "bad", "other"].map(s => cc[s] ? `<span class="${s === "other" ? "none" : s}" style="flex:${cc[s]}"></span>` : "").join("");
    const s = x.a.score;
    return `<div class="card dc" data-go="d${x.di}" tabindex="0">
      <div class="top"><div><div class="nm">${esc(x.d.name)}</div><div class="rep">${x.d.kpis.length} KPIs · ${esc(hlabel(s.score))}${lcTag(s)}</div></div>
        <div class="sc" style="color:var(--${dhcls(s) === "none" ? "text3" : dhcls(s)})">${s.score ?? "—"}<small>/100</small>${s.score != null ? `<div class="based">${esc(basedOn(s))}</div>` : ""}</div></div>
      <div class="trust">${esc(trustText(x.a.trust))}</div>
      <div class="stack">${seg}</div>
      <div class="cnts"><b style="color:var(--good)">${cc.good}</b> on track · <b style="color:var(--watch)">${cc.watch}</b> watch · <b style="color:var(--bad)">${cc.bad}</b> off track · <b>${cc.other}</b> not scored ${momCounts(x.a.momentum)}</div>
      <div class="worst">${s.score == null ? `<span class="muted">${esc(scoreText(s))}</span>` : worst ? `<span class="dot ${worst.r.state}"></span>${esc(worst.k.name)} <span class="muted">· ${esc(scoreText(s))}</span>` : `<span class="dot good"></span>All scored KPIs on target · ${esc(scoreText(s))}`}</div>
    </div>`;
  }).join("");

  // same rule as the backend feedback: to-confirm, info-only, unavailable and error KPIs are never judged
  const mv = filtered(true).filter(x => x.r.better != null && S.cmp !== "target" && judgeable(x.k, x.st)).sort((a, b) => b.r.better - a.r.better);
  const mrow = x => `<div class="mv" data-go="d${x.di}"><div><div>${esc(x.k.name)}</div><div class="d">${esc(x.d.name)}</div></div>${chip(x.k, x.r)}</div>`;
  const up = mv.filter(x => x.r.better > 0), down = mv.filter(x => x.r.better < 0).reverse();
  const plan = (FB.action_plan || []).filter(a => !a.department || S.depts.has(a.department));
  const avail = D.data_range && D.data_range.first != null ? `Data available: ${D.months_full[D.data_range.first]} – ${D.months_full[D.data_range.last]}` : "No data yet";

  return fbNotice() + `
  <div class="hero">
    <div>${pilotTag()}<div class="eb">Monthly performance review · ${D.depts.length} Power BI reports · ${esc(cmpText())}</div>
      <h1>${esc(periodLabel(S.from, S.to))}</h1><p>${esc(summary)}</p><div class="avail">${esc(avail)}</div></div>
    <div class="hscore">${gauge(sc.score, 132)}<div class="hl"><b>${hlabel(sc.score)}</b>${sc.score == null ? "No KPI scored yet" : esc(scoreText(sc))}<br>${c.good} on track · ${c.watch} watch · ${c.bad} off track${dch ? `<br><span class="ch">${esc(dch)}</span>` : ""}${selTrust() ? `<br><span class="trust">${esc(trustText(selTrust()))}</span>` : ""}</div></div>
  </div>
  <div class="grid g4 mt">${statCard("good", "On track")}${statCard("watch", "Watch")}${statCard("bad", "Off track")}${statCard("other", "Not scored")}</div>
  ${howScore({ rows, score: sc, label: "Overall", open: false, parts: depts.map(x => [x.d.name, x.a.score]) })}
  <div class="grid g21 mt">
    <div class="card"><h3 class="ct">🎯 Top priorities <small>${esc(FB.period || "")}</small></h3>${prioHtml()}</div>
    <div class="card"><h3 class="ct">🔗 Cross-department insights <small>${esc(FB.period || "")}</small></h3><ul class="ins">${(FB.cross_department_insights || []).map(x => `<li>${esc(x)}</li>`).join("") || '<li class="muted">None this period.</li>'}</ul></div>
  </div>
  <h3 class="ct" style="margin:28px 0 12px">Department health <small>weakest first · click a card for details</small></h3>
  <div class="grid g3">${dcards || '<div class="empty">No departments selected.</div>'}</div>
  <div class="grid g21 mt">
    <div class="card"><h3 class="ct">Biggest movers <small>${esc(cmpText())}</small></h3>
      ${S.cmp === "target" ? '<div class="muted">Pick a period comparison to see movers.</div>' : `<div class="grid g2"><div><div class="mvh" style="color:var(--good)">Improved (${up.length})</div>${up.map(mrow).join("") || '<div class="muted">None with data to compare.</div>'}</div>
      <div><div class="mvh" style="color:var(--bad)">Declined (${down.length})</div>${down.map(mrow).join("") || '<div class="muted">None with data to compare.</div>'}</div></div>`}</div>
    <div class="card"><h3 class="ct">Action plan <small>${plan.length} item${plan.length === 1 ? "" : "s"} · ${esc(FB.period || "")}</small><a class="link r" data-go="report">Full report →</a></h3>
      <table class="ap"><tbody>${plan.map(a => `<tr><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.action)}<div class="muted" style="font-size:12px;margin-top:2px">${esc(a.department)} · ${esc(a.owner)}</div></td></tr>`).join("") || '<tr><td class="muted">No actions.</td></tr>'}</tbody></table></div>
  </div>
  <div class="card mt"><h3 class="ct">All KPIs <small>${esc(cmpText())} · click a row to open the department</small><a class="link r" data-go="table">Open full table →</a></h3>${kpiTable(10)}</div>`;
}

function kpiTable(limit, onlyDept) {
  let rows = filtered(false, onlyDept);
  const key = S.sort.key, dir = S.sort.dir;
  const sorters = {
    dept: x => x.d.name.toLowerCase(), page: x => (x.k.page || "").toLowerCase(), kpi: x => x.k.name.toLowerCase(),
    val: x => x.r.value ?? -Infinity, delta: x => x.r.better ?? -Infinity,
    sev: x => sev(x.st) * 1000 + (x.r.better ?? 0), st: x => sev(x.st), pts: x => x.r.points ?? -1,
  };
  const f = sorters[key] || sorters.sev;
  rows.sort((a, b) => { const x = f(a), y = f(b); return (x < y ? -1 : x > y ? 1 : 0) * dir; });
  const total = rows.length; if (limit) rows = rows.slice(0, limit);
  const th = (k, l, c) => `<th data-sort="${k}" class="${c || ""} ${key === k ? (dir > 0 ? "asc" : "desc") : ""}">${l}</th>`;
  if (!total) return '<div class="empty">No KPIs match the filters.</div>';
  const cmpHead = S.cmp === "target" ? "Target" : "Compared to";
  return `<div class="tw"><table class="kt"><thead><tr>${onlyDept == null ? th("dept", "Department") : ""}${th("page", "Page")}${th("kpi", "KPI")}${th("val", "Value", "num")}<th class="num">Target</th><th class="num">${cmpHead}</th>${th("delta", "Change", "num")}<th>Trend</th>${th("st", "Status")}${th("pts", "Points", "num")}</tr></thead><tbody>` +
    rows.map(x => `<tr data-go="d${x.di}" title="${esc((x.k.src || {}).detail || "")}">${onlyDept == null ? `<td class="muted">${esc(x.d.name)}</td>` : ""}<td class="muted">${esc(x.k.page)}</td><td>${keyb(x.k)}<b style="font-weight:600">${esc(x.k.name)}</b> ${vbadge(x.k)} ${pbadge(x.d)}</td>
      <td class="num">${fmtv(x.r.value, x.k.format)}${x.r.momentum ? "<br>" + momTag(x.r) : ""}</td><td class="num muted">${esc(fmt(x.r.target, x.k.format))}${x.r.target != null ? tbadge(x.k) : ""}</td>
      <td class="num muted">${S.cmp === "target" ? esc(fmt(x.r.base, x.k.format)) : fmtv(x.r.base, x.k.format)}</td>
      <td class="num">${chip(x.k, x.r)}</td><td>${spark(x.k, S.to, 6)}</td><td>${pill(x.st)}</td><td class="num muted">${x.r.points == null ? "—" : x.r.points}</td></tr>`).join("") +
    `</tbody></table></div>` + (limit && total > limit ? `<div class="muted" style="font-size:12.5px;margin-top:10px">Showing ${limit} of ${total} · <a class="link" data-go="table">see all</a></div>` : "");
}

function viewTable() { return fbNotice() + `<div class="card">${kpiTable(0)}</div>`; }

function bdPeriod(b, a, z) { // combine breakdown rows over months a..z, per key
  const m = new Map();
  for (const [i, key, v] of b.rows) {
    if (i < a || i > z || v == null) continue;
    if (!m.has(key)) m.set(key, []);
    m.get(key).push([i, v]);
  }
  return [...m].map(([key, xs]) => {
    xs.sort((p, q) => p[0] - q[0]);
    const vs = xs.map(x => x[1]);
    const v = b.combine === "average" ? vs.reduce((s, x) => s + x, 0) / vs.length
      : b.combine === "last" ? vs[vs.length - 1] : vs.reduce((s, x) => s + x, 0);
    return [key, v];
  }).sort((p, q) => q[1] - p[1]);
}

function kpiCard(d, di, k, ki, r) {
  const pts = r.state in POINTS ? `<span class="pts">${POINTS[r.state]} pt</span>` : `<span class="pts no">not scored</span>`;
  return `<div class="card kc ${r.state === "to_confirm" ? "is-conf" : ""}">
    <div class="kh"><span class="kn">${keyb(k)}${esc(k.name)} ${vbadge(k)}</span><span class="kpills">${pbadge(d)}${pill(r.state)}</span></div>
    <div class="kv">${fmtv(r.value, k.format)} ${momTag(r)}</div>
    <div class="kt2">${r.target != null ? `Target ${esc(fmt(r.target, k.format))}${k.combine === "sum" && r.n > 1 ? ` (${esc(fmt(k.target, k.format))} × ${r.have} months)` : ""}${tbadge(k)}${k.dir !== "neutral" ? ` · Watch within ${esc(+(k.warn ?? 10))}%` : ""}` : "No target set"} · ${k.dir === "neutral" ? "neutral" : k.dir === "higher" ? "higher is better" : "lower is better"}${haveText(r)}${k.snapshot ? " · current snapshot (all dates)" : ""}</div>
    <div class="chips">${chip(k, r, esc(cmpShort()))}${pts}</div>
    ${!isScored(r.state) ? `<div class="why">${esc(whyNot(k, r))}</div>` : ""}
    ${k.note && r.state !== "no_source" ? `<div class="why">${esc(k.note)}</div>` : ""}
    <div class="lc" data-d="${di}" data-k="${ki}"></div>
    ${srcLine(d, k)}</div>`;
}

function viewDept(di) {
  const d = D.depts[di], a = R.depts[di], f = deptFb(d), q = S.q.trim().toLowerCase();
  const items = d.kpis.map((k, ki) => ({ k, ki, r: a.kpis[ki] }))
    .filter(o => statusMatch(o.r.state) && (!q || o.k.name.toLowerCase().includes(q)));
  const keyItems = items.filter(o => o.k.priority);   // key KPIs first, then the rest page by page
  const byPage = d.pages.map(p => ({ p, ks: items.filter(o => o.k.page === p.name && !o.k.priority), bs: (d.breakdowns || []).filter(b => b.page === p.name) }));
  const cc = countSt(a.kpis.map(r => r.state));
  const bdHtml = b => {
    if (b.error) return `<div class="card"><h3 class="ct">${esc(b.name)}</h3><div class="why">Error: ${esc(b.error)}</div>${srcLine(d, { page: b.page, src: b.src })}</div>`;
    const all = bdPeriod(b, S.from, S.to), top = all.slice(0, b.top), low = all.length > b.top ? all.slice(-Math.min(b.top, all.length - b.top)).reverse() : [];
    const mx = Math.max(1e-9, ...all.map(t => Math.abs(t[1])));
    const rows = (arr, lw) => arr.map(([n, v]) => `<div class="br ${lw ? "low" : ""}" title="${esc(n)}: ${esc(fmt(v, b.format))}"><span class="bn">${esc(n)}</span><div class="tr"><div class="fl" style="width:${Math.max(1, Math.abs(v) / mx * 100).toFixed(1)}%"></div></div><span class="bv">${short(v, b.format)}</span></div>`).join("");
    return `<div class="card"><h3 class="ct">${esc(b.name)} <small>top ${top.length} of ${all.length} · ${esc(periodLabel(S.from, S.to, true))}</small></h3>
      ${all.length ? rows(top, false) : '<div class="nd">no data in this period</div>'}
      ${low.length ? `<div class="mvh" style="margin-top:10px">Lowest ${low.length}</div>${rows(low, true)}` : ""}
      ${srcLine(d, { page: b.page, src: b.src })}</div>`;
  };
  const keyHtml = keyItems.length ? `<div class="pgh"><h3>Key KPIs</h3><span class="muted">chosen by the department · listed first, scored like the others</span></div>
      <div class="grid g3">${keyItems.map(o => kpiCard(d, di, o.k, o.ki, o.r)).join("")}</div>` : "";
  const pagesHtml = keyHtml + byPage.map(({ p, ks, bs }) => {
    if (!ks.length && !bs.length) {
      if (q || S.status !== "all") return "";
      return `<div class="pgh"><h3>${esc(p.name)}</h3><span class="muted">${esc(p.note || "No KPI from this page")}${p.confirm ? " · to confirm" : ""}</span></div>`;
    }
    return `<div class="pgh"><h3>${esc(p.name)}</h3><span class="muted">page in ${esc(d.report)}</span></div>
      ${ks.length ? `<div class="grid g3">${ks.map(o => kpiCard(d, di, o.k, o.ki, o.r)).join("")}</div>` : ""}
      ${bs.length ? `<div class="grid g2 mt">${bs.map(bdHtml).join("")}</div>` : ""}`;
  }).join("");
  const acts = (FB.action_plan || []).filter(x => x.department === d.name);
  const prevD = (di - 1 + D.depts.length) % D.depts.length, nextD = (di + 1) % D.depts.length;
  const rows = allRows().filter(x => x.di === di);
  return fbNotice() + `
  <div class="card"><div class="dhead">
    ${gauge(a.score.score, 104, "gsm", lowConf(a.score))}
    <div><h1>${esc(d.name)}${lcTag(a.score)}</h1>
      <div class="meta">Power BI report: ${esc(d.report)}${d.owner ? ` · Owner: ${esc(d.owner)}` : ""} · ${esc(periodLabel(S.from, S.to))} · ${esc(scoreText(a.score))}${a.score.score != null ? ` · ${esc(basedOn(a.score))}` : ""}</div>
      <div class="meta">${cc.good} on track · ${cc.watch} watch · ${cc.bad} off track · ${cc.other} not scored ${momCounts(a.momentum)}</div>
      <div class="meta trust">Trust: ${esc(trustText(a.trust))}</div>
      ${partial(d) ? `<div class="meta">${pbadge(d)} ${esc(partial(d))}${d.note ? ` · ${esc(d.note)}` : ""}</div>` : ""}
      ${f.summary ? `<p>${esc(f.summary)}</p>` : ""}</div>
    <div class="pn"><button data-go="d${prevD}">← ${esc(D.depts[prevD].name)}</button><button data-go="d${nextD}">${esc(D.depts[nextD].name)} →</button></div>
  </div></div>
  ${howScore({ rows, score: a.score, label: d.name, open: false })}
  ${pagesHtml || '<div class="empty">No KPIs match the filters.</div>'}
  <div class="grid g3 mt">
    <div class="card fbc good"><h4>✅ What went well</h4><ul>${ulist(f.went_well)}</ul></div>
    <div class="card fbc bad"><h4>⚠️ Needs attention</h4><ul>${ulist(f.needs_attention)}</ul></div>
    <div class="card fbc rec"><h4>🎯 Recommendations</h4><ul>${ulist(f.recommendations)}</ul></div>
  </div>
  ${acts.length ? `<div class="card mt"><h3 class="ct">Action plan for ${esc(d.name)}</h3><table class="ap"><thead><tr><th>Priority</th><th>Action</th><th>Owner</th></tr></thead><tbody>${acts.map(x => `<tr><td><span class="prio-tag ${esc(x.priority)}">${esc(x.priority)}</span></td><td>${esc(x.action)}</td><td class="muted">${esc(x.owner)}</td></tr>`).join("")}</tbody></table></div>` : ""}
  ${(f.housekeeping || []).length ? `<div class="card mt"><h3 class="ct">🧹 Data housekeeping <small>not scored or not judged until fixed</small></h3>${hkList(f.housekeeping)}</div>` : ""}`;
}

// Priorities: grouped Off track / Watch when the feedback has groups (rules), else the flat list (AI).
function prioHtml() {
  const g = FB.priority_groups;
  if (!g) return `<ol class="prio">${(FB.top_priorities || []).map(x => `<li>${esc(x)}</li>`).join("") || '<li class="muted">None.</li>'}</ol>`;
  if (!g.length) return '<div class="muted">None: every scored KPI is on target.</div>';
  return g.map(x => `<div class="prg ${x.title === "Watch" ? "watch" : "bad"}">${esc(x.title)} <small>${x.items.length}</small></div>
    <ol class="prio ${x.title === "Watch" ? "watch" : ""}">${x.items.map(i => `<li>${esc(i)}</li>`).join("")}</ol>`).join("");
}

// Housekeeping groups [{title, owner, count, items}], in the order the backend gives; empty groups hidden.
function hkList(groups) {
  const gs = (groups || []).filter(g => g && g.count);
  return gs.length ? gs.map(g => `<div class="hkh">${esc(g.title)} <b>${g.count}</b> <small>${esc(g.owner)}</small></div>
    <ul class="hk">${g.items.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`).join("") : '<div class="muted">Nothing to tidy up.</div>';
}

function viewCoverage() {
  const nPages = D.depts.reduce((s, d) => s + d.pages.length, 0);
  const nKpis = D.depts.reduce((s, d) => s + d.kpis.length, 0);
  const nBd = D.depts.reduce((s, d) => s + (d.breakdowns || []).length, 0);
  const scorable = D.depts.reduce((s, d) => s + d.kpis.filter(k => k.scored && !k.confirm && !k.info && !k.unavailable && !k.error && k.dir !== "neutral").length, 0);
  const scoredNow = R.score.count;
  const nVer = D.depts.reduce((s, d) => s + d.kpis.filter(k => k.verified).length, 0);
  const box = (n, l, sub) => `<div class="kb"><div class="v">${n}</div><div class="l">${l}</div>${sub ? `<div class="l muted">${sub}</div>` : ""}</div>`;
  const secs = D.depts.map((d, di) => {
    const a = R.depts[di];
    const rows = d.pages.map(p => {
      const ks = d.kpis.map((k, ki) => ({ k, r: a.kpis[ki] })).filter(o => o.k.page === p.name);
      const bs = (d.breakdowns || []).filter(b => b.page === p.name);
      if (!ks.length && !bs.length)
        return `<tr><td><b>${esc(p.name)}</b></td><td colspan="4" class="muted">${esc(p.note || "No KPI from this page")}${p.confirm ? ` ${pill("to_confirm")}` : ""}</td></tr>`;
      const items = ks.map(o => `<tr><td></td><td>${esc(o.k.name)} ${vbadge(o.k)}</td><td><code>${esc((o.k.src || {}).detail || "—")}</code></td><td>${pill(o.r.state)}</td><td class="muted">${isScored(o.r.state) ? `${POINTS[o.r.state]} pt` : esc(whyNot(o.k, o.r))}</td></tr>`)
        .concat(bs.map(b => `<tr><td></td><td>${esc(b.name)} <span class="muted">(breakdown)</span></td><td><code>${esc(b.src.detail)}</code></td><td>${b.error ? pill("error") : `<span class="pill none"><i></i>Breakdown</span>`}</td><td class="muted">${b.error ? esc(b.error) : "shown, not scored"}</td></tr>`));
      return `<tr class="pg"><td><b>${esc(p.name)}</b></td><td colspan="4" class="muted">${ks.length} KPI${ks.length === 1 ? "" : "s"}${bs.length ? ` · ${bs.length} breakdown${bs.length === 1 ? "" : "s"}` : ""}</td></tr>` + items.join("");
    }).join("");
    return `<div class="card mt"><h3 class="ct">${esc(d.report)} <small>${esc(d.name)} · ${d.pages.length} page${d.pages.length === 1 ? "" : "s"} · ${d.kpis.length} KPIs · ${d.kpis.filter(k => k.verified).length} verified · ${a.score.count} scored</small> ${pbadge(d)}<a class="link r" data-go="d${di}">Open →</a></h3>
      <div class="tw"><table class="kt cov"><thead><tr><th>Page</th><th>KPI / breakdown</th><th>Source</th><th>Status</th><th>Points / reason</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  }).join("");
  return `<div class="card"><h3 class="ct">Report coverage <small>every Power BI report and page, and what the review takes from it · ${esc(periodLabel(S.from, S.to))}</small></h3>
    <div class="kpis3 cov4">${box(D.depts.length, "reports")}${box(nPages, "pages")}${box(nKpis, "KPIs", `${nVer} verified · ${nBd} breakdowns`)}${box(scoredNow, "scored", `of ${scorable} scorable (target + data needed)`)}</div></div>${secs}`;
}

const pilotTag = () => D.pilot ? '<span class="pilot">Pilot – numbers being verified</span>' : "";

function viewReport() {
  const rows = allRows(), c = countSt(rows.map(x => x.st)), sc = R.score, base = R.base_score;
  const summary = isDefaultSel() && FB.overall_summary ? FB.overall_summary : computedSummary(rows, c, sc);
  const sct = D.depts.map((d, di) => { const s = R.depts[di].score, cc = countSt(R.depts[di].kpis.map(r => r.state));
    return `<tr><td><b style="font-weight:600">${esc(d.name)}</b></td>
    <td><span class="pill ${dhcls(s)}"><i></i>${s.score ?? "—"} · ${hlabel(s.score)}</span>${lcTag(s)}</td><td class="muted">${esc(scoreText(s))}${s.score != null ? ` · ${esc(basedOn(s))}` : ""}<div style="font-size:11px">${esc(trustText(R.depts[di].trust))}</div></td>
    <td class="num">${cc.good}</td><td class="num">${cc.watch}</td><td class="num">${cc.bad}</td><td class="num">${cc.other}</td>
    <td class="muted" style="white-space:normal">${esc(deptFb(d).summary || "")}</td></tr>`; }).join("");
  const plan = (FB.action_plan || []).map((a, n) => `<tr><td class="muted">${n + 1}</td><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.department)}</td><td style="white-space:normal">${esc(a.action)}</td><td class="muted">${esc(a.owner)}</td></tr>`).join("");
  const secs = D.depts.map((d, di) => {
    const f = deptFb(d), s = R.depts[di].score;
    const order = d.kpis.map((k, ki) => ki).sort((x, y) => (d.kpis[y].priority ? 1 : 0) - (d.kpis[x].priority ? 1 : 0) || x - y);
    const kt = order.map(ki => { const k = d.kpis[ki], r = R.depts[di].kpis[ki];
      return `<tr><td>${keyb(k)}${esc(k.name)} ${vbadge(k)}<div class="muted" style="font-size:11px">${esc(k.page)}</div></td><td class="num">${fmtv(r.value, k.format)}${r.momentum ? "<br>" + momTag(r) : ""}</td><td class="num muted">${esc(fmt(r.target, k.format))}${r.target != null ? tbadge(k) : ""}</td><td class="num">${chip(k, r)}</td><td>${pill(r.state)}</td><td class="num muted">${r.points ?? "—"}</td></tr>`; }).join("");
    return `<div class="rsec"><h3>${esc(d.name)} <span class="pill ${dhcls(s)}"><i></i>${s.score ?? "—"}/100</span>${lcTag(s)} <small class="muted">${esc(scoreText(s))}${s.score != null ? ` · ${esc(basedOn(s))}` : ""}</small> ${pbadge(d)}</h3>
      ${f.summary ? `<div class="rs">${esc(f.summary)}</div>` : ""}
      <table class="rt"><thead><tr><th>KPI</th><th class="num">Value</th><th class="num">Target</th><th class="num">${esc(cmpShort())}</th><th>Status</th><th class="num">Points</th></tr></thead><tbody>${kt}</tbody></table>
      <div class="rcols"><div><h4 class="good">What went well</h4><ul>${ulist(f.went_well)}</ul></div>
        <div><h4 class="bad">Needs attention</h4><ul>${ulist(f.needs_attention)}</ul></div>
        <div><h4 class="rec">Recommendations</h4><ul>${ulist(f.recommendations)}</ul></div></div></div>`;
  }).join("");
  const bch = base == null || base.score == null || sc.score == null ? "" : sc.score === base.score ? "unchanged" : (sc.score > base.score ? "▲ " : "▼ ") + Math.abs(sc.score - base.score) + " pts";
  return `<article class="paper">
    ${pilotTag()}<div class="eb">King of Cards · Monthly Performance Feedback Report</div>
    <h1>${esc(periodLabel(S.from, S.to))}</h1>
    <div class="meta">Prepared automatically from ${D.depts.length} Power BI reports · ${esc(cmpText())} · Generated ${esc(D.generated)} · Feedback by ${esc(FB.source || "—")}${isDefaultSel() ? "" : ` (written for ${esc(FB.period || "")})`}</div>
    ${probNotice()}
    <h2><span class="no">01</span>Executive summary</h2>
    <p class="lead">${esc(summary)}</p>
    <div class="kpis3">
      <div class="kb"><div class="l">Health score</div><div class="v" style="color:var(--${hcls(sc.score)})">${sc.score ?? "—"}<span class="muted" style="font-size:13px;font-weight:500">/100</span></div><div class="l">${esc(scoreText(sc))}${bch ? ` · ${bch} ${esc(cmpShort())}` : ""}</div></div>
      <div class="kb"><div class="l">On track</div><div class="v" style="color:var(--good)">${c.good}</div><div class="l">of ${c.good + c.watch + c.bad} scored</div></div>
      <div class="kb"><div class="l">Watch</div><div class="v" style="color:var(--watch)">${c.watch}</div><div class="l">close to target</div></div>
      <div class="kb"><div class="l">Off track</div><div class="v" style="color:var(--bad)">${c.bad}</div><div class="l">need action · ${c.other} not scored</div></div>
    </div>
    <h2><span class="no">02</span>Top priorities</h2>
    ${prioHtml()}
    <h2><span class="no">03</span>Department scorecard</h2>
    <table class="rt"><thead><tr><th>Department</th><th>Health</th><th>Working</th><th class="num">On track</th><th class="num">Watch</th><th class="num">Off track</th><th class="num">Not scored</th><th>Verdict</th></tr></thead><tbody>${sct}</tbody></table>
    <h2><span class="no">04</span>Cross-department insights</h2>
    <ul class="ins">${(FB.cross_department_insights || []).map(x => `<li>${esc(x)}</li>`).join("") || '<li class="muted">None.</li>'}</ul>
    <h2><span class="no">05</span>Action plan</h2>
    <table class="rt"><thead><tr><th>#</th><th>Priority</th><th>Department</th><th>Action</th><th>Owner</th></tr></thead><tbody>${plan || '<tr><td colspan="5" class="muted">No actions this period.</td></tr>'}</tbody></table>
    <h2><span class="no">06</span>Department feedback</h2>
    ${secs}
    <h2><span class="no">07</span>Data housekeeping <small class="muted">not scored or not judged until fixed</small></h2>
    ${hkList(FB.housekeeping)}
    <div class="rfoot">All figures come straight from Power BI; missing months are shown as "no data", never 0.
      Points: on track 1 (target met) · watch ½ (within the KPI's margin) · off track 0. Health = points ÷ scored KPIs × 100.
      A department score based on fewer than 3 KPIs is marked Low confidence (shown grey, still counted in the overall score).
      KPIs to confirm, info only, neutral, without a source, target or data are shown but not scored.
      Baseline targets = last 3 months' average until department heads agree real targets.</div>
  </article>`;
}

// ---------- chrome: sidebar, toolbar ----------
function renderNav() {
  $("#nav1").innerHTML = [["overview", "◎", "Overview"], ["report", "▤", "Feedback report"], ["table", "☰", "All KPIs"], ["coverage", "▦", "Report coverage"]]
    .map(([v, ic, l]) => `<a data-go="${v}" class="${S.view === v ? "on" : ""}"><span class="ic">${ic}</span>${l}</a>`).join("");
  $("#nav2").innerHTML = D.depts.map((d, di) => { const sc = R.depts[di].score, s = sc.score;
    const t = (s == null ? "Not scored" : `${s}/100 · ${basedOn(sc)}${lowConf(sc) ? " · Low confidence" : ""}`) + "\n" + trustText(R.depts[di].trust);
    return `<a data-go="d${di}" class="${S.view === "d" + di ? "on" : ""}" title="${esc(t)}"><span class="dot ${dhcls(sc)}"></span>${esc(d.name)}<span class="sc${lowConf(sc) ? " lowc" : ""}">${s ?? "—"}${lowConf(sc) ? `<small>low</small>` : ""}</span></a>`; }).join("");
}
function renderPeriod() {
  const opts = sel => D.months.map((m, i) => `<option value="${i}" ${i === sel ? "selected" : ""}>${esc(m)}</option>`).join("");
  $("#pfrom").innerHTML = opts(S.from);
  $("#pto").innerHTML = opts(S.to);
  const last = D.data_range && D.data_range.last != null ? D.data_range.last : NM - 1;
  const picks = quickPicks(last);
  $("#quick").innerHTML = picks.map(([l, a, b]) => `<button data-a="${a}" data-b="${b}" class="${S.from === a && S.to === b ? "on" : ""}">${l}</button>`).join("");
  $("#avail").textContent = D.data_range && D.data_range.first != null
    ? `Data available: ${D.months[D.data_range.first]} – ${D.months[D.data_range.last]}` : "No data yet";
}
function quickPicks(last) {
  const key = D.month_keys[last], y = +key.slice(0, 4), m = +key.slice(5);
  const idx = (yy, mm) => D.month_keys.indexOf(`${yy}-${String(mm).padStart(2, "0")}`);
  const q0 = idx(y, Math.floor((m - 1) / 3) * 3 + 1), y0 = idx(y, 1);
  return [["This month", last, last], ["Last 3 months", Math.max(0, last - 2), last],
    ["Quarter", q0 < 0 ? 0 : q0, last], ["YTD", y0 < 0 ? 0 : y0, last]];
}
function seg(el, opts, cur, onPick) {
  el.innerHTML = opts.map(([v, l]) => `<button data-v="${v}" class="${String(cur) === String(v) ? "on" : ""}">${l}</button>`).join("");
  el.onclick = e => { const b = e.target.closest("button"); if (b) onPick(b.dataset.v); };
}
function renderBar() {
  const v = S.view, isD = v[0] === "d" && v !== "d", isRep = v === "report", isCov = v === "coverage";
  const p = `<small>${esc(periodLabel(S.from, S.to))} · ${esc(cmpText())}</small>`;
  $("#vtitle").innerHTML = isRep ? `Feedback report ${p}` : isCov ? `Report coverage ${p}`
    : isD ? `${esc(D.depts[+v.slice(1)].name)} ${p}` : v === "table" ? `All KPIs ${p}` : `Overview ${p}`;
  $("#f-dept").style.display = (isRep || isD || isCov) ? "none" : "";
  $("#f-status").style.display = (isRep || isCov) ? "none" : "";
  $("#q").style.display = (isRep || isCov) ? "none" : "";
  $("#f-range").style.display = isD ? "" : "none";
  $("#cmp").value = S.cmp;
  const cr = customRange();
  $("#cmp-custom").style.display = S.cmp === "custom" ? "" : "none";
  if (cr) {
    const opts = sel => D.months_full.map((m, i) => `<option value="${i}" ${i === sel ? "selected" : ""}>${esc(D.months[i])}</option>`).join("");
    $("#cfrom").innerHTML = opts(cr[0]); $("#cto").innerHTML = opts(cr[1]);
  }
  const base = allRows().filter(x => isD ? x.di === +v.slice(1) : S.depts.has(x.d.name));
  const c = countSt(base.map(x => x.st));
  seg($("#seg-status"), [["all", `All <span class="n">${base.length}</span>`], ["bad", `<span class="dot bad"></span>Off <span class="n">${c.bad}</span>`],
    ["watch", `<span class="dot watch"></span>Watch <span class="n">${c.watch}</span>`], ["good", `<span class="dot good"></span>On <span class="n">${c.good}</span>`],
    ["other", `<span class="dot none"></span>Not scored <span class="n">${c.other}</span>`]],
    S.status, x => { S.status = x; render(); });
  seg($("#seg-range"), [[6, "6M"], [12, "12M"], ["all", "All"]], S.range, x => { S.range = x === "all" ? "all" : +x; render(); });
  const n = S.depts.size;
  $("#ddb").innerHTML = `Departments: <b>${n === D.depts.length ? "All" : n}</b> ▾`;
  $("#ddp").innerHTML = `<div class="acts"><button data-all="1">Select all</button><button data-all="0">Clear</button></div>` +
    D.depts.map(d => `<label><input type="checkbox" value="${esc(d.name)}" ${S.depts.has(d.name) ? "checked" : ""}>${esc(d.name)}</label>`).join("");
}
function render() {
  analyze();
  renderPeriod(); renderNav(); renderBar();
  const v = S.view, el = $("#view");
  el.innerHTML = v === "report" ? viewReport() : v === "table" ? viewTable() : v === "coverage" ? viewCoverage()
    : v[0] === "d" ? viewDept(+v.slice(1)) : viewOverview();
  drawCharts();
}
function go(v) { S.view = v; window.scrollTo(0, 0); render(); }
function setPeriod(a, b) {
  a = +a; b = +b; if (a > b) [a, b] = [b, a];
  S.from = a; S.to = b; S.cfrom = null; S.cto = null; render();
}

// ---------- events ----------
document.addEventListener("click", e => {
  const g = e.target.closest("[data-go]"); if (g) { e.preventDefault(); go(g.dataset.go); return; }
  const qp = e.target.closest("#quick button"); if (qp) { setPeriod(qp.dataset.a, qp.dataset.b); return; }
  const sc = e.target.closest(".stat[data-status]"); if (sc) { S.status = S.status === sc.dataset.status ? "all" : sc.dataset.status; render(); return; }
  const th = e.target.closest("th[data-sort]"); if (th) { const k = th.dataset.sort; S.sort = { key: k, dir: S.sort.key === k ? -S.sort.dir : 1 }; render(); return; }
  const dd = $("#dd");
  if (e.target.closest("#ddb")) { dd.classList.toggle("open"); return; }
  const all = e.target.closest("[data-all]");
  if (all) { S.depts = all.dataset.all === "1" ? new Set(D.depts.map(d => d.name)) : new Set(); render(); dd.classList.add("open"); return; }
  if (!e.target.closest("#ddp")) dd.classList.remove("open");
});
document.addEventListener("keydown", e => { if (e.key === "Enter") { const g = e.target.closest && e.target.closest("[data-go]"); if (g) go(g.dataset.go); } });
$("#ddp").addEventListener("change", e => { const cb = e.target; if (cb.type !== "checkbox") return;
  cb.checked ? S.depts.add(cb.value) : S.depts.delete(cb.value); render(); $("#dd").classList.add("open"); });
let qt; $("#q").addEventListener("input", e => { clearTimeout(qt); qt = setTimeout(() => { S.q = e.target.value; render(); }, 150); });
$("#pfrom").addEventListener("change", e => setPeriod(e.target.value, Math.max(+e.target.value, S.to)));
$("#pto").addEventListener("change", e => setPeriod(Math.min(S.from, +e.target.value), e.target.value));
$("#cmp").addEventListener("change", e => { S.cmp = e.target.value; S.cfrom = null; S.cto = null; render(); });
$("#cfrom").addEventListener("change", e => { S.cfrom = +e.target.value; render(); });
$("#cto").addEventListener("change", e => { S.cto = +e.target.value; render(); });

// theme
const root = document.documentElement;
function setTheme(t) { root.dataset.theme = t; $("#theme span").textContent = t === "dark" ? "☀ Light mode" : "☾ Dark mode"; try { localStorage.setItem("koc-theme", t); } catch (_) { } }
try { const saved = localStorage.getItem("koc-theme"); if (saved) setTheme(saved); else if (matchMedia("(prefers-color-scheme: dark)").matches) setTheme("dark"); } catch (_) { }
$("#theme").addEventListener("click", () => { setTheme(root.dataset.theme === "dark" ? "light" : "dark"); drawCharts(); });

// PDF: switch to the report, light theme, print
let themeBefore = null;
window.addEventListener("beforeprint", () => { themeBefore = root.dataset.theme; root.dataset.theme = "light"; if (S.view !== "report") { S.view = "report"; render(); } });
window.addEventListener("afterprint", () => { if (themeBefore) root.dataset.theme = themeBefore; });
$("#pdf").addEventListener("click", () => { go("report"); setTimeout(() => window.print(), 150); });

let rt; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(drawCharts, 120); });
render();
