"""The Month and Compare with calendar pickers (needs node): no <select> anywhere for month or compare, the
tiles that can and can't be picked, the "so far" tag, the year arrows' limits, the quick compare buttons,
ARIA labels, and the print sentence."""
import copy
import json
import re
import subprocess

import pytest

from koc_review.paths import REPO_DIR

from test_render_month import NODE, RUNNER, VIEWS, render, sample  # noqa: F401  (sample is a fixture)

pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")
SRC = REPO_DIR / "frontend" / "src"


def tiles(html):
    """Every month tile: {cls, i, disabled, selected, label}."""
    out = []
    for m in re.finditer(r'<button type="button" class="cal-t([^"]*)"([^>]*)>', html):
        a = m.group(2)
        out.append({"cls": m.group(1).split(), "i": re.search(r'data-i="([^"]*)"', a).group(1),
                    "disabled": " disabled" in a, "selected": 'aria-selected="true"' in a,
                    "label": re.search(r'aria-label="([^"]*)"', a).group(1)})
    return out


def render_year(tmp_path, data, month, year):
    f = tmp_path / "y.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    args = [NODE, str(RUNNER), str(VIEWS), str(f), json.dumps({"month": month, "year": year})]
    return json.loads(subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True).stdout)


def without_month(data, i):
    d = copy.deepcopy(data)
    for dept in d["depts"]:
        for k in dept["kpis"]:
            for key in ("values", "num", "den"):
                if isinstance(k.get(key), list):
                    k[key][i] = None
    return d


