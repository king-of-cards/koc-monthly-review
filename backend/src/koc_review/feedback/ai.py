"""AI-written feedback (claude | gemini | ollama) with the rule-based feedback as the fallback.

FEEDBACK_PROVIDER in .env picks the provider (default: rules). Keys, models and URLs are read from
.env only (settings.read_env):
  claude   ANTHROPIC_API_KEY, CLAUDE_MODEL (default claude-opus-5-5; the older name
           ANTHROPIC_MODEL is still read when CLAUDE_MODEL is not set)
  gemini   GEMINI_API_KEY, GEMINI_MODEL (default gemini-3.5-flash-lite), GEMINI_FALLBACK_MODEL
           (optional: tried when the provider is still busy after every retry, before the rules)
  ollama   OLLAMA_URL (default http://localhost:11434), OLLAMA_MODEL (required)
model_for() is the one place that picks the model; fb["ai_model"] records the model that was used
(or tried, when the feedback fell back to the rules).
All three are called over HTTPS with requests (the Anthropic Python SDK's compiled parts are blocked
by Windows Application Control on the office PC; plain HTTP works on both the PC and the server).

What the AI sees: build_input() - the computed summary only. Department and KPI names, formatted
values as the cards round them (₹84.7 L, 44%), the card's plain sentence and the "this month only"
sentence, "out of every 100" for shares, the comparison month's value (last month by default) and the change, the trend word (Better /
About the same / Worse; More / Less / Same for numbers that are not judged), the same month
last year when it has data, the highest and lowest month of the last 6, "rising / falling for N
months", notes and flags (to confirm, too early to judge...), the department summaries and the
Store insight lines. There is no average anywhere. No row-level data, no per-person breakdowns or segments: the
staff table goes in only as aggregates ("the top executive converts X%"). Long digit runs (phone
numbers) are blanked out of every text as a last safety net (scrub()).

Structured output: each provider is asked for JSON in our schema (Claude output_config json_schema,
Gemini responseMimeType + responseSchema, Ollama format).

The AI writes in_30_seconds, went_well, needs_work [{text, action}], and went_well / needs_work per
department in sections, and this_month_only {in_30_seconds, sections: {dept: {this_month}}}, the
version for "No comparison", in the same request. Data to fix (records to fix, numbers to confirm, problems reading the data,
notes), housekeeping and the store notes are facts, not judgement: they always come from the rules, so
the final feedback has the rule-based shape (rules.py FORMAT 4) whichever source wrote it.

Guard rail (validate()): tolerant of shape, strict on numbers.
  - shape: a missing top list (in_30_seconds, went_well, needs_work) or department section / list ->
    the rule-based one. Each filled gap is listed in fb["ai_fixes"] (and logged).
  - a went_well / needs_work item about a number that is not judged (More / Less / Same, e.g. Ad
    spend) is dropped and noted in fb["ai_fixes"]: those numbers are never better or worse.
  - unusable JSON (not JSON, wrong types, nothing usable): one retry telling the model exactly what
    was wrong, then the rule-based feedback.
  - numbers: every number the AI wrote must match a number in the input at the precision written
    (₹, %, commas, lakh / crore / k allowed; "83.9 lakh" matches ₹83,94,938; "46%" matches 46.2%).
    An invented or calculated number rejects the AI text at once (no retry).
  - wording (check_wording):
      * "target", "goal", "on track", "off track", "missed" (other than "missed calls") are never
        used: the review has no targets;
      * no average and no jargon: "average" (except inside a number's name such as "Average order
        value"; "on average" is fine), "usual level", "3-month", "baseline", "KPI", "measure", "ratio",
        "momentum", "settled", "Stw", "conv", "db";
      * no semicolons and no sentence over MAX_WORDS (30) words;
      * this_month_only compares with nothing (no "up from", "than", "better", ...);
      * "in a row", "streak", "consecutive", "for N months" only about a KPI whose input has a
        rising_or_falling value, with its direction and month count;
      * "6-month high / low", "highest / lowest in 6 months" only about a KPI whose input marks it
        (six_months), the right way round.
    A wrong sentence gets one retry naming it, then the rule-based feedback.
An HTTP error, a timeout or a refusal also falls back to the rules; the reason is in
fb["fallback_reason"] and fb["source"] says which provider actually wrote the text. The raw answers
are saved to output/logs/<YYYY-MM>-ai-response.json when the run passes log_dir.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from ..analysis.period import STATE_LABELS, analyze_period, summary_text, trust_text
from ..analysis.say import fmt_read, history, js_round, month_word, per100
from ..analysis.store import store_dept, store_insights
from ..settings import read_env
from .rules import PLAIN_RULES, Ctx, because, build_feedback, follow_on_groups, small_win, together

PROVIDERS = ("rules", "claude", "gemini", "ollama")
TIMEOUT_S = 300
# breakdowns whose keys are people's names never leave the machine
PEOPLE = re.compile(r"execut|employee|attended|staff|agent|caller|photograph|person|people|sales ?man|"
                    r"user|member|name of|customer name|phone|mobile", re.I)
PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d -]{8,}\d)(?!\d)")
LISTS = ("went_well", "needs_work", "data_to_fix")      # the three lists, top level and per department
AI_LISTS = ("went_well", "needs_work")                   # what the AI writes; data_to_fix comes from the rules
ONLY_KEY = "this_month_only"                             # the "No comparison" version


class FeedbackError(Exception):
    """Why AI feedback can't be used (recorded as fb['fallback_reason'])."""


# ---------- the input: computed numbers only ----------
def _f(v: float | None, fmt: str) -> str | None:
    """The number as the card shows it (analysis/say.py fmt_read)."""
    return None if v is None else fmt_read(v, fmt)


def _pct_text(p: float | None) -> str | None:
    """'+36%' / '-12%': the change, whole per cent like the card's ▲ / ▼."""
    if p is None or not math.isfinite(p):
        return None
    r = js_round(abs(p))
    return "0%" if r == 0 else f"{'+' if p > 0 else '-'}{r}%"


def momentum_text(m: dict | None, months_full: list[str] | None = None, b: int | None = None) -> str | None:
    """'rising for 3 months (every month since August)' (the input's rising_or_falling)."""
    if not m:
        return None
    text = f"{'rising' if m['moves'] == 'up' else 'falling'} for {m['months']} months"
    if months_full is not None and b is not None and m.get("since") is not None:
        text += f" (every month since {month_word(months_full, m['since'], b)})"
    return text


def _flags(k: dict, r: dict) -> list[str]:
    out = []
    st = r["state"]
    if st == "to_confirm":
        out.append("to confirm against Power BI (not compared yet)")
    if st == "not_settled":
        out.append("too early to judge (this month's figures are still coming in)")
    if st == "no_base":
        out.append("nothing to compare with (the comparison month has no data)")
    if st == "action":
        out.append("a record to fix, not a trend")
    if k.get("info"):
        out.append("for information only")
    if k.get("error"):
        out.append("problem reading the Power BI data")
    if k.get("unavailable"):
        out.append("no data source yet")
    if k.get("snapshot"):
        out.append("a count at the month's end, not a monthly total")
    return out


def safe_breakdown(b: dict) -> bool:
    if b.get("people"):
        return False
    text = f"{b.get('name', '')} {(b.get('src') or {}).get('detail', '')}"
    return not PEOPLE.search(text)


def scrub(x: Any) -> Any:
    """Every string with long digit runs (phone numbers) blanked out: the last safety net."""
    if isinstance(x, str):
        return PHONE.sub("[number removed]", x)
    if isinstance(x, dict):
        return {k: scrub(v) for k, v in x.items()}
    if isinstance(x, list):
        return [scrub(v) for v in x]
    return x


def _month_value(k: dict, p: dict | None, mf: list[str]) -> str | None:
    return f"{fmt_read(p['value'], k['format'])} ({mf[p['month']]})" if p and p["value"] is not None else None


