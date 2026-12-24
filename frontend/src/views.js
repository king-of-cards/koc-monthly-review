// KOC Monthly Review – the page, as HTML strings (no DOM here, so node can render it in a test).
//
// Written for department heads and management who are not data people:
//   1. the month in big letters, a 3-line legend, "November in 30 seconds" and "3 things to act on";
//   2. one card per department with its 3-5 headline numbers (kpis.yaml `headline: true`): the number,
//      what it means, the comparison in words, a 6-month mini chart and, when worse, what to do;
//   3. everything else under a closed "See details" per department.
// Strictly one month: every value shown is the report month's, or one of the months it is compared with
// (the 3 months before, last month, the 6-month mini charts). Months after the report month are never
// read, even when the data has them. A block with no data for the month shows one line instead.
import {
  analyzePeriod, periodValue, STATE_LABELS, summaryText, segmentPeriod,
} from "./analysis.js";

export const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

// ---------- numbers: Indian format, ₹ in L / Cr when large ----------
export function fmt(v, f) {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  switch (f) {
    case "currency":
      if (a >= 1e7) return "₹" + (v / 1e7).toFixed(2) + " Cr";
      if (a >= 1e5) return "₹" + (v / 1e5).toFixed(1) + " L";
      return "₹" + inr.format(v);
    case "percent": return (v * 100).toFixed(1) + "%";
    case "days": return v.toFixed(1) + " days";
    case "hours": return v.toFixed(1) + " hours";
    case "minutes": return v.toFixed(1) + " min";
    default:
      if (a >= 1e7) return (v / 1e7).toFixed(2) + " Cr";
      return a < 100 && !Number.isInteger(v) ? v.toFixed(1) : inr.format(v);
  }
}

// ---------- the report month ----------
export function monthInfo(D, b) {
  const key = D.month_keys[b], y = +key.slice(0, 4), m = +key.slice(5, 7);
  const days = new Date(y, m, 0).getDate(), short = MONTHS[m - 1].slice(0, 3);
  const name = `${MONTHS[m - 1]} ${y}`;
  return {
    b, key, name, month: MONTHS[m - 1], short,
    range: `1–${days} ${short}`,                      // 1–30 Nov
    label: `${name} (1–${days} ${short})`,            // November 2026 (1–30 Nov)
    end: `${days} ${short} ${y}`,                     // 30 Nov 2026
  };
}
const monthName = (D, i) => { const k = D.month_keys[i]; return `${MONTHS[+k.slice(5, 7) - 1]} ${k.slice(0, 4)}`; };
const monthShort = (D, i) => MONTHS[+D.month_keys[i].slice(5, 7) - 1].slice(0, 3);
function usualSpan(D, b) {           // "Aug–Oct 2026": the 3 months the comparison averages
  const a = Math.max(0, b - 3), z = b - 1;
  if (z < 0) return "the months before";
  const ya = D.month_keys[a].slice(0, 4), yz = D.month_keys[z].slice(0, 4);
  return ya === yz ? `${monthShort(D, a)}–${monthShort(D, z)} ${yz}` : `${monthShort(D, a)} ${ya} – ${monthShort(D, z)} ${yz}`;
}

// ---------- state words and colours ----------
const cls = st => st === "better" ? "good" : st === "worse" ? "bad" : st === "steady" ? "same" : "none";
const pill = st => `<span class="pill ${cls(st)}"><i></i>${esc(STATE_LABELS[st])}</span>`;
const isSnapshot = k => k.snapshot || k.combine === "last";

