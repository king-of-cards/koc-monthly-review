"""History backends (SQLite / MySQL), migrations, migrate-from-sqlite, one transaction per run, the
report website, the PDF, publishing to Cloudflare Pages, and no secrets in any log.

MySQL is exercised through FakeMySQL: a PyMySQL-like connection over SQLite that turns the MySQL DDL,
%s placeholders and information_schema queries into SQLite (no MySQL server is needed)."""
import json
import re
import sqlite3
from pathlib import Path

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.delivery import db as DB
from koc_review.delivery import history as H
from koc_review.delivery import run as R
from koc_review.delivery.publish import PublishError, PublishSettings, publish_settings, publish_site, site_files
from koc_review.delivery.site import build_site
from koc_review.render.dashboard import PLACEHOLDER
from koc_review.settings import RedactSecrets, redact, secret_values

from test_history import data as small_data
from test_powerbi_fetch import fetched, write_cfg  # noqa: F401  (pytest fixture)
from test_run import ENV

SECRET_PW = "Pw-Very-Secret-123"
SECRET_TOKEN = "cf-token-ABCDEF123456"


# ---------- a MySQL double ----------
class _FakeCursor:
    def __init__(self, con):
        self.con, self.cur = con, con.sq.cursor()

    def execute(self, sql, params=()):
        self.con.statements.append(sql)
        s = sql.strip()
        if s == "SELECT VERSION()":
            s = "SELECT '8.0.36-fake' AS v"
        elif "information_schema.tables" in s:
            s = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            params = ()
        elif "information_schema.columns" in s:
            s, params = f"SELECT name FROM pragma_table_info('{params[0]}')", ()
        elif s.startswith("CREATE TABLE"):
            assert "ENGINE=InnoDB" in s and "utf8mb4" in s                # MySQL DDL, translated for SQLite
            s = re.sub(r",\n  INDEX \w+ \(\w+\)", "", s)
            s = s.replace("BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
            s = re.sub(r"\) ENGINE=.*$", ")", s, flags=re.S)
        elif s.startswith("ALTER TABLE") and "AUTO_INCREMENT" in s:
            return
        assert "?" not in s, s                                             # placeholders arrive as %s
        self.cur.execute(s.replace("%s", "?"), params)

    @property
    def description(self):
        return self.cur.description

    @property
    def lastrowid(self):
        return self.cur.lastrowid

    def fetchall(self):
        return self.cur.fetchall()


class FakeMySQL:
    def __init__(self, path):
        self.sq = sqlite3.connect(path, isolation_level=None)
        self.statements, self.commits, self.rollbacks = [], 0, 0

    def cursor(self):
        return _FakeCursor(self)

    def begin(self):
        self.sq.execute("BEGIN")

    def commit(self):
        self.commits += 1
        if self.sq.in_transaction:
            self.sq.execute("COMMIT")

    def rollback(self):
        self.rollbacks += 1
        if self.sq.in_transaction:
            self.sq.execute("ROLLBACK")

    def close(self):
        self.sq.close()


MYSQL_ENV = {"DB_BACKEND": "mysql", "MYSQL_HOST": "db.example.rds.amazonaws.com", "MYSQL_USER": "koc",
             "MYSQL_PASSWORD": SECRET_PW, "MYSQL_DATABASE": "koc_review"}


def fake_connector(path, seen=None):
    def connect(**kw):
        if seen is not None:
            seen.update(kw)
        return FakeMySQL(path)
    return connect


def one_run(db, month="2026-11", fb=None, approve=True):
    """A saved run of the month, approved (as the site and the stored feedback only use approved runs)."""
    d = small_data()
    rid = H.start_run(month, db)
    H.finish_run(rid, "ok", data=d | {"fb": fb or {"format": 4, "in_30_seconds": [month]}},
                 res=analyze_period(d, 3, 3, "prev"), fb=fb or {"format": 4, "in_30_seconds": [month],
                                                                "this_month_only": {"lines": ["only"]}},
                 feedback_source="rules", db=db, snapshot_dir=getattr(db, "path", None) and db.path.parent,
                 checks=[{"kind": "verify", "dept": "Shop", "kpi": "Orders", "month": month, "label": "card",
                          "ours": 12, "theirs": 12, "result": "match"}],
                 coverage=[{"report": "Shop report", "dept": "Shop", "kpi": "Orders", "headline": True,
                            "first_key": "2026-08", "months": 4, "gaps": [], "note": ""}])
    if approve:
        H.approve_run(month, rid, "Admin", db)
    return rid


# ---------- backend switch ----------
def test_backend_switch_defaults_to_sqlite(tmp_path):
    assert DB.backend({}) == "sqlite" and DB.backend({"DB_BACKEND": " MySQL "}) == "mysql"
    with pytest.raises(DB.DatabaseError, match="use sqlite or mysql"):
        DB.backend({"DB_BACKEND": "postgres"})
    d = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    assert d.dialect == "sqlite" and d.version() == DB.SCHEMA_VERSION and set(DB.TABLES) <= set(d.tables())
    d.close()
    seen = {}
    m = DB.open_database(MYSQL_ENV, connector=fake_connector(tmp_path / "m.db", seen))
    assert m.dialect == "mysql" and m.label == "MySQL koc@db.example.rds.amazonaws.com:3306/koc_review"
    assert seen["password"] == SECRET_PW and seen["ssl"] == {"check_hostname": False} and seen["charset"] == "utf8mb4"
    assert m.server_version() == "MySQL 8.0.36-fake" and m.version() == DB.SCHEMA_VERSION
    assert set(DB.TABLES) <= set(m.tables())
    m.close()


def test_mysql_db_is_an_alias_for_mysql_database():
    env = {k: v for k, v in MYSQL_ENV.items() if k != "MYSQL_DATABASE"}
    assert DB.mysql_settings(env | {"MYSQL_DB": "reports"}).database == "reports"
    assert DB.mysql_settings(env | {"MYSQL_DB": "reports", "MYSQL_DATABASE": "main"}).database == "main"
    assert DB.mysql_settings(env).database == "koc_review"
    assert DB.mysql_settings(env | {"MYSQL_USER": "admin"}).label.startswith("MySQL admin@")


def test_mysql_settings_missing_and_never_show_the_password(tmp_path):
    with pytest.raises(DB.DatabaseError) as e:
        DB.open_database({"DB_BACKEND": "mysql", "MYSQL_PASSWORD": SECRET_PW})
    assert "MYSQL_HOST" in str(e.value) and "MYSQL_USER" in str(e.value) and SECRET_PW not in str(e.value)
    s = DB.mysql_settings(MYSQL_ENV)
    assert SECRET_PW not in repr(s) and SECRET_PW not in str(s) and "***" in repr(s)

    def refuse(**kw):
        raise RuntimeError(2003, f"Can't connect to MySQL server on '{kw['host']}' (timed out) pw={kw['password']}")
    with pytest.raises(DB.DatabaseError) as e:
        DB.open_database(MYSQL_ENV, connector=refuse)
    assert "can't connect to MySQL koc@db.example.rds.amazonaws.com:3306/koc_review" in str(e.value)
    assert SECRET_PW not in str(e.value)


def test_mysql_ddl():
    sql = "\n".join(DB.schema_sql("mysql"))
    assert sql.count("ENGINE=InnoDB DEFAULT CHARSET=utf8mb4") == len(DB.TABLES)
    assert "AUTOINCREMENT" not in sql and "id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY" in sql
    assert "json LONGTEXT" in sql and "month VARCHAR(255)" in sql and "INDEX kpi_values_run_id (run_id)" in sql
    assert "CREATE INDEX" not in sql                                    # MySQL: indexes inside CREATE TABLE
    lite = "\n".join(DB.schema_sql("sqlite"))
    assert "CREATE INDEX IF NOT EXISTS runs_month ON runs(month)" in lite
    for table in ("runs", "kpi_values", "breakdowns", "summary", "feedback", "checks", "coverage", "reports",
                  "logs", "schema_version"):
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in sql, table


def test_privacy_no_customer_columns_in_the_schema():
    banned = re.compile(r"phone|mobile|email|address|customer", re.I)
    staff_accounts = {("users", "email"), ("user_audit", "by_email"), ("user_audit", "user_email")}  # not customers
    assert not [(t, c) for t, cols in DB.TABLES.items() for c, _ in cols
                if banned.search(c) and (t, c) not in staff_accounts]


# ---------- migrations ----------
V3 = """
CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, status TEXT NOT NULL, feedback_source TEXT, errors TEXT, feedback_model TEXT);
CREATE TABLE kpi_values (run_id INTEGER NOT NULL, dept TEXT NOT NULL, kpi TEXT NOT NULL, month TEXT NOT NULL,
  value REAL, num REAL, den REAL, target REAL, target_source TEXT, status TEXT, points REAL, kpi_key TEXT,
  usual REAL, vs_usual REAL, basis TEXT, base REAL, change_pct REAL);
CREATE TABLE scores (run_id INTEGER NOT NULL, dept TEXT NOT NULL, score INTEGER, points REAL, count INTEGER);
CREATE TABLE dept_summary (run_id INTEGER NOT NULL, dept TEXT NOT NULL, better INTEGER, steady INTEGER,
  worse INTEGER, up INTEGER, down INTEGER, judged INTEGER, verdict TEXT);
CREATE TABLE feedback (run_id INTEGER NOT NULL, json TEXT NOT NULL);
INSERT INTO runs VALUES (1, '2026-10', 'a', 'b', 'superseded', 'rules', NULL, NULL);
INSERT INTO runs VALUES (2, '2026-11', 'c', 'd', 'ok', 'gemini', NULL, 'gemini-x');
INSERT INTO kpi_values (run_id, dept, kpi, month, value, basis) VALUES (2, 'Shop', 'Orders', '2026-11', 12, 'prev');
INSERT INTO dept_summary VALUES (2, 'overall', 1, 0, 1, 2, 0, 2, 'Mixed');
INSERT INTO feedback VALUES (2, '{"format": 4, "in_30_seconds": ["x"], "this_month_only": {"lines": ["y"]}}');
PRAGMA user_version = 3;
"""


def test_migration_from_schema_3_keeps_everything_and_imports_the_snapshot(tmp_path):
    path = tmp_path / "history" / "koc_review.db"
    path.parent.mkdir()
    con = sqlite3.connect(path)
    con.executescript(V3)
    con.close()
    d = small_data()
    (path.parent / "2026-11.json").write_text(json.dumps({"run_id": 2, "month": "2026-11", "status": "ok",
                                                          "data": d, "analysis": {"summary": {}}}), encoding="utf-8")
    db = DB.connect_sqlite(path)
    assert db.version() == 3 and DB.migrate(db) is True and db.version() == 9
    assert path.with_name("koc_review.pre-v9.db").exists()              # backed up first
    assert "dept_summary" not in db.tables()
    assert db.query("SELECT dept, better, verdict FROM summary") == [{"dept": "overall", "better": 1, "verdict": "Mixed"}]
    fb = {r["kind"]: (json.loads(r["json"]), r["written_by"], r["model"]) for r in db.query("SELECT * FROM feedback")}
    assert fb["comparison"] == ({"format": 4, "in_30_seconds": ["x"]}, "gemini", "gemini-x")
    assert fb["this_month_only"][0] == {"lines": ["y"]}
    assert db.scalar("SELECT COUNT(*) FROM snapshots WHERE run_id = 2") == 1
    assert db.scalar("SELECT COUNT(*) FROM kpi_values") == 1
    # never published before approvals: the month becomes a draft, so nothing reaches the site yet
    assert H.month_state("2026-11", db)["status"] == "draft" and H.month_state("2026-11", db)["run_id"] == 2
    assert H.month_snapshots(db) == {} and H.stored_feedback(["2026-11"], db=db) == {}
    H.approve_run("2026-11", 2, "Admin", db)
    assert H.stored_feedback(["2026-11"], db=db)["2026-11"]["this_month_only"] == {"lines": ["y"]}
    assert set(H.month_snapshots(db)) == {"2026-11"}
    assert DB.migrate(db) is False                                      # a second time changes nothing
    assert db.query("SELECT version FROM schema_version") == [{"version": 9}]
    db.close()


def test_a_run_fills_every_table(tmp_path):
    db = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    rid = one_run(db, approve=False)
    counts = db.table_counts()
    for table in ("runs", "kpi_values", "summary", "feedback", "checks", "coverage", "snapshots"):
        assert counts[table] > 0, table
    assert db.query("SELECT kind FROM feedback ORDER BY kind") == [{"kind": "comparison"}, {"kind": "this_month_only"}]
    assert H.stored_feedback(["2026-11"], db=db) == {}                   # a draft
    H.save_logs(rid, [("2026-12-03T09:00:00", "INFO", "hello")], db=db)
    H.add_report(rid, "2026-11", "https://r/2026-11/", "https://r/2026-11/report.pdf", 10, "abc", db=db)
    assert H.list_reports(db)[0]["dashboard_url"] == "https://r/2026-11/"
    # a re-run supersedes the old draft, which keeps its rows (history), logs and published reports
    one_run(db, approve=False)
    assert db.scalar("SELECT status FROM runs WHERE id = ?", (rid,)) == "superseded"
    assert db.scalar("SELECT COUNT(*) FROM snapshots WHERE run_id = ?", (rid,)) == 1
    assert db.scalar("SELECT COUNT(*) FROM logs WHERE run_id = ?", (rid,)) == 1
    assert db.scalar("SELECT COUNT(*) FROM reports") == 1
    db.close()


def test_breakdown_and_segment_rows_of_the_report_month():
    d = {"month_keys": ["2026-10", "2026-11"], "depts": [{"name": "Store", "breakdowns": [
        {"name": "By courier", "rows": [[0, "A", 1.0], [1, "A", 2.0], [1, "B", 3.0]]}], "segments": [
        {"name": "Staff", "columns": [{"key": "walkins"}, {"key": "sales"}], "rows": [[1, "Asha", [5.0, 900.0]]]}]}]}
    rows = H.breakdown_rows(d, "2026-11")
    assert [(r["kind"], r["item"], r["column_key"], r["value"]) for r in rows] == [
        ("breakdown", "A", None, 2.0), ("breakdown", "B", None, 3.0),
        ("segment", "Asha", "walkins", 5.0), ("segment", "Asha", "sales", 900.0)]


# ---------- one transaction per run ----------
def test_a_failure_while_saving_rolls_the_whole_run_back(tmp_path, monkeypatch):
    db = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    good = one_run(db, approve=False)
    real = H._write_run

    def half_then_fail(d, run_id, *a, **kw):
        d.insert("kpi_values", {"run_id": run_id, "dept": "Shop", "kpi": "X", "month": "2026-11", "value": 1})
        raise OSError("disk full")
    monkeypatch.setattr(H, "_write_run", half_then_fail)
    rid = H.start_run("2026-11", db)
    d = small_data()
    with pytest.raises(OSError):
        H.finish_run(rid, "ok", data=d, res=analyze_period(d, 3, 3, "prev"), db=db)
    assert db.scalar("SELECT COUNT(*) FROM kpi_values WHERE run_id = ?", (rid,)) == 0
    assert db.scalar("SELECT status FROM runs WHERE id = ?", (rid,)) == "running"     # not marked ok either
    assert db.scalar("SELECT status FROM runs WHERE id = ?", (good,)) == "ok"         # nothing superseded
    monkeypatch.setattr(H, "_write_run", real)
    db.close()


def test_the_mysql_backend_rolls_back_too(tmp_path, monkeypatch):
    path = tmp_path / "m.db"
    db = DB.open_database(MYSQL_ENV, connector=fake_connector(path))
    rid = H.start_run("2026-11", db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.insert("kpi_values", {"run_id": rid, "dept": "Shop", "kpi": "X", "month": "2026-11"})
            raise RuntimeError("boom")
    assert db.scalar("SELECT COUNT(*) FROM kpi_values") == 0 and db.con.rollbacks == 1
    assert any("%s" in s for s in db.con.statements)
    db.close()


def test_run_stops_when_mysql_is_unreachable_and_writes_nothing(tmp_path, fetched):
    result, _ = fetched
    out = tmp_path / "output"
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    called = []

    def refuse(**kw):
        raise RuntimeError(1045, f"Access denied for user '{kw['user']}'@'10.0.0.5' (using password: YES) {kw['password']}")
    rr = R.run_monthly("2026-11", no_email=True, out_dir=out, template=tpl, config=write_cfg(tmp_path),
                       env=ENV | MYSQL_ENV, fetcher=lambda m, c: called.append(m) or result, db_connector=refuse)
    assert rr.code == R.FAILED and called == []
    assert rr.problems[0].startswith("History database: can't connect to MySQL koc@db.example.rds.amazonaws.com")
    assert "Nothing was fetched or written" in rr.problems[0]
    assert not (out / "history").exists() and not (out / "reports").exists() and not (out / "site").exists()
    log = rr.log_file.read_text(encoding="utf-8")
    assert SECRET_PW not in log and SECRET_PW not in " ".join(rr.problems)


# ---------- migrate-from-sqlite ----------
def test_migrate_from_sqlite_copies_everything_once(tmp_path):
    src = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    first = one_run(src, "2026-10")
    one_run(src, "2026-11")
    H.save_logs(first, [("t", "INFO", "line")], db=src)
    H.add_report(first, "2026-10", "u", "p", 1, "c", db=src)
    dst = DB.open_database(MYSQL_ENV, connector=fake_connector(tmp_path / "m.db"))
    counts = DB.copy_database(src, dst)
    assert counts["runs"] == (2, 2) and counts["logs"] == (1, 1) and counts["reports"] == (1, 1)
    assert counts["kpi_values"][0] == src.table_counts()["kpi_values"] > 0
    assert counts["snapshots"] == (2, 2) and counts["months"] == (2, 2)
    assert [r["id"] for r in dst.query("SELECT id FROM runs ORDER BY id")] == \
        [r["id"] for r in src.query("SELECT id FROM runs ORDER BY id")]          # same run ids
    again = DB.copy_database(src, dst)
    assert all(copied == 0 for copied, _ in again.values())                       # idempotent
    assert dst.table_counts() == {t: n for t, n in src.table_counts().items() if t in dst.table_counts()} | \
        {"schema_version": 1}
    assert set(H.month_snapshots(dst)) == {"2026-10", "2026-11"}
    # a new run in MySQL gets the next id
    assert H.start_run("2026-12", dst) > max(r["id"] for r in src.query("SELECT id FROM runs"))
    src.close()
    dst.close()


def test_migrate_from_sqlite_refuses_a_different_history(tmp_path):
    src = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    one_run(src)
    dst = DB.open_database(MYSQL_ENV, connector=fake_connector(tmp_path / "m.db"))
    H.start_run("2025-01", dst)                                                   # run 1 is another run
    with pytest.raises(DB.DatabaseError, match="copy into an empty database"):
        DB.copy_database(src, dst)
    assert dst.scalar("SELECT COUNT(*) FROM kpi_values") == 0                    # nothing half-copied
    src.close()
    dst.close()


def test_db_commands(tmp_path, monkeypatch, capsys):
    from koc_review import main as M
    monkeypatch.setattr(DB, "DB_FILE", tmp_path / "h.db")
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: {})
    db = DB.open_database({}, sqlite_path=tmp_path / "h.db")
    one_run(db)
    db.close()
    def opened(env=None, **k):
        d = DB.connect_sqlite(tmp_path / "h.db")
        DB.migrate(d)
        return d
    monkeypatch.setattr(DB, "open_database", opened)
    assert M.main(["db", "check"]) == 0
    out = capsys.readouterr().out
    assert "Server: SQLite" in out and "Schema version: 9" in out and re.search(r"kpi_values\s+2", out)
    assert M.main(["db", "migrate-from-sqlite"]) == 2
    assert "Set DB_BACKEND=mysql" in capsys.readouterr().err


# ---------- the report website ----------
def _two_months(tmp_path):
    db = DB.open_database({}, sqlite_path=tmp_path / "output" / "history" / "koc_review.db")
    one_run(db, "2026-10", fb={"format": 4, "in_30_seconds": ["October words."]})
    one_run(db, "2026-11", fb={"format": 4, "in_30_seconds": ["November words."]})
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head><title>KOC Monthly Review</title></head><body>{PLACEHOLDER}</body></html>",
                   encoding="utf-8")
    return db, tpl


