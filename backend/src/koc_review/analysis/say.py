"""Plain sentences about numbers, and the one number format they and the cards use.

frontend/src/say.js is a line-by-line port (the dashboard writes the card sentences in the browser
when the month or the comparison changes); tests/test_plain_language.py checks that both give the same
sentences, and that every number in a sentence is a number the page shows.

Numbers are rounded for reading (fmt_read): counts whole (1,132; 51.1 L and 1.69 Cr from a lakh up), % whole (44%; one decimal under 10%,
e.g. 2.4%), money ₹426 / ₹84.7 L / ₹1.45 Cr, days 5.6 days. Exact values only in the tooltips.

Each KPI may have sentence templates in kpis.yaml: say_up / say_down / say_same (compared with another
month: the value went up / down / stayed about the same; not a judgement) and say_only (no comparison),
plus `meaning` (the card's always-visible line). A missing template is made from the KPI's name.
Placeholders: {value} {base} {per100} {base_per100} {num} {den} {month} {base_month} {name} {Name}.
After the template come the history sentences: "That's the lowest in 6 months." / "That's the highest
since May." / "This is the first month we have figures for." and "It has improved every month since July."

Writing rules (also in the AI prompt, checked by feedback/ai.py check_wording): start with what happened
in plain words, never with the number's name and a colon; one idea per sentence, about 20 words at most;
no semicolons, no brackets around numbers; no jargon (KPI, measure, conv, db, Stw, usual level, baseline,
momentum, settled, ratio).
"""
from __future__ import annotations

import math
import re

SIX = 6
TREND_STATES = ("better", "steady", "worse", "up", "down", "same")
TIME_UNITS = {"days": "days", "hours": "hours", "minutes": "min"}
TEMPLATE_KINDS = ("up", "down", "same", "only")
PLACEHOLDERS = ("value", "base", "per100", "base_per100", "num", "den", "month", "base_month", "name", "Name")
ONLY_PLACEHOLDERS = ("value", "per100", "num", "den", "month", "name", "Name")


def js_round(x: float) -> int:
    """Round half up, like JavaScript's Math.round."""
    return math.floor(x + 0.5)


def group(n: int) -> str:
    """Indian digit grouping of a whole number: 12,34,567."""
    s = str(abs(n))
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ("-" if n < 0 else "") + ",".join(parts + [tail])


def _dec(x: float, places: int) -> str:
    return f"{js_round(x * 10 ** places) / 10 ** places:.{places}f}"


def _pct_number(p: float) -> str:
    """44 / 2.4: whole numbers, one decimal under 10 when it isn't whole."""
    r1 = js_round(p * 10) / 10
    if abs(r1) < 10 and r1 != js_round(r1):
        return f"{r1:.1f}"
    return str(js_round(p))


def _money(a: float) -> str:
    if a >= 1e5:
        lakh = js_round(a / 1e4) / 10
        if a >= 1e7 or lakh >= 100:
            return _dec(a / 1e7, 2) + " Cr"
        return f"{lakh:.1f} L"
    return group(js_round(a))


def fmt_read(v: float | None, fmt: str) -> str:
    """The number as the page shows it (views.js fmt): rounded for reading."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    a, sign = abs(v), "-" if v < 0 else ""
    if fmt == "percent":
        return _pct_number(v * 100) + "%"
    if fmt == "currency":
        return (sign if js_round(a) else "") + "₹" + _money(a)
    if fmt in TIME_UNITS:
        return f"{_dec(v, 1)} {TIME_UNITS[fmt]}"
    if a >= 1e5:
        return sign + _money(a)
    r1 = js_round(v * 10) / 10
    if a < 100 and r1 != js_round(r1):
        return f"{r1:.1f}"
    return group(js_round(v))


def per100(v: float | None) -> str:
    """A share as 'out of every 100': 0.4423 -> '44'."""
    return "—" if v is None else _pct_number(v * 100)


def change_text(p: float | None) -> str:
    """'▲ 36%' / '▼ 12%' / '0%': the change from the comparison month, whole per cent."""
    if p is None or not math.isfinite(p):
        return ""
    r = js_round(abs(p))
    return "0%" if r == 0 else f"{'▲' if p > 0 else '▼'} {r}%"


# ---------- names and months ----------
# first words that keep their capital inside a sentence
PROPER = {"Google", "Amazon", "Instagram", "Facebook", "Meta", "Bitespeed", "Kwik", "Banjara", "Hyderabad"}


def say_name(k: dict) -> str:
    """The name inside a sentence: 'Orders delivered %' -> 'orders delivered'; 'POS orders', 'WhatsApp
    messages' and 'Google listing walk-ins' stay."""
    name = re.sub(r"\s*(?:%|\(%\)|\(₹\))$", "", k["name"]).strip()
    first = re.split(r"[\s\-→/]", name, maxsplit=1)[0]
    if len(name) < 2 or first in PROPER or not first[1:].islower():
        return name
    return name[:1].lower() + name[1:]