function compareWords(k, r, M) {
  // "Lower than the last 3 months (average 1,465)" – the comparison in words, no jargon
  const avg = r.usual == null ? "" : ` (average ${fmt(r.usual, k.format)})`;
  switch (r.state) {
    case "steady": return `About the same as the last 3 months${avg}`;
    case "better": case "worse": case "up": case "down":
      return `${r.vs_usual > 0 ? "Higher" : "Lower"} than the last 3 months${avg}` +
        (r.state === "up" || r.state === "down" ? " – neither good nor bad" : "");
    case "no_usual": return "Too new to compare: fewer than 2 of the 3 months before have data";
    case "not_settled": return `Too early to judge: ${M.month}'s figures are still coming in`;
    case "to_confirm": return "Being checked against Power BI, so not compared yet";
    case "no_data": return `No ${M.name} data`;
    case "no_source": return "No data source yet";
    case "error": return "There was a problem reading this number";
    case "info": return "For information";
    case "action": return "A record to fix, not a trend";
    default: return "";
  }
}
function extraWords(k, r) {          // "Lowest in 6 months" · "Getting worse for 3 months"
  const out = [];
  const s = r.six;
  if (s && !k.housekeeping && r.trend) {
    if (s.at_high) out.push(`Highest in ${s.months} months`);
    else if (s.at_low) out.push(`Lowest in ${s.months} months`);
  }
  if (r.momentum) out.push(`Getting ${r.momentum.dir === "improving" ? "better" : "worse"} for ${r.momentum.months} months`);
  return out;
}
const lastMonthText = (D, k, r, b) => r.base != null && b > 0 ? `${monthName(D, b - 1).split(" ")[0]}: ${fmt(r.base, k.format)}` : "";

// ---------- 6-month mini chart (months labelled, the report month darker) ----------
export function miniBars(D, k, b, st) {
  const s = Math.max(0, b - 5), vals = [];
  for (let i = s; i <= b; i++) vals.push([i, periodValue(k, i, i).value]);
  const nums = vals.map(x => x[1]).filter(x => x != null);
  if (!nums.length) return "";
  const W = 180, H = 46, gap = 6, n = vals.length, bw = (W - gap * (n - 1)) / n;
  const lo = Math.min(0, ...nums), hi = Math.max(...nums, 0), span = hi - lo || 1;
  const bars = vals.map(([i, v], j) => {
    const x = j * (bw + gap), label = `<text x="${(x + bw / 2).toFixed(1)}" y="${H + 12}" text-anchor="middle">${esc(monthShort(D, i))}</text>`;
    if (v == null) return `<rect class="nob" x="${x.toFixed(1)}" y="${H - 2}" width="${bw.toFixed(1)}" height="2"><title>${esc(monthName(D, i))}: no data</title></rect>${label}`;
    const h = Math.max(2, Math.abs(v - Math.max(lo, 0)) / span * (H - 4));
    const y = H - h;
    const c = i === b ? `cur ${cls(st)}` : "";
    return `<rect class="${c}" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="2"><title>${esc(monthName(D, i))}: ${esc(fmt(v, k.format))}</title></rect>${label}`;
  }).join("");
  return `<svg class="mini" viewBox="0 0 ${W} ${H + 16}" role="img" aria-label="${esc(k.name)}, last 6 months">${bars}</svg>`;
}

// ---------- pieces ----------
function tile(D, k, r, M, owner) {
  const st = r.state, extra = extraWords(k, r), last = lastMonthText(D, k, r, M.b);
  const asOf = isSnapshot(k) && r.value != null ? `<span class="asof">as of ${esc(M.end)}</span>` : "";
  const todo = st === "worse" ? `<div class="todo"><b>What to do:</b> ${esc(k.action || `Ask the ${owner || "team"} what changed this month.`)}</div>` : "";
  return `<div class="tile st-${cls(st)}">
    <div class="th"><span class="tn">${esc(k.name)}</span>${pill(st)}</div>
    <div class="tv">${r.value == null ? `<span class="nd">No ${esc(M.name)} data</span>` : esc(fmt(r.value, k.format))} ${asOf}</div>
    ${k.tip ? `<div class="tm">${esc(k.tip)}</div>` : ""}
    <div class="tc">${esc(compareWords(k, r, M))}${last ? ` <span class="muted">· ${esc(last)}</span>` : ""}</div>
    ${extra.length ? `<div class="tx">${extra.map(esc).join(" · ")}</div>` : ""}
    ${miniBars(D, k, M.b, st)}
    ${todo}
  </div>`;
}

function row(D, k, r, M) {          // a non-headline number in the details
  const asOf = isSnapshot(k) && r.value != null ? ` <span class="asof">as of ${esc(M.end)}</span>` : "";
  const extra = extraWords(k, r);
  return `<div class="nrow">
    <div class="nn"><b>${esc(k.name)}</b>${k.tip ? `<div class="muted">${esc(k.tip)}</div>` : ""}</div>
    <div class="nv">${r.value == null ? `<span class="nd">No ${esc(M.name)} data</span>` : esc(fmt(r.value, k.format)) + asOf}
      ${r.value == null ? "" : `<div class="muted">${esc(compareWords(k, r, M))}${extra.length ? " · " + extra.map(esc).join(" · ") : ""}</div>`}</div>
    <div class="ns">${pill(r.state)}</div>
  </div>`;
}