def build_input(data: dict, res: dict) -> dict:
    """The summary the AI is given for the analysed period (res = analyze_period(...))."""
    a, b = res["from"], res["to"]
    mf = data["months_full"]
    ctx = Ctx(data, res)
    period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
    rng = res.get("compare_range")
    compare = ctx.base_full
    si = store_dept(data)
    store = store_insights(data, res, ctx.base_label) if si is not None else {"facts": {}}
    only = analyze_period(data, a, b, "none")
    octx = Ctx(data, only)
    depts = []
    for di, (d, rd) in enumerate(zip(data["depts"], res["depts"])):
        kpis = []
        for k, r, ro in zip(d["kpis"], rd["kpis"], only["depts"][di]["kpis"]):
            if k.get("hidden"):
                continue
            six = r.get("six") or None
            item = {
                "kpi": k["name"], "what_it_means": (k.get("meaning") or k.get("tip") or "").replace("{month}", period) or None, "block": k.get("block"),
                "better_when": {"higher": "higher", "lower": "lower", "neutral": "neither"}[k["dir"]],
                "value": _f(r["value"], k["format"]),
                "trend": STATE_LABELS[r["state"]] if r["trend"] else None,
                "not_judged_because": None if r["trend"] else STATE_LABELS[r["state"]],
                "headline": True if k.get("headline") else None,
                "what_to_do_if_worse": k.get("action") or None,
                "too_small_for_went_well": True if r["state"] == "better" and small_win(k, r) else None,
                "comparison_month_value": _f(r["base"], k["format"]), "change": _pct_text(r["delta_pct"]),
                "same_month_last_year": _f(r.get("ly"), k["format"]),
                "out_of_every_100": per100(r["value"]) if k["format"] == "percent" and r["value"] is not None else None,
                "write_share_as": (f"{per100(r['value'])} out of every {'₹' if k.get('num_format') == 'currency' else ''}100"
                                   if k["format"] == "percent" and r["value"] is not None else None),
                "plain_sentence": ctx.sentence(k, r) if a == b else None,
                "card_context": (history(k, r, b, mf) or None) if a == b else None,
                "this_month_sentence": octx.only(k, ro) if a == b and r["value"] is not None else None,
            }
            num, den = (k.get("num") or [None] * (b + 1))[b], (k.get("den") or [None] * (b + 1))[b]
            if a == b and k["format"] == "percent" and num is not None and den is not None:
                item["parts"] = {"of": fmt_read(den, k.get("den_format") or "number"),
                                 "part": fmt_read(num, k.get("num_format") or "number")}
            if six and a == b:
                item["highest_in_last_6_months"] = _month_value(k, six["high"], mf)
                item["lowest_in_last_6_months"] = _month_value(k, six["low"], mf)
                span = b - r["first"] + 1 if r.get("first") is not None else 0
                word = "high" if six["at_high"] else "low" if six["at_low"] else None
                if word and r["trend"] and span >= 6:
                    item["six_months"] = f"6-month {word}"
                elif word and r["trend"] and span > 1:      # fewer than 6 months of history
                    item["high_low_since"] = f"{'highest' if word == 'high' else 'lowest'} since {mf[r['first']]}"
                rec = r.get("record")
                if rec and (rec["at_high"] or rec["at_low"]) and r["trend"]:
                    item["high_low_all_months"] = f"{'highest' if rec['at_high'] else 'lowest'} in {rec['months']} months"
            if r.get("first") is not None:
                item["data_since"] = mf[r["first"]]
                if r["first"] == b:
                    item["first_month_of_data"] = True
            if r.get("momentum"):
                item["rising_or_falling"] = momentum_text(r["momentum"], mf, b)
            fl = _flags(k, r)
            if fl:
                item["flags"] = fl
            kpis.append({x: v for x, v in item.items() if v is not None})
        bds = []
        for bd in d.get("breakdowns") or []:
            if bd.get("error") or not safe_breakdown(bd):
                continue
            rows = sorted(((key, v) for i, key, v in bd["rows"] if i == b and v is not None), key=lambda x: -x[1])
            if rows:
                bds.append({"breakdown": bd["name"], "top": [{"key": key, "value": _f(v, bd["format"])}
                                                            for key, v in rows[:bd.get("top", 5)]]})
        rows = [{"d": d, "k": k, "r": r} for k, r in zip(d["kpis"], rd["kpis"]) if not k.get("hidden")]
        groups = follow_on_groups({"depts": [d]}, rows) if a == b else {}
        follow = [{"type": groups[id(x)][2], "cause": x["k"]["name"],
                   "effects": [e["k"]["name"] for e in groups[id(x)][0]],
                   "write_as": together(ctx, x, groups[id(x)][0], groups[id(x)][3]) if groups[id(x)][2] == "together"
                   else f"{ctx.sentence(x['k'], x['r'])} {because(x, groups[id(x)][0])}",
                   "action": groups[id(x)][1] or x["k"].get("action") or ""}
                  for x in rows if id(x) in groups]
        sm = rd["summary"]
        dept = {
            "department": d["name"], "owner_role": d.get("owner") or None,
            "summary": summary_text(sm), "verdict": sm["verdict"],
            "few_kpis_judged": True if sm["few"] else None,
            "trust": trust_text(rd["trust"]),
            "note": d.get("note"), "kpis": kpis, "breakdowns": bds or None, "follow_on": follow or None,
            "importance": d.get("importance"),
            "store_insights": (store["facts"] or None) if di == si else None,
        }
        depts.append({x: v for x, v in dept.items() if v is not None})
    osm = res["summary"]
    return scrub({
        "period": period, "compared_with": compare,
        "overall": {"summary": summary_text(osm), "verdict": osm["verdict"], "trust": trust_text(res["trust"])},
        "how_to_read": "There are no targets and no averages. Each number is compared with the comparison "
                       "month (compared_with). Numbers are written as the dashboard cards show them: use them exactly "
                       "like that. comparison_month_value = that month's value, change = the change from it. trend: "
                       "Better / Worse = clearly higher or lower than the comparison month, the good / bad way; About "
                       "the same = within a few percent; More / Less / Same for numbers that are not judged (e.g. "
                       "shipments). out_of_every_100 = a share written as \"N out of every 100\"; parts = the two "
                       "numbers a share is made of; write_share_as = how to write the share (\"out of every ₹100\" for "
                       "money). plain_sentence = how the card says it against the comparison month; card_context = "
                       "the card's high / low and run sentences, to be copied word for word; this_month_sentence = "
                       "how to say it with no comparison. follow_on = a root cause and the numbers that fell (or "
                       "rose) with it: one item, written like write_as, with its action. rising_or_falling = the value "
                       "moved the same way 2+ months running (every month since the month given). six_months = this "
                       "month is the highest or lowest of the last 6; high_low_since = the highest / lowest since the "
                       "data began (fewer than 6 months of data); high_low_all_months = the highest / lowest of all "
                       "the months there are figures for; first_month_of_data = no earlier month: never say highest or lowest in "
                       "N months for it. same_month_last_year = context only. headline = one of the department's "
                       "main numbers.",
        "notes": [f"{n['dept']}: {n['text']}" for n in data.get("notices") or []] or None,
        "departments": depts,
    })


# ---------- the prompt ----------
EXAMPLES = (
    ("Budget captured %: 55.6%, higher than October (41.1%); highest in 6 months; rising for 4 months.",
     "Customers came in planning to spend ₹1.45 Cr. We turned ₹80.8 L of that into orders, which is 56 out "
     "of every ₹100, up from 41 in October. That's the highest in 7 months. It has improved every month since July."),
    ("Walk-ins: 1,132, lower than October (1,778); lowest in 6 months.",
     "Fewer people visited our stores: 1,132 in November, down from 1,778 in October. That's the lowest in 6 months."),
    ("Conversion rate 43.7% vs 38.8% (momentum positive, above baseline).",
     "More visitors bought something: 44 out of every 100, up from 39 in October."),
    ("Average delivery time: 5.6 days; better than October (6.3 days).",
     "Parcels reached customers faster: 5.6 days on average from booking to delivery, down from 6.3 days."),
    ("Shipping cost per shipment (domestic) worse at ₹426 (+37.9%).",
     "Each domestic parcel cost us more to send: ₹426, up from ₹309 in October. Comparing courier rates could "
     "bring this down."),
)

SYSTEM = """You write the monthly performance review for King of Cards' department heads and management.
They are not data people. You are given a JSON summary that was already computed from Power BI. Write
the review from it. There are no targets and no averages: every number is compared with the
comparison month given in compared_with (normally last month).

Writing rules (strict):
""" + "\n".join(f"- {r}" for r in PLAIN_RULES) + """

Bad and good (the numbers here are examples only: use the input's numbers):
""" + "\n".join(f"- Bad: {bad}\n  Good: {good}" for bad, good in EXAMPLES) + """

Rules:
- Use only the numbers in the input, written exactly as they appear there (a share may be written as
  "N out of every 100" using out_of_every_100). Never calculate a new number: no sums, differences,
  averages, ratios or projections.
- Each number has a plain_sentence: use it as your model, and join the numbers into a story. Never write
  "target", "goal", "on track", "off track" or "missed" (the number "Missed calls" is fine).
- in_30_seconds: 3 to 5 items, each one or two short sentences, on what happened this month and why,
  most important first (e.g. "Fewer people visited our stores: 1,132 in November, down from 1,778 in
  October. But more of them bought something: 44 out of every 100.").
- went_well: the numbers marked Better (biggest change first). needs_work: the numbers marked Worse
  (biggest change first), each as {text, action}: text says what happened with its numbers, action is
  one concrete thing to do (use what_to_do_if_worse where given), or "" when there is no specific
  action: never a general "ask the manager what changed". Where a department has follow_on, write that
  group as ONE item (text like its write_as, its action), not one item each. Write "Because of that"
  only for a follow_on of type cause; a type together group is joined with "and", no cause claimed.
  Order each list by importance: cause groups first, then stores, sales calls, support, logistics,
  production, social media, HR, Amazon, and headline numbers first within a department. Records to fix and numbers to
  confirm are listed separately (not by you): leave them out. A number marked too_small_for_went_well
  changed too little to call a win: leave it out of went_well. A number appears in only one list. Numbers
  marked More / Less / Same are not judged: never put them in went_well or needs_work, and never call
  them better or worse.
- Do the same per department in sections (the department's own numbers, headline numbers first).
- this_month_only: the same review for readers who chose "No comparison". in_30_seconds (3 to 5 items)
  and sections {department: {this_month: [one sentence per headline number]}}, built from the
  this_month_sentence values, the departments in this order: stores, sales calls, support, logistics,
  production, social media, HR, Amazon last. Say only what happened this month: never compare with
  another month, never write better, worse, up from, down from, compared, rose or fell, and no highs,
  lows or runs ("highest in 6 months", "every month since ...").
- Flag items marked "to confirm", "too early to judge" or "nothing to compare with" as such; never
  present them as firm results. Records to fix are actions on the store records, not trends.
- Highs, lows and runs: write them ONLY as the number's card_context says them, word for word (e.g.
  "That's the highest in 7 months. It has improved every month since June."), and only for a number
  that has a card_context. Never your own version ("6-month high", "rising for 5 months").
- Look for links across departments (e.g. ad leads vs store walk-ins vs conversions) and use the
  store_insights lines; say what they suggest, using the given numbers only.
- No cap on items: list everything that matters. Be concrete and brief; no filler.
- Refer to people only by the role given in owner_role; never name staff.
- Answer with JSON only, in exactly the requested shape. "sections" has one entry per department,
  keyed by the exact department name; so has this_month_only.sections."""


