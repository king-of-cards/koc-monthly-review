"""Steps 2-4 for any From-To period, on the dashboard data object: compare each KPI with its own history.

frontend/src/analysis.js is a line-by-line port of this module (the dashboard re-runs it in the
browser when the period changes); tests/test_analysis_parity.py checks that both give the same
answers on the sample data.

Rules
  value      months combine by the KPI's rule: sum | average | ratio (sum num / sum den) | last.
             Months without data are skipped, never counted as 0; no months -> None ("no data").
  compare    the change column: prev (same length, just before; for one month = last month) |
             ly (12 months earlier) | custom range.
  usual      usual level = the 3 months before the period, combined like a baseline: ratios are
             recomputed from their parts (sum num / sum den), other KPIs take the mean of the monthly
             values. Fewer than 2 of those months with data -> no usual level ("not enough history").
             For summed KPIs over a longer period the monthly usual level is multiplied by the months
             that have data in the period (3 months of sales vs 3 usual months).
  trend      vs the usual level: gap = (value - usual) / |usual| * 100. Within ±steady_pct (default 5,
             per KPI in kpis.yaml) -> "steady"; otherwise "better" / "worse" by the KPI's direction.
             Neutral KPIs get "up" / "down" (shown grey, never better / worse).
  not judged no source, error in source, to confirm, info only, housekeeping (an action item, never a
             trend), judged: false, no data, not settled yet (settle_months), no usual level.
  six months best and lowest monthly value in the 6 months ending at the period's last month (with the
             month); at_high / at_low when that last month is itself the 6-month high / low (needs 3+
             months with data, and strictly above / below every other month).
  momentum   indicator: "improving" / "worsening" when the KPI moved the better / worse way in each of
             its last 2+ month-to-month changes up to the period's last month (months without data are
             skipped; unsettled months are left out; the last month needs data). Neutral, info,
             housekeeping and hidden KPIs get none.
  summary    per department and overall: Better n · Steady n · Worse n and a one-line verdict.
  trust      verified KPIs of all shown KPIs.
"""
from __future__ import annotations

import math
from typing import Any

TREND_STATES = ("better", "steady", "worse", "up", "down")
JUDGED_STATES = ("better", "steady", "worse")      # count toward the department summary
# Why a KPI has no trend word, in the order they are checked
STATE_LABELS = {
    "better": "Better than usual", "steady": "About the same", "worse": "Worse than usual",
    "up": "Went up", "down": "Went down",
    "no_source": "No data source yet", "error": "Problem reading the data", "to_confirm": "Being checked",
    "info": "For information", "action": "To fix in the records", "not_judged": "Not compared",
    "no_data": "No data", "not_settled": "Too early to judge", "no_usual": "Too new to compare",
}
COMPARE_MODES = ("prev", "ly", "custom")
USUAL_MONTHS = 3          # the usual level is the average of the 3 months before
USUAL_MIN = 2             # fewer months with data than this: no usual level
SIX = 6                   # best / lowest month over this many months
SIX_MIN = 3               # months with data needed before "6-month high / low" is claimed
DEFAULT_STEADY = 5.0
FEW_JUDGED = 3            # a department summary on fewer judged KPIs says so


def js_round(x: float) -> int:
    """Round half up, like JavaScript's Math.round."""
    return math.floor(x + 0.5)


def pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return (a - b) / abs(b) * 100


def better(direction: str, p: float | None) -> float | None:
    """Positive = better. Neutral KPIs have no better/worse."""
    if p is None or direction == "neutral":
        return None
    return p if direction == "higher" else -p


def _at(series: list | None, i: int) -> Any:
    return series[i] if series is not None and 0 <= i < len(series) else None


def period_value(k: dict, a: int, b: int) -> dict:
    """{value, have, n, settled}: the KPI over months a..b (inclusive); have = months with data."""
    n = b - a + 1
    st = k.get("settled_to")
    settled = st is None or b <= st
    if k["combine"] == "ratio":
        nums, dens = [], []
        for i in range(a, b + 1):
            x, y = _at(k.get("num"), i), _at(k.get("den"), i)
            if x is not None and y is not None:
                nums.append(x)
                dens.append(y)
        total = sum(dens)
        value = sum(nums) / total if dens and total else None
        return {"value": value, "have": len(nums), "n": n, "settled": settled}
    vals = [(i, _at(k.get("values"), i)) for i in range(a, b + 1)]
    vals = [(i, v) for i, v in vals if v is not None]
    if not vals:
        return {"value": None, "have": 0, "n": n, "settled": settled}
    nums = [v for _, v in vals]
    if k["combine"] == "sum":
        value = sum(nums)
    elif k["combine"] == "average":
        value = sum(nums) / len(nums)
    else:  # last
        value = vals[-1][1]
    return {"value": value, "have": len(nums), "n": n, "settled": settled}


