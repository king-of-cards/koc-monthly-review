// Period analysis: a line-by-line port of backend/src/koc_review/analysis/period.py.
// Keep the two in step; backend/tests/test_analysis_parity.py runs both on the sample data.
//
//   value    months combine by the KPI's rule: sum | average | ratio (sum num / sum den) | last.
//            Months without data are skipped, never counted as 0; no months -> null ("no data").
//   target   monthly target; for summed KPIs it is multiplied by the months that have data.
//   status   gap = (value - target) / |target| * 100, negated if lower is better:
//            gap >= 0 good; gap >= -warn watch; else bad.
//   points   good 1, watch 0.5, bad 0. Only KPIs with a target, data, and no to-confirm / info /
//            neutral / error / unavailable flag are scored.
//   settling a KPI with settle_months (data key settled_to = last settled month index) is not
//            scored while the period reaches past settled_to: "not settled yet", value still shown.
//   baseline a BASELINE target (target_source baseline, target_basis "avg Aug–Oct 2026") is
//            unreliable when one month of its window is more than 2x the median of the other
//            months (needs 3+ months with data): "baseline unreliable, not scored", 0 points, out of
//            every score and count. Agreed targets are never checked.
//   momentum indicator only (never in a score): "improving" / "worsening" when the KPI moved the
//            better / worse way in each of its last 2+ month-to-month changes up to the period's
//            last month (months without data are skipped; unsettled months are left out; the last
//            month needs data). Neutral, info and hidden KPIs get none.
//   trust    indicator only: verified KPIs of all KPIs, and scored KPIs with an agreed target.
//   score    round(100 * points / scored KPIs), shown with its working ("4.5 of 6 = 75").
//   compare  prev (same length, just before) | ly (12 months earlier) | target | custom range.

export const POINTS = { good: 1, watch: 0.5, bad: 0 };
export const SCORED_STATES = ["good", "watch", "bad"];
export const STATE_LABELS = {
  good: "On track", watch: "Watch", bad: "Off track",
  no_source: "No source yet", error: "Error in source", to_confirm: "To confirm",
  info: "Info only", neutral: "Not scored (neutral)", not_scored: "Not scored",
  no_data: "No data", not_settled: "Not settled yet",
  baseline_unreliable: "Baseline unreliable, not scored", no_target: "No target",
};
export const COMPARE_MODES = ["prev", "ly", "target", "custom"];
export const OUTLIER_X = 2;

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

export function periodTarget(k, pv) {
  const t = k.target;
  if (t == null) return null;
  return k.combine === "sum" ? t * pv.have : t;
}

const BASIS = /^avg ([A-Z][a-z]{2})(?: (\d{4}))?(?:–([A-Z][a-z]{2}))? (\d{4})$/;
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function baselineWindow(k, monthKeys) {
  const m = BASIS.exec(k.target_basis || "");
  if (!m || !MON.includes(m[1]) || (m[3] && !MON.includes(m[3]))) return [];
  const m1 = m[1], y1 = m[2] || m[4], m2 = m[3] || m[1], y2 = m[4];
  const start = `${y1}-${String(MON.indexOf(m1) + 1).padStart(2, "0")}`, end = `${y2}-${String(MON.indexOf(m2) + 1).padStart(2, "0")}`;
  const s = monthKeys.indexOf(start), e = monthKeys.indexOf(end);
  if (s < 0 || e < 0) return [];
  const out = [];
  for (let i = s; i <= e; i++) out.push(i);
  return out;
}

const median = xs => { const s = [...xs].sort((a, b) => a - b), h = Math.floor(s.length / 2); return s.length % 2 ? s[h] : (s[h - 1] + s[h]) / 2; };

export function baselineOutlier(k, monthKeys) {
  if (k.target_source !== "baseline" || k.target == null) return null;
  const win = baselineWindow(k, monthKeys).map(i => [i, periodValue(k, i, i).value]).filter(([, v]) => v != null);
  if (win.length < 3) return null;
  for (const [i, v] of win) {
    const others = win.filter(([j]) => j !== i).map(([, x]) => x);
    const med = median(others);
    if (med > 0 && v > OUTLIER_X * med) return { month: i, value: v, others };
  }
  return null;
}

export const MOMENTUM_MIN = 2;