def json_schema(dept_names: list[str]) -> dict:
    lst = {"type": "array", "items": {"type": "string"}}
    work = {"type": "array", "items": {"type": "object", "properties": {"text": {"type": "string"},
                                                                         "action": {"type": "string"}},
                                       "required": ["text", "action"], "additionalProperties": False}}
    three = {"went_well": lst, "needs_work": work}
    section = {"type": "object", "properties": dict(three), "required": list(AI_LISTS), "additionalProperties": False}
    only_section = {"type": "object", "properties": {"this_month": lst}, "required": ["this_month"],
                    "additionalProperties": False}
    only = {"type": "object", "properties": {
        "in_30_seconds": lst,
        "sections": {"type": "object", "properties": {n: only_section for n in dept_names},
                     "required": list(dept_names), "additionalProperties": False}},
        "required": ["in_30_seconds", "sections"], "additionalProperties": False}
    return {
        "type": "object",
        "properties": {
            "in_30_seconds": lst, **three,
            "sections": {"type": "object", "properties": {n: section for n in dept_names},
                         "required": list(dept_names), "additionalProperties": False},
            "this_month_only": only,
        },
        "required": ["in_30_seconds", *AI_LISTS, "sections", ONLY_KEY],
        "additionalProperties": False,
    }


def user_prompt(inp: dict) -> str:
    return ("Monthly summary (computed; use only these numbers):\n\n"
            + json.dumps(inp, ensure_ascii=False, indent=1)
            + "\n\nReturn the review as JSON with keys in_30_seconds (3-5 strings), went_well (strings), "
              "needs_work (list of {text, action}), sections ({department name: {went_well, needs_work}}) and "
              "this_month_only ({in_30_seconds, sections: {department name: {this_month}}}).")


# ---------- providers (HTTP) ----------
DEFAULT_MODELS = {"claude": "claude-opus-5-5", "gemini": "gemini-3.5-flash-lite", "ollama": ""}
MODEL_KEYS = {"claude": ("CLAUDE_MODEL", "ANTHROPIC_MODEL"), "gemini": ("GEMINI_MODEL",),
              "ollama": ("OLLAMA_MODEL",)}


def model_for(provider: str, env: dict) -> str:
    """The model for a provider: the first of its .env keys that is set, else the default."""
    for key in MODEL_KEYS[provider]:
        if (env.get(key) or "").strip():
            return env[key].strip()
    return DEFAULT_MODELS[provider]


class BusyError(FeedbackError):
    """HTTP 503 (overloaded) or 429 (rate limited): worth waiting and trying again."""


BUSY_STATUS = (429, 503)
BUSY_WAITS_S = (30, 60, 120)      # waits before the 2nd, 3rd and 4th try of a busy provider


def _http_error(name: str, resp: requests.Response) -> FeedbackError:
    # never echo request headers (they carry the key); the body is the API's error message
    cls = BusyError if resp.status_code in BUSY_STATUS else FeedbackError
    return cls(f"{name}: HTTP {resp.status_code}: {resp.text[:300]}")


def call_with_busy_retry(call: Callable, args: tuple, log: Callable[[str], None] | None = None,
                         sleep: Callable[[float], None] = time.sleep,
                         waits: tuple[float, ...] = BUSY_WAITS_S) -> tuple[str, list[str]]:
    """call(*args); on HTTP 503 / 429 wait 30 s, 60 s, 120 s and try again (up to 3 more tries).
    Returns (answer, one line per busy attempt); the last BusyError is raised when every try was busy."""
    notes: list[str] = []
    for n in range(len(waits) + 1):
        try:
            return call(*args), notes
        except BusyError as e:
            if n == len(waits):
                notes.append(f"attempt {n + 1}: {str(e)[:120]}; no tries left")
                if log:
                    log(notes[-1])
                err = BusyError(f"{e} (busy on {n + 1} tries)")
                err.busy_notes = notes
                raise err from None
            notes.append(f"attempt {n + 1}: {str(e)[:120]}; waiting {waits[n]:g} s before trying again")
            if log:
                log(notes[-1])
            sleep(waits[n])
    raise AssertionError("unreachable")


def call_claude(system: str, prompt: str, schema: dict, env: dict) -> str:
    key = env.get("ANTHROPIC_API_KEY")
    if not key:
        raise FeedbackError("claude: ANTHROPIC_API_KEY is not set in .env")
    model = model_for("claude", env)
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    body: dict[str, Any] = {
        "model": model, "max_tokens": 16000, "system": system,
        "messages": [{"role": "user", "content": prompt}],
        "output_config": {"effort": "high", "format": {"type": "json_schema", "schema": schema}},
    }
    if model in ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"):
        # on a safety decline the API re-runs the request on a fallback model in the same call
        headers["anthropic-beta"] = "server-side-fallback-2026-07-01"
        body["fallbacks"] = "default"
    resp = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=body, timeout=TIMEOUT_S)
    if resp.status_code != 200:
        raise _http_error("claude", resp)
    out = resp.json()
    if out.get("stop_reason") == "refusal":
        raise FeedbackError("claude: the model declined the request")
    if out.get("stop_reason") == "max_tokens":
        raise FeedbackError("claude: the answer was cut off (max_tokens)")
    text = next((b.get("text") for b in out.get("content", []) if b.get("type") == "text"), None)
    if not text:
        raise FeedbackError("claude: no text in the answer")
    return text


def gemini_schema(schema: Any) -> Any:
    """Our JSON schema in Gemini's responseSchema dialect (OpenAPI subset: upper-case types, no
    additionalProperties); required keys and enums are kept."""
    if isinstance(schema, list):
        return [gemini_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for k, v in schema.items():
        if k == "additionalProperties":
            continue
        if k == "type" and isinstance(v, str):
            out[k] = v.upper()
        elif k == "properties":
            out[k] = {name: gemini_schema(s) for name, s in v.items()}
        else:
            out[k] = gemini_schema(v)
    return out


def call_gemini(system: str, prompt: str, schema: dict, env: dict) -> str:
    key = env.get("GEMINI_API_KEY")
    if not key:
        raise FeedbackError("gemini: GEMINI_API_KEY is not set in .env")
    model = model_for("gemini", env)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": gemini_schema(schema)}}
    resp = requests.post(url, headers={"x-goog-api-key": key, "content-type": "application/json"},
                         json=body, timeout=TIMEOUT_S)
    if resp.status_code != 200:
        raise _http_error("gemini", resp)
    try:
        return resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as e:
        raise FeedbackError(f"gemini: unexpected answer ({e!r})") from None


def call_ollama(system: str, prompt: str, schema: dict, env: dict) -> str:
    model = model_for("ollama", env)
    if not model:
        raise FeedbackError("ollama: OLLAMA_MODEL is not set in .env")
    url = (env.get("OLLAMA_URL") or "http://localhost:11434").rstrip("/") + "/api/chat"
    body = {"model": model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    resp = requests.post(url, json=body, timeout=TIMEOUT_S)
    if resp.status_code != 200:
        raise _http_error("ollama", resp)
    try:
        return resp.json()["message"]["content"]
    except (KeyError, TypeError) as e:
        raise FeedbackError(f"ollama: unexpected answer ({e!r})") from None


CALLERS: dict[str, Callable[[str, str, dict, dict], str]] = {
    "claude": call_claude, "gemini": call_gemini, "ollama": call_ollama}


# ---------- the guard rail ----------
_NUM = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+)(\.\d+)?"
    r"(\s*(?:%|lakhs?\b|lacs?\b|crores?\b|[cC]r\b|L\b|k\b|K\b|thousand\b|million\b|mn\b))?")
_MULT = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "l": 1e5, "crore": 1e7, "crores": 1e7,
         "cr": 1e7, "k": 1e3, "thousand": 1e3, "million": 1e6, "mn": 1e6}
