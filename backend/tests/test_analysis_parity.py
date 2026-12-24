"""frontend/src/analysis.js must give the same answers as analysis/period.py (needs node)."""
import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from koc_review.analysis.period import analyze_period, segment_period, summary_text
from koc_review.paths import REPO_DIR, SAMPLE_DATA_FILE

NODE = shutil.which("node")
JS = REPO_DIR / "frontend" / "src" / "analysis.js"
RUNNER = Path(__file__).parent / "js" / "parity.mjs"
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def same(a, b, path="$"):
    if isinstance(a, float) or isinstance(b, float):
        assert a is not None and b is not None and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12), path
    elif isinstance(a, dict):
        assert set(a) == set(b), f"{path}: {set(a) ^ set(b)}"
        for k in a:
            same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]")
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


def run_js(tmp_path, data, cases):
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    out = subprocess.run([NODE, str(RUNNER), str(JS), str(tmp_path / "data.json"), str(tmp_path / "cases.json")],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def check(data, cases, js):
    assert len(js) == len(cases)
    for (a, b, mode, custom), got in zip(cases, js):
        py = json.loads(json.dumps(analyze_period(data, a, b, mode, tuple(custom) if custom else None)))
        same(py, got["res"])
        assert summary_text(py["summary"]) == got["text"]
        segs = [segment_period(s, a, b) for d in data["depts"] for s in d.get("segments") or []]
        same(json.loads(json.dumps(segs)), got["segments"])


def test_js_and_python_agree_on_the_sample(tmp_path):
    data = json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    last = data["default"]["to"]
    cases = [
        [last, last, "prev", None], [last - 2, last, "prev", None], [last - 2, last, "ly", None],
        [last, last, "ly", None], [0, last, "prev", None], [last - 5, last, "prev", None],
        [last, last, "custom", [last - 3, last - 1]], [0, 0, "prev", None], [1, 1, "prev", None],
    ]
    check(data, cases, run_js(tmp_path, data, cases))


def k(name, values, **kw):
    return {"name": name, "key": name.replace(" ", "_"), "combine": "sum", "dir": "higher", "steady": 5,
            "values": values, **kw}


def test_js_and_python_agree_on_trends_comparisons_and_six_months(tmp_path):
    keys = ["2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"]
    data = {"month_keys": keys, "depts": [{"name": "D", "kpis": [
        k("better", [100, 100, 100, 100, 100, 100, 120]),
        k("steady", [100, 100, 100, 100, 100, 100, 104]),
        k("worse", [100, 100, 100, 100, 100, 100, 80]),
        k("lower better", [100, 100, 100, 100, 100, 100, 80], dir="lower"),
        k("neutral up", [100, 100, 100, 100, 100, 100, 130], dir="neutral"),
        k("small", [4, 4, 4, 4, 4, 4, 5], steady=25),
        k("neutral same", [100, 100, 100, 100, 100, 100, 103], dir="neutral"),
        k("one month", [None, None, None, None, None, None, 5]),
        k("gap", [1, 2, 3, None, 3, None, 5]),       # last month has no data: nothing to compare with
        k("zero before", [1, 2, 3, 4, 5, 0, 5]),
        k("average", [10, 20, 30, 40, 50, 60, 70], combine="average"),
        k("ratio", None, combine="ratio", num=[1, 2, 3, 4, 5, 6, 9], den=[10, 10, 10, 10, 0, 10, 10]),
        k("tie high", [5, 9, 1, 9, 2, 3, 9]),
        k("unsettled", [1, 2, 3, 4, 5, 6, 7], settled_to=5),
        k("housekeeping", [1, 2, 3, 4, 5, 6, 7], housekeeping=True),
        k("confirm", [1, 2, 3, 4, 5, 6, 7], confirm=True),
        k("not judged", [1, 2, 3, 4, 5, 6, 7], judged=False),
        k("hidden", [1, 2, 3, 4, 5, 6, 7], hidden=True, verified=True),
        k("verified", [1, 2, 3, 4, 5, 6, 7], verified=True)],
        "segments": [{"key": "seg", "columns": [
            {"key": "walkins"}, {"key": "ordered"}, {"key": "rate", "ratio": ["ordered", "walkins"]},
            {"key": "pbi_rate", "same_as": ["ordered", "walkins"]}],
            "rows": [[5, "A", [10, 5, None, 0.5]], [6, "A", [20, 5, None, 0.25]], [6, "B", [None, 3, None, None]],
                     [6, "(blank)", [0, 0, None, None]]]}]}]}
    cases = [[6, 6, "prev", None], [5, 6, "prev", None], [6, 6, "ly", None], [2, 2, "prev", None],
             [0, 6, "prev", None], [6, 6, "custom", [0, 1]]]
    js = run_js(tmp_path, data, cases)
    check(data, cases, js)
    states = {x["name"]: x["state"] for x in js[0]["res"]["depts"][0]["kpis"]}
    assert states == {"better": "better", "steady": "steady", "worse": "worse", "lower better": "better",
                      "neutral up": "up", "neutral same": "same", "small": "steady", "one month": "no_base", "gap": "no_base",
                      "zero before": "better",
                      "average": "better", "ratio": "better", "tie high": "better", "unsettled": "not_settled",
                      "housekeeping": "action", "confirm": "to_confirm", "not judged": "not_judged",
                      "hidden": "better", "verified": "better"}
    assert js[0]["res"]["trust"] == {"verified": 1, "kpis": 18}
    assert js[0]["text"] == summary_text(analyze_period(data, 6, 6)["summary"])
    tie = next(x for x in js[0]["res"]["depts"][0]["kpis"] if x["name"] == "tie high")["six"]
    assert tie["high"] == {"value": 9, "month": 6} and tie["at_high"] is False      # 9 ties earlier months
