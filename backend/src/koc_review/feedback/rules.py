"""Rule-based written feedback for one month (also the fallback when the AI feedback fails).

Written for department heads and management, in plain sentences (analysis/say.py: each number's own
sentence templates in kpis.yaml). Built only from numbers the dashboard shows, rounded the way the
cards show them. Every number is compared with the comparison month (by default last month): there
is no average and no target.

Shape (FORMAT 4; the AI is asked for the same):
- in_30_seconds: 3-5 items of one or two short sentences: the overall picture, the Store visitors vs
  buying story, the biggest moves elsewhere, the records to fix.
- went_well: numbers Better than the comparison month, by importance (cause groups first, then
  department importance, headline numbers, kpis.yaml order); a small change
  (under kpis.yaml min_win_pct / min_win_units, e.g. 3 -> 1) is not listed.
- needs_work: [{text, action}] numbers Worse than the comparison month, in the same order, each with
  its specific action (`action` in kpis.yaml; none when there is no specific one: action "").
  When a root cause explains other drops of its department (`follow_on` type cause in kpis.yaml:
  walk-ins -> orders, sales, ...), they are one item: the cause's sentence, "Because of that, X (n), Y (n)
  and Z (n) also fell.", and one action. The same for went_well ("also rose"). A `together` group (the
  Google listing seen, and the share who then visited) is one item joined with "and", no cause claimed.
- data_to_fix: what is still open in the records (Alert report), with the specific fix ("46 orders
  are missing from the billing system (62 in October)."), numbers to confirm against Power
  BI go on the number's ⚠ Not confirmed badge instead), problems reading the data, notes such as
  Banjara Hills.
- sections: the same three lists per department (headline numbers first), plus `housekeeping` (every
  number that can't be compared and why, grouped) and, for Store Sales, `notes` (branch / staff /
  lead source lines).
- this_month_only: the "No comparison" version: in_30_seconds and sections {dept: {this_month}}, each
  number's say_only sentence (no better / worse, no comparison month, no highs, lows or runs), the
  departments in order of importance (kpis.yaml `importance`: stores first, Amazon last).
A number appears in only one list: About the same and not-judged (More / Less / Same) numbers are in none.
"""
from __future__ import annotations

import re

from ..analysis.period import STATE_LABELS, analyze_period
from ..analysis.say import (compare_sentence, fill, fmt_read, history, js_round, month_word, only_sentence, per100, say,
                            say_name, summary_sentence, values)
from ..analysis.store import store_insights

FORMAT = 4               # feedback shape; stored feedback of older shapes (3 and up) is still shown
JUDGED = ("better", "worse", "steady")
MAX_30S = 5

# The plain-language rules both the rule-based and the AI feedback follow (the AI prompt quotes them;
# ai.check_wording rejects what they forbid).
PLAIN_RULES = (
    "Write for department heads who are not data people: plain, human sentences and everyday words.",
    "Start with what happened, in plain words. Never start with the number's name and a colon "
    "(not \"Walk-ins: 1,132\", but \"Fewer people visited our stores: 1,132 in November\").",
    "One idea per sentence, about 20 words at most and never more than 30. No semicolons. No brackets "
    "around numbers, except in the list of numbers that fell (or rose) with their root cause: \"Because "
    "of that, orders (539) and store sales (₹84.7 L) also fell.\"",
    "Write shares as \"44 out of every 100\" (or \"56 out of every ₹100\" for money) where that reads "
    "better, otherwise as a whole-number per cent. Round for reading: counts as whole numbers, money as "
    "₹84.7 L or ₹1.45 Cr. Write each number exactly as the input gives it.",
    "Compare each number with the comparison month only (\"down from 1,778 in October\"). Never mention "
    "an average level or a span of months as a yardstick.",
    "Say runs and records only as the number's card says them, word for word (its card_context, e.g. "
    "\"That's the highest in 7 months. It has improved every month since June.\"), and never in the "
    "this-month-only version.",
    "For numbers where lower is better, or that are neither good nor bad, use natural verbs: \"Parcels "
    "reached customers faster\", \"Each parcel cost more to send\", \"We booked more parcels\".",
    "Add why it matters, or what to do, only when it is not obvious. Give an action only when there is a "
    "specific one; never a general \"ask the manager what changed\".",
    "When one number explains other drops in its department (the input's follow_on), write ONE item: "
    "the cause's sentence, then \"Because of that, X (n), Y (n) and Z (n) also fell.\", and one action.",
    "No jargon: never \"KPI\", \"measure\", \"conv\", \"db\", \"Stw\", \"usual level\", \"baseline\", "
    "\"momentum\", \"settled\" or \"ratio\". Never \"average\" (\"on average\" and a number's own name are fine) "
    "and never \"3-month\".",
)

