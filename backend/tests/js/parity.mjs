// Runs frontend/src/analysis.js on the given cases and prints the results as JSON.
// usage: node parity.mjs <analysis.js> <data.json> <cases.json>
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [mod, dataFile, casesFile] = process.argv.slice(2);
const A = await import(pathToFileURL(mod).href);
const data = JSON.parse(readFileSync(dataFile, "utf8"));
const cases = JSON.parse(readFileSync(casesFile, "utf8"));
const out = cases.map(([a, b, mode, custom]) => {
  const res = A.analyzePeriod(data, a, b, mode, custom);
  const segments = data.depts.flatMap(d => (d.segments || []).map(s => A.segmentPeriod(s, a, b)));
  return { res, text: A.summaryText(res.summary), segments };
});
process.stdout.write(JSON.stringify(out));
