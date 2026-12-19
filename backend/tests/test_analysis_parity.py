"""frontend/src/analysis.js must give the same answers as analysis/period.py (needs node)."""
import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from koc_review.analysis.period import analyze_period, score_text
from koc_review.paths import REPO_DIR, SAMPLE_DATA_FILE

NODE = shutil.which("node")
JS = REPO_DIR / "frontend" / "src" / "analysis.js"
RUNNER = Path(__file__).parent / "js" / "parity.mjs"


def same(a, b, path="$"):
    if isinstance(a, float) or isinstance(b, float):
        assert a is not None and b is not None and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12), path
    elif isinstance(a, dict):
        assert set(a) == set(b), path
        for k in a:
            same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]")
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_and_python_agree_on_the_sample(tmp_path):
    data = json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    last = data["default"]["to"]
    cases = [
        [last, last, "prev", None], [last - 2, last, "prev", None], [last - 2, last, "ly", None],
        [last, last, "ly", None], [0, last, "target", None], [last - 5, last, "prev", None],
        [last, last, "custom", [last - 3, last - 1]], [0, 0, "prev", None],
    ]
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps(cases), encoding="utf-8")
    out = subprocess.run([NODE, str(RUNNER), str(JS), str(SAMPLE_DATA_FILE), str(cases_file)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    js = json.loads(out.stdout)
    assert len(js) == len(cases)
    for (a, b, mode, custom), got in zip(cases, js):
        py = analyze_period(data, a, b, mode, tuple(custom) if custom else None)
        py = json.loads(json.dumps(py))  # tuples -> lists, like the JS side
        same(py, got["res"])
        assert score_text(py["score"]) == got["text"]


def run_js(tmp_path, data, cases):
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    out = subprocess.run([NODE, str(RUNNER), str(JS), str(tmp_path / "data.json"), str(tmp_path / "cases.json")],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_and_python_agree_on_unreliable_baselines(tmp_path):
    def k(name, values, **kw):
        return {"name": name, "combine": "sum", "dir": "higher", "warn": 10, "scored": True, "values": values,
                "target": 100, "target_source": "baseline", "target_basis": "avg Sep–Nov 2025", **kw}
    keys = ["2025-08", "2025-09", "2025-10", "2025-11", "2025-12", "2026-01", "2026-02"]
    data = {"month_keys": keys, "depts": [{"name": "D", "kpis": [
        k("outlier", [1, 50, 300, 60, 80, 90, 100]),                                  # Oct > 2x median
        k("exactly 2x", [1, 50, 120, 70, 80, 90, 100]),                               # 120 = 2 x 60: fine
        k("agreed", [1, 50, 300, 60, 80, 90, 100], target_source="agreed"),           # never checked
        k("cross year", [1, 1, 1, 50, 300, 60, 100], target_basis="avg Nov 2025–Jan 2026"),
        k("two months", [1, 1, 1, 50, 300, 60, 100], target_basis="avg Dec 2025–Jan 2026"),
        k("gap", [1, 50, None, 300, 80, 90, 100]),                                    # only 2 months with data
        k("ratio", None, combine="ratio", num=[1, 5, 60, 6, 8, 9, 10], den=[10] * 7),
        k("lower", [1, 50, 300, 60, 80, 90, 70], dir="lower"),
        k("unsettled", [1, 50, 300, 60, 80, 90, 100], settled_to=5),
    ]}]}
    cases = [[6, 6, "prev", None], [4, 6, "prev", None], [6, 6, "target", None], [0, 0, "prev", None]]
    js = run_js(tmp_path, data, cases)
    for (a, b, mode, custom), got in zip(cases, js):
        py = json.loads(json.dumps(analyze_period(data, a, b, mode, custom)))
        same(py, got["res"])
    states = [x["state"] for x in js[0]["res"]["depts"][0]["kpis"]]
    assert states == ["baseline_unreliable", "good", "good", "baseline_unreliable", "good", "good",
                      "baseline_unreliable", "baseline_unreliable", "not_settled"]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_and_python_agree_on_momentum_and_trust(tmp_path):
    def k(name, values, **kw):
        return {"name": name, "combine": "sum", "dir": "higher", "warn": 10, "scored": True, "values": values,
                "target": 2, **kw}
    data = {"month_keys": ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"], "depts": [
        {"name": "A", "kpis": [
            k("up", [1, 2, 3, 4, 5], verified=True, target_source="agreed"),
            k("down", [5, 4, 3, 2, 1]),
            k("lower up", [5, 4, 3, 2, 1], dir="lower"),
            k("gap", [1, None, 3, None, 5]),
            k("flat", [1, 1, 2, 3, 3]),
            k("unsettled", [1, 2, 3, 4, 0], settled_to=3),
            k("no last", [1, 2, 3, 4, None]),
            k("neutral", [1, 2, 3, 4, 5], dir="neutral"),
            k("hidden", [1, 2, 3, 4, 5], hidden=True, verified=True),
            k("ratio", None, combine="ratio", num=[1, 2, 3, 4, 5], den=[10] * 5)]},
        {"name": "B", "kpis": [k("info", [1, 2, 3, 4, 5], info=True)]}]}
    cases = [[4, 4, "prev", None], [2, 4, "prev", None], [3, 3, "target", None], [1, 1, "prev", None]]
    js = run_js(tmp_path, data, cases)
    for (a, b, mode, custom), got in zip(cases, js):
        same(json.loads(json.dumps(analyze_period(data, a, b, mode, custom))), got["res"])
    moms = [(x["name"], x["momentum"]) for x in js[0]["res"]["depts"][0]["kpis"]]
    assert moms == [("up", {"dir": "improving", "months": 4}), ("down", {"dir": "worsening", "months": 4}),
                    ("lower up", {"dir": "improving", "months": 4}), ("gap", {"dir": "improving", "months": 2}),
                    ("flat", None), ("unsettled", {"dir": "improving", "months": 3}), ("no last", None),
                    ("neutral", None), ("hidden", None), ("ratio", {"dir": "improving", "months": 4})]
    assert js[0]["res"]["trust"] == {"verified": 1, "kpis": 10, "agreed": 1, "scored": 6}   # "unsettled" is not scored in Nov
