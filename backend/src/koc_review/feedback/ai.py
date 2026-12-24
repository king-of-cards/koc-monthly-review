"""AI-written feedback (claude | gemini | ollama) with the rule-based feedback as the fallback.

FEEDBACK_PROVIDER in .env picks the provider (default: rules). Keys, models and URLs are read from
.env only (settings.read_env):
  claude   ANTHROPIC_API_KEY, CLAUDE_MODEL (default claude-opus-5-5; the older name
           ANTHROPIC_MODEL is still read when CLAUDE_MODEL is not set)
  gemini   GEMINI_API_KEY, GEMINI_MODEL (default gemini-3.5-flash-lite)
  ollama   OLLAMA_URL (default http://localhost:11434), OLLAMA_MODEL (required)
model_for() is the one place that picks the model; fb["ai_model"] records the model that was used
(or tried, when the feedback fell back to the rules).
All three are called over HTTPS with requests (the Anthropic Python SDK's compiled parts are blocked
by Windows Application Control on the office PC; plain HTTP works on both the PC and the server).

What the AI sees: build_input() - the computed summary only. Department and KPI names, formatted
values, last month and the change, the usual level (average of the 3 months before) and the gap to
it, the trend word (Better / Steady / Worse, Up / Down), the best and lowest month of the last 6,
"best month since ..." marks, momentum, notes and flags (to confirm, not settled...), the department
summaries and the Store insight lines. No row-level data, no per-person breakdowns or segments: the
staff table goes in only as aggregates ("the top executive converts X%"). Long digit runs (phone
numbers) are blanked out of every text as a last safety net (scrub()).

Structured output: each provider is asked for JSON in our schema (Claude output_config json_schema,
Gemini responseMimeType + responseSchema, Ollama format).

Guard rail (validate()): tolerant of shape, strict on numbers.
  - shape: a missing list -> empty list; a missing summary or department section -> the rule-based
    one. Each filled gap is listed in fb["ai_fixes"] (and logged by the run).
  - unusable JSON (not JSON, wrong types, nothing usable): one retry telling the model exactly what
    was wrong, then the rule-based feedback.
  - numbers: every number the AI wrote must match a number in the input at the precision written
    (₹, %, commas, lakh / crore / k allowed; "83.9 lakh" matches ₹83,94,938; "46%" matches 46.2%).
    An invented or calculated number rejects the AI text at once (no retry).
  - wording (check_wording):
      * "target", "goal", "on track", "off track", "missed" (other than "missed calls") are never
        used: the review has no targets;
      * "momentum", "in a row", "streak", "consecutive", "for N months" only about a KPI whose input
        has a momentum value, with its direction and month count;
      * "6-month high / low", "best month since ...", "highest on record" only about a KPI whose input
        marks it (six_months mark or record), the right way round.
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
from ..analysis.store import store_dept, store_insights
from ..powerbi.fetch import fmt_value
from ..settings import read_env
from .rules import PLAIN_RULES, Ctx, build_feedback

PROVIDERS = ("rules", "claude", "gemini", "ollama")
TIMEOUT_S = 300
# breakdowns whose keys are people's names never leave the machine
PEOPLE = re.compile(r"execut|employee|attended|staff|agent|caller|photograph|person|people|sales ?man|"
                    r"user|member|name of|customer name|phone|mobile", re.I)
PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d -]{8,}\d)(?!\d)")
SECTION_KEYS = ("summary", "went_well", "needs_attention", "recommendations")
PRIORITIES = ("High", "Medium", "Low")


class FeedbackError(Exception):
    """Why AI feedback can't be used (recorded as fb['fallback_reason'])."""


# ---------- the input: computed numbers only ----------
def _f(v: float | None, fmt: str) -> str | None:
    return None if v is None else fmt_value(v, fmt)


def _pct_text(p: float | None) -> str | None:
    return None if p is None else f"{p:+.1f}%"


def momentum_text(m: dict | None) -> str | None:
    """'getting worse for 3 months' / 'getting better for 2 months' (the input's run_of_months)."""
    return f"getting {'better' if m['dir'] == 'improving' else 'worse'} for {m['months']} months" if m else None