// plain titles and one-line explanations for the details blocks
export const BLOCK_INFO = {
  "Footfall & conversion": ["Visitors and buying", "Who came into the stores and how many of them ordered."],
  "Sales value": ["Sales and budgets", "How much the stores sold, and what customers planned to spend."],
  "Google listing": ["Google listing", "How people find the stores on Google, and how many of them then visit."],
  "Follow-ups": ["Follow-ups", "Work after a first contact: online carts, WhatsApp campaigns, photographer referrals and WhatsApp enquiries."],
  "Data housekeeping": ["Records to fix", "Store records that need fixing. These are tasks, not trends."],
  "Branches": ["Branches", "Each store's visitors, customers who ordered, buying rate and sales."],
  "Staff": ["Staff", "Each store executive's customers, orders and sales. Names are shown on this page only, never in the written feedback."],
  "Where customers come from": ["Where customers come from", "How walk-ins heard about us, and what they planned to spend per card."],
};
const OTHER = ["More numbers", "The department's other numbers."];
const BLANKS = new Set(["(not filled in)", "(no branch)", "(not recorded)", "(no reason yet)", "(blank)"]);

function segTable(sg, b) {
  const rows = segmentPeriod(sg, b, b);
  if (!rows.length) return null;
  const sortIdx = Math.max(0, sg.columns.findIndex(c => c.key === (sg.sort_by || sg.columns[0].key)));
  rows.sort((p, q) => (BLANKS.has(p.key) - BLANKS.has(q.key)) || ((q.values[sortIdx] ?? -Infinity) - (p.values[sortIdx] ?? -Infinity)));
  const head = sg.people ? "Executive" : (sg.name.includes(" by ") ? sg.name.replace(/^.* by /, "") : sg.name.replace(/ches$/, "ch").replace(/s$/, ""));
  return `<div class="tw"><table class="st"><thead><tr><th>${esc(head.charAt(0).toUpperCase() + head.slice(1))}</th>${sg.columns.map(c => `<th class="num">${esc(c.name)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(r => `<tr class="${BLANKS.has(r.key) ? "muted" : ""}"><td>${esc(r.key)}</td>${r.values.map((v, j) => `<td class="num">${v == null ? "—" : esc(fmt(v, sg.columns[j].format))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}
function bdList(bd, b) {
  const m = new Map();
  for (const [i, key, v] of bd.rows) if (i === b && v != null) m.set(key, (m.get(key) || 0) + v);
  const all = [...m].sort((p, q) => q[1] - p[1]);
  if (!all.length) return null;
  const top = all.slice(0, bd.top || 5), mx = Math.max(1e-9, ...top.map(t => Math.abs(t[1])));
  return top.map(([n, v]) => `<div class="br"><span class="bn">${esc(n ?? "(blank)")}</span><div class="tr"><div class="fl" style="width:${Math.max(1, Math.abs(v) / mx * 100).toFixed(1)}%"></div></div><span class="bv">${esc(fmt(v, bd.format))}</span></div>`).join("")
    + (all.length > top.length ? `<div class="muted small">and ${all.length - top.length} more</div>` : "");
}

function hkHtml(groups) {
  const gs = (groups || []).filter(g => g && g.count);
  return gs.map(g => `<div class="hkh">${esc(g.title)} <small>${esc(g.owner)}</small></div><ul class="hk">${g.items.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`).join("");
}
const ulist = (a, empty) => (a && a.length) ? `<ul>${a.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : `<div class="muted">${esc(empty)}</div>`;

function details(D, d, di, a, M, fb, hidden) {
  const sec = (fb.sections || {})[d.name] || {};
  const parts = [];
  // what the written feedback says
  const fbHtml = `<div class="dgrid">
      <div class="fbc good"><h4>Better than usual</h4>${ulist(sec.went_well, "Nothing better than usual.")}</div>
      <div class="fbc bad"><h4>Worse than usual</h4>${ulist(sec.needs_attention, "Nothing worse than usual.")}</div>
      <div class="fbc rec"><h4>What to look into</h4>${ulist(sec.recommendations, "Nothing to look into.")}</div>
    </div>`;
  parts.push(`<div class="blk"><h4>What the numbers say <small>${esc(M.label)}</small></h4>${sec.summary ? `<p class="muted">${esc(sec.summary)}</p>` : ""}${fbHtml}</div>`);
  // blocks: the other numbers, tables and charts, in the department's order
  const items = d.kpis.map((k, ki) => ({ k, r: a.kpis[ki] })).filter(o => !o.k.headline);
  const order = [];
  const add = (key, title, text) => { let g = order.find(x => x.key === key); if (!g) order.push(g = { key, title, text, kpis: [], segs: [], bds: [] }); return g; };
  const blockOf = name => BLOCK_INFO[name] ? add(name, ...BLOCK_INFO[name]) : add("__other", ...OTHER);
  (d.blocks || []).forEach(n => { if (BLOCK_INFO[n]) blockOf(n); });
  items.forEach(o => blockOf(o.k.block || o.k.page).kpis.push(o));
  (d.segments || []).forEach(s => blockOf(s.block || s.page).segs.push(s));
  (d.breakdowns || []).forEach(x => add("bd:" + x.name, x.name, `${x.name}, ${M.name}.`).bds.push(x));
  for (const g of order) {
    if (!g.kpis.length && !g.segs.length && !g.bds.length) continue;
    const body = [];
    let any = false;
    if (g.kpis.length) {
      const have = g.kpis.filter(o => o.r.value != null);
      if (have.length) { any = true; body.push(`<div class="nlist">${g.kpis.map(o => row(D, o.k, o.r, M)).join("")}</div>`); }
    }
    for (const s of g.segs) {
      const t = s.error ? null : segTable(s, M.b);
      if (t) { any = true; body.push(`${g.segs.length > 1 ? `<h5>${esc(s.name)}</h5>` : ""}${s.tip ? `<div class="muted small">${esc(s.tip)}</div>` : ""}${t}`); }
    }
    for (const x of g.bds) {
      const t = x.error ? null : bdList(x, M.b);
      if (t) { any = true; body.push(t); }
    }
    const head = `<h4>${esc(g.title)} <small>${esc(M.label)}</small></h4><div class="muted small">${esc(g.text)}</div>`;
    if (!any) {
      hidden.push(`${d.name} / ${g.title}`);
      parts.push(`<div class="blk">${head}<div class="nodata">No ${esc(M.name)} data</div></div>`);
    } else parts.push(`<div class="blk">${head}${body.join("")}</div>`);
  }
  const hk = hkHtml(sec.housekeeping);
  if (hk) parts.push(`<div class="blk"><h4>Data housekeeping <small>${esc(M.label)}</small></h4><div class="muted small">Records to fix and numbers that can't be compared yet, and why.</div>${hk}</div>`);
  return `<details class="more" id="more${di}"><summary><span>See details</span><small>other numbers, tables and records to fix</small></summary><div class="more-b">${parts.join("")}</div></details>`;
}

function deptCard(D, d, di, a, M, fb, hidden) {
  const sm = a.summary;
  const heads = d.kpis.map((k, ki) => ({ k, r: a.kpis[ki] })).filter(o => o.k.headline);
  const vc = !sm.judged ? "none" : sm.worse > sm.better ? "bad" : sm.better > sm.worse ? "good" : "same";
  const tiles = heads.length ? `<div class="tiles">${heads.map(o => tile(D, o.k, o.r, M, d.owner)).join("")}</div>`
    : `<div class="nodata">No headline numbers set for this department.</div>`;
  return `<section class="card dept" id="d${di}">
    <div class="dh"><div><h2>${esc(d.name)}</h2><div class="muted">${esc(M.label)}${d.owner ? ` · ${esc(d.owner)}` : ""}</div></div>
      <div class="dv ${vc}">${esc(sm.verdict)}<small>${sm.judged ? esc(summaryText(sm)) : "not enough months of data to compare"}</small></div></div>
    ${d.error ? `<div class="notice bad">This report could not be read this month.</div>` : ""}
    ${tiles}
    ${details(D, d, di, a, M, fb, hidden)}
  </section>`;
}

// ---------- the page ----------
export function renderPage(D, opts = {}) {
  const b = opts.month ?? (D.default ? D.default.to : D.month_keys.length - 1);
  const M = monthInfo(D, b);
  const R = analyzePeriod(D, b, b, "prev", null);
  const fb = D.fb || {};
  const hidden = [];
  const thirty = (fb.in_30_seconds || []).length ? fb.in_30_seconds : [fb.overall_summary].filter(Boolean);
  const act = fb.act_on || [];
  const problems = (D.problems || []).length
    ? `<div class="notice bad"><b>Some numbers could not be read this month</b>, so they are left out:<ul>${D.problems.map(p => `<li>${esc(p)}</li>`).join("")}</ul></div>` : "";
  const depts = D.depts.map((d, di) => deptCard(D, d, di, R.depts[di], M, fb, hidden)).join("");
  const html = `${problems}
  <header class="hero" id="top">
    ${D.pilot ? '<span class="pilot">Pilot – numbers being checked</span>' : ""}
    <div class="eb">King of Cards · Monthly review</div>
    <h1>${esc(M.name)}</h1>
    <div class="hsub">${esc(M.range)} ${esc(M.key.slice(0, 4))}</div>
    <ul class="legend">
      <li>Each number is compared with the average of the 3 months before (${esc(usualSpan(D, b))}).</li>
      <li><span class="pill good"><i></i>Better than usual</span> <span class="pill same"><i></i>About the same</span> <span class="pill bad"><i></i>Worse than usual</span></li>
      <li>The small bars show the last 6 months; the coloured bar is ${esc(M.month)}.</li>
    </ul>
  </header>
  <div class="grid g2 mt">
    <section class="card"><h3 class="ct">${esc(M.month)} in 30 seconds</h3>${thirty.length ? `<ul class="thirty">${thirty.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : `<div class="muted">No summary for ${esc(M.name)}.</div>`}</section>
    <section class="card"><h3 class="ct">3 things to act on</h3>${act.length ? `<ol class="prio">${act.map(x => `<li>${esc(x)}</li>`).join("")}</ol>` : '<div class="muted">Nothing is worse than usual this month.</div>'}</section>
  </div>
  ${depts}
  <footer class="foot">Numbers from Power BI, ${esc(M.label)}. Written feedback by ${esc(fb.source === "rules" || !fb.source ? "the built-in rules" : fb.source)}.
    <a class="link" data-go="sources">Where the numbers come from (for the data team)</a></footer>`;
  return { html, hidden, month: M, analysis: R };
}

// ---------- "where the numbers come from" (for the data team) ----------
export function renderSources(D, opts = {}) {
  const b = opts.month ?? (D.default ? D.default.to : D.month_keys.length - 1);
  const M = monthInfo(D, b), R = analyzePeriod(D, b, b, "prev", null);
  const secs = D.depts.map((d, di) => {
    const rows = d.kpis.map((k, ki) => {
      const r = R.depts[di].kpis[ki], s = k.src || {};
      return `<tr><td>${esc(k.name)}${k.verified ? ' <span class="vbadge">checked</span>' : ""}</td><td>${esc(k.page || "")}</td><td><code>${esc(s.detail || "—")}</code>${(s.filters || []).length ? `<div class="muted small">where ${esc(s.filters.join(" and "))}</div>` : ""}</td><td>${esc(s.date_column || (k.snapshot ? "today's value" : "—"))}</td><td>${pill(r.state)}</td></tr>`;
    }).join("");
    return `<section class="card mt"><h3 class="ct">${esc(d.name)} <small>${esc(d.report)}</small></h3><div class="tw"><table class="st src"><thead><tr><th>Number</th><th>Report page</th><th>Source</th><th>Date column</th><th>${esc(M.short)}</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
  }).join("");
  return `<section class="card"><h2 class="ct">Where the numbers come from <small>for the data team · ${esc(M.label)}</small></h2>
    <p class="muted">Each number's Power BI report page, measure or column, filters and date column. Generated ${esc(D.generated)}.</p>
    <a class="link" data-go="page">← Back to the review</a></section>${secs}`;
}