def test_site_index_pages_and_pdfs(tmp_path):
    db, tpl = _two_months(tmp_path)
    out = tmp_path / "output"
    (out / "site" / "stale.html").parent.mkdir(parents=True)
    (out / "site" / "stale.html").write_text("old", encoding="utf-8")
    site = build_site(db, out, template=tpl, run_month="2026-11", so_far={"name": "December 2026 so far"})
    root = out / "site"
    assert site.months == ["2026-11", "2026-10"] and not (root / "stale.html").exists()
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == [
        "2026-10/index.html", "2026-10/report.pdf", "2026-11/index.html", "2026-11/report.pdf",
        "_headers", "index.html", "robots.txt"]
    index = (root / "index.html").read_text(encoding="utf-8")
    assert index.index("November 2026") < index.index("October 2026")              # newest first
    assert 'href="2026-11/index.html">Open report' in index and 'href="2026-10/report.pdf" download>Download PDF' in index
    assert 'content="noindex, nofollow"' in index
    assert (root / "robots.txt").read_text(encoding="utf-8") == "User-agent: *\nDisallow: /\n"
    assert "X-Robots-Tag: noindex" in (root / "_headers").read_text(encoding="utf-8")
    nov = (root / "2026-11" / "index.html").read_text(encoding="utf-8")
    oct_ = (root / "2026-10" / "index.html").read_text(encoding="utf-8")
    assert 'content="noindex, nofollow"' in nov and "<title>KOC Monthly Review – November 2026</title>" in nov
    data = json.loads(re.search(r'<script id="data" type="application/json">(.*)</script>', nov).group(1))
    assert data["feedback_by_month"]["2026-10"]["in_30_seconds"] == ["October words."]   # the calendar's feedback
    assert data["so_far"] == {"name": "December 2026 so far"}
    assert '"so_far": null' in oct_                                                # only the run month's page
    assert (root / "2026-11" / "report.pdf").read_bytes().startswith(b"%PDF")
    assert site.printed == ["2026-11", "2026-10"]
    again = build_site(db, out, template=tpl, run_month="2026-11", so_far={"name": "December 2026 so far"})
    assert again.printed == [] and (root / "2026-10" / "report.pdf").exists()      # unchanged pages: PDFs reused
    db.close()


