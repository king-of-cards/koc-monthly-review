"""Rule-based written feedback for one period (also the fallback when the AI feedback fails).

Built only from numbers the dashboard shows. Every KPI is compared with its OWN history:

- One sentence per judged KPI: the value against its usual level (average of the 3 months before),
  with the change vs the compare period and, when true, a record ("best month since May 2026"):
  "Walk-ins 1,132, below its usual level of 1,465 (−22.7%); down 36.3% from October's 1,778."
- Wins = KPIs that are Better than usual; priorities = KPIs that are Worse (biggest gaps first). Steady
  KPIs are in neither. Neutral KPIs are never judged: they only appear as "rose / fell X%".
- Data housekeeping (to confirm, not enough history, not settled yet, no data, source errors, no source,
  and the Alert report's action items such as orders missing in POS) is listed only in `housekeeping`,
  grouped by the action it needs ([{title, owner, count, items}]).
- Cross-department and Store Sales insights are fixed rules over named KPIs (analysis/store.py); each
  fires only when its numbers exist.
- No invented causes: where the rules can't know why, the recommendation is a question to investigate.
- Never the words target, goal, on track or missed: there are no targets.
"""
from __future__ import annotations

import re

from ..analysis.period import STATE_LABELS, period_value, summary_text
from ..analysis.store import store_insights
from ..powerbi.fetch import fmt_value

JUDGED = ("better", "worse", "steady")
MOVE_MIN = 0.05          # changes smaller than this (in %) count as unchanged
HIGH_GAP = 20.0          # worse than usual by this much (in %) -> High priority
RECORD_MIN = 3           # "best month since X" only when X is at least this many months back

# Areas for the executive summary, matched on words of the department name.
AREAS = (("store", "Store", ("store", "pos")), ("social", "Social", ("social",)),
         ("support", "Support", ("support",)), ("ops", "Logistics and HR", ("logistic", "hr")))

# Recommendations that can point at related KPIs of the same department: (related keys, what to review).
RELATED = {
    "social_leads": (("social_ad_spend",), "review the campaigns and audiences"),
    "social_cost_per_lead": (("social_ad_spend", "social_leads"), "review where the spend went"),
    "social_ctr": (("social_paid_reach",), "review the ad creatives and audiences"),
    "social_profile_visit_rate": (("social_paid_reach",), "review which posts and ads bring profile visits"),
    "store_orders": (("store_walkins", "store_conversion_rate"),
                     "how much is footfall and how much is in-store conversion? Review"),
    "store_sales": (("store_walkins", "store_conversion_rate"),
                    "is it fewer walk-ins or fewer of them ordering? Review"),
    "store_walkins": ((), "what changed in footfall (ads, Google listing, season)? Review"),
    "store_conversion_rate": ((), "which branches and executives slipped? Review the branch and staff tables"),
    "store_budget_captured": ((), "are customers buying below the budget they gave? Review"),
    "support_chat_conversion": (("support_chats",), "is the chat volume affecting follow-up? Review"),
}


def _v(k: dict, v: float | None) -> str:
    return fmt_value(v, k["format"]) if v is not None else "no data"


def _area(dept_name: str) -> str | None:
    words = re.findall(r"[a-z]+", dept_name.lower())
    for key, _, kws in AREAS:
        if any(w.startswith(kw) for w in words for kw in kws):
            return key
    return None


def _signed(p: float) -> str:
    return f"{'+' if p > 0 else '−'}{abs(p):.1f}%"


def record_text(k: dict, b: int, months_full: list[str]) -> str | None:
    """'best month since May 2026' / 'lowest since March 2026' / 'best month on record' for month b.
    A high is "best month" for higher-is-better KPIs, else "highest"; a low is "best month" for
    lower-is-better KPIs, else "lowest". Only when the record reaches back RECORD_MIN+ months."""
    cur = period_value(k, b, b)["value"]
    if cur is None:
        return None
    have = [(j, period_value(k, j, j)["value"]) for j in range(b - 1, -1, -1)]
    have = [(j, v) for j, v in have if v is not None]
    if len(have) < RECORD_MIN:
        return None
    for high in (True, False):
        beaten = next((j for j, v in have if (v >= cur if high else v <= cur)), None)
        if beaten is not None and b - beaten <= RECORD_MIN:
            continue
        good = k["dir"] == ("higher" if high else "lower")
        word = "best month" if good else ("highest" if high else "lowest")
        return f"{word} on record" if beaten is None else f"{word} since {months_full[beaten]}"
    return None


