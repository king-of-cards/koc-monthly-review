"""Rule-based written feedback for one month (also the fallback when the AI feedback fails).

Written for department heads and management, in plain words. Built only from numbers the dashboard
shows. Every number is compared with its OWN history:

- "compared with the last 3 months" = the average of the 3 months before (never "usual level",
  "baseline", "KPI", "momentum" or "settled": see PLAIN_RULES, which the AI follows too).
- in_30_seconds: 3-5 sentences on what happened and why (overall picture, the Store footfall vs
  buying story, the biggest moves elsewhere, the records to fix).
- act_on: the 3 things to act on: the headline numbers furthest worse than usual first, each with
  its "what to do" line from kpis.yaml (`action`).
- Wins = numbers Better than usual; priorities = Worse (biggest gaps first). About-the-same numbers
  are in neither. Numbers where neither direction is better are never judged: only "rose / fell X%".
- Data housekeeping (being checked, too new to compare, too early to judge, no data, source
  problems, no source, the Alert report's records to fix, and notes such as Banjara Hills) is
  listed only in `housekeeping`, grouped by the action it needs ([{title, owner, count, items}]).
- Cross-department and Store Sales insights are fixed rules over named numbers (analysis/store.py);
  each fires only when its numbers exist.
- No invented causes: where the rules can't know why, the recommendation is a question to ask.
- Never the words target, goal, on track or missed: there are no targets.
"""
from __future__ import annotations

import re

from ..analysis.period import STATE_LABELS, period_value
from ..analysis.store import store_insights
from ..powerbi.fetch import fmt_plain

JUDGED = ("better", "worse", "steady")
MOVE_MIN = 0.05          # changes smaller than this (in %) count as unchanged
HIGH_GAP = 20.0          # worse than usual by this much (in %) -> High priority
RECORD_MIN = 3           # "best month since X" only when X is at least this many months back
ACT_ON = 3               # "3 things to act on"

# The plain-language rules both the rule-based and the AI feedback follow (the AI prompt quotes them;
# ai.check_wording rejects JARGON).
PLAIN_RULES = (
    "Write for department heads who are not data people: short sentences, everyday words.",
    "Say \"compared with the last 3 months\" or \"the 3-month average\", never \"usual level\" or \"baseline\".",
    "Say \"better than usual\", \"about the same\" or \"worse than usual\"; \"getting better / worse for N "
    "months\" for a run of months; \"too early to judge\" for a month still filling in; \"too new to "
    "compare\" when there is not enough history.",
    "Never use the words KPI, momentum, settled, baseline, Stw, conv or db: say \"number\", \"measure\" or "
    "the number's name.",
)

# Areas for the summary, matched on words of the department name.
AREAS = (("store", "Store", ("store", "pos")), ("social", "Social", ("social",)),
         ("support", "Support", ("support",)), ("ops", "Logistics and HR", ("logistic", "hr")))

# Recommendations that can point at related numbers of the same department: (related keys, what to ask).
RELATED = {
    "social_leads": (("social_ad_spend",), "ask what changed in the campaigns and audiences"),
    "social_cost_per_lead": (("social_ad_spend", "social_leads"), "ask where the extra spend went"),
    "social_ctr": (("social_paid_reach",), "review the ad pictures, text and audiences"),
    "social_profile_visit_rate": (("social_paid_reach",), "check which posts and ads bring people to our profile"),
    "store_orders": (("store_walkins", "store_conversion_rate"),
                     "is it fewer visitors or fewer of them buying? Check"),
    "store_sales": (("store_walkins", "store_conversion_rate"),
                    "is it fewer visitors or fewer of them buying? Check"),
    "store_walkins": ((), "what changed in footfall (ads, Google listing, season)? Check"),
    "store_conversion_rate": ((), "which branches and staff slipped? Look at the branch and staff tables"),
    "store_budget_captured": ((), "are customers buying below the budget they gave? Check"),
    "support_chat_conversion": (("support_chats",), "is the number of chats affecting follow-up? Check"),
}


