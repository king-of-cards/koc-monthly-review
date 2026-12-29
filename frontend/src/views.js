// KOC Monthly Review – the page, as HTML strings (no DOM here, so node can render it in a test).
//
// Written for department heads and management who are not data people:
//   1. the Month and Compare with calendar buttons, the month in big letters and a short legend;
//   2. the written feedback first: "November in 30 seconds", then What went well / What needs work
//      (each with an action) / Data to fix, for the whole company;
//   3. one card per department: the same three lists for the department, its 3-5 headline numbers
//      (kpis.yaml `headline: true`) and everything else under a closed "See details".
// Every number is compared with one other month (last month by default, or the same month last year,
// or any chosen earlier month); there are no averages. All fetched months are in the page, so both
// calendars recompute the page at once. Strictly one month: nothing after the selected month is read.
// The written feedback is the one stored for the selected month (it always compares that month with
// the month before); a month that was never run has none.
// Every number has a ✓ Matches Power BI / ⚠ Not confirmed badge: ✓ only when confirmed independently (a saved
// hand reading of the same query, a different measure that agrees, or a ratio of two ✓ numbers; see verify.md)
// and an ⓘ "how this is counted" tooltip (hover on desktop, tap on mobile).
// The current month so far (D.so_far, "December 2026 – so far") is a separate, numbers-only view:
// compared with the same days of the month before, never judged, no written feedback.
import {
  analyzePeriod, periodValue, STATE_LABELS, segmentPeriod, trustText,
} from "./analysis.js";
import { changeText, compareSentence, exact, fmt, history, onlySentence, per100, reason, sayName, summarySentence } from "./say.js";

export { changeText, fmt };

export const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

// ---------- numbers: say.js fmt (rounded for reading: 1,132 · 44% · ₹84.7 L · 5.6 days); exact values in tooltips ----------

// ---------- months ----------
export function monthInfo(D, b) {
  const key = D.month_keys[b], y = +key.slice(0, 4), m = +key.slice(5, 7);
  const days = new Date(y, m, 0).getDate(), short = MONTHS[m - 1].slice(0, 3);
  const name = `${MONTHS[m - 1]} ${y}`;
  return {
    b, key, name, month: MONTHS[m - 1], short, year: y,
    range: `1–${days} ${short}`,                      // 1–30 Nov
    label: `${name} (1–${days} ${short})`,            // November 2026 (1–30 Nov)
    end: `${days} ${short} ${y}`,                     // 30 Nov 2026
    endShort: `${days} ${short}`,                     // 30 Nov
  };
}
export const monthName = (D, i) => { const k = D.month_keys[i]; return `${MONTHS[+k.slice(5, 7) - 1]} ${k.slice(0, 4)}`; };
const monthShort = (D, i) => MONTHS[+D.month_keys[i].slice(5, 7) - 1].slice(0, 3);
export const reportMonth = D => D.default ? D.default.to : D.month_keys.length - 1;

// a month "has data" when any shown number has a value for it
export function monthHasData(D, i) {
  if (i < 0 || i >= D.month_keys.length) return false;
  return D.depts.some(d => d.kpis.some(k => !k.hidden && periodValue(k, i, i).value != null));
}
// the months that can be picked: the current month so far (when fetched), the report month and every earlier
// month with data, newest first
export function monthOptions(D) {
  const out = [];
  if (D.so_far) out.push({ value: "sofar", label: `${D.so_far.name} – so far`, sofar: true });
  for (let i = reportMonth(D); i >= 0; i--) if (i === reportMonth(D) || monthHasData(D, i)) out.push({ value: i, label: monthName(D, i) });
  return out;
}
// the comparison choices for month b
export function compareOptions(D, b) {
  const out = [];
  out.push({ value: "prev", label: b > 0 ? `Last month (${monthName(D, b - 1)})` : "Last month", disabled: b < 1 });
  out.push({ value: "ly", label: b >= 12 ? `Same month last year (${monthName(D, b - 12)})` : "Same month last year",
    disabled: !monthHasData(D, b - 12) });
  for (let j = b - 1; j >= 0; j--) if (monthHasData(D, j)) out.push({ value: `m:${j}`, label: monthName(D, j) });
  return out;
}
// {mode, custom} for month b; a choice that does not fit the month falls back to last month
export function normalizeCompare(D, b, cmp) {
  const c = cmp || { mode: "prev" };
  if (c.mode === "none") return { mode: "none", custom: null };
  if (c.mode === "ly" && monthHasData(D, b - 12)) return { mode: "ly", custom: null };
  if (c.mode === "custom" && c.custom && c.custom[0] === c.custom[1] && c.custom[1] < b && c.custom[1] >= 0)
    return { mode: "custom", custom: [c.custom[0], c.custom[1]] };
  return { mode: "prev", custom: null };
}
export const compareValue = c => c.mode === "custom" ? `m:${c.custom[0]}` : c.mode;
export function parseCompare(v) {
  if (typeof v === "string" && v.startsWith("m:")) { const j = +v.slice(2); return { mode: "custom", custom: [j, j] }; }
  return { mode: v === "ly" ? "ly" : v === "none" ? "none" : "prev", custom: null };
}
function compareIndex(b, c) { return c.mode === "none" ? -1 : c.mode === "ly" ? b - 12 : c.mode === "custom" ? c.custom[0] : b - 1; }
// "October" (same year as the month) or "October 2025"
function shortName(D, i, b) {
  if (i < 0) return "";
  const n = monthName(D, i);
  return D.month_keys[i].slice(0, 4) === D.month_keys[b].slice(0, 4) ? n.split(" ")[0] : n;
}

// ---------- state words and colours ----------
const cls = st => st === "better" ? "good" : st === "worse" ? "bad" : st === "steady" ? "same"
  : (st === "up" || st === "down" || st === "same") ? "neu" : "none";
const pill = st => `<span class="pill ${cls(st)}"><i></i>${esc(STATE_LABELS[st])}</span>`;
const isSnapshot = k => k.snapshot || k.combine === "last";
// "Jobs in progress at month end" -> "Jobs in progress on 30 Nov"
const kname = (k, M) => k.name.replace(/ at month end$/, ` on ${M.endShort}`);

