"""Dev sample (frontend/src/sample-data.json) made from a real fetch, with every number replaced.

Kept: departments, reports, pages, KPI names, formats, flags, sources, which months have data
(nulls stay null). Changed: every value is random (seeded), and person names in breakdowns and in
people tables (segments with people: true, e.g. Staff) become "Executive 1", "Executive 2"...
"""
from __future__ import annotations

import copy
import random
import re

from ..config import Config
from .dashboard import build_dashboard_data
from .period import analyze_period

PERSON_BREAKDOWN_WORDS = ("executive", "employee", "person", "staff", "agent")


def _is_int_series(vals: list | None) -> bool:
    return all(v is None or float(v).is_integer() for v in vals or [])


def _scale(rng: random.Random, vals: list | None, base: float, as_int: bool) -> list | None:
    """New series with nulls kept: base * a gentle random walk."""
    if vals is None:
        return None
    out, level = [], base
    for v in vals:
        level *= rng.uniform(0.9, 1.12)
        if v is None:
            out.append(None)
            continue
        x = level * rng.uniform(0.85, 1.15)
        out.append(float(round(x)) if as_int else round(x, 4))
    return out


def _real_mean(vals: list | None) -> float:
    xs = [abs(v) for v in vals or [] if v is not None]
    return sum(xs) / len(xs) if xs else 1.0


def _random_kpi(rng: random.Random, k: dict) -> None:
    if k["combine"] == "ratio":
        den = _scale(rng, k.get("den"), rng.uniform(50, 5000), True)
        rate = rng.uniform(0.05, 0.9) if k["format"] == "percent" else _real_mean(k.get("values")) * rng.uniform(0.5, 2)
        num = [None if d is None or k["num"][i] is None else round(d * rate * rng.uniform(0.85, 1.15), 2)
               for i, d in enumerate(den or [])] if den is not None and k.get("num") is not None else None
        if k["format"] == "percent" and num is not None:
            num = [None if n is None else float(min(round(n), den[i])) for i, n in enumerate(num)]
        k["num"], k["den"] = num, den
        k["values"] = None if num is None else [
            None if n is None or not den[i] else n / den[i] for i, n in enumerate(num)]
        return
    vals = k.get("values")
    if k["format"] == "percent":
        base = rng.uniform(0.1, 0.8)
        k["values"] = None if vals is None else [
            None if v is None else round(min(1.0, base * rng.uniform(0.8, 1.2)), 4) for v in vals]
    else:
        k["values"] = _scale(rng, vals, _real_mean(vals) * rng.uniform(0.3, 3), _is_int_series(vals))


def _anonymize(rows: list) -> list:
    names: dict[str, str] = {}
    for r in rows:
        if r[1] not in names:
            names[r[1]] = f"Executive {len(names) + 1}"
    return [[m, names[key], v] for m, key, v in rows]


def _random_segment(rng: random.Random, seg: dict) -> None:
    """Random fetched columns per row (counts stay whole numbers, a count never above the column it is
    counted out of); ratio and same_as columns recomputed; people's names replaced."""
    cols = seg["columns"]
    rows = _anonymize(seg["rows"]) if seg.get("people") else seg["rows"]
    idx = {c["key"]: i for i, c in enumerate(cols)}
    parts = {c["ratio"][0]: c["ratio"][1] for c in cols if c.get("ratio")}
    parts.update({c["same_as"][0]: c["same_as"][1] for c in cols if c.get("same_as")})
    level: dict[tuple[str, str], float] = {}
    new = []
    for m, key, vals in rows:
        out = list(vals)
        for c in cols:
            i = idx[c["key"]]
            if c.get("ratio") or c.get("same_as") or vals[i] is None:
                continue
            if c["key"] in parts:          # a numerator: a share of its denominator, filled below
                continue
            base = level.setdefault((key, c["key"]), rng.uniform(0.3, 2.0) * max(abs(vals[i]), 1))
            x = base * rng.uniform(0.8, 1.2)
            out[i] = float(round(x)) if float(vals[i]).is_integer() else round(x, 2)
        for num, den in parts.items():
            i, j = idx[num], idx[den]
            if vals[i] is None or out[j] is None:
                continue
            share = level.setdefault((key, num), rng.uniform(0.15, 0.75))
            out[i] = float(min(out[j], round(out[j] * share * rng.uniform(0.85, 1.15))))
        for c in cols:
            pair = c.get("ratio") or c.get("same_as")
            if pair:
                n, d = out[idx[pair[0]]], out[idx[pair[1]]]
                out[idx[c["key"]]] = None if n is None or not d or vals[idx[c["key"]]] is None and c.get("same_as") \
                    else n / d
        new.append([m, key, out])
    seg["rows"] = new


def _scrub(text: str | None) -> str | None:
    """Notes are written from real data ("1,285 so far"): hide counts of 3+ digits."""
    return re.sub(r"\d{1,3}(?:,\d{2,3})+|\d{3,}", "…", text) if text else text


def make_sample(result: dict, config: Config, seed: int = 7) -> dict:
    rng = random.Random(seed)
    data = copy.deepcopy(build_dashboard_data(result, config, with_feedback=False))
    data["generated"] = "sample"
    for d in data["depts"]:
        for k in d["kpis"]:
            _random_kpi(rng, k)
            k["note"] = _scrub(k.get("note"))
        for seg in d.get("segments") or []:
            _random_segment(rng, seg)
        for b in d["breakdowns"]:
            rows = b["rows"]
            if any(w in b["name"].lower() for w in PERSON_BREAKDOWN_WORDS):
                rows = _anonymize(rows)
            per_key: dict[str, float] = {}
            new = []
            for m, key, v in rows:
                if v is None:
                    new.append([m, key, None])
                    continue
                base = per_key.setdefault(key, rng.uniform(0.5, 1.5) * max(_real_mean([r[2] for r in rows]), 1))
                x = base * rng.uniform(0.8, 1.2)
                if b["format"] == "percent":
                    x = min(1.0, rng.uniform(0.05, 0.6))
                new.append([m, key, float(round(x)) if float(v).is_integer() else round(x, 4)])
            b["rows"] = new
    from ..feedback.rules import build_feedback
    last = data["default"]["to"]
    data["fb"] = build_feedback(data, analyze_period(data, last, last, "prev"))
    return data