def month_word(months_full: list[str], i: int, b: int) -> str:
    """'October' (same year as month b) or 'October 2025'."""
    n = months_full[i]
    return n.split()[0] if n.split()[-1] == months_full[b].split()[-1] else n


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


# ---------- templates ----------
def default_template(k: dict, kind: str) -> str:
    return {
        "up": "{Name} went up to {value} in {month}, from {base} in {base_month}.",
        "down": "{Name} went down to {value} in {month}, from {base} in {base_month}.",
        "same": "{Name} stayed about the same at {value}, close to {base} in {base_month}.",
        "only": "In {month}, {name} came to {value}.",
    }[kind]


def template(k: dict, kind: str) -> str:
    return ((k.get("say") or {}).get(kind) or "").strip() or default_template(k, kind)


_SLOT = re.compile(r"\{(\w+)\}")


def fill(tpl: str, vals: dict) -> str | None:
    """The template with its placeholders filled; None when one has no value."""
    missing = False

    def one(m: re.Match) -> str:
        nonlocal missing
        v = vals.get(m.group(1))
        if v is None:
            missing = True
            return ""
        return v
    out = _SLOT.sub(one, tpl)
    return None if missing else _cap(out)


def _at(series: list | None, i: int):
    return series[i] if series is not None and 0 <= i < len(series) else None


def values(k: dict, r: dict, b: int, months_full: list[str], base_i: int | None) -> dict:
    """What the placeholders stand for, as the page shows it."""
    f, pc = k["format"], k["format"] == "percent"
    name = say_name(k)
    out = {"value": fmt_read(r["value"], f) if r["value"] is not None else None,
           "base": fmt_read(r["base"], f) if r.get("base") is not None else None,
           "per100": per100(r["value"]) if pc and r["value"] is not None else None,
           "base_per100": per100(r["base"]) if pc and r.get("base") is not None else None,
           "month": months_full[b].split()[0],
           "base_month": month_word(months_full, base_i, b) if base_i is not None and 0 <= base_i < len(months_full) else None,
           "name": name, "Name": _cap(name), "num": None, "den": None}
    num, den = _at(k.get("num"), b), _at(k.get("den"), b)
    if num is not None and den is not None:
        out["num"] = fmt_read(num, k.get("num_format") or "number")
        out["den"] = fmt_read(den, k.get("den_format") or "number")
    return out


def say(k: dict, kind: str, vals: dict) -> str:
    """The KPI's template of this kind, filled; the default one when a placeholder has no value."""
    return fill(template(k, kind), vals) or fill(default_template(k, kind), vals) or ""


