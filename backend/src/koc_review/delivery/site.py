"""The report website (backend/output/site/), rebuilt from the history database on every run:

  index.html             every month in the history, newest first: "Open report" and "Download PDF"
  <YYYY-MM>/index.html   the month's dashboard (the same page as the run's dashboard file; the
                         in-page calendar keeps working, with the written feedback of earlier months)
  <YYYY-MM>/report.pdf   the month's PDF
  robots.txt, _headers   no search engine may index it (and every page has a noindex meta tag)

Logging in is Cloudflare Access's job (docs/DEPLOY.md): the site has no login code.

A month's PDF is printed again only when its page changed (a page's SHA-256 is kept beside its PDF in
backend/output/reports/), so a run reprints its own month and reuses the others.
"""
from __future__ import annotations

import hashlib
import html
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..paths import TEMPLATE_FILE
from ..render.dashboard import render_dashboard
from . import history

NOINDEX = '<meta name="robots" content="noindex, nofollow">'
ROBOTS = "User-agent: *\nDisallow: /\n"
HEADERS = "/*\n  X-Robots-Tag: noindex, nofollow\n  Referrer-Policy: no-referrer\n  X-Content-Type-Options: nosniff\n"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def month_name(m: str) -> str:
    return f"{MONTHS[int(m[5:7]) - 1]} {m[:4]}"


@dataclass
class SiteResult:
    site_dir: Path
    months: list[str] = field(default_factory=list)            # newest first
    pdfs: dict[str, Path] = field(default_factory=dict)        # month -> site/<month>/report.pdf
    printed: list[str] = field(default_factory=list)           # months whose PDF was printed this time
    problems: list[str] = field(default_factory=list)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def page_html(text: str, month: str) -> str:
    """The dashboard page for the site: noindex, and the month in the browser tab."""
    text = text.replace("<head>", "<head>\n" + NOINDEX, 1) if "<head>" in text else NOINDEX + text
    return text.replace("<title>KOC Monthly Review</title>",
                        f"<title>KOC Monthly Review – {html.escape(month_name(month))}</title>", 1)


