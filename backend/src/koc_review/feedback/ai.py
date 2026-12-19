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
values, targets, statuses, points, changes, streaks, momentum, notes and flags (to confirm, low confidence,
not settled...). No row-level data, and no breakdowns by person (executive / employee / staff...).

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
  - wording (check_wording): "momentum", "in a row", "streak", "consecutive", "for N months" and
    "N-month high/low" only about a KPI whose input says so, with its direction and month count.
    A wrong claim gets one retry naming the sentence, then the rule-based feedback.
An HTTP error, a timeout or a refusal also falls back to the rules; the reason is in
fb["fallback_reason"] and fb["source"] says which provider actually wrote the text. The raw answers
are saved to output/logs/<YYYY-MM>-ai-response.json when the run passes log_dir.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from ..analysis.period import (
    STATE_LABELS, analyze_period, based_on, low_confidence, period_value, score_text,
    state as kpi_state,
)
from ..powerbi.fetch import fmt_value
from ..settings import read_env
from .rules import build_feedback

PROVIDERS = ("rules", "claude", "gemini", "ollama")
TIMEOUT_S = 300
# breakdowns whose keys are people's names never leave the machine
PEOPLE = re.compile(r"execut|employee|attended|staff|agent|caller|photograph|person|people|sales ?man|"
                    r"user|member|name of", re.I)
SECTION_KEYS = ("summary", "went_well", "needs_attention", "recommendations")
PRIORITIES = ("High", "Medium", "Low")


class FeedbackError(Exception):
    """Why AI feedback can't be used (recorded as fb['fallback_reason'])."""


# ---------- the input: computed numbers only ----------
def _f(v: float | None, fmt: str) -> str | None:
    return None if v is None else fmt_value(v, fmt)


def _pct_text(p: float | None) -> str | None:
    return None if p is None else f"{p:+.1f}%"


def _streak(k: dict, i: int) -> str | None:
    """'on target 5 months in a row' (the direction of travel is in "momentum")."""
    on = 0
    j = i
    while j >= 0 and kpi_state(k, period_value(k, j, j)) == "good":
        on += 1
        j -= 1
    return f"on target {on} months in a row" if on >= 2 else None


def momentum_text(m: dict | None) -> str | None:
    """'worsening 3 months in a row' / 'improving 2 months in a row'."""
    return f"{m['dir']} {m['months']} months in a row" if m else None


def _flags(k: dict, r: dict) -> list[str]:
    out = []
    if r["state"] == "to_confirm":
        out.append("verified number, waiting for an agreed target" if k.get("verified")
                   else "to confirm against Power BI")
    if r["state"] == "not_settled":
        out.append("not settled yet (latest month understated, not scored)")
    if r["state"] == "baseline_unreliable":
        out.append("baseline target unreliable (one baseline month over twice the others), not scored")
    if k.get("info"):
        out.append("information only")
    if k.get("error"):
        out.append("error in the Power BI source")
    if k.get("unavailable"):
        out.append("no source yet")
    if k.get("snapshot"):
        out.append("current snapshot, not a monthly value")
    if k.get("target_source") == "baseline":
        out.append("baseline target (average of recent months), not an agreed target")
    return out


def safe_breakdown(b: dict) -> bool:
    text = f"{b.get('name', '')} {(b.get('src') or {}).get('detail', '')}"
    return not PEOPLE.search(text)


