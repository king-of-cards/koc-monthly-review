"""Rule-based written feedback for one month (also the fallback when the AI feedback fails).

Written for department heads and management, in plain words. Built only from numbers the dashboard
shows. Every number is compared with the comparison month (by default last month): there is no
average and no target.

Shape (FORMAT 3; the AI is asked for the same):
- in_30_seconds: 3-5 sentences on what happened and why (overall picture, the Store footfall vs
  buying story, the biggest moves elsewhere, the records to fix).
- went_well: numbers Better than the comparison month, biggest improvement first.
- needs_work: [{text, action}] numbers Worse than the comparison month, biggest drop first, each with
  a concrete action (`action` in kpis.yaml, else a question for the department head).
- data_to_fix: records to fix (Alert report), numbers to confirm against Power BI, problems reading
  the data, notes such as Banjara Hills.
- sections: the same three lists per department (headline numbers first), plus `housekeeping` (every
  number that can't be compared and why, grouped) and, for Store Sales, `notes` (branch / staff /
  lead source lines).
A number appears in only one list: About the same and not-judged (More / Less / Same) numbers are in none.
Never the words average, usual level, baseline, KPI, momentum, settled, target, goal, on track or
missed (see PLAIN_RULES, which the AI follows too).
"""
from __future__ import annotations

import re

from ..analysis.period import SIX, STATE_LABELS, history_words
from ..analysis.store import store_insights
from ..powerbi.fetch import fmt_plain

FORMAT = 3               # feedback shape; stored feedback of older shapes is not shown on the dashboard
JUDGED = ("better", "worse", "steady")
MOVE_MIN = 0.05          # changes smaller than this (in %) count as unchanged
MAX_30S = 5

# The plain-language rules both the rule-based and the AI feedback follow (the AI prompt quotes them;
# ai.check_wording rejects the words they forbid).
PLAIN_RULES = (
    "Write for department heads who are not data people: short sentences, everyday words.",
    "Compare each number with the comparison month only, e.g. \"lower than October (1,778)\". Never "
    "mention an average or a span of months: no \"average\", \"usual level\", \"3-month\" or \"baseline\".",
    "Say \"better\", \"about the same\" or \"worse\" than the comparison month; for numbers that are not "
    "judged (e.g. shipments) say only \"more than\", \"less than\" or \"the same as\"; \"rising / falling for N months\" "
    "for a run of months; \"highest / lowest in 6 months\"; \"too early to judge\" for a month still filling in.",
    "Never use the words KPI, momentum, settled, Stw, conv or db: say \"number\" or the number's name.",
)

# Areas for the stories, matched on words of the department name.
AREAS = (("store", "Store", ("store", "pos")), ("social", "Social", ("social",)),
         ("support", "Support", ("support",)), ("ops", "Logistics and HR", ("logistic", "hr")))

# What to ask when a number got worse and kpis.yaml has no `action` for it.
ASK = {
    "social_leads": "Ask the {owner} what changed in the campaigns and audiences.",
    "social_cost_per_lead": "Ask the {owner} where the extra spend went.",
    "store_orders": "Check whether it is fewer visitors or fewer of them buying.",
    "store_conversion_rate": "Look at the branch and staff tables to see who slipped.",
    "support_chat_conversion": "Check how the chats are followed up.",
}