// the card's sentence: the KPI's own plain sentence against the comparison month (say.js), with its history
const cardSentence = (D, k, r, M, C) => compareSentence(k, r, M.b, D.months_full, C.i >= 0 ? C.i : null);
const lastYearText = (D, k, r, M) => r.ly != null && r.trend && M.b >= 12
  ? `In ${monthName(D, M.b - 12)} it was ${k.format === "percent" ? valueWords(k, r.ly) : fmt(r.ly, k.format)}.` : "";
// "₹80.8 L of ₹1.45 Cr": the two parts of a share, for this month
function partsLine(k, b) {
  const num = k.num ? k.num[b] : null, den = k.den ? k.den[b] : null;
  if (k.format !== "percent" || num == null || den == null) return "";
  return `<div class="tparts">${esc(fmt(num, k.num_format || "number"))} of ${esc(fmt(den, k.den_format || "number"))}</div>`;
}

// ---------- 6-month mini chart (months labelled, the selected month darker) ----------
export function miniBars(D, k, b, st, name) {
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
  return `<svg class="mini" viewBox="0 0 ${W} ${H + 16}" role="img" aria-label="${esc(name || k.name)}, last 6 months">${bars}</svg>`;
}

// ---------- checked badge ----------
// "✓ Matches Power BI", or "⚠ Not yet confirmed" with who is being asked in its tooltip
export function confirmTip(k) {
  const who = k.confirm_owner || "the report owner";
  return k.confirm_question ? `Waiting for ${who} to confirm (${k.confirm_question}).`
    : `Waiting for ${who} to check this number against the Power BI report.`;
}
export function badge(k) {
  if (k.checked) return '<span class="ck ok" title="Checked against the Power BI report">✓ Matches Power BI</span>';
  if (k.recheck) return `<span class="ck no re" title="${esc(k.recheck)}.">⚠ Needs re-check</span>`;
  return `<span class="ck no" title="${esc(confirmTip(k))}">⚠ Not yet confirmed</span>`;
}
// "How is this counted?": the full detail, closed (the one place where report words may appear)
export function howDetails(k, M, d) {
  const how = (k.how || k.tip || k.name).replace(/\{month\}/g, M.month);
  const src = [d && d.report, k.page].filter(Boolean).join(", ");
  const rd = k.reading;
  const basis = /^hand reading/.test(k.basis || "")
    ? (rd ? `someone read ${rd.value} for ${rd.period} off the Power BI report on ${rd.on}` : "someone read the number off the Power BI report")
    : k.basis;
  const byHand = /^hand reading/.test(k.basis || "");
  const read = rd && !byHand && !k.recheck ? ` Hand reading: Power BI showed ${rd.value} for ${rd.period} when read on ${rd.on}.` : "";
  const st = (k.checked ? `Checked: ${basis || "matches the Power BI report"}.`
    : k.recheck ? `${k.recheck}. Someone needs to read it off the Power BI report again.`
    : `Not yet confirmed: ${k.why || "nothing independent to compare with yet"}. ${confirmTip(k)}`) + read;
  return `<details class="how"><summary>How is this counted?</summary><div class="how-b">
    <p>${esc(how)}</p>
    <p><b>Period:</b> ${esc(M.label)}</p>
    ${src ? `<p><b>Source:</b> ${esc(src)} (Power BI)</p>` : ""}
    <p>${esc(st)}</p></div></details>`;
}

// ---------- the card's words ----------
const TIME_WORDS = { days: ["day", "days"], hours: ["hour", "hours"], minutes: ["minute", "minutes"] };
const round1 = x => Math.floor(x * 10 + 0.5) / 10;
const num1 = x => Number.isInteger(x) ? String(x) : x.toFixed(1);
// 0.7 days -> "almost 1 day", 2.1 -> "about 2 days", 1.4 -> "1.4 days", 12.3 -> "12 days"
export function approxTime(x, f) {
  const [one, many] = TIME_WORDS[f] || ["", ""];
  const w = n => `${n} ${n === 1 ? one : many}`;
  if (x >= 10) return w(Math.floor(x + 0.5));
  const n = Math.floor(x), frac = round1(x - n);
  if (frac === 0) return w(n);
  if (frac >= 0.6) return `almost ${w(n + 1)}`;
  if (frac <= 0.2 && n >= 1) return `about ${w(n)}`;
  return `${num1(round1(x))} ${many}`;
}
// the number as the card says it: "6.3 days", "₹426", "5.3 out of every 100 staff", "1,132 walk-ins"
export function valueWords(k, v) {
  if (v == null) return "";
  if (k.format === "percent") return `${per100(v)} ${k.unit || "out of every 100"}`;
  return k.unit && !TIME_WORDS[k.format] && k.format !== "currency" ? `${fmt(v, k.format)} ${k.unit}` : fmt(v, k.format);
}
// the comparison month's number, short: "6.3 days", "₹309", "4.2", "1,040"
const baseWords = (k, v) => k.format === "percent" ? per100(v) : fmt(v, k.format);
// how far apart the two shown numbers are: {dir: up | down | same, diff: "almost 1 day"}
export function difference(k, r) {
  if (r.value == null || r.base == null) return null;
  const f = k.format;
  let a = r.value, b = r.base, diff;
  if (f === "percent") { a = +per100(a); b = +per100(b); }
  else if (TIME_WORDS[f]) { a = round1(a); b = round1(b); }
  else if (fmt(a, f) === fmt(b, f)) b = a;
  const d = Math.abs(a - b);
  if (a === b || d < 1e-9) return { dir: "same", diff: "" };
  if (f === "percent") diff = num1(round1(d));
  else if (TIME_WORDS[f]) diff = approxTime(d, f);
  else diff = fmt(d, f);
  return { dir: a > b ? "up" : "down", diff };
}
export function diffPhrase(k, r) {
  const x = difference(k, r);
  if (!x) return "";
  if (x.dir === "same") return "no change";
  const tpl = k.diff && k.diff[x.dir];
  if (tpl) return tpl.replace("{diff}", x.diff);
  const up = x.dir === "up", f = k.format, unit = k.unit ? ` ${k.unit}` : "";
  if (TIME_WORDS[f]) return `${x.diff} ${up ? "longer" : "shorter"}`;
  if (f === "currency") return `${x.diff} ${up ? "more" : "less"}`;
  if (f === "percent") return `${x.diff} ${up ? "more" : "fewer"} ${k.unit || "out of every 100"}`;
  return `${x.diff} ${up ? "more" : "fewer"}${unit}`;
}
// "Parcels reached customers faster": what happened, in plain words
export function headlineText(k, r, none) {
  if (none || r.value == null || r.base == null) return k.name;
  const kind = (r.state === "steady" || r.state === "same") ? "same" : r.value > r.base ? "up" : r.value < r.base ? "down" : "same";
  if (k.head && k.head[kind]) return k.head[kind];
  const tpl = ((k.say || {})[kind] || "").trim();
  const head = tpl.includes(":") ? tpl.split(":")[0] : "";
  if (head && !head.includes("{") && head.split(/\s+/).length <= 10) return head;
  const Name = sayName(k).replace(/^./, c => c.toUpperCase());
  return kind === "up" ? `${Name} went up` : kind === "down" ? `${Name} went down` : `${Name} stayed about the same`;
}
const meaningOf = (k, M) => (k.meaning || k.tip || "").replace(/\{month\}/g, M.month);

