// node render.mjs <views.js> <data.json> [month index | options JSON]: renders the dashboard page without
// a browser and prints {html, hidden, label, compare, months, compares} as JSON (for test_render_month.py).
// options: {"month": 10, "compare": "prev" | "ly" | "m:7", "year": 2025} – what the Month / Compare with
// calendars pick; also prints both calendars' HTML (for the year of the month, or "year").
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [views, dataFile, arg] = process.argv.slice(2);
const V = await import(pathToFileURL(views).href);
const D = JSON.parse(readFileSync(dataFile, "utf-8"));
let opts = {};
if (arg !== undefined) {
  if (/^\d+$/.test(arg)) opts = { month: Number(arg) };
  else { const o = JSON.parse(arg); opts = { month: o.month, compare: o.compare ? V.parseCompare(o.compare) : undefined, year: o.year }; }
}
const out = V.renderPage(D, opts);
const b = out.month.b, num = typeof b === "number";
const year = opts.year || (num ? +D.month_keys[b].slice(0, 4) : +D.so_far.month.slice(0, 4));
process.stdout.write(JSON.stringify({
  cal_month: V.monthCalendar(D, b, year), years: V.calendarYears(D),
  cal_compare: num ? V.compareCalendar(D, b, out.compare, opts.year || (out.compare.i >= 0 ? +D.month_keys[out.compare.i].slice(0, 4) : year)) : "",
  help: V.renderHelp(), html: out.html, hidden: out.hidden, label: out.month.label, compare: out.compare.name,
  months: V.monthOptions(D), compares: typeof out.month.b === "number" ? V.compareOptions(D, out.month.b) : [],
}));