def _v(k: dict, v: float | None) -> str:
    return fmt_plain(v, k["format"]) if v is not None else "no data"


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
        mf = data["months_full"]
        a, b = res["from"], res["to"]
        self.b = b
        self.period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
        rng = res.get("compare_range")
        self.rng = rng if rng and 0 <= rng[0] <= rng[1] < len(mf) else None
        self.base_label = None          # "October" / "November 2025" / "Aug 26–Oct 26"
        self.base_full = None           # "October 2026"
        self.base_month = None          # index, when the comparison is one month
        if self.rng:
            j0, j1 = self.rng
            if j0 == j1:
                self.base_month = j0
                same_year = mf[j0].split()[-1] == mf[b].split()[-1]
                self.base_label = mf[j0].split()[0] if same_year else mf[j0]
                self.base_full = mf[j0]
            else:
                ms = data.get("months") or mf
                self.base_label = self.base_full = f"{ms[j0]}–{ms[j1]}"

    def compare(self, k: dict, r: dict) -> str | None:
        """'lower than October (1,778)' / 'about the same as October (1,778)' / 'more than October (68)'."""
        if r["base"] is None or r["value"] is None or not self.base_label:
            return None
        base = f"{self.base_label} ({_v(k, r['base'])})"
        if r["state"] in ("steady", "same"):
            return f"{'the same as' if k['dir'] == 'neutral' else 'about the same as'} {base}"
        up = r["value"] > r["base"]
        if k["dir"] == "neutral":
            return f"{'more' if up else 'less'} than {base}"
        return f"{'higher' if up else 'lower'} than {base}"

    def change(self, k: dict, r: dict) -> str | None:
        """'down 32.3% from October's ₹1.24 crore' (no judgement)."""
        p, base = r["delta_pct"], r["base"]
        if p is None or base is None or not self.base_label:
            return None
        of = f"{self.base_label}'s {_v(k, base)}" if self.base_month is not None else f"{_v(k, base)} in {self.base_label}"
        if abs(p) < MOVE_MIN:
            return f"unchanged from {of}"
        return f"{'up' if p > 0 else 'down'} {abs(p):.1f}% from {of}"

    def moved(self, k: dict, r: dict) -> str:
        """Plain direction, no judgement: 'Ad spend rose 154.3% to ₹2.7 lakh' (safe for neutral numbers)."""
        p = r["delta_pct"]
        if abs(p) < MOVE_MIN:
            return f"{k['name']} was unchanged at {_v(k, r['value'])}"
        return f"{k['name']} {'rose' if p > 0 else 'fell'} {abs(p):.1f}% to {_v(k, r['value'])}"


def six_text(r: dict, b: int | None = None, months_full: list[str] | None = None) -> str | None:
    """'highest in 6 months' / 'highest since May 2026' / 'first month of data' (fitted to the
    number's history, analysis.period.history_words), lower case for a sentence."""
    if b is None or months_full is None:          # no month context: the plain six-month words
        six = r.get("six")
        if six and (six["at_high"] or six["at_low"]):
            return f"{'highest' if six['at_high'] else 'lowest'} in {SIX} months"
        return None
    w = history_words(r, b, months_full)
    return w[0].lower() + w[1:] if w else None


def run_text(r: dict) -> str | None:
    """'rising for 3 months' / 'falling for 2 months' (the way the value itself went)."""
    m = r.get("momentum")
    if not m:
        return None
    return f"{'rising' if m['moves'] == 'up' else 'falling'} for {m['months']} months"


def line(ctx: Ctx, k: dict, r: dict) -> str:
    """'Walk-ins: 1,132, lower than October (1,778); lowest in 6 months; falling for 2 months.'"""
    text = f"{k['name']}: {_v(k, r['value'])}"
    extra = [e for e in (ctx.compare(k, r), six_text(r, ctx.b, ctx.data['months_full']) if not k.get('housekeeping') else None,
                              run_text(r)) if e]
    if extra:
        text += ", " + extra[0] + "".join(f"; {e}" for e in extra[1:])
    return text + "."


# ---------- housekeeping ----------
# (key, title, who acts, shown under "Data to fix"), in the order they are shown; empty groups are left out.
HK_GROUPS = (
    ("action", "Fix in the store records (Alert report)", "store manager", True),
    ("notes", "Good to know", "FYI", True),
    ("confirm", "To confirm against Power BI", "report owner", True),
    ("errors", "Problem reading the data – fix in Power BI", "report owner", True),
    ("no_base", "Nothing to compare with", "FYI", False),
    ("settle", "Too early to judge", "FYI", False),
    ("no_data", "No data this month", "FYI", False),
    ("no_source", "No data source yet", "FYI", False),
)
FIX_HINT = {"action": "fix in the store records", "confirm": "to confirm against Power BI",
            "errors": "fix in Power BI", "notes": None}