# Areas for the stories, matched on words of the department name.
AREAS = (("store", "Store", ("store", "pos")), ("social", "Social", ("social",)),
         ("support", "Support", ("support",)), ("ops", "Logistics and HR", ("logistic", "hr")))

# A specific action for numbers kpis.yaml gives none (there is no general one: no action is shown).
ASK = {
    "social_leads": "Check which campaigns and audiences brought fewer enquiries.",
    "social_cost_per_lead": "Check where the extra ad spend went.",
    "store_orders": "Check whether it is fewer visitors or fewer of them buying.",
    "store_conversion_rate": "Look at the branch and staff tables to see who slipped.",
    "support_chat_conversion": "Check how the chats are followed up.",
}


def _area(dept_name: str) -> str | None:
    words = re.findall(r"[a-z]+", dept_name.lower())
    for key, _, kws in AREAS:
        if any(w.startswith(kw) for w in words for kw in kws):
            return key
    return None


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


# ---------- the context everything is phrased in ----------
class Ctx:
    def __init__(self, data: dict, res: dict):
        self.data, self.res = data, res
        mf = self.mf = data["months_full"]
        a, b = res["from"], res["to"]
        self.b = b
        self.month = mf[b].split()[0]
        self.period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
        rng = res.get("compare_range")
        self.rng = rng if rng and 0 <= rng[0] <= rng[1] < len(mf) else None
        self.base_label = None          # "October" / "November 2025"
        self.base_full = None           # "October 2026"
        self.base_month = None          # index, when the comparison is one month
        if self.rng:
            j0, j1 = self.rng
            if j0 == j1:
                self.base_month = j0
                self.base_label = month_word(mf, j0, b)
                self.base_full = mf[j0]
            else:
                ms = data.get("months") or mf
                self.base_label = self.base_full = f"{ms[j0]}–{ms[j1]}"

    def sentence(self, k: dict, r: dict, with_history: bool = True) -> str:
        """The number's sentence against the comparison month (the card's line)."""
        text = compare_sentence(k, r, self.b, self.mf, self.base_month)
        if not with_history:
            h = history(k, r, self.b, self.mf)
            text = text[:len(text) - len(h)].strip() if h and text.endswith(h) else text
        return text

    def only(self, k: dict, r: dict, with_history: bool = True) -> str:
        """The number's sentence for this month only (no comparison)."""
        if not with_history and r["value"] is not None:
            return say(k, "only", values(k, r, self.b, self.mf, None))
        return only_sentence(k, r, self.b, self.mf)


def line(ctx: Ctx, k: dict, r: dict) -> str:
    """'Fewer people visited our stores: 1,132 in November, down from 1,778 in October. That's the lowest
    in 6 months.'"""
    return ctx.sentence(k, r)


# ---------- housekeeping ----------
# (key, title, who acts, shown under "Data to fix"), in the order they are shown; empty groups are left out.
HK_GROUPS = (
    ("action", "Records to fix", "", True),
    ("notes", "Good to know", "FYI", True),
    ("confirm", "To confirm against Power BI", "report owner", False),   # on the ⚠ Not confirmed badge instead
    ("errors", "Problem reading the data", "", True),
    ("no_base", "Nothing to compare with", "FYI", False),
    ("settle", "Too early to judge", "FYI", False),
    ("no_data", "No data this month", "FYI", False),
    ("no_source", "No data source yet", "FYI", False),
)
FIX_HINT = {"action": None, "confirm": None, "errors": None, "notes": None}
POWER_BI_TEAM = "Power BI team"


def owned(text: str) -> bool:
    """'Store managers: add ...': the item names who fixes it (then no 'Department · ' label is needed)."""
    head = text.split(": ", 1)[0]
    return ": " in text and len(head.split()) <= 4 and head[:1].isupper()


