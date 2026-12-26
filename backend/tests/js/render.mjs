// node render.mjs <views.js> <data.json> [month index | options JSON]: renders the dashboard page without
// a browser and prints {html, hidden, label, compare, months, compares} as JSON (for test_render_month.py).
// options: {"month": 10, "compare": "prev" | "ly" | "m:7"} – what the Month / Compare with dropdowns pick.
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [views, dataFile, arg] = process.argv.slice(2);
const V = await import(pathToFileURL(views).href);
const D = JSON.parse(readFileSync(dataFile, "utf-8"));
let opts = {};
if (arg !== undefined) {
  if (/^\d+$/.test(arg)) opts = { month: Number(arg) };
  else { const o = JSON.parse(arg); opts = { month: o.month, compare: o.compare ? V.parseCompare(o.compare) : undefined }; }
}
const out = V.renderPage(D, opts);
process.stdout.write(JSON.stringify({
  html: out.html, hidden: out.hidden, label: out.month.label, compare: out.compare.name,
  months: V.monthOptions(D), compares: typeof out.month.b === "number" ? V.compareOptions(D, out.month.b) : [],
}));
