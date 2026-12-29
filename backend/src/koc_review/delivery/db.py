"""The history database: SQLite (default, backend/output/history/koc_review.db) or MySQL (AWS RDS),
chosen by DB_BACKEND=sqlite|mysql in .env. One schema for both, kept in `schema_version`.

Tables (schema 9)
  schema_version  version, applied_at                     (one row per migration applied)
  runs            id, month, started_at, finished_at, status, feedback_source, feedback_model, errors,
                  approval (draft | approved | reopened; NULL for a failed run), approved_by, approved_at,
                  datasets (the Power BI dataset ids read, JSON), refreshed_at (their latest refresh known
                  when the run fetched), approval_note (an approval with --force: who, why and what had
                  changed), pruned_at (a draft whose rows were deleted 90 days after the month's approval;
                  the run row and its summary stay), started_by (who started the sync: an admin's
                  email from the admin page, "schedule" for the daily job, else the computer's user)
  months          month, status (draft | approved), run_id (the latest draft, or the approved run),
                  synced_at, approved_run_id, approved_by, approved_at, reopened_by, reopened_at,
                  approval_note, reopen_reason
                  (one row per month: a month has at most one approved run; earlier drafts stay in runs)
  kpi_values      run_id, dept, kpi, kpi_key, month, value, num, den, base, change_pct, status, basis
                  (+ the target-era and average-era columns, kept for old rows)
  summary         run_id, dept ('overall' for the company), better, steady, worse, up, down, judged, verdict
  breakdowns      run_id, dept, kind (breakdown | segment), name, month, item, column_key, value
                  (the report month's rows; item is a branch, courier, lead source or a staff member's
                  name: staff names are stored, access to the database is admin-only)
  feedback        run_id, kind (comparison | this_month_only), written_by, model, json
  checks          run_id, kind (hand_reading | verify), dept, kpi, kpi_key, month, label, ours, theirs,
                  result, source, read_on
  coverage        run_id, report, dept, kpi, headline, first_month, months, gaps, note
  snapshots       run_id, month, json (the dashboard data + analysis: what rebuilds the month's page)
  reports         id, run_id, month, dashboard_url, pdf_url, published_at, file_size, checksum
  logs            run_id, at, level, message
  users           id, email (unique, lower-case), name, role (admin | reviewer | viewer), active (1 | 0),
                  created_by, created_at, updated_by, updated_at, last_login_at, password_hash (argon2id;
                  never the password), must_change_password (1 | 0), failed_logins, locked_until,
                  password_changed_at
  sessions        id, token_hash (sha256 of the cookie's random token), user_id, created_at, expires_at,
                  last_seen_at, ip, user_agent                    (admin page sign-ins)
  password_resets id, token_hash (sha256 of the emailed link's token), user_id, created_at, expires_at, used_at
  user_audit      id, at, by_email, user_email, action (added | role changed | deactivated |
                  reactivated | login | login failed | locked | password changed | password reset), detail
  scores          legacy (before schema 2), never written

Only aggregates are stored (the numbers the dashboard shows), never customer names, phone numbers,
addresses or raw rows.

Every write of a run goes through `Database.transaction()`: all of it is saved, or none of it.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..paths import OUTPUT_DIR

HISTORY_DIR = OUTPUT_DIR / "history"          # git-ignored (backend/output/*)
DB_FILE = HISTORY_DIR / "koc_review.db"
SCHEMA_VERSION = 9
BACKENDS = ("sqlite", "mysql")


class DatabaseError(Exception):
    """The history database can't be used (bad setting, can't connect): the run stops before writing."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- schema ----------