def _flags(k: dict, r: dict) -> list[str]:
    out = []
    st = r["state"]
    if st == "to_confirm":
        out.append("being checked against Power BI (not compared yet)")
    if st == "not_settled":
        out.append("too early to judge (this month's figures are still coming in)")
    if st == "no_usual":
        out.append("too new to compare (fewer than 2 of the 3 months before have data)")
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
    return f"{fmt_value(p['value'], k['format'])} ({mf[p['month']]})" if p and p["value"] is not None else None


def build_input(data: dict, res: dict) -> dict:
    """The summary the AI is given for the analysed period (res = analyze_period(...))."""
    a, b = res["from"], res["to"]
    mf = data["months_full"]
    ctx = Ctx(data, res)
    period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
    rng = res.get("compare_range")
    compare = (mf[rng[0]] if rng and rng[0] == rng[1] and 0 <= rng[0] < len(mf)
               else f"{mf[rng[0]]} – {mf[rng[1]]}" if rng and 0 <= rng[0] and rng[1] < len(mf) else None)
    si = store_dept(data)
    store = store_insights(data, res, ctx.base_label) if si is not None else {"facts": {}}
    depts = []
    for di, (d, rd) in enumerate(zip(data["depts"], res["depts"])):
        kpis = []
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("hidden"):
                continue
            six = r.get("six") or None
            item = {
                "kpi": k["name"], "what_it_means": k.get("tip") or None, "block": k.get("block"),
                "better_when": {"higher": "higher", "lower": "lower", "neutral": "neither"}[k["dir"]],
                "value": _f(r["value"], k["format"]),
                "trend": STATE_LABELS[r["state"]] if r["trend"] else None,
                "not_judged_because": None if r["trend"] else STATE_LABELS[r["state"]],
                "average_of_last_3_months": _f(r.get("usual"), k["format"]),
                "vs_3_month_average": _pct_text(r.get("vs_usual")),
                "headline": True if k.get("headline") else None,
                "what_to_do_if_worse": k.get("action") or None,
                "previous": _f(r["base"], k["format"]), "change_vs_previous": _pct_text(r["delta_pct"]),
            }
            if six and a == b:
                item["highest_in_last_6_months"] = _month_value(k, six["high"], mf)
                item["lowest_in_last_6_months"] = _month_value(k, six["low"], mf)
                if six["at_high"]:
                    item["six_months"] = f"{six['months']}-month high"
                elif six["at_low"]:
                    item["six_months"] = f"{six['months']}-month low"
            rec = ctx.record(k)
            if rec:
                item["record"] = rec
            if r.get("momentum"):
                item["run_of_months"] = momentum_text(r["momentum"])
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
        sm = rd["summary"]
        dept = {
            "department": d["name"], "owner_role": d.get("owner") or None,
            "summary": summary_text(sm), "verdict": sm["verdict"],
            "few_kpis_judged": True if sm["few"] else None,
            "trust": trust_text(rd["trust"]),
            "note": d.get("note"), "kpis": kpis, "breakdowns": bds or None,
            "store_insights": (store["facts"] or None) if di == si else None,
        }
        depts.append({x: v for x, v in dept.items() if v is not None})
    osm = res["summary"]
    return scrub({
        "period": period, "compared_with": compare,
        "overall": {"summary": summary_text(osm), "verdict": osm["verdict"], "trust": trust_text(res["trust"])},
        "how_to_read": "There are no targets. Each number is compared with its own history. "
                       "average_of_last_3_months = the average of the 3 months before. trend: Better than usual / Worse "
                       "than usual = clearly above or below that average, the good / bad way; About the same = close "
                       "to it; Went up / Went down for numbers that are neither good nor bad. previous = last month, "
                       "change_vs_previous its change. run_of_months = moved the better or worse way 2+ months running. "
                       "headline = one of the department's main numbers.",
        "notes": [f"{n['dept']}: {n['text']}" for n in data.get("notices") or []] or None,
        "departments": depts,
    })


