"""Every part of the page, the email and the PDF reads for a manager with no data background: each card
says what happened in plain words (coloured), the number with its unit, what it counts, the comparison
in words, why it matters, what to do (only when worse) and "How is this counted?"; no technical words
outside that detail; every Data to fix line names who fixes it; "Not yet confirmed" says who is asked;
a Help page of at most 8 lines; the PDF is the short version (details closed, store tables appendix)."""
import copy
import json
import re
import html as H
import shutil
import subprocess
from pathlib import Path

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.config import load_config
from koc_review.delivery import email as M
from koc_review.delivery import pdf
from koc_review.feedback.rules import build_feedback, open_item
from koc_review.paths import REPO_DIR, SAMPLE_DATA_FILE

NODE = shutil.which("node")
VIEWS = REPO_DIR / "frontend" / "src" / "views.js"
RUNNER = Path(__file__).parent / "js" / "render.mjs"
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")
TECH = re.compile(r"\b(KPIs?|RTOs?|GMB|conv|Stw|db|POS|measures?|metrics?|baselines?)\b", re.I)


@pytest.fixture(scope="module")
def sample():
    d = json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    b = len(d["month_keys"]) - 1
    d["fb"] = build_feedback(d, analyze_period(d, b, b, "prev"))      # the rules' feedback, Data to fix included
    d["default"] = {"from": b, "to": b, "compare": "prev"}
    return d


def render(tmp_path, data, opts=None):
    f = tmp_path / "data.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    args = [NODE, str(RUNNER), str(VIEWS), str(f)] + ([json.dumps(opts)] if opts else [])
    return json.loads(subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True).stdout)


def words(page: str) -> str:
    """What a reader sees: the text plus tooltips, without "How is this counted?" (the full detail) and
    the data team's page link."""
    page = re.sub(r'<details class="how">.*?</details>', " ", page, flags=re.S)
    tips = " ".join(re.findall(r'(?:title|aria-label)="([^"]*)"', page))
    return H.unescape(re.sub(r"<[^>]+>", " ", page) + " " + tips)


def tech_words(text: str) -> list[str]:
    return sorted({" ".join(text[max(0, m.start() - 40): m.end() + 20].split()) for m in TECH.finditer(text)})


# ---------- no technical words ----------
@needs_node
@pytest.mark.parametrize("compare", ["prev", "none"])
def test_no_technical_words_on_the_page_help_or_print_appendix(sample, tmp_path, compare):
    out = render(tmp_path, sample, {"month": len(sample["month_keys"]) - 1, "compare": compare})
    assert 'class="card appendix"' in out["html"]                            # the printed store tables are checked too
    assert tech_words(words(out["html"])) == []
    assert tech_words(words(out["help"])) == []


def test_no_technical_words_in_the_email(sample):
    b = len(sample["month_keys"]) - 1
    res = analyze_period(sample, b, b, "prev")
    settings = M.MailSettings(host="smtp.example.com", port=587, user="u", password="p", sender="r@example.com",
                              to=["a@example.com"], admin="it@example.com")
    msg = M.build_management_email(sample, res, sample["fb"], settings, None)
    for part in ("html", "plain"):
        text = msg.get_body((part,)).get_content()
        assert tech_words(words(text)) == [], part
        assert "{month}" not in text


def test_department_and_card_names_are_plain():
    cfg = load_config()
    assert "Store Sales" in [d.name for d in cfg.departments]
    for d in cfg.departments:
        assert not TECH.search(d.name), d.name
        for k in d.kpis:
            if not k.hidden:
                assert not TECH.search(k.name), k.name
                for text in (k.tip, k.meaning, k.why_matters, k.action, k.fix_todo, k.say_open):
                    assert not TECH.search(text or ""), (k.name, text)


# ---------- the card ----------
def test_every_headline_number_says_why_it_matters_and_has_a_unit_or_a_formatted_value():
    for d in load_config().departments:
        for k in d.kpis:
            if k.headline:
                assert k.why_matters and k.why_matters.endswith("."), k.name
                assert k.meaning, k.name
                if k.format in ("number", "percent"):
                    assert k.unit, k.name