def housekeeping_item(k: dict, r: dict, ctx: Ctx | None = None) -> tuple[str, str | None] | None:
    """(group key, detail or None) for a number that needs housekeeping; None when it doesn't."""
    s = r["state"]
    if s == "no_source":
        return "no_source", None
    if s == "error":
        msg = str(k.get("error") or "").strip().rstrip(".")
        return "errors", msg[:80] or None
    if s == "to_confirm":
        return "confirm", _v(k, r["value"]) if r["value"] is not None else None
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
    if s == "no_base":
        label = ctx.base_label if ctx and ctx.base_label else "the comparison month"
        return "no_base", f"no data for {label}"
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
                hint = FIX_HINT[key]
                out.append(f"{text} – {hint}." if hint else (text if text.endswith(".") else text + "."))
    return out


# ---------- build ----------
def build_feedback(data: dict, res: dict) -> dict:
    ctx = Ctx(data, res)
    rows = []                         # every visible number: dict(d, k, r, area, hk)
    hk_all, hk_by_dept = [], {}       # (group key, text)
    for d, rd in zip(data["depts"], res["depts"]):
        mine = hk_by_dept[d["name"]] = []
        if d.get("error"):
            text = f"the Power BI report could not be read ({str(d['error'])[:80]})"
            hk_all.append(("errors", f"{d['name']} · {text}"))
            mine.append(("errors", _cap(text)))
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("hidden"):
                continue
            hk = housekeeping_item(k, r, ctx)
            rows.append({"d": d, "k": k, "r": r, "area": _area(d["name"]), "hk": bool(hk)})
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

    def gain(x: dict) -> float:       # signed change, positive = better
        return x["r"]["better"] or 0

    def head_first(x: dict) -> bool:
        return not x["k"].get("headline")

    def action(x: dict) -> str:
        k, owner = x["k"], x["d"].get("owner") or "department head"
        text = (k.get("action") or "").strip() or ASK.get(k.get("key"), "").format(owner=owner)
        if not text:
            since = f" since {ctx.base_label}" if ctx.base_label else ""
            text = f"Ask the {owner} what changed{since}."
        return text

    better = [x for x in rows if x["r"]["state"] == "better"]
    worse = [x for x in rows if x["r"]["state"] == "worse"]
    went_well = [f"{x['d']['name']} · {line(ctx, x['k'], x['r'])}" for x in sorted(better, key=gain, reverse=True)]
    needs_work = [{"text": f"{x['d']['name']} · {line(ctx, x['k'], x['r'])}", "action": action(x)}
                  for x in sorted(worse, key=gain)]

    store = store_insights(data, res, ctx.base_label)
    sections = {}
    for d in data["depts"]:
        mine = [x for x in rows if x["d"] is d]
        sec = {
            "went_well": [line(ctx, x["k"], x["r"]) for x in
                          sorted((x for x in mine if x["r"]["state"] == "better"), key=lambda x: (head_first(x), -gain(x)))],
            "needs_work": [{"text": line(ctx, x["k"], x["r"]), "action": action(x)} for x in
                           sorted((x for x in mine if x["r"]["state"] == "worse"), key=lambda x: (head_first(x), gain(x)))],
            "data_to_fix": _to_fix(hk_by_dept.get(d["name"], [])),
            "housekeeping": _groups(hk_by_dept.get(d["name"], []), owners),
        }
        if store["lines"] and _area(d["name"]) == "store":
            sec["notes"] = list(store["lines"])
        sections[d["name"]] = sec

    quick = _in_30_seconds(ctx, rows)
    return {"format": FORMAT, "source": "rules", "period": ctx.period, "compared_with": ctx.base_full,
            "in_30_seconds": quick, "overall_summary": " ".join(quick),
            "went_well": went_well, "needs_work": needs_work, "data_to_fix": _to_fix(hk_all),
            "sections": sections, "housekeeping": _groups(hk_all, owners)}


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


