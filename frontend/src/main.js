// KOC Monthly Review dashboard.
// In production the backend replaces the __KOC_DATA__ placeholder in index.html with the data
// object (see backend/src/koc_review/analysis/dashboard.py for its shape). In dev (npm run dev)
// the bundled sample data is used: real structure, random numbers.
// There are no targets: every KPI is compared with its own history (its usual level = the average
// of the 3 months before, its best / lowest month of the last 6, last month). Every number on the
// page follows the From-To period and the Compare choice; the rules live in analysis.js (a port of
// the backend's period.py).
import "./styles.css";
import {
  analyzePeriod, compareRange, periodValue, usualLevel, state as kpiState, summaryText, pct, better,
  STATE_LABELS, TREND_STATES, trustText, addTrust, segmentPeriod, DEFAULT_STEADY, verdict as verdictOf,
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
const CMP_LABEL = { prev: "previous period", ly: "same period last year", custom: "custom range" };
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
const signed = p => p == null ? "" : `${p >= 0 ? "+" : "−"}${Math.abs(p).toFixed(1)}%`;

// ---------- trend words ----------
const JUDGED = ["better", "steady", "worse"];
const isJudged = st => JUDGED.includes(st);
// css class for a state: Better green, Worse red, Steady blue-grey, Up / Down grey
const cls = st => st === "better" ? "good" : st === "worse" ? "bad" : st === "steady" ? "steady"
  : st === "to_confirm" ? "conf" : st === "error" ? "err" : st === "action" ? "action" : "none";
const sev = st => st === "worse" ? 0 : st === "steady" ? 2 : st === "better" ? 3 : st === "action" ? 1 : 4;
const statusKey = st => isJudged(st) ? st : "other";
const mval = (k, i) => periodValue(k, i, i).value;
function monthState(k, i) {
  const pv = periodValue(k, i, i);
  return kpiState(k, pv, usualLevel(k, i, pv).value);
}
// a department's verdict colour: more Worse -> red, more Better -> green, else steady
const vcls = sm => !sm || !sm.judged || sm.few ? "none" : sm.worse > sm.better ? "bad" : sm.better > sm.worse ? "good" : "steady";
const counts = sm => `<span class="cnt3"><b class="good">Better ${sm.better}</b> · <b class="steady">Steady ${sm.steady}</b> · <b class="bad">Worse ${sm.worse}</b></span>`;
const fewTag = sm => sm.few ? ` <span class="lctag" title="Only ${sm.judged} KPI${sm.judged === 1 ? "" : "s"} judged: read with caution">Few KPIs</span>` : "";
const steadyOf = k => k.steady == null ? DEFAULT_STEADY : k.steady;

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
  return `vs ${CMP_LABEL[S.cmp]} (${periodLabel(rng[0], rng[1], true)})`;
}
const cmpShort = () => S.cmp === "prev" ? (S.from === S.to ? "vs last month" : "vs prev. period") : S.cmp === "ly" ? "vs last year" : "vs custom";
const cmpHead = () => { const rng = compareRange(S.cmp, S.from, S.to, customRange()); return rng && rng[0] >= 0 ? periodLabel(rng[0], rng[1], true) : "Previous"; };
const usualWindow = () => S.from - 3 < 0 ? "the months before" : `${D.months[Math.max(0, S.from - 3)]} – ${D.months[S.from - 1]}`;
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
const statusMatch = st => S.status === "all" || statusKey(st) === S.status;
function filtered(ignoreStatus, onlyDept) {
  const q = S.q.trim().toLowerCase();
  return allRows().filter(x => (onlyDept == null ? S.depts.has(x.d.name) : x.di === onlyDept)
    && (ignoreStatus || statusMatch(x.st))
    && (!q || x.k.name.toLowerCase().includes(q) || x.d.name.toLowerCase().includes(q) || (x.k.block || x.k.page || "").toLowerCase().includes(q)));
}
function countT(states) {
  const c = { better: 0, steady: 0, worse: 0, other: 0 };
  states.forEach(s => c[statusKey(s)]++);
  return c;
}
function selSummary() { // Better / Steady / Worse over the selected departments
  const sel = R.depts.filter((_, di) => S.depts.has(D.depts[di].name)).map(x => x.summary);
  const t = { better: 0, steady: 0, worse: 0, up: 0, down: 0, judged: 0 };
  sel.forEach(s => Object.keys(t).forEach(x => { t[x] += s[x]; }));
  return { ...t, few: t.judged > 0 && t.judged < 3, verdict: verdictOf(t.better, t.steady, t.worse) };
}

