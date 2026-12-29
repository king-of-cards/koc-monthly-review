"""The dashboard page (needs node): strictly one month – a month after the report month, full of marker
values, must change nothing on the page; a block with no data for the month shows one line and is listed,
the same list the run prints (analysis/dashboard.py hidden_blocks). The Month / Compare with calendars
recompute the page from the embedded data; the written feedback is the stored one for the month; no
average anywhere ("on average" for a per-parcel figure is fine); numbers that are not judged say More / Less /
Same in grey."""
import copy
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from koc_review.analysis.dashboard import hidden_blocks
from koc_review.analysis.period import analyze_period
from koc_review.analysis.say import summary_sentence
from koc_review.paths import REPO_DIR, SAMPLE_DATA_FILE

NODE = shutil.which("node")
VIEWS = REPO_DIR / "frontend" / "src" / "views.js"
RUNNER = Path(__file__).parent / "js" / "render.mjs"
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")
MARK = 7_777_777.0


def render(tmp_path, data, month=None, compare=None):
    f = tmp_path / "data.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    arg = [] if month is None and compare is None else \
        [str(month) if compare is None else json.dumps({"month": month, "compare": compare})]
    args = [NODE, str(RUNNER), str(VIEWS), str(f)] + arg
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
    # the run date ("Generated 24 Dec 2026", "status as of 24 Dec 2026") is not December data
    html = re.sub(r"(Generated|as of) \d+ Dec 2026", "", later["html"])
    # "How is this counted?" quotes kpis.yaml's fixed notes ("checked Jul–Dec 2026"), not December data
    html = re.sub(r'<details class="how">.*?</details>', "", html, flags=re.S)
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


def fb3(tag):
    return {"format": 3, "source": "rules", "compared_with": "the month before", "in_30_seconds": [f"{tag} in short."],
            "went_well": [f"{tag} went well."], "needs_work": [{"text": f"{tag} needs work.", "action": f"{tag} action."}],
            "data_to_fix": [f"{tag} to fix."], "sections": {}}


def test_the_default_is_the_report_month_against_last_month(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    out = render(tmp_path, sample)
    assert out["compare"] == sample["months_full"][b - 1]
    head = f"{out['label']} · compared with {sample['months_full'][b - 1]}"
    assert out["html"].count(head) >= len(sample["depts"])          # every department header
    assert out["months"][0] == {"value": b, "label": sample["months_full"][b]}
    assert all(m["value"] <= b for m in out["months"])
    labels = [c["label"] for c in out["compares"]]
    assert labels[0] == f"Last month ({sample['months_full'][b - 1]})"
    assert labels[1].startswith("Same month last year")
    assert sample["months_full"][b - 3] in labels


def test_the_pickers_recompute_the_page_from_the_embedded_data(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    j = b - 3                                                     # e.g. November against August
    out = render(tmp_path, sample, b, f"m:{j}")
    html = out["html"]
    assert out["compare"] == sample["months_full"][j]
    assert f"compared with {sample['months_full'][j]}" in html
    res = analyze_period(sample, b, b, "custom", (j, j))
    assert summary_sentence(res["summary"], sample["months_full"][j]) in html      # the whole-company counts
    for rd in res["depts"]:
        if rd["summary"]["judged"]:
            assert summary_sentence(rd["summary"], sample["months_full"][j]) in html, rd["name"]
    assert html != render(tmp_path, sample)["html"]
    # an earlier month: the whole page switches, and nothing after it is read
    m = b - 2
    out = render(tmp_path, sample, m, "prev")
    assert out["label"].startswith(sample["months_full"][m]) and out["compare"] == sample["months_full"][m - 1]
    res = analyze_period(sample, m, m, "prev")
    assert summary_sentence(res["summary"], sample["months_full"][m - 1]) in out["html"]
    assert all(c["value"] != f"m:{m}" and c["value"] != f"m:{b}" for c in out["compares"])
    # last year without data is disabled and falls back to last month
    d = copy.deepcopy(sample)
    for dept in d["depts"]:
        for k in dept["kpis"]:
            for key in ("values", "num", "den"):
                if isinstance(k.get(key), list) and len(k[key]) > b - 12 >= 0:
                    k[key][b - 12] = None
    out = render(tmp_path, d, b, "ly")
    assert out["compares"][1]["disabled"] is True and out["compare"] == sample["months_full"][b - 1]


def test_the_written_feedback_is_the_stored_one_for_the_month(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    d = copy.deepcopy(sample)
    d["fb"] = fb3("Report month") | {"compared_with": sample["months_full"][b - 1]}
    d["feedback_by_month"] = {sample["month_keys"][b - 1]: fb3("Earlier month")}
    html = render(tmp_path, d)["html"]
    assert "Report month in short." in html and "<em class=\"act\">Report month action.</em>" in html
    assert html.index("Report month in short.") < html.index('class="card dept"')     # feedback first
    assert "Written feedback compares" not in html
    html = render(tmp_path, d, b, "ly")["html"]
    assert (f"Written feedback compares {sample['months_full'][b]} with {sample['months_full'][b - 1]}.") in html
    html = render(tmp_path, d, b - 1, "prev")["html"]
    assert "Earlier month in short." in html and "Report month" not in html
    html = render(tmp_path, d, b - 2, "prev")["html"]
    assert f"No written feedback for {sample['months_full'][b - 2]}." in html
    d["feedback_by_month"] = {sample["month_keys"][b - 1]: {"overall_summary": "old format"}}
    assert "old format" not in render(tmp_path, d, b - 1, "prev")["html"]


def test_not_judged_numbers_say_more_less_or_same_in_grey(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    d = copy.deepcopy(sample)
    ship = next(k for dept in d["depts"] for k in dept["kpis"] if k.get("key") == "logistics_shipments")
    assert ship["dir"] == "neutral"
    ship["values"][b - 5:b + 1] = [50, 60, 55, 62, 68, 73]
    html = render(tmp_path, d)["html"]
    tile = html[html.index('<span class="tn">Shipments</span>') - 200:]
    tile = tile[:tile.index("</svg>")]
    assert 'class="tile st-neu"' in tile and '<span class="pill neu"><i></i>More</span>' in tile
    assert f"{sample['months_full'][b - 1].split()[0]}: 68 · 5 more parcels" in tile and "That&#39;s the highest in 6 months." in tile
    assert '<div class="hl neu">We booked more parcels</div>' in tile
    for word in ("Better", "Worse", "neither"):
        assert word not in tile, word


WORDS = re.compile(r"(?<!on )average|usual|3-month|three-month|last 3 months|baseline|attrition|neither good nor bad", re.I)


def test_no_average_anywhere_on_the_page(sample, tmp_path):
    names = sorted({x for dept in sample["depts"] for k in dept["kpis"] for x in (k["name"], k.get("tip") or "", k.get("how") or "",
                                                                              k.get("why") or "", k.get("basis") or "") if x}
                   | {c["name"] for dept in sample["depts"] for s in dept.get("segments") or [] for c in s["columns"]},
                   key=len, reverse=True)
    b = len(sample["month_keys"]) - 1
    for month, cmp in ((None, None), (b, "ly"), (b, f"m:{b - 3}"), (b, "none")):
        html = render(tmp_path, sample, month, cmp)["html"]
        for n in names:
            esc = n.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")
            low = n[:1].lower() + n[1:]          # the name inside a sentence
            html = html.replace(esc, " ").replace(n, " ").replace(low, " ")
        text = re.sub(r"<[^>]+>", " ", html)
        m = WORDS.search(text)
        assert m is None, text[max(0, m.start() - 120):m.end() + 80] if m else ""
