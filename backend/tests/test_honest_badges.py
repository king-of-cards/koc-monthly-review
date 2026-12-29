"""✓ Matches Power BI only for numbers confirmed independently: a saved hand reading of the same query,
a different measure that agrees, or a ratio of two ✓ numbers. Same-query live checks are technical."""
import copy
import json
from pathlib import Path

import pytest

from koc_review import main as cli
from koc_review.analysis.dashboard import build_dashboard_data
from koc_review.config import load_config
from koc_review.delivery.confirm import rows_to_confirm
from koc_review.powerbi.fetch import check_status, checked_summary, to_verify_markdown
from koc_review.powerbi.readings import READINGS_FILE, find_kpi, load_readings, query_sha

from test_powerbi_fetch import fetched, kpi, write_cfg  # noqa: F401  (pytest fixture)


# ---------- the fixture guards every ✓ ----------
def test_every_saved_reading_still_matches_its_query():
    """Fails when the query of a number that has a hand reading changes: read it again with
    `python -m koc_review checks add` (which saves the new fingerprint)."""
    cfg = load_config()
    readings = load_readings(READINGS_FILE)
    assert readings, "the readings file is empty"
    for r in readings:
        d, k = find_kpi(cfg, r["kpi"])
        assert r["dept"] == d.name, r
        assert query_sha(k, d) == r["query_sha"], (
            f"{k.name}: its query changed since the hand reading of {r['read_on']}; read the number off the report "
            f"again and save it with: python -m koc_review checks add --kpi {k.key} --month {r['period'][:7]} ...")


def test_a_changed_query_changes_the_fingerprint():
    cfg = load_config()
    d, k = find_kpi(cfg, "store_walkins")
    before = query_sha(k, d)
    k2 = copy.deepcopy(k)
    k2.measure = "Gross walkins (new)"
    assert query_sha(k2, d) != before
    k3 = copy.deepcopy(k)
    k3.date_column = "Other[Date]"
    assert query_sha(k3, d) != before
    _, conv = find_kpi(cfg, "store_conversion_rate")          # a ratio's fingerprint follows its parts
    d.kpis = [k2 if x.key == "store_walkins" else x for x in d.kpis]
    assert query_sha(conv, d) != query_sha(*reversed(find_kpi(load_config(), "store_conversion_rate")))


# ---------- the rule ----------
def _status(result, readings):
    return check_status(result, readings)


def _reading(result, name, value, sha=None):
    k = kpi(result, name)
    return {"kpi": k["key"], "dept": "Shop", "period": "2026-11", "value": value, "source": "Main / card",
            "read_on": "2026-12-24", "query_sha": sha or k["query_sha"]}


def test_a_same_query_check_is_technical_and_earns_no_tick(fetched):
    result, _ = fetched
    kpi(result, "Orders")["checks"] = [{"label": "Orders card", "measure": "Total Orders",
                                        "theirs": {"2026-11": 130}, "same_query": True}]
    kpi(result, "Orders")["verified"] = True                    # ☑ alone no longer counts either
    st = _status(result, [])
    assert not st[("Shop", "orders")]["checked"]
    assert st[("Shop", "orders")]["why"].startswith("only a technical check")
    md = to_verify_markdown(result)
    assert "| Orders | Orders card | technical check | Nov 2026 | 130 | 130 | match (same query as ours) |" in md
    assert checked_summary(st)[0] == 0


def test_a_saved_reading_earns_the_tick_while_the_query_is_the_same(fetched):
    result, _ = fetched
    st = _status(result, [_reading(result, "Orders", 130)])
    assert st[("Shop", "orders")]["checked"]
    assert st[("Shop", "orders")]["basis"].startswith("hand reading on the Power BI report (Main / card, read 2026-12-24): 130")
    stale = _status(result, [_reading(result, "Orders", 130, sha="000000000000")])
    assert not stale[("Shop", "orders")]["checked"]
    assert stale[("Shop", "orders")]["recheck"] == ("Needs re-check: Power BI showed 130 when read on 24 Dec 2026, "
                                                    "but how we count this number has changed since")
    result["readings"] = [_reading(result, "Orders", 100)]     # the data moved since: same query, but no ✓
    md = to_verify_markdown(result)
    assert "## Hand readings (independent confirmation)" in md
    assert "| Shop report | Orders | Nov 2026 | 100 | Main / card | 2026-12-24 | same | 130 | **⚠ Needs re-check** (now − read = +30; over 5%)" in md
    moved = check_status(result)[("Shop", "orders")]
    assert not moved["checked"]
    assert moved["recheck"] == "Needs re-check: Power BI showed 100 when read on 24 Dec 2026, now 130"