# ---------- the prompt ----------
SYSTEM = """You write the monthly performance review for King of Cards' department heads and management.
They are not data people. You are given a JSON summary that was already computed from Power BI. Write
the review from it. There are no targets: every number is compared with the average of the 3 months
before, with the previous month, and with its best and lowest month of the last 6.

Plain language (strict):
""" + "\n".join(f"- {r}" for r in PLAIN_RULES) + """

Rules:
- Use only the numbers in the input, written as they appear there (you may round to fewer decimals,
  or write ₹ amounts in lakh / crore). Never calculate a new number: no sums, differences, averages,
  ratios or projections.
- Talk in terms of "lower than the last 3 months (average 1,465)", "better than usual", "best month
  since ...", "up 12.1% from October". Never write "target", "goal", "on track", "off track" or
  "missed" (the number "Missed calls" is fine).
- in_30_seconds: 3 to 5 short sentences on what happened this month and why, most important first
  (e.g. "Fewer people visited the stores (1,132, lowest in 6 months), but more of them bought: 44 of
  every 100."). act_on: exactly 3 things to act on, each naming the department, the number and what to
  do (use what_to_do_if_worse where given), most urgent first.
- top priorities are the numbers marked Worse than usual (biggest gap first); wins are the ones marked
  Better than usual. Numbers marked Went up / Went down are neither good nor bad: describe them, never
  judge them.
- Flag items marked "being checked", "too early to judge" or "too new to compare" as such; never present
  them as firm results. Records to fix are actions on the store records, not trends.
- run_of_months says a number moved the better or worse way for 2+ months running. Mention one getting
  worse even when it is still About the same (a slide to watch).
- Run words are reserved: write "in a row", "streak", "consecutive", "running" or "for N months" ONLY
  about a number whose input has a run_of_months value, with exactly that direction and month count.
  Write "6-month high / low", "lowest in 6 months", "best month since ...", "highest on record" ONLY
  about a number whose input has that "six_months" or "record" value.
- Look for links across departments (e.g. ad leads vs store walk-ins vs conversions) and use the
  store_insights lines; say what they suggest, using the given numbers only.
- No cap on items: list everything that matters. Be concrete and brief; no filler.
- Refer to people only by the role given in owner_role; never name staff.
- Answer with JSON only, in exactly the requested shape. "sections" has one entry per department,
  keyed by the exact department name. action_plan priority is High, Medium or Low."""


def json_schema(dept_names: list[str]) -> dict:
    lst = {"type": "array", "items": {"type": "string"}}
    section = {"type": "object", "properties": {"summary": {"type": "string"}, "went_well": lst,
                                                "needs_attention": lst, "recommendations": lst},
               "required": list(SECTION_KEYS), "additionalProperties": False}
    return {
        "type": "object",
        "properties": {
            "overall_summary": {"type": "string"},
            "in_30_seconds": lst,
            "act_on": lst,
            "top_priorities": lst,
            "cross_department_insights": lst,
            "action_plan": {"type": "array", "items": {
                "type": "object",
                "properties": {"priority": {"type": "string", "enum": list(PRIORITIES)},
                               "department": {"type": "string"}, "action": {"type": "string"},
                               "owner": {"type": "string"}},
                "required": ["priority", "department", "action", "owner"], "additionalProperties": False}},
            "sections": {"type": "object", "properties": {n: section for n in dept_names},
                         "required": list(dept_names), "additionalProperties": False},
        },
        "required": ["overall_summary", "in_30_seconds", "act_on", "top_priorities", "cross_department_insights",
                     "action_plan", "sections"],
        "additionalProperties": False,
    }


def user_prompt(inp: dict) -> str:
    return ("Monthly summary (computed; use only these numbers):\n\n"
            + json.dumps(inp, ensure_ascii=False, indent=1)
            + "\n\nReturn the review as JSON with keys overall_summary (string), in_30_seconds (3-5 strings), "
              "act_on (3 strings), top_priorities (list of "
              "strings), cross_department_insights (list of strings), action_plan (list of {priority, "
              "department, action, owner}) and sections ({department name: {summary, went_well, "
              "needs_attention, recommendations}}).")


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
                notes.append(f"attempt {n + 1}: {str(e)[:120]}; no tries left, using the rule-based feedback")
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
    r"(\s*(?:%|lakhs?\b|lacs?\b|crores?\b|cr\b|L\b|k\b|K\b|thousand\b|million\b|mn\b))?")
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
JARGON = re.compile(r"\busual levels?\b|\bmomentum\b|\b(?:un)?settled\b|\bbaselines?\b|\bstw\b|\bconv\b|"
                    r"\bdb\b|\bKPIs?\b", re.I)
MOMENTUM = re.compile(r"\bmomentum\b|\bin a row\b|\b\d+ months running\b|\bstreaks?\b|\bconsecutive(?:ly)?\b|\bstraight months?\b|"
                      rf"\bfor (?:the (?:last|past) )?{_N}(?: straight| consecutive| successive)? months\b", re.I)