def usual_level(k: dict, a: int, pv: dict) -> dict:
    """{value, have, from, to}: the usual level for a period starting at month a (pv: its period_value).
    value None when fewer than USUAL_MIN of the USUAL_MONTHS months before have data."""
    lo, hi = a - USUAL_MONTHS, a - 1
    used = []
    if k["combine"] == "ratio":
        nums, dens = [], []
        for i in range(max(0, lo), hi + 1):
            x, y = _at(k.get("num"), i), _at(k.get("den"), i)
            if x is not None and y:
                nums.append(x)
                dens.append(y)
                used.append(i)
        value = sum(nums) / sum(dens) if used else None
    else:
        vals = []
        for i in range(max(0, lo), hi + 1):
            v = _at(k.get("values"), i)
            if v is not None:
                vals.append(v)
                used.append(i)
        value = sum(vals) / len(vals) if vals else None
        if value is not None and k["combine"] == "sum" and pv["have"] > 1:
            value = value * pv["have"]
    if len(used) < USUAL_MIN:
        value = None
    return {"value": value, "have": len(used), "from": lo, "to": hi}


def six_months(k: dict, b: int) -> dict | None:
    """Best / lowest monthly value over the SIX months ending at month b (by the KPI's direction).
    {high: {value, month}, low: {value, month}, best, worst, months, at_high, at_low}; None with < 2 months."""
    pts = [(i, period_value(k, i, i)["value"]) for i in range(max(0, b - SIX + 1), b + 1)]
    pts = [(i, v) for i, v in pts if v is not None]
    if len(pts) < 2:
        return None
    hi = max(pts, key=lambda p: (p[1], p[0]))          # latest month wins a tie
    lo = min(pts, key=lambda p: (p[1], -p[0]))
    cur = next((v for i, v in pts if i == b), None)
    others = [v for i, v in pts if i != b]
    at_high = cur is not None and len(pts) >= SIX_MIN and all(cur > v for v in others)
    at_low = cur is not None and len(pts) >= SIX_MIN and all(cur < v for v in others)
    high, low = {"value": hi[1], "month": hi[0]}, {"value": lo[1], "month": lo[0]}
    lower = k["dir"] == "lower"
    return {"high": high, "low": low, "best": low if lower else high, "worst": high if lower else low,
            "months": len(pts), "at_high": at_high, "at_low": at_low}


MOMENTUM_MIN = 2   # month-to-month moves in a row


def momentum(k: dict, i: int) -> dict | None:
    """{"dir": "improving" | "worsening", "months": n} for the moves ending at month i, else None."""
    if k["dir"] == "neutral" or k.get("info") or k.get("hidden") or k.get("housekeeping"):
        return None
    st = k.get("settled_to")
    end = i if st is None else min(i, st)
    if end < 0 or period_value(k, end, end)["value"] is None:
        return None
    vals = [period_value(k, j, j)["value"] for j in range(end, -1, -1)]
    vals = [v for v in vals if v is not None]            # newest first, months without data skipped
    run, sign = 0, 0
    for cur, prev in zip(vals, vals[1:]):
        b = better(k["dir"], pct(cur, prev))
        if not b:
            break
        s = 1 if b > 0 else -1
        if sign and s != sign:
            break
        sign, run = s, run + 1
    if run < MOMENTUM_MIN:
        return None
    return {"dir": "improving" if sign > 0 else "worsening", "months": run}


def trust(kpis: list[dict]) -> dict:
    """{verified, kpis}: verified of all shown (not hidden) KPIs."""
    shown = [k for k in kpis if not k.get("hidden")]
    return {"verified": sum(1 for k in shown if k.get("verified")), "kpis": len(shown)}


def add_trust(a: dict, b: dict) -> dict:
    return {x: a[x] + b[x] for x in a}


def trust_text(t: dict) -> str:
    """'5 of 8 numbers checked against Power BI'."""
    return f"{t['verified']} of {t['kpis']} number{'' if t['kpis'] == 1 else 's'} checked against Power BI"


def state(k: dict, pv: dict, usual: float | None) -> str:
    if k.get("unavailable"):
        return "no_source"
    if k.get("error"):
        return "error"
    if k.get("confirm"):
        return "to_confirm"
    if k.get("info"):
        return "info"
    if k.get("housekeeping"):
        return "action"
    if k.get("judged") is False:
        return "not_judged"
    if pv["value"] is None:
        return "no_data"
    if not pv["settled"]:
        return "not_settled"
    if not usual:
        return "no_usual"
    gap = (pv["value"] - usual) / abs(usual) * 100
    steady = k.get("steady")
    if abs(gap) <= (DEFAULT_STEADY if steady is None else steady):
        return "steady"
    if k["dir"] == "neutral":
        return "up" if gap > 0 else "down"
    if k["dir"] == "lower":
        gap = -gap
    return "better" if gap > 0 else "worse"