# column types: id (auto-increment key), int, real, str (short text, indexable), text, json (long text)
TABLES: dict[str, list[tuple[str, str]]] = {
    "schema_version": [("version", "int"), ("applied_at", "str")],
    "runs": [("id", "id"), ("month", "str"), ("started_at", "str"), ("finished_at", "str"), ("status", "str"),
             ("feedback_source", "str"), ("errors", "text"), ("feedback_model", "str"), ("approval", "str"),
             ("approved_by", "str"), ("approved_at", "str"), ("datasets", "text"), ("refreshed_at", "str"),
             ("approval_note", "text"), ("pruned_at", "str"), ("started_by", "str")],
    "months": [("month", "str"), ("status", "str"), ("run_id", "int"), ("synced_at", "str"),
               ("approved_run_id", "int"), ("approved_by", "str"), ("approved_at", "str"),
               ("reopened_by", "str"), ("reopened_at", "str"), ("approval_note", "text"),
               ("reopen_reason", "text")],
    "kpi_values": [("run_id", "int"), ("dept", "str"), ("kpi", "str"), ("month", "str"), ("value", "real"),
                   ("num", "real"), ("den", "real"), ("target", "real"), ("target_source", "str"),
                   ("status", "str"), ("points", "real"), ("kpi_key", "str"), ("usual", "real"),
                   ("vs_usual", "real"), ("basis", "str"), ("base", "real"), ("change_pct", "real")],
    "scores": [("run_id", "int"), ("dept", "str"), ("score", "int"), ("points", "real"), ("count", "int")],
    "summary": [("run_id", "int"), ("dept", "str"), ("better", "int"), ("steady", "int"), ("worse", "int"),
                ("up", "int"), ("down", "int"), ("judged", "int"), ("verdict", "str")],
    "breakdowns": [("run_id", "int"), ("dept", "str"), ("kind", "str"), ("name", "str"), ("month", "str"),
                   ("item", "str"), ("column_key", "str"), ("value", "real")],
    "feedback": [("run_id", "int"), ("json", "json"), ("kind", "str"), ("written_by", "str"), ("model", "str")],
    "checks": [("run_id", "int"), ("kind", "str"), ("dept", "str"), ("kpi", "str"), ("kpi_key", "str"),
               ("month", "str"), ("label", "text"), ("ours", "real"), ("theirs", "real"), ("result", "text"),
               ("source", "text"), ("read_on", "str")],
    "coverage": [("run_id", "int"), ("report", "str"), ("dept", "str"), ("kpi", "str"), ("headline", "int"),
                 ("first_month", "str"), ("months", "int"), ("gaps", "text"), ("note", "text")],
    "snapshots": [("run_id", "int"), ("month", "str"), ("json", "json")],
    "reports": [("id", "id"), ("run_id", "int"), ("month", "str"), ("dashboard_url", "text"), ("pdf_url", "text"),
                ("published_at", "str"), ("file_size", "int"), ("checksum", "str")],
    "logs": [("run_id", "int"), ("at", "str"), ("level", "str"), ("message", "text")],
    # who may use the admin page and see the reports (sign-in is Cloudflare Access: no passwords here)
    "users": [("id", "id"), ("email", "str"), ("name", "str"), ("role", "str"), ("active", "int"),
              ("created_by", "str"), ("created_at", "str"), ("updated_by", "str"), ("updated_at", "str"),
              ("last_login_at", "str"), ("password_hash", "text"), ("must_change_password", "int"),
              ("failed_logins", "int"), ("locked_until", "str"), ("password_changed_at", "str")],
    "user_audit": [("id", "id"), ("at", "str"), ("by_email", "str"), ("user_email", "str"), ("action", "str"),
                   ("detail", "text")],
    "sessions": [("id", "id"), ("token_hash", "str"), ("user_id", "int"), ("created_at", "str"), ("expires_at", "str"),
                 ("last_seen_at", "str"), ("ip", "str"), ("user_agent", "text")],
    "password_resets": [("id", "id"), ("token_hash", "str"), ("user_id", "int"), ("created_at", "str"),
                        ("expires_at", "str"), ("used_at", "str")],
}
NOT_NULL = {("runs", "month"), ("runs", "started_at"), ("runs", "status"), ("kpi_values", "run_id"),
            ("kpi_values", "dept"), ("kpi_values", "kpi"), ("kpi_values", "month"), ("summary", "run_id"),
            ("summary", "dept"), ("feedback", "run_id"), ("feedback", "json"), ("scores", "run_id"),
            ("scores", "dept"), ("months", "month"), ("months", "status"), ("users", "email"),
            ("users", "role"), ("users", "active"), ("user_audit", "at"), ("user_audit", "user_email"),
            ("user_audit", "action"), ("sessions", "token_hash"), ("sessions", "user_id"),
            ("sessions", "expires_at"), ("password_resets", "token_hash"), ("password_resets", "user_id"),
            ("password_resets", "expires_at")}