export function momentum(k, i) {
  if (k.dir === "neutral" || k.info || k.hidden) return null;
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

export function trust(kpis, results) {
  const shown = kpis.map((k, n) => [k, results[n]]).filter(([k]) => !k.hidden);
  const scored = shown.filter(([, r]) => SCORED_STATES.includes(r.state));
  return { verified: shown.filter(([k]) => k.verified).length, kpis: shown.length,
    agreed: scored.filter(([k]) => k.target_source === "agreed").length, scored: scored.length };
}

export const addTrust = (a, b) => Object.fromEntries(Object.keys(a).map(x => [x, a[x] + b[x]]));

export function trustText(t) {
  return `${t.verified} of ${t.kpis} KPI${t.kpis === 1 ? "" : "s"} verified · ${t.agreed} of ${t.scored} scored KPI${t.scored === 1 ? "" : "s"} ${t.scored === 1 ? "has" : "have"} agreed targets`;
}

export function state(k, pv, unreliable = false) {
  if (k.unavailable) return "no_source";
  if (k.error) return "error";
  if (k.confirm) return "to_confirm";
  if (k.info) return "info";
  if (k.dir === "neutral") return "neutral";
  if (k.scored === false) return "not_scored";
  if (pv.value == null) return "no_data";
  if (!pv.settled) return "not_settled";
  if (unreliable) return "baseline_unreliable";
  const t = periodTarget(k, pv);
  if (!t) return "no_target";
  let gap = (pv.value - t) / Math.abs(t) * 100;
  if (k.dir === "lower") gap = -gap;
  if (gap >= 0) return "good";
  const warn = k.warn == null ? 10 : k.warn;
  return gap >= -warn ? "watch" : "bad";
}

export function score(states) {
  const scored = states.filter(s => SCORED_STATES.includes(s));
  const pts = sum(scored.map(s => POINTS[s]));
  return { points: pts, count: scored.length, score: scored.length ? jsRound(100 * pts / scored.length) : null };
}

export function scoreText(sc) {
  if (sc.score == null) return "nothing scored";
  return `${+sc.points.toFixed(2)} of ${sc.count} = ${sc.score}`;
}

export function compareRange(mode, a, b, custom = null) {
  const n = b - a + 1;
  if (mode === "prev") return [a - n, b - n];
  if (mode === "ly") return [a - 12, b - 12];
  if (mode === "custom") return custom;
  return null; // target
}

export function analyzeKpi(k, a, b, mode, custom = null, unreliable = false) {
  const pv = periodValue(k, a, b);
  const st = state(k, pv, unreliable);
  const rng = compareRange(mode, a, b, custom);
  let base, baseState;
  if (mode === "target") { base = periodTarget(k, pv); baseState = null; }
  else if (rng == null) { base = null; baseState = null; }
  else {
    const bpv = periodValue(k, rng[0], rng[1]);
    base = bpv.value; baseState = state(k, bpv, unreliable);
  }
  const p = pct(pv.value, base);
  return {
    name: k.name, value: pv.value, have: pv.have, n: pv.n,
    target: periodTarget(k, pv), base, delta_pct: p, better: better(k.dir, p),
    state: st, points: st === "baseline_unreliable" ? 0 : st in POINTS ? POINTS[st] : null, base_state: baseState,
    momentum: momentum(k, b),
  };
}

const countStates = states => Object.fromEntries(Object.keys(STATE_LABELS).map(s => [s, states.filter(x => x === s).length]));

export function analyzePeriod(data, a, b, mode = "prev", custom = null) {
  const depts = [], allStates = [], allBase = [], keys = data.month_keys || [];
  let allTrust = null;
  for (const d of data.depts) {
    const ks = d.kpis.map(k => analyzeKpi(k, a, b, mode, custom, baselineOutlier(k, keys) != null));
    const states = ks.map(x => x.state);
    const baseStates = ks.map(x => x.base_state).filter(x => x != null);
    const sc = score(states);
    const bsc = mode !== "target" && baseStates.length ? score(baseStates) : null;
    const tr = trust(d.kpis, ks);
    const mom = dir => ks.filter(x => x.momentum && x.momentum.dir === dir).length;
    depts.push({ name: d.name, kpis: ks, score: sc, base_score: bsc, counts: countStates(states), trust: tr,
      momentum: { improving: mom("improving"), worsening: mom("worsening") } });
    allStates.push(...states);
    allBase.push(...baseStates);
    allTrust = allTrust ? addTrust(allTrust, tr) : tr;
  }
  return {
    from: a, to: b, compare: mode, compare_range: compareRange(mode, a, b, custom),
    depts, score: score(allStates),
    base_score: mode !== "target" && allBase.length ? score(allBase) : null,
    counts: countStates(allStates),
    trust: allTrust || { verified: 0, kpis: 0, agreed: 0, scored: 0 },
  };
}