def summary(states: list[str]) -> dict:
    """{better, steady, worse, up, down, judged, few, verdict} for a list of KPI states."""
    c = {s: states.count(s) for s in TREND_STATES}
    judged = c["better"] + c["steady"] + c["worse"]
    return {**c, "judged": judged, "few": 0 < judged < FEW_JUDGED, "verdict": verdict(c["better"], c["steady"], c["worse"])}


def verdict(b: int, s: int, w: int) -> str:
    """One line from the counts."""
    if b + s + w == 0:
        return "Too new to compare yet"
    if b == 0 and w == 0:
        return "About the same as usual"
    if w == 0:
        return "Better than usual, nothing worse"
    if b == 0:
        return "Worse than usual, nothing better"
    if b >= 2 * w:
        return "Mostly better than usual"
    if w >= 2 * b:
        return "Mostly worse than usual"
    return "Mixed: some better, some worse than usual"


def summary_text(sm: dict) -> str:
    """'4 better · 2 about the same · 3 worse than usual'."""
    return f"{sm['better']} better · {sm['steady']} about the same · {sm['worse']} worse than usual"


def compare_range(mode: str, a: int, b: int, custom: tuple[int, int] | None = None) -> tuple[int, int] | None:
    n = b - a + 1
    if mode == "prev":
        return a - n, b - n
    if mode == "ly":
        return a - 12, b - 12
    if mode == "custom":
        return custom
    return None


def analyze_kpi(k: dict, a: int, b: int, mode: str = "prev", custom: tuple[int, int] | None = None) -> dict:
    pv = period_value(k, a, b)
    us = usual_level(k, a, pv)
    st = state(k, pv, us["value"])
    rng = compare_range(mode, a, b, custom)
    base = period_value(k, rng[0], rng[1])["value"] if rng else None
    p = pct(pv["value"], base)
    return {"name": k["name"], "key": k.get("key"), "value": pv["value"], "have": pv["have"], "n": pv["n"],
            "base": base, "delta_pct": p, "better": better(k["dir"], p),
            "usual": us["value"], "usual_have": us["have"], "vs_usual": pct(pv["value"], us["value"]),
            "state": st, "trend": st if st in TREND_STATES else None,
            "six": six_months(k, b), "momentum": momentum(k, b)}


def analyze_period(data: dict, a: int, b: int, mode: str = "prev",
                   custom: tuple[int, int] | None = None) -> dict:
    """Every department and KPI for months a..b, with the change column compared by mode."""
    depts, all_states = [], []
    all_trust: dict | None = None
    for d in data["depts"]:
        ks = [analyze_kpi(k, a, b, mode, custom) for k in d["kpis"]]
        states = [x["state"] for x in ks]
        tr = trust(d["kpis"])
        depts.append({"name": d["name"], "kpis": ks, "summary": summary(states),
                      "counts": {s: states.count(s) for s in STATE_LABELS}, "trust": tr,
                      "momentum": {"improving": sum(1 for x in ks if (x["momentum"] or {}).get("dir") == "improving"),
                                   "worsening": sum(1 for x in ks if (x["momentum"] or {}).get("dir") == "worsening")}})
        all_states += states
        all_trust = add_trust(all_trust, tr) if all_trust else tr
    return {"from": a, "to": b, "compare": mode, "compare_range": compare_range(mode, a, b, custom),
            "depts": depts, "summary": summary(all_states),
            "counts": {s: all_states.count(s) for s in STATE_LABELS},
            "trust": all_trust or {"verified": 0, "kpis": 0}}


# ---------- segments (per branch, per executive, ...) ----------
def segment_period(seg: dict, a: int, b: int) -> list[dict]:
    """[{key, values: [..per column..]}] over months a..b: fetched columns add up; ratio columns (and
    same_as rate columns over more than one month) are recomputed from their parts."""
    cols = seg["columns"]
    acc: dict[str, list] = {}
    order: list[str] = []
    months: dict[str, int] = {}
    for i, key, vals in seg.get("rows") or []:
        if i < a or i > b:
            continue
        if key not in acc:
            acc[key] = [None] * len(cols)
            order.append(key)
        months[key] = months.get(key, 0) + 1
        for j, c in enumerate(cols):
            v = vals[j] if j < len(vals) else None
            if c.get("ratio") or v is None:
                continue
            acc[key][j] = v if acc[key][j] is None else acc[key][j] + v
    idx = {c["key"]: j for j, c in enumerate(cols)}
    out = []
    for key in order:
        row = acc[key]
        for j, c in enumerate(cols):
            parts = c.get("ratio") or (c.get("same_as") if months[key] > 1 else None)
            if parts:
                x, y = row[idx[parts[0]]], row[idx[parts[1]]]
                row[j] = None if x is None or not y else x / y
        out.append({"key": key, "values": row})
    return out