@needs_node
def test_card_order_and_words(sample, tmp_path):
    d = copy.deepcopy(sample)
    b = len(d["month_keys"]) - 1
    lg = next(x for x in d["depts"] if x["name"] == "Logistics")
    k = next(x for x in lg["kpis"] if x["key"] == "logistics_delivery_days")
    k["values"][b - 1], k["values"][b] = 6.3, 5.6
    k["checked"] = False
    k["confirm_owner"], k["confirm_question"] = "the Logistics head", "5.6 or 5.9 days"
    html = render(tmp_path, d)["html"]
    i = html.index('<span class="tn">Average delivery time</span>')
    tile = html[html.rindex('<div class="tile', 0, i): html.index("</details>", i)]
    order = ['class="tn"', 'class="hl good"', 'class="tv"', 'class="tm"', 'class="tc"', 'class="mini"', 'class="why"',
             '<details class="how"><summary>How is this counted?']
    assert [tile.index(x) for x in order] == sorted(tile.index(x) for x in order)
    assert ">Parcels reached customers faster<" in tile and ">5.6 days<" in tile
    month = d["months_full"][b].split()[0]
    assert f"parcels booked in {month}." in tile                     # {month} filled
    assert f"{d['months_full'][b - 1].split()[0]}: 6.3 days · almost 1 day faster" in tile
    assert "💡 <b>Why it matters:</b> Invitations must reach guests" in tile
    assert "What to do" not in tile                                  # only when worse
    assert 'title="Waiting for the Logistics head to confirm (5.6 or 5.9 days)."' in tile
    assert "⚠ Not yet confirmed" in tile
    k["values"][b] = 7.4                                              # worse: the action shows
    html = render(tmp_path, d)["html"]
    i = html.index('<span class="tn">Average delivery time</span>')
    tile = html[i: html.index("</details>", i)]
    assert 'class="hl bad">Parcels took longer to reach customers<' in tile
    assert "about 1 day slower" in tile and "<b>What to do:</b> Ask the couriers" in tile


@needs_node
def test_percent_cards_say_out_of_every_100(sample, tmp_path):
    d = copy.deepcopy(sample)
    b = len(d["month_keys"]) - 1
    hr = next(x for x in d["depts"] if x["name"] == "HR")
    k = next(x for x in hr["kpis"] if x["key"] == "hr_attrition")
    k["values"][b - 1], k["values"][b] = 0.093, 0.069
    k.pop("num", None), k.pop("den", None)
    html = render(tmp_path, d)["html"]
    i = html.index('<span class="tn">Staff leaving %</span>')
    tile = html[i: html.index("</details>", i)]
    assert ">6.9 out of every 100 staff<" in tile and "· 2.4 fewer out of every 100 staff" in tile
    assert ">Fewer staff left<" in tile


# ---------- Data to fix and Not yet confirmed ----------
def test_every_data_to_fix_item_and_unconfirmed_number_names_who():
    for d in load_config().departments:
        for k in d.kpis:
            if k.notice or (k.housekeeping and not k.hidden):
                assert k.fix_owner, k.name
            if k.housekeeping and not k.hidden:
                assert k.fix_todo, k.name


def test_data_to_fix_lines_start_with_the_owner(sample):
    for line in sample["fb"]["data_to_fix"]:
        owner = line.split(": ", 1)[0]
        assert ": " in line and len(owner.split()) <= 4 and " · " not in owner, line
    k = {"name": "Orders missing from the billing system", "format": "number", "say": {}, "fix_owner": "Store managers",
         "fix_todo": "add the {value} orders missing from the billing system"}
    from koc_review.feedback.rules import Ctx
    d = copy.deepcopy(sample)
    b = len(d["month_keys"]) - 1
    ctx = Ctx(d, analyze_period(d, b, b, "prev"))
    assert open_item(k, {"value": 46, "base": 62, "state": "action"}, ctx) == \
        f"Store managers: add the 46 orders missing from the billing system (62 in {ctx.base_label})."


def test_notices_name_who_fixes_them():
    from koc_review.powerbi.fetch import notices
    cfg = load_config()
    lg = next(d for d in cfg.departments if d.name == "Logistics")
    k = lg.kpi("logistics_rto_not_in_master")
    result = {"months": ["2026-10", "2026-11"], "departments": [{"name": "Logistics", "kpis": [
        {"key": k.key, "name": k.name, "notice": k.notice, "fix_owner": k.fix_owner, "format": "number",
         "values": [0, 1], "notice_detail": "LR …0854 (booked 4 Nov)"}]}]}
    (got,) = notices(result)
    assert got["text"] == "Logistics team: add parcel LR …0854 (booked 4 Nov) to the shipment sheet."


# ---------- help and print ----------
@needs_node
def test_help_has_at_most_8_plain_lines(sample, tmp_path):
    out = render(tmp_path, sample)
    lines = re.findall(r"<li>(.*?)</li>", out["help"], flags=re.S)
    assert 1 <= len(lines) <= 8
    text = words(out["help"])
    for must in ("Better", "About the same", "Worse", "No comparison", "Data since", "Not yet confirmed",
                 "Data to fix", "last complete month"):
        assert must in text, must
    assert 'data-go="help"' in out["html"]


def test_print_is_the_short_version():
    css = (REPO_DIR / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    printing = css[css.index("@media print"):]
    assert "details.more,details.how" in printing and ".appendix{display:block" in printing
    assert "d.open = true" not in pdf.PREPARE_JS                     # nothing is opened for the PDF
    main = (REPO_DIR / "frontend" / "src" / "main.js").read_text(encoding="utf-8")
    assert "x.open = true" not in main