def test_a_failed_pdf_still_publishes_the_page(tmp_path):
    db, tpl = _two_months(tmp_path)

    def broken(*a, **k):
        raise RuntimeError("no browser")
    site = build_site(db, tmp_path / "output", template=tpl, make_pdf=broken)
    assert len(site.problems) == 2 and "PDF of November 2026 failed: no browser" in site.problems
    index = (site.site_dir / "index.html").read_text(encoding="utf-8")
    assert "PDF not available" in index and (site.site_dir / "2026-11" / "index.html").exists()
    db.close()


# ---------- the PDF ----------
@pytest.mark.real_pdf
def test_a_real_pdf_with_the_installed_browser(tmp_path):
    from koc_review.delivery.pdf import find_browser, header_footer, make_report_pdf
    if not find_browser():
        pytest.skip("no Edge or Chrome on this machine")
    page = tmp_path / "p.html"
    page.write_text("<html><body>" + "<p>Line</p>" * 400 + "<details><summary>How</summary>" + "<p>Hidden</p>" * 400 +
                    "</details></body></html>", encoding="utf-8")       # the closed details stay closed
    pdf = make_report_pdf(page, tmp_path / "out" / "r.pdf", "November 2026")
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF") and len(data) > 2000 and data.count(b"/Type /Page") >= 3
    head, foot = header_footer("November <2026>")
    assert "November &lt;2026&gt;" in head and 'class="pageNumber"' in foot and 'class="totalPages"' in foot