HIGH_LOW = re.compile(rf"\b{_N}[- ]month (?:high|low)s?\b|"
                      rf"\b(?:highest|lowest|best|worst)(?: month| level| value)?(?: (?:in|for) (?:the (?:last|past) )?"
                      rf"{_N} months\b| since\b| on record\b| ever\b| in (?:six months|half a year)\b)|"
                      r"\brecord (?:high|low)\b|\ball[- ]time (?:high|low)\b", re.I)
TREND = re.compile(f"{MOMENTUM.pattern}|{HIGH_LOW.pattern}", re.I)
SIX_N = re.compile(rf"\b({_N})[- ]month (?:high|low)s?\b", re.I)
COUNT = re.compile(rf"\b({_N})(?:[- ](?:straight|consecutive|successive))?[- ]months?\b", re.I)
# the comparison period in the plain wording ("compared with the 3-month average of 9.9%", "lower than the
# last 3 months", "the 3 months before"): never a run of months
COMPARE_SPAN = re.compile(rf"\b(?:{_N})[- ]month average\b|\b(?:last|past|previous) (?:{_N}) months\b|"
                          rf"\b(?:{_N}) months before\b", re.I)
IMPROVING = re.compile(r"\bimprov|\bstrengthen|\bgain(?:ing|ed)\b|\bgetting better\b", re.I)
WORSENING = re.compile(r"\bworsen|\bdeclin|\bdeteriorat|\bslid|\bslip|\bweaken|\bgetting worse\b", re.I)
HIGH_WORD = re.compile(r"\bhigh(?:est)?\b|\bpeak\b", re.I)
LOW_WORD = re.compile(r"\blow(?:est)?\b", re.I)
BEST_WORD = re.compile(r"\bbest\b", re.I)
WORST_WORD = re.compile(r"\bworst\b", re.I)
MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|December|"
          "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec")
SINCE = re.compile(rf"\bsince ((?:{MONTHS})\b(?: \d{{4}})?)", re.I)
SENTENCE = re.compile(r"(?<=[.!?;])\s+")


def _count(word: str) -> int:
    return int(word) if word.isdigit() else _NUM_WORDS[word.lower()]


def _kpi_facts(inp: dict) -> dict[str, list[dict]]:
    """KPI name (lower case) -> [{dept, name, momentum: (dir, months) | None, high, low, since, six_n}].
    high / low: the input marks this month as a high / low (six_months or record); since: the record's
    'since <month>' text; six_n: the N of six_months' "N-month high / low"."""
    facts: dict[str, list[dict]] = {}
    for d in inp.get("departments") or []:
        for k in d.get("kpis") or []:
            m = re.match(r"getting (better|worse) for (\d+) months", k.get("run_of_months") or "")
            six, rec, bw = k.get("six_months") or "", (k.get("record") or "").lower(), k.get("better_when")
            high = six.endswith("high") or "highest" in rec or ("best month" in rec and bw == "higher")
            low = six.endswith("low") or "lowest" in rec or ("best month" in rec and bw == "lower")
            sm = re.search(r"since (.+)$", k.get("record") or "")
            sn = re.match(r"(\d+)-month", six)
            facts.setdefault(k["kpi"].lower(), []).append({
                "dept": d.get("department"), "name": k["kpi"], "better_when": bw,
                "momentum": ({"better": "improving", "worse": "worsening"}[m.group(1)], int(m.group(2))) if m else None,
                "high": high, "low": low, "since": sm.group(1) if sm else None,
                "six_n": int(sn.group(1)) if sn else None})
    return facts