# ---------- history: highs, lows and runs ----------
def history(k: dict, r: dict, b: int, months_full: list[str], runs: bool = True) -> str:
    """'That's the lowest in 6 months.' / 'That's the highest since May.' / 'That's the highest in 25
    months.' / 'This is the first month we have figures for.', then 'It has improved every month since
    July.' ('' when none applies: housekeeping, no data, a number that can't be judged yet). runs=False
    leaves out the run (it says better or worse, which the this-month-only view never does)."""
    first = r.get("first")
    if k.get("housekeeping") or first is None or r["value"] is None:
        return ""
    if r["state"] not in TREND_STATES and r["state"] != "no_base":
        return ""
    span = b - first + 1
    if span == 1:
        return "This is the first month we have figures for."
    out = []
    rec, six = r.get("record"), r.get("six")
    if rec and (rec["at_high"] or rec["at_low"]):
        out.append(f"That's the {'highest' if rec['at_high'] else 'lowest'} in {rec['months']} months.")
    elif six and (six["at_high"] or six["at_low"]):
        word = "highest" if six["at_high"] else "lowest"
        out.append(f"That's the {word} since {month_word(months_full, first, b)}." if span < SIX
                   else f"That's the {word} in {SIX} months.")
    m = r.get("momentum")
    if runs and m and m.get("since") is not None:
        out.append(f"It has {'improved' if m['dir'] == 'improving' else 'got worse'} every month since "
                   f"{month_word(months_full, m['since'], b)}.")
    return " ".join(out)


# ---------- the sentences ----------
def reason(k: dict, r: dict, b: int, months_full: list[str], base_i: int | None) -> str:
    """Why a number has no comparison sentence, in plain words."""
    month = months_full[b].split()[0]
    st = r["state"]
    if st == "no_base":
        when = months_full[base_i] if base_i is not None and 0 <= base_i < len(months_full) else "the other month"
        return f"There is no {when} figure to compare with."
    if st == "not_settled":
        return f"{month}'s figures are still coming in, so it is too early to judge."
    if st == "to_confirm":
        return "This is a new number. It still has to be checked against Power BI."
    if st == "no_data":
        return f"There is no {months_full[b]} figure."
    if st == "no_source":
        return "There is no data source for this number yet."
    if st == "error":
        return "There was a problem reading this number."
    return ""


def _kind(r: dict) -> str:
    if r["state"] in ("steady", "same"):
        return "same"
    return "up" if r["value"] > r["base"] else "down" if r["value"] < r["base"] else "same"


def compare_sentence(k: dict, r: dict, b: int, months_full: list[str], base_i: int | None) -> str:
    """The card's line when compared with another month: the KPI's say_up / say_down / say_same, then
    its history. Numbers that are not judged (information, records to fix) say the same kind of sentence
    without a colour; numbers without a comparison say why."""
    vals = values(k, r, b, months_full, base_i)
    st = r["state"]
    comparable = r["value"] is not None and r.get("base") is not None and vals["base_month"] is not None
    if st in TREND_STATES or (st in ("info", "action", "not_judged") and comparable):
        text = say(k, _kind(r), vals)
    elif st in ("info", "action", "not_judged") and r["value"] is not None:
        text = say(k, "only", vals)
    else:
        text = reason(k, r, b, months_full, base_i)
    h = history(k, r, b, months_full)
    return f"{text} {h}".strip()


def only_sentence(k: dict, r: dict, b: int, months_full: list[str]) -> str:
    """This month only, no comparison: the KPI's say_only, then its history (or why there is no value)."""
    if r["value"] is None:
        return reason(k, r, b, months_full, None)
    text = say(k, "only", values(k, r, b, months_full, None))
    h = history(k, r, b, months_full, runs=False)
    return f"{text} {h}".strip()


def summary_sentence(sm: dict, base_name: str | None) -> str:
    """'Compared with October 2026, 13 numbers got better, 1 stayed about the same and 24 got worse.'"""
    if not sm.get("judged") or not base_name:
        return f"There is no {base_name} data to compare with." if base_name else "There is nothing to compare with."
    parts = [(sm["better"], "got better"), (sm["steady"], "stayed about the same"), (sm["worse"], "got worse")]
    parts = [(n, w) for n, w in parts if n]
    words = [f"{n} {w}" for n, w in parts]
    n0 = parts[0][0]
    words[0] = f"{n0} number{'' if n0 == 1 else 's'} {parts[0][1]}"
    text = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return f"Compared with {base_name}, {text}."