ALWAYS_OK = set(range(0, 13)) | {100}   # list numbering, "3 months", "of every 100": always fine


def numbers(text: str) -> list[tuple[float, float, str]]:
    """Numbers in a text as (value in base units, rounding tolerance, as written)."""
    out = []
    for m in _NUM.finditer(text):
        whole, frac, unit = m.group(1), m.group(2) or "", (m.group(3) or "").strip()
        n = float(whole.replace(",", "") + frac)
        dec = len(frac) - 1 if frac else 0
        mult = _MULT.get(unit.lower(), 1.0) if unit != "%" else 1.0
        out.append((n * mult, 0.5 * 10 ** -dec * mult + 1e-9, m.group(0).strip()))
    return out


def allowed_numbers(inp: Any) -> list[float]:
    vals: list[float] = []

    def walk(x: Any) -> None:
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            if math.isfinite(x):
                vals.append(abs(float(x)))
        elif isinstance(x, str):
            vals.extend(v for v, _, _ in numbers(x))
        elif isinstance(x, dict):
            for k, v in x.items():
                walk(k)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(inp)
    return vals


def _texts(x: Any, path: str = ""):
    if isinstance(x, str):
        yield path, x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from _texts(v, f"{path}.{k}" if path else str(k))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from _texts(v, f"{path}[{i}]")


def check_numbers(fb: dict, inp: dict) -> list[str]:
    """Numbers in the feedback that match no number in the input."""
    allowed = allowed_numbers(inp)
    bad = []
    for path, text in _texts(fb):
        for v, tol, raw in numbers(text):
            if v in ALWAYS_OK or any(abs(v - a) <= tol for a in allowed):
                continue
            bad.append(f"{raw!r} in {path}")
    return bad


# ---------- wording: no target talk; trend claims must match the input ----------
_NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "eleven": 11, "twelve": 12}
_N = r"(?:\d+|" + "|".join(_NUM_WORDS) + r")"
BANNED = re.compile(r"\btargets?\b|\btargeted\b|\bgoals?\b|\bon[- ]track\b|\boff[- ]track\b|"
                    r"\bmissed\b(?! calls?\b)", re.I)
# words managers should never have to decode (the plain-language rules)
JARGON = re.compile(r"(?<!\bon )\baverages?\b|\busual levels?\b|\b(?:3|three)[- ]month\b(?! (?:high|low))|\bbaselines?\b|"
                    r"\bmomentum\b|\b(?:un)?settled\b|\battrition\b|\bstw\b|\bconv\b|\bdb\b|\bKPIs?\b|"
                    r"\bmeasures?\b|\bmetrics?\b|\bratios?\b|\bPOS\b|\bGMB\b|\bRTOs?\b", re.I)
MAX_WORDS = 30          # a sentence over this many words is rejected (the rules ask for about 20)
# the "No comparison" version never compares
COMPARING = re.compile(r"\bbetter\b|\bworse\b|\bup from\b|\bdown from\b|\bcompared?\b|\bcomparison\b|"
                       r"\brose\b|\bfell\b|\bincreased?\b|\bdecreased?\b|\bimproved?\b", re.I)
MOMENTUM = re.compile(r"\bmomentum\b|\bin a row\b|\b\d+ months running\b|\bstreaks?\b|\bconsecutive(?:ly)?\b|\bstraight months?\b|"
                      r"\bevery month since\b|"
                      rf"\bfor (?:the (?:last|past) )?{_N}(?: straight| consecutive| successive)? months\b", re.I)
HIGH_LOW = re.compile(rf"\b{_N}[- ]month (?:high|low)s?\b|"
                      rf"\b(?:highest|lowest|best|worst)(?: month| level| value)?(?: (?:in|for) (?:the (?:last|past) )?"
                      rf"{_N} months\b| since\b| on record\b| ever\b| in (?:six months|half a year)\b)|"
                      r"\brecord (?:high|low)\b|\ball[- ]time (?:high|low)\b", re.I)
TREND = re.compile(f"{MOMENTUM.pattern}|{HIGH_LOW.pattern}", re.I)
SIX_N = re.compile(rf"\b({_N})[- ]month (?:high|low)s?\b", re.I)
COUNT = re.compile(rf"\b({_N})(?:[- ](?:straight|consecutive|successive))?[- ]months?\b", re.I)
IMPROVING = re.compile(r"\bimprov|\bstrengthen|\bgain(?:ing|ed)\b|\bgetting better\b", re.I)
WORSENING = re.compile(r"\bworsen|\bdeteriorat|\bweaken|\bgetting worse\b|\bgot worse\b", re.I)
# the way the value itself went (a lower-is-better number falling is improving)
RISING = re.compile(r"\bris(?:e|es|en|ing)\b|\brose\b|\bclimb|\bincreas|\bgr[eo]w|\bgrowing\b", re.I)
FALLING = re.compile(r"\bfall(?:s|en|ing)?\b|\bfell\b|\bdrop|\bdeclin|\bdecreas|\bslid|\bslip|\bshr[iau]nk", re.I)
HIGH_WORD = re.compile(r"\bhigh(?:est)?\b|\bpeak\b", re.I)
LOW_WORD = re.compile(r"\blow(?:est)?\b", re.I)
BEST_WORD = re.compile(r"\bbest\b", re.I)
WORST_WORD = re.compile(r"\bworst\b", re.I)
MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|December|"
          "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec")
SINCE = re.compile(rf"\bsince ((?:{MONTHS})\b(?: \d{{4}})?)", re.I)
EVERY_SINCE = re.compile(rf"\bevery month since ((?:{MONTHS})\b(?: \d{{4}})?)", re.I)
SENTENCE = re.compile(r"(?<=[.!?;])\s+")


def _count(word: str) -> int:
    return int(word) if word.isdigit() else _NUM_WORDS[word.lower()]


def _kpi_facts(inp: dict) -> dict[str, list[dict]]:
    """KPI name (lower case) -> [{dept, name, momentum: (dir, months) | None, high, low, since, six_n}].
    high / low: the input marks this month as a high / low (six_months or high_low_since); since: its
    'since <month>' text; six_n: the N of six_months' "N-month high / low"."""
    facts: dict[str, list[dict]] = {}
    for d in inp.get("departments") or []:
        for k in d.get("kpis") or []:
            m = re.match(r"(rising|falling) for (\d+) months", k.get("rising_or_falling") or "")
            rs = re.search(r"every month since (.+)\)", k.get("rising_or_falling") or "")
            six, rec, bw = k.get("six_months") or "", (k.get("high_low_since") or "").lower(), k.get("better_when")
            ever = (k.get("high_low_all_months") or "").lower()
            high = six.endswith("high") or "highest" in rec or ("best month" in rec and bw == "higher") or ever.startswith("highest")
            low = six.endswith("low") or "lowest" in rec or ("best month" in rec and bw == "lower") or ever.startswith("lowest")
            sm = re.search(r"since (.+)$", k.get("high_low_since") or "")
            sn = re.match(r"(\d+)-month", six)
            facts.setdefault(k["kpi"].lower(), []).append({
                "dept": d.get("department"), "name": k["kpi"], "better_when": bw,
                "momentum": (("improving" if (m.group(1) == "rising") == (bw == "higher") else "worsening"),
                             int(m.group(2)), "up" if m.group(1) == "rising" else "down") if m else None,
                "high": high, "low": low, "since": sm.group(1) if sm else None,
                "six_n": int(sn.group(1)) if sn else None, "run_since": rs.group(1) if rs else None,
                "values": {t for v in (k.get("value"), k.get("out_of_every_100")) if v for t in _value_tokens(str(v))},
                "small": bool(k.get("too_small_for_went_well"))})
    return facts


VALUE_TOKEN = re.compile(r"₹?\d+(?:,\d+)*(?:\.\d+)?(?: ?(?:L|Cr|lakh|crore)\b)?%?")


def _value_tokens(text: str) -> set[str]:
    """The values written in a text ('1,132', '₹84.7 L', '44%'), leaving out years and month counts."""
    out = set()
    for m in VALUE_TOKEN.finditer(text):
        t = m.group().replace("lakh", "L").replace("crore", "Cr")
        if re.fullmatch(r"20\d\d", t) or re.match(r"\s*months?\b", text[m.end():m.end() + 8]):
            continue
        out |= {t, t.rstrip("%")}
    return out