// ---------- one card (a headline number, or a smaller one in the details) ----------
// In this order: the name, what happened (coloured), the number and its unit, what it counts, the comparison
// in words, the last 6 months, why it matters, what to do (only when worse), how it is counted.
function card(D, d, k, r, M, C, small) {
  const none = C.mode === "none", st = none ? "none" : r.state, c = cls(st), name = kname(k, M);
  const judged = ["better", "worse", "steady"].includes(st);
  const head = headlineText(k, r, none);
  const asOf = isSnapshot(k) && r.value != null && name === k.name ? ` <span class="asof">as of ${esc(M.end)}</span>` : "";
  const value = r.value == null ? `<span class="nd">No ${esc(M.name)} data</span>`
    : `<span title="${esc(exact(r.value, k.format))}">${esc(valueWords(k, r.value))}</span>${asOf}`;
  let cmp = "";
  if (!none && r.value != null && r.base != null && C.i >= 0) cmp = `${C.short}: ${baseWords(k, r.base)} · ${diffPhrase(k, r)}`;
  else if (!none) cmp = reason(k, r, M.b, D.months_full, C.i >= 0 ? C.i : null);
  const hist = none || r.value == null ? "" : history(k, r, M.b, D.months_full);
  const ly = none ? "" : lastYearText(D, k, r, M);
  const todo = !none && st === "worse" && k.action ? `<div class="todo"><b>What to do:</b> ${esc(k.action)}</div>` : "";
  return `<div class="tile st-${c}${small ? " small" : ""}">
    <div class="th"><span class="tn">${esc(name)}</span><span class="thr">${none ? "" : pill(st)}${badge(k)}</span></div>
    ${head !== name ? `<div class="hl ${judged ? c : "neu"}">${esc(head)}</div>` : ""}
    <div class="tv">${value}</div>
    ${partsLine(k, M.b)}
    ${meaningOf(k, M) ? `<div class="tm">${esc(meaningOf(k, M))}</div>` : ""}
    ${cmp ? `<div class="tc">${esc(cmp)}</div>` : ""}
    ${hist || ly ? `<div class="tx">${esc([hist, ly].filter(Boolean).join(" "))}</div>` : ""}
    ${small ? "" : miniBars(D, k, M.b, st, name)}
    ${k.matters ? `<div class="why">💡 <b>Why it matters:</b> ${esc(k.matters)}</div>` : ""}
    ${todo}
    ${k.recheck && !k.checked ? `<div class="recheck">⚠ ${esc(k.recheck)}</div>` : ""}
    ${howDetails(k, M, d)}
  </div>`;
}
const tile = (D, d, k, r, M, C) => card(D, d, k, r, M, C, false);
const row = (D, d, k, r, M, C) => card(D, d, k, r, M, C, true);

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

function hkHtml(groups, none = false) {
  const gs = (groups || []).filter(g => g && g.count && !(none && g.key === "no_base"));
  return gs.map(g => `<div class="hkh">${esc(g.title)}${g.owner ? ` <small>${esc(g.owner)}</small>` : ""}</div><ul class="hk">${g.items.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`).join("");
}