// ---------- small html pieces ----------
const momTag = r => r && r.momentum ? `<span class="mom ${r.momentum.dir}" title="${esc(r.momentum.dir)} ${r.momentum.months} months in a row">${r.momentum.dir === "improving" ? "▲" : "▼"} ${r.momentum.months} months</span>` : "";
const momCounts = m => m && (m.improving || m.worsening) ? `<span class="momc" title="KPIs improving / worsening 2+ months in a row"><b class="mom improving">▲ ${m.improving}</b> <b class="mom worsening">▼ ${m.worsening}</b></span>` : "";
const selTrust = () => { const t = R.depts.filter((_, di) => S.depts.has(D.depts[di].name)).map(x => x.trust); return t.length ? t.reduce(addTrust) : null; };
const pill = st => `<span class="pill ${cls(st)}"><i></i>${esc(STATE_LABELS[st])}</span>`;
function chip(k, p, label) { // % change; coloured by the KPI's direction (neutral KPIs grey)
  if (p == null) return `<span class="chip flat nd">no data${label ? ` <em>${label}</em>` : ""}</span>`;
  const b = better(k.dir, p), c = b == null ? "flat" : b > 0.05 ? "up" : b < -0.05 ? "down" : "flat";
  return `<span class="chip ${c}">${p >= 0 ? "▲" : "▼"} ${Math.abs(p).toFixed(1)}%${label ? ` <em>${label}</em>` : ""}</span>`;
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
    (last != null ? `<circle cx="${X(v.length - 1).toFixed(1)}" cy="${Y(last).toFixed(1)}" r="3.2" fill="var(--${dotVar(st)})" stroke="var(--card)" stroke-width="1.5"/>` : "") + `</svg>`;
}
const dotVar = st => st === "better" ? "good" : st === "worse" ? "bad" : "series";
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
function whyNot(k, r) { // one line on why a KPI has no trend word
  switch (r.state) {
    case "no_source": return "No Power BI source yet" + (k.note ? `: ${k.note}` : ".");
    case "error": return `Error in source: ${k.error}`;
    case "to_confirm": return k.verified ? "Verified against Power BI; what it should mean is still to agree, so it isn't judged yet." : "To confirm against Power BI before it is judged.";
    case "info": return "Shown for information, not judged.";
    case "action": return "Action item from the Alert report: fix it in the source data. Not a trend.";
    case "not_judged": return "Not judged by config.";
    case "no_data": return "No data in this period.";
    case "not_settled": return `Not settled yet: ${D.months_full[k.settled_to + 1]} is judged once it is ${k.settle} month${k.settle > 1 ? "s" : ""} old (statuses are as of today, so recent months are understated).`;
    case "no_usual": return `Not enough history: fewer than 2 of the 3 months before (${usualWindow()}) have data, so there is no usual level yet.`;
    case "up": case "down": return "Neither higher nor lower is better, so it is shown as Up / Down, never Better / Worse.";
    default: return "";
  }
}
const keyb = k => k.priority ? `<span class="keyb" title="Key KPI for this department (listed first)">Key</span>` : "";
const vbadge = k => k.verified ? `<span class="vbadge" title="Checked against Power BI by hand">✓ Verified</span>` : "";
const tipIcon = t => t ? ` <span class="ti" title="${esc(t)}" aria-label="${esc(t)}">ⓘ</span>` : "";
function partial(d) { // the source's first month is partial: is it inside the selection?
  if (!d.data_starts) return null;
  const i = D.month_keys.indexOf(d.data_starts.slice(0, 7)), day = +d.data_starts.slice(8, 10);
  if (i < 0 || day <= 1 || i < S.from || i > S.to) return null;
  const dt = new Date(d.data_starts + "T00:00:00");
  return `${D.months_full[i]} is a partial month: data starts ${dt.getDate()} ${dt.toLocaleString("en-GB", { month: "short" })} ${dt.getFullYear()}`;
}
const pbadge = d => partial(d) ? `<span class="pbadge" title="${esc(partial(d))}">partial month</span>` : "";
const judgeable = (k, st) => !(k.confirm || k.info || k.unavailable || k.error || k.housekeeping) && !["to_confirm", "info", "no_source", "error", "not_settled", "action"].includes(st);
const haveText = r => r.n > 1 && r.value != null && r.have < r.n ? ` · ${r.have} of ${r.n} months have data` : "";
const usualText = (k, r) => r.usual == null ? `<span class="nd">no usual level</span>` : `${esc(fmt(r.usual, k.format))} <span class="muted">(${esc(signed(r.vs_usual))})</span>`;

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