def labelled(dept: str, text: str) -> str:
    """The company-wide list's line: 'Store Sales · ...', or the owner's line as it is."""
    return text if owned(text) else f"{dept} · {text}"


def open_item(k: dict, r: dict, ctx: Ctx | None) -> str:
    """Who fixes it and what to do (kpis.yaml fix_owner + fix_todo): 'Store managers: add the 46 orders
    missing from the billing system (62 in October).' Without them: what is still open (say_open), the
    comparison month's figure and the fix."""
    if not ctx:
        return f"{_cap(say_name(k))} is {fmt_read(r['value'], k['format'])}."
    vals = values(k, r, ctx.b, ctx.mf, ctx.base_month)
    base = f" ({fmt_read(r['base'], k['format'])} in {ctx.base_label})" \
        if r.get("base") is not None and ctx.base_month is not None else ""
    if k.get("fix_owner") and k.get("fix_todo"):
        todo = fill(k["fix_todo"], vals)
        if todo:
            return f"{k['fix_owner']}: {todo[:1].lower() + todo[1:]}{base}."
    text = fill(k["say_open"], vals) if k.get("say_open") else None
    if not text:
        text = f"{_cap(say_name(k))} is still {vals['value']}"
    if r.get("base") is not None and ctx.base_month is not None:
        text += f" ({fmt_read(r['base'], k['format'])} in {ctx.base_label})"
    fix = (k.get("fix") or "").strip() or "Fix this in the store records."
    return f"{_cap(text)}. {fix}"


def housekeeping_item(k: dict, r: dict, ctx: Ctx | None = None) -> tuple[str, str] | None:
    """(group key, plain sentence) for a number that needs housekeeping; None when it doesn't."""
    s = r["state"]
    name = say_name(k)
    month = ctx.month if ctx else "this month"
    if s == "no_source":
        return "no_source", f"There is no data source yet for {name}."
    if s == "error":
        return "errors", f"{POWER_BI_TEAM}: {name} could not be read this month; fix it in the report."
    if s == "to_confirm":
        if r["value"] is None:
            return "confirm", f"{_cap(name)} is a new number that still has to be checked against Power BI."
        return "confirm", f"{_cap(name)} is {fmt_read(r['value'], k['format'])}, but this new number still has to be checked against Power BI."
    if s == "info":
        return None
    if s == "action":
        if not r["value"]:
            return None                              # nothing to fix (0 or no data)
        return "action", open_item(k, r, ctx)
    if r["value"] is None:
        return "no_data", f"There is no {ctx.mf[ctx.b] if ctx else 'month'} figure for {name}."
    if s == "not_settled":
        return "settle", f"{month}'s figures for {name} are still coming in."
    if s == "no_base":
        if ctx and ctx.base_full is None and ctx.res.get("compare") == "none":
            return None                              # no comparison asked for
        label = ctx.base_full if ctx and ctx.base_full else "the other month"
        return "no_base", f"There is no {label} figure for {name} to compare with."
    return None


def _groups(items: list[tuple[str, str]], owners: dict[str, str] | None = None) -> list[dict]:
    """[(group key, text)] -> [{key, title, owner, count, items}] in HK_GROUPS order, empty groups left out."""
    out = []
    for key, title, owner, _ in HK_GROUPS:
        xs = [text for g, text in items if g == key]
        if xs:
            out.append({"key": key, "title": title, "owner": (owners or {}).get(key, owner),
                        "count": len(xs), "items": xs})
    return out


def _to_fix(items: list[tuple[str, str]]) -> list[str]:
    """The housekeeping items someone has to act on, as 'Data to fix' lines."""
    out = []
    for key, _, _, shown in HK_GROUPS:
        if not shown:
            continue
        for g, text in items:
            if g == key:
                text = text if text.endswith(".") else text + "."
                hint = FIX_HINT[key]
                out.append(f"{text} {hint}" if hint else text)
    return out