// ---------- the written feedback ----------
// the feedback stored for month b: the report month's own, or an earlier run's (format 3 only)
export function feedbackFor(D, b) {
  const key = D.month_keys[b];
  const fb = b === reportMonth(D) ? D.fb : (D.feedback_by_month || {})[key];
  return fb && fb.format >= 3 ? fb : null;
}
// the "No comparison" version of the feedback (format 4 and up), or null
const onlyFb = fb => fb && fb.this_month_only ? fb.this_month_only : null;
function onlyLists(lines, fix) {
  return `<div class="lists two">
    <div class="fl only"><h4>📌 This month</h4>${lines.length ? `<ul>${lines.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : '<div class="muted">No headline numbers this month.</div>'}</div>
    <div class="fl fix"><h4>🧹 Data to fix</h4>${fix.length ? `<ul>${fix.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : '<div class="muted">Nothing to fix.</div>'}</div>
  </div>`;
}
const needText = x => typeof x === "string" ? { text: x, action: "" } : (x || { text: "" });
function threeLists(src, cmpName) {
  const ww = src.went_well || [], nw = (src.needs_work || []).map(needText), fx = src.data_to_fix || [];
  const than = cmpName ? ` than ${cmpName}` : "";
  return `<div class="lists">
    <div class="fl good"><h4>✅ What went well</h4>${ww.length ? `<ul>${ww.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : `<div class="muted">Nothing better${esc(than)}.</div>`}</div>
    <div class="fl bad"><h4>⚠️ What needs work</h4>${nw.length ? `<ul>${nw.map(x => `<li>${esc(x.text)}${x.action ? `<em class="act">${esc(x.action)}</em>` : ""}</li>`).join("")}</ul>` : `<div class="muted">Nothing worse${esc(than)}.</div>`}</div>
    <div class="fl fix"><h4>🧹 Data to fix</h4>${fx.length ? `<ul>${fx.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : '<div class="muted">Nothing to fix.</div>'}</div>
  </div>`;
}
function fbNote(D, b, C, fb) {
  if (C.mode === "prev" || C.mode === "none" || !fb) return "";
  const with_ = fb.compared_with || (b > 0 ? monthName(D, b - 1) : "the month before");
  return `<div class="fbnote">Written feedback compares ${esc(monthName(D, b))} with ${esc(with_)}.</div>`;
}

// A headline number is shown as a headline only when it has a value for the month; with no data (or no
// source yet) it moves to the details, where it says "No <month> data", and the card says why.
export const isHeadline = o => !!o.k.headline && o.r.value != null && !o.k.unavailable;
export const leftOutOfHeadlines = o => !!o.k.headline && !isHeadline(o);

function details(D, d, di, a, M, C, sec, hidden) {
  const parts = [];
  if ((sec.notes || []).length)
    parts.push(`<div class="blk"><h4>Store notes <small>${esc(M.head)}</small></h4><ul class="hk">${sec.notes.map(x => `<li>${esc(x)}</li>`).join("")}</ul></div>`);
  // blocks: the other numbers, tables and charts, in the department's order
  const items = d.kpis.map((k, ki) => ({ k, r: a.kpis[ki] })).filter(o => !isHeadline(o));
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
      const have = g.kpis.filter(o => o.r.value != null || leftOutOfHeadlines(o));   // a moved headline always shows, with why
      if (have.length) { any = true; body.push(`<div class="tiles det">${g.kpis.map(o => row(D, d, o.k, o.r, M, C)).join("")}</div>`); }
    }
    for (const s of g.segs) {
      const t = s.error ? null : segTable(s, M.b);
      if (t) { any = true; body.push(`${g.segs.length > 1 ? `<h5>${esc(s.name)}</h5>` : ""}${s.tip ? `<div class="muted small">${esc(s.tip)}</div>` : ""}${t}`); }
    }
    for (const x of g.bds) {
      const t = x.error ? null : bdList(x, M.b);
      if (t) { any = true; body.push(t); }
    }
    const head = `<h4>${esc(g.title)} <small>${esc(g.kpis.length ? M.head : M.label)}</small></h4><div class="muted small">${esc(g.text)}</div>`;
    if (!any) {
      hidden.push(`${d.name} / ${g.title}`);
      parts.push(`<div class="blk">${head}<div class="nodata">No ${esc(M.name)} data</div></div>`);
    } else parts.push(`<div class="blk">${head}${body.join("")}</div>`);
  }
  const hk = hkHtml(sec.housekeeping, C.mode === "none");
  if (hk) parts.push(`<div class="blk"><h4>All data checks <small>${esc(M.label)}</small></h4><div class="muted small">Records to fix and numbers that can't be compared yet, and why.</div>${hk}</div>`);
  return `<details class="more" id="more${di}"><summary><span>See details</span><small>other numbers, tables and records to fix</small></summary><div class="more-b">${parts.join("")}</div></details>`;
}

// "Data since May 2026 (7 months)": the first month the department's headline numbers have data (all its
// numbers when no headline number has any), up to month b – the same rule as the coverage table
export function dataSince(D, a, b, d) {
  const all = a.kpis.map((r, i) => ({ r, k: d ? d.kpis[i] : {} })).filter(o => o.r.first != null);
  const heads = all.filter(o => o.k.headline);
  const firsts = (heads.length ? heads : all).map(o => o.r.first);
  if (!firsts.length) return `No data up to ${monthName(D, b)}`;
  const f = Math.min(...firsts), n = b - f + 1;
  return n === 1 ? `Data since ${monthName(D, f)} (first month of data)` : `Data since ${monthName(D, f)} (${n} months)`;
}

function deptCard(D, d, di, a, M, C, fb, hidden) {
  const sm = a.summary;
  const sec = fb ? ((fb.sections || {})[d.name] || {}) : {};
  const all = d.kpis.map((k, ki) => ({ k, r: a.kpis[ki] }));
  const heads = all.filter(isHeadline), out = all.filter(leftOutOfHeadlines);
  const none = C.mode === "none";
  const vc = none || !sm.judged ? "none" : sm.worse > sm.better ? "bad" : sm.better > sm.worse ? "good" : "same";
  const tiles = heads.length ? `<div class="tiles">${heads.map(o => tile(D, d, o.k, o.r, M, C)).join("")}</div>`
    : `<div class="nodata">${out.length ? `No headline number has ${esc(M.name)} data.` : "No headline numbers set for this department."}</div>`;
  const leftOut = out.length ? `<div class="muted small">Not in the headlines: ${out.map(o => `${esc(kname(o.k, M))} (${o.k.unavailable ? "no data source yet" : `no ${esc(M.name)} data`})`).join(", ")}. See details.</div>` : "";
  const only = onlyFb(fb), osec = only ? ((only.sections || {})[d.name] || {}) : {};
  const lists = !fb ? `<div class="nofb">No written feedback for ${esc(M.name)}.</div>`
    : none ? (only ? onlyLists(osec.this_month || [], osec.data_to_fix || sec.data_to_fix || []) : `<div class="nofb">No this-month-only feedback for ${esc(M.name)}.</div>`)
    : threeLists(sec, fb.compared_with);
  const verdict = none ? `This month only<small>no comparison</small>`
    : `${esc(sm.verdict)}<small>${esc(summarySentence(sm, C.name))}</small>`;
  return `<section class="card dept" id="d${di}">
    <div class="dh"><div><h2>${esc(d.name)}</h2><div class="since">${esc(dataSince(D, a, M.b, d))}</div><div class="muted">${esc(M.head)}${d.owner ? ` · ${esc(d.owner)}` : ""}</div></div>
      <div class="dv ${vc}">${verdict}</div></div>
    ${d.error ? `<div class="notice bad">This report could not be read this month.</div>` : ""}
    ${lists}
    <h3 class="sub">Headline numbers <small>${esc(M.head)}</small></h3>
    ${tiles}
    ${leftOut}
    ${details(D, d, di, a, M, C, none ? { ...sec, ...Object.fromEntries(["notes", "housekeeping", "data_to_fix"].filter(k => osec[k]).map(k => [k, osec[k]])) } : sec, hidden)}
  </section>`;
}

