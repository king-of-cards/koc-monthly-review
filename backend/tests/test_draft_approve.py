"""Draft -> review -> approve: a sync only ever makes a draft (never published, DRAFT banner on the page
and PDF); `approve` locks one run per month, renders the final report without the banner, rebuilds the
site with approved months only and publishes it; an approved month can't be synced again without
--reopen; `publish` refuses drafts; `status` lists every month."""
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.delivery import db as DB
from koc_review.delivery import history as H
from koc_review.delivery import run as R
from koc_review.delivery.approve import REFUSED, approve_month, latest_refresh, parse_time
from koc_review.delivery.site import build_site
from koc_review.render.dashboard import PLACEHOLDER

from test_friendly_cards import needs_node, render, sample  # noqa: F401  (pytest fixture)
from test_history import data as small_data
from test_powerbi_fetch import fetched, write_cfg  # noqa: F401  (pytest fixture)
from test_storage_publish import ENV, SECRET_TOKEN, FakeCloudflare, fake_pdf, one_run

CF = {"PUBLISH": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": "acc", "CLOUDFLARE_API_TOKEN": SECRET_TOKEN,
      "PUBLIC_BASE_URL": "https://reports.example.in"}


@pytest.fixture
def env(tmp_path, fetched):
    result, _ = fetched
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head><title>KOC Monthly Review</title></head><body>{PLACEHOLDER}</body></html>",
                   encoding="utf-8")
    calls = []

    def fetcher(month, cfg):
        calls.append(month)
        r = json.loads(json.dumps(result))
        r["power_bi"] = {"datasets": ["ds1"], "refreshed_at": "2026-12-01T02:00:00Z", "errors": []}
        return r
    out = tmp_path / "output"
    refetched = []

    def refetch(month):                                              # what Power BI says at approve time
        refetched.append(month)
        return json.loads(json.dumps(result))
    return {"refetch": refetch, "refetched": refetched, "result": result, "out": out, "tpl": tpl, "cfg": write_cfg(tmp_path), "fetcher": fetcher, "calls": calls,
            "db": out / "history" / "koc_review.db"}


def sync(e, extra_env=None, session=None, **kw):
    session = session or FakeCloudflare()
    return R.run_monthly("2026-11", no_email=True, out_dir=e["out"], template=e["tpl"], config=e["cfg"],
                         env=ENV | CF | (extra_env or {}), fetcher=e["fetcher"], publish_session=session,
                         make_pdf=fake_pdf, **kw)


def approve(e, session=None, said=None, **kw):
    said = [] if said is None else said
    session = session or FakeCloudflare()                            # never the real Cloudflare
    kw = {"yes": True, "refresh_checker": None, "refetcher": e["refetch"], **kw}
    return approve_month("2026-11", kw.pop("by", "Asha (admin)"), no_email=True, env=ENV | CF, out_dir=e["out"],
                         template=e["tpl"], make_pdf=fake_pdf, publish_session=session, say=said.append, **kw)


def page_data(path):
    return json.loads(re.search(r'<script id="data" type="application/json">(.*)</script>',
                                path.read_text(encoding="utf-8")).group(1))


# ---------- sync = draft ----------
def test_a_draft_is_never_published(env):
    cf = FakeCloudflare()
    rr = sync(env, session=cf)                                       # PUBLISH=cloudflare, not a dry run
    assert rr.snapshot and cf.calls == [] and rr.url is None
    assert not (env["out"] / "site").exists() and H.list_reports(env["db"]) == []
    state = H.month_state("2026-11", env["db"])
    assert state["status"] == "draft" and state["run_id"] == rr.run_id and state["synced_at"]
    run = H.run_row(rr.run_id, env["db"])
    assert run["approval"] == "draft" and json.loads(run["datasets"]) == ["ds1"]
    assert run["refreshed_at"] == "2026-12-01T02:00:00Z"
    assert H.month_snapshots(env["db"]) == {}                        # nothing for the site
    assert page_data(rr.dashboard)["draft"]["run_id"] == rr.run_id   # the DRAFT banner's data
    assert rr.pdf.name == "2026-11-draft.pdf" and b"(DRAFT)" in rr.pdf.read_bytes()
    rr2 = sync(env, session=cf)                                      # a sync can repeat
    assert H.month_state("2026-11", env["db"])["run_id"] == rr2.run_id and cf.calls == []
    assert H.run_row(rr.run_id, env["db"])["status"] == "superseded"   # kept, as history