def _v(k: dict, v: float | None) -> str:
    return fmt_plain(v, k["format"]) if v is not None else "no data"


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
    A high is "best month" for higher-is-better numbers, else "highest"; a low is "best month" for
    lower-is-better numbers, else "lowest". Only when the record reaches back RECORD_MIN+ months."""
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
        """'down 32.3% from October's ₹1.24 crore'."""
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
        """Plain direction, no judgement: 'Ad spend rose 154.3% to ₹2.7 lakh' (safe for neutral numbers)."""
        p = r["delta_pct"]
        if abs(p) < MOVE_MIN:
            return f"{k['name']} was unchanged at {_v(k, r['value'])}"
        return f"{k['name']} {'rose' if p > 0 else 'fell'} {abs(p):.1f}% to {_v(k, r['value'])}"

    def record(self, k: dict) -> str | None:
        return record_text(k, self.b, self.data["months_full"]) if self.res["from"] == self.res["to"] else None


def three_months(k: dict, r: dict) -> str:
    """'lower than the last 3 months (average 1,465)' / 'about the same as the last 3 months (average 1,465)'."""
    avg = f"(average {_v(k, r['usual'])})"
    if r["state"] == "steady":
        return f"about the same as the last 3 months {avg}"
    return f"{'higher' if r['vs_usual'] > 0 else 'lower'} than the last 3 months {avg}"


def run_text(r: dict) -> str | None:
    """'getting better for 3 months' / 'getting worse for 2 months'."""
    m = r.get("momentum")
    if not m:
        return None
    return f"getting {'better' if m['dir'] == 'improving' else 'worse'} for {m['months']} months"


# ---------- housekeeping ----------
# (key, title, who acts), in the order they are shown; empty groups are left out.
HK_GROUPS = (
    ("action", "Fix in the store records (Alert report)", "store manager"),
    ("notes", "Good to know", "FYI"),
    ("confirm", "Being checked against Power BI", "report owner"),
    ("history", "Too new to compare", "FYI"),
    ("settle", "Too early to judge", "FYI"),
    ("no_data", "No data this month", "FYI"),
    ("errors", "Problem reading the data – fix in Power BI", "report owner"),
    ("no_source", "No data source yet", "FYI"),
)