# ---------- build ----------
def build_feedback(data: dict, res: dict, with_mentions: bool = False) -> dict:
    """The feedback for the analysed period. with_mentions: also "_mentions", the (name in a sentence,
    [the value as written, ...]) of each went_well / needs_work line, for completing the AI's lists (not stored)."""
    ctx = Ctx(data, res)
    rows = []                         # every visible number: dict(d, k, r, area, hk)
    hk_all, hk_by_dept = [], {}       # (group key, text)
    for d, rd in zip(data["depts"], res["depts"]):
        mine = hk_by_dept[d["name"]] = []
        if d.get("error"):
            text = f"{POWER_BI_TEAM}: fix the {d['name']} report in Power BI: it could not be read this month."
            hk_all.append(("errors", text))
            mine.append(("errors", text))
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("hidden"):
                continue
            hk = housekeeping_item(k, r, ctx)
            rows.append({"d": d, "k": k, "r": r, "area": _area(d["name"]), "hk": bool(hk)})
            if hk:
                group, text = hk
                hk_all.append((group, labelled(d["name"], text)))
                mine.append((group, text))
    for n in data.get("notices") or []:          # e.g. a returned parcel missing from the shipment sheet
        group = "action" if owned(n["text"]) else "notes"
        hk_all.append((group, labelled(n["dept"], n["text"])))
        hk_by_dept.setdefault(n["dept"], []).append((group, n["text"]))
    owners = {"action": ""}                    # each item names its own owner

    def action(x: dict) -> str:
        """The number's specific action; "" when there is none (no general fallback)."""
        k, owner = x["k"], x["d"].get("owner") or "department head"
        return (k.get("action") or "").strip() or ASK.get(k.get("key"), "").format(owner=owner)

    groups = follow_on_groups(data, rows)           # id(cause row) -> (effect rows, action)
    in_group = {id(e) for g in groups.values() for e in g[0]}

    def text(x: dict) -> str:
        if id(x) in groups and groups[id(x)][2] == "together":
            return together(ctx, x, groups[id(x)][0], groups[id(x)][3])
        t = line(ctx, x["k"], x["r"])
        if id(x) in groups:
            t += " " + because(x, groups[id(x)][0])
        return t

    def act(x: dict) -> str:
        return (groups[id(x)][1] if id(x) in groups else "") or action(x)

    position = {id(k): (d.get("importance", 99), i) for d in data["depts"] for i, k in enumerate(d["kpis"])}

    def rank(x: dict) -> tuple:
        """By importance: cause groups first, then department importance (kpis.yaml importance), headline
        numbers, the order in kpis.yaml."""
        imp, i = position[id(x["k"])]
        cause = id(x) in groups and groups[id(x)][2] == "cause"
        return (not cause, imp, not x["k"].get("headline"), i)

    better = [x for x in rows if x["r"]["state"] == "better" and id(x) not in in_group
              and not small_win(x["k"], x["r"])]
    worse = [x for x in rows if x["r"]["state"] == "worse" and id(x) not in in_group]
    better_ids, worse_ids = {id(x) for x in better}, {id(x) for x in worse}
    went_well = [f"{x['d']['name']} · {text(x)}" for x in sorted(better, key=rank)]
    needs_work = [{"text": f"{x['d']['name']} · {text(x)}", "action": act(x)} for x in sorted(worse, key=rank)]

    store = store_insights(data, res, ctx.base_label)
    sections = {}
    for d in data["depts"]:
        mine = [x for x in rows if x["d"] is d]
        sec = {
            "went_well": [text(x) for x in
                          sorted((x for x in mine if id(x) in better_ids), key=rank)],
            "needs_work": [{"text": text(x), "action": act(x)} for x in
                           sorted((x for x in mine if id(x) in worse_ids), key=rank)],
            "data_to_fix": _to_fix(hk_by_dept.get(d["name"], [])),
            "housekeeping": _groups(hk_by_dept.get(d["name"], []), owners),
        }
        if store["lines"] and _area(d["name"]) == "store":
            sec["notes"] = list(store["lines"])
        sections[d["name"]] = sec

    quick = _in_30_seconds(ctx, rows)
    def mention(x: dict) -> tuple[str, list[str]]:
        k, v = x["k"], x["r"]["value"]
        forms = [fmt_read(v, k["format"])] + ([f"{per100(v)} out of every 100", f"{per100(v)} out of every ₹100"]
                                              if k["format"] == "percent" else [])
        return say_name(k), forms
    mentions = {"went_well": [mention(x) for x in sorted(better, key=rank)],
                "needs_work": [mention(x) for x in sorted(worse, key=rank)],
                # the follow-on items, for putting them back together in the AI's lists
                "groups": [{"dept": x["d"]["name"], "list": "needs_work" if id(x) in worse_ids else "went_well",
                            "text": text(x), "action": act(x), "cause": mention(x), "type": groups[id(x)][2],
                            "effects": [mention(e) for e in groups[id(x)][0]]}
                           for x in better + worse if id(x) in groups]}
    return {"format": FORMAT, "source": "rules", "period": ctx.period, "compared_with": ctx.base_full,
            "in_30_seconds": quick, "overall_summary": " ".join(quick),
            "went_well": went_well, "needs_work": needs_work, "data_to_fix": _to_fix(hk_all),
            "sections": sections, "housekeeping": _groups(hk_all, owners),
            "this_month_only": build_this_month_only(data, res), **({"_mentions": mentions} if with_mentions else {})}