def test_publish_refuses_a_draft(env, monkeypatch, capsys):
    from koc_review import main as M
    sync(env)
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: ENV | CF)
    orig = DB.open_database
    monkeypatch.setattr(DB, "open_database", lambda *a, **k: orig({}, sqlite_path=env["db"]))
    assert M.main(["publish", "--month", "2026-11"]) == 2
    err = capsys.readouterr().err
    assert "November 2026 is a draft, not approved: only approved months are published" in err
    assert not (env["out"] / "site").exists()


# ---------- approve ----------
def test_approve_locks_the_run_renders_the_final_report_and_publishes(env):
    rr = sync(env)
    cf, said = FakeCloudflare(), []
    ar = approve(env, session=cf, said=said)
    assert ar.code == 0 and ar.run_id == rr.run_id and ar.url == "https://reports.example.in/2026-11/"
    state = H.month_state("2026-11", env["db"])
    assert (state["status"], state["approved_run_id"], state["approved_by"]) == ("approved", rr.run_id, "Asha (admin)")
    run = H.run_row(rr.run_id, env["db"])
    assert run["approval"] == "approved" and run["approved_by"] == "Asha (admin)" and run["approved_at"] == ar.approved_at
    with pytest.raises(H.MonthLocked):                               # locked
        H.update_run(rr.run_id, "partial", ["x"], db=env["db"])
    assert "draft" not in page_data(ar.dashboard)                    # the final page: no DRAFT banner
    assert "draft" not in page_data(env["out"] / "site" / "2026-11" / "index.html")
    assert ar.pdf == env["out"] / "reports" / "2026-11-report.pdf" and b"DRAFT" not in ar.pdf.read_bytes()
    (rep,) = H.list_reports(env["db"])
    assert (rep["run_id"], rep["dashboard_url"], rep["pdf_url"]) == (
        rr.run_id, "https://reports.example.in/2026-11/", "https://reports.example.in/2026-11/report.pdf")
    text = "\n".join(said)
    for line in ("Month:              November 2026 (2026-11)", f"Draft run:          {rr.run_id} (partial)",
                 "Matches Power BI:", "Needs re-check:", "Data to fix:", "Feedback written by: the built-in rules",
                 "Approved: 2026-11", "Published: https://reports.example.in/2026-11/"):
        assert line in text, line


def test_approve_asks_first_and_no_means_nothing_changes(env):
    sync(env)
    asked = []
    ar = approve(env, yes=False, ask=lambda q: asked.append(q) or "n")
    assert asked == ["Approve and publish? (y/N) "] and ar.code == REFUSED and ar.message == "Not approved: nothing was changed."
    assert H.month_state("2026-11", env["db"])["status"] == "draft"
    ar = approve(env, yes=False, ask=lambda q: "y")
    assert ar.code == 0 and H.month_state("2026-11", env["db"])["status"] == "approved"


def test_approve_refuses_with_no_draft(env):
    said = []
    ar = approve(env, said=said)
    assert ar.code == REFUSED and ar.message.startswith("No draft for 2026-11 to approve: sync it first")
    assert H.list_reports(env["db"]) == [] and not (env["out"] / "site").exists()
    assert approve(env, by="  ").message == 'Say who approves: --by "<name or email>"'


def test_approve_refuses_a_month_already_approved(env):
    sync(env)
    approve(env)
    ar = approve(env)
    assert ar.code == REFUSED and "is already approved" in ar.message and "--reopen" in ar.message


def _later(env, rr):
    return (parse_time(H.run_row(rr.run_id, env["db"])["started_at"]) + timedelta(minutes=5)).isoformat()


def test_no_refresh_since_the_sync_approves_without_reading_again(env):
    sync(env)
    assert approve(env, refresh_checker=lambda ds: "2026-12-01T03:00:00Z").code == 0
    assert env["refetched"] == []


def test_a_refresh_with_nothing_changed_approves_normally(env):
    rr = sync(env)
    said = []
    ar = approve(env, refresh_checker=lambda ds: _later(env, rr), said=said)
    assert ar.code == 0 and env["refetched"] == ["2026-11"]
    assert "Nothing changed beyond the re-check tolerance: the draft still stands." in said
    assert H.month_state("2026-11", env["db"])["approval_note"] is None