def _high_low_problem(seg: str, f: dict) -> str | None:
    name, bw = f["name"], f["better_when"]
    if not (f["high"] or f["low"]):
        return f"no high, low or record is marked in the input for {name}"
    want_high = bool(HIGH_WORD.search(seg)) or (bool(BEST_WORD.search(seg)) and bw == "higher") \
        or (bool(WORST_WORD.search(seg)) and bw == "lower")
    want_low = bool(LOW_WORD.search(seg)) or (bool(BEST_WORD.search(seg)) and bw == "lower") \
        or (bool(WORST_WORD.search(seg)) and bw == "higher")
    if (BEST_WORD.search(seg) or WORST_WORD.search(seg)) and bw == "neither":
        return f"{name} is not judged: no best / worst month"
    if want_high and not want_low and not f["high"]:
        return f"{name} is marked as a low in the input, not a high"
    if want_low and not want_high and not f["low"]:
        return f"{name} is marked as a high in the input, not a low"
    for m in SIX_N.finditer(seg):
        if f["six_n"] is None or _count(m.group(1)) != f["six_n"]:
            got = f"a {f['six_n']}-month high / low" if f["six_n"] else "no N-month high / low"
            return f"{name} has {got} in the input, not {m.group(0)}"
    sm = SINCE.search(EVERY_SINCE.sub(" ", seg))        # "every month since July" is the run's, not the record's
    if sm and f["since"] and sm.group(1).split()[0][:3].lower() != f["since"].split()[0][:3].lower():
        return f"{name}'s record is since {f['since']}, not since {sm.group(1)}"
    return None


def _claim_problem(seg: str, f: dict) -> str | None:
    """Why this KPI's text segment (which has a trend word) doesn't match the KPI's input, or None."""
    if HIGH_LOW.search(seg):
        p = _high_low_problem(seg, f)
        if p:
            return p
    if not MOMENTUM.search(seg):
        return None
    name, mom = f["name"], f["momentum"]
    if mom is None:
        return f"{name} has no rising_or_falling in the input"
    up, down = bool(IMPROVING.search(seg)), bool(WORSENING.search(seg))
    if (up and not down and mom[0] != "improving") or (down and not up and mom[0] != "worsening"):
        return (f"{name} is getting {'better' if mom[0] == 'improving' else 'worse'} for {mom[1]} months in the input, "
                f"not {'better' if up else 'worse'}")
    rise, fall = bool(RISING.search(seg)), bool(FALLING.search(seg))
    if (rise and not fall and mom[2] != "up") or (fall and not rise and mom[2] != "down"):
        return (f"{name} is {'rising' if mom[2] == 'up' else 'falling'} for {mom[1]} months in the input, "
                f"not {'rising' if rise else 'falling'}")
    es = EVERY_SINCE.search(seg)
    if es and f.get("run_since") and es.group(1).split()[0][:3].lower() != f["run_since"].split()[0][:3].lower():
        return f"{name} has moved the same way every month since {f['run_since']} in the input, not since {es.group(1)}"
    counted = HIGH_LOW.sub(" ", seg)            # "a 6-month high" is not the run's month count
    wrong = [c for c in (_count(m.group(1)) for m in COUNT.finditer(counted)) if c != mom[1]]
    if wrong:
        return f"{name} is {mom[1]} months in the input, not {wrong[0]} months"
    return None


def _name_pattern(name: str) -> str:
    """The KPI name as written, also as singular / plural ('Leads' matches 'lead')."""
    if name[-1:].lower() == "s" and name[-2:-1].isalpha():
        return re.escape(name[:-1]) + "s?"
    return re.escape(name) + ("s?" if name[-1:].isalpha() else "")


def _names_regex(facts: dict[str, list[dict]], first_dept: str | None) -> tuple[re.Pattern, list[str]]:
    """One regex over all KPI names, longest first; in a department's section its own KPIs come first."""
    keys = sorted(facts, key=lambda n: (not any(f["dept"] == first_dept for f in facts[n]), -len(n)))

    def pattern(name: str) -> str:
        # "Leads (messages)" is also written "leads": the name without its bracket, unless that is a KPI too
        base = re.sub(r"\s*\([^)]*\)$", "", name)
        if base != name and len(base) >= 4 and base.lower() not in facts:
            return f"{_name_pattern(name)}|{_name_pattern(base)}"
        return _name_pattern(name)
    rx = re.compile("|".join(f"(?<!\\w)(?P<k{i}>{pattern(facts[k][0]['name'])})(?!\\w)"
                             for i, k in enumerate(keys)), re.I)
    return rx, keys


def banned_words(fb: dict, inp: dict | None = None) -> list[str]:
    """Sentences that talk about targets (target, goal, on / off track, missed), use words managers
    would have to decode or that point at an average (average – "on average" is fine –, usual level,
    3-month, baseline, KPI, measure, ratio, momentum, settled, Stw, conv, db), have a semicolon or more
    than MAX_WORDS words, or compare in the this-month-only version. A number's own name ("Average order
    value") is fine."""
    names = sorted({k["kpi"] for d in (inp or {}).get("departments") or [] for k in d.get("kpis") or []},
                   key=len, reverse=True)
    own = re.compile("|".join(re.escape(n) for n in names), re.I) if names else None
    bad = []
    for path, text in _texts(fb):
        if ";" in text:
            bad.append(f"{text.strip()!r} (has a semicolon: write two sentences) in {path}")
        for sentence in SENTENCE.split(text):
            words = len(sentence.split(" · ", 1)[-1].split())      # the "Department · " label isn't counted
            if words > MAX_WORDS:
                bad.append(f"{sentence.strip()!r} ({words} words: keep sentences to about 20) in {path}")
                continue
            if path.startswith(f"{ONLY_KEY}.") and COMPARING.search(sentence):
                m = COMPARING.search(sentence)
                bad.append(f"{sentence.strip()!r} (says {m.group(0)!r}: the this-month-only version never compares) in {path}")
                continue
            m = BANNED.search(sentence)
            if m:
                bad.append(f"{sentence.strip()!r} (says {m.group(0)!r}; there are no targets) in {path}")
                continue
            m = JARGON.search(own.sub(" ", sentence) if own else sentence)
            if m:
                bad.append(f"{sentence.strip()!r} (says {m.group(0)!r}: use plain words) in {path}")
    return bad


GENERIC_ACTION = re.compile(r"\bwhat (?:has )?changed\b", re.I)
CARD_LEAD = re.compile(r"^(?:that'?s the|that is the|it has|this is the)\s+", re.I)


def _cores(context: str) -> list[str]:
    """'That's the highest in 7 months. It has improved every month since June.' -> ['highest in 7 months',
    'improved every month since june']: what a sentence must contain, word for word, to claim it."""
    return [CARD_LEAD.sub("", s.strip().rstrip(".")).lower() for s in SENTENCE.split(context or "") if s.strip()]


def card_problems(fb: dict, inp: dict) -> list[str]:
    """The card's words, not the AI's: a high, low or run is written exactly as some number's card_context
    says it ("highest in 7 months", "improved every month since June"); the this-month-only version has
    none; a money share is "N out of every ₹100"; no general "ask ... what changed" action. The phrase
    check applies to a one-month input (it has card_context)."""
    kpis = [k for d in inp.get("departments") or [] for k in d.get("kpis") or []]
    cores = [c for k in kpis for c in _cores(k.get("card_context"))]
    has_context = any("card_context" in k for k in kpis) or any("plain_sentence" in k for k in kpis)
    money = {k["out_of_every_100"] for k in kpis if "₹" in (k.get("write_share_as") or "")}
    plain = {k["out_of_every_100"] for k in kpis if k.get("write_share_as") and "₹" not in k["write_share_as"]}
    bad = []
    for path, text in _texts(fb):
        if GENERIC_ACTION.search(text):
            bad.append(f"{text.strip()!r} (a general 'what changed': give a specific action or none) in {path}")
        for n in money - plain:
            if re.search(rf"(?<![\d.₹]){re.escape(n)} out of every 100\b", text):
                bad.append(f"{text.strip()!r} (a money share: write '{n} out of every ₹100') in {path}")
        for sentence in SENTENCE.split(text):
            if not TREND.search(sentence):
                continue
            if path.startswith(f"{ONLY_KEY}."):
                bad.append(f"{sentence.strip()!r} (no highs, lows or runs in the this-month-only version) in {path}")
            elif has_context and not any(c in sentence.lower() for c in cores):
                bad.append(f"{sentence.strip()!r} (write highs, lows and runs exactly as the card_context says "
                           f"them) in {path}")
    return bad