def _high_low_problem(seg: str, f: dict) -> str | None:
    name, bw = f["name"], f["better_when"]
    if not (f["high"] or f["low"]):
        return f"no high, low or record is marked in the input for {name}"
    want_high = bool(HIGH_WORD.search(seg)) or (bool(BEST_WORD.search(seg)) and bw == "higher") \
        or (bool(WORST_WORD.search(seg)) and bw == "lower")
    want_low = bool(LOW_WORD.search(seg)) or (bool(BEST_WORD.search(seg)) and bw == "lower") \
        or (bool(WORST_WORD.search(seg)) and bw == "higher")
    if (BEST_WORD.search(seg) or WORST_WORD.search(seg)) and bw == "neither":
        return f"{name} is neither good nor bad: no best / worst month"
    if want_high and not want_low and not f["high"]:
        return f"{name} is marked as a low in the input, not a high"
    if want_low and not want_high and not f["low"]:
        return f"{name} is marked as a high in the input, not a low"
    for m in SIX_N.finditer(seg):
        if f["six_n"] is None or _count(m.group(1)) != f["six_n"]:
            got = f"a {f['six_n']}-month high / low" if f["six_n"] else "no N-month high / low"
            return f"{name} has {got} in the input, not {m.group(0)}"
    sm = SINCE.search(seg)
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
        return f"{name} has no run_of_months in the input"
    up, down = bool(IMPROVING.search(seg)), bool(WORSENING.search(seg))
    if (up and not down and mom[0] != "improving") or (down and not up and mom[0] != "worsening"):
        return (f"{name} is getting {'better' if mom[0] == 'improving' else 'worse'} for {mom[1]} months in the input, "
                f"not {'better' if up else 'worse'}")
    # "a 6-month high" and "the 3-month average" / "the last 3 months" are not the run's month count
    counted = COMPARE_SPAN.sub(" ", HIGH_LOW.sub(" ", seg))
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


def banned_words(fb: dict) -> list[str]:
    """Sentences that talk about targets (target, goal, on / off track, missed) or use jargon managers
    would have to decode (usual level, momentum, settled, baseline, KPI, Stw, conv, db)."""
    bad = []
    for path, text in _texts(fb):
        for sentence in SENTENCE.split(text):
            m = BANNED.search(sentence)
            if m:
                bad.append(f"{sentence.strip()!r} (says {m.group(0)!r}; there are no targets) in {path}")
                continue
            m = JARGON.search(sentence)
            if m:
                bad.append(f"{sentence.strip()!r} (says {m.group(0)!r}: use plain words) in {path}")
    return bad


def check_wording(fb: dict, inp: dict) -> list[str]:
    """Sentences that talk about targets, or use trend words (momentum, in a row, streak, for N months,
    N-month high/low, best month since ...) about a KPI whose input doesn't say so, or with the wrong
    direction, month count or month.

    Each trend word belongs to the KPI named before it in the sentence; when that doesn't fit, the last
    trend phrase before the next KPI name may belong to that next KPI ("a 6-month high ad spend"). A trend word before the first KPI
    name passes if some KPI of the section's department (or of a department named there) fits it. A name used in several departments matches if any of them fits (the
    department of a section is preferred)."""
    bad = banned_words(fb)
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
        for original in SENTENCE.split(text):
            if not TREND.search(original):
                continue
            # department names are not KPI names: "Store Sales (POS)" must not read as "Store sales (₹)"
            # (blanked only where it is longer than any KPI name there: "Amazon orders" stays a KPI)
            def blank(m: re.Match) -> str:
                k = names.match(original, m.start())
                return " " * len(m.group(0)) if not k or k.end() < m.end() else m.group(0)
            sentence = dept_rx.sub(blank, original) if dept_rx else original
            hits = list(names.finditer(sentence))
            # Text before the first KPI name ("Customer Support answered 10,765 chats (highest on record)")
            # is about a KPI not named as such: it passes if a KPI of that department supports the claim.
            pre = sentence[:hits[0].start()] if hits else sentence
            if TREND.search(pre):
                head = original[:len(pre)]
                dept = sec_dept or next((d for d in depts if d and d.lower() in head.lower()), None)
                cands = [f for fs in facts.values() for f in fs if dept is None or f["dept"] == dept]
                problems = [_claim_problem(pre, f) for f in cands] or ["no KPI to match"]
                if all(problems):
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


LIST_KEYS = ("in_30_seconds", "act_on", "top_priorities", "cross_department_insights")
TOP_KEYS = ("overall_summary", *LIST_KEYS, "action_plan", "sections")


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