def build_input(data: dict, res: dict) -> dict:
    """The summary the AI is given for the analysed period (res = analyze_period(...))."""
    a, b = res["from"], res["to"]
    mf = data["months_full"]
    period = mf[b] if a == b else f"{mf[a]} – {mf[b]}"
    rng = res.get("compare_range")
    compare = (f"{mf[rng[0]]}" if rng and rng[0] == rng[1] and 0 <= rng[0] < len(mf)
               else f"{mf[rng[0]]} – {mf[rng[1]]}" if rng and 0 <= rng[0] and rng[1] < len(mf) else "target")
    depts = []
    for d, rd in zip(data["depts"], res["depts"]):
        sc, bsc = rd["score"], rd.get("base_score")
        kpis = []
        for k, r in zip(d["kpis"], rd["kpis"]):
            item = {
                "kpi": k["name"], "page": k.get("page"),
                "better_when": {"higher": "higher", "lower": "lower", "neutral": "neither"}[k["dir"]],
                "value": _f(r["value"], k["format"]), "target": _f(r["target"], k["format"]),
                "status": STATE_LABELS[r["state"]], "points": r["points"],
                "previous": _f(r["base"], k["format"]), "change": _pct_text(r["delta_pct"]),
                "change_is": None if r["better"] is None or abs(r["better"]) < 0.05 else
                ("better" if r["better"] > 0 else "worse"),
            }
            if a == b and r["state"] != "baseline_unreliable":
                item["streak"] = _streak(k, b)
            if r.get("momentum"):
                item["momentum"] = momentum_text(r["momentum"])
            fl = _flags(k, r)
            if fl:
                item["flags"] = fl
            if k.get("note"):
                item["note"] = k["note"]
            kpis.append({x: v for x, v in item.items() if v is not None})
        bds = []
        for bd in d.get("breakdowns") or []:
            if bd.get("error") or not safe_breakdown(bd):
                continue
            rows = sorted(((key, v) for i, key, v in bd["rows"] if i == b and v is not None), key=lambda x: -x[1])
            if rows:
                bds.append({"breakdown": bd["name"], "top": [{"key": key, "value": _f(v, bd["format"])}
                                                            for key, v in rows[:bd.get("top", 5)]]})
        dept = {
            "department": d["name"], "owner_role": d.get("owner") or None,
            "score": sc["score"], "score_working": score_text(sc),
            "based_on": based_on(sc) or None, "low_confidence": low_confidence(sc),
            "previous_score": bsc["score"] if bsc else None,
            "counts": {STATE_LABELS[s]: n for s, n in rd["counts"].items() if n},
            "note": d.get("note"), "kpis": kpis, "breakdowns": bds or None,
        }
        depts.append({x: v for x, v in dept.items() if v is not None})
    osc, obase = res["score"], res.get("base_score")
    return {
        "period": period, "compared_with": compare,
        "overall": {"score": osc["score"], "score_working": score_text(osc),
                    "previous_score": obase["score"] if obase else None,
                    "counts": {STATE_LABELS[s]: n for s, n in res["counts"].items() if n}},
        "scoring_rules": "On track 1 point, Watch 0.5, Off track 0. Score = points / scored KPIs x 100. "
                         "75+ healthy, 50+ needs attention, below 50 at risk. A department score based on "
                         "fewer than 3 KPIs is low confidence.",
        "departments": depts,
    }