def test_the_sync_prints_a_draft_pdf_and_never_publishes(tmp_path, fetched):
    result, _ = fetched
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    out = tmp_path / "output"
    cf = FakeCloudflare()
    rr = R.run_monthly("2026-11", dry_run=False, no_email=True, out_dir=out, template=tpl,     # not a dry run
                       config=write_cfg(tmp_path), env=ENV | {"PUBLISH": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": "a",
                                                              "CLOUDFLARE_API_TOKEN": SECRET_TOKEN},
                       fetcher=lambda m, c: json.loads(json.dumps(result)), publish_session=cf, make_pdf=fake_pdf)
    assert rr.pdf == out / "reports" / "2026-11-draft.pdf" and rr.pdf.read_bytes() == b"%PDF November 2026 (DRAFT)"
    assert cf.calls == [] and rr.url is None and rr.site_dir is None and not (out / "site").exists()
    log = rr.log_file.read_text(encoding="utf-8")
    assert "Draft PDF: " in log and "Not published: review the draft" in log
    con = sqlite3.connect(out / "history" / "koc_review.db")
    assert con.execute("SELECT COUNT(*) FROM reports").fetchone() == (0,)
    assert con.execute("SELECT COUNT(*) FROM logs").fetchone()[0] > 10                 # the run log is kept
    from koc_review.powerbi.fetch import cross_checks
    assert con.execute("SELECT COUNT(*) FROM checks WHERE kind = 'verify'").fetchone()[0] == len(cross_checks(result))
    assert con.execute("SELECT COUNT(*) FROM coverage").fetchone()[0] > 0