def validate(raw: str, dept_names: list[str], inp: dict, rules: dict | None = None) -> tuple[dict, list[str]]:
    """Parse and check an AI answer -> (feedback, gaps filled in).

    Tolerant of shape: a missing list is an empty list; a missing summary or department section is
    taken from the rule-based feedback (rules). Strict on types (a string where a list belongs, a bad
    action_plan item) -> ShapeError, and on numbers: any number not in the input -> NumberError.
    """
    fb = parse(raw)
    fixes: list[str] = []
    for k in [k for k in fb if k not in TOP_KEYS]:
        fixes.append(f"ignored unknown key {k!r}")
        del fb[k]
    # --- types of what is there ---
    if "overall_summary" in fb and not isinstance(fb["overall_summary"], str):
        raise ShapeError("overall_summary must be a string")
    for key in LIST_KEYS:
        if key in fb and not _strs(fb[key]):
            raise ShapeError(f"{key} must be a list of strings")
    if "action_plan" in fb:
        if not isinstance(fb["action_plan"], list):
            raise ShapeError("action_plan must be a list")
        for i, a in enumerate(fb["action_plan"]):
            if not (isinstance(a, dict) and set(a) == {"priority", "department", "action", "owner"}
                    and all(isinstance(a[x], str) for x in a)):
                raise ShapeError(f"action_plan[{i}] must have priority, department, action, owner (strings)")
            if a["priority"] not in PRIORITIES:
                raise ShapeError(f"action_plan[{i}].priority must be High, Medium or Low")
            if a["department"] and a["department"] not in dept_names:
                raise ShapeError(f"action_plan[{i}].department {a['department']!r} is not a department")
    sec = fb.get("sections")
    if sec is not None and not isinstance(sec, dict):
        raise ShapeError("sections must be an object keyed by department name")
    for name, s in (sec or {}).items():
        if name not in dept_names:
            continue
        if not isinstance(s, dict):
            raise ShapeError(f"sections[{name!r}] must be an object")
        if "summary" in s and not isinstance(s["summary"], str):
            raise ShapeError(f"sections[{name!r}].summary must be a string")
        for key in SECTION_KEYS[1:]:
            if key in s and not _strs(s[key]):
                raise ShapeError(f"sections[{name!r}].{key} must be a list of strings")
    if not any(fb.get(k) for k in TOP_KEYS):
        raise ShapeError("the answer has none of overall_summary, top_priorities, cross_department_insights, "
                         "action_plan, sections")
    # --- numbers: only what the AI wrote is checked, before any gap is filled from the rules ---
    bad = check_numbers(fb, inp)
    if bad:
        raise NumberError(f"{len(bad)} number(s) not in the input: " + "; ".join(bad[:5]))
    bad = check_wording(fb, inp)
    if bad:
        raise WordingError(f"{len(bad)} sentence(s) with target talk or a trend the input doesn't support: " + "; ".join(bad[:5]))
    # --- fill the gaps ---
    rules = rules or {}
    rsec = rules.get("sections") or {}
    if not (fb.get("overall_summary") or "").strip():
        fb["overall_summary"] = rules.get("overall_summary", "")
        fixes.append("overall_summary missing: rule-based summary used")
    for key in ("in_30_seconds", "act_on"):           # the top of the page: never left empty
        if not fb.get(key):
            fb[key] = list(rules.get(key) or [])
            fixes.append(f"{key} missing: rule-based {key} used")
    for key in (*LIST_KEYS, "action_plan"):
        if key not in fb:
            fb[key] = []
            fixes.append(f"{key} missing: empty list")
    sec = fb.get("sections") or {}
    if "sections" not in fb:
        fixes.append("sections missing: rule-based sections used")
    for name in [n for n in sec if n not in dept_names]:
        fixes.append(f"sections[{name!r}] is not a department: ignored")
    out = {}
    for name in dept_names:
        rs = {k: v for k, v in (rsec.get(name) or {}).items() if k in SECTION_KEYS}
        s = sec.get(name)
        if s is None:
            out[name] = {"summary": rs.get("summary", ""), **{k: list(rs.get(k, [])) for k in SECTION_KEYS[1:]}}
            if "sections" in fb:
                fixes.append(f"sections[{name!r}] missing: rule-based section used")
            continue
        for k in [k for k in s if k not in SECTION_KEYS]:
            fixes.append(f"sections[{name!r}]: ignored unknown key {k!r}")
        new = {"summary": s.get("summary") or ""}
        if not new["summary"].strip():
            new["summary"] = rs.get("summary", "")
            fixes.append(f"sections[{name!r}].summary missing: rule-based summary used")
        for key in SECTION_KEYS[1:]:
            if key in s:
                new[key] = s[key]
            else:
                new[key] = []
                fixes.append(f"sections[{name!r}].{key} missing: empty list")
        out[name] = new
    fb["sections"] = out
    return {k: fb[k] for k in TOP_KEYS}, fixes


