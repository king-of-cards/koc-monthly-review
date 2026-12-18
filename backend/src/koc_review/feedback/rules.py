"""Rule-based written feedback for one period (also the fallback when the AI feedback fails).

Built only from numbers the dashboard shows. The rules:

- One comparison basis per line. Every scored KPI is judged against its TARGET (on target / slightly
  off target / off target), and the change vs the compare period is added as context in the same
  sentence ("Store Sales ₹83,94,938, on target (₹82,92,810); down 32.3% from October's ₹1,23,93,531.").
- A KPI is in went_well (on target) or needs_attention (watch / off track), never both.
- Neutral KPIs are never judged: they only appear as "rose / fell X%" in the summary or insights.
- Data housekeeping (to confirm, no data, source errors, targets still needed, not settled yet,
  unreliable baselines) is listed only in `housekeeping`, never in went_well / needs_attention /
  recommendations / priorities / action plan.
- Cross-department insights are fixed rules over named KPIs; each fires only when its numbers exist.
- No invented causes: where the rules can't know why, the recommendation is a question to investigate.
"""
from __future__ import annotations

import re
import statistics

from ..analysis.period import based_on, low_confidence, period_value, score_text
from ..powerbi.fetch import fmt_value

JUDGED = ("good", "watch", "bad")
STATUS_WORDS = {"good": "on target", "watch": "slightly off target", "bad": "off target"}
PEAK_MONTHS = 6          # "down from October's 6-month high"
OUTLIER_X = 2.0          # a baseline month > 2x the median of the other months makes the baseline unreliable
MOVE_MIN = 0.05          # changes smaller than this (in %) count as unchanged

# Areas for the executive summary, matched on words of the department name.
AREAS = (("store", "Store", ("store", "pos")), ("social", "Social", ("social",)),
         ("support", "Support", ("support",)), ("ops", "Logistics and HR", ("logistic", "hr")))

