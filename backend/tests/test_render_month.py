"""The dashboard page shows the report month only (needs node): a month after the report month, full of
marker values, must change nothing on the page; a block with no data for the month shows one line and is
listed, the same list the run prints (analysis/dashboard.py hidden_blocks)."""
import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from koc_review.analysis.dashboard import hidden_blocks
from koc_review.paths import REPO_DIR, SAMPLE_DATA_FILE

NODE = shutil.which("node")
VIEWS = REPO_DIR / "frontend" / "src" / "views.js"
RUNNER = Path(__file__).parent / "js" / "render.mjs"
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")
MARK = 7_777_777.0


def render(tmp_path, data, month=None):
    f = tmp_path / "data.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    args = [NODE, str(RUNNER), str(VIEWS), str(f)] + ([] if month is None else [str(month)])
    out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def with_month_after(data):
    """The data with one more month after the report month, every value in it a marker."""
    d = copy.deepcopy(data)
    n = len(d["month_keys"])
    d["month_keys"].append("2026-12")
    d["months"].append("Dec 26")
    d["months_full"].append("December 2026")
    for dept in d["depts"]:
        for k in dept["kpis"]:
            for key in ("values", "num", "den"):
                if isinstance(k.get(key), list):
                    k[key].append(MARK)
        for b in dept.get("breakdowns") or []:
            labels = {r[1] for r in b["rows"]}
            b["rows"] += [[n, lab, MARK] for lab in labels] + [[n, "Marker branch", MARK]]
        for s in dept.get("segments") or []:
            width = len(s["rows"][0][2]) if s["rows"] else len(s.get("columns") or [])
            s["rows"] += [[n, r[1], [MARK] * width] for r in s["rows"]] + [[n, "Marker row", [MARK] * width]]
    return d


@pytest.fixture
def sample():
    d = json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    d["default"] = {"from": len(d["month_keys"]) - 1, "to": len(d["month_keys"]) - 1, "compare": "prev"}
    return d


def test_a_later_month_never_reaches_the_page(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    month = sample["months_full"][b]
    base = render(tmp_path, sample)
    later = render(tmp_path, with_month_after(sample), b)
    assert later["html"] == base["html"] and later["hidden"] == base["hidden"]
    html = later["html"]
    for text in ("December 2026", "Dec 2026", "Dec 26", "Marker", "77,77,777", "7777777", "₹77.8 L"):
        assert text not in html, text
    # every section header names the report month and its days
    assert month in html and re.search(r"\(1–3[01] [A-Z][a-z]{2}\)", base["label"])


def test_an_empty_block_shows_one_line_and_is_listed(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    name = sample["months_full"][b]
    d = copy.deepcopy(sample)
    store = next(x for x in d["depts"] if x["name"].startswith("Store"))
    blk = next(k.get("block") for k in store["kpis"] if not k.get("headline") and k.get("block") == "Follow-ups")
    for k in store["kpis"]:
        if k.get("block") == blk and not k.get("headline"):
            for key in ("values", "num", "den"):
                if isinstance(k.get(key), list):
                    k[key][b] = None
    for s in store.get("segments") or []:
        if s.get("block") == blk:
            s["rows"] = [r for r in s["rows"] if r[0] != b]
    out = render(tmp_path, d)
    assert f"No {name} data" in out["html"]
    assert any(h.endswith(" / Follow-ups") or "Follow" in h for h in out["hidden"])
    assert out["hidden"] == hidden_blocks(d, b)                 # the run prints the same list


def test_the_run_and_the_page_hide_the_same_blocks(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    assert render(tmp_path, sample)["hidden"] == hidden_blocks(sample, b)