# ---------- the context everything is phrased in ----------
class Ctx:
    def __init__(self, data: dict, res: dict):
        self.data, self.res = data, res
        mf = data["months_full"]
        a, b = res["from"], res["to"]
        self.b = b
        self.period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
        rng = res.get("compare_range")
        self.rng = rng if rng and 0 <= rng[0] <= rng[1] < len(mf) else None
        self.base_label = None          # "October" / "November 2025" / "Aug 26–Oct 26"
        self.base_month = None          # index, when the compare period is one month
        if self.rng:
            j0, j1 = self.rng
            if j0 == j1:
                self.base_month = j0
                same_year = mf[j0].split()[-1] == mf[b].split()[-1]
                self.base_label = mf[j0].split()[0] if same_year else mf[j0]
            else:
                ms = data.get("months") or mf
                self.base_label = f"{ms[j0]}–{ms[j1]}"

    def change(self, k: dict, r: dict) -> str | None:
        """'down 32.3% from October's ₹1,23,93,531'."""
        p, base = r["delta_pct"], r["base"]
        if p is None or base is None or not self.base_label:
            return None
        if abs(p) < MOVE_MIN:
            return f"unchanged from {self._of(k, base)}"
        return f"{'up' if p > 0 else 'down'} {abs(p):.1f}% from {self._of(k, base)}"

    def _of(self, k: dict, base: float) -> str:
        if self.base_month is not None:
            return f"{self.base_label}'s {_v(k, base)}"
        return f"{_v(k, base)} in {self.base_label}"

    def moved(self, k: dict, r: dict) -> str:
        """Plain direction, no judgement: 'Ad spend rose 154.3% to ₹2,74,013' (neutral-safe)."""
        p = r["delta_pct"]
        if abs(p) < MOVE_MIN:
            return f"{k['name']} was unchanged at {_v(k, r['value'])}"
        return f"{k['name']} {'rose' if p > 0 else 'fell'} {abs(p):.1f}% to {_v(k, r['value'])}"

    def record(self, k: dict) -> str | None:
        return record_text(k, self.b, self.data["months_full"]) if self.res["from"] == self.res["to"] else None


def usual_phrase(k: dict, r: dict) -> str:
    """'below its usual level of 1,465 (−22.7%)' / 'at its usual level of 1,465 (+1.2%)'."""
    gap = r["vs_usual"]
    where = ("at" if r["state"] == "steady" else "above" if gap > 0 else "below")
    return f"{where} its usual level of {_v(k, r['usual'])} ({_signed(gap)})"


# ---------- housekeeping ----------
# (key, title, who acts), in the order they are shown; empty groups are left out.
HK_GROUPS = (
    ("action", "Fix in the source data (Alert report)", "store manager"),
    ("confirm", "Confirm against Power BI", "report owner"),
    ("history", "Not enough history yet", "FYI"),
    ("settle", "Not settled yet", "FYI"),
    ("no_data", "No data this month", "FYI"),
    ("errors", "Source errors – fix in Power BI", "report owner"),
    ("no_source", "No Power BI source yet", "FYI"),
)


def housekeeping_item(k: dict, r: dict, ctx: Ctx | None = None) -> tuple[str, str | None] | None:
    """(group key, detail or None) for a KPI that needs housekeeping; None when it doesn't."""
    s = r["state"]
    if s == "no_source":
        return "no_source", None
    if s == "error":
        msg = str(k.get("error") or "").strip().rstrip(".")
        return "errors", msg[:80] or None
    if s == "to_confirm":
        return "confirm", (k.get("note") or "")[:120] or None
    if s == "info":
        return None
    if s == "action":
        if not r["value"]:
            return None                              # nothing to fix (0 or no data)
        detail = _v(k, r["value"])
        ch = ctx.change(k, r) if ctx else None
        return "action", detail + (f" ({ch})" if ch else "")
    if r["value"] is None:
        return "no_data", None
    if s == "not_settled":
        return "settle", "latest month still open"
    if s == "no_usual":
        return "history", f"{r['usual_have']} of the 3 months before have data"
    return None


def _groups(items: list[tuple[str, str]], owners: dict[str, str] | None = None) -> list[dict]:
    """[(group key, text)] -> [{title, owner, count, items}] in HK_GROUPS order, empty groups left out."""
    out = []
    for key, title, owner in HK_GROUPS:
        xs = [text for g, text in items if g == key]
        if xs:
            out.append({"title": title, "owner": (owners or {}).get(key, owner), "count": len(xs), "items": xs})
    return out