def follow_on_groups(data: dict, rows: list[dict]) -> dict[int, tuple[list[dict], str, str, dict]]:
    """id(first row) -> (other rows, action, type, group sentences) for each kpis.yaml follow_on group that
    applies: the first number is Better or Worse, and the others moved with it the same way (same state,
    same direction). type "cause" says "Because of that ..."; "together" joins them with "and"."""
    out = {}
    for d in data["depts"]:
        mine = {x["k"].get("key"): x for x in rows if x["d"] is d}
        for g in d.get("follow_on") or []:
            c = mine.get(g["cause"])
            if not c or c["r"]["state"] not in ("better", "worse") or c["r"]["base"] is None:
                continue
            down = c["r"]["value"] < c["r"]["base"]
            effs = [e for e in (mine.get(key) for key in g["effects"])
                    if e and e["r"]["state"] == c["r"]["state"] and e["r"]["base"] is not None
                    and e["r"]["value"] is not None and (e["r"]["value"] < e["r"]["base"]) == down]
            if effs:
                out[id(c)] = (effs, g.get("action") or "", g.get("type", "cause"), g.get("say") or {})
    return out


def together(ctx: Ctx, first: dict, others: list[dict], say_: dict) -> str:
    """'Fewer people saw our Google listing (7,016 times, down from 7,489), and fewer of those who saw it
    visited a store: 16 out of 100, down from 24.': the group's say_down / say_up ({value} ... for the
    first number, {e1_value} ... for the next), else the numbers' own sentences joined with 'and'."""
    down = first["r"]["value"] < first["r"]["base"]
    tpl = say_.get("down" if down else "up")
    if tpl:
        vals = dict(values(first["k"], first["r"], ctx.b, ctx.mf, ctx.base_month))
        for i, e in enumerate(others, 1):
            vals |= {f"e{i}_{k}": v for k, v in values(e["k"], e["r"], ctx.b, ctx.mf, ctx.base_month).items()}
        text = fill(tpl, vals)
        if text:
            return text
    parts = [ctx.sentence(x["k"], x["r"], False).rstrip(".") for x in [first, *others]]
    return ", and ".join([parts[0]] + [p[:1].lower() + p[1:] for p in parts[1:]]) + "."


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


MAX_FOLLOW_ON = 3        # effects named in the sentence; the rest are "N more in details"


def because(cause: dict, effects: list[dict]) -> str:
    """'Because of that, orders (539), store sales (₹84.7 L) and cards ordered (1.3 L) also fell (6 more in
    details).': the first three effects in kpis.yaml order (most important first)."""
    verb = "fell" if cause["r"]["value"] < cause["r"]["base"] else "rose"
    parts = [f"{e['k'].get('short') or say_name(e['k'])} ({fmt_read(e['r']['value'], e['k']['format'])})"
             for e in effects[:MAX_FOLLOW_ON]]
    more = len(effects) - MAX_FOLLOW_ON
    return f"Because of that, {_and(parts)} also {verb}{f' ({more} more in details)' if more > 0 else ''}."


DEFAULT_MIN_WIN = {"pct": 10.0, "units": 5.0}


