"""Rule-based written feedback for one period (used until AI feedback is added in Step 5).

Built only from numbers the dashboard shows: statuses vs target, change vs the compare period,
and data problems (no data, errors, KPIs to confirm). Nothing is capped: every item is listed.
"""
from __future__ import annotations

from ..analysis.period import STATE_LABELS, score_text
from ..powerbi.fetch import fmt_value


def _v(k: dict, v: float | None) -> str:
    return fmt_value(v, k["format"]) if v is not None else "no data"


def _movers(data: dict, res: dict) -> list[tuple[float, dict, dict, dict]]:
    out = []
    for d, rd in zip(data["depts"], res["depts"]):
        for k, r in zip(d["kpis"], rd["kpis"]):
            if r["better"] is not None and r["state"] not in ("error", "no_source"):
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
    extra = []
    if c["to_confirm"]:
        extra.append(f"{c['to_confirm']} {'KPI is' if c['to_confirm'] == 1 else 'KPIs are'} still to be confirmed against Power BI")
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

    def mv(m: tuple) -> str:
        _, d, k, r = m
        return f"{d['name']} · {k['name']} ({_v(k, r['value'])}, {r['delta_pct']:+.1f}% vs previous period)"

    bad = sorted(((d, k, r) for d, rd in zip(data["depts"], res["depts"]) for k, r in zip(d["kpis"], rd["kpis"])
                  if r["state"] in ("bad", "watch")), key=lambda x: (x[2]["state"] != "bad", x[2]["better"] or 0))
    priorities = [f"{d['name']} · {k['name']}: {_v(k, r['value'])} vs target {_v(k, r['target'])} "
                  f"({STATE_LABELS[r['state']].lower()})." for d, k, r in bad]
    if not priorities:
        priorities.append("Set monthly targets in config/kpis.yaml so KPIs can be scored.")
    if c["to_confirm"]:
        priorities.append(f"Check the {c['to_confirm']} KPIs marked 'to confirm' against Power BI "
                          "(output/fetch/verify.md).")

    insights = []
    if ups:
        insights.append("Biggest improvement vs previous period: " + mv(ups[0]) + ".")
    if downs:
        insights.append("Biggest decline vs previous period: " + mv(downs[0]) + ".")
    no_data = [f"{d['name']} · {k['name']}" for d, rd in zip(data["depts"], res["depts"])
               for k, r in zip(d["kpis"], rd["kpis"]) if r["state"] == "no_data"
               or (r["value"] is None and r["state"] in ("to_confirm", "info", "neutral"))]
    if no_data:
        insights.append(f"No data this period ({len(no_data)}): " + ", ".join(no_data) + ".")

    sections, plan = {}, []
    for d, rd in zip(data["depts"], res["depts"]):
        dc = rd["counts"]
        to_confirm = f", {dc['to_confirm']} to confirm" if dc["to_confirm"] else ""
        if rd["score"]["score"] is not None:
            line = (f"Health {rd['score']['score']}/100 ({score_text(rd['score'])}): "
                    f"{dc['good']} on track, {dc['watch']} watch, {dc['bad']} off track{to_confirm}.")
        else:
            line = f"Not scored yet (no targets){to_confirm}."
        well, attention, recs = [], [], []
        for k, r in zip(d["kpis"], rd["kpis"]):
            if r["state"] == "good":
                well.append(f"{k['name']} on target: {_v(k, r['value'])} vs {_v(k, r['target'])}.")
            elif r["better"] is not None and r["better"] > 0.05:
                well.append(f"{k['name']} improved {abs(r['delta_pct']):.1f}% to {_v(k, r['value'])}.")
            if r["state"] in ("bad", "watch"):
                attention.append(f"{k['name']} at {_v(k, r['value'])} vs target {_v(k, r['target'])}.")
                recs.append(f"Agree a plan for {k['name']} with {d['owner'] or 'the owner'} and review it weekly.")
                plan.append({"priority": "High" if r["state"] == "bad" else "Medium", "department": d["name"],
                             "action": f"Bring {k['name']} back to target ({_v(k, r['target'])}).",
                             "owner": d["owner"]})
            elif r["better"] is not None and r["better"] < -0.05:
                attention.append(f"{k['name']} fell {abs(r['delta_pct']):.1f}% to {_v(k, r['value'])}.")
            if r["state"] == "error":
                attention.append(f"{k['name']}: error in the Power BI source.")
                plan.append({"priority": "Low", "department": d["name"],
                             "action": f"Fix the Power BI source for {k['name']}.", "owner": d["owner"]})
            elif r["state"] == "no_data":
                attention.append(f"{k['name']}: no data for {period}.")
            if r["state"] == "to_confirm":
                recs.append(f"Confirm {k['name']} against Power BI before it is scored.")
        sections[d["name"]] = {"summary": line, "went_well": well, "needs_attention": attention,
                               "recommendations": recs}
    return {"source": "rules (no AI key set)", "period": period, "overall_summary": summary,
            "top_priorities": priorities, "cross_department_insights": insights,
            "action_plan": plan, "sections": sections}
