"""Rule-based written feedback for one period (used until AI feedback is added in Step 5).

Built only from numbers the dashboard shows: statuses vs target, change vs the compare period,
and data problems (no data, errors, KPIs to confirm). Nothing is capped: every item is listed.

Wording: a change states the number's actual direction ("rose" / "fell") and, separately, whether
that is better or worse for the KPI ("Ad Spend rose 154.3% to ₹2,74,013 (worse)"). Neutral KPIs
get no better/worse. KPIs that are to confirm, info only, hidden, unavailable, in error or not
settled yet (settle_months) are left
out of went well / needs attention / insights / movers (they only appear as "confirm" or "fix the
source" items).
"""
from __future__ import annotations

from ..analysis.period import STATE_LABELS, based_on, low_confidence, score_text
from ..powerbi.fetch import fmt_value


def _v(k: dict, v: float | None) -> str:
    return fmt_value(v, k["format"]) if v is not None else "no data"


SKIPPED_STATES = ("to_confirm", "info", "no_source", "error", "not_settled")


def eligible(k: dict, r: dict) -> bool:
    """May this KPI be judged in the feedback (went well, needs attention, insights, movers)?"""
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
    if b is None or b == 0:  # neutral KPI (or no change): no good/bad words
        return text
    return f"{text} ({'better' if b > 0 else 'worse'})"


def _movers(data: dict, res: dict) -> list[tuple[float, dict, dict, dict]]:
    out = []
    for d, rd in zip(data["depts"], res["depts"]):
        for k, r in zip(d["kpis"], rd["kpis"]):
            if r["better"] is not None and eligible(k, r):
                out.append((r["better"], d, k, r))
    return out