def test_no_select_for_month_or_compare_anywhere(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    for month, compare in ((None, None), (b, "ly"), (b - 3, "prev"), (b, f"m:{b - 5}")):
        out = render(tmp_path, sample, month, compare)
        for html in (out["html"], out["cal_month"], out["cal_compare"]):
            assert "<select" not in html and "<option" not in html
        assert 'id="calMonth"' in out["html"] and 'id="calCompare"' in out["html"]
    for f in ("views.js", "main.js"):
        code = (SRC / f).read_text(encoding="utf-8")
        assert "<select" not in code and "selMonth" not in code and "selCompare" not in code, f
    dist = REPO_DIR / "frontend" / "dist" / "index.html"
    if dist.exists():
        built = dist.read_text(encoding="utf-8")
        assert "<select" not in built and "selMonth" not in built and "calMonth" in built


def test_the_bar_shows_two_calendar_buttons_and_the_sentence(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    out = render(tmp_path, sample)
    mn, cn = sample["months_full"][b], sample["months_full"][b - 1]
    assert f">📅 {mn}</button>" in out["html"] and f">vs 📅 {cn}</button>" in out["html"]
    assert f'<div class="pick-now">Showing {mn} compared with {cn}</div>' in out["html"]
    assert f'<div class="pick-print">{mn} compared with {cn}</div>' in out["html"]        # print / PDF
    assert 'aria-haspopup="dialog" aria-expanded="false"' in out["html"]


def test_month_calendar_tiles(sample, tmp_path):
    out = render(tmp_path, sample)                               # November 2026
    t = tiles(out["cal_month"])
    assert len(t) == 12 and 'class="cal-grid" role="grid"' in out["cal_month"]
    assert t[10]["cls"] == ["sel"] and t[10]["selected"] and t[10]["label"] == "November 2026, selected"
    assert t[11]["disabled"] and t[11]["label"] == "December 2026, future month, not available"
    assert all(not x["disabled"] and not x["selected"] for x in t[:10])
    assert out["years"] == {"first": 2024, "last": 2026}
    assert 'aria-label="Next year, 2027" disabled' in out["cal_month"]
    assert 'aria-label="Previous year, 2025">' in out["cal_month"]


def test_the_arrows_stop_at_the_first_year_with_data(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    out = render_year(tmp_path, sample, b, 2024)
    t = tiles(out["cal_month"])
    assert all(x["disabled"] and "no data" in x["label"] for x in t[:10])    # the data starts Nov 2024
    assert not t[10]["disabled"] and not t[11]["disabled"]
    assert 'aria-label="Previous year, 2023" disabled' in out["cal_month"]
    assert 'data-year="2024"' in render_year(tmp_path, sample, b, 2019)["cal_month"]   # clamped


def test_months_without_data_are_greyed_out(sample, tmp_path):
    d = without_month(sample, sample["month_keys"].index("2026-03"))
    t = tiles(render(tmp_path, d)["cal_month"])
    assert t[2]["disabled"] and t[2]["label"] == "March 2026, no data, not available"
    t = tiles(render(tmp_path, d)["cal_compare"])
    assert t[2]["disabled"] and not t[3]["disabled"]


def test_the_current_month_so_far_has_a_tag(sample, tmp_path):
    d = copy.deepcopy(sample)
    d["so_far"] = {"month": "2026-12", "name": "December 2026", "range": "1–24 Dec", "prev_name": "November 2026",
                   "prev_range": "1–24 Nov", "as_of": "24 Dec 2026", "values": {}}
    out = render(tmp_path, d)
    dec = tiles(out["cal_month"])[11]
    assert not dec["disabled"] and dec["i"] == "sofar" and dec["label"] == "December 2026 so far"
    assert '<span class="sofar-tag">so far</span></button>' in out["cal_month"]
    # the compare calendar never offers the incomplete month
    assert tiles(out["cal_compare"])[11]["disabled"]


def test_compare_calendar(sample, tmp_path):
    b = len(sample["month_keys"]) - 1                            # November 2026, vs October by default
    html = render(tmp_path, sample)["cal_compare"]
    assert 'data-pick="prev" aria-pressed="true">Last month <small>October 2026</small>' in html
    assert 'data-pick="ly" aria-pressed="false">Same month last year <small>November 2025</small>' in html
    t = tiles(html)
    assert t[9]["cls"] == ["cmp"] and t[9]["selected"] and t[9]["label"] == "October 2026, compared with"
    assert t[10]["cls"] == ["ref"] and t[10]["disabled"]
    assert t[10]["label"] == "November 2026, the selected month, not available"
    assert t[11]["disabled"] and all(not x["disabled"] for x in t[:10])      # only months before November
    # a chosen month: filled with the second colour, no quick button pressed
    out = render(tmp_path, sample, b, f"m:{b - 5}")
    t = tiles(out["cal_compare"])
    assert t[5]["cls"] == ["cmp"] and t[9]["cls"] == [] and 'aria-pressed="true"' not in out["cal_compare"]
    assert out["compare"] == "June 2026"
    # same month last year
    out = render(tmp_path, sample, b, "ly")
    assert 'data-pick="ly" aria-pressed="true"' in out["cal_compare"] and out["compare"] == "November 2025"
    assert 'data-year="2025"' in out["cal_compare"] and tiles(out["cal_compare"])[10]["cls"] == ["cmp"]
    # ... with no data: disabled, and the page falls back to last month
    out = render(tmp_path, without_month(sample, b - 12), b, "ly")
    assert 'data-pick="ly" aria-pressed="false" disabled aria-disabled="true"' in out["cal_compare"]
    assert "– no data" in out["cal_compare"] and out["compare"] == "October 2026"


def test_an_invalid_compare_month_resets_to_last_month(sample, tmp_path):
    b = len(sample["month_keys"]) - 1
    out = render(tmp_path, sample, b - 6, f"m:{b - 2}")          # the compare month is after the new month
    assert out["label"].startswith(sample["months_full"][b - 6])
    assert out["compare"] == sample["months_full"][b - 7]
    assert 'data-pick="prev" aria-pressed="true"' in out["cal_compare"]


def test_main_js_wires_hover_keys_and_closing():
    js = (SRC / "main.js").read_text(encoding="utf-8")
    for needle in ('"pointerover"', '"pointerout"', '"Escape"', "ArrowLeft", "ArrowDown", "max-width: 639px",
                   "normalizeCompare(", "closeCal(", "render()", "__kocSelect"):
        assert needle in js, needle
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert "639px" in css and "pick-print" in css and "@media print" in css