def _bump(env, name, factor):
    """The fresh fetch with one shown number of the month changed."""
    def refetch(month):
        env["refetched"].append(month)
        r = json.loads(json.dumps(env["result"]))
        k = next(k for d in r["departments"] for k in d["kpis"] if k["name"] == name)
        k["values"][r["months"].index(month)] *= factor
        return r
    return refetch


def test_a_refresh_that_changed_numbers_refuses_and_lists_them(env):
    rr = sync(env)
    small = approve(env, refresh_checker=lambda ds: _later(env, rr), refetcher=_bump(env, "Orders", 1.04))
    assert small.code == 0                                           # 4%: within the tolerance
    H.reopen_month("2026-11", "Asha", env["db"])
    rr = sync(env)
    ar = approve(env, refresh_checker=lambda ds: _later(env, rr), refetcher=_bump(env, "Orders", 1.10))
    assert ar.code == REFUSED and ar.message.startswith("Sync again first: since the draft was synced, these changed:")
    assert "  - Shop / Orders: 130 in the draft, now 143" in ar.message and "--force --reason" in ar.message
    assert H.month_state("2026-11", env["db"])["status"] == "draft"


def test_force_approves_anyway_and_records_who_and_why(env, monkeypatch, capsys):
    rr = sync(env)
    bumped = _bump(env, "Orders", 1.10)
    ar = approve(env, refresh_checker=lambda ds: _later(env, rr), refetcher=bumped, force=True)
    assert ar.code == REFUSED and ar.message.startswith("--force needs a reason")
    ar = approve(env, refresh_checker=lambda ds: _later(env, rr), refetcher=bumped, force=True,
                 reason="late orders, will show next month")
    assert ar.code == 0
    note = ("Approved with --force by Asha (admin): late orders, will show next month. Changed since the draft: "
            "Shop / Orders: 130 in the draft, now 143")
    assert H.month_state("2026-11", env["db"])["approval_note"] == note
    assert H.run_row(rr.run_id, env["db"])["approval_note"] == note
    from koc_review import main as M
    orig = DB.open_database
    monkeypatch.setattr(DB, "open_database", lambda *a, **k: orig({}, sqlite_path=env["db"]))
    M.main(["status"])
    out = capsys.readouterr().out
    assert "Asha (admin) (forced)" in out and note in out


def test_a_failed_re_read_refuses_unless_forced(env):
    rr = sync(env)

    def down(month):
        raise ConnectionError("no network")
    ar = approve(env, refresh_checker=lambda ds: _later(env, rr), refetcher=down)
    assert ar.code == REFUSED and "the numbers could not be read again (ConnectionError: no network)" in ar.message


# ---------- old drafts ----------
def test_drafts_before_the_approval_are_pruned_90_days_after_it(tmp_path):
    db = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    d1 = one_run(db, "2026-11", approve=False)
    d2 = one_run(db, "2026-11", approve=False)
    H.approve_run("2026-11", d2, "Admin", db)
    approved_at = H.month_state("2026-11", db)["approved_at"]
    at = parse_time(approved_at)
    assert H.prune_old_drafts(db, today=(at + timedelta(days=89)).isoformat()) == []
    assert H.prune_old_drafts(db, today=(at + timedelta(days=90)).isoformat()) == [d1]
    assert db.scalar("SELECT COUNT(*) FROM kpi_values WHERE run_id = ?", (d1,)) == 0
    assert db.scalar("SELECT COUNT(*) FROM snapshots WHERE run_id = ?", (d1,)) == 0
    assert db.scalar("SELECT COUNT(*) FROM feedback WHERE run_id = ?", (d1,)) == 0
    assert db.scalar("SELECT COUNT(*) FROM summary WHERE run_id = ?", (d1,)) > 0          # the summary stays
    row = H.run_row(d1, db)
    assert row["pruned_at"] and row["status"] == "superseded" and row["month"] == "2026-11"
    assert db.scalar("SELECT COUNT(*) FROM kpi_values WHERE run_id = ?", (d2,)) > 0       # the approved run: kept
    assert H.prune_old_drafts(db, today=(at + timedelta(days=200)).isoformat()) == []    # once
    db.close()


