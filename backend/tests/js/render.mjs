// node render.mjs <views.js> <data.json> [month index]: renders the dashboard page without a browser
// and prints {html, hidden, label} as JSON (for test_render_month.py).
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [views, dataFile, month] = process.argv.slice(2);
const { renderPage } = await import(pathToFileURL(views).href);
const D = JSON.parse(readFileSync(dataFile, "utf-8"));
const out = renderPage(D, month === undefined ? {} : { month: Number(month) });
process.stdout.write(JSON.stringify({ html: out.html, hidden: out.hidden, label: out.month.label }));