# ---------- build ----------
def build_feedback(data: dict, res: dict) -> dict:
    ctx = Ctx(data, res)
    rows = []                         # every visible KPI: dict(d, rd, k, r, area, hk, judged)
    hk_all, hk_by_dept = [], {}       # (group key, text)
    for d, rd in zip(data["depts"], res["depts"]):
        mine = hk_by_dept[d["name"]] = []
        if d.get("error"):
            text = f"the Power BI report could not be read ({str(d['error'])[:80]})"
            hk_all.append(("errors", f"{d['name']}: {text}"))
            mine.append(("errors", text[0].upper() + text[1:]))
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("hidden"):
                continue
            hk = housekeeping_item(k, r, ctx)
            rows.append({"d": d, "rd": rd, "k": k, "r": r, "area": _area(d["name"]),
                         "hk": bool(hk), "judged": r["state"] in JUDGED})
            if hk:
                group, detail = hk
                tail = f": {detail}" if detail else ""
                hk_all.append((group, f"{d['name']} · {k['name']}{tail}"))
                mine.append((group, f"{k['name']}{tail}"))
    owners = {"action": next((d.get("owner") for d in data["depts"]
                              if any(k.get("housekeeping") for k in d["kpis"])), None) or "store manager"}
    housekeeping = _groups(hk_all, owners)

    def usable(area: str, key: str) -> dict | None:
        """A KPI whose change may be described (insights): not a data problem, has a change."""
        for x in rows:
            if x["area"] == area and x["k"].get("key") == key and not x["hk"] and not x["k"].get("info") \
                    and x["r"]["value"] is not None and x["r"]["delta_pct"] is not None:
                return x
        return None

    def mv(x: dict) -> str:
        return ctx.moved(x["k"], x["r"])

    def sign(x: dict) -> int:
        p = x["r"]["delta_pct"]
        return 0 if abs(p) < MOVE_MIN else (1 if p > 0 else -1)

    def joiner(x: dict, y: dict) -> str:
        return " and " if sign(x) == sign(y) else " while "

    def kpi_line(x: dict) -> str:
        k, r = x["k"], x["r"]
        text = f"{k['name']} {_v(k, r['value'])}, {usual_phrase(k, r)}"
        extra = [e for e in (ctx.record(k), ctx.change(k, r)) if e]
        return text + (f"; {'; '.join(extra)}." if extra else ".")

    def gap(x: dict) -> float:      # vs usual, signed so that negative = worse
        g = x["r"]["vs_usual"] or 0
        return -g if x["k"]["dir"] == "lower" else g

    # ---- cross-department insights (each fires only when its numbers exist) ----
    insights, stories = [], {}
    store = store_insights(data, res, ctx.base_label)
    if ctx.base_label:
        on = f" (change vs {ctx.base_label})"
        ad, leads, cpl = (usable("social", n) for n in ("social_ad_spend", "social_leads", "social_cost_per_lead"))
        if ad and leads:
            text = mv(ad) + joiner(ad, leads) + mv(leads)
            if cpl:
                text += f"; {mv(cpl)}"
            insights.append(f"Spend vs results{on}: {text}.")
            stories["social"] = f"Social: {mv(ad)}{joiner(ad, leads)}{mv(leads)}."
        reach = usable("social", "social_paid_reach")
        if reach and leads:
            insights.append(f"Reach vs leads{on}: {mv(reach)}{joiner(reach, leads)}{mv(leads)}.")
        chats = usable("support", "support_chats")
        outcome = [x for x in (usable("support", "support_chat_conversion"), usable("support", "support_reply_minutes")) if x]
        if chats and outcome:
            insights.append(f"Support load vs outcome{on}: {mv(chats)}; " + " and ".join(mv(x) for x in outcome) + ".")
            stories["support"] = f"Support: {mv(chats)}{joiner(chats, outcome[0])}{mv(outcome[0])}."
        wi, sales = usable("store", "store_walkins"), usable("store", "store_sales")
        if wi and sales and leads:
            insights.append(f"Ads vs store footfall{on}: {mv(leads)}{joiner(leads, wi)}{mv(wi)}; {mv(sales)}.")
    insights += [f"Store: {line}" for line in store["lines"]]
    if store["lines"]:
        stories["store"] = f"Store: {store['lines'][0]}"
    worst = sorted((x for x in rows if x["r"]["state"] == "worse"), key=gap)
    if worst:
        x = worst[0]
        insights.append(f"Furthest from its usual level, the wrong way: {x['d']['name']} · {x['k']['name']} "
                        f"{_v(x['k'], x['r']['value'])} vs a usual {_v(x['k'], x['r']['usual'])} ({_signed(x['r']['vs_usual'])}).")

    # ---- priorities (Worse, biggest gap first) and wins (Better) ----
    def item(x: dict) -> str:
        k, r = x["k"], x["r"]
        ch = ctx.change(k, r)
        rec = ctx.record(k)
        return (f"{x['d']['name']} · {k['name']} · {_v(k, r['value'])} vs usual {_v(k, r['usual'])} "
                f"({_signed(r['vs_usual'])})" + (f" · {rec}" if rec else "") + (f" · {ch}" if ch else ""))
    priorities = [item(x) for x in worst]
    wins = [item(x) for x in sorted((x for x in rows if x["r"]["state"] == "better"), key=gap, reverse=True)]
    groups = [{"title": "Worse than usual", "items": priorities}] if priorities else []

    # ---- departments ----
    sections, plan = {}, []
    for d, rd in zip(data["depts"], res["depts"]):
        sm = rd["summary"]
        if sm["judged"]:
            few = f" (only {sm['judged']} KPI{'' if sm['judged'] == 1 else 's'} judged)" if sm["few"] else ""
            line = f"{summary_text(sm)}: {sm['verdict']}{few}."
        else:
            line = "Not judged yet: not enough history."
        mine = [x for x in rows if x["d"] is d and x["judged"]]
        key_first = lambda x: not x["k"].get("priority")  # noqa: E731
        well = [kpi_line(x) for x in sorted((x for x in mine if x["r"]["state"] == "better"), key=key_first)]
        attention_rows = sorted((x for x in mine if x["r"]["state"] == "worse"), key=lambda x: (key_first(x), gap(x)))
        attention = [kpi_line(x) for x in attention_rows]
        owner = d.get("owner") or "the department owner"
        recs = []
        for x in attention_rows:
            recs.append(_recommendation(x, owner, usable, ctx))
            k, r = x["k"], x["r"]
            plan.append({"priority": "High" if gap(x) <= -HIGH_GAP else "Medium", "department": d["name"],
                         "action": f"Investigate {k['name']}: {_v(k, r['value'])} vs a usual {_v(k, r['usual'])} "
                                   f"({_signed(r['vs_usual'])}).",
                         "owner": d.get("owner") or ""})
        sections[d["name"]] = {"summary": line, "went_well": well, "needs_attention": attention,
                               "recommendations": recs, "housekeeping": _groups(hk_by_dept[d["name"]], owners)}
    plan.sort(key=lambda a: a["priority"] != "High")

    summary = _summary(ctx, rows, stories, sections, len(hk_all), gap)
    return {"source": "rules", "period": ctx.period, "overall_summary": summary,
            "top_priorities": priorities, "priority_groups": groups, "wins": wins,
            "cross_department_insights": insights, "action_plan": plan, "sections": sections,
            "housekeeping": housekeeping}


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _recommendation(x: dict, owner: str, usable, ctx: Ctx) -> str:
    """One question-style line per Worse KPI: the gap to its usual level, related numbers, the owner."""
    k, r = x["k"], x["r"]
    head = f"{k['name']} {_v(k, r['value'])} vs a usual {_v(k, r['usual'])} ({_signed(r['vs_usual'])})"
    rel, ask = RELATED.get(k.get("key"), ((), None))
    related = [y for y in (usable(x["area"], n) for n in rel) if y]
    if ask and related and len(related) == len(rel) and ctx.base_label:
        parts = [f"{y['k']['name']} {_signed(y['r']['delta_pct'])} vs {ctx.base_label}" for y in related]
        return f"{head}, with {_and(parts)}: {ask} with {owner}."
    if ask:
        return f"{head}: {ask} with {owner}."
    since = f" since {ctx.base_label}" if ctx.base_label else ""
    return f"{head}: what changed{since}? Review with {owner}."