// ---------- the month pickers: two calendar buttons (no dropdowns), filled in by main.js ----------
// "📅 November 2026" and "vs 📅 October 2026"; each opens a popover calendar (monthCalendar /
// compareCalendar below build its HTML). Printed, only the plain sentence shows.
function picker(D, b, C) {
  if (b === "sofar") {
    const S = D.so_far;
    const line = `${S.name} so far (${S.range}) compared with the same days of ${S.prev_name} (${S.prev_range})`;
    return `<div class="pick" id="pick">
    <div class="pick-btns">
      <button type="button" class="cal-btn" id="calMonth" data-cal="month" aria-haspopup="dialog" aria-expanded="false" aria-label="Month: ${esc(S.name)} so far. Choose a month">📅 ${esc(S.name)} <span class="sofar-tag">so far</span></button>
      <button type="button" class="cal-btn cmp" id="calCompare" disabled aria-label="Compared with the same days of ${esc(S.prev_name)}">vs 📅 same days of ${esc(S.prev_name)}</button>
    </div>
    <div class="pick-now">Showing ${esc(line)}</div>
    <div class="pick-print">${esc(line)}</div>
    <div class="cal-back" aria-hidden="true"></div>
    <div class="cal-pop" id="calPop" role="dialog" hidden></div>
  </div>`;
  }
  const mn = monthName(D, b), none = C.mode === "none", cn = C.i >= 0 ? C.name : "the month before";
  const label = none ? "No comparison" : cn;
  const now = none ? `${mn} on its own, with no comparison` : `${mn} compared with ${cn}`;
  return `<div class="pick" id="pick">
    <div class="pick-btns">
      <button type="button" class="cal-btn" id="calMonth" data-cal="month" aria-haspopup="dialog" aria-expanded="false" aria-label="Month: ${esc(mn)}. Choose a month">📅 ${esc(mn)}</button>
      <button type="button" class="cal-btn cmp${none ? " off" : ""}" id="calCompare" data-cal="compare" aria-haspopup="dialog" aria-expanded="false"${none || C.i >= 0 || b > 0 ? "" : " disabled"} aria-label="${none ? "No comparison" : `Compared with ${esc(cn)}`}. Choose a month to compare with">vs 📅 ${esc(label)}</button>
    </div>
    <div class="pick-now">Showing ${esc(now)}</div>
    <div class="pick-print">${esc(none ? `${mn}, no comparison` : now)}</div>
    <div class="cal-back" aria-hidden="true"></div>
    <div class="cal-pop" id="calPop" role="dialog" hidden></div>
  </div>`;
}

const keyOf = (y, m) => `${y}-${String(m).padStart(2, "0")}`;
// the first and last year the Month calendar can show: the first month with data, up to the report month
// (or the current month so far)
export function calendarYears(D) {
  const rep = reportMonth(D);
  let first = rep;
  for (let i = 0; i <= rep; i++) if (monthHasData(D, i)) { first = i; break; }
  const last = D.so_far ? D.so_far.month : D.month_keys[rep];
  return { first: +D.month_keys[first].slice(0, 4), last: +last.slice(0, 4) };
}
// one tile per month of year y: {key, label, i (month index or "sofar"), enabled, why, sofar}
export function monthTiles(D, y) {
  const rep = reportMonth(D), lastKey = D.so_far ? D.so_far.month : D.month_keys[rep];
  const out = [];
  for (let m = 1; m <= 12; m++) {
    const key = keyOf(y, m), name = `${MONTHS[m - 1]} ${y}`, i = D.month_keys.indexOf(key);
    if (D.so_far && key === D.so_far.month) { out.push({ key, m, name, i: "sofar", enabled: true, sofar: true, why: "" }); continue; }
    if (key > lastKey) { out.push({ key, m, name, i: -1, enabled: false, why: "future month" }); continue; }
    const ok = i >= 0 && i <= rep && (i === rep || monthHasData(D, i));
    out.push({ key, m, name, i: ok ? i : -1, enabled: ok, why: ok ? "" : "no data" });
  }
  return out;
}
const yearHead = (y, yrs, kind) => `<div class="cal-head">
    <button type="button" class="cal-yr" data-year="${y - 1}" data-for="${kind}" aria-label="Previous year, ${y - 1}"${y - 1 < yrs.first ? " disabled" : ""}>◀</button>
    <b class="cal-y" aria-live="polite">${y}</b>
    <button type="button" class="cal-yr" data-year="${y + 1}" data-for="${kind}" aria-label="Next year, ${y + 1}"${y + 1 > yrs.last ? " disabled" : ""}>▶</button>
  </div>`;
function calTile(t, cls, label, attrs) {
  const dis = !t.enabled;
  return `<button type="button" class="cal-t${cls}" role="gridcell" ${attrs} tabindex="-1"${dis ? ' aria-disabled="true" disabled' : ""} aria-label="${esc(label)}">${MONTHS[t.m - 1].slice(0, 3)}${t.sofar ? '<span class="sofar-tag">so far</span>' : ""}</button>`;
}
// The Month calendar for year y; `sel` is the selected month index or "sofar"
export function monthCalendar(D, sel, y) {
  const yrs = calendarYears(D);
  y = Math.min(Math.max(y, yrs.first), yrs.last);
  const tiles = monthTiles(D, y).map(t => {
    const on = t.enabled && t.i === sel;
    const label = `${t.name}${t.sofar ? " so far" : ""}${on ? ", selected" : ""}${t.enabled ? "" : `, ${t.why}, not available`}`;
    return calTile(t, on ? " sel" : "", label, `data-pick="month" data-i="${t.i}" aria-selected="${on}"`);
  }).join("");
  return `<div class="cal" data-kind="month" data-year="${y}" aria-label="Choose a month">${yearHead(y, yrs, "month")}
    <div class="cal-grid" role="grid">${tiles}</div></div>`;
}
// The Compare calendar for month b: quick buttons, then the months before b (b outlined, the compare
// month filled with the second colour)
export function compareCalendar(D, b, C, y) {
  const yrs = { first: calendarYears(D).first, last: +D.month_keys[b].slice(0, 4) };
  y = Math.min(Math.max(y, yrs.first), yrs.last);
  const prevOk = b >= 1, lyOk = monthHasData(D, b - 12);
  const quick = `<div class="cal-quick">
    <button type="button" class="cal-q${C.mode === "prev" ? " on" : ""}" data-pick="prev" aria-pressed="${C.mode === "prev"}"${prevOk ? "" : " disabled"}>Last month${prevOk ? ` <small>${esc(monthName(D, b - 1))}</small>` : ""}</button>
    <button type="button" class="cal-q${C.mode === "ly" ? " on" : ""}" data-pick="ly" aria-pressed="${C.mode === "ly"}"${lyOk ? "" : ' disabled aria-disabled="true"'}>Same month last year <small>${b >= 12 ? esc(monthName(D, b - 12)) : ""}${lyOk ? "" : " – no data"}</small></button>
    <button type="button" class="cal-q${C.mode === "none" ? " on" : ""}" data-pick="none" aria-pressed="${C.mode === "none"}">No comparison <small>this month only</small></button>
  </div>`;
  const tiles = monthTiles(D, y).map(t => {
    const isSel = t.i === b;
    const ok = t.enabled && typeof t.i === "number" && t.i < b && monthHasData(D, t.i);
    const on = ok && t.i === C.i;
    const tt = { ...t, enabled: ok };
    const why = isSel ? "the selected month" : t.i === "sofar" || (typeof t.i === "number" && t.i >= b) || t.key > D.month_keys[b] ? "not before the selected month" : "no data";
    const label = `${t.name}${on ? ", compared with" : ""}${ok ? "" : `, ${why}, not available`}`;
    return calTile(tt, (on ? " cmp" : "") + (isSel ? " ref" : ""), label, `data-pick="compare" data-i="${t.i}" aria-selected="${on}"`);
  }).join("");
  return `<div class="cal" data-kind="compare" data-year="${y}" aria-label="Choose a month to compare with">${quick}${yearHead(y, yrs, "compare")}
    <div class="cal-grid" role="grid">${tiles}</div></div>`;
}