def test_a_different_measure_that_agrees_earns_the_tick_and_one_that_disagrees_removes_it(fetched):
    result, _ = fetched
    kpi(result, "Flat")["checks"] = [{"label": "Other measure", "measure": "X", "theirs": {"2026-11": 7},
                                      "same_query": False}]
    assert _status(result, [])[("Shop", "flat")]["checked"]
    kpi(result, "Flat")["checks"][0]["theirs"] = {"2026-11": 9}
    st = _status(result, [_reading(result, "Flat", 7)])         # a reading can't outvote a disagreeing measure
    assert not st[("Shop", "flat")]["checked"] and st[("Shop", "flat")]["why"].startswith("differs from")


def test_dashboard_count_and_workbook_use_the_rule(tmp_path, fetched):
    result, _ = fetched
    result["readings"] = [_reading(result, "Orders", 130), _reading(result, "Delivered", 117)]
    data = build_dashboard_data(result, write_cfg(tmp_path), with_feedback=False)
    assert data["checked"] == [2, 8]                            # Orders, and Delivered % (both parts read)
    ks = {k["name"]: k for d in data["depts"] for k in d["kpis"]}
    assert ks["Delivered %"]["basis"] == "worked out from Delivered and Orders, both match Power BI"
    rows = rows_to_confirm(data)
    listed = {r[0] for rs in rows.values() for r in rs}
    assert listed == {name for name, k in ks.items() if not k["checked"]}     # every ⚠ number
    assert "Orders" not in listed


# ---------- python -m koc_review checks add ----------
@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    fetch_dir = tmp_path / "out" / "fetch"
    fetch_dir.mkdir(parents=True)
    (fetch_dir / "2026-11.json").write_text(json.dumps({"months": ["2026-10", "2026-11"], "departments": [
        {"name": "Store Sales", "kpis": [{"key": "store_budget_won", "format": "currency",
                                                "values": [7000000, 8082080]}]}]}), encoding="utf-8")
    monkeypatch.setattr(cli, "OUTPUT_DIR", tmp_path / "out")
    return tmp_path / "readings.json"


def test_checks_add_saves_a_reading_that_turns_the_number_ticked(cli_env, capsys):
    rc = cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "8082080",
                   "--source", "Over view / Conversion over view (Converted Budget)", "--file", str(cli_env)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "-> match" in out and "Saved to" in out
    (r,) = load_readings(cli_env)
    d, k = find_kpi(load_config(), "store_budget_won")
    assert r["kpi"] == "store_budget_won" and r["value"] == 8082080 and r["query_sha"] == query_sha(k, d)
    assert r["source"] == "Over view / Conversion over view (Converted Budget)"
    # saving the same reading again replaces it
    cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "8082080",
              "--source", "Over view / Conversion over view (Converted Budget)", "--file", str(cli_env)])
    assert len(load_readings(cli_env)) == 1
    cli.main(["checks", "list", "--file", str(cli_env)])
    assert "counts" in capsys.readouterr().out


def test_checks_add_refuses_a_reading_that_disagrees(cli_env, capsys):
    rc = cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "9000000",
                   "--source", "x", "--file", str(cli_env)])
    assert rc == 1 and not cli_env.exists()
    assert "Not saved" in capsys.readouterr().err
    assert cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "9000000",
                     "--source", "x", "--force", "--file", str(cli_env)]) == 0
    assert cli.main(["checks", "add", "--kpi", "nope", "--month", "2026-11", "--value", "1", "--source", "x",
                     "--file", str(cli_env)]) == 2
    assert cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "Nov", "--value", "1",
                     "--source", "x", "--file", str(cli_env)]) == 2


def test_checks_add_records_the_day_it_was_read_and_its_help_prints(cli_env, capsys):
    rc = cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "8.08e6",
                   "--source", "Main Dashboard / card", "--read-on", "2026-12-26", "--file", str(cli_env)])
    assert rc == 0 and "within" in capsys.readouterr().out          # a rounded card within ±0.5%
    (r,) = load_readings(cli_env)
    assert r["read_on"] == "2026-12-26"
    assert cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "8082080",
                     "--source", "x", "--read-on", "26 Dec", "--file", str(cli_env)]) == 2
    assert cli.main(["checks", "add", "--kpi", "store_budget_won", "--month", "2026-11", "--value", "8082080",
                     "--source", "x", "--read-on", "2999-01-01", "--file", str(cli_env)]) == 2
    with pytest.raises(SystemExit):
        cli.main(["checks", "add", "--help"])
    out = capsys.readouterr().out
    assert "a % as a fraction" in out and "option_strings" not in out