def housekeeping_item(k: dict, r: dict, ctx: Ctx | None = None) -> tuple[str, str | None] | None:
    """(group key, detail or None) for a number that needs housekeeping; None when it doesn't."""
    s = r["state"]
    if s == "no_source":
        return "no_source", None
    if s == "error":
        msg = str(k.get("error") or "").strip().rstrip(".")
        return "errors", msg[:80] or None
    if s == "to_confirm":
        return "confirm", None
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
        return "settle", "this month's figures are still coming in"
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
    rows = []                         # every visible number: dict(d, rd, k, r, area, hk, judged)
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
    for n in data.get("notices") or []:          # e.g. Banjara Hills' missing orders, not counted
        hk_all.append(("notes", f"{n['dept']} · {n['text']}"))
        hk_by_dept.setdefault(n["dept"], []).append(("notes", n["text"]))
    owners = {"action": next((d.get("owner") for d in data["depts"]
                              if any(k.get("housekeeping") for k in d["kpis"])), None) or "store manager"}
    housekeeping = _groups(hk_all, owners)

    def usable(area: str, key: str) -> dict | None:
        """A number whose change may be described (insights): not a data problem, has a change."""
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
        text = f"{k['name']}: {_v(k, r['value'])}, {three_months(k, r)}"
        extra = [e for e in (ctx.record(k), run_text(r), ctx.change(k, r)) if e]
        return text + (f"; {'; '.join(extra)}." if extra else ".")

    def gap(x: dict) -> float:      # vs the 3-month average, signed so that negative = worse
        g = x["r"]["vs_usual"] or 0
        return -g if x["k"]["dir"] == "lower" else g

    # ---- cross-department insights (each fires only when its numbers exist) ----
    insights, stories = [], {}
    store = store_insights(data, res, ctx.base_label)
    if ctx.base_label:
        on = f" (change from {ctx.base_label})"
        ad, leads, cpl = (usable("social", n) for n in ("social_ad_spend", "social_leads", "social_cost_per_lead"))
        if ad and leads:
            text = mv(ad) + joiner(ad, leads) + mv(leads)
            if cpl:
                text += f"; {mv(cpl)}"
            insights.append(f"Ad spend and what it brought{on}: {text}.")
            stories["social"] = f"Social media: {mv(ad)}{joiner(ad, leads)}{mv(leads)}."
        reach = usable("social", "social_paid_reach")
        if reach and leads:
            insights.append(f"People reached and enquiries{on}: {mv(reach)}{joiner(reach, leads)}{mv(leads)}.")
        chats = usable("support", "support_chats")
        outcome = [x for x in (usable("support", "support_chat_conversion"), usable("support", "support_reply_minutes")) if x]
        if chats and outcome:
            insights.append(f"Chat volume and results{on}: {mv(chats)}; " + " and ".join(mv(x) for x in outcome) + ".")
            stories["support"] = f"Customer support: {mv(chats)}{joiner(chats, outcome[0])}{mv(outcome[0])}."
        wi, sales = usable("store", "store_walkins"), usable("store", "store_sales")
        if wi and sales and leads:
            insights.append(f"Ads and store visits{on}: {mv(leads)}{joiner(leads, wi)}{mv(wi)}; {mv(sales)}.")
    insights += [f"Store: {line}" for line in store["lines"]]
    worst = sorted((x for x in rows if x["r"]["state"] == "worse"), key=gap)
    if worst:
        x = worst[0]
        insights.append(f"Furthest worse than usual: {x['d']['name']} · {x['k']['name']} "
                        f"{_v(x['k'], x['r']['value'])} against a 3-month average of {_v(x['k'], x['r']['usual'])} ({_signed(x['r']['vs_usual'])}).")

    # ---- priorities (Worse, biggest gap first) and wins (Better) ----
    def item(x: dict) -> str:
        k, r = x["k"], x["r"]
        extra = [e for e in (ctx.record(k), run_text(r), ctx.change(k, r)) if e]
        return (f"{x['d']['name']} · {k['name']}: {_v(k, r['value'])}, {three_months(k, r)}"
                + "".join(f" · {e}" for e in extra))
    priorities = [item(x) for x in worst]
    wins = [item(x) for x in sorted((x for x in rows if x["r"]["state"] == "better"), key=gap, reverse=True)]
    groups = [{"title": "Worse than usual", "items": priorities}] if priorities else []

    # ---- departments ----
    sections, plan = {}, []
    for d, rd in zip(data["depts"], res["depts"]):
        sm = rd["summary"]
        if sm["judged"]:
            few = f" Only {sm['judged']} number{'' if sm['judged'] == 1 else 's'} could be compared." if sm["few"] else ""
            line = (f"{sm['verdict']}: {sm['better']} better, {sm['steady']} about the same and "
                    f"{sm['worse']} worse than the last 3 months.{few}")
        else:
            line = "Too new to compare: not enough months of data yet."
        mine = [x for x in rows if x["d"] is d and x["judged"]]
        head_first = lambda x: not x["k"].get("headline")  # noqa: E731
        well = [kpi_line(x) for x in sorted((x for x in mine if x["r"]["state"] == "better"), key=head_first)]
        attention_rows = sorted((x for x in mine if x["r"]["state"] == "worse"), key=lambda x: (head_first(x), gap(x)))
        attention = [kpi_line(x) for x in attention_rows]
        owner = d.get("owner") or "the department head"
        recs = []
        for x in attention_rows:
            recs.append(_recommendation(x, owner, usable, ctx))
            plan.append({"priority": "High" if gap(x) <= -HIGH_GAP else "Medium", "department": d["name"],
                         "action": _act_text(x), "owner": d.get("owner") or "", "headline": bool(x["k"].get("headline")),
                         "_gap": gap(x)})
        sections[d["name"]] = {"summary": line, "went_well": well, "needs_attention": attention,
                               "recommendations": recs, "housekeeping": _groups(hk_by_dept.get(d["name"], []), owners)}
    plan.sort(key=lambda a: a["priority"] != "High")

    act_on = _act_on(plan, data, res)
    for a in plan:
        a.pop("_gap", None)
        a.pop("headline", None)
    summary = _summary(ctx, rows, stories, sections, len(hk_all), gap)
    return {"source": "rules", "period": ctx.period, "overall_summary": summary,
            "in_30_seconds": _in_30_seconds(ctx, rows, stories, store, gap, data, res),
            "act_on": act_on,
            "top_priorities": priorities, "priority_groups": groups, "wins": wins,
            "cross_department_insights": insights, "action_plan": plan, "sections": sections,
            "housekeeping": housekeeping}