def test_a_draft_after_a_reopen_is_not_pruned(tmp_path):
    db = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    a = one_run(db, "2026-11")                                       # approved
    H.reopen_month("2026-11", "Asha", db)
    b = one_run(db, "2026-11", approve=False)                        # the new draft: still the month's draft
    assert H.prune_old_drafts(db, today="2027-06-01T00:00:00+00:00") == []
    H.approve_run("2026-11", b, "Asha", db)
    assert H.prune_old_drafts(db, today="2027-12-01T00:00:00+00:00") == []   # a: reopened, b: approved
    assert H.run_row(a, db)["approval"] == "reopened" and H.run_row(a, db)["pruned_at"] is None
    db.close()


def test_approve_falls_back_to_the_known_refresh_when_power_bi_is_unreachable(env):
    sync(env)
    said = []

    def down(ds):
        raise ConnectionError("no network")
    ar = approve(env, refresh_checker=down, said=said)
    assert ar.code == 0 and any("Couldn't check Power BI for newer refreshes" in s for s in said)


# ---------- reopen ----------
def test_an_approved_month_cant_be_synced_again_without_reopen(env):
    first = sync(env)
    approve(env)
    n_runs = len(H.list_runs(env["db"]))
    env["calls"].clear()
    rr = sync(env)
    assert rr.code == R.FAILED and "2026-11 is already approved" in rr.problems[0] and "--reopen" in rr.problems[0]
    assert env["calls"] == [] and len(H.list_runs(env["db"])) == n_runs       # nothing fetched or written
    rr = sync(env, reopen=True, by="Ravi")
    assert rr.snapshot and env["calls"] == ["2026-11"]
    state = H.month_state("2026-11", env["db"])
    assert (state["status"], state["run_id"], state["approved_run_id"]) == ("draft", rr.run_id, None)
    assert state["reopened_by"] == "Ravi" and state["reopened_at"]
    assert H.run_row(first.run_id, env["db"])["approval"] == "reopened"
    assert H.month_snapshots(env["db"]) == {}                        # off the site until approved again


# ---------- the site ----------
def test_the_site_lists_only_approved_months(tmp_path):
    db = DB.open_database({}, sqlite_path=tmp_path / "output" / "history" / "koc_review.db")
    one_run(db, "2026-10")                                           # approved
    one_run(db, "2026-11", approve=False)                            # a draft
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    site = build_site(db, tmp_path / "output", template=tpl, make_pdf=fake_pdf)
    assert site.months == ["2026-10"] and not (site.site_dir / "2026-11").exists()
    index = (site.site_dir / "index.html").read_text(encoding="utf-8")
    assert "October 2026" in index and "November 2026" not in index
    db.close()


# ---------- the banner ----------
@needs_node
def test_the_draft_banner_shows_only_on_drafts(sample, tmp_path):
    d = dict(sample)
    final = render(tmp_path, d)["html"]
    assert "DRAFT" not in final
    d["draft"] = {"run_id": 7, "synced_at": "2026-12-03T09:15+05:30"}
    page = render(tmp_path, d)["html"]
    assert page.lstrip().startswith('<div class="draft-banner"')
    assert "<b>DRAFT – not approved</b> · synced 3 Dec 2026, 09:15. Numbers may still change" in page
    from koc_review.paths import REPO_DIR
    css = (REPO_DIR / "frontend" / "src" / "styles.css").read_text(encoding="utf-8")
    assert ".draft-banner{" in css and "print-color-adjust:exact" in css     # printed in the PDF too


# ---------- status ----------
def test_status_lists_each_month(env, capsys, monkeypatch):
    from koc_review import main as M
    sync(env)
    approve(env, session=FakeCloudflare())
    db = DB.open_database({}, sqlite_path=env["db"])
    one_run(db, "2026-12", approve=False)
    db.close()
    orig = DB.open_database
    monkeypatch.setattr(DB, "open_database", lambda *a, **k: orig({}, sqlite_path=env["db"]))
    assert M.main(["status"]) == 0
    out = capsys.readouterr().out
    nov = next(line for line in out.splitlines() if line.startswith("2026-11"))
    dec = next(line for line in out.splitlines() if line.startswith("2026-12"))
    assert "approved" in nov and "Asha (admin)" in nov and "https://reports.example.in/2026-11/" in nov
    assert "draft" in dec and dec.rstrip().endswith("—")
    assert out.index("2026-12") < out.index("2026-11")               # newest first