def fake_pdf(page, out, title, env=None):
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"%PDF " + title.encode())
    return out


# ---------- publishing ----------
class Resp:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


class FakeCloudflare:
    """Records the Direct Upload calls and answers like Cloudflare."""

    def __init__(self, have=()):
        self.calls, self.have = [], set(have)

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, headers, None))
        return Resp(200, {"success": True, "result": {"jwt": "jwt-1"}})

    def post(self, url, headers=None, json=None, files=None, timeout=None):
        self.calls.append(("POST", url, headers, json if json is not None else files))
        if url.endswith("check-missing"):
            return Resp(200, {"success": True, "result": [h for h in json["hashes"] if h not in self.have]})
        if url.endswith("deployments"):
            return Resp(200, {"success": True, "result": {"id": "dep1", "url": "https://abc.koc-monthly-review.pages.dev"}})
        return Resp(200, {"success": True, "result": True})


class Boom:
    def get(self, *a, **k):
        raise ConnectionError(f"connection reset (token {SECRET_TOKEN})")

    post = get


def _site(tmp_path):
    db, tpl = _two_months(tmp_path)
    build_site(db, tmp_path / "output", template=tpl)
    db.close()
    return tmp_path / "output" / "site"


def test_publish_site_uses_the_direct_upload_api(tmp_path):
    site = _site(tmp_path)
    s = publish_settings({"PUBLISH": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": "acc", "CLOUDFLARE_API_TOKEN": SECRET_TOKEN,
                          "PUBLIC_BASE_URL": "https://reports.kingofcards.in/"})
    cf = FakeCloudflare()
    dep = publish_site(site, s, session=cf)
    urls = [c[1].split("/client/v4")[1] for c in cf.calls]
    assert urls == ["/accounts/acc/pages/projects/koc-monthly-review/upload-token", "/pages/assets/check-missing",
                    "/pages/assets/upload", "/pages/assets/upsert-hashes",
                    "/accounts/acc/pages/projects/koc-monthly-review/deployments"]
    assert cf.calls[0][2] == {"Authorization": f"Bearer {SECRET_TOKEN}"} and cf.calls[1][2] == {"Authorization": "Bearer jwt-1"}
    manifest = json.loads(cf.calls[-1][3]["manifest"][1])
    assert sorted(manifest) == ["/2026-10/index.html", "/2026-10/report.pdf", "/2026-11/index.html",
                                "/2026-11/report.pdf", "/index.html", "/robots.txt"]
    assert "_headers" in cf.calls[-1][3] and all(len(h) == 32 for h in manifest.values())
    uploaded = cf.calls[2][3]
    assert {u["metadata"]["contentType"] for u in uploaded} >= {"text/html", "application/pdf"}
    assert dep["files"] == 6 and dep["uploaded"] == 6 and s.urls("2026-11") == (
        "https://reports.kingofcards.in/2026-11/", "https://reports.kingofcards.in/2026-11/report.pdf")
    cf2 = FakeCloudflare(have=manifest.values())                       # nothing new: no upload call
    assert publish_site(site, s, session=cf2)["uploaded"] == 0
    assert not any(c[1].endswith("/assets/upload") for c in cf2.calls)