def check_wording(fb: dict, inp: dict) -> list[str]:
    """Sentences that talk about targets, or use trend words (momentum, in a row, streak, for N months,
    N-month high/low, best month since ...) about a KPI whose input doesn't say so, or with the wrong
    direction, month count or month.

    Each trend word belongs to the KPI named before it in the sentence; when that doesn't fit, the last
    trend phrase before the next KPI name may belong to that next KPI ("a 6-month high ad spend"). A trend word before the first KPI
    name passes if some KPI of the section's department (or of a department named there) fits it. A name used in several departments matches if any of them fits (the
    department of a section is preferred)."""
    bad = banned_words(fb, inp) + card_problems(fb, inp)
    facts = _kpi_facts(inp)
    if not facts:
        return bad
    regexes: dict[str | None, tuple[re.Pattern, list[str]]] = {}
    depts = [d.get("department") for d in inp.get("departments") or []]
    dept_rx = re.compile("|".join(rf"(?<!\w){re.escape(d)}(?!\w)|(?<!\w){re.escape(re.sub(r'\s*\([^)]*\)$', '', d))}(?!\w)"
                                  for d in sorted(filter(None, depts), key=len, reverse=True)), re.I) if any(depts) else None
    for path, text in _texts(fb):
        sec_dept = next((d for d in depts if d and path.startswith(f"sections.{d}.")), None)
        if sec_dept not in regexes:
            regexes[sec_dept] = _names_regex(facts, sec_dept)
        names, keys = regexes[sec_dept]

        def _fits(seg: str, key: str, sec_dept=sec_dept) -> str | None:
            """None if one of the KPIs with this name fits every claim in seg, else the first problem."""
            cands = [f for f in facts[key] if f["dept"] == sec_dept] or facts[key]
            problems = [_claim_problem(seg, f) for f in cands]
            return problems[0] if all(problems) else None
        by_value: list[dict] = []           # the KPIs whose value the item last wrote ("1,132 people visited")
        for original in SENTENCE.split(text):
            written = _value_tokens(original)
            if written:
                by_value = [f for fs in facts.values() for f in fs if f["values"] & written]
            if not TREND.search(original):
                continue
            # department names are not KPI names: "Store Sales" must not read as "Store sales (₹)"
            # (blanked where it is longer than any KPI name there, or as long and written exactly as the
            # department's name: "Amazon orders" and "store sales" stay KPIs)
            def blank(m: re.Match) -> str:
                k = names.match(original, m.start())
                exact = k is not None and k.end() == m.end() and m.group(0) in depts
                return " " * len(m.group(0)) if not k or k.end() < m.end() or exact else m.group(0)
            sentence = dept_rx.sub(blank, original) if dept_rx else original
            hits = list(names.finditer(sentence))
            # Text before the first KPI name ("Customer Support answered 10,765 chats (highest on record)")
            # is about a KPI not named as such: it passes if a KPI of that department supports the claim.
            pre = sentence[:hits[0].start()] if hits else sentence
            if TREND.search(pre):
                head = original[:len(pre)]
                dept = sec_dept or next((d for d in depts if d and d.lower() in head.lower()), None)
                cands = [f for fs in facts.values() for f in fs if dept is None or f["dept"] == dept]
                # a value written in the item ("1,132 people visited ... That's the lowest in 6 months")
                # says which number the claim is about
                cands = [f for f in by_value if f in cands] or cands
                problems = [_claim_problem(pre, f) for f in cands] or ["no KPI to match"]
                if all(problems) and by_value and cands[0] in by_value:
                    bad.append(f"{original.strip()!r} ({problems[0]}) in {path}")
                elif all(problems):
                    bad.append(f"{original.strip()!r} (a trend word before any KPI is named, and no KPI"
                               f"{' of ' + dept if dept else ''} in the input fits it) in {path}")
            for n, h in enumerate(hits):
                start = h.start()
                end = hits[n + 1].start() if n + 1 < len(hits) else len(sentence)
                seg = sentence[start:end]
                if not TREND.search(seg):
                    continue
                problems = _fits(seg, keys[int(h.lastgroup[1:])])
                if problems and n + 1 < len(hits):
                    # "... alongside a 6-month high ad spend": the last trend phrase may describe the KPI
                    # named right after it
                    cut = list(TREND.finditer(seg))[-1].start()
                    head, tail = seg[:cut], seg[cut:]
                    if (not TREND.search(head) or not _fits(head, keys[int(h.lastgroup[1:])])) \
                            and not _fits(tail, keys[int(hits[n + 1].lastgroup[1:])]):
                        problems = None
                if problems:
                    bad.append(f"{original.strip()!r} ({problems}) in {path}")
    return bad


class WordingError(FeedbackError):
    """Target talk, or a trend claim the input doesn't support: one retry, then rules."""


class ShapeError(FeedbackError):
    """The answer can't be used as JSON in our shape: worth one retry with the reason."""


class NumberError(FeedbackError):
    """The answer uses a number that is not in the input: rejected, no retry."""


TOP_KEYS = ("in_30_seconds", *AI_LISTS, "sections", ONLY_KEY)


def _strs(x: Any) -> bool:
    return isinstance(x, list) and all(isinstance(s, str) for s in x)


def parse(raw: str) -> dict:
    text = (raw or "").strip()
    if text.startswith("```"):                               # tolerate a fenced block
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        fb = json.loads(text)
    except json.JSONDecodeError as e:
        raise ShapeError(f"answer is not valid JSON ({e.msg} at {e.pos})") from None
    if not isinstance(fb, dict):
        raise ShapeError("answer is not a JSON object")
    return fb


def _check_list(x: Any, where: str, work: bool) -> None:
    if not isinstance(x, list):
        raise ShapeError(f"{where} must be a list")
    for i, it in enumerate(x):
        if work:
            if not (isinstance(it, dict) and isinstance(it.get("text"), str) and isinstance(it.get("action"), str)):
                raise ShapeError(f"{where}[{i}] must be {{text, action}} (strings)")
        elif not isinstance(it, str):
            raise ShapeError(f"{where}[{i}] must be a string")


def validate(raw: str, dept_names: list[str], inp: dict, rules: dict | None = None) -> tuple[dict, list[str]]:
    """Parse and check an AI answer -> (feedback, gaps filled in).

    Tolerant of shape: a missing list or department section is taken from the rule-based feedback
    (rules). Strict on types (a string where a list belongs, a needs_work item without text / action)
    -> ShapeError, and on numbers: any number not in the input -> NumberError.
    """
    fb = parse(raw)
    fixes: list[str] = []
    for k in [k for k in fb if k not in TOP_KEYS]:
        fixes.append(f"ignored unknown key {k!r}")
        del fb[k]
    # --- types of what is there ---
    for key in ("in_30_seconds", *AI_LISTS):
        if key in fb:
            _check_list(fb[key], key, key == "needs_work")
    for i, it in enumerate(fb.get("needs_work") or []):
        it_keys = set(it) - {"text", "action"}
        if it_keys:
            raise ShapeError(f"needs_work[{i}] has unknown keys {sorted(it_keys)}")
    sec = fb.get("sections")
    if sec is not None and not isinstance(sec, dict):
        raise ShapeError("sections must be an object keyed by department name")
    for name, s in (sec or {}).items():
        if name not in dept_names:
            continue
        if not isinstance(s, dict):
            raise ShapeError(f"sections[{name!r}] must be an object")
        for key in AI_LISTS:
            if key in s:
                _check_list(s[key], f"sections[{name!r}].{key}", key == "needs_work")
    only = fb.get(ONLY_KEY)
    if only is not None:
        if not isinstance(only, dict):
            raise ShapeError(f"{ONLY_KEY} must be an object with in_30_seconds and sections")
        if "in_30_seconds" in only:
            _check_list(only["in_30_seconds"], f"{ONLY_KEY}.in_30_seconds", False)
        osec = only.get("sections")
        if osec is not None and not isinstance(osec, dict):
            raise ShapeError(f"{ONLY_KEY}.sections must be an object keyed by department name")
        for name, s_ in (osec or {}).items():
            if name in dept_names:
                if not isinstance(s_, dict):
                    raise ShapeError(f"{ONLY_KEY}.sections[{name!r}] must be an object")
                if "this_month" in s_:
                    _check_list(s_["this_month"], f"{ONLY_KEY}.sections[{name!r}].this_month", False)
    if not any(fb.get(k) for k in TOP_KEYS):
        raise ShapeError("the answer has none of in_30_seconds, went_well, needs_work, sections, this_month_only")
    # --- numbers: only what the AI wrote is checked, before any gap is filled from the rules ---
    bad = check_numbers(fb, inp)
    if bad:
        raise NumberError(f"{len(bad)} number(s) not in the input: " + "; ".join(bad[:5]))
    bad = check_wording(fb, inp)
    if bad:
        raise WordingError(f"{len(bad)} sentence(s) with target talk, an average or a trend the input doesn't "
                           "support: " + "; ".join(bad[:5]))
    # --- fill the gaps from the rules ---
    rules = rules or {}
    rsec = rules.get("sections") or {}
    for key in ("in_30_seconds", *AI_LISTS):
        if key not in fb or (key == "in_30_seconds" and not fb[key]):
            fb[key] = [dict(x) if isinstance(x, dict) else x for x in rules.get(key) or []]
            fixes.append(f"{key} missing: rule-based {key} used")
    sec = fb.get("sections") or {}
    if "sections" not in fb:
        fixes.append("sections missing: rule-based sections used")
    for name in [n for n in sec if n not in dept_names]:
        fixes.append(f"sections[{name!r}] is not a department: ignored")
    out = {}
    for name in dept_names:
        rs = rsec.get(name) or {}
        s = sec.get(name)
        if s is None:
            out[name] = {k: list(rs.get(k, [])) for k in AI_LISTS}
            if "sections" in fb:
                fixes.append(f"sections[{name!r}] missing: rule-based section used")
            continue
        for k in [k for k in s if k not in AI_LISTS]:
            fixes.append(f"sections[{name!r}]: ignored unknown key {k!r}")
        new = {}
        for key in AI_LISTS:
            if key in s:
                new[key] = s[key]
            else:
                new[key] = list(rs.get(key, []))
                fixes.append(f"sections[{name!r}].{key} missing: rule-based {key} used")
        out[name] = new
    fb["sections"] = out
    fb[ONLY_KEY] = _fill_only(fb.get(ONLY_KEY), rules.get(ONLY_KEY) or {}, dept_names, fixes)
    fixes += order_by_importance(fb[ONLY_KEY], inp)
    fixes += drop_not_judged(fb, inp)
    fixes += regroup(fb, rules)
    fixes += add_missing(fb, rules, inp)
    fixes += order_by_rank(fb, inp)
    return {k: fb[k] for k in TOP_KEYS}, fixes