# ---------- the prompt ----------
SYSTEM = """You write the monthly performance review for King of Cards' management.
You are given a JSON summary that was already computed from Power BI. Write the review from it.

Rules:
- Use only the numbers in the input, written as they appear there (you may round to fewer decimals,
  or write ₹ amounts in lakh / crore). Never calculate a new number: no sums, differences, averages,
  ratios or projections.
- Flag items marked "to confirm", "not settled yet" or "low confidence" as such; never present them
  as firm results. Baseline targets are averages of recent months, not agreed targets.
- "momentum" says a KPI moved the better (improving) or worse (worsening) way for 2+ months in a
  row. Mention worsening momentum even when the KPI is still on target (a slide to watch).
- Trend words are reserved: write "momentum", "in a row", "streak", "consecutive" or "for N months"
  ONLY about a KPI whose input has a "momentum" value (or, for "on target N months in a row", a
  "streak" value), with exactly that KPI's direction (improving / worsening) and month count.
  A one-month change is "down 35.0% from October" / "up 12.1% from October", never "momentum".
  Never write "6-month high", "lowest in N months" or similar unless the input marks it for that KPI.
- Look for links across departments (e.g. ad leads vs store walk-ins vs conversions) and say what
  they suggest, using the given numbers only.
- No cap on items: list everything that matters. Be concrete and brief; no filler.
- Refer to people only by the role given in owner_role.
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
        "required": ["overall_summary", "top_priorities", "cross_department_insights", "action_plan", "sections"],
        "additionalProperties": False,
    }


def user_prompt(inp: dict) -> str:
    return ("Monthly KPI summary (computed; use only these numbers):\n\n"
            + json.dumps(inp, ensure_ascii=False, indent=1)
            + "\n\nReturn the review as JSON with keys overall_summary (string), top_priorities (list of "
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


def _http_error(name: str, resp: requests.Response) -> FeedbackError:
    # never echo request headers (they carry the key); the body is the API's error message
    return FeedbackError(f"{name}: HTTP {resp.status_code}: {resp.text[:300]}")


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
ALWAYS_OK = set(range(0, 13))   # list numbering, "3 KPIs", "2 months": small counts are always fine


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


# ---------- wording: trend claims must match the input ----------
_NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "eleven": 11, "twelve": 12}
_N = r"(\d+|" + "|".join(_NUM_WORDS) + r")"
TREND = re.compile(r"\bmomentum\b|\bin a row\b|\bstreaks?\b|\bconsecutive(?:ly)?\b|\bstraight months?\b|"
                   rf"\bfor (?:the (?:last|past) )?{_N}(?: straight| consecutive| successive)? months\b|"
                   rf"\b{_N}[- ]month (?:high|low)s?\b|\b(?:highest|lowest|best|worst) (?:level )?(?:in|for) "
                   rf"{_N} months\b|\b(?:highest|lowest) (?:in|for) (?:six|half a year)", re.I)
HIGH_LOW = re.compile(r"month (?:high|low)|\b(?:highest|lowest|best|worst) (?:level )?(?:in|for) ", re.I)
COUNT = re.compile(rf"\b{_N}(?:[- ](?:straight|consecutive|successive))?[- ]months?\b", re.I)
IMPROVING = re.compile(r"\bimprov|\bbetter\b|\bstrengthen|\bgain(?:ing|ed)\b", re.I)
WORSENING = re.compile(r"\bworsen|\bworse\b|\bdeclin|\bdeteriorat|\bslid|\bslip|\bweaken", re.I)
ON_TARGET = re.compile(r"\bon (?:target|track)\b", re.I)
SENTENCE = re.compile(r"(?<=[.!?;])\s+")


def _count(word: str) -> int:
    return int(word) if word.isdigit() else _NUM_WORDS[word.lower()]


def _kpi_facts(inp: dict) -> dict[str, list[dict]]:
    """KPI name (lower case) -> [{dept, name, momentum: (dir, months) | None, streak: n | None, marks}]."""
    facts: dict[str, list[dict]] = {}
    for d in inp.get("departments") or []:
        for k in d.get("kpis") or []:
            m = re.match(r"(improving|worsening) (\d+) months", k.get("momentum") or "")
            s = re.match(r"on target (\d+) months", k.get("streak") or "")
            marks = " ".join(str(v) for v in k.values() if isinstance(v, str))
            facts.setdefault(k["kpi"].lower(), []).append({
                "dept": d.get("department"), "name": k["kpi"],
                "momentum": (m.group(1), int(m.group(2))) if m else None,
                "streak": int(s.group(1)) if s else None, "high_low": bool(HIGH_LOW.search(marks))})
    return facts


def _claim_problem(seg: str, f: dict) -> str | None:
    """Why this KPI's text segment (which has a trend word) doesn't match the KPI's input, or None."""
    name, mom, streak = f["name"], f["momentum"], f["streak"]
    if HIGH_LOW.search(seg) and not f["high_low"]:
        return f"no high/low over several months is marked in the input for {name}"
    has_mom_word = bool(re.search(r"\bmomentum\b", seg, re.I))
    up, down, on = bool(IMPROVING.search(seg)), bool(WORSENING.search(seg)), bool(ON_TARGET.search(seg))
    counts = [_count(m.group(1)) for m in COUNT.finditer(seg)]
    if mom is None and streak is None:
        return f"{name} has no momentum or streak in the input"
    if (has_mom_word or up or down) and mom is None and not (on and streak is not None and not has_mom_word):
        return f"{name} has no momentum in the input"
    if mom is not None and ((up and not down and mom[0] != "improving") or (down and not up and mom[0] != "worsening")):
        return f"{name}'s momentum is {mom[0]} {mom[1]} months, not {'improving' if up else 'worsening'}"
    allowed = set()
    if mom is not None and (has_mom_word or up or down or not on):
        allowed.add(mom[1])
    if streak is not None and (on or not (has_mom_word or up or down)):
        allowed.add(streak)
    if not allowed:          # only "on target" words but no streak, or the like
        return f"{name} has no streak in the input" if streak is None else f"{name} has no momentum in the input"
    wrong = [c for c in counts if c not in allowed]
    if wrong:
        want = " / ".join(f"{n} months" for n in sorted(allowed))
        return f"{name} is {want} in the input, not {wrong[0]} months"
    return None


def _name_pattern(name: str) -> str:
    """The KPI name as written, also as singular / plural ('Leads' matches 'lead')."""
    if name[-1:].lower() == "s" and name[-2:-1].isalpha():
        return re.escape(name[:-1]) + "s?"
    return re.escape(name) + ("s?" if name[-1:].isalpha() else "")