UNIQUE = {("users", "email"), ("sessions", "token_hash"), ("password_resets", "token_hash")}
INDEXES = {"runs": ["month"], "kpi_values": ["run_id"], "summary": ["run_id"], "breakdowns": ["run_id"],
           "feedback": ["run_id"], "checks": ["run_id"], "coverage": ["run_id"], "snapshots": ["run_id"],
           "reports": ["month"], "logs": ["run_id"], "months": ["month"], "user_audit": ["user_email"],
           "sessions": ["user_id"], "password_resets": ["user_id"]}
# the tables a run writes (a superseded draft keeps its rows, as history)
RUN_TABLES = ("kpi_values", "summary", "scores", "feedback", "breakdowns", "checks", "coverage", "snapshots")
TYPES = {"sqlite": {"id": "INTEGER PRIMARY KEY AUTOINCREMENT", "int": "INTEGER", "real": "REAL", "str": "TEXT",
                    "text": "TEXT", "json": "TEXT"},
         "mysql": {"id": "BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY", "int": "BIGINT", "real": "DOUBLE",
                   "str": "VARCHAR(255)", "text": "TEXT", "json": "LONGTEXT"}}


def create_table_sql(dialect: str, table: str) -> list[str]:
    """CREATE TABLE IF NOT EXISTS (+ its indexes) in the dialect."""
    t = TYPES[dialect]
    cols = [f"  {c} {t[typ]}" + (" NOT NULL" if (table, c) in NOT_NULL else "") +
            (" UNIQUE" if (table, c) in UNIQUE else "") for c, typ in TABLES[table]]
    if dialect == "mysql":
        cols += [f"  INDEX {table}_{c} ({c})" for c in INDEXES.get(table, [])]
        return [f"CREATE TABLE IF NOT EXISTS {table} (\n" + ",\n".join(cols) +
                "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"]
    out = [f"CREATE TABLE IF NOT EXISTS {table} (\n" + ",\n".join(cols) + "\n)"]
    out += [f"CREATE INDEX IF NOT EXISTS {table}_{c} ON {table}({c})" for c in INDEXES.get(table, [])]
    return out


def schema_sql(dialect: str) -> list[str]:
    return [s for table in TABLES for s in create_table_sql(dialect, table)]


# ---------- the connection ----------
class Database:
    """A DB-API connection with one SQL style for both backends: write `?` placeholders (turned into
    %s for MySQL); rows come back as dicts."""

    def __init__(self, con: Any, dialect: str, label: str, path: Path | None = None):
        if dialect not in BACKENDS:
            raise DatabaseError(f"unknown database backend {dialect!r}")
        self.con, self.dialect, self.label, self.path = con, dialect, label, path
        self._depth = 0

    def __repr__(self) -> str:
        return f"Database({self.label})"

    # SQL
    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.dialect == "mysql" else sql

    def execute(self, sql: str, params: tuple | list = ()) -> Any:
        cur = self.con.cursor()
        cur.execute(self._sql(sql), tuple(params))
        return cur

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        cur = self.execute(sql, params)
        names = [d[0] for d in cur.description or []]
        return [r if isinstance(r, dict) else dict(zip(names, r)) for r in cur.fetchall()]

    def scalar(self, sql: str, params: tuple | list = ()) -> Any:
        rows = self.query(sql, params)
        return next(iter(rows[0].values())) if rows else None

    def insert(self, table: str, row: dict) -> int:
        cols = list(row)
        cur = self.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           [row[c] for c in cols])
        return int(cur.lastrowid or 0)

    @contextmanager
    def transaction(self) -> Iterator["Database"]:
        """All the writes inside are saved together or not at all (nested calls join the outer one)."""
        if self._depth:
            self._depth += 1
            try:
                yield self
            finally:
                self._depth -= 1
            return
        self._begin()
        self._depth = 1
        try:
            yield self
        except BaseException:
            self._depth = 0
            self.con.rollback()
            raise
        self._depth = 0
        self.con.commit()

    def _begin(self) -> None:
        if self.dialect == "sqlite":
            if self.con.in_transaction:
                self.con.commit()
            self.con.execute("BEGIN")
        else:
            self.con.begin()

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:  # noqa: BLE001 - closing a broken connection must not hide the real error
            pass

    # introspection
    def tables(self) -> list[str]:
        if self.dialect == "sqlite":
            rows = self.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        else:
            rows = self.query("SELECT table_name AS name FROM information_schema.tables WHERE table_schema = DATABASE()")
        return sorted(r["name"] for r in rows)

    def columns(self, table: str) -> list[str]:
        if self.dialect == "sqlite":
            return [r["name"] for r in self.query(f"PRAGMA table_info({table})")]
        return [r["name"] for r in self.query(
            "SELECT column_name AS name FROM information_schema.columns WHERE table_schema = DATABASE() "
            "AND table_name = ? ORDER BY ordinal_position", (table,))]

    def server_version(self) -> str:
        if self.dialect == "sqlite":
            return f"SQLite {sqlite3.sqlite_version}"
        return f"MySQL {self.scalar('SELECT VERSION()')}"

    def table_counts(self) -> dict[str, int]:
        have = set(self.tables())
        return {t: int(self.scalar(f"SELECT COUNT(*) FROM {t}")) for t in TABLES if t in have}

    def version(self) -> int:
        """The schema version: the schema_version table, or for a SQLite file from before schema 4 its
        PRAGMA user_version (0-3); 0 for an empty database."""
        have = set(self.tables())
        if "schema_version" in have:
            v = self.scalar("SELECT MAX(version) FROM schema_version")
            if v is not None:
                return int(v)
        if self.dialect == "sqlite" and "runs" in have:
            return int(self.scalar("PRAGMA user_version") or 0)
        return 0


