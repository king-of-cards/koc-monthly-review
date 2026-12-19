"""Steps 2-4 for any From-To period, on the dashboard data object.

frontend/src/analysis.js is a line-by-line port of this module (the dashboard re-runs it in the
browser when the period changes); tests/test_analysis_parity.py checks that both give the same
answers on the sample data.

Rules
  value      months combine by the KPI's rule: sum | average | ratio (sum num / sum den) | last.
             Months without data are skipped, never counted as 0; no months -> None ("no data").
  target     monthly target; for summed KPIs it is multiplied by the months that have data.
  status     gap = (value - target) / |target| * 100, negated if lower is better:
             gap >= 0 good; gap >= -warn watch; else bad.
  points     good 1, watch 0.5, bad 0. Only KPIs with a target, data, and no to-confirm / info /
             neutral / error / unavailable flag are scored.
  settling   a KPI with settle_months (data key settled_to = last settled month index) is not
             scored while the period reaches past settled_to: "not settled yet", value still shown.
  baseline   a BASELINE target (target_source baseline, target_basis "avg Aug–Oct 2026") is
             unreliable when one month of its window is more than 2x the median of the other
             months (needs 3+ months with data): "baseline unreliable, not scored", 0 points, out of
             every score and count. Agreed targets are never checked.
  momentum   indicator only (never in a score): "improving" / "worsening" when the KPI moved the
             better / worse way in each of its last 2+ month-to-month changes up to the period's
             last month (months without data are skipped; unsettled months are left out; the last
             month needs data). Neutral, info and hidden KPIs get none.
  trust      indicator only: verified KPIs of all KPIs, and scored KPIs with an agreed target.
  score      round(100 * points / scored KPIs), shown with its working ("4.5 of 6 = 75").
  compare    prev (same length, just before) | ly (12 months earlier) | target | custom range.
"""
from __future__ import annotations

import math
import re
import statistics
from typing import Any

POINTS = {"good": 1.0, "watch": 0.5, "bad": 0.0}
SCORED_STATES = ("good", "watch", "bad")
# Why a KPI isn't scored, in the order they are checked
STATE_LABELS = {
    "good": "On track", "watch": "Watch", "bad": "Off track",
    "no_source": "No source yet", "error": "Error in source", "to_confirm": "To confirm",
    "info": "Info only", "neutral": "Not scored (neutral)", "not_scored": "Not scored",
    "no_data": "No data", "not_settled": "Not settled yet",
    "baseline_unreliable": "Baseline unreliable, not scored", "no_target": "No target",
}
COMPARE_MODES = ("prev", "ly", "target", "custom")
LOW_CONFIDENCE_MIN = 3   # a department score on fewer scored KPIs is "low confidence" (still counted)
OUTLIER_X = 2.0          # a baseline month > 2x the median of the other months makes the baseline unreliable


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


def period_target(k: dict, pv: dict) -> float | None:
    t = k.get("target")
    if t is None:
        return None
    return t * pv["have"] if k["combine"] == "sum" else t


_BASIS = re.compile(r"^avg ([A-Z][a-z]{2})(?: (\d{4}))?(?:–([A-Z][a-z]{2}))? (\d{4})$")
_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def baseline_window(k: dict, month_keys: list[str]) -> list[int]:
    """Month indexes behind a baseline target ('avg Aug–Oct 2026', 'avg Nov 2025–Jan 2026'); [] if unknown."""
    m = _BASIS.match(k.get("target_basis") or "")
    if not m or m.group(1) not in _MON or (m.group(3) and m.group(3) not in _MON):
        return []
    m1, y1, m2, y2 = m.group(1), m.group(2) or m.group(4), m.group(3) or m.group(1), m.group(4)
    start, end = f"{y1}-{_MON.index(m1) + 1:02d}", f"{y2}-{_MON.index(m2) + 1:02d}"
    if start not in month_keys or end not in month_keys:
        return []
    return list(range(month_keys.index(start), month_keys.index(end) + 1))


def baseline_outlier(k: dict, month_keys: list[str]) -> dict | None:
    """{month, value, others} when a baseline target is unreliable, else None (agreed targets: None)."""
    if k.get("target_source") != "baseline" or k.get("target") is None:
        return None
    window = [(i, period_value(k, i, i)["value"]) for i in baseline_window(k, month_keys)]
    window = [(i, v) for i, v in window if v is not None]
    if len(window) < 3:
        return None
    for i, v in window:
        others = [x for j, x in window if j != i]
        med = statistics.median(others)
        if med > 0 and v > OUTLIER_X * med:
            return {"month": i, "value": v, "others": others}
    return None


MOMENTUM_MIN = 2   # month-to-month moves in a row


def momentum(k: dict, i: int) -> dict | None:
    """{"dir": "improving" | "worsening", "months": n} for the moves ending at month i, else None."""
    if k["dir"] == "neutral" or k.get("info") or k.get("hidden"):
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


def trust(kpis: list[dict], results: list[dict]) -> dict:
    """{verified, kpis, agreed, scored}: verified of all (not hidden) KPIs; scored KPIs with an agreed target."""
    shown = [(k, r) for k, r in zip(kpis, results) if not k.get("hidden")]
    scored = [(k, r) for k, r in shown if r["state"] in SCORED_STATES]
    return {"verified": sum(1 for k, _ in shown if k.get("verified")), "kpis": len(shown),
            "agreed": sum(1 for k, _ in scored if k.get("target_source") == "agreed"), "scored": len(scored)}