// ---------- interactive line chart (monthly values; the selected period shaded; usual level dashed) ----------
function drawLine(el) {
  const k = D.depts[+el.dataset.d].kpis[+el.dataset.k];
  const end = S.to, s = Math.max(0, Math.min(S.from, S.range === "all" ? 0 : end - S.range + 1));
  const v = [], lab = [];
  for (let i = s; i <= end; i++) { v.push(mval(k, i)); lab.push(D.months[i]); }
  const W = Math.max(220, el.clientWidth), H = el.clientHeight || 156, P = { l: 46, r: 14, t: 14, b: 24 };
  // the monthly usual level before the period (for a summed KPI the period's is this × months)
  const usual = k.housekeeping ? null : usualLevel(k, S.from, { have: 1 }).value;
  const nums = v.filter(x => x != null); if (usual != null) nums.push(usual);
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
  if (usual != null) {
    const ty = Y(usual);
    g += `<line x1="${P.l}" x2="${W - P.r}" y1="${ty}" y2="${ty}" stroke="var(--usual)" stroke-width="1.3" stroke-dasharray="5 4"/>
        <text x="${P.l + 4}" y="${ty - 6}" font-size="10" fill="var(--text3)" font-weight="600" stroke="var(--card)" stroke-width="3" paint-order="stroke">Usual level ${short(usual, k.format)}</text>`;
  }
  let d = "", pen = false, first = null, lastX = null;
  v.forEach((q, j) => { if (q == null) { pen = false; return; } const c = X(j).toFixed(1) + "," + Y(q).toFixed(1);
    d += (pen ? "L" : "M") + c; pen = true; if (first == null) first = j; lastX = j; });
  if (first != null && lastX > first && !v.slice(first, lastX + 1).includes(null)) {
    g += `<path d="${d}L${X(lastX).toFixed(1)},${H - P.b}L${X(first).toFixed(1)},${H - P.b}Z" fill="url(#${gid})" stroke="none"/>`;
  }
  g += `<path d="${d}" fill="none" stroke="var(--series)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  v.forEach((q, j) => {
    if (q != null && v[j - 1] == null && v[j + 1] == null) g += `<circle cx="${X(j)}" cy="${Y(q)}" r="3" fill="var(--series)"/>`; });
  const last = v[n - 1];
  if (last != null) g += `<circle cx="${X(n - 1)}" cy="${Y(last)}" r="5" fill="var(--${dotVar(monthState(k, end))})" stroke="var(--card)" stroke-width="2"/>`;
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
    const pv = periodValue(k, gi, gi), us = usualLevel(k, gi, pv).value, st = monthState(k, gi);
    showTip(`<b>${esc(D.months_full[gi])}</b>${esc(fmt(q, k.format))}
      <div class="m">${us != null ? `Usual level ${esc(fmt(us, k.format))} · ` : ""}${esc(STATE_LABELS[st])}</div>
      <div class="m">${chip(k, pct(q, mval(k, gi - 1)))} vs previous month</div>`, e.clientX, e.clientY);
  });
  svg.addEventListener("pointerleave", () => { hideTip(); hv.style.display = "none"; });
}
function drawCharts() { document.querySelectorAll(".lc").forEach(drawLine); }

// ---------- feedback helpers ----------
const deptFb = d => (FB.sections || {})[d.name] || {};
const ulist = a => (a && a.length) ? a.map(x => `<li>${esc(x)}</li>`).join("") : `<li class="muted">Nothing to add.</li>`;
function probNotice() {
  const ps = D.problems || [];
  if (!ps.length) return "";
  return `<div class="notice bad"><b>${ps.length} problem${ps.length === 1 ? "" : "s"} in this run</b>: the numbers below leave these out.<ul>${ps.map(p => `<li>${esc(p)}</li>`).join("")}</ul></div>`;
}
function fbNotice() {
  if (isDefaultSel() || !FB.period) return probNotice();
  return probNotice() + `<div class="notice">Numbers and trend words follow your selection: <b>${esc(periodLabel(S.from, S.to))}</b> ${esc(cmpText())}.
    The written feedback, priorities and action plan describe <b>${esc(FB.period)}</b> vs the previous month.</div>`;
}
function computedSummary(rows, sm) {
  const p = periodLabel(S.from, S.to), other = rows.filter(x => !isJudged(x.st)).length;
  if (!sm.judged) return `${p}: ${rows.length} KPIs shown, none judged yet (a KPI needs data and at least 2 of the 3 months before it). Changes are ${cmpText()}.`;
  return `${p}: ${summaryText(sm)} – ${sm.verdict.toLowerCase()}. ${other} KPI${other === 1 ? "" : "s"} shown without a trend word (to confirm, not enough history, action items…).`;
}

// ---------- "How to read this" ----------
function howToRead(open) {
  return `<details class="card hw mt" ${open ? "open" : ""}><summary class="ct">ⓘ How to read this <small>usual level · Better / Steady / Worse · momentum</small></summary>
    <div class="hw-b"><ul>
      <li>There are no targets. Each KPI is compared with <b>its own history</b>.</li>
      <li><b>Usual level</b> = the average of the 3 months before the period (for ${esc(periodLabel(S.from, S.to))}: ${esc(usualWindow())}). Rates are recomputed from their totals. With fewer than 2 of those months there is no usual level yet ("Not enough history").</li>
      <li><span class="pill good"><i></i>Better</span> / <span class="pill bad"><i></i>Worse</span> = clearly above or below the usual level, the good or the bad way. <span class="pill steady"><i></i>Steady</span> = within ±5% of it (±25% for small numbers such as new joiners).</li>
      <li><span class="pill none"><i></i>Up</span> / <span class="pill none"><i></i>Down</span> (grey) = KPIs where neither higher nor lower is better, e.g. ad spend. Never judged.</li>
      <li><span class="mom improving">▲ 3 months</span> / <span class="mom worsening">▼ 2 months</span> = moved the better / worse way that many months in a row (momentum).</li>
      <li>Each card also shows last month (or the comparison you pick) and the best and lowest month of the last 6 months.</li>
      <li>For a period of several months, monthly values combine per KPI: counts and amounts add up, rates are recomputed, averages are averaged, balances take the last month. Months without data are skipped, never counted as 0.</li>
      <li><b>Data housekeeping</b> items (e.g. orders missing in POS) are actions to fix in the source data, not trends.</li>
    </ul></div></details>`;
}

// ---------- views ----------
function viewOverview() {
  const rows = filtered(true), c = countT(rows.map(x => x.st)), sm = selSummary();
  const summary = isDefaultSel() && FB.overall_summary ? FB.overall_summary : computedSummary(rows, sm);
  const statCard = (key, label, sub) => `<div class="card stat ${S.status === key ? "on" : ""}" data-status="${key}">
      <div class="lab"><span class="dot ${cls(key === "other" ? "none" : key)}"></span>${label}</div>
      <div class="n">${c[key]}</div><div class="sub">${sub}</div></div>`;

  const depts = D.depts.map((d, di) => ({ d, di, a: R.depts[di] })).filter(x => S.depts.has(x.d.name))
    .sort((a, b) => (b.a.summary.worse - b.a.summary.better) - (a.a.summary.worse - a.a.summary.better));
  const dcards = depts.map(x => {
    const s = x.a.summary, cc = countT(x.a.kpis.map(r => r.state));
    const worst = x.a.kpis.map((r, ki) => ({ k: x.d.kpis[ki], r })).filter(o => o.r.state === "worse")
      .sort((p, q) => (better(p.k.dir, p.r.vs_usual) ?? 0) - (better(q.k.dir, q.r.vs_usual) ?? 0))[0];
    const seg = ["better", "steady", "worse", "other"].map(t => cc[t] ? `<span class="${cls(t === "other" ? "none" : t)}" style="flex:${cc[t]}"></span>` : "").join("");
    return `<div class="card dc" data-go="d${x.di}" tabindex="0">
      <div class="top"><div><div class="nm">${esc(x.d.name)}</div><div class="rep">${x.d.kpis.length} KPIs${fewTag(s)}</div></div></div>
      <div class="vd ${vcls(s)}">${esc(s.verdict)}</div>
      <div class="stack">${seg}</div>
      <div class="cnts">${counts(s)} · <b>${cc.other}</b> not judged ${momCounts(x.a.momentum)}</div>
      <div class="trust">${esc(trustText(x.a.trust))}</div>
      <div class="worst">${worst ? `<span class="dot bad"></span>Furthest below usual: ${esc(worst.k.name)} <span class="muted">(${esc(signed(worst.r.vs_usual))})</span>` : s.judged ? `<span class="dot good"></span>Nothing worse than usual` : `<span class="muted">Not enough history to judge yet</span>`}</div>
    </div>`;
  }).join("");

  const mv = filtered(true).filter(x => x.r.better != null && judgeable(x.k, x.st)).sort((a, b) => b.r.better - a.r.better);
  const mrow = x => `<div class="mv" data-go="d${x.di}"><div><div>${esc(x.k.name)}</div><div class="d">${esc(x.d.name)}</div></div>${chip(x.k, x.r.delta_pct)}</div>`;
  const up = mv.filter(x => x.r.better > 0), down = mv.filter(x => x.r.better < 0).reverse();
  const plan = (FB.action_plan || []).filter(a => !a.department || S.depts.has(a.department));
  const avail = D.data_range && D.data_range.first != null ? `Data available: ${D.months_full[D.data_range.first]} – ${D.months_full[D.data_range.last]}` : "No data yet";
  const tr = selTrust();

  return fbNotice() + `
  <div class="hero">
    <div>${pilotTag()}<div class="eb">Monthly performance review · ${D.depts.length} Power BI reports · each KPI vs its own usual level</div>
      <h1>${esc(periodLabel(S.from, S.to))}</h1><p>${esc(summary)}</p><div class="avail">${esc(avail)}</div></div>
    <div class="hscore"><div class="hl"><div class="big3"><span class="good">${sm.better}</span><small>Better</small></div><div class="big3"><span class="steady">${sm.steady}</span><small>Steady</small></div><div class="big3"><span class="bad">${sm.worse}</span><small>Worse</small></div></div>
      <div class="hv2"><b>${esc(sm.verdict)}</b>${sm.up + sm.down ? `${sm.up + sm.down} neutral KPI${sm.up + sm.down === 1 ? "" : "s"} up / down<br>` : ""}${tr ? `<span class="trust">${esc(trustText(tr))}</span>` : ""}</div></div>
  </div>
  <div class="grid g4 mt">${statCard("better", "Better", "above the usual level")}${statCard("steady", "Steady", "at the usual level")}${statCard("worse", "Worse", "below the usual level")}${statCard("other", "Not judged", "neutral, to confirm, too new…")}</div>
  ${howToRead(false)}
  <div class="grid g21 mt">
    <div class="card"><h3 class="ct">🎯 Top priorities <small>worse than usual, biggest gap first · ${esc(FB.period || "")}</small></h3>${prioHtml()}</div>
    <div class="card"><h3 class="ct">🏆 Wins <small>better than usual · ${esc(FB.period || "")}</small></h3>${winsHtml()}</div>
  </div>
  <div class="card mt"><h3 class="ct">🔗 Insights <small>across departments and Store Sales · ${esc(FB.period || "")}</small></h3><ul class="ins">${(FB.cross_department_insights || []).map(x => `<li>${esc(x)}</li>`).join("") || '<li class="muted">None this period.</li>'}</ul></div>
  <h3 class="ct" style="margin:28px 0 12px">Departments <small>most Worse first · click a card for details</small></h3>
  <div class="grid g3">${dcards || '<div class="empty">No departments selected.</div>'}</div>
  <div class="grid g21 mt">
    <div class="card"><h3 class="ct">Biggest movers <small>${esc(cmpText())}</small></h3>
      <div class="grid g2"><div><div class="mvh" style="color:var(--good)">Improved (${up.length})</div>${up.map(mrow).join("") || '<div class="muted">None with data to compare.</div>'}</div>
      <div><div class="mvh" style="color:var(--bad)">Declined (${down.length})</div>${down.map(mrow).join("") || '<div class="muted">None with data to compare.</div>'}</div></div></div>
    <div class="card"><h3 class="ct">Action plan <small>${plan.length} item${plan.length === 1 ? "" : "s"} · ${esc(FB.period || "")}</small><a class="link r" data-go="report">Full report →</a></h3>
      <table class="ap"><tbody>${plan.map(a => `<tr><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.action)}<div class="muted" style="font-size:12px;margin-top:2px">${esc(a.department)} · ${esc(a.owner)}</div></td></tr>`).join("") || '<tr><td class="muted">No actions.</td></tr>'}</tbody></table></div>
  </div>
  <div class="card mt"><h3 class="ct">All KPIs <small>${esc(cmpText())} · click a row to open the department</small><a class="link r" data-go="table">Open full table →</a></h3>${kpiTable(10)}</div>`;
}

function kpiTable(limit, onlyDept) {
  let rows = filtered(false, onlyDept);
  const key = S.sort.key, dir = S.sort.dir;
  const gap = x => better(x.k.dir, x.r.vs_usual);
  const sorters = {
    dept: x => x.d.name.toLowerCase(), page: x => (x.k.block || x.k.page || "").toLowerCase(), kpi: x => x.k.name.toLowerCase(),
    val: x => x.r.value ?? -Infinity, delta: x => x.r.better ?? -Infinity, usual: x => gap(x) ?? -Infinity,
    sev: x => sev(x.st) * 1000 + (gap(x) ?? 0), st: x => sev(x.st),
  };
  const f = sorters[key] || sorters.sev;
  rows.sort((a, b) => { const x = f(a), y = f(b); return (x < y ? -1 : x > y ? 1 : 0) * dir; });
  const total = rows.length; if (limit) rows = rows.slice(0, limit);
  const th = (k, l, c) => `<th data-sort="${k}" class="${c || ""} ${key === k ? (dir > 0 ? "asc" : "desc") : ""}">${l}</th>`;
  if (!total) return '<div class="empty">No KPIs match the filters.</div>';
  return `<div class="tw"><table class="kt"><thead><tr>${onlyDept == null ? th("dept", "Department") : ""}${th("page", "Block")}${th("kpi", "KPI")}${th("val", "This period", "num")}<th class="num">${esc(cmpHead())}</th>${th("delta", "Change", "num")}${th("usual", "Usual level", "num")}<th>6 months</th>${th("st", "Trend")}</tr></thead><tbody>` +
    rows.map(x => `<tr data-go="d${x.di}" title="${esc(x.k.tip || (x.k.src || {}).detail || "")}">${onlyDept == null ? `<td class="muted">${esc(x.d.name)}</td>` : ""}<td class="muted">${esc(x.k.block || x.k.page)}</td><td>${keyb(x.k)}<b style="font-weight:600">${esc(x.k.name)}</b> ${vbadge(x.k)} ${pbadge(x.d)}</td>
      <td class="num">${fmtv(x.r.value, x.k.format)}${x.r.momentum ? "<br>" + momTag(x.r) : ""}</td>
      <td class="num muted">${fmtv(x.r.base, x.k.format)}</td>
      <td class="num">${chip(x.k, x.r.delta_pct)}</td><td class="num">${x.k.housekeeping ? '<span class="muted">—</span>' : usualText(x.k, x.r)}</td><td>${spark(x.k, S.to, 6)}</td><td>${pill(x.st)}</td></tr>`).join("") +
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

function sixLine(k, r) {
  const s = r.six;
  if (!s || k.housekeeping) return "";
  const mark = s.at_high ? ` · <b>${s.months}-month high</b>` : s.at_low ? ` · <b>${s.months}-month low</b>` : "";
  return `<div class="kt2">Last ${s.months} months: highest ${esc(fmt(s.high.value, k.format))} (${esc(D.months[s.high.month])}) · lowest ${esc(fmt(s.low.value, k.format))} (${esc(D.months[s.low.month])})${mark}</div>`;
}

function kpiCard(d, di, k, ki, r) {
  const dirText = k.dir === "neutral" ? "neither higher nor lower is better" : k.dir === "higher" ? "higher is better" : "lower is better";
  const usual = k.housekeeping ? "" : `<div class="kt2">Usual level ${usualText(k, r)}${r.usual != null && k.combine === "sum" && r.n > 1 ? ` <span class="muted">(${r.have} months)</span>` : ""}${isJudged(r.state) || r.state === "up" || r.state === "down" ? ` · steady within ±${esc(+steadyOf(k))}%` : ""}</div>`;
  return `<div class="card kc ${r.state === "to_confirm" ? "is-conf" : ""} ${r.state === "action" ? "is-action" : ""}">
    <div class="kh"><span class="kn">${keyb(k)}${esc(k.name)}${tipIcon(k.tip)} ${vbadge(k)}</span><span class="kpills">${pbadge(d)}${pill(r.state)}</span></div>
    <div class="kv">${fmtv(r.value, k.format)} ${momTag(r)}</div>
    ${k.tip ? `<div class="kt2 tipline">${esc(k.tip)}</div>` : ""}
    <div class="chips">${chip(k, r.delta_pct, `${esc(cmpShort())}${r.base != null ? ` (${esc(fmt(r.base, k.format))})` : ""}`)}</div>
    ${usual}${sixLine(k, r)}
    <div class="kt2">${dirText}${haveText(r)}${k.snapshot ? " · current snapshot (all dates)" : ""}</div>
    ${!TREND_STATES.includes(r.state) || r.state === "up" || r.state === "down" ? `<div class="why">${esc(whyNot(k, r))}</div>` : ""}
    ${k.note && r.state !== "no_source" ? `<div class="why">${esc(k.note)}</div>` : ""}
    <div class="lc" data-d="${di}" data-k="${ki}"></div>
    ${srcLine(d, k)}</div>`;
}

// ---------- segment tables (branches, staff, lead sources, Google listing, Bitespeed reasons) ----------
const BLANKS = new Set(["(not filled in)", "(no branch)", "(not recorded)", "(no reason yet)", "(blank)"]);
function segRows(sg, a, b) {
  const idx = Object.fromEntries(sg.columns.map((c, j) => [c.key, j]));
  return segmentPeriod(sg, a, b).map(r => ({ key: r.key, v: r.values, get: c => r.values[idx[c]] }));
}
const rowLabel = sg => { // the first column's header: "Branch", "Lead source", "Executive"
  if (sg.people) return "Executive";
  const n = / by /.test(sg.name) ? sg.name.replace(/^.* by /, "") : sg.name.replace(/ches$/, "ch").replace(/s$/, "");
  return n.charAt(0).toUpperCase() + n.slice(1);
};
function segHtml(d, sg) {
  const head = `<h3 class="ct">${esc(sg.name)}${tipIcon(sg.tip)} <small>${esc(periodLabel(S.from, S.to, true))}${sg.confirm ? " · to confirm" : ""}</small></h3>`;
  if (sg.error) return `<div class="card segc">${head}<div class="why">Error: ${esc(sg.error)}</div>${srcLine(d, { page: sg.page, src: sg.src })}</div>`;
  const rows = segRows(sg, S.from, S.to);
  if (!rows.length) return `<div class="card segc">${head}<div class="nd">no data in this period</div>${srcLine(d, { page: sg.page, src: sg.src })}</div>`;
  const sortBy = sg.sort_by || sg.columns[0].key;
  rows.sort((p, q) => (BLANKS.has(p.key) - BLANKS.has(q.key)) || ((q.get(sortBy) ?? -Infinity) - (p.get(sortBy) ?? -Infinity)));
  const mx = Math.max(1e-9, ...rows.map(r => Math.abs(r.get(sortBy) || 0)));
  const notes = [];
  // best / weakest by the rank column, among rows with enough volume
  if (sg.rank_by) {
    const rc = sg.columns.find(c => c.key === sg.rank_by), rm = sg.rank_min;
    const ranked = rows.filter(r => !BLANKS.has(r.key) && r.get(sg.rank_by) != null && (!rm || (r.get(rm[0]) || 0) >= rm[1]))
      .sort((p, q) => q.get(sg.rank_by) - p.get(sg.rank_by));
    if (ranked.length >= 2) {
      const top = ranked[0], low = ranked[ranked.length - 1];
      const minText = rm ? ` <span class="muted">(${rm[1]}+ ${esc((sg.columns.find(c => c.key === rm[0]) || {}).name || rm[0]).toLowerCase()})</span>` : "";
      notes.push(`<div class="segn"><span class="good">Best ${esc(rc.name.toLowerCase())}</span>: <b>${esc(top.key)}</b> ${esc(fmt(top.get(sg.rank_by), rc.format))} · <span class="bad">weakest</span>: <b>${esc(low.key)}</b> ${esc(fmt(low.get(sg.rank_by), rc.format))}${minText}</div>`);
    }
  }
  // biggest movers vs the comparison period
  const rng = R.compare_range;
  if (sg.movers_by && rng && rng[0] >= 0) {
    const mc = sg.columns.find(c => c.key === sg.movers_by);
    const before = new Map(segRows(sg, rng[0], rng[1]).map(r => [r.key, r.get(sg.movers_by)]));
    const moves = rows.filter(r => !BLANKS.has(r.key) && r.get(sg.movers_by) != null && before.get(r.key))
      .map(r => ({ key: r.key, now: r.get(sg.movers_by), p: pct(r.get(sg.movers_by), before.get(r.key)) }))
      .sort((p, q) => Math.abs(q.now * q.p) - Math.abs(p.now * p.p)).slice(0, 3);
    if (moves.length) notes.push(`<div class="segn">Biggest movers in ${esc(mc.name.toLowerCase())} ${esc(cmpShort())}: ${moves.map(m => `<b>${esc(m.key)}</b> ${chip({ dir: "higher" }, m.p)}`).join(" · ")}</div>`);
  }
  const ths = sg.columns.map(c => `<th class="num" title="${esc(c.tip || (c.same_as ? "Power BI's own rate measure" : c.ratio ? "Computed from the columns" : ""))}">${esc(c.name)}</th>`).join("");
  const body = rows.map(r => `<tr class="${BLANKS.has(r.key) ? "muted" : ""}"><td class="sk">${esc(r.key)}<div class="tr"><div class="fl" style="width:${Math.max(1, Math.abs(r.get(sortBy) || 0) / mx * 100).toFixed(1)}%"></div></div></td>${sg.columns.map((c, j) => `<td class="num">${r.v[j] == null ? '<span class="nd">—</span>' : esc(fmt(r.v[j], c.format))}</td>`).join("")}</tr>`).join("");
  return `<div class="card segc">${head}${notes.join("")}
    <div class="tw"><table class="kt segt"><thead><tr><th>${esc(rowLabel(sg))}</th>${ths}</tr></thead><tbody>${body}</tbody></table></div>
    ${sg.people ? '<div class="muted segp">Names are shown on this dashboard only; the written feedback and the AI get aggregates.</div>' : ""}
    ${sg.note ? `<div class="why">${esc(sg.note)}</div>` : ""}
    ${srcLine(d, { page: sg.page, src: sg.src })}</div>`;
}