# ---------- entry point ----------
RETRY_NOTE = ("\n\nYour previous answer could not be used: {reason}. Return the complete review again as "
              "one JSON object, in exactly the requested shape, with every key present (lists may be empty).")
WORDING_NOTE = ("\n\nYour previous answer could not be used: {reason}. There are no targets: never write "
                "\"target\", \"goal\", \"on track\", \"off track\" or \"missed\"; compare with the last 3 months, the "
                "previous month and the best / lowest month instead. Use plain words only: never \"usual level\", "
                "\"momentum\", \"settled\", \"baseline\", \"KPI\", \"Stw\", \"conv\" or \"db\". Use \"in a row\", "
                "\"streak\", \"running\" and \"for N months\" only for numbers whose input has a run_of_months value, "
                "with exactly that direction and month count, and \"6-month high / low\" or \"best month since ...\" "
                "only where the input has that six_months or record value. Return the complete review again as one JSON "
                "object, in exactly the requested shape, with every key present.")


def save_responses(path: Path | None, provider: str, model: str, attempts: list[dict]) -> Path | None:
    """The raw model answers (no keys, no prompts) for checking what the model returned."""
    if path is None or not attempts:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "provider": provider, "model": model, "attempts": attempts},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def build(data: dict, res: dict | None = None, env: dict | None = None,
          callers: dict[str, Callable] | None = None, log_dir: Path | None = None,
          log: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Feedback for the dashboard's default period: AI if configured and valid, else rules.

    log_dir: where to save the raw AI answers as <YYYY-MM>-ai-response.json (None: not saved).
    log: called with one line per busy attempt (HTTP 503 / 429), which is retried after 30, 60, 120 s.
    """
    env = read_env() if env is None else env
    if res is None:
        res = analyze_period(data, data["default"]["from"], data["default"]["to"], data["default"]["compare"])
    rules = build_feedback(data, res)
    rules["source"] = "rules"
    provider = (env.get("FEEDBACK_PROVIDER") or "rules").strip().lower()
    if provider == "rules":
        return rules
    if provider not in PROVIDERS:
        rules["fallback_reason"] = f"unknown FEEDBACK_PROVIDER {provider!r} (use {', '.join(PROVIDERS)})"
        return rules
    model = model_for(provider, env)
    rules["ai_provider"], rules["ai_model"] = provider, model or None    # what was tried, for the log
    call = (callers or CALLERS)[provider]
    names = [d["name"] for d in data["depts"]]
    inp = build_input(data, res)
    schema = json_schema(names)
    month = (data.get("month_keys") or [None] * (res["to"] + 1))[res["to"]] or "unknown"
    out_file = log_dir / f"{month[:7]}-ai-response.json" if log_dir else None
    attempts: list[dict] = []
    prompt = user_prompt(inp)
    fb = fixes = None
    retry_reasons: list[str] = []
    busy: list[str] = []
    try:
        for n in (1, 2):
            raw, notes = call_with_busy_retry(call, (SYSTEM, prompt, schema, env), log=log, sleep=sleep)
            busy += notes
            attempts.append({"attempt": n, "response": raw})
            try:
                fb, fixes = validate(raw, names, inp, rules)
                break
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
    except FeedbackError as e:
        rules["fallback_reason"] = str(e)
        rules["ai_retry_reasons"] = retry_reasons
        rules["ai_busy_retries"] = busy + list(getattr(e, "busy_notes", []))
        return rules
    except requests.RequestException as e:      # timeout, DNS, connection refused...
        rules["fallback_reason"] = f"{provider}: {type(e).__name__}: {str(e)[:200]}"
        return rules
    finally:
        saved = save_responses(out_file, provider, model, attempts)
        if saved:
            rules["ai_response_file"] = str(saved)
    fb = {"source": f"{provider} ({model})" if model else provider, "period": rules["period"], **fb,
          "ai_provider": provider, "ai_model": model or None, "ai_attempts": len(attempts), "ai_fixes": fixes,
          "ai_retry_reasons": retry_reasons, "ai_busy_retries": busy,
          "ai_response_file": rules.get("ai_response_file"),
          "wins": rules.get("wins") or [],             # the KPIs marked Better: facts, from the rules
          "housekeeping": rules["housekeeping"]}     # data facts, not judgement: always from the rules
    for name, s in fb["sections"].items():
        s["housekeeping"] = rules["sections"][name]["housekeeping"]
    return fb