def build_feedback(data: dict, res: dict) -> dict:
    a, b = res["from"], res["to"]
    period = data["months_full"][b] if a == b else f"{data['months_full'][a]} – {data['months_full'][b]}"
    c = res["counts"]
    total = sum(len(d["kpis"]) for d in data["depts"])
    scored = c["good"] + c["watch"] + c["bad"]

    if scored:
        summary = (f"{period}: overall health {res['score']['score']}/100 ({score_text(res['score'])}). "
                   f"{c['good']} of {scored} scored KPIs are on track, {c['watch']} need watching and "
                   f"{c['bad']} are off track.")
    else:
        summary = (f"{period}: {total} KPIs from {len(data['depts'])} Power BI reports. No targets are set yet, "
                   "so nothing is scored; changes are shown against the previous period.")
    # to confirm: against Power BI, or (verified numbers) waiting for an agreed target
    conf = [(k, r) for d, rd in zip(data["depts"], res["depts"]) for k, r in zip(d["kpis"], rd["kpis"])
            if r["state"] == "to_confirm"]
    conf_pbi = sum(1 for k, _ in conf if not k.get("verified"))
    conf_target = len(conf) - conf_pbi
    extra = []
    if conf_pbi:
        extra.append(f"{conf_pbi} {'KPI is' if conf_pbi == 1 else 'KPIs are'} still to be confirmed against Power BI")
    if conf_target:
        extra.append(f"{conf_target} {'waits' if conf_target == 1 else 'wait'} for an agreed target before scoring")
    no_data = sum(1 for d in res["depts"] for r in d["kpis"]
                  if r["value"] is None and r["state"] not in ("error", "no_source"))
    if no_data:
        extra.append(f"{no_data} {'has' if no_data == 1 else 'have'} no data for this period")
    if c["error"]:
        extra.append(f"{c['error']} {'has' if c['error'] == 1 else 'have'} an error in the source")
    if extra:
        summary += " " + "; ".join(extra) + "."

    movers = sorted(_movers(data, res), key=lambda m: -m[0])
    ups = [m for m in movers if m[0] > 0.05]
    downs = [m for m in reversed(movers) if m[0] < -0.05]

    cmp_label = {"prev": "the previous period", "ly": "the same period last year",
                 "custom": "the comparison period", "target": "target"}.get(res.get("compare", "prev"), "the previous period")

    def mv(m: tuple) -> str:
        _, d, k, r = m
        return f"{d['name']} · {describe_change(k, r)}"

    bad = sorted(((d, k, r) for d, rd in zip(data["depts"], res["depts"]) for k, r in zip(d["kpis"], rd["kpis"])
                  if r["state"] in ("bad", "watch")), key=lambda x: (x[2]["state"] != "bad", x[2]["better"] or 0))
    priorities = [f"{d['name']} · {k['name']}: {_v(k, r['value'])} vs target {_v(k, r['target'])} "
                  f"({STATE_LABELS[r['state']].lower()})." for d, k, r in bad]
    if not priorities:
        priorities.append("Set monthly targets in config/kpis.yaml so KPIs can be scored.")
    if conf_pbi:
        priorities.append(f"Check the {conf_pbi} KPIs marked 'to confirm' against Power BI "
                          "(output/fetch/verify.md).")
    if conf_target:
        priorities.append(f"Agree targets for the {conf_target} verified KPIs waiting for one "
                          "(output/targets/KOC_KPI_Targets.xlsx).")

    insights = []
    if ups:
        insights.append(f"Biggest improvement vs {cmp_label}: " + mv(ups[0]) + ".")
    if downs:
        insights.append(f"Biggest decline vs {cmp_label}: " + mv(downs[0]) + ".")
    no_data = [f"{d['name']} · {k['name']}" for d, rd in zip(data["depts"], res["depts"])
               for k, r in zip(d["kpis"], rd["kpis"]) if r["value"] is None and eligible(k, r)]
    if no_data:
        insights.append(f"No data this period ({len(no_data)}): " + ", ".join(no_data) + ".")

    sections, plan = {}, []
    for d, rd in zip(data["depts"], res["depts"]):
        dc = rd["counts"]
        to_confirm = f", {dc['to_confirm']} to confirm" if dc["to_confirm"] else ""
        if rd["score"]["score"] is not None:
            lc = ", low confidence" if low_confidence(rd["score"]) else ""
            line = (f"Health {rd['score']['score']}/100 ({score_text(rd['score'])}; {based_on(rd['score'])}{lc}): "
                    f"{dc['good']} on track, {dc['watch']} watch, {dc['bad']} off track{to_confirm}.")
        else:
            line = f"Not scored yet (no targets){to_confirm}."
        well, attention, recs = [], [], []
        for k, r in zip(d["kpis"], rd["kpis"]):
            if r["state"] == "error":
                plan.append({"priority": "Low", "department": d["name"],
                             "action": f"Fix the Power BI source for {k['name']}.", "owner": d["owner"]})
            if r["state"] == "to_confirm":
                recs.append(f"Agree a target for {k['name']} with {d['owner'] or 'the owner'} before it is scored."
                            if k.get("verified") else f"Confirm {k['name']} against Power BI before it is scored.")
            if not eligible(k, r):
                continue
            if r["state"] == "good":
                well.append(f"{k['name']} on target: {_v(k, r['value'])} vs {_v(k, r['target'])}.")
            elif r["better"] is not None and r["better"] > 0.05:
                well.append(describe_change(k, r) + ".")
            if r["state"] in ("bad", "watch"):
                attention.append(f"{k['name']} at {_v(k, r['value'])} vs target {_v(k, r['target'])}.")
                recs.append(f"Agree a plan for {k['name']} with {d['owner'] or 'the owner'} and review it weekly.")
                plan.append({"priority": "High" if r["state"] == "bad" else "Medium", "department": d["name"],
                             "action": f"Bring {k['name']} back to target ({_v(k, r['target'])}).",
                             "owner": d["owner"]})
            elif r["better"] is not None and r["better"] < -0.05:
                attention.append(describe_change(k, r) + ".")
            if r["value"] is None:
                attention.append(f"{k['name']}: no data for {period}.")
        sections[d["name"]] = {"summary": line, "went_well": well, "needs_attention": attention,
                               "recommendations": recs}
    return {"source": "rules (no AI key set)", "period": period, "overall_summary": summary,
            "top_priorities": priorities, "cross_department_insights": insights,
            "action_plan": plan, "sections": sections}