function viewDept(di) {
  const d = D.depts[di], a = R.depts[di], f = deptFb(d), q = S.q.trim().toLowerCase(), sm = a.summary;
  const items = d.kpis.map((k, ki) => ({ k, ki, r: a.kpis[ki] }))
    .filter(o => statusMatch(o.r.state) && (!q || o.k.name.toLowerCase().includes(q)));
  const keyItems = items.filter(o => o.k.priority);   // key KPIs first, then block by block
  const blocks = d.blocks && d.blocks.length ? d.blocks : d.pages.map(p => p.name);
  const segs = d.segments || [];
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
  const keyHtml = keyItems.length ? `<div class="pgh"><h3>Key KPIs</h3><span class="muted">chosen by the department · listed first</span></div>
      <div class="grid g3">${keyItems.map(o => kpiCard(d, di, o.k, o.ki, o.r)).join("")}</div>` : "";
  const filtering = q || S.status !== "all";
  const blocksHtml = blocks.map(name => {
    const ks = items.filter(o => (o.k.block || o.k.page) === name && !o.k.priority);
    const ss = filtering ? [] : segs.filter(s => (s.block || s.page) === name);
    const bs = filtering ? [] : (d.breakdowns || []).filter(b => b.page === name);
    if (!ks.length && !ss.length && !bs.length) return "";
    const hk = ks.length && ks.every(o => o.k.housekeeping);
    return `<div class="pgh"><h3>${esc(name)}</h3><span class="muted">${hk ? "action items from the Alert report: fix in the source data, not trends" : `${[ks.length ? `${ks.length} KPI${ks.length === 1 ? "" : "s"}` : "", ss.length ? `${ss.length} table${ss.length === 1 ? "" : "s"}` : ""].filter(Boolean).join(" · ")}`}</span></div>
      ${ks.length ? `<div class="grid g3">${ks.map(o => kpiCard(d, di, o.k, o.ki, o.r)).join("")}</div>` : ""}
      ${ss.map(s => `<div class="mt">${segHtml(d, s)}</div>`).join("")}
      ${bs.length ? `<div class="grid g2 mt">${bs.map(bdHtml).join("")}</div>` : ""}`;
  }).join("");
  const used = new Set([...d.kpis.map(k => k.page), ...segs.map(s => s.page), ...(d.breakdowns || []).map(b => b.page)]);
  const unused = filtering ? [] : d.pages.filter(p => !used.has(p.name));
  const unusedHtml = unused.length ? `<div class="card mt"><h3 class="ct">Pages not used <small>in ${esc(d.report)}</small></h3><ul class="hk">${unused.map(p => `<li><b>${esc(p.name)}</b>: ${esc(p.note || "No KPI from this page")}${p.confirm ? " · to confirm" : ""}</li>`).join("")}</ul></div>` : "";
  const acts = (FB.action_plan || []).filter(x => x.department === d.name);
  const prevD = (di - 1 + D.depts.length) % D.depts.length, nextD = (di + 1) % D.depts.length;
  return fbNotice() + `
  <div class="card"><div class="dhead">
    <div class="dsum ${vcls(sm)}"><div class="big3"><span class="good">${sm.better}</span><small>Better</small></div><div class="big3"><span class="steady">${sm.steady}</span><small>Steady</small></div><div class="big3"><span class="bad">${sm.worse}</span><small>Worse</small></div></div>
    <div><h1>${esc(d.name)}${fewTag(sm)}</h1>
      <div class="meta"><b class="vd ${vcls(sm)}">${esc(sm.verdict)}</b> · ${esc(periodLabel(S.from, S.to))} vs its usual level ${momCounts(a.momentum)}</div>
      <div class="meta">Power BI report: ${esc(d.report)}${d.owner ? ` · Owner: ${esc(d.owner)}` : ""}</div>
      <div class="meta trust">Trust: ${esc(trustText(a.trust))}</div>
      ${partial(d) ? `<div class="meta">${pbadge(d)} ${esc(partial(d))}${d.note ? ` · ${esc(d.note)}` : ""}</div>` : ""}
      ${f.summary ? `<p>${esc(f.summary)}</p>` : ""}</div>
    <div class="pn"><button data-go="d${prevD}">← ${esc(D.depts[prevD].name)}</button><button data-go="d${nextD}">${esc(D.depts[nextD].name)} →</button></div>
  </div></div>
  ${howToRead(false)}
  ${keyHtml}${blocksHtml || '<div class="empty">No KPIs match the filters.</div>'}
  <div class="grid g3 mt">
    <div class="card fbc good"><h4>✅ Better than usual</h4><ul>${ulist(f.went_well)}</ul></div>
    <div class="card fbc bad"><h4>⚠️ Worse than usual</h4><ul>${ulist(f.needs_attention)}</ul></div>
    <div class="card fbc rec"><h4>🎯 Recommendations</h4><ul>${ulist(f.recommendations)}</ul></div>
  </div>
  ${acts.length ? `<div class="card mt"><h3 class="ct">Action plan for ${esc(d.name)}</h3><table class="ap"><thead><tr><th>Priority</th><th>Action</th><th>Owner</th></tr></thead><tbody>${acts.map(x => `<tr><td><span class="prio-tag ${esc(x.priority)}">${esc(x.priority)}</span></td><td>${esc(x.action)}</td><td class="muted">${esc(x.owner)}</td></tr>`).join("")}</tbody></table></div>` : ""}
  ${(f.housekeeping || []).length ? `<div class="card mt"><h3 class="ct">🧹 Data housekeeping <small>actions on the data, not trends</small></h3>${hkList(f.housekeeping)}</div>` : ""}
  ${unusedHtml}`;
}