def test_publish_errors_are_clear_and_never_show_the_token(tmp_path):
    site = _site(tmp_path)
    with pytest.raises(PublishError, match="CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN"):
        publish_site(site, publish_settings({"PUBLISH": "cloudflare"}))
    with pytest.raises(PublishError, match="use off or cloudflare"):
        publish_settings({"PUBLISH": "yes"})
    s = PublishSettings("cloudflare", "acc", SECRET_TOKEN)
    assert SECRET_TOKEN not in repr(s) and s.public_url == "https://koc-monthly-review.pages.dev"

    class Denied(FakeCloudflare):
        def get(self, *a, **k):
            return Resp(403, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})
    with pytest.raises(PublishError) as e:
        publish_site(site, s, session=Denied())
    assert "HTTP 403: 10000: Authentication error" in str(e.value) and "Cloudflare Pages: Edit" in str(e.value)
    with pytest.raises(PublishError) as e:
        publish_site(site, s, session=Boom())
    assert SECRET_TOKEN not in str(e.value) and "ConnectionError" in str(e.value)
    assert [p for p, _ in site_files(site)][0] == "/2026-10/index.html"


def _run(tmp_path, fetched, env, session=None, dry_run=False):
    """Sync the month (a draft), then approve it: publishing happens at approve."""
    from koc_review.delivery.approve import approve_month
    result, _ = fetched
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    out = tmp_path / "output"
    if H.month_state("2026-11", out / "history" / "koc_review.db"):
        H.reopen_month("2026-11", "Admin", out / "history" / "koc_review.db")
    rr = R.run_monthly("2026-11", dry_run=dry_run, no_email=True, out_dir=out, template=tpl,
                       config=write_cfg(tmp_path), env=ENV | env, make_pdf=fake_pdf,
                       fetcher=lambda m, c: json.loads(json.dumps(result)), publish_session=session)
    said = []
    ar = approve_month("2026-11", "Admin", yes=True, no_email=True, env=ENV | env, out_dir=out, template=tpl,
                       refresh_checker=None, make_pdf=fake_pdf, publish_session=session, say=said.append)
    ar.said, ar.sync = "\n".join(said), rr
    return ar


