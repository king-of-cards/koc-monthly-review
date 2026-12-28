// KOC Monthly Review dashboard (browser side): load the data, show loading / empty / error states,
// render the page (views.js), and wire the Month / Compare with calendar pickers, the sidebar, printing and the theme.
// Both calendars recompute the page from the data embedded in it; nothing is fetched again.
// In production the backend replaces the __KOC_DATA__ placeholder in index.html with the data object
// (backend/src/koc_review/analysis/dashboard.py). In dev (npm run dev) the bundled sample data is used:
// real structure, random numbers.
import "./styles.css";
import { esc, renderHelp, renderPage, renderSources, reportMonth, parseCompare, monthCalendar, compareCalendar, normalizeCompare } from "./views.js";

const $ = s => document.querySelector(s);
const view = $("#view");

function showState(kind, title, text) {
  view.innerHTML = `<div class="state ${kind}"><div class="state-i">${kind === "error" ? "!" : kind === "empty" ? "–" : ""}</div>
    <h2>${esc(title)}</h2><p>${esc(text)}</p></div>`;
}

async function loadData() {
  const raw = document.getElementById("data").textContent.trim();
  if (raw && raw !== "__KOC_DATA__") return JSON.parse(raw);
  if (import.meta.env.DEV) return (await import("./sample-data.json")).default;
  return null;
}

let D = null, page = "page";
let sel = { month: null, compare: { mode: "prev", custom: null } };   // default: report month vs last month

function renderNav(R) {
  $("#nav1").innerHTML = `<a data-go="page" data-to="top" class="${page === "page" ? "on" : ""}"><span class="ic">◎</span>Summary</a>`
    + `<a data-go="help" data-to="top" class="${page === "help" ? "on" : ""}"><span class="ic">?</span>Help</a>`;
  $("#nav2").innerHTML = D.depts.map((d, di) => {
    if (!R) return `<a data-go="page" data-to="d${di}" title="Not judged"><span class="dot none"></span>${esc(d.name)}</a>`;
    const sm = R.depts[di].summary;
    const c = !sm.judged ? "none" : sm.worse > sm.better ? "bad" : sm.better > sm.worse ? "good" : "same";
    return `<a data-go="page" data-to="d${di}" title="${esc(sm.verdict)}"><span class="dot ${c}"></span>${esc(d.name)}</a>`;
  }).join("");
}

function render() {
  if (page === "sources") {
    view.innerHTML = renderSources(D, sel);
  } else if (page === "help") {
    view.innerHTML = renderHelp();
    renderNav(null);
  } else {
    const out = renderPage(D, sel);
    cal.kind = null;
    document.body.classList.remove("cal-open");
    view.innerHTML = out.html;
    sel = { month: out.month.b, compare: out.soFar ? sel.compare : { mode: out.compare.mode, custom: out.compare.custom } };
    renderNav(out.analysis);
    $("#mname").textContent = out.soFar ? `${out.month.name} so far` : out.month.name;
    $("#mrange").textContent = out.soFar ? `${out.month.range} · not judged` : `${out.month.range} ${out.month.year} · ${out.compare.mode === "none" ? "no comparison" : `vs ${out.compare.name}`}`;
    document.title = out.soFar ? `KOC Monthly Review – ${out.month.name} so far` : `KOC Monthly Review – ${out.month.name}${out.compare.mode === "none" ? "" : ` vs ${out.compare.name}`}`;
    window.__koc = { hidden: out.hidden, month: out.month.key, compare: out.compare.name };   // for the headless checks
  }
}

function go(target, anchor) {
  if (target !== page) { page = target; render(); }
  const el = anchor && document.getElementById(anchor);
  if (el) el.scrollIntoView({ behavior: "smooth", block: "start" }); else window.scrollTo(0, 0);
  document.body.classList.remove("nav-open");
}

document.addEventListener("click", e => {
  const g = e.target.closest("[data-go]");
  if (g) { e.preventDefault(); go(g.dataset.go, g.dataset.to); return; }
  if (e.target.closest("#menu")) document.body.classList.toggle("nav-open");
  // ⓘ "how this is counted": tap to open (phones have no hover), tap again or elsewhere to close
  const hw = e.target.closest(".hw");
  document.querySelectorAll(".hw.open").forEach(x => { if (x !== hw) x.classList.remove("open"); });
  if (hw) hw.classList.toggle("open");
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape") document.querySelectorAll(".hw.open").forEach(x => x.classList.remove("open"));
  else if ((e.key === "Enter" || e.key === " ") && e.target.classList && e.target.classList.contains("hw")) {
    e.preventDefault(); e.target.classList.toggle("open");
  }
});