// "Report for November 2026 (1–30 Nov)" / "Generated 26 Dec 2026 · Covers the last complete month"
export function reportTitle(M) { return `Report for ${M.label}`; }
export function generatedLine(D, M) {
  let when = "Generated automatically";
  if (D.generated_on) {
    const [y, m, d] = D.generated_on.split("-").map(Number);
    when = `Generated ${d} ${MONTHS[m - 1].slice(0, 3)} ${y}`;
  }
  const cover = !D.last_complete || M.key === D.last_complete ? "Covers the last complete month" : "Covers an earlier month";
  return `${when} · ${cover}`;
}
// "40 of 87 numbers match Power BI" (the run's real counts)
export function checkedLine(D, R) {
  if (D.checked) return trustText({ verified: D.checked[0], kpis: D.checked[1] });
  return R && R.trust ? trustText(R.trust) : "";
}

// ---------- the current month so far: numbers only, never judged ----------
function soFarTile(k, v, S, M) {
  const cur = v ? v[0] : null, prev = v ? v[1] : null, snap = isSnapshot(k), name = kname(k, M);
  const ch = cur != null && prev != null && prev !== 0 ? changeText((cur - prev) / Math.abs(prev) * 100) : "";
  const vs = snap ? "This is today's figure, so there is nothing earlier to set it against."
    : `It was ${fmt(prev, k.format)} in the same days of ${S.prev_name}, ${S.prev_range}.`;
  return `<div class="tile st-neu">
    <div class="th"><span class="tn">${esc(name)}</span></div>
    <div class="tv">${cur == null ? `<span class="nd">No data yet</span>` : esc(fmt(cur, k.format))} ${snap && cur != null ? `<span class="asof">as of ${esc(S.as_of)}</span>` : ""}</div>
    ${k.tip ? `<div class="tm">${esc(k.tip)}</div>` : ""}
    <div class="tc neu">${esc(vs)}${ch ? ` <span class="chg neu">${esc(ch)}</span>` : ""}</div>
  </div>`;
}
function soFarRow(k, v, S, M) {
  const cur = v ? v[0] : null, prev = v ? v[1] : null, snap = isSnapshot(k);
  const ch = cur != null && prev != null && prev !== 0 ? changeText((cur - prev) / Math.abs(prev) * 100) : "";
  return `<div class="nrow">
    <div class="nn"><b>${esc(kname(k, M))}</b>${k.tip ? `<div class="muted">${esc(k.tip)}</div>` : ""}</div>
    <div class="nv">${cur == null ? '<span class="nd">No data yet</span>' : esc(fmt(cur, k.format)) + (snap ? ` <span class="asof">as of ${esc(S.as_of)}</span>` : "")}
      <div class="muted">${snap ? "Today's figure" : `It was ${esc(fmt(prev, k.format))} in ${esc(S.prev_range)}${ch ? " · " + esc(ch) : ""}`}</div></div>
    <div class="ns"></div>
  </div>`;
}
// a draft (synced, not approved yet): a banner on every view and in the PDF
const MON3 = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function draftBanner(D) {
  if (!D.draft) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2})/.exec(D.draft.synced_at || "");
  const when = m ? ` · synced ${+m[3]} ${MON3[+m[2] - 1]} ${m[1]}, ${m[4]}` : "";
  return `<div class="draft-banner" role="note"><b>DRAFT – not approved</b>${esc(when)}. Numbers may still change: not for sharing until an admin approves it.</div>`;
}