def test_publish_is_skipped_when_publish_is_off(tmp_path, fetched):
    cf = FakeCloudflare()
    ar = _run(tmp_path, fetched, {"PUBLISH": "off", "CLOUDFLARE_ACCOUNT_ID": "acc",
                                  "CLOUDFLARE_API_TOKEN": SECRET_TOKEN}, session=cf)
    assert cf.calls == [] and ar.url is None and ar.site_dir.exists() and ar.code == 0
    assert "Publish skipped (PUBLISH=off)" in ar.said
    assert H.list_reports(tmp_path / "output" / "history" / "koc_review.db") == []
    ar = _run(tmp_path, fetched, {}, session=cf)                              # unset = off
    assert cf.calls == [] and "Publish skipped (PUBLISH=off)" in ar.said


def test_a_published_run_records_the_report(tmp_path, fetched):
    cf = FakeCloudflare()
    ar = _run(tmp_path, fetched, {"PUBLISH": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": "acc",
                                  "CLOUDFLARE_API_TOKEN": SECRET_TOKEN, "PUBLIC_BASE_URL": "https://reports.example.in"},
              session=cf)
    assert ar.url == "https://reports.example.in/2026-11/" and cf.calls and ar.code == 0
    (rep,) = H.list_reports(tmp_path / "output" / "history" / "koc_review.db")
    assert (rep["run_id"], rep["month"], rep["pdf_url"]) == (ar.run_id, "2026-11",
                                                             "https://reports.example.in/2026-11/report.pdf")
    assert rep["file_size"] == ar.pdf.stat().st_size and len(rep["checksum"]) == 64 and rep["published_at"]