# ---------- migrations ----------
# columns added by schema 2 and 3 to a SQLite file of an older schema (rows written before keep NULL)
LEGACY_COLUMNS = (("runs", "feedback_model", "TEXT"), ("kpi_values", "kpi_key", "TEXT"),
                  ("kpi_values", "usual", "REAL"), ("kpi_values", "vs_usual", "REAL"),
                  ("kpi_values", "basis", "TEXT"), ("kpi_values", "base", "REAL"), ("kpi_values", "change_pct", "REAL"))


def _to_v3(db: Database) -> None:
    for table, col, typ in LEGACY_COLUMNS:
        if col not in db.columns(table):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    db.execute("UPDATE kpi_values SET basis = 'target' WHERE basis IS NULL")


def _to_v4(db: Database) -> None:
    """New tables; dept_summary becomes summary; feedback gets kind / written_by / model; the JSON
    snapshots of current runs go into `snapshots` (and their breakdowns into `breakdowns`)."""
    for table in TABLES:
        for s in create_table_sql(db.dialect, table):
            db.execute(s)
    have = db.columns("feedback")
    for col in ("kind", "written_by", "model"):
        if col not in have:
            db.execute(f"ALTER TABLE feedback ADD COLUMN {col} {TYPES[db.dialect]['str']}")
    if "dept_summary" in db.tables():
        db.execute("INSERT INTO summary (run_id, dept, better, steady, worse, up, down, judged, verdict) "
                   "SELECT run_id, dept, better, steady, worse, up, down, judged, verdict FROM dept_summary")
        db.execute("DROP TABLE dept_summary")
    db.execute("UPDATE feedback SET written_by = (SELECT feedback_source FROM runs WHERE runs.id = feedback.run_id), "
               "model = (SELECT feedback_model FROM runs WHERE runs.id = feedback.run_id) WHERE kind IS NULL")
    for r in db.query("SELECT run_id, json FROM feedback WHERE kind IS NULL"):
        try:
            fb = json.loads(r["json"])
        except ValueError:
            fb = None
        if isinstance(fb, dict) and "this_month_only" in fb:
            tmo = fb.pop("this_month_only")
            db.execute("UPDATE feedback SET json = ? WHERE run_id = ? AND kind IS NULL",
                       (json.dumps(fb, ensure_ascii=False), r["run_id"]))
            db.execute("INSERT INTO feedback (run_id, json, kind, written_by, model) SELECT run_id, ?, "
                       "'this_month_only', written_by, model FROM feedback WHERE run_id = ? AND kind IS NULL",
                       (json.dumps(tmo, ensure_ascii=False), r["run_id"]))
    db.execute("UPDATE feedback SET kind = 'comparison' WHERE kind IS NULL")
    if db.path is not None:                                    # the JSON snapshots beside the SQLite file
        from .history import breakdown_rows
        for run in db.query("SELECT id, month FROM runs WHERE status IN ('ok', 'partial')"):
            snap = db.path.parent / f"{run['month']}.json"
            try:
                s = json.loads(snap.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if s.get("run_id") != run["id"] or not isinstance(s.get("data"), dict):
                continue
            db.insert("snapshots", {"run_id": run["id"], "month": run["month"],
                                    "json": json.dumps(s, ensure_ascii=False)})
            for row in breakdown_rows(s["data"], run["month"]):
                db.insert("breakdowns", {"run_id": run["id"], **row})


RUN_APPROVAL_COLUMNS = ("approval", "approved_by", "approved_at", "datasets", "refreshed_at")
V6_COLUMNS = (("runs", "approval_note", "text"), ("runs", "pruned_at", "str"), ("months", "approval_note", "text"))
V7_COLUMNS = (("runs", "started_by", "str"), ("months", "reopen_reason", "text"))
V9_COLUMNS = (("users", "password_hash", "text"), ("users", "must_change_password", "int"),
              ("users", "failed_logins", "int"), ("users", "locked_until", "str"), ("users", "password_changed_at", "str"))


def _to_v5(db: Database) -> None:
    """Draft / approved: new runs columns and the months table. A month whose report was already
    published (a reports row) counts as approved by "before approvals"; every other month with a good
    run is a draft. Safe to run again (MySQL commits each ALTER on its own)."""
    have = db.columns("runs")
    for col in RUN_APPROVAL_COLUMNS:
        if col not in have:
            typ = TYPES[db.dialect]["text" if col == "datasets" else "str"]
            db.execute(f"ALTER TABLE runs ADD COLUMN {col} {typ}")
    for s in create_table_sql(db.dialect, "months"):
        db.execute(s)
    done = {r["month"] for r in db.query("SELECT month FROM months")}
    current: dict[str, dict] = {}
    for r in db.query("SELECT id, month, finished_at, started_at FROM runs WHERE status IN ('ok', 'partial') ORDER BY id"):
        current[r["month"]] = r
    for month, r in sorted(current.items()):
        if month in done:
            continue
        pub = db.query("SELECT run_id, published_at FROM reports WHERE month = ? ORDER BY id DESC", (month,))
        synced = r["finished_at"] or r["started_at"]
        if pub:
            rid = pub[0]["run_id"] or r["id"]
            db.insert("months", {"month": month, "status": "approved", "run_id": rid, "synced_at": synced,
                                 "approved_run_id": rid, "approved_by": "before approvals",
                                 "approved_at": pub[0]["published_at"]})
            db.execute("UPDATE runs SET approval = 'approved', approved_by = 'before approvals', approved_at = ? "
                       "WHERE id = ?", (pub[0]["published_at"], rid))
        else:
            db.insert("months", {"month": month, "status": "draft", "run_id": r["id"], "synced_at": synced})
    db.execute("UPDATE runs SET approval = 'draft' WHERE approval IS NULL AND status IN ('ok', 'partial', 'superseded')")


def _to_v6(db: Database) -> None:
    """--force approvals keep a note; pruned drafts are marked. Safe to run again."""
    for table, col, typ in V6_COLUMNS:
        if col not in db.columns(table):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {TYPES[db.dialect][typ]}")


def _to_v7(db: Database) -> None:
    """Who started a sync; why a month was reopened. Safe to run again."""
    for table, col, typ in V7_COLUMNS:
        if col not in db.columns(table):
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {TYPES[db.dialect][typ]}")


def _to_v8(db: Database) -> None:
    """Users and their audit trail. Safe to run again."""
    for table in ("users", "user_audit"):
        for sql in create_table_sql(db.dialect, table):
            db.execute(sql)


def _to_v9(db: Database) -> None:
    """Passwords for the admin page (hashes only), sign-in sessions and reset links. Safe to run again."""
    have = db.columns("users")
    for table, col, typ in V9_COLUMNS:
        if col not in have:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {TYPES[db.dialect][typ]}")
    for table in ("sessions", "password_resets"):
        for sql in create_table_sql(db.dialect, table):
            db.execute(sql)


def migrate(db: Database) -> bool:
    """Bring the database up to SCHEMA_VERSION without losing rows. True if anything changed. A SQLite
    file with history is first copied to koc_review.pre-v<N>.db. (SQLite rolls a failed migration back
    whole; MySQL commits each CREATE / ALTER as it goes, so a failed one is safe to run again: every
    step checks first.)"""
    version = db.version()
    if version >= SCHEMA_VERSION:
        return False
    if version == 0 and "runs" not in db.tables():             # a new database: the whole schema at once
        with db.transaction():
            for s in schema_sql(db.dialect):
                db.execute(s)
            db.insert("schema_version", {"version": SCHEMA_VERSION, "applied_at": now()})
        if db.dialect == "sqlite":
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return True
    if db.dialect == "sqlite" and db.path is not None and db.path.exists() and db.scalar("SELECT COUNT(*) FROM runs"):
        backup = db.path.with_name(db.path.stem + f".pre-v{SCHEMA_VERSION}" + db.path.suffix)
        if not backup.exists():
            shutil.copy2(db.path, backup)
    with db.transaction():
        if version < 3:
            for table in ("runs", "kpi_values", "scores", "feedback"):     # a very old file may lack some
                for s in create_table_sql(db.dialect, table):
                    db.execute(s)
            _to_v3(db)
        if version < 4:
            _to_v4(db)
        if version < 5:
            _to_v5(db)
        if version < 6:
            _to_v6(db)
        if version < 7:
            _to_v7(db)
        if version < 8:
            _to_v8(db)
        _to_v9(db)
        db.insert("schema_version", {"version": SCHEMA_VERSION, "applied_at": now()})
    if db.dialect == "sqlite":
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return True


# ---------- opening ----------
@dataclass(frozen=True)
class MySQLSettings:
    host: str = ""
    port: int = 3306
    database: str = "koc_review"
    user: str = ""
    password: str = ""
    ssl: bool = True
    ssl_ca: str = ""

    def __repr__(self) -> str:                                  # never print the password
        return (f"MySQLSettings(host={self.host!r}, port={self.port}, database={self.database!r}, "
                f"user={self.user!r}, password={'***' if self.password else ''!r}, ssl={self.ssl})")

    __str__ = __repr__

    @property
    def label(self) -> str:
        return f"MySQL {self.user}@{self.host}:{self.port}/{self.database}"

    def missing(self) -> list[str]:
        return [k for k, v in (("MYSQL_HOST", self.host), ("MYSQL_DATABASE", self.database),
                               ("MYSQL_USER", self.user), ("MYSQL_PASSWORD", self.password)) if not v]


def backend(env: dict) -> str:
    b = (env.get("DB_BACKEND") or "sqlite").strip().lower()
    if b not in BACKENDS:
        raise DatabaseError(f"DB_BACKEND={b!r} in .env: use sqlite or mysql")
    return b


def mysql_settings(env: dict) -> MySQLSettings:
    from ..settings import env_flag
    port = (env.get("MYSQL_PORT") or "3306").strip()
    if not port.isdigit():
        raise DatabaseError(f"MYSQL_PORT={port!r} in .env is not a number")
    return MySQLSettings(host=env.get("MYSQL_HOST", ""), port=int(port),
                         database=env.get("MYSQL_DATABASE") or env.get("MYSQL_DB") or "koc_review",  # MYSQL_DB: alias
                         user=env.get("MYSQL_USER", ""),
                         password=env.get("MYSQL_PASSWORD", ""), ssl=env_flag(env, "MYSQL_SSL", True),
                         ssl_ca=env.get("MYSQL_SSL_CA", ""))


def connect_mysql(s: MySQLSettings, connector: Any = None) -> Database:
    """Connect with PyMySQL (pure Python). Errors name the server and user, never the password."""
    missing = s.missing()
    if missing:
        raise DatabaseError(f"DB_BACKEND=mysql but these are empty in .env: {', '.join(missing)}")
    if connector is None:
        try:
            import pymysql
        except ImportError:
            raise DatabaseError("DB_BACKEND=mysql needs PyMySQL: python -m pip install PyMySQL") from None
        connector = pymysql.connect
    kw: dict[str, Any] = {"host": s.host, "port": s.port, "user": s.user, "password": s.password,
                          "database": s.database, "charset": "utf8mb4", "autocommit": False,
                          "connect_timeout": 10, "read_timeout": 120, "write_timeout": 120}
    if s.ssl:   # encrypted; with MYSQL_SSL_CA (the RDS certificate bundle) the server's certificate is checked too
        kw["ssl"] = {"ca": s.ssl_ca} if s.ssl_ca else {"check_hostname": False}
    try:
        con = connector(**kw)
    except Exception as e:  # noqa: BLE001 - every driver error becomes one clear message
        reason = e.args[1] if len(getattr(e, "args", ())) > 1 else str(e)
        reason = str(reason).replace(s.password, "***") if s.password else str(reason)
        raise DatabaseError(f"can't connect to {s.label}: {reason}") from None
    return Database(con, "mysql", s.label)


def connect_sqlite(path: Path = DB_FILE) -> Database:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None)          # transactions are explicit (Database.transaction)
    return Database(con, "sqlite", f"SQLite {path}", path)