def small_win(k: dict, r: dict) -> bool:
    """A Better number whose change is too small to list as a win (3 -> 1): under min_win pct of the
    comparison month's value, or under min_win units (kpis.yaml min_win_pct / min_win_units)."""
    if r["value"] is None or r.get("base") is None:
        return False
    mw = k.get("min_win") or DEFAULT_MIN_WIN
    pct = abs(r["delta_pct"]) if r.get("delta_pct") is not None else float("inf")
    # the units as the card shows them (39 -> 44 out of every 100 is 5 points, though 38.8% -> 43.7% is 4.9)
    step = {"percent": 0.01, "days": 0.1, "hours": 0.1, "minutes": 0.1}.get(k.get("format"), 1.0)
    shown = abs(js_round(r["value"] / step) - js_round(r["base"] / step)) * step
    return pct < mw["pct"] or shown < mw["units"] - 1e-9


def build_this_month_only(data: dict, res: dict) -> dict:
    """The "No comparison" version: each number's say_only sentence, never better / worse, and its own
    Data to fix (the same items, said without a comparison month)."""
    only = analyze_period(data, res["from"], res["to"], "none")
    ctx = Ctx(data, only)
    rows = []
    sections = {}
    hk_all = []
    owners = {"action": ""}                    # each item names its own owner
    for d, rd in zip(data["depts"], only["depts"]):
        lines, mine = [], []
        if d.get("error"):
            text = f"{POWER_BI_TEAM}: fix the {d['name']} report in Power BI: it could not be read this month."
            hk_all.append(("errors", text))
            mine.append(("errors", text))
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("hidden"):
                continue
            hk = housekeeping_item(k, r, ctx)
            rows.append({"d": d, "k": k, "r": r, "area": _area(d["name"]), "hk": bool(hk)})
            if hk:
                hk_all.append((hk[0], labelled(d["name"], hk[1])))
                mine.append(hk)
            if k.get("headline") and r["value"] is not None and not k.get("unavailable") and not hk:
                lines.append(ctx.only(k, r))
        for n in data.get("notices") or []:
            if n["dept"] == d["name"]:
                group = "action" if owned(n["text"]) else "notes"
                hk_all.append((group, labelled(n["dept"], n["text"])))
                mine.append((group, n["text"]))
        sections[d["name"]] = {"this_month": lines, "data_to_fix": _to_fix(mine), "housekeeping": _groups(mine, owners)}
        store = store_insights(data, only, None) if _area(d["name"]) == "store" else {"lines": []}
        if store["lines"]:
            sections[d["name"]]["notes"] = list(store["lines"])
    order = [k for k, *_ in HK_GROUPS]
    hk_all.sort(key=lambda x: order.index(x[0]))
    return {"in_30_seconds": _in_30_seconds_only(ctx, rows), "data_to_fix": _to_fix(hk_all),
            "housekeeping": _groups(hk_all, owners), "sections": sections}


def _find(rows: list[dict], key: str) -> dict | None:
    return next((x for x in rows if x["k"].get("key") == key and x["r"]["value"] is not None), None)


def _judged(x: dict | None) -> bool:
    return bool(x) and x["r"]["state"] in JUDGED and x["r"]["base"] is not None


def _usable(rows: list[dict], area: str, key: str) -> dict | None:
    """A number whose change may be described: not a data problem, has a change."""
    for x in rows:
        if x["area"] == area and x["k"].get("key") == key and not x["hk"] and not x["k"].get("info") \
                and x["r"]["value"] is not None and x["r"]["delta_pct"] is not None:
            return x
    return None


def _shown(rows: list[dict], area: str, key: str) -> dict | None:
    """A number with a value this month that is not a data problem (for the this-month-only version)."""
    for x in rows:
        if x["area"] == area and x["k"].get("key") == key and not x["hk"] and x["r"]["value"] is not None:
            return x
    return None


def _records_to_fix(rows: list[dict]) -> str | None:
    missing, awaiting = _find(rows, "store_orders_missing_in_pos"), _find(rows, "store_missing_awaiting_reason")
    if not (missing and missing["r"]["value"]):
        return None
    one = missing["r"]["value"] == 1
    n = fmt_read(missing["r"]["value"], missing["k"]["format"])
    text = f"{n} order{' is' if one else 's are'} still missing from the billing system."
    if awaiting and awaiting["r"]["value"]:
        text += f" {fmt_read(awaiting['r']['value'], awaiting['k']['format'])} of them still have no reason written down."
    return text


