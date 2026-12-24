// Period analysis: a line-by-line port of backend/src/koc_review/analysis/period.py.
// Keep the two in step; backend/tests/test_analysis_parity.py runs both on the sample data.
//
// There are no targets: every KPI is compared with its own history.
//   value      months combine by the KPI's rule: sum | average | ratio (sum num / sum den) | last.
//              Months without data are skipped, never counted as 0; no months -> null ("no data").
//   compare    the change column: prev (same length, just before; for one month = last month) |
//              ly (12 months earlier) | custom range.
//   usual      usual level = the 3 months before the period: ratios recomputed from their parts,
//              other KPIs the mean of the monthly values; fewer than 2 months with data -> none.
//              Summed KPIs over a longer period: monthly usual level x months with data.
//   trend      gap to the usual level within ±steady (default 5%) -> steady; else better / worse by
//              the KPI's direction; neutral KPIs up / down (grey, never better / worse).
//   six months best and lowest monthly value in the 6 months ending at the period's last month;
//              at_high / at_low when that month is itself the high / low (3+ months with data).
//   momentum   indicator: improving / worsening 2+ month-to-month moves in a row.
//   summary    Better n · Steady n · Worse n and a one-line verdict, per department and overall.
//   trust      verified KPIs of all shown KPIs.

export const TREND_STATES = ["better", "steady", "worse", "up", "down"];
export const JUDGED_STATES = ["better", "steady", "worse"];
export const STATE_LABELS = {
  better: "Better than usual", steady: "About the same", worse: "Worse than usual",
  up: "Went up", down: "Went down",
  no_source: "No data source yet", error: "Problem reading the data", to_confirm: "Being checked",
  info: "For information", action: "To fix in the records", not_judged: "Not compared",
  no_data: "No data", not_settled: "Too early to judge", no_usual: "Too new to compare",
};
export const COMPARE_MODES = ["prev", "ly", "custom"];
export const USUAL_MONTHS = 3;
export const USUAL_MIN = 2;
export const SIX = 6;
export const SIX_MIN = 3;
export const DEFAULT_STEADY = 5;
export const FEW_JUDGED = 3;

export const jsRound = x => Math.floor(x + 0.5);

export function pct(a, b) {
  if (a == null || b == null || b === 0) return null;
  return (a - b) / Math.abs(b) * 100;
}

export function better(direction, p) {
  if (p == null || direction === "neutral") return null;
  return direction === "higher" ? p : -p;
}

const at = (series, i) => (series != null && i >= 0 && i < series.length) ? (series[i] ?? null) : null;
const sum = xs => xs.reduce((s, x) => s + x, 0);

export function periodValue(k, a, b) {
  const n = b - a + 1;
  const settled = k.settled_to == null || b <= k.settled_to;
  if (k.combine === "ratio") {
    const nums = [], dens = [];
    for (let i = a; i <= b; i++) {
      const x = at(k.num, i), y = at(k.den, i);
      if (x != null && y != null) { nums.push(x); dens.push(y); }
    }
    const total = sum(dens);
    const value = dens.length && total ? sum(nums) / total : null;
    return { value, have: nums.length, n, settled };
  }
  const vals = [];
  for (let i = a; i <= b; i++) { const v = at(k.values, i); if (v != null) vals.push(v); }
  if (!vals.length) return { value: null, have: 0, n, settled };
  let value;
  if (k.combine === "sum") value = sum(vals);
  else if (k.combine === "average") value = sum(vals) / vals.length;
  else value = vals[vals.length - 1]; // last
  return { value, have: vals.length, n, settled };
}