// ---------- the Month and Compare with calendars ----------
// Hover (mouse) or click / tap / Enter / Space opens a popover under the button; it stays open while the
// pointer is over the button or the calendar and closes on leaving, Esc, a click outside or a pick.
// Arrow keys move between month tiles, Enter picks. Under 640px it opens as a bottom sheet.
const cal = { kind: null, year: null, hoverAt: 0, timer: null };
const popEl = () => $("#calPop");
const btnOf = kind => $(kind === "month" ? "#calMonth" : "#calCompare");
const yearOf = i => +D.month_keys[i].slice(0, 4);

function drawCal() {
  const pop = popEl();
  if (!pop || !cal.kind) return;
  const b = typeof sel.month === "number" ? sel.month : reportMonth(D);
  if (cal.kind === "month") pop.innerHTML = monthCalendar(D, sel.month, cal.year);
  else {
    const c = normalizeCompare(D, b, sel.compare);
    const ci = c.mode === "none" ? -1 : c.mode === "ly" ? b - 12 : c.mode === "custom" ? c.custom[0] : b - 1;
    pop.innerHTML = compareCalendar(D, b, { ...c, i: ci }, cal.year);
  }
  cal.year = +pop.querySelector(".cal").dataset.year;
}
function openCal(kind, { focus = false, hover = false } = {}) {
  const btn = btnOf(kind), pop = popEl();
  if (!btn || btn.disabled || !pop) return;
  clearTimeout(cal.timer);
  if (cal.kind !== kind) {
    const b = typeof sel.month === "number" ? sel.month : null;
    const c = b != null ? normalizeCompare(D, b, sel.compare) : null;
    const ci = c ? (c.mode === "none" ? -1 : c.mode === "ly" ? b - 12 : c.mode === "custom" ? c.custom[0] : b - 1) : null;
    cal.year = kind === "month" ? (sel.month === "sofar" ? +D.so_far.month.slice(0, 4) : yearOf(b))
      : yearOf(ci != null && ci >= 0 ? ci : b);
  }
  cal.kind = kind;
  if (hover) cal.hoverAt = Date.now();
  drawCal();
  pop.hidden = false;
  pop.dataset.kind = kind;
  pop.setAttribute("aria-label", kind === "month" ? "Choose a month" : "Choose a month to compare with");
  document.querySelectorAll(".cal-btn").forEach(x => x.setAttribute("aria-expanded", String(x === btn)));
  pop.style.left = `${btn.offsetLeft}px`;
  document.body.classList.add("cal-open");
  if (focus) focusTile();
}
function closeCal(returnFocus = false) {
  clearTimeout(cal.timer);
  const pop = popEl(), kind = cal.kind;
  cal.kind = null;
  if (pop) { pop.hidden = true; pop.innerHTML = ""; }
  document.querySelectorAll(".cal-btn").forEach(x => x.setAttribute("aria-expanded", "false"));
  document.body.classList.remove("cal-open");
  if (returnFocus && kind && btnOf(kind)) btnOf(kind).focus();
}
function focusTile(dir) {
  const tiles = [...popEl().querySelectorAll(".cal-t")];
  const ok = tiles.filter(t => !t.disabled);
  if (!ok.length) { const q = popEl().querySelector(".cal-q:not([disabled]), .cal-yr:not([disabled])"); if (q) q.focus(); return; }
  const cur = tiles.indexOf(document.activeElement);
  let target;
  if (cur < 0 || !dir) target = popEl().querySelector(".cal-t.sel:not([disabled]), .cal-t.cmp:not([disabled])") || ok[ok.length - 1];
  else {
    for (let i = cur + dir; i >= 0 && i < tiles.length; i += dir) if (!tiles[i].disabled) { target = tiles[i]; break; }
    target = target || tiles[cur];
  }
  tiles.forEach(t => t.setAttribute("tabindex", t === target ? "0" : "-1"));
  target.focus();
}
function pick(el) {
  const what = el.dataset.pick;
  if (what === "month") {
    const i = el.dataset.i === "sofar" ? "sofar" : +el.dataset.i;
    sel = { ...sel, month: i };
    if (typeof i === "number") sel.compare = normalizeCompare(D, i, sel.compare);   // an invalid compare month -> last month
  } else if (what === "prev" || what === "ly" || what === "none") sel = { ...sel, compare: parseCompare(what) };
  else if (what === "compare") {
    const j = +el.dataset.i, b = sel.month;
    sel = { ...sel, compare: j === b - 1 ? parseCompare("prev") : parseCompare(`m:${j}`) };
  }
  const kind = cal.kind;
  closeCal();
  render();
  if (kind && btnOf(kind)) btnOf(kind).focus();
}
const scheduleClose = () => { clearTimeout(cal.timer); cal.timer = setTimeout(() => closeCal(), 250); };
const overCal = t => t && t.closest && (t.closest(".cal-btn") || t.closest("#calPop"));
document.addEventListener("pointerover", e => {
  if (e.pointerType !== "mouse") return;
  const btn = e.target.closest && e.target.closest(".cal-btn");
  if (btn && !btn.disabled && !matchMedia("(max-width: 639px)").matches) { openCal(btn.dataset.cal, { hover: true }); return; }
  if (cal.kind && overCal(e.target)) clearTimeout(cal.timer);
});
document.addEventListener("pointerout", e => {
  if (e.pointerType !== "mouse" || !cal.kind || matchMedia("(max-width: 639px)").matches) return;
  if (overCal(e.target) && !overCal(e.relatedTarget)) scheduleClose();
});
document.addEventListener("click", e => {
  const btn = e.target.closest(".cal-btn");
  if (btn) {
    // a click right after hover-opening keeps it open; otherwise a click on the open button closes it
    if (cal.kind === btn.dataset.cal && Date.now() - cal.hoverAt > 600) closeCal();
    else openCal(btn.dataset.cal, { focus: e.detail === 0 });       // detail 0 = keyboard (Enter / Space)
    return;
  }
  const yr = e.target.closest(".cal-yr");
  if (yr && !yr.disabled) {
    const dir = +yr.dataset.year > cal.year ? 1 : 0;
    cal.year = +yr.dataset.year;
    drawCal();
    const arrows = popEl().querySelectorAll(".cal-yr");
    (arrows[dir].disabled ? arrows[1 - dir] : arrows[dir]).focus();
    return;
  }
  const p = e.target.closest("[data-pick]");
  if (p && !p.disabled && popEl() && popEl().contains(p)) { pick(p); return; }
  if (cal.kind && !e.target.closest("#calPop")) closeCal();    // outside, or the bottom sheet's backdrop
});
document.addEventListener("keydown", e => {
  if (!cal.kind) return;
  if (e.key === "Escape") { e.preventDefault(); closeCal(true); return; }
  if (!popEl().contains(document.activeElement)) return;
  const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -4, ArrowDown: 4 }[e.key];
  if (step && document.activeElement.classList.contains("cal-t")) { e.preventDefault(); focusTile(step); }
  else if (step && !document.activeElement.classList.contains("cal-t") && (e.key === "ArrowDown")) { e.preventDefault(); focusTile(); }
});
window.addEventListener("resize", () => { if (cal.kind) closeCal(); });
window.__kocSelect = (month, compare) => { sel = { month, compare: parseCompare(compare || "prev") }; page = "page"; render(); };

