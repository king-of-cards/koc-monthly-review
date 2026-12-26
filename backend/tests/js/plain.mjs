// node plain.mjs <src dir> <data.json> <cases.json> <numbers.json>: for each case [b, compare] prints every
// number's card sentence (say.js compareSentence), its "this month only" sentence and the page's
// displayedValues, plus fmt / per100 / changeText of the given numbers (for test_plain_language.py).
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [src, dataFile, casesFile, numsFile] = process.argv.slice(2);
const imp = f => import(pathToFileURL(`${src}/${f}`).href);
const S = await imp("say.js"), A = await imp("analysis.js"), V = await imp("views.js");
const D = JSON.parse(readFileSync(dataFile, "utf-8"));
const cases = JSON.parse(readFileSync(casesFile, "utf-8"));
const nums = JSON.parse(readFileSync(numsFile, "utf-8"));
const out = cases.map(([b, cmp]) => {
  const c = V.parseCompare(cmp);
  const mode = c.mode, custom = c.custom;
  const R = A.analyzePeriod(D, b, b, mode, custom);
  const baseI = mode === "none" ? null : mode === "ly" ? b - 12 : mode === "custom" ? custom[0] : b - 1;
  const only = A.analyzePeriod(D, b, b, "none");
  const lines = D.depts.flatMap((d, di) => d.kpis.map((k, ki) => ({
    key: k.key, compare: S.compareSentence(k, R.depts[di].kpis[ki], b, D.months_full, baseI >= 0 ? baseI : null),
    only: S.onlySentence(k, only.depts[di].kpis[ki], b, D.months_full),
  })));
  return { lines, summary: S.summarySentence(R.summary, mode === "none" ? null : "X"),
           displayed: V.displayedValues(D, b, c) };
});
const formats = ["percent", "currency", "number", "days", "hours", "minutes"];
const fmts = nums.map(v => ({ v, f: Object.fromEntries(formats.map(f => [f, S.fmt(v, f)])),
                              per100: S.per100(v), change: S.changeText(v) }));
process.stdout.write(JSON.stringify({ cases: out, fmts }));