# ---------- no secrets in logs ----------
def test_no_secrets_in_the_log_file_the_logs_table_or_the_problems(tmp_path, fetched):
    env = {"PUBLISH": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": "acc", "CLOUDFLARE_API_TOKEN": SECRET_TOKEN,
           "MYSQL_PASSWORD": SECRET_PW, "SMTP_PASSWORD": "smtp-Secret-999"}
    ar = _run(tmp_path, fetched, env, session=Boom())
    assert ar.code == 1 and any(p.startswith("Publish to Cloudflare Pages failed") for p in ar.problems)
    assert H.month_state("2026-11", tmp_path / "output" / "history" / "koc_review.db")["status"] == "approved"
    con = sqlite3.connect(tmp_path / "output" / "history" / "koc_review.db")
    stored = " ".join(m for (m,) in con.execute("SELECT message FROM logs")) + \
        " ".join(e or "" for (e,) in con.execute("SELECT errors FROM runs"))
    for text in (ar.sync.log_file.read_text(encoding="utf-8"), stored, " ".join(ar.problems), ar.said):
        for secret in (SECRET_TOKEN, SECRET_PW, "smtp-Secret-999"):
            assert secret not in text
    assert H.list_reports(tmp_path / "output" / "history" / "koc_review.db") == []    # failed: no reports row


def test_redact_filter():
    import logging
    env = {"MYSQL_PASSWORD": SECRET_PW, "CLOUDFLARE_API_TOKEN": SECRET_TOKEN, "GEMINI_API_KEY": "", "SMTP_PASSWORD": "ab"}
    assert secret_values(env) == [SECRET_TOKEN, SECRET_PW]                    # too short / empty: left alone
    assert redact(f"a {SECRET_PW} b", secret_values(env)) == "a *** b"
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "token=%s pw=%s", (SECRET_TOKEN, SECRET_PW), None)
    RedactSecrets(env).filter(rec)
    assert rec.getMessage() == "token=*** pw=***"
