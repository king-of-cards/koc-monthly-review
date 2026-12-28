"""Plain sentences (needs node): say.js writes the same sentences as analysis/say.py; every number in a
sentence is one the page shows for that month and comparison; the writing rules (no semicolons, at most 30
words, no "Name:" openings, no jargon); the "No comparison" page; the template checks in kpis.yaml."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.analysis.say import compare_sentence, fmt_read, only_sentence, per100, change_text, summary_sentence
from koc_review.config import load_config
from koc_review.feedback import ai
from koc_review.feedback.rules import build_feedback
from koc_review.paths import CONFIG_FILE, REPO_DIR, SAMPLE_DATA_FILE

NODE = shutil.which("node")
SRC = REPO_DIR / "frontend" / "src"
RUNNER = Path(__file__).parent / "js" / "plain.mjs"
RENDER = Path(__file__).parent / "js" / "render.mjs"
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")

NUMBERS = [None, 0, 0.004, 0.0449, 0.05, 0.095, 0.0951, 0.4449, 0.445, 0.5, 0.999, 1, 1.25, 5.55, 5.65, 9.95, 12.5,
           99.94, 99.95, 100, 999.5, 1234, 12_345.5, 99_949, 99_950, 99_999, 100_000, 8_394_938, 9_994_999,
           9_995_000, 14_500_000, 123_456_789, -0.0449, -1234, -8_394_938, -0.3]


@pytest.fixture(scope="module")
def sample():
    return json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))


def cases_for(d):
    last = len(d["month_keys"]) - 1
    return [[last, "prev"], [last, "ly"], [last, "none"], [last, f"m:{last - 3}"], [last - 1, "prev"],
            [last - 6, "ly"], [last - 6, "none"], [1, "prev"], [0, "prev"], [0, "none"]]


@pytest.fixture(scope="module")
def js(sample, tmp_path_factory):
    if NODE is None:
        pytest.skip("node not installed")
    tmp = tmp_path_factory.mktemp("plain")
    (tmp / "data.json").write_text(json.dumps(sample), encoding="utf-8")
    (tmp / "cases.json").write_text(json.dumps(cases_for(sample)), encoding="utf-8")
    (tmp / "nums.json").write_text(json.dumps(NUMBERS), encoding="utf-8")
    out = subprocess.run([NODE, str(RUNNER), str(SRC), str(tmp / "data.json"), str(tmp / "cases.json"),
                          str(tmp / "nums.json")], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def parse(cmp):
    if cmp.startswith("m:"):
        j = int(cmp[2:])
        return "custom", (j, j)
    return cmp, None


def base_index(b, cmp):
    mode, custom = parse(cmp)
    i = {"prev": b - 1, "ly": b - 12, "none": -1}.get(mode, custom[0] if custom else -1)
    return i if i >= 0 else None


# ---------- 1. Python and JS write the same ----------
@needs_node
def test_fmt_per100_and_change_agree_with_say_js(js):
    for row in js["fmts"]:
        v = row["v"]
        for f, text in row["f"].items():
            assert fmt_read(v, f) == text, (v, f)
        assert per100(v) == row["per100"], v
        if v is not None:
            assert change_text(v) == row["change"], v


@needs_node
def test_every_sentence_is_the_same_in_python_and_js(sample, js):
    for (b, cmp), got in zip(cases_for(sample), js["cases"]):
        mode, custom = parse(cmp)
        res = analyze_period(sample, b, b, mode, custom)
        only = analyze_period(sample, b, b, "none")
        i = base_index(b, cmp)
        py = [{"key": k["key"], "compare": compare_sentence(k, r, b, sample["months_full"], i),
               "only": only_sentence(k, ro, b, sample["months_full"])}
              for d, rd, od in zip(sample["depts"], res["depts"], only["depts"])
              for k, r, ro in zip(d["kpis"], rd["kpis"], od["kpis"])]
        assert py == got["lines"], (b, cmp)
        assert summary_sentence(res["summary"], None if mode == "none" else "X") == got["summary"]


# ---------- 2. every number in a sentence is one its card shows ----------
NUM = re.compile(r"₹?\d+(?:,\d+)*(?:\.\d+)?(?: (?:L|Cr)\b)?%?")


def tokens(text):
    """The numbers in a text, leaving out years, 'out of every 100' and month counts ('in 6 months')."""
    out = []
    for m in NUM.finditer(text):
        t, after = m.group(), text[m.end():m.end() + 8]
        if re.fullmatch(r"20\d\d", t) or (t in ("100", "₹100") and text[:m.start()].endswith("every ")) \
                or re.match(r" months?\b", after):
            continue
        out.append(t)
    return out


def allowed(displayed, data):
    ok = {t for v in displayed for t in tokens(str(v))} | {str(v) for v in displayed}
    ok |= {t.lstrip("₹") for t in list(ok)}
    for n in data.get("notices") or []:
        ok |= set(tokens(n["text"]))
    return ok


def sentences_of(fb):
    """Every sentence the feedback shows, both versions."""
    out = list(fb["in_30_seconds"]) + list(fb["went_well"]) + [x["text"] for x in fb["needs_work"]]
    out += [x["action"] for x in fb["needs_work"]] + list(fb["data_to_fix"])
    for sec in fb["sections"].values():
        out += sec["went_well"] + [x["text"] for x in sec["needs_work"]] + sec["data_to_fix"] + sec.get("notes", [])
    only = fb["this_month_only"]
    out += only["in_30_seconds"]
    for sec in only["sections"].values():
        out += sec["this_month"] + sec.get("notes", [])
    return out


@needs_node
def test_every_number_in_every_sentence_is_a_displayed_value(sample, js):
    checked = 0
    for (b, cmp), got in zip(cases_for(sample), js["cases"]):
        ok = allowed(got["displayed"], sample)
        mode, custom = parse(cmp)
        texts = [x["compare"] for x in got["lines"]] + [x["only"] for x in got["lines"]] + [got["summary"]]
        if mode != "none":
            texts += sentences_of(build_feedback(sample, analyze_period(sample, b, b, mode, custom)))
        for text in texts:
            for t in tokens(text):
                assert t in ok, f"{t!r} in {text!r} is not shown on the page for month {b} / {cmp}"
                checked += 1
    assert checked > 500


def test_tokens_skip_years_every_100_and_month_counts():
    assert tokens("44 out of every 100, the highest in 25 months, since May 2026, ₹84.7 L and ₹1.45 Cr.") == \
        ["44", "₹84.7 L", "₹1.45 Cr"]
    assert tokens("1,132 people. 5.6 days. 46%.") == ["1,132", "5.6", "46%"]


# ---------- 3. the writing rules ----------
SPLIT = re.compile(r"(?<=[.!?])\s+")


def style_problems(text, names):
    bad = []
    for s in SPLIT.split(text.strip()):
        if ";" in s:
            bad.append(f"semicolon: {s}")
        if len(s.split(" · ", 1)[-1].split()) > ai.MAX_WORDS:      # the "Department · " label isn't counted
            bad.append(f"over {ai.MAX_WORDS} words: {s}")
        if any(re.match(re.escape(n) + r"\s*:", s.split(" · ")[-1]) for n in names):
            bad.append(f"starts with a name and a colon: {s}")
        # brackets only in the follow-on list ("Because of that, orders (539) ... also fell.") and for the
        # comparison month in Data to fix ("46 orders are still missing from POS (62 in October).")
        rest = re.sub(r"\((?:₹?[\d.,]+(?: L| Cr)?%?) in [A-Z][a-z]+(?: \d{4})?\)", "", s)
        # and a together group's "(7,016 times, down from 7,489)"
        rest = re.sub(r"\(₹?[\d.,]+(?: L| Cr)?%?(?: [a-z]+)?, (?:up|down) from ₹?[\d.,]+(?: L| Cr)?%?\)", "", rest)
        if re.search(r"\(\s*[-+▲▼]?\d", rest) and not re.match(r"(?:.* · )?(?:Because of that|So did)\b", s):
            bad.append(f"number in brackets: {s}")
    return bad


@needs_node
def test_card_and_feedback_sentences_follow_the_writing_rules(sample, js):
    names = [k["name"] for d in sample["depts"] for k in d["kpis"]]
    b = len(sample["month_keys"]) - 1
    for got in js["cases"]:
        for x in got["lines"]:
            assert style_problems(x["compare"], names) == [] and style_problems(x["only"], names) == []
    res = analyze_period(sample, b, b, "prev")
    fb = build_feedback(sample, res)
    for s in sentences_of(fb):
        assert style_problems(s, names) == [], s
    assert ai.banned_words(fb, ai.build_input(sample, res)) == []


def test_every_headline_number_has_hand_written_sentences():
    cfg = load_config(CONFIG_FILE)
    heads = [k for d in cfg.departments for k in d.kpis if k.headline]
    assert len(heads) >= 30
    for k in heads:
        assert set(k.say) >= {"up", "down", "same", "only"} and k.meaning, k.name
        for kind, tpl in k.say.items():
            assert not tpl.startswith("{Name}") and ";" not in tpl, (k.name, kind)


# ---------- 4. "No comparison" ----------
@needs_node
def test_the_no_comparison_page_has_no_colours_or_changes(sample, tmp_path):
    d = dict(sample)
    last = len(d["month_keys"]) - 1
    d["default"] = {"from": last, "to": last, "compare": "prev"}
    f = tmp_path / "data.json"
    f.write_text(json.dumps(d), encoding="utf-8")

    def page(cmp):
        out = subprocess.run([NODE, str(RENDER), str(SRC / "views.js"), str(f), json.dumps({"month": last, "compare": cmp})],
                             capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(out.stdout)
    on, off = page("prev"), page("none")
    assert 'class="pill' in on["html"] and 'class="hl good"' in on["html"]
    html = off["html"]
    for bit in ('class="pill', 'class="chg', 'class="hl good"', 'class="hl bad"', " · almost", " · no change", "▲", "▼", "Better", "Worse", "got better", "got worse",
                "up from", "down from", "Compared with"):
        assert bit not in html, bit
    assert off["compare"] is None
    assert "with no comparison" in html and "This month only" in html
    assert 'data-pick="none"' in on["cal_compare"] and "No comparison" in on["cal_compare"]
    assert 'class="mini' in html or "<svg" in html          # the 6-month bars stay


def test_rules_write_both_versions_and_the_only_version_never_compares(sample):
    last = len(sample["month_keys"]) - 1
    fb = build_feedback(sample, analyze_period(sample, last, last, "prev"))
    only = fb["this_month_only"]
    assert only["in_30_seconds"] and any(s["this_month"] for s in only["sections"].values())
    words = re.compile(r"\b(up from|down from|than|compared|better|worse|rose|fell|more|fewer|less)\b", re.I)
    texts = only["in_30_seconds"] + only["data_to_fix"]
    texts += [x for sec in only["sections"].values() for x in sec["this_month"] + sec["data_to_fix"]]
    for s in texts:
        assert not words.search(s), s
    assert len(only["data_to_fix"]) == len(fb["data_to_fix"])          # the same items, said without a month


# ---------- 5. template checks ----------
@pytest.mark.parametrize("extra, err", [
    ("say_up: 'Sales went up to {value}; good.'", "semicolon"),
    ("say_up: 'Sales went up to {amount}.'", "unknown placeholder(s) amount"),
    ("say_only: 'Sales were {value}, up from {base}.'", "say_only uses unknown placeholder(s) base"),
    ("say_down: '{per100} out of every 100.'", "for % numbers only"),
    ("say_same: '{num} of {den}.'", "for ratio numbers only"),
])
def test_bad_templates_are_refused(tmp_path, extra, err):
    p = tmp_path / "k.yaml"
    p.write_text(f"""departments:
- name: D
  report: R
  date_column: "T[Date]"
  kpis:
  - name: A
    key: a
    page: P
    measure: M
    format: currency
    {extra}
""", encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(err)):
        load_config(p)


def test_missing_templates_fall_back_to_ones_made_from_the_direction():
    from koc_review.analysis.say import template
    k = {"name": "Leads", "dir": "higher", "say": {"up": "More leads came in: {value}."}}
    assert template(k, "up") == "More leads came in: {value}."
    assert template(k, "down") == "{Name} went down to {value} in {month}, from {base} in {base_month}."
    assert template(k, "only") == "In {month}, {name} came to {value}."


def test_names_inside_a_sentence_keep_proper_nouns_and_acronyms():
    from koc_review.analysis.say import say_name
    names = {"Orders delivered %": "orders delivered", "Walk-ins": "walk-ins", "POS orders": "POS orders",
             "WhatsApp messages delivered": "WhatsApp messages delivered",
             "Google listing → walk-in": "Google listing → walk-in", "Amazon cancelled orders": "Amazon cancelled orders"}
    for name, want in names.items():
        assert say_name({"name": name}) == want


def test_placeholder_labels_never_win_a_ranking():
    from koc_review.analysis.store import _ranked
    seg = {"rank_by": "rate", "rank_min": ["walkins", 10]}
    rows = [{"key": "NA", "rate": 0.1, "walkins": 50}, {"key": "Google", "rate": 0.5, "walkins": 40},
            {"key": "Walk-by", "rate": 0.3, "walkins": 30}, {"key": "(blank)", "rate": 0.9, "walkins": 99}]
    assert [r["key"] for r in _ranked(seg, rows)] == ["Google", "Walk-by"]


def test_an_ai_line_in_rupee_shares_counts_as_a_mention(sample):
    last = len(sample["month_keys"]) - 1
    fb = build_feedback(sample, analyze_period(sample, last, last, "prev"), with_mentions=True)
    forms = [f for _, fs in fb["_mentions"]["went_well"] + fb["_mentions"]["needs_work"] for f in fs]
    assert any(f.endswith("out of every ₹100") for f in forms)


def test_because_of_that_only_follows_a_cause_group_in_the_real_config(sample):
    from koc_review.feedback.rules import Ctx
    for b in range(len(sample["month_keys"]) - 6, len(sample["month_keys"])):
        res = analyze_period(sample, b, b, "prev")
        ctx = Ctx(sample, res)
        causes = []
        for d, rd in zip(sample["depts"], res["depts"]):
            by_key = {k["key"]: (k, r) for k, r in zip(d["kpis"], rd["kpis"])}
            causes += [ctx.sentence(*by_key[g["cause"]]) for g in d.get("follow_on") or []
                       if g.get("type", "cause") == "cause" and g["cause"] in by_key]
        for text in sentences_of(build_feedback(sample, res)):
            if "Because of that" in text:
                assert any(text.split(" · ")[-1].startswith(c) for c in causes), text