# Recommendations that can point at a related KPI of the same department: (related KPIs, what to review).
RELATED = {
    ("social", "Leads"): (("Ad Spend",), "review campaign targeting"),
    ("social", "Cost per Lead"): (("Ad Spend", "Leads"), "review where the spend went"),
    ("social", "CTR %"): (("Paid reach",), "review the ad creatives and audiences"),
    ("social", "Profile Visit Rate"): (("Paid reach",), "review which posts and ads bring profile visits"),
    ("store", "Bills"): (("Gross Walk-ins",), "how much is footfall and how much is in-store conversion?"
                                              " Review"),
    ("store", "Gross Walk-ins"): ((), "what changed in footfall? Review"),
    ("support", "Conversion Rate"): (("Chats Attended",), "is the chat volume affecting follow-up? Review"),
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


# ---------- kept for callers / older tests ----------
SKIPPED_STATES = ("to_confirm", "info", "no_source", "error", "not_settled")


def eligible(k: dict, r: dict) -> bool:
    """May this KPI's change be described at all (insights, summary)?"""
    return not (k.get("confirm") or k.get("info") or k.get("hidden") or k.get("unavailable")
                or k.get("error")) and r["state"] not in SKIPPED_STATES


def describe_change(k: dict, r: dict) -> str | None:
    """'Ad Spend rose 154.3% to ₹2,74,013 (worse)'; None when there is nothing to compare."""
    p = r["delta_pct"]
    if p is None or r["value"] is None:
        return None
    if p == 0:
        text = f"{k['name']} was unchanged at {_v(k, r['value'])}"
    else:
        text = f"{k['name']} {'rose' if p > 0 else 'fell'} {abs(p):.1f}% to {_v(k, r['value'])}"
    b = r["better"]
    if b is None or b == 0:
        return text
    return f"{text} ({'better' if b > 0 else 'worse'})"


# ---------- the context everything is phrased in ----------
class Ctx:
    def __init__(self, data: dict, res: dict):
        self.data, self.res = data, res
        mf = data["months_full"]
        a, b = res["from"], res["to"]
        self.period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
        rng = res.get("compare_range") if res.get("compare") != "target" else None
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

    def peak(self, k: dict) -> bool:
        """Was the compare month the highest of the PEAK_MONTHS months ending there (all with data)?"""
        j = self.base_month
        if j is None or j - PEAK_MONTHS + 1 < 0:
            return False
        vals = [period_value(k, i, i)["value"] for i in range(j - PEAK_MONTHS + 1, j + 1)]
        return all(v is not None for v in vals) and vals[-1] > max(vals[:-1])

    def change(self, k: dict, r: dict) -> str | None:
        """'down 32.3% from October's ₹1,23,93,531' (or '…from October's 6-month high of …')."""
        p, base = r["delta_pct"], r["base"]
        if p is None or base is None or not self.base_label:
            return None
        if abs(p) < MOVE_MIN:
            return f"unchanged from {self._of(k, base)}"
        word = "up" if p > 0 else "down"
        if p < 0 and self.peak(k):
            return f"{word} {abs(p):.1f}% from {self.base_label}'s {PEAK_MONTHS}-month high of {_v(k, base)}"
        return f"{word} {abs(p):.1f}% from {self._of(k, base)}"

    def _of(self, k: dict, base: float) -> str:
        if self.base_month is not None:
            return f"{self.base_label}'s {_v(k, base)}"
        return f"{_v(k, base)} in {self.base_label}"

    def moved(self, k: dict, r: dict) -> str:
        """Plain direction, no judgement: 'Ad Spend rose 154.3% to ₹2,74,013' (neutral-safe)."""
        p = r["delta_pct"]
        if abs(p) < MOVE_MIN:
            return f"{k['name']} was unchanged at {_v(k, r['value'])}"
        verb = "rose" if p > 0 else "fell"
        if p < 0 and self.peak(k):
            return (f"{k['name']} {verb} {abs(p):.1f}% from {self.base_label}'s {PEAK_MONTHS}-month high "
                    f"to {_v(k, r['value'])}")
        return f"{k['name']} {verb} {abs(p):.1f}% to {_v(k, r['value'])}"


# ---------- housekeeping ----------
_BASIS = re.compile(r"^avg ([A-Z][a-z]{2})(?: (\d{4}))?(?:–([A-Z][a-z]{2}))? (\d{4})$")
_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def baseline_window(k: dict, month_keys: list[str]) -> list[int]:
    """Month indexes behind a baseline target ('avg Aug–Oct 2026'); [] when unknown."""
    m = _BASIS.match(k.get("target_basis") or "")
    if not m or m.group(1) not in _MON or (m.group(3) and m.group(3) not in _MON):
        return []
    m1, y1, m2, y2 = m.group(1), m.group(2) or m.group(4), m.group(3) or m.group(1), m.group(4)
    start, end = f"{y1}-{_MON.index(m1) + 1:02d}", f"{y2}-{_MON.index(m2) + 1:02d}"
    if start not in month_keys or end not in month_keys:
        return []
    return list(range(month_keys.index(start), month_keys.index(end) + 1))


def baseline_issue(k: dict, data: dict) -> str | None:
    """Why a baseline target can't be trusted: one month > 2x the median of the other months."""
    if k.get("target_source") != "baseline" or k.get("target") is None:
        return None
    window = [(i, period_value(k, i, i)["value"]) for i in baseline_window(k, data["month_keys"])]
    window = [(i, v) for i, v in window if v is not None]
    if len(window) < 3:
        return None
    for i, v in window:
        others = [x for j, x in window if j != i]
        med = statistics.median(others)
        if med > 0 and v > OUTLIER_X * med:
            rest = " and ".join(_v(k, x) for x in others) if len(others) == 2 else f"median {_v(k, med)}"
            return (f"baseline target {_v(k, k['target'])} ({k['target_basis']}) is unreliable: "
                    f"{data['months_full'][i]} was {_v(k, v)}, more than twice the other months ({rest}); "
                    "agree a target instead")
    return None


def housekeeping_reason(k: dict, r: dict, period: str) -> str | None:
    s = r["state"]
    if s == "no_source":
        return "no Power BI source yet"
    if s == "error":
        msg = str(k.get("error") or "").strip().rstrip(".")
        return f"source error in Power BI{f' ({msg[:80]})' if msg else ''}; fix the measure"
    if s == "to_confirm":
        return ("numbers verified; agree a target before it is scored" if k.get("verified")
                else "to confirm against Power BI before it is scored (output/fetch/verify.md)")
    if s == "info":
        return None
    if r["value"] is None:
        return f"no data for {period}"
    if s == "not_settled":
        return "latest month not settled yet (orders still open); judged once it settles"
    if s == "no_target":
        return "needs an agreed target before it is scored"
    return None


# ---------- build ----------
def build_feedback(data: dict, res: dict) -> dict:
    ctx = Ctx(data, res)
    rows = []                         # every visible KPI: dict(d, rd, k, r, area, hk, judged)
    housekeeping, hk_by_dept = [], {}
    for d, rd in zip(data["depts"], res["depts"]):
        hk_by_dept[d["name"]] = []
        if d.get("error"):
            item = f"the Power BI report could not be read ({str(d['error'])[:80]})"
            housekeeping.append(f"{d['name']} · {item}.")
            hk_by_dept[d["name"]].append(item[0].upper() + item[1:] + ".")
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("hidden"):
                continue
            why = housekeeping_reason(k, r, ctx.period)
            base_bad = baseline_issue(k, data) if r["state"] in JUDGED else None
            row = {"d": d, "rd": rd, "k": k, "r": r, "area": _area(d["name"]),
                   "hk": bool(why), "judged": r["state"] in JUDGED and not why and not base_bad}
            rows.append(row)
            for item in (why, base_bad):
                if item:
                    housekeeping.append(f"{d['name']} · {k['name']}: {item}.")
                    hk_by_dept[d["name"]].append(f"{k['name']}: {item}.")

    def usable(area: str, name: str) -> dict | None:
        """A KPI whose change may be described (insights): not a data problem, has a change."""
        for x in rows:
            if x["area"] == area and x["k"]["name"] == name and not x["hk"] and not x["k"].get("info") \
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

    def status_line(x: dict) -> str:
        k, r = x["k"], x["r"]
        text = f"{k['name']} {_v(k, r['value'])}, {STATUS_WORDS[r['state']]} ({_v(k, r['target'])})"
        ch = ctx.change(k, r)
        return text + (f"; {ch}." if ch else ".")

    def gap(x: dict) -> float:      # how far from target, signed so that negative = worse
        r, k = x["r"], x["k"]
        g = (r["value"] - r["target"]) / abs(r["target"])
        return -g if k["dir"] == "lower" else g

    # ---- cross-department insights (each fires only when its numbers exist) ----
    insights, stories = [], {}
    if ctx.base_label:
        on = f" (change vs {ctx.base_label})"
        ad, leads, cpl = usable("social", "Ad Spend"), usable("social", "Leads"), usable("social", "Cost per Lead")
        if ad and leads:
            text = mv(ad) + joiner(ad, leads) + mv(leads)
            if cpl:
                text += f"; {mv(cpl)}"
            insights.append(f"Spend vs results{on}: {text}.")
            stories["social"] = (f"Social: {mv(ad)}{joiner(ad, leads)}{mv(leads)}"
                                 + (f", and Cost per Lead is {_v(cpl['k'], cpl['r']['value'])} against a "
                                    f"{_v(cpl['k'], cpl['r']['target'])} target" if cpl and cpl["judged"] else "")
                                 + ".")
        reach = usable("social", "Paid reach")
        if reach and leads:
            insights.append(f"Reach vs leads{on}: {mv(reach)}{joiner(reach, leads)}{mv(leads)}.")
        wi, bills, sales = (usable("store", n) for n in ("Gross Walk-ins", "Bills", "Store Sales"))
        conv = usable("store", "Conversion Rate %")
        if wi and bills and sales:
            text = f"{mv(wi)}, {mv(bills)} and {mv(sales)}"
            if conv:
                text += f"; {mv(conv)}"
            insights.append(f"Store funnel{on}: {text}.")
            st = f" ({STATUS_WORDS[sales['r']['state']]})" if sales["judged"] else ""
            stories["store"] = (f"Store: {mv(sales)}{st}, with Gross Walk-ins {_short(wi)} and Bills {_short(bills)}"
                                + (f"; Conversion Rate % {_short(conv, to=True)}" if conv else "") + ".")
        chats = usable("support", "Chats Attended")
        outcome = [x for x in (usable("support", "Conversion Rate"), usable("support", "Avg Response Time")) if x]
        if chats and outcome:
            insights.append(f"Support load vs outcome{on}: {mv(chats)}; " + " and ".join(mv(x) for x in outcome) + ".")
            first = outcome[0]
            st = f" ({STATUS_WORDS[first['r']['state']]})" if first["judged"] else ""
            stories["support"] = f"Support: {mv(chats)}{joiner(chats, first)}{mv(first)}{st}."
        drops = [x for x in rows if x["r"]["state"] in JUDGED and x["k"]["dir"] == "higher"
                 and x["r"]["delta_pct"] is not None and x["r"]["delta_pct"] <= -MOVE_MIN]
        if drops:
            x = min(drops, key=lambda x: x["r"]["delta_pct"])
            insights.append(f"Largest drop among scored KPIs{on}: {x['d']['name']} · {mv(x)}.")

    # ---- priorities: off track (worst gap first), then watch ----
    judged = [x for x in rows if x["judged"]]
    groups = []
    for state, title in (("bad", "Off track"), ("watch", "Watch")):
        xs = sorted((x for x in judged if x["r"]["state"] == state), key=gap)
        items = []
        for x in xs:
            k, r = x["k"], x["r"]
            ch = ctx.change(k, r)
            items.append(f"{x['d']['name']} · {k['name']} · {_v(k, r['value'])} vs target {_v(k, r['target'])}"
                         + (f" · {ch}" if ch else ""))
        if items:
            groups.append({"title": title, "items": items})
    priorities = [f"{g['title']} · {it}" for g in groups for it in g["items"]]

    # ---- departments ----
    sections, plan = {}, []
    for d, rd in zip(data["depts"], res["depts"]):
        dc = rd["counts"]
        if rd["score"]["score"] is not None:
            lc = ", low confidence" if low_confidence(rd["score"]) else ""
            line = (f"Health {rd['score']['score']}/100 ({score_text(rd['score'])}; {based_on(rd['score'])}{lc}): "
                    f"{dc['good']} on track, {dc['watch']} watch, {dc['bad']} off track.")
        else:
            line = "Not scored yet (no targets)."
        mine = [x for x in judged if x["d"] is d]
        well = [status_line(x) for x in mine if x["r"]["state"] == "good"]
        attention_rows = sorted((x for x in mine if x["r"]["state"] in ("bad", "watch")),
                                key=lambda x: (x["r"]["state"] != "bad", gap(x)))
        attention = [status_line(x) for x in attention_rows]
        owner = d.get("owner") or "the department owner"
        recs = []
        for x in attention_rows:
            recs.append(_recommendation(x, owner, usable, ctx))
            k, r = x["k"], x["r"]
            plan.append({"priority": "High" if r["state"] == "bad" else "Medium", "department": d["name"],
                         "action": f"Investigate {k['name']}: {_v(k, r['value'])} vs target {_v(k, r['target'])}.",
                         "owner": d.get("owner") or ""})
        sections[d["name"]] = {"summary": line, "went_well": well, "needs_attention": attention,
                               "recommendations": recs, "housekeeping": hk_by_dept[d["name"]]}
    plan.sort(key=lambda a: a["priority"] != "High")

    summary = _summary(ctx, rows, stories, sections, len(housekeeping), status_line, gap)
    return {"source": "rules", "period": ctx.period, "overall_summary": summary,
            "top_priorities": priorities, "priority_groups": groups,
            "cross_department_insights": insights, "action_plan": plan, "sections": sections,
            "housekeeping": housekeeping}


def _short(x: dict, to: bool = False) -> str:
    """'down 36.3%' (or 'up 12.7% to 43.7%')."""
    p = x["r"]["delta_pct"]
    if abs(p) < MOVE_MIN:
        return "unchanged"
    text = f"{'up' if p > 0 else 'down'} {abs(p):.1f}%"
    return text + (f" to {_v(x['k'], x['r']['value'])}" if to else "")


def _recommendation(x: dict, owner: str, usable, ctx: Ctx) -> str:
    """One question-style line per watch / off-track KPI: the gap, related numbers, the owner."""
    k, r = x["k"], x["r"]
    gap = f"{_v(k, r['value'])} vs target {_v(k, r['target'])}"
    rel, ask = RELATED.get((x["area"], k["name"]), ((), None))
    related = [y for y in (usable(x["area"], n) for n in rel) if y]
    if ask and r["delta_pct"] is not None and related and len(related) == len(rel):
        parts = [f"{k['name']} {_signed(r['delta_pct'])}"] + \
                [f"{y['k']['name']} {_signed(y['r']['delta_pct'])}" for y in related]
        same = all((y["r"]["delta_pct"] > 0) == (r["delta_pct"] > 0) for y in related)
        lead = parts[0] + (" and " if same else " while ") + " and ".join(parts[1:])
        return f"{lead} ({gap}): {ask} with {owner}."
    since = f" since {ctx.base_label}" if ctx.base_label else ""
    if ask and not rel:
        return f"{k['name']} {gap}: {ask} with {owner}."
    return f"{k['name']} {gap}: what changed{since}? Review with {owner}."


def _summary(ctx: Ctx, rows: list[dict], stories: dict, sections: dict, n_hk: int, status_line, gap) -> str:
    res = ctx.res
    c = res["counts"]
    scored = c["good"] + c["watch"] + c["bad"]
    if scored:
        out = [f"{ctx.period}: overall health {res['score']['score']}/100 ({score_text(res['score'])}), with "
               f"{c['good']} of {scored} scored KPIs on target, {c['watch']} slightly off and {c['bad']} off target."]
    else:
        out = [f"{ctx.period}: nothing is scored yet because no targets are set."]
    for key, label, _ in AREAS:
        if key in stories:
            out.append(stories[key])
            continue
        depts = []
        for name, sec in sections.items():
            if _area(name) != key:
                continue
            mine = [x for x in rows if x["d"]["name"] == name and x["judged"]]
            score = next(x["rd"]["score"]["score"] for x in rows if x["d"]["name"] == name) if mine else None
            if not mine or score is None:
                continue
            worst = sorted((x for x in mine if x["r"]["state"] in ("bad", "watch")), key=gap)
            if worst:
                x = worst[0]
                depts.append(f"{name} {score}/100, {x['k']['name']} {_v(x['k'], x['r']['value'])} "
                             f"{STATUS_WORDS[x['r']['state']]} ({_v(x['k'], x['r']['target'])})")
            else:
                depts.append(f"{name} {score}/100 with every judged KPI on target")
        if depts:
            out.append("; ".join(depts) + ".")
    unscored = [n for n, s in sections.items() if s["summary"].startswith("Not scored")]
    bits = []
    if unscored and scored:
        names = unscored[0] if len(unscored) == 1 else ", ".join(unscored[:-1]) + " and " + unscored[-1]
        bits.append(f"{names} {'is' if len(unscored) == 1 else 'are'} not scored yet")
    if n_hk:
        bits.append(f"{n_hk} item{'' if n_hk == 1 else 's'} {'is' if n_hk == 1 else 'are'} listed under "
                    "Data housekeeping")
    if bits:
        clause = " and ".join(bits)
        if len(out) >= 5:
            out[-1] = out[-1][:-1] + f"; {clause}."
        else:
            out.append(clause[0].upper() + clause[1:] + ".")
    return " ".join(out[:5])