def _summary(ctx: Ctx, rows: list[dict], stories: dict, sections: dict, n_hk: int, gap) -> str:
    sm = ctx.res["summary"]
    n_depts = len(sections)
    if sm["judged"]:
        out = [f"{ctx.period}: across {n_depts} department{'' if n_depts == 1 else 's'}, {sm['better']} "
               f"{'KPI is' if sm['better'] == 1 else 'KPIs are'} better than usual, {sm['steady']} steady and "
               f"{sm['worse']} worse ({sm['verdict'].lower()})."]
    else:
        out = [f"{ctx.period}: nothing can be judged yet because there isn't enough history."]
    for key, _, _ in AREAS:
        if key in stories:
            out.append(stories[key])
            continue
        bits = []
        for name in sections:
            if _area(name) != key:
                continue
            mine = sorted((x for x in rows if x["d"]["name"] == name and x["r"]["state"] == "worse"), key=gap)
            if mine:
                x = mine[0]
                bits.append(f"{name}: {x['k']['name']} is worse than usual ({_v(x['k'], x['r']['value'])} vs a usual "
                            f"{_v(x['k'], x['r']['usual'])})")
        if bits:
            out.append("; ".join(bits) + ".")
    if n_hk:
        out.append(f"{n_hk} item{'' if n_hk == 1 else 's'} {'is' if n_hk == 1 else 'are'} listed under Data housekeeping.")
    return " ".join(out[:6])


# kept for callers that label states
def state_label(state: str) -> str:
    return STATE_LABELS.get(state, state)