export function renderSoFar(D) {
  const S = D.so_far;
  const [y, m] = S.month.split("-").map(Number);
  const M = { b: "sofar", key: S.month, name: S.name, month: MONTHS[m - 1], short: MONTHS[m - 1].slice(0, 3), year: y,
    range: S.range, label: `${S.name} so far (${S.range})`, end: S.as_of, endShort: S.as_of };
  const C = { mode: "prev", custom: null, i: -1, name: `the same days of ${S.prev_name} (${S.prev_range})`, short: S.prev_name };
  const banner = `${S.name} so far (${S.range}) – incomplete, not judged`;
  const depts = D.depts.map((d, di) => {
    const items = d.kpis.map(k => ({ k, v: (S.values || {})[`${d.name}/${k.key}`] })).filter(o => o.v);
    if (!items.length) return "";
    const heads = items.filter(o => o.k.headline), rest = items.filter(o => !o.k.headline);
    return `<section class="card dept" id="d${di}">
      <div class="dh"><div><h2>${esc(d.name)}</h2><div class="muted">${esc(M.label)} · vs ${esc(C.name)}${d.owner ? ` · ${esc(d.owner)}` : ""}</div></div>
        <div class="dv none">Not judged<small>the month is not over</small></div></div>
      ${heads.length ? `<h3 class="sub">Headline numbers <small>${esc(M.label)}</small></h3><div class="tiles">${heads.map(o => soFarTile(o.k, o.v, S, M)).join("")}</div>` : ""}
      ${rest.length ? `<details class="more" id="more${di}"><summary><span>See details</span><small>other numbers</small></summary><div class="more-b"><div class="blk"><div class="nlist">${rest.map(o => soFarRow(o.k, o.v, S, M)).join("")}</div></div></div></details>` : ""}
    </section>`;
  }).join("");
  const html = `${draftBanner(D)}${picker(D, "sofar", C)}
  <div class="notice sofar" id="sofar-banner"><b>${esc(banner)}</b></div>
  <header class="hero sofar-hero" id="top">
    <div class="eb">King of Cards · Month so far</div>
    <h1>${esc(S.name)} so far (${esc(S.range)})</h1>
    <div class="hsub">Next to the same days of ${esc(S.prev_name)} (${esc(S.prev_range)}) · numbers as of ${esc(S.as_of)}</div>
    <ul class="legend">
      <li>The month is not over, so nothing is judged: no Better / Worse, no 6-month high or low and no written feedback.</li>
      <li>Today's values (such as jobs waiting for approval) say "as of ${esc(S.as_of)}". Tables and breakdowns cover complete months only.</li>
      <li>The report for the last complete month: pick ${esc(monthName(D, reportMonth(D)))} in the Month list.</li>
    </ul>
  </header>
  ${depts}
  <footer class="foot">Numbers from Power BI, ${esc(M.label)}. Not saved in the history.</footer>`;
  return { html, hidden: [], month: M, compare: C, analysis: null, feedback: null, soFar: true };
}

// ---------- the page ----------
// opts.month: the month index (default: the report month), or "sofar" for the current month so far;
// opts.compare: {mode: prev | ly | custom, custom: [j, j]}
export function renderPage(D, opts = {}) {
  if (opts.month === "sofar" && D.so_far) return renderSoFar(D);
  const rep = reportMonth(D);
  const b = Math.min(typeof opts.month === "number" ? opts.month : rep, rep);
  const cmp = normalizeCompare(D, b, opts.compare);
  const ci = compareIndex(b, cmp);
  const none = cmp.mode === "none";
  const C = { ...cmp, i: ci, name: none ? null : ci >= 0 ? monthName(D, ci) : "the month before",
    short: none ? null : ci >= 0 ? shortName(D, ci, b) : "the month before" };
  const M = monthInfo(D, b);
  M.head = none ? `${M.label} · no comparison` : `${M.label} · compared with ${C.name}`;
  const R = analyzePeriod(D, b, b, cmp.mode, cmp.custom);
  const fb = feedbackFor(D, b);
  const hidden = [];
  const only = onlyFb(fb);
  const onlyFix = only ? only.data_to_fix || fb.data_to_fix || [] : [];
  const thirty = !fb ? [] : none ? (only ? only.in_30_seconds || [] : [])
    : ((fb.in_30_seconds || []).length ? fb.in_30_seconds : [fb.overall_summary].filter(Boolean));
  const problems = b === rep && (D.problems || []).length
    ? `<div class="notice bad"><b>Some numbers could not be read this month</b>, so they are left out:<ul>${D.problems.map(p => `<li>${esc(p)}</li>`).join("")}</ul></div>` : "";
  const depts = D.depts.map((d, di) => deptCard(D, d, di, R.depts[di], M, C, fb, hidden)).join("");
  const sm = R.summary;
  const thirtyHtml = `<h3 class="sub">${esc(M.month)} in 30 seconds</h3>${thirty.length ? `<ul class="thirty">${thirty.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}`;
  const company = !fb ? `<div class="nofb">No written feedback for ${esc(M.name)}.</div>`
    : none ? (only ? `${thirtyHtml}<div class="lists one"><div class="fl fix"><h4>🧹 Data to fix</h4>${onlyFix.length ? `<ul>${onlyFix.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : '<div class="muted">Nothing to fix.</div>'}</div></div>`
      : `<div class="nofb">No this-month-only feedback for ${esc(M.name)}: it was written before this option existed.</div>`)
    : `${fbNote(D, b, C, fb)}${thirtyHtml}${threeLists(fb, fb.compared_with)}`;
  const legend = none ? `
      <li>${esc(M.name)} on its own: each card shows the month's number, what it means and the last 6 months. Nothing is marked better or worse.</li>`
    : `
      <li>${esc(summarySentence(sm, C.name))}</li>
      <li><span class="pill good"><i></i>Better</span> <span class="pill same"><i></i>About the same</span> <span class="pill bad"><i></i>Worse</span> <span class="pill neu"><i></i>More / Less</span> grey for numbers that are not judged, like shipments.</li>`;
  const html = `${draftBanner(D)}${problems}
  ${picker(D, b, C)}
  <header class="hero" id="top">
    ${D.pilot ? '<span class="pilot">Pilot – numbers being checked</span>' : ""}
    <div class="eb">King of Cards · Monthly review</div>
    <h1>${esc(reportTitle(M))}</h1>
    <div class="hgen">${esc(generatedLine(D, M))}</div>
    <div class="hsub">${none ? "No comparison: this month only" : `Compared with ${esc(C.name)}`}</div>
    ${checkedLine(D, R) ? `<div class="hchk"><span class="ck ok">✓</span> ${esc(checkedLine(D, R))}</div>` : ""}
    <ul class="legend">${legend}
      <li>The small bars show the 6 months up to ${esc(M.month)}. The darker bar is ${esc(M.month)}.</li>
      <li><span class="ck ok">✓ Matches Power BI</span> = checked against the Power BI report. <span class="ck no">⚠ Not yet confirmed</span> = not checked yet: point at it to see who is being asked. Open “How is this counted?” under any number for the full detail.</li>
      <li class="noprint"><a class="link" data-go="help">New here? Read the 1-minute help.</a></li>
    </ul>
  </header>
  <section class="card mt" id="feedback"><h2 class="ct">Written feedback <small>${esc(M.head)}</small></h2>${company}</section>
  ${depts}
  ${appendix(D, M)}
  <footer class="foot">Numbers from Power BI, ${esc(M.head)}. ${fb ? `Written feedback by ${esc(fb.source === "rules" || !fb.source ? "the built-in rules" : fb.source)}.` : ""} Numbers are rounded for reading: hover over a number for the exact value.
    <a class="link" data-go="sources">Where the numbers come from (for the data team)</a></footer>`;
  return { html, hidden, month: M, compare: C, analysis: R, feedback: fb };
}

