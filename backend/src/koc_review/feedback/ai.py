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
values, targets, statuses, points, changes, streaks, notes and flags (to confirm, low confidence,
not settled...). No row-level data, and no breakdowns by person (executive / employee / staff...).

Guard rail (validate()): the answer must be JSON with exactly the rule-based shape, and every number
in it must match a number in the input at the precision written (₹, %, commas, lakh / crore / k
allowed; "83.9 lakh" matches ₹83,94,938; "46%" matches 46.2%). Anything else - an invented or
calculated number, bad JSON, a wrong shape, an HTTP error, a timeout, a refusal - and the rule-based
feedback is used instead, with the reason in fb["fallback_reason"]. fb["source"] says which provider
actually wrote the text.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import Any

import requests

from ..analysis.period import (
    STATE_LABELS, analyze_period, based_on, better, low_confidence, pct, period_value, score_text,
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
    """'worse 3 months in a row' / 'better 4 months in a row' / 'on target 5 months in a row'."""
    on = 0
    j = i
    while j >= 0 and kpi_state(k, period_value(k, j, j)) == "good":
        on += 1
        j -= 1
    run, sign, j = 0, 0, i
    while j >= 1:
        b = better(k["dir"], pct(period_value(k, j, j)["value"], period_value(k, j - 1, j - 1)["value"]))
        if not b:
            break
        s = 1 if b > 0 else -1
        if sign and s != sign:
            break
        sign, run, j = s, run + 1, j - 1
    parts = []
    if run >= 2:
        parts.append(f"{'better' if sign > 0 else 'worse'} {run} months in a row")
    if on >= 2:
        parts.append(f"on target {on} months in a row")
    return "; ".join(parts) or None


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


def call_gemini(system: str, prompt: str, schema: dict, env: dict) -> str:
    key = env.get("GEMINI_API_KEY")
    if not key:
        raise FeedbackError("gemini: GEMINI_API_KEY is not set in .env")
    model = model_for("gemini", env)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"}}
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


def validate(raw: str, dept_names: list[str], inp: dict) -> dict:
    """Parse and check an AI answer; raises FeedbackError with the reason."""
    text = raw.strip()
    if text.startswith("```"):                               # tolerate a fenced block
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        fb = json.loads(text)
    except json.JSONDecodeError as e:
        raise FeedbackError(f"answer is not valid JSON ({e.msg} at {e.pos})") from None
    if not isinstance(fb, dict):
        raise FeedbackError("answer is not a JSON object")
    want = {"overall_summary", "top_priorities", "cross_department_insights", "action_plan", "sections"}
    if set(fb) != want:
        raise FeedbackError(f"wrong keys: {sorted(set(fb) ^ want)}")
    strs = lambda x: isinstance(x, list) and all(isinstance(s, str) for s in x)  # noqa: E731
    if not isinstance(fb["overall_summary"], str) or not fb["overall_summary"].strip():
        raise FeedbackError("overall_summary must be a non-empty string")
    for key in ("top_priorities", "cross_department_insights"):
        if not strs(fb[key]):
            raise FeedbackError(f"{key} must be a list of strings")
    if not isinstance(fb["action_plan"], list):
        raise FeedbackError("action_plan must be a list")
    for i, a in enumerate(fb["action_plan"]):
        if not (isinstance(a, dict) and set(a) == {"priority", "department", "action", "owner"}
                and all(isinstance(a[x], str) for x in a)):
            raise FeedbackError(f"action_plan[{i}] must have priority, department, action, owner (strings)")
        if a["priority"] not in PRIORITIES:
            raise FeedbackError(f"action_plan[{i}].priority must be High, Medium or Low")
        if a["department"] and a["department"] not in dept_names:
            raise FeedbackError(f"action_plan[{i}].department {a['department']!r} is not a department")
    sec = fb["sections"]
    if not isinstance(sec, dict) or set(sec) != set(dept_names):
        raise FeedbackError("sections must have exactly one entry per department")
    for name, s in sec.items():
        if not (isinstance(s, dict) and set(s) == set(SECTION_KEYS) and isinstance(s["summary"], str)
                and all(strs(s[x]) for x in SECTION_KEYS[1:])):
            raise FeedbackError(f"sections[{name!r}] must have summary, went_well, needs_attention, recommendations")
    bad = check_numbers(fb, inp)
    if bad:
        raise FeedbackError(f"{len(bad)} number(s) not in the input: " + "; ".join(bad[:5]))
    return fb


# ---------- entry point ----------
def build(data: dict, res: dict | None = None, env: dict | None = None,
          callers: dict[str, Callable] | None = None) -> dict:
    """Feedback for the dashboard's default period: AI if configured and valid, else rules."""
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
    try:
        raw = call(SYSTEM, user_prompt(inp), json_schema(names), env)
        fb = validate(raw, names, inp)
    except FeedbackError as e:
        rules["fallback_reason"] = str(e)
        return rules
    except requests.RequestException as e:      # timeout, DNS, connection refused...
        rules["fallback_reason"] = f"{provider}: {type(e).__name__}: {str(e)[:200]}"
        return rules
    fb = {"source": f"{provider} ({model})" if model else provider, "period": rules["period"], **fb,
          "ai_provider": provider, "ai_model": model or None,
          "housekeeping": rules["housekeeping"]}     # data facts, not judgement: always from the rules
    for name, s in fb["sections"].items():
        s["housekeeping"] = rules["sections"][name]["housekeeping"]
    return fb