def order_by_importance(only: dict, inp: dict) -> list[str]:
    """The this-month-only summary in order of importance (stores first, Amazon last): each item goes
    with the most important department whose values it writes; items with none keep their place at the end."""
    depts = [(d.get("importance") or 99,
              [k["this_month_sentence"].lower() for k in d.get("kpis") or [] if k.get("this_month_sentence")],
              {t for k in d.get("kpis") or [] if k.get("value") for t in _value_tokens(str(k["value"])) if len(t) >= 3})
             for d in inp.get("departments") or []]
    items = only.get("in_30_seconds") or []

    def rank(text: str) -> int:
        low = text.lower()
        by_sentence = [imp for imp, sents, _ in depts if any(x in low for x in sents)]
        if by_sentence:                           # the number's own this-month sentence
            return min(by_sentence)
        written = {t for t in _value_tokens(text) if len(t) >= 3}
        return min((imp for imp, _, vals in depts if vals & written), default=100)
    ordered = sorted(items, key=rank)                 # stable: equal ranks keep the AI's order
    if ordered != items:
        only["in_30_seconds"] = ordered
        return [f"{ONLY_KEY}.in_30_seconds put in order of importance"]
    return []


def _fill_only(only: dict | None, rules_only: dict, dept_names: list[str], fixes: list[str]) -> dict:
    """The this-month-only version, its gaps filled from the rule-based one."""
    rsec = rules_only.get("sections") or {}
    facts = {k: rules_only[k] for k in ("data_to_fix", "housekeeping") if k in rules_only}   # always the rules'
    if only is None:
        fixes.append(f"{ONLY_KEY} missing: rule-based version used")
        return {"in_30_seconds": list(rules_only.get("in_30_seconds") or []), **facts,
                "sections": {n: dict(rsec.get(n) or {"this_month": []}) for n in dept_names}}
    out = {"in_30_seconds": only.get("in_30_seconds") or [], **facts, "sections": {}}
    if not out["in_30_seconds"]:
        out["in_30_seconds"] = list(rules_only.get("in_30_seconds") or [])
        fixes.append(f"{ONLY_KEY}.in_30_seconds missing: rule-based one used")
    sec = only.get("sections") or {}
    for name in dept_names:
        rs = rsec.get(name) or {"this_month": []}
        s_ = sec.get(name)
        if not isinstance(s_, dict) or "this_month" not in s_:
            out["sections"][name] = dict(rs)
            fixes.append(f"{ONLY_KEY}.sections[{name!r}] missing: rule-based section used")
        else:
            out["sections"][name] = {"this_month": s_["this_month"],
                                     **{k: rs[k] for k in ("data_to_fix", "housekeeping", "notes") if k in rs}}
    return out


def add_missing(fb: dict, rules: dict, inp: dict) -> list[str]:
    """No item limits: every number the rules put in went_well / needs_work that the AI's list doesn't
    mention (by name, or by its value as written) is added as the rule-based line. One note per list."""
    facts = _kpi_facts(inp)
    notes = []

    def text_of(x) -> str:
        return x["text"] if isinstance(x, dict) else x

    mentions = rules.get("_mentions") or {}
    named_value = {}                       # rule-based line -> (name in a sentence, [value as written, ...])
    for key in AI_LISTS:
        for item, nv in zip(rules.get(key) or [], mentions.get(key) or []):
            named_value[text_of(item).split(" · ", 1)[-1]] = nv

    def fill(have: list, wanted: list, where: str) -> None:
        blob = " ".join(text_of(x) for x in have)
        added = 0
        for item in wanted:
            line = text_of(item).split(" · ", 1)[-1]
            head = SENTENCE.split(line)[0]
            if line in blob or (len(head) >= 20 and head in blob):   # already there (its first sentence word for word)
                continue
            name, forms = named_value.get(line, (None, []))
            if name is None:                 # no record of it: by its first number
                first = numbers(line)
                forms = [first[0][2]] if first else []
            variants = []
            if name:
                variants.append(_name_pattern(name))
                base = re.sub(r"\s*\([^)]*\)$", "", name)
                if base != name and len(base) >= 4 and base.lower() not in facts:
                    variants.append(_name_pattern(base))
            named = variants and re.search("|".join(f"(?<!\\w)(?:{v})(?!\\w)" for v in variants), blob, re.I)
            if named or any(len(v) >= 3 and v in blob for v in forms):
                continue
            have.append(dict(item) if isinstance(item, dict) else item)
            added += 1
        if added:
            notes.append(f"{where}: {added} number(s) not mentioned by the AI, rule-based line(s) added")
    for key in AI_LISTS:
        fill(fb[key], rules.get(key) or [], key)
    for name, s in fb["sections"].items():
        rs = (rules.get("sections") or {}).get(name) or {}
        for key in AI_LISTS:
            fill(s[key], rs.get(key) or [], f"sections[{name!r}].{key}")
    return notes


def order_by_rank(fb: dict, inp: dict) -> list[str]:
    """went_well / needs_work (the company's and each department's) in the rules' order of importance:
    cause groups ("Because of that ...") first, then department importance, headline numbers first, the
    order of the numbers in the input (kpis.yaml). An item is about the number whose plain sentence, name or
    value (as written) it has first; items about none keep their place at the end."""
    nums = []                              # (dept, importance, not headline, index, name, sentence head, values)
    for d in inp.get("departments") or []:
        for i, k in enumerate(d.get("kpis") or []):
            head = SENTENCE.split(k.get("plain_sentence") or "")[0].lower()
            nums.append((d.get("department"), d.get("importance") or 99, not k.get("headline"), i,
                         re.compile(rf"(?<!\w){_name_pattern(k['kpi'])}(?!\w)", re.I) if k.get("kpi") else None,
                         head if len(head) >= 20 else "",
                         {t for t in _value_tokens(str(k.get("value") or "")) if len(t) >= 3}))

    def rank(x, dept: str | None) -> tuple:
        text = (x["text"] if isinstance(x, dict) else x).split(" · ", 1)
        if len(text) == 2 and dept is None:
            dept, text = text[0], text[1]
        else:
            text = text[-1]
        low = text.lower()
        cands = [n for n in nums if dept is None or n[0] == dept] or nums
        hit = next((n for n in cands if n[5] and n[5] in low), None) \
            or min((n for n in cands if n[4] and n[4].search(text)), key=lambda n: n[4].search(text).start(), default=None) \
            or next((n for n in cands if n[6] & _value_tokens(text)), None)
        cause = "because of that" in low
        return (not cause, *(hit[1:4] if hit else (100, True, 0)))

    notes = []

    def order(holder: dict, key: str, dept: str | None, where: str) -> None:
        lst = holder.get(key) or []
        new = sorted(lst, key=lambda x: rank(x, dept))
        if new != lst:
            holder[key] = new
            notes.append(f"{where} put in order of importance")
    for key in AI_LISTS:
        order(fb, key, None, key)
    for name, s in (fb.get("sections") or {}).items():
        for key in AI_LISTS:
            order(s, key, name, f"sections[{name!r}].{key}")
    return notes


def regroup(fb: dict, rules: dict) -> list[str]:
    """Follow-on groups (kpis.yaml follow_on) are one item: where the AI wrote the root cause and the
    numbers that fell with it as separate items (found by their values as written), they are replaced by
    the rule-based group item, at the place of the first. An AI item that already groups them ("Because of
    that ...") is kept and the separate ones are dropped."""
    notes = []

    def text_of(x) -> str:
        return x["text"] if isinstance(x, dict) else x
    for g in (rules.get("_mentions") or {}).get("groups") or []:
        forms = [f for _, fs in [g["cause"], *g["effects"]] for f in fs if len(f) >= 3]
        item = {"text": g["text"], "action": g["action"]} if g["list"] == "needs_work" else g["text"]
        top = {"text": f"{g['dept']} · {g['text']}", "action": g["action"]} if g["list"] == "needs_work" \
            else f"{g['dept']} · {g['text']}"
        targets = [(fb, g["list"], top, g["list"])]
        if g["dept"] in fb.get("sections", {}):
            targets.append((fb["sections"][g["dept"]], g["list"], item, f"sections[{g['dept']!r}].{g['list']}"))
        for holder, key, new, where in targets:
            lst = holder.get(key) or []
            hits = [i for i, x in enumerate(lst) if any(f in text_of(x) for f in forms)]
            # only a cause group may be written as "Because of that ..."; a together group is the rules' text
            grouped = [i for i in hits if "because of that" in text_of(lst[i]).lower()] \
                if g.get("type", "cause") == "cause" else []
            if len(hits) == 1 and (grouped or text_of(lst[hits[0]]).split(" · ", 1)[-1] == g["text"]):
                continue
            keep = grouped[0] if len(grouped) == 1 else None
            out, placed = [], False
            for i, x in enumerate(lst):
                if i not in hits or i == keep:
                    out.append(x)
                elif not placed and keep is None:
                    out.append(dict(new) if isinstance(new, dict) else new)
                    placed = True
            if not hits:
                out.insert(0, dict(new) if isinstance(new, dict) else new)
            holder[key] = out
            notes.append(f"{where}: {g['cause'][0]} and the numbers that moved with it put together as one item")
    return notes