// Priorities: the Worse KPIs (rules give one group), else the AI's flat list.
function prioHtml() {
  const g = FB.priority_groups;
  if (!g) return `<ol class="prio">${(FB.top_priorities || []).map(x => `<li>${esc(x)}</li>`).join("") || '<li class="muted">None.</li>'}</ol>`;
  if (!g.length) return '<div class="muted">None: no KPI is worse than its usual level.</div>';
  return g.map(x => `<div class="prg bad">${esc(x.title)} <small>${x.items.length}</small></div>
    <ol class="prio">${x.items.map(i => `<li>${esc(i)}</li>`).join("")}</ol>`).join("");
}
function winsHtml() {
  const w = FB.wins || [];
  return w.length ? `<ol class="prio wins">${w.map(i => `<li>${esc(i)}</li>`).join("")}</ol>` : '<div class="muted">None: no KPI is better than its usual level.</div>';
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
  const nSeg = D.depts.reduce((s, d) => s + (d.segments || []).length + (d.breakdowns || []).length, 0);
  const judgedNow = R.summary.judged;
  const judgeableN = D.depts.reduce((s, d) => s + d.kpis.filter(k => k.judged && !k.confirm && !k.info && !k.unavailable && !k.error && !k.housekeeping && k.dir !== "neutral").length, 0);
  const nVer = D.depts.reduce((s, d) => s + d.kpis.filter(k => k.verified).length, 0);
  const box = (n, l, sub) => `<div class="kb"><div class="v">${n}</div><div class="l">${l}</div>${sub ? `<div class="l muted">${sub}</div>` : ""}</div>`;
  const secs = D.depts.map((d, di) => {
    const a = R.depts[di];
    const rows = d.pages.map(p => {
      const ks = d.kpis.map((k, ki) => ({ k, r: a.kpis[ki] })).filter(o => o.k.page === p.name);
      const bs = [...(d.segments || []), ...(d.breakdowns || [])].filter(b => b.page === p.name);
      if (!ks.length && !bs.length)
        return `<tr><td><b>${esc(p.name)}</b></td><td colspan="4" class="muted">${esc(p.note || "No KPI from this page")}${p.confirm ? ` ${pill("to_confirm")}` : ""}</td></tr>`;
      const items = ks.map(o => `<tr><td></td><td>${esc(o.k.name)} ${vbadge(o.k)}</td><td><code>${esc((o.k.src || {}).detail || "—")}</code></td><td>${pill(o.r.state)}</td><td class="muted">${isJudged(o.r.state) ? "vs its usual level" : esc(whyNot(o.k, o.r))}</td></tr>`)
        .concat(bs.map(b => `<tr><td></td><td>${esc(b.name)} <span class="muted">(table)</span></td><td><code>${esc((b.src || {}).detail || "")}</code></td><td>${b.error ? pill("error") : `<span class="pill none"><i></i>Table</span>`}</td><td class="muted">${b.error ? esc(b.error) : b.people ? "names on the dashboard only" : "shown, not judged"}</td></tr>`));
      return `<tr class="pg"><td><b>${esc(p.name)}</b></td><td colspan="4" class="muted">${ks.length} KPI${ks.length === 1 ? "" : "s"}${bs.length ? ` · ${bs.length} table${bs.length === 1 ? "" : "s"}` : ""}</td></tr>` + items.join("");
    }).join("");
    return `<div class="card mt"><h3 class="ct">${esc(d.report)} <small>${esc(d.name)} · ${d.pages.length} page${d.pages.length === 1 ? "" : "s"} · ${d.kpis.length} KPIs · ${d.kpis.filter(k => k.verified).length} verified · ${a.summary.judged} judged</small> ${pbadge(d)}<a class="link r" data-go="d${di}">Open →</a></h3>
      <div class="tw"><table class="kt cov"><thead><tr><th>Page</th><th>KPI / table</th><th>Source</th><th>Trend</th><th>Reason</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  }).join("");
  return `<div class="card"><h3 class="ct">Report coverage <small>every Power BI report and page, and what the review takes from it · ${esc(periodLabel(S.from, S.to))}</small></h3>
    <div class="kpis3 cov4">${box(D.depts.length, "reports")}${box(nPages, "pages")}${box(nKpis, "KPIs", `${nVer} verified · ${nSeg} tables`)}${box(judgedNow, "judged", `of ${judgeableN} that can be (data + 2 months of history needed)`)}</div></div>${secs}`;
}

const pilotTag = () => D.pilot ? '<span class="pilot">Pilot – numbers being verified</span>' : "";

function viewReport() {
  const rows = allRows(), sm = R.summary, c = countT(rows.map(x => x.st));
  const summary = isDefaultSel() && FB.overall_summary ? FB.overall_summary : computedSummary(rows, sm);
  const sct = D.depts.map((d, di) => { const s = R.depts[di].summary, cc = countT(R.depts[di].kpis.map(r => r.state));
    return `<tr><td><b style="font-weight:600">${esc(d.name)}</b>${fewTag(s)}</td>
    <td class="num" style="color:var(--good)">${s.better}</td><td class="num">${s.steady}</td><td class="num" style="color:var(--bad)">${s.worse}</td><td class="num muted">${cc.other}</td>
    <td style="white-space:normal"><span class="vd ${vcls(s)}">${esc(s.verdict)}</span><div class="muted" style="font-size:11px">${esc(trustText(R.depts[di].trust))}</div></td></tr>`; }).join("");
  const plan = (FB.action_plan || []).map((a, n) => `<tr><td class="muted">${n + 1}</td><td><span class="prio-tag ${esc(a.priority)}">${esc(a.priority)}</span></td><td>${esc(a.department)}</td><td style="white-space:normal">${esc(a.action)}</td><td class="muted">${esc(a.owner)}</td></tr>`).join("");
  const secs = D.depts.map((d, di) => {
    const f = deptFb(d), s = R.depts[di].summary;
    const order = d.kpis.map((k, ki) => ki).sort((x, y) => (d.kpis[y].priority ? 1 : 0) - (d.kpis[x].priority ? 1 : 0) || x - y);
    const kt = order.map(ki => { const k = d.kpis[ki], r = R.depts[di].kpis[ki];
      return `<tr><td>${keyb(k)}${esc(k.name)} ${vbadge(k)}<div class="muted" style="font-size:11px">${esc(k.block || k.page)}</div></td><td class="num">${fmtv(r.value, k.format)}${r.momentum ? "<br>" + momTag(r) : ""}</td><td class="num muted">${fmtv(r.base, k.format)}</td><td class="num">${chip(k, r.delta_pct)}</td><td class="num">${k.housekeeping ? "—" : usualText(k, r)}</td><td>${pill(r.state)}</td></tr>`; }).join("");
    return `<div class="rsec"><h3>${esc(d.name)} <small class="muted">${esc(summaryText(s))} · ${esc(s.verdict)}</small>${fewTag(s)} ${pbadge(d)}</h3>
      ${f.summary ? `<div class="rs">${esc(f.summary)}</div>` : ""}
      <table class="rt"><thead><tr><th>KPI</th><th class="num">This period</th><th class="num">${esc(cmpHead())}</th><th class="num">${esc(cmpShort())}</th><th class="num">Usual level</th><th>Trend</th></tr></thead><tbody>${kt}</tbody></table>
      <div class="rcols"><div><h4 class="good">Better than usual</h4><ul>${ulist(f.went_well)}</ul></div>
        <div><h4 class="bad">Worse than usual</h4><ul>${ulist(f.needs_attention)}</ul></div>
        <div><h4 class="rec">Recommendations</h4><ul>${ulist(f.recommendations)}</ul></div></div></div>`;
  }).join("");
  return `<article class="paper">
    ${pilotTag()}<div class="eb">King of Cards · Monthly Performance Feedback Report</div>
    <h1>${esc(periodLabel(S.from, S.to))}</h1>
    <div class="meta">Prepared automatically from ${D.depts.length} Power BI reports · each KPI vs its own usual level · changes ${esc(cmpText())} · Generated ${esc(D.generated)} · Feedback by ${esc(FB.source || "—")}${isDefaultSel() ? "" : ` (written for ${esc(FB.period || "")})`}</div>
    ${probNotice()}
    <h2><span class="no">01</span>Executive summary</h2>
    <p class="lead">${esc(summary)}</p>
    <div class="kpis3">
      <div class="kb"><div class="l">Better</div><div class="v" style="color:var(--good)">${sm.better}</div><div class="l">above the usual level</div></div>
      <div class="kb"><div class="l">Steady</div><div class="v" style="color:var(--steady)">${sm.steady}</div><div class="l">at the usual level</div></div>
      <div class="kb"><div class="l">Worse</div><div class="v" style="color:var(--bad)">${sm.worse}</div><div class="l">below the usual level</div></div>
      <div class="kb"><div class="l">Not judged</div><div class="v">${c.other}</div><div class="l">${esc(sm.verdict)}</div></div>
    </div>
    <h2><span class="no">02</span>Top priorities</h2>
    ${prioHtml()}
    <h2><span class="no">03</span>Wins</h2>
    ${winsHtml()}
    <h2><span class="no">04</span>Departments</h2>
    <table class="rt"><thead><tr><th>Department</th><th class="num">Better</th><th class="num">Steady</th><th class="num">Worse</th><th class="num">Not judged</th><th>Verdict</th></tr></thead><tbody>${sct}</tbody></table>
    <h2><span class="no">05</span>Insights</h2>
    <ul class="ins">${(FB.cross_department_insights || []).map(x => `<li>${esc(x)}</li>`).join("") || '<li class="muted">None.</li>'}</ul>
    <h2><span class="no">06</span>Action plan</h2>
    <table class="rt"><thead><tr><th>#</th><th>Priority</th><th>Department</th><th>Action</th><th>Owner</th></tr></thead><tbody>${plan || '<tr><td colspan="5" class="muted">No actions this period.</td></tr>'}</tbody></table>
    <h2><span class="no">07</span>Department feedback</h2>
    ${secs}
    <h2><span class="no">08</span>Data housekeeping <small class="muted">actions on the data, not trends</small></h2>
    ${hkList(FB.housekeeping)}
    <div class="rfoot">How to read this: there are no targets; each KPI is compared with its own history.
      Usual level = the average of the 3 months before the period (rates recomputed from their totals; fewer than 2 months with data = not enough history).
      Better / Worse = clearly above or below the usual level, the good or bad way; Steady = within ±5% (±25% for small numbers).
      Up / Down = KPIs where neither direction is better, never judged. ▲ / ▼ = moved the better / worse way that many months in a row.
      All figures come straight from Power BI; missing months are shown as "no data", never 0.</div>
  </article>`;
}

// ---------- chrome: sidebar, toolbar ----------
function renderNav() {
  $("#nav1").innerHTML = [["overview", "◎", "Overview"], ["report", "▤", "Feedback report"], ["table", "☰", "All KPIs"], ["coverage", "▦", "Report coverage"]]
    .map(([v, ic, l]) => `<a data-go="${v}" class="${S.view === v ? "on" : ""}"><span class="ic">${ic}</span>${l}</a>`).join("");
  $("#nav2").innerHTML = D.depts.map((d, di) => { const sm = R.depts[di].summary;
    const t = `${summaryText(sm)} – ${sm.verdict}${sm.few ? " (few KPIs)" : ""}\n${trustText(R.depts[di].trust)}`;
    return `<a data-go="d${di}" class="${S.view === "d" + di ? "on" : ""}" title="${esc(t)}"><span class="dot ${vcls(sm)}"></span>${esc(d.name)}<span class="sc">${sm.judged ? `<b class="g">${sm.better}</b>·${sm.steady}·<b class="b">${sm.worse}</b>` : "—"}</span></a>`; }).join("");
}
function renderPeriod() {
  const opts = sel => D.months.map((m, i) => `<option value="${i}" ${i === sel ? "selected" : ""}>${esc(m)}</option>`).join("");
  $("#pfrom").innerHTML = opts(S.from);
  $("#pto").innerHTML = opts(S.to);
  const last = D.data_range && D.data_range.last != null ? D.data_range.last : NM - 1;
  $("#quick").innerHTML = quickPicks(last).map(([l, a, b]) => `<button data-a="${a}" data-b="${b}" class="${S.from === a && S.to === b ? "on" : ""}">${l}</button>`).join("");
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
  const c = countT(base.map(x => x.st));
  seg($("#seg-status"), [["all", `All <span class="n">${base.length}</span>`], ["worse", `<span class="dot bad"></span>Worse <span class="n">${c.worse}</span>`],
    ["steady", `<span class="dot steady"></span>Steady <span class="n">${c.steady}</span>`], ["better", `<span class="dot good"></span>Better <span class="n">${c.better}</span>`],
    ["other", `<span class="dot none"></span>Not judged <span class="n">${c.other}</span>`]],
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
