// KOC Monthly Review dashboard (browser side): load the data, show loading / empty / error states,
// render the page (views.js), and wire the Month / Compare with dropdowns, the sidebar, printing and the theme.
// Both dropdowns recompute the page from the data embedded in it; nothing is fetched again.
// In production the backend replaces the __KOC_DATA__ placeholder in index.html with the data object
// (backend/src/koc_review/analysis/dashboard.py). In dev (npm run dev) the bundled sample data is used:
// real structure, random numbers.
import "./styles.css";
import { esc, renderPage, renderSources, monthInfo, reportMonth, parseCompare } from "./views.js";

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
  $("#nav1").innerHTML = `<a data-go="page" data-to="top" class="${page === "page" ? "on" : ""}"><span class="ic">◎</span>Summary</a>`;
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
  } else {
    const out = renderPage(D, sel);
    view.innerHTML = out.html;
    sel = { month: out.month.b, compare: out.soFar ? sel.compare : { mode: out.compare.mode, custom: out.compare.custom } };
    renderNav(out.analysis);
    $("#mname").textContent = out.soFar ? `${out.month.name} so far` : out.month.name;
    $("#mrange").textContent = out.soFar ? `${out.month.range} · not judged` : `${out.month.range} ${out.month.year} · vs ${out.compare.name}`;
    document.title = out.soFar ? `KOC Monthly Review – ${out.month.name} so far` : `KOC Monthly Review – ${out.month.name} vs ${out.compare.name}`;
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

// the Month and Compare with dropdowns
document.addEventListener("change", e => {
  if (e.target.id === "selMonth") { sel = { ...sel, month: e.target.value === "sofar" ? "sofar" : +e.target.value }; render(); }
  else if (e.target.id === "selCompare") { sel = { ...sel, compare: parseCompare(e.target.value) }; render(); }
});
window.__kocSelect = (month, compare) => { sel = { month, compare: parseCompare(compare || "prev") }; page = "page"; render(); };

// theme
const root = document.documentElement;
function setTheme(t) { root.dataset.theme = t; $("#theme span").textContent = t === "dark" ? "☀ Light mode" : "☾ Dark mode"; try { localStorage.setItem("koc-theme", t); } catch (_) { } }
try { const saved = localStorage.getItem("koc-theme"); if (saved) setTheme(saved); else if (matchMedia("(prefers-color-scheme: dark)").matches) setTheme("dark"); } catch (_) { }
$("#theme").addEventListener("click", () => setTheme(root.dataset.theme === "dark" ? "light" : "dark"));

// print / PDF: light theme, the review page, every "See details" open
let before = null;
window.addEventListener("beforeprint", () => {
  before = { theme: root.dataset.theme, open: [...document.querySelectorAll("details.more")].map(x => x.open) };
  root.dataset.theme = "light";
  if (page !== "page") { page = "page"; render(); }
  document.querySelectorAll("details.more").forEach(x => { x.open = true; });
});
window.addEventListener("afterprint", () => {
  if (!before) return;
  root.dataset.theme = before.theme;
  document.querySelectorAll("details.more").forEach((x, i) => { x.open = !!before.open[i]; });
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