export function usualLevel(k, a, pv) {
  const lo = a - USUAL_MONTHS, hi = a - 1;
  const used = [];
  let value;
  if (k.combine === "ratio") {
    const nums = [], dens = [];
    for (let i = Math.max(0, lo); i <= hi; i++) {
      const x = at(k.num, i), y = at(k.den, i);
      if (x != null && y) { nums.push(x); dens.push(y); used.push(i); }
    }
    value = used.length ? sum(nums) / sum(dens) : null;
  } else {
    const vals = [];
    for (let i = Math.max(0, lo); i <= hi; i++) {
      const v = at(k.values, i);
      if (v != null) { vals.push(v); used.push(i); }
    }
    value = vals.length ? sum(vals) / vals.length : null;
    if (value != null && k.combine === "sum" && pv.have > 1) value = value * pv.have;
  }
  if (used.length < USUAL_MIN) value = null;
  return { value, have: used.length, from: lo, to: hi };
}

export function sixMonths(k, b) {
  const pts = [];
  for (let i = Math.max(0, b - SIX + 1); i <= b; i++) {
    const v = periodValue(k, i, i).value;
    if (v != null) pts.push([i, v]);
  }
  if (pts.length < 2) return null;
  let hi = pts[0], lo = pts[0];
  for (const p of pts) {               // the latest month wins a tie
    if (p[1] >= hi[1]) hi = p;
    if (p[1] <= lo[1]) lo = p;
  }
  const curP = pts.find(([i]) => i === b);
  const cur = curP ? curP[1] : null;
  const others = pts.filter(([i]) => i !== b).map(([, v]) => v);
  const atHigh = cur != null && pts.length >= SIX_MIN && others.every(v => cur > v);
  const atLow = cur != null && pts.length >= SIX_MIN && others.every(v => cur < v);
  const high = { value: hi[1], month: hi[0] }, low = { value: lo[1], month: lo[0] };
  const lower = k.dir === "lower";
  return { high, low, best: lower ? low : high, worst: lower ? high : low,
    months: pts.length, at_high: atHigh, at_low: atLow };
}

export const MOMENTUM_MIN = 2;

export function momentum(k, i) {
  if (k.dir === "neutral" || k.info || k.hidden || k.housekeeping) return null;
  const st = k.settled_to;
  const end = st == null ? i : Math.min(i, st);
  if (end < 0 || periodValue(k, end, end).value == null) return null;
  const vals = [];
  for (let j = end; j >= 0; j--) { const v = periodValue(k, j, j).value; if (v != null) vals.push(v); }
  let run = 0, sign = 0;
  for (let n = 0; n + 1 < vals.length; n++) {
    const b = better(k.dir, pct(vals[n], vals[n + 1]));
    if (!b) break;
    const s = b > 0 ? 1 : -1;
    if (sign && s !== sign) break;
    sign = s; run++;
  }
  if (run < MOMENTUM_MIN) return null;
  return { dir: sign > 0 ? "improving" : "worsening", months: run };
}

export function trust(kpis) {
  const shown = kpis.filter(k => !k.hidden);
  return { verified: shown.filter(k => k.verified).length, kpis: shown.length };
}

export const addTrust = (a, b) => Object.fromEntries(Object.keys(a).map(x => [x, a[x] + b[x]]));

export function trustText(t) {
  return `${t.verified} of ${t.kpis} number${t.kpis === 1 ? "" : "s"} checked against Power BI`;
}

export function state(k, pv, usual) {
  if (k.unavailable) return "no_source";
  if (k.error) return "error";
  if (k.confirm) return "to_confirm";
  if (k.info) return "info";
  if (k.housekeeping) return "action";
  if (k.judged === false) return "not_judged";
  if (pv.value == null) return "no_data";
  if (!pv.settled) return "not_settled";
  if (!usual) return "no_usual";
  let gap = (pv.value - usual) / Math.abs(usual) * 100;
  const steady = k.steady;
  if (Math.abs(gap) <= (steady == null ? DEFAULT_STEADY : steady)) return "steady";
  if (k.dir === "neutral") return gap > 0 ? "up" : "down";
  if (k.dir === "lower") gap = -gap;
  return gap > 0 ? "better" : "worse";
}