def open_database(env: dict | None = None, sqlite_path: Path = DB_FILE, connector: Any = None,
                  migrate_now: bool = True) -> Database:
    """The history database DB_BACKEND names, migrated to the current schema."""
    from ..settings import read_env
    env = read_env() if env is None else env
    db = connect_mysql(mysql_settings(env), connector) if backend(env) == "mysql" else connect_sqlite(sqlite_path)
    if migrate_now:
        try:
            migrate(db)
        except DatabaseError:
            db.close()
            raise
        except Exception as e:  # noqa: BLE001
            db.close()
            raise DatabaseError(f"can't prepare the tables in {db.label}: {type(e).__name__}: {e}") from None
    return db


# ---------- commands ----------
def check_text(db: Database) -> str:
    """`db check`: where, which server, schema version and rows per table."""
    counts = db.table_counts()
    lines = [f"Connected: {db.label}", f"Server: {db.server_version()}", f"Schema version: {db.version()}",
             "", f"{'Table':16} {'Rows':>8}", "-" * 25]
    lines += [f"{t:16} {n:>8}" for t, n in counts.items()]
    return "\n".join(lines)


def copy_database(src: Database, dst: Database) -> dict[str, tuple[int, int]]:
    """Copy every row of src into dst (both migrated), in one transaction. Idempotent: a run already in
    dst (same id, month and started_at) is skipped with all its rows. Run ids are kept, so the copy
    matches the original. Returns {table: (rows copied, rows now in dst)}."""
    if src.version() < SCHEMA_VERSION or dst.version() < SCHEMA_VERSION:
        raise DatabaseError("both databases must be migrated first")
    have = {(r["id"], r["month"], r["started_at"]) for r in dst.query("SELECT id, month, started_at FROM runs")}
    clash = {r["id"] for r in dst.query("SELECT id FROM runs")}
    copied = {t: 0 for t in TABLES if t != "schema_version"}
    with dst.transaction():
        new_ids = set()
        for r in src.query("SELECT * FROM runs ORDER BY id"):
            if (r["id"], r["month"], r["started_at"]) in have:
                continue
            if r["id"] in clash:
                raise DatabaseError(f"run {r['id']} in {dst.label} is a different run than in {src.label}: "
                                    "copy into an empty database")
            dst.insert("runs", {c: r.get(c) for c, _ in TABLES["runs"]})
            new_ids.add(r["id"])
            copied["runs"] += 1
        for table, cols in TABLES.items():
            if table in ("schema_version", "runs"):
                continue
            names = [c for c, typ in cols if typ != "id"]
            if table == "months":
                seen_m = {r["month"] for r in dst.query("SELECT month FROM months")}
                rows = [r for r in src.query("SELECT * FROM months") if r["month"] not in seen_m]
            elif table == "users":
                seen_u = {r["email"] for r in dst.query("SELECT email FROM users")}
                rows = [r for r in src.query("SELECT * FROM users ORDER BY id") if r["email"] not in seen_u]
            elif table == "user_audit":
                seen_a = {(r["at"], r["user_email"], r["action"]) for r in dst.query(
                    "SELECT at, user_email, action FROM user_audit")}
                rows = [r for r in src.query("SELECT * FROM user_audit ORDER BY id")
                        if (r["at"], r["user_email"], r["action"]) not in seen_a]
            elif table in ("sessions", "password_resets"):        # short-lived: never copied
                rows = []
            elif table == "reports":
                seen = {(r["run_id"], r["month"], r["published_at"]) for r in dst.query(
                    "SELECT run_id, month, published_at FROM reports")}
                rows = [r for r in src.query("SELECT * FROM reports ORDER BY id")
                        if (r["run_id"], r["month"], r["published_at"]) not in seen]
            else:
                rows = [r for r in src.query(f"SELECT * FROM {table}") if r.get("run_id") in new_ids]
            for r in rows:
                dst.insert(table, {c: r.get(c) for c in names})
            copied[table] += len(rows)
        # (no ALTER TABLE here: in MySQL it would commit half the copy; InnoDB moves the next run id past
        # the copied ids by itself)
    after = dst.table_counts()
    return {t: (n, after.get(t, 0)) for t, n in copied.items()}