def add_trust(a: dict, b: dict) -> dict:
    return {x: a[x] + b[x] for x in a}


def trust_text(t: dict) -> str:
    """'5 of 8 KPIs verified · 0 of 4 scored KPIs have agreed targets'."""
    return (f"{t['verified']} of {t['kpis']} KPI{'' if t['kpis'] == 1 else 's'} verified · "
            f"{t['agreed']} of {t['scored']} scored KPI{'' if t['scored'] == 1 else 's'} "
            f"{'has' if t['scored'] == 1 else 'have'} agreed targets")


def state(k: dict, pv: dict, unreliable: bool = False) -> str:
    if k.get("unavailable"):
        return "no_source"
    if k.get("error"):
        return "error"
    if k.get("confirm"):
        return "to_confirm"
    if k.get("info"):
        return "info"
    if k["dir"] == "neutral":
        return "neutral"
    if k.get("scored") is False:
        return "not_scored"
    if pv["value"] is None:
        return "no_data"
    if not pv["settled"]:
        return "not_settled"
    if unreliable:
        return "baseline_unreliable"
    t = period_target(k, pv)
    if not t:
        return "no_target"
    gap = (pv["value"] - t) / abs(t) * 100
    if k["dir"] == "lower":
        gap = -gap
    if gap >= 0:
        return "good"
    warn = k.get("warn")
    return "watch" if gap >= -(10 if warn is None else warn) else "bad"


def score(states: list[str]) -> dict:
    """{points, count, score}; score None when nothing is scored."""
    scored = [s for s in states if s in SCORED_STATES]
    pts = sum(POINTS[s] for s in scored)
    return {"points": pts, "count": len(scored),
            "score": js_round(100 * pts / len(scored)) if scored else None}


def low_confidence(sc: dict | None) -> bool:
    return bool(sc) and sc["score"] is not None and sc["count"] < LOW_CONFIDENCE_MIN


def based_on(sc: dict) -> str:
    """'based on 1 KPI' / 'based on 4 KPIs' ('' when nothing is scored)."""
    if sc["score"] is None:
        return ""
    return f"based on {sc['count']} KPI{'' if sc['count'] == 1 else 's'}"


def score_text(sc: dict) -> str:
    if sc["score"] is None:
        return "nothing scored"
    pts = f"{sc['points']:g}"
    return f"{pts} of {sc['count']} = {sc['score']}"


def compare_range(mode: str, a: int, b: int, custom: tuple[int, int] | None = None) -> tuple[int, int] | None:
    n = b - a + 1
    if mode == "prev":
        return a - n, b - n
    if mode == "ly":
        return a - 12, b - 12
    if mode == "custom":
        return custom
    return None  # target


def analyze_kpi(k: dict, a: int, b: int, mode: str, custom: tuple[int, int] | None = None,
                unreliable: bool = False) -> dict:
    pv = period_value(k, a, b)
    st = state(k, pv, unreliable)
    rng = compare_range(mode, a, b, custom)
    if mode == "target":
        base, base_state = period_target(k, pv), None
    elif rng is None:
        base, base_state = None, None
    else:
        bpv = period_value(k, rng[0], rng[1])
        base, base_state = bpv["value"], state(k, bpv, unreliable)
    p = pct(pv["value"], base)
    return {"name": k["name"], "value": pv["value"], "have": pv["have"], "n": pv["n"],
            "target": period_target(k, pv), "base": base, "delta_pct": p, "better": better(k["dir"], p),
            "state": st, "points": 0.0 if st == "baseline_unreliable" else POINTS.get(st), "base_state": base_state,
            "momentum": momentum(k, b)}


def analyze_period(data: dict, a: int, b: int, mode: str = "prev",
                   custom: tuple[int, int] | None = None) -> dict:
    """Every department and KPI for months a..b, compared by mode."""
    depts, all_states, all_base = [], [], []
    all_trust: dict | None = None
    keys = data.get("month_keys") or []
    for d in data["depts"]:
        ks = [analyze_kpi(k, a, b, mode, custom, baseline_outlier(k, keys) is not None) for k in d["kpis"]]
        states = [x["state"] for x in ks]
        base_states = [x["base_state"] for x in ks if x["base_state"] is not None]
        sc = score(states)
        bsc = score(base_states) if mode != "target" and base_states else None
        tr = trust(d["kpis"], ks)
        depts.append({"name": d["name"], "kpis": ks, "score": sc, "base_score": bsc,
                      "counts": {s: states.count(s) for s in STATE_LABELS}, "trust": tr,
                      "momentum": {"improving": sum(1 for x in ks if (x["momentum"] or {}).get("dir") == "improving"),
                                   "worsening": sum(1 for x in ks if (x["momentum"] or {}).get("dir") == "worsening")}})
        all_states += states
        all_base += base_states
        all_trust = add_trust(all_trust, tr) if all_trust else tr
    sc = score(all_states)
    return {"from": a, "to": b, "compare": mode, "compare_range": compare_range(mode, a, b, custom),
            "depts": depts, "score": sc,
            "base_score": score(all_base) if mode != "target" and all_base else None,
            "counts": {s: all_states.count(s) for s in STATE_LABELS},
            "trust": all_trust or {"verified": 0, "kpis": 0, "agreed": 0, "scored": 0}}