// ---------- printed only: the Store Sales branch and staff tables ----------
export function appendix(D, M) {
  const d = D.depts.find(x => x.name === "Store Sales");
  if (!d) return "";
  const segs = (d.segments || []).filter(s => !s.error && (s.people || s.block === "Branches"));
  const parts = segs.map(s => { const t = segTable(s, M.b); return t ? `<h3 class="sub">${esc(s.people ? "Staff" : "Branches")} <small>${esc(M.label)}</small></h3>${t}` : ""; }).filter(Boolean);
  return parts.length ? `<section class="card appendix"><h2 class="ct">Appendix: Store Sales branches and staff</h2>${parts.join("")}</section>` : "";
}

// ---------- help: what the page's words mean (at most 8 lines) ----------
export const HELP = [
  ["Better / About the same / Worse", "each number is set against another month. Green is better for the business, red is worse, grey is about the same or not judged (like the number of parcels)."],
  ["Month and Compare with", "the first 📅 button picks the month to show; the second picks the month to set it against: last month, the same month last year or any earlier month. Pick “No comparison” to see the month on its own."],
  ["Data since", "the first month we have figures for that department."],
  ["Not yet confirmed", "nobody has checked this number against the Power BI report yet. Point at the tag to see who is being asked."],
  ["Data to fix", "records someone needs to correct. Each line says who should fix it and what to do."],
  ["How is this counted?", "Open it under any number to see exactly what it counts, for which dates and where it comes from."],
  ["Which month", "the report covers the last complete month. The month still running shows as “so far” and is never judged."],
  ["Print or save as PDF", "gives a short version for management: the summary, each department's headline numbers and the store tables."],
];
export function renderHelp() {
  return `<section class="card help" id="top"><h2 class="ct">Help: reading this report</h2>
    <ul class="helpl">${HELP.map(([h, x]) => `<li><b>${esc(h)}${h.endsWith("?") ? "" : ":"}</b> ${esc(x)}</li>`).join("")}</ul>
    <a class="link" data-go="page">← Back to the review</a></section>`;
}

// ---------- every number the page shows ----------
// For month b and comparison cmp: each number's value for b and for the comparison month (what its card
// shows when that month is picked), a share's "out of every 100" and its two parts, the ▲ / ▼ change, the
// same month last year, the months in "the highest in 25 months", the table cells for both months and the
// summary counts – all through fmt. tests/test_plain_language.py checks every number in every sentence
// against this list.
export function displayedValues(D, b, cmp) {
  const c = normalizeCompare(D, b, cmp), ci = compareIndex(b, c), R = analyzePeriod(D, b, b, c.mode, c.custom);
  const out = new Set();
  const add = x => { if (x != null && x !== "" && x !== "—") out.add(String(x)); };
  const months = [b, ci].filter(i => i >= 0);
  D.depts.forEach((d, di) => {
    d.kpis.forEach((k, ki) => {
      const r = R.depts[di].kpis[ki];
      for (const i of months) {
        const v = periodValue(k, i, i).value;
        add(fmt(v, k.format));
        if (k.format === "percent" && v != null) add(fmt(v, k.format).replace("%", ""));
        if (k.num && k.num[i] != null) add(fmt(k.num[i], k.num_format || "number"));
        if (k.den && k.den[i] != null) add(fmt(k.den[i], k.den_format || "number"));
      }
      if (r.ly != null) add(fmt(r.ly, k.format));
      if (r.trend && r.base != null) add(changeText(r.delta_pct).replace(/^[▲▼] /, ""));
      const x = difference(k, r);
      if (x && x.diff) { add(x.diff); add(x.diff.replace(/^(almost|about) /, "")); add(x.diff.split(" ")[x.diff.startsWith("al") ? 1 : 0]); }
      if (k.format === "percent" && r.base != null) add(per100(r.base));
      if (r.record) add(r.record.months);
    });
    (d.segments || []).forEach(sg => months.forEach(i => segmentPeriod(sg, i, i).forEach(row =>
      row.values.forEach((v, j) => { add(fmt(v, sg.columns[j].format)); if (sg.columns[j].format === "percent" && v != null) add(fmt(v, "percent").replace("%", "")); }))));
    (d.breakdowns || []).forEach(x => x.rows.forEach(([i, , v]) => { if (months.includes(i)) add(fmt(v, x.format)); }));
  });
  const sm = R.summary;
  if (c.mode !== "none") [sm.better, sm.steady, sm.worse, sm.judged].forEach(add);
  return [...out];
}

// ---------- "where the numbers come from" (for the data team) ----------
export function renderSources(D, opts = {}) {
  const b = Math.min(typeof opts.month === "number" ? opts.month : reportMonth(D), reportMonth(D));
  const c = normalizeCompare(D, b, opts.compare);
  const M = monthInfo(D, b), R = analyzePeriod(D, b, b, c.mode, c.custom);
  const secs = D.depts.map((d, di) => {
    const rows = d.kpis.map((k, ki) => {
      const r = R.depts[di].kpis[ki], s = k.src || {};
      return `<tr><td>${esc(k.name)} ${badge(k)}<div class="muted small">${esc(k.checked ? k.basis || "" : k.why || "")}</div></td><td>${esc(k.page || "")}</td><td><code>${esc(s.detail || "—")}</code>${(s.filters || []).length ? `<div class="muted small">where ${esc(s.filters.join(" and "))}</div>` : ""}</td><td>${esc(s.date_column || (k.snapshot ? "today's value" : "—"))}</td><td>${pill(r.state)}</td></tr>`;
    }).join("");
    return `<section class="card mt"><h3 class="ct">${esc(d.name)} <small>${esc(d.report)}</small></h3><div class="tw"><table class="st src"><thead><tr><th>Number</th><th>Report page</th><th>Source</th><th>Date column</th><th>${esc(M.short)}</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
  }).join("");
  return `<section class="card"><h2 class="ct">Where the numbers come from <small>for the data team · ${esc(M.label)}</small></h2>
    <p class="muted">Each number's Power BI report page, measure or column, filters and date column. Generated ${esc(D.generated)}.</p>
    <a class="link" data-go="page">← Back to the review</a></section>${secs}`;
}