# ---------- migration ----------
def test_migration_to_v5_approves_months_already_published_and_drafts_the_rest(tmp_path):
    path = tmp_path / "h.db"
    db = DB.connect_sqlite(path)
    with db.transaction():                                           # a schema 4 database, as before
        for table in DB.TABLES:
            v6 = {c for tb, c, _ in DB.V6_COLUMNS + DB.V7_COLUMNS if tb == table}
            cols = [(c, t) for c, t in DB.TABLES[table]
                    if not (table == "runs" and c in DB.RUN_APPROVAL_COLUMNS) and c not in v6]
            if table == "months":
                continue
            ty = DB.TYPES["sqlite"]
            db.execute(f"CREATE TABLE {table} (" + ", ".join(f"{c} {ty[t]}" for c, t in cols) + ")")
        db.insert("schema_version", {"version": 4, "applied_at": "2026-12-01"})
        for rid, month in ((1, "2026-10"), (2, "2026-11")):
            db.insert("runs", {"id": rid, "month": month, "started_at": "2026-12-01T00:00:00+00:00",
                               "finished_at": "2026-12-01T00:05:00+00:00", "status": "ok"})
        db.insert("reports", {"run_id": 1, "month": "2026-10", "dashboard_url": "u", "pdf_url": "p",
                              "published_at": "2026-12-02T00:00:00+00:00"})
    assert db.version() == 4 and DB.migrate(db) and db.version() == 9
    oct_, nov = H.month_state("2026-10", db), H.month_state("2026-11", db)
    assert (oct_["status"], oct_["approved_run_id"], oct_["approved_by"]) == ("approved", 1, "before approvals")
    assert (nov["status"], nov["run_id"], nov["approved_run_id"]) == ("draft", 2, None)
    assert [r["approval"] for r in db.query("SELECT approval FROM runs ORDER BY id")] == ["approved", "draft"]
    assert DB.migrate(db) is False
    db.close()


def test_mysql_ddl_has_the_months_table():
    sql = " ".join(DB.schema_sql("mysql"))
    assert "CREATE TABLE IF NOT EXISTS months" in sql and "approved_run_id BIGINT" in sql
    assert "approval VARCHAR(255)" in sql and "refreshed_at VARCHAR(255)" in sql


def test_latest_refresh_and_times():
    assert latest_refresh([None, "2026-12-01T02:00:00Z", "2026-12-01T03:00:00.123Z", "bad"]) == "2026-12-01T03:00:00.123Z"
    assert parse_time("2026-12-01T02:00:00Z") == datetime(2026, 12, 1, 2, tzinfo=timezone.utc)
    assert latest_refresh([]) is None


def test_the_power_bi_client_reads_the_refresh_history_with_get_only():
    from koc_review.powerbi.client import PowerBIClient

    class S:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kw):
            self.calls.append((method, url))

            class Resp:
                status_code, content = 200, b"x"

                def json(self):
                    return {"value": [{"status": "Failed", "endTime": "2026-12-03T00:00:00Z"},
                                      {"status": "Completed", "endTime": "2026-12-02T00:00:00Z"}]}
            return Resp()
    s = S()
    c = PowerBIClient(lambda: "t", session=s)
    assert c.latest_refresh("ws", "ds") == "2026-12-02T00:00:00Z"
    assert s.calls == [("GET", c.base_url + "/groups/ws/datasets/ds/refreshes?$top=5")]


def test_old_failed_runs_are_never_drafts(tmp_path):
    db = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    rid = H.start_run("2026-11", db)
    H.finish_run(rid, "failed", errors=["x"], db=db)
    assert H.month_state("2026-11", db) is None and H.run_row(rid, db)["approval"] is None
    d = small_data()
    ok = H.start_run("2026-11", db)
    H.finish_run(ok, "ok", data=d, res=analyze_period(d, 3, 3, "prev"), db=db)
    assert H.month_state("2026-11", db)["run_id"] == ok
    assert sqlite3.connect(tmp_path / "h.db").execute("SELECT COUNT(*) FROM months").fetchone() == (1,)
    db.close()