def _act_text(x: dict) -> str:
    """'Walk-ins: 1,132 against a 3-month average of 1,465 (−22.7%). Fewer visitors means ...'."""
    k, r = x["k"], x["r"]
    what = (k.get("action") or "").strip() or "Ask the team what changed this month."
    return (f"{k['name']}: {_v(k, r['value'])} against a 3-month average of {_v(k, r['usual'])} "
            f"({_signed(r['vs_usual'])}). {what}")


def _act_on(plan: list[dict], data: dict, res: dict) -> list[str]:
    """The 3 things to act on: headline numbers worse than usual (biggest gap first), then other
    worse numbers, then missing orders still awaiting a reason."""
    ranked = sorted(plan, key=lambda a: (not a["headline"], a["_gap"]))
    out = [f"{a['department']} – {a['action']}" + (f" ({a['owner']})" if a["owner"] else "") for a in ranked[:ACT_ON]]
    if len(out) < ACT_ON:
        for d, rd in zip(data["depts"], res["depts"]):
            for k, r in zip(d["kpis"], rd["kpis"]):
                if k.get("key") == "store_missing_awaiting_reason" and r["value"]:
                    out.append(f"{d['name']} – {_v(k, r['value'])} orders missing from the store billing system "
                               f"still have no reason written. Ask the branches to fill them in ({d.get('owner') or 'store manager'}).")
    return out[:ACT_ON]


def _n(n: int) -> str:
    """'1 number was' / '3 numbers were'."""
    return f"{n} number was" if n == 1 else f"{n} numbers were"


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _recommendation(x: dict, owner: str, usable, ctx: Ctx) -> str:
    """One question-style line per Worse number: the gap to the 3-month average, related numbers, the owner."""
    k, r = x["k"], x["r"]
    head = f"{k['name']} {_v(k, r['value'])} against a 3-month average of {_v(k, r['usual'])} ({_signed(r['vs_usual'])})"
    rel, ask = RELATED.get(k.get("key"), ((), None))
    related = [y for y in (usable(x["area"], n) for n in rel) if y]
    if ask and related and len(related) == len(rel) and ctx.base_label:
        parts = [f"{y['k']['name']} {_signed(y['r']['delta_pct'])} from {ctx.base_label}" for y in related]
        return f"{head}, with {_and(parts)}: {ask} with the {owner}."
    if ask:
        return f"{head}: {ask} with the {owner}."
    since = f" since {ctx.base_label}" if ctx.base_label else ""
    return f"{head}: what changed{since}? Ask the {owner}."


def _summary(ctx: Ctx, rows: list[dict], stories: dict, sections: dict, n_hk: int, gap) -> str:
    sm = ctx.res["summary"]
    n_depts = len(sections)
    if sm["judged"]:
        out = [f"{ctx.period}: across {n_depts} department{'' if n_depts == 1 else 's'}, {sm['better']} "
               f"number{' was' if sm['better'] == 1 else 's were'} better than usual, {sm['steady']} about the same and "
               f"{sm['worse']} worse ({sm['verdict'].lower()})."]
    else:
        out = [f"{ctx.period}: nothing can be compared yet because there are not enough months of data."]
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
                bits.append(f"{name}: {x['k']['name']} is worse than usual ({_v(x['k'], x['r']['value'])} against a "
                            f"3-month average of {_v(x['k'], x['r']['usual'])})")
        if bits:
            out.append("; ".join(bits) + ".")
    if n_hk:
        out.append(f"{n_hk} item{'' if n_hk == 1 else 's'} {'is' if n_hk == 1 else 'are'} listed under Data housekeeping.")
    return " ".join(out[:6])