def drop_not_judged(fb: dict, inp: dict) -> list[str]:
    """Remove went_well / needs_work items about a number that is not judged (better_when "neither",
    e.g. Ad spend: More / Less / Same only). The item is about the first number it names, department
    names left aside. Returns one note per dropped item."""
    facts = _kpi_facts(inp)
    if not facts:
        return []
    depts = sorted({d.get("department") for d in inp.get("departments") or [] if d.get("department")},
                   key=len, reverse=True)
    dept_rx = re.compile("|".join(rf"(?<!\w){re.escape(d)}(?!\w)" for d in depts), re.I) if depts else None
    notes = []

    def keep(item, where: str, sec_dept: str | None) -> bool:
        text = item["text"] if isinstance(item, dict) else item
        names, keys = _names_regex(facts, sec_dept)
        m = names.search(dept_rx.sub(lambda x: " " * len(x.group(0)), text) if dept_rx else text)
        if not m:
            return True
        cands = facts[keys[int(m.lastgroup[1:])]]
        cands = [f for f in cands if f["dept"] == sec_dept] or cands
        if all(f["better_when"] == "neither" for f in cands):
            notes.append(f"{where}: {cands[0]['name']} is not judged (more / less only): item dropped")
            return False
        if ".went_well" in f".{where}" and all(f["small"] for f in cands):
            notes.append(f"{where}: {cands[0]['name']} changed too little to list as a win: item dropped")
            return False
        return True
    for key in AI_LISTS:
        fb[key] = [x for i, x in enumerate(fb[key]) if keep(x, f"{key}[{i}]", None)]
    for name, s in fb["sections"].items():
        for key in AI_LISTS:
            s[key] = [x for i, x in enumerate(s[key]) if keep(x, f"sections[{name!r}].{key}[{i}]", name)]
    return notes


# ---------- entry point ----------
RETRY_NOTE = ("\n\nYour previous answer could not be used: {reason}. Return the complete review again as "
              "one JSON object, in exactly the requested shape, with every key present (lists may be empty).")
WORDING_NOTE = ("\n\nYour previous answer could not be used: {reason}. There are no targets and no averages: "
                "never write \"target\", \"goal\", \"on track\", \"off track\" or \"missed\"; compare with the "
                "comparison month only. Use plain words only: never \"average\" (except in a number's name), "
                "\"usual level\", \"3-month\", \"baseline\", \"momentum\", \"settled\", \"KPI\", \"Stw\", "
                "\"conv\" or \"db\". Use \"in a row\", \"streak\", \"running\" and \"for N months\" only for numbers "
                "whose input has a rising_or_falling value, with exactly that direction and month count, and "
                "\"6-month high / low\" only where the input has that six_months value. Return the complete review "
                "again as one JSON object, in exactly the requested shape, with every key present.")


def save_responses(path: Path | None, provider: str, model: str, attempts: list[dict]) -> Path | None:
    """The raw model answers (no keys, no prompts) for checking what the model returned."""
    if path is None or not attempts:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "provider": provider, "model": model, "attempts": attempts},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return path


FALLBACK_WAITS_S = (30,)          # the fallback model: one wait, then the rules


def build(data: dict, res: dict | None = None, env: dict | None = None,
          callers: dict[str, Callable] | None = None, log_dir: Path | None = None,
          log: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Feedback for the dashboard's default period: AI if configured and valid, else rules.

    log_dir: where to save the raw AI answers as <YYYY-MM>-ai-response.json (None: not saved).
    log: called with one line per busy attempt (HTTP 503 / 429), which is retried after 30, 60, 120 s.
    When the provider is still busy after every retry and GEMINI_FALLBACK_MODEL is set (with
    GEMINI_API_KEY), that Gemini model is tried before the rules. fb["ai_model"] is the model that
    wrote the feedback (or the last one tried, when the rules wrote it).
    """
    env = read_env() if env is None else env
    if res is None:
        res = analyze_period(data, data["default"]["from"], data["default"]["to"], data["default"]["compare"])
    rules = build_feedback(data, res, with_mentions=True)
    mentions = rules.pop("_mentions")
    rules["source"] = "rules"
    provider = (env.get("FEEDBACK_PROVIDER") or "rules").strip().lower()
    if provider == "rules":
        return rules
    if provider not in PROVIDERS:
        rules["fallback_reason"] = f"unknown FEEDBACK_PROVIDER {provider!r} (use {', '.join(PROVIDERS)})"
        return rules
    model = model_for(provider, env)
    rules["ai_provider"], rules["ai_model"] = provider, model or None    # what was tried, for the log
    callers = callers or CALLERS
    names = [d["name"] for d in data["depts"]]
    inp = build_input(data, res)
    schema = json_schema(names)
    month = (data.get("month_keys") or [None] * (res["to"] + 1))[res["to"]] or "unknown"
    out_file = log_dir / f"{month[:7]}-ai-response.json" if log_dir else None
    attempts: list[dict] = []
    retry_reasons: list[str] = []
    busy: list[str] = []
    used = [provider, model]
    checked_rules = {**rules, "_mentions": mentions}

    def run(call: Callable, call_env: dict, waits: tuple[float, ...]) -> tuple[dict, list[str]]:
        prompt = user_prompt(inp)
        for n in (1, 2):
            raw, notes = call_with_busy_retry(call, (SYSTEM, prompt, schema, call_env), log=log, sleep=sleep,
                                              waits=waits)
            busy.extend(notes)
            attempts.append({"attempt": len(attempts) + 1, "model": used[1], "response": raw})
            try:
                return validate(raw, names, inp, checked_rules)
            except (ShapeError, WordingError) as e:
                attempts[-1]["error"] = str(e)
                if n == 2:
                    raise type(e)(f"{e} (still wrong after one retry)") from None
                retry_reasons.append(str(e))
                note = WORDING_NOTE if isinstance(e, WordingError) else RETRY_NOTE
                prompt = user_prompt(inp) + note.format(reason=e)
            except FeedbackError as e:
                attempts[-1]["error"] = str(e)
                raise
        raise AssertionError("unreachable")

    try:
        try:
            fb, fixes = run(callers[provider], env, BUSY_WAITS_S)
        except BusyError as e:
            busy.extend(getattr(e, "busy_notes", []))
            fallback = (env.get("GEMINI_FALLBACK_MODEL") or "").strip()
            if not fallback or not env.get("GEMINI_API_KEY") or (provider == "gemini" and fallback == model):
                raise
            line = f"{provider} ({model}) still busy after every retry: trying the fallback model gemini ({fallback})"
            busy.append(line)
            if log:
                log(line)
            used[:] = ["gemini", fallback]
            rules["ai_fallback_model"] = fallback
            fb, fixes = run(callers["gemini"], {**env, "GEMINI_MODEL": fallback}, FALLBACK_WAITS_S)
    except FeedbackError as e:
        rules["fallback_reason"] = str(e)
        rules["ai_retry_reasons"] = retry_reasons
        rules["ai_busy_retries"] = busy + [x for x in getattr(e, "busy_notes", []) if x not in busy]
        rules["ai_provider"], rules["ai_model"] = used[0], used[1] or None
        return rules
    except requests.RequestException as e:      # timeout, DNS, connection refused...
        rules["fallback_reason"] = f"{used[0]}: {type(e).__name__}: {str(e)[:200]}"
        return rules
    finally:
        saved = save_responses(out_file, provider, model, attempts)
        if saved:
            rules["ai_response_file"] = str(saved)
    provider, model = used
    fb = {"format": rules["format"], "source": f"{provider} ({model})" if model else provider,
          "period": rules["period"], "compared_with": rules.get("compared_with"), **fb,
          "overall_summary": " ".join(fb["in_30_seconds"]),
          "ai_provider": provider, "ai_model": model or None, "ai_attempts": len(attempts), "ai_fixes": fixes,
          "ai_retry_reasons": retry_reasons, "ai_busy_retries": busy,
          "ai_fallback_model": rules.get("ai_fallback_model"),
          "ai_response_file": rules.get("ai_response_file"),
          "data_to_fix": rules["data_to_fix"],       # data facts, not judgement: always from the rules
          "housekeeping": rules["housekeeping"]}
    for name, s in fb["sections"].items():
        rs = rules["sections"][name]
        s["data_to_fix"] = rs["data_to_fix"]
        s["housekeeping"] = rs["housekeeping"]
        if rs.get("notes"):
            s["notes"] = rs["notes"]
    return fb