def _in_30_seconds(ctx: Ctx, rows: list[dict]) -> list[str]:
    """3-5 plain sentences: the overall picture, why (Store footfall vs buying, other links), the
    biggest moves of headline numbers elsewhere, and the records to fix."""
    sm = ctx.res["summary"]
    out = []
    if sm["judged"] and ctx.base_full:
        out.append(f"{ctx.period} compared with {ctx.base_full}: {sm['better']} better, {sm['steady']} about the "
                   f"same and {sm['worse']} worse ({sm['verdict'][0].lower() + sm['verdict'][1:]}).")
    else:
        out.append(f"{ctx.period}: there is no earlier month with data to compare with.")
    taken = set()
    # Store: fewer / more visitors and how many of them bought
    wi, cr = _find(rows, "store_walkins"), _find(rows, "store_conversion_rate")
    if _judged(wi) and _judged(cr):
        w_up, c_up = wi["r"]["value"] > wi["r"]["base"], cr["r"]["value"] > cr["r"]["base"]
        mark = six_text(wi["r"], ctx.b, ctx.data["months_full"])
        visits = (f"{'More' if w_up else 'Fewer'} people visited the stores ({_v(wi['k'], wi['r']['value'])} against "
                  f"{_v(wi['k'], wi['r']['base'])} in {ctx.base_label}{'; ' + mark if mark else ''})")
        now, then = round(cr["r"]["value"] * 100), round(cr["r"]["base"] * 100)
        if cr["r"]["state"] == "steady":
            buy, joiner = f"about as many of them bought ({now} of every 100)", "and"
        else:
            buy = f"{'more' if c_up else 'fewer'} of them bought: {now} of every 100, against {then} in {ctx.base_label}"
            joiner = "and" if w_up == c_up else "but"
        sales = _find(rows, "store_sales")
        tail = f" Store sales were {_v(sales['k'], sales['r']['value'])}, {ctx.compare(sales['k'], sales['r'])}." \
            if _judged(sales) else ""
        out.append(f"{visits}, {joiner} {buy}.{tail}")
        taken.add("store")
    # Social: spend and what it brought; Support: chats and results
    if ctx.base_label:
        ad, leads = _usable(rows, "social", "social_ad_spend"), _usable(rows, "social", "social_leads")
        if ad and leads:
            same = (ad["r"]["delta_pct"] > 0) == (leads["r"]["delta_pct"] > 0)
            out.append(f"Social media: {ctx.moved(ad['k'], ad['r'])}{' and ' if same else ' while '}"
                       f"{ctx.moved(leads['k'], leads['r'])} compared with {ctx.base_label}.")
            taken.add("social")
        chats, conv = _usable(rows, "support", "support_chats"), _usable(rows, "support", "support_chat_conversion")
        if chats and conv and len(out) < MAX_30S - 1:
            out.append(f"Customer support: {ctx.moved(chats['k'], chats['r'])} and "
                       f"{ctx.moved(conv['k'], conv['r'])} compared with {ctx.base_label}.")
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
        k, r = x["k"], x["r"]
        out.append(f"{x['d']['name']}: {k['name']} was {r['state']} at {_v(k, r['value'])}, {ctx.compare(k, r)}.")
    # records to fix
    awaiting = _find(rows, "store_missing_awaiting_reason")
    missing = _find(rows, "store_orders_missing_in_pos")
    if missing and missing["r"]["value"]:
        text = f"{_v(missing['k'], missing['r']['value'])} store orders are missing from the billing system"
        if awaiting and awaiting["r"]["value"]:
            text += f"; {_v(awaiting['k'], awaiting['r']['value'])} of them still have no reason written"
        out.append(text + ".")
    return out[:MAX_30S]


# kept for callers that label states
def state_label(state: str) -> str:
    return STATE_LABELS.get(state, state)