export function verdict(b, s, w) {
  if (b + s + w === 0) return "Too new to compare yet";
  if (b === 0 && w === 0) return "About the same as usual";
  if (w === 0) return "Better than usual, nothing worse";
  if (b === 0) return "Worse than usual, nothing better";
  if (b >= 2 * w) return "Mostly better than usual";
  if (w >= 2 * b) return "Mostly worse than usual";
  return "Mixed: some better, some worse than usual";
}

export function summary(states) {
  const c = Object.fromEntries(TREND_STATES.map(s => [s, states.filter(x => x === s).length]));
  const judged = c.better + c.steady + c.worse;
  return { ...c, judged, few: judged > 0 && judged < FEW_JUDGED, verdict: verdict(c.better, c.steady, c.worse) };
}

export function summaryText(sm) {
  return `${sm.better} better · ${sm.steady} about the same · ${sm.worse} worse than usual`;
}

export function compareRange(mode, a, b, custom = null) {
  const n = b - a + 1;
  if (mode === "prev") return [a - n, b - n];
  if (mode === "ly") return [a - 12, b - 12];
  if (mode === "custom") return custom;
  return null;
}

export function analyzeKpi(k, a, b, mode = "prev", custom = null) {
  const pv = periodValue(k, a, b);
  const us = usualLevel(k, a, pv);
  const st = state(k, pv, us.value);
  const rng = compareRange(mode, a, b, custom);
  const base = rng ? periodValue(k, rng[0], rng[1]).value : null;
  const p = pct(pv.value, base);
  return { name: k.name, key: k.key ?? null, value: pv.value, have: pv.have, n: pv.n,
    base, delta_pct: p, better: better(k.dir, p),
    usual: us.value, usual_have: us.have, vs_usual: pct(pv.value, us.value),
    state: st, trend: TREND_STATES.includes(st) ? st : null,
    six: sixMonths(k, b), momentum: momentum(k, b) };
}

const countStates = states => Object.fromEntries(Object.keys(STATE_LABELS).map(s => [s, states.filter(x => x === s).length]));

export function analyzePeriod(data, a, b, mode = "prev", custom = null) {
  const depts = [];
  let allStates = [], allTrust = null;
  for (const d of data.depts) {
    const ks = d.kpis.map(k => analyzeKpi(k, a, b, mode, custom));
    const states = ks.map(x => x.state);
    const tr = trust(d.kpis);
    depts.push({ name: d.name, kpis: ks, summary: summary(states), counts: countStates(states), trust: tr,
      momentum: { improving: ks.filter(x => x.momentum?.dir === "improving").length,
        worsening: ks.filter(x => x.momentum?.dir === "worsening").length } });
    allStates = allStates.concat(states);
    allTrust = allTrust ? addTrust(allTrust, tr) : tr;
  }
  return { from: a, to: b, compare: mode, compare_range: compareRange(mode, a, b, custom),
    depts, summary: summary(allStates), counts: countStates(allStates),
    trust: allTrust || { verified: 0, kpis: 0 } };
}

// ---------- segments (per branch, per executive, ...) ----------
export function segmentPeriod(seg, a, b) {
  const cols = seg.columns;
  const acc = new Map(), months = new Map();
  for (const [i, key, vals] of seg.rows || []) {
    if (i < a || i > b) continue;
    if (!acc.has(key)) acc.set(key, cols.map(() => null));
    months.set(key, (months.get(key) || 0) + 1);
    const row = acc.get(key);
    cols.forEach((c, j) => {
      const v = j < vals.length ? vals[j] : null;
      if (c.ratio || v == null) return;
      row[j] = row[j] == null ? v : row[j] + v;
    });
  }
  const idx = Object.fromEntries(cols.map((c, j) => [c.key, j]));
  const out = [];
  for (const [key, row] of acc) {
    cols.forEach((c, j) => {
      const parts = c.ratio || (months.get(key) > 1 ? c.same_as : null);
      if (parts) {
        const x = row[idx[parts[0]]], y = row[idx[parts[1]]];
        row[j] = x == null || !y ? null : x / y;
      }
    });
    out.push({ key, values: row });
  }
  return out;
}