def _find(rows: list[dict], key: str) -> dict | None:
    return next((x for x in rows if x["k"].get("key") == key and x["r"]["value"] is not None), None)


def _mark(ctx: Ctx, x: dict) -> str | None:
    """'lowest in 6 months' / 'best month since May 2026' for the month, when true."""
    six = x["r"].get("six")
    if six and (six["at_low"] or six["at_high"]):
        word = "lowest" if six["at_low"] else "highest"
        return f"{word} in {six['months']} months"
    return ctx.record(x["k"])


def _in_30_seconds(ctx: Ctx, rows: list[dict], stories: dict, store: dict, gap, data: dict, res: dict) -> list[str]:
    """3-5 plain sentences: the overall picture, why (Store footfall vs buying, other links), the
    biggest moves of headline numbers elsewhere, and the records to fix."""
    sm = res["summary"]
    out = []
    if sm["judged"]:
        out.append(f"{ctx.period} was {sm['verdict'][0].lower() + sm['verdict'][1:]}: {_n(sm['better'])} better "
                   f"than usual, {sm['worse']} worse and {sm['steady']} about the same, compared with the 3 months before.")
    else:
        out.append(f"{ctx.period}: there are not enough months of data yet to compare.")
    # Store: fewer / more visitors and how many of them bought
    wi, cr = _find(rows, "store_walkins"), _find(rows, "store_conversion_rate")
    if wi and cr and wi["r"]["usual"] and cr["r"]["usual"] and wi["r"]["state"] in JUDGED and cr["r"]["state"] in JUDGED:
        w_up, c_up = wi["r"]["vs_usual"] > 0, cr["r"]["vs_usual"] > 0
        mark = _mark(ctx, wi)
        visits = (f"{'More' if w_up else 'Fewer'} people visited the stores ({_v(wi['k'], wi['r']['value'])}"
                  f"{', ' + mark if mark else ''}; the 3-month average is {_v(wi['k'], wi['r']['usual'])})")
        per100 = round(cr["r"]["value"] * 100)
        buy = (f"{'more' if c_up else 'fewer'} of them bought: {per100} of every 100, against "
               f"{round(cr['r']['usual'] * 100)} on average")
        if cr["r"]["state"] == "steady":
            buy = f"about as many of them bought as usual ({per100} of every 100)"
        joiner = "and" if (w_up == c_up or cr["r"]["state"] == "steady") else "but"
        sales = _find(rows, "store_sales")
        tail = ""
        if sales and sales["r"]["state"] in JUDGED and sales["r"]["usual"]:
            tail = f" Store sales were {_v(sales['k'], sales['r']['value'])}, {three_months(sales['k'], sales['r'])}."
        out.append(f"{visits}, {joiner} {buy}.{tail}")
    for key in ("social", "support"):
        if key in stories and len(out) < 4:
            out.append(stories[key])
    # the biggest move among the other departments' headline numbers
    taken = {"store", "social", "support"} & ({"store"} | set(stories))
    moves = sorted((x for x in rows if x["k"].get("headline") and x["r"]["state"] in ("better", "worse")
                    and x["area"] not in taken), key=lambda x: -abs(gap(x)))
    seen = set()
    for x in moves:
        if len(out) >= 4:
            break
        if x["d"]["name"] in seen:
            continue
        seen.add(x["d"]["name"])
        k, r = x["k"], x["r"]
        out.append(f"{x['d']['name']}: {k['name']} was {'better' if r['state'] == 'better' else 'worse'} than usual "
                   f"at {_v(k, r['value'])}, against a 3-month average of {_v(k, r['usual'])}.")
    # records to fix
    awaiting = _find(rows, "store_missing_awaiting_reason")
    missing = _find(rows, "store_orders_missing_in_pos")
    if missing and missing["r"]["value"]:
        line = (f"{_v(missing['k'], missing['r']['value'])} store orders are missing from the billing system")
        if awaiting and awaiting["r"]["value"]:
            line += f"; {_v(awaiting['k'], awaiting['r']['value'])} of them still have no reason written"
        out.append(line + ".")
    return out[:5]


# kept for callers that label states
def state_label(state: str) -> str:
    return STATE_LABELS.get(state, state)