def _names_regex(facts: dict[str, list[dict]], first_dept: str | None) -> tuple[re.Pattern, list[str]]:
    """One regex over all KPI names, longest first; in a department's section its own KPIs come first
    (so 'Cancelled orders' in Production Workflow is its 'Cancelled', not Amazon's 'Cancelled Orders')."""
    keys = sorted(facts, key=lambda n: (not any(f["dept"] == first_dept for f in facts[n]), -len(n)))
    rx = re.compile("|".join(f"(?<!\\w)(?P<k{i}>{_name_pattern(facts[k][0]['name'])})(?!\\w)"
                             for i, k in enumerate(keys)), re.I)
    return rx, keys


def check_wording(fb: dict, inp: dict) -> list[str]:
    """Sentences that use trend words (momentum, in a row, streak, consecutive, for N months, N-month
    high/low) about a KPI whose input doesn't say so, or with the wrong direction or month count.

    Each trend word belongs to the KPI named before it in the sentence (or the first one named, when the
    sentence starts with it). A name used in several departments matches if any of them fits (the
    department of a section is preferred)."""
    facts = _kpi_facts(inp)
    if not facts:
        return []
    regexes: dict[str | None, tuple[re.Pattern, list[str]]] = {}
    depts = [d.get("department") for d in inp.get("departments") or []]
    bad = []
    for path, text in _texts(fb):
        sec_dept = next((d for d in depts if d and path.startswith(f"sections.{d}.")), None)
        if sec_dept not in regexes:
            regexes[sec_dept] = _names_regex(facts, sec_dept)
        names, keys = regexes[sec_dept]
        for sentence in SENTENCE.split(text):
            if not TREND.search(sentence):
                continue
            hits = list(names.finditer(sentence))
            if not hits:
                continue
            for n, h in enumerate(hits):
                start = 0 if n == 0 else h.start()
                end = hits[n + 1].start() if n + 1 < len(hits) else len(sentence)
                seg = sentence[start:end]
                if not TREND.search(seg):
                    continue
                cands = facts[keys[int(h.lastgroup[1:])]]
                cands = [f for f in cands if f["dept"] == sec_dept] or cands
                problems = [_claim_problem(seg, f) for f in cands]
                if all(problems):
                    bad.append(f"{sentence.strip()!r} ({problems[0]}) in {path}")
    return bad


class WordingError(FeedbackError):
    """A trend claim (momentum, in a row, ...) that the input doesn't support: one retry, then rules."""


class ShapeError(FeedbackError):
    """The answer can't be used as JSON in our shape: worth one retry with the reason."""


class NumberError(FeedbackError):
    """The answer uses a number that is not in the input: rejected, no retry."""


LIST_KEYS = ("top_priorities", "cross_department_insights")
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
        raise WordingError(f"{len(bad)} sentence(s) with a trend the input doesn't support: " + "; ".join(bad[:5]))
    # --- fill the gaps ---
    rules = rules or {}
    rsec = rules.get("sections") or {}
    if not (fb.get("overall_summary") or "").strip():
        fb["overall_summary"] = rules.get("overall_summary", "")
        fixes.append("overall_summary missing: rule-based summary used")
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
WORDING_NOTE = ("\n\nYour previous answer could not be used: {reason}. Use \"momentum\", \"in a row\", "
                "\"streak\", \"consecutive\" and \"for N months\" only for KPIs whose input has a momentum (or "
                "streak) value, with exactly that direction and month count; describe a one-month change as "
                "\"up/down X% from <previous month>\". Return the complete review again as one JSON object, in "
                "exactly the requested shape, with every key present.")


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
          callers: dict[str, Callable] | None = None, log_dir: Path | None = None) -> dict:
    """Feedback for the dashboard's default period: AI if configured and valid, else rules.

    log_dir: where to save the raw AI answers as <YYYY-MM>-ai-response.json (None: not saved).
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
    try:
        for n in (1, 2):
            raw = call(SYSTEM, prompt, schema, env)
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
          "ai_retry_reasons": retry_reasons,
          "ai_response_file": rules.get("ai_response_file"),
          "housekeeping": rules["housekeeping"]}     # data facts, not judgement: always from the rules
    for name, s in fb["sections"].items():
        s["housekeeping"] = rules["sections"][name]["housekeeping"]
    return fb