// theme
const root = document.documentElement;
function setTheme(t) { root.dataset.theme = t; $("#theme span").textContent = t === "dark" ? "☀ Light mode" : "☾ Dark mode"; try { localStorage.setItem("koc-theme", t); } catch (_) { } }
try { const saved = localStorage.getItem("koc-theme"); if (saved) setTheme(saved); else if (matchMedia("(prefers-color-scheme: dark)").matches) setTheme("dark"); } catch (_) { }
$("#theme").addEventListener("click", () => setTheme(root.dataset.theme === "dark" ? "light" : "dark"));

// print / PDF: the short version for management – light theme, the review page, the details left out
// (styles.css hides "See details" and "How is this counted?" and shows the store tables appendix)
let before = null;
window.addEventListener("beforeprint", () => {
  before = { theme: root.dataset.theme };
  root.dataset.theme = "light";
  if (page !== "page") { page = "page"; render(); }
});
window.addEventListener("afterprint", () => {
  if (!before) return;
  root.dataset.theme = before.theme;
});
$("#pdf").addEventListener("click", () => window.print());

// start
showState("loading", "Loading the monthly review…", "This takes a moment.");
try {
  D = await loadData();
  if (!D) showState("error", "No report data in this page", "This page was opened without its data. Open the dashboard file the monthly run produced (output/reports/YYYY-MM-dashboard.html).");
  else if (!D.depts || !D.depts.length || !D.month_keys || !D.month_keys.length) showState("empty", "Nothing to show yet", "The report has no departments or months. Check kpis.yaml and run the review again.");
  else {
    sel.month = reportMonth(D);
    render();
  }
} catch (e) {
  showState("error", "The review could not be shown", `Something went wrong while reading the report data (${e.message}). Please tell the data team.`);
}