def index_html(rows: list[dict], generated: str) -> str:
    """The list of months. rows: {month, summary, status, pdf} newest first."""
    items = []
    for r in rows:
        name = html.escape(month_name(r["month"]))
        pdf = (f'<a class="btn" href="{r["month"]}/report.pdf" download>Download PDF</a>' if r.get("pdf")
               else '<span class="none">PDF not available</span>')
        note = f'<span class="sum">{html.escape(r["summary"])}</span>' if r.get("summary") else ""
        partial = ' <span class="tag">some reports failed</span>' if r.get("status") == "partial" else ""
        items.append(f'<li><div><b>{name}</b>{partial}{note}</div><div class="acts">'
                     f'<a class="btn main" href="{r["month"]}/index.html">Open report</a>{pdf}</div></li>')
    body = "\n".join(items) or '<li class="none">No reports yet.</li>'
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{NOINDEX}
<title>KOC Monthly Review – all reports</title>
<style>
:root{{--bg:#f3f4f7;--card:#fff;--line:#e4e7ec;--text:#0f1419;--text2:#535a67;--text3:#7d8491;--series:#257de0;
  --hero1:#0d1424;--hero2:#1d2c52;--gold1:#ecc86a;--watch:#b5730a;--watch-bg:#fcf0d9;
  --shadow:0 1px 2px rgba(15,20,25,.04),0 4px 14px rgba(15,20,25,.04)}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0a0d13;--card:#131821;--line:#242b38;--text:#edf0f5;--text2:#a4abb9;
  --text3:#7b8392;--series:#338ced;--hero1:#0f1830;--hero2:#1a2a55;--watch:#e2a72c;--watch-bg:#2b2211;--shadow:none}}}}
*{{box-sizing:border-box}} html,body{{margin:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,"Helvetica Neue",Arial,sans-serif;
  background:var(--bg);color:var(--text);font-size:15px;line-height:1.5;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:860px;margin:0 auto;padding:28px 18px 40px}}
.hero{{background:linear-gradient(135deg,var(--hero1),var(--hero2));color:#fff;border-radius:16px;padding:26px 24px;margin-bottom:18px}}
.kick{{color:var(--gold1);font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase}}
h1{{margin:6px 0 4px;font-size:28px;line-height:1.2}} .hero p{{margin:0;color:#c7cedc;font-size:13.5px}}
ul{{list-style:none;margin:0;padding:0;background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:var(--shadow)}}
li{{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:16px 20px;border-top:1px solid var(--line);flex-wrap:wrap}}
li:first-child{{border-top:0}} li b{{font-size:16.5px}}
.sum{{display:block;color:var(--text2);font-size:13.5px}}
.tag{{background:var(--watch-bg);color:var(--watch);border-radius:999px;padding:1px 8px;font-size:12px;font-weight:600;margin-left:6px}}
.acts{{display:flex;gap:8px;flex-wrap:wrap}}
.btn{{border:1px solid var(--line);border-radius:9px;padding:7px 13px;color:var(--text);text-decoration:none;font-weight:600;font-size:14px;background:var(--card)}}
.btn:hover{{border-color:var(--series)}} .btn.main{{background:var(--series);border-color:var(--series);color:#fff}}
.none{{color:var(--text3);font-size:13.5px}} .foot{{color:var(--text3);font-size:12.5px;margin-top:14px}}
</style>
</head>
<body>
<div class="wrap">
<div class="hero"><div class="kick">King of Cards · Monthly review</div><h1>All monthly reports</h1>
<p>Each report compares the month with the month before. Newest first.</p></div>
<ul>
{body}
</ul>
<p class="foot">Updated {html.escape(generated)}.</p>
</div>
</body>
</html>
"""


def build_site(db, out_dir: Path, *, template: Path = TEMPLATE_FILE, run_month: str | None = None,
               so_far: dict | None = None, env: dict | None = None,
               make_pdf: Callable[..., Path] | None = None, log: Callable[[str], None] | None = None) -> SiteResult:
    """Rebuild out_dir/site from the database: every month's page and PDF, the index, robots.txt."""
    from . import pdf as pdfmod
    make_pdf = make_pdf or pdfmod.make_report_pdf
    say = log or (lambda _msg: None)
    site = out_dir / "site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir(parents=True)
    snaps = history.month_snapshots(db)
    all_keys = sorted({k for s in snaps.values() for k in s["data"].get("month_keys") or []} | set(snaps))
    feedback = history.stored_feedback(all_keys, db=db)
    res = SiteResult(site)
    rows = []
    generated = ""
    for month, snap in sorted(snaps.items(), reverse=True):
        data = snap["data"]
        stored = {k: fb for k, fb in feedback.items() if k != month and k in (data.get("month_keys") or [])}
        page = site / month / "index.html"
        render_dashboard({**data, "feedback_by_month": stored, "so_far": so_far if month == run_month else None},
                         page, template)
        page.write_text(page_html(page.read_text(encoding="utf-8"), month), encoding="utf-8")
        generated = max(generated, str(data.get("generated_on") or ""))
        # the PDF: printed again only when the page changed
        cache = out_dir / "reports" / f"{month}-report.pdf"
        mark = cache.with_name(cache.name + ".sha256")
        sha = _sha(page)
        pdf = None
        try:
            if not (cache.exists() and mark.exists() and mark.read_text(encoding="utf-8").strip() == sha):
                make_pdf(page, cache, month_name(month), env=env)
                mark.write_text(sha, encoding="utf-8")
                res.printed.append(month)
            pdf = site / month / "report.pdf"
            shutil.copy2(cache, pdf)
            res.pdfs[month] = pdf
        except Exception as e:  # noqa: BLE001 - the page is still published without its PDF
            res.problems.append(f"PDF of {month_name(month)} failed: {e}")
            say(res.problems[-1])
        summary = (snap.get("analysis") or {}).get("summary") or {}
        text = (f"{summary['better']} better · {summary['steady']} about the same · {summary['worse']} worse "
                f"than the month before" if summary.get("judged") else "")
        rows.append({"month": month, "summary": text, "status": snap.get("status"), "pdf": pdf is not None})
        res.months.append(month)
    (site / "index.html").write_text(index_html(rows, generated or "—"), encoding="utf-8")
    (site / "robots.txt").write_text(ROBOTS, encoding="utf-8")
    (site / "_headers").write_text(HEADERS, encoding="utf-8")
    return res