def _in_30_seconds(ctx: Ctx, rows: list[dict]) -> list[str]:
    """3-5 items of one to three short sentences: the overall picture, why (Store visitors vs buying,
    other links), the biggest moves of headline numbers elsewhere, and the records to fix."""
    sm = ctx.res["summary"]
    out = []
    if sm["judged"] and ctx.base_full:
        out.append(summary_sentence(sm, ctx.base_full))
    else:
        out.append(f"There is no earlier month with figures to compare {ctx.month} with.")
    taken = set()
    # Store: fewer / more visitors and how many of them bought
    wi, cr = _find(rows, "store_walkins"), _find(rows, "store_conversion_rate")
    if _judged(wi) and _judged(cr):
        w_up, c_up = wi["r"]["value"] > wi["r"]["base"], cr["r"]["value"] > cr["r"]["base"]
        text = f"{ctx.sentence(wi['k'], wi['r'], False)} {ctx.sentence(cr['k'], cr['r'], False)}"
        if cr["r"]["state"] != "steady" and w_up != c_up:
            text += (" So the problem is getting people in, not selling to them." if c_up
                     else " So the stores turned fewer visitors into buyers.")
        out.append(text)
        sales = _find(rows, "store_sales")
        if _judged(sales):
            out.append(ctx.sentence(sales["k"], sales["r"]))
        taken.add("store")
    # Social: spend and what it brought; Support: chats and results
    if ctx.base_label:
        ad, leads = _usable(rows, "social", "social_ad_spend"), _usable(rows, "social", "social_leads")
        if ad and leads and len(out) < MAX_30S - 1:
            out.append(f"{ctx.sentence(ad['k'], ad['r'], False)} {ctx.sentence(leads['k'], leads['r'], False)}")
            taken.add("social")
        chats, conv = _usable(rows, "support", "support_chats"), _usable(rows, "support", "support_chat_conversion")
        if chats and conv and len(out) < MAX_30S - 1:
            out.append(f"{ctx.sentence(chats['k'], chats['r'], False)} {ctx.sentence(conv['k'], conv['r'], False)}")
            taken.add("support")
    # the biggest move among the other departments' headline numbers
    moves = sorted((x for x in rows if x["k"].get("headline") and x["r"]["state"] in ("better", "worse")
                    and x["area"] not in taken), key=lambda x: -abs(x["r"]["better"] or 0))
    seen = set()
    for x in moves:
        if len(out) >= MAX_30S - 1:
            break
        if x["d"]["name"] in seen:
            continue
        seen.add(x["d"]["name"])
        out.append(ctx.sentence(x["k"], x["r"]))
    fix = _records_to_fix(rows)
    if fix:
        out.append(fix)
    return out[:MAX_30S]


def _in_30_seconds_only(ctx: Ctx, rows: list[dict]) -> list[str]:
    """The this-month-only version: what happened in the month, from the say_only sentences (no highs,
    lows or runs), departments in order of importance (kpis.yaml importance: stores first, Amazon last),
    then the records to fix."""
    out = []
    depts = sorted({id(x["d"]): x["d"] for x in rows}.values(), key=lambda d: d.get("importance", 99))
    for d in depts:
        if len(out) >= MAX_30S - 1:
            break
        heads = [x for x in rows if x["d"] is d and x["k"].get("headline") and not x["hk"]
                 and x["r"]["value"] is not None and not x["k"].get("unavailable")]
        if _area(d["name"]) == "store":
            wi, cr = _shown(rows, "store", "store_walkins"), _shown(rows, "store", "store_conversion_rate")
            if wi or cr:
                out.append(" ".join(ctx.only(x["k"], x["r"]) for x in (wi, cr) if x))
            sales = _shown(rows, "store", "store_sales")
            if sales and len(out) < MAX_30S - 1:
                out.append(ctx.only(sales["k"], sales["r"]))
            if wi or cr or sales:
                continue
        if heads:
            out.append(ctx.only(heads[0]["k"], heads[0]["r"]))
    fix = _records_to_fix(rows)
    if fix:
        out.append(fix)
    return out[:MAX_30S]


# kept for callers that label states
def state_label(state: str) -> str:
    return STATE_LABELS.get(state, state)
