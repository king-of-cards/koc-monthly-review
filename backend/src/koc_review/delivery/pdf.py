"""The report as a PDF: the dashboard printed by headless Edge or Chrome, as the screenshots are taken.

The page is opened in the browser's print view (light theme, the review page, every "See details"
open: the dashboard's own beforeprint handler) and printed on A4 through the DevTools protocol, which
is what lets the PDF carry the report month in the header and "Page N of M" in the footer (the
command-line --print-to-pdf can't).

The browser: BROWSER_PATH in .env, else Edge or Chrome in the usual places (on Linux: chromium,
chromium-browser, google-chrome or microsoft-edge on the PATH).
"""
from __future__ import annotations

import base64
import html
import json
import re
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

WINDOWS_BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
PATH_BROWSERS = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge",
                 "msedge", "chrome")
A4 = {"paperWidth": 8.27, "paperHeight": 11.69}          # inches
# The short version for management: the page's own print rules decide what shows (no "See details",
# no "How is this counted?", plus the store tables appendix), so nothing is opened here.
PREPARE_JS = """(() => {
  window.dispatchEvent(new Event('beforeprint'));
  document.documentElement.dataset.theme = 'light';
  return document.querySelectorAll('.tile').length;
})()"""
READY_JS = "document.readyState === 'complete' && !!(document.querySelector('#view .dept, #view .card') || !document.querySelector('#view'))"


class PdfError(Exception):
    pass


def find_browser(env: dict | None = None) -> str | None:
    path = ((env or {}).get("BROWSER_PATH") or "").strip()
    if path:
        return path if Path(path).exists() else None
    for p in WINDOWS_BROWSERS:
        if Path(p).exists():
            return p
    for name in PATH_BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


def header_footer(month_label: str) -> tuple[str, str]:
    m = html.escape(month_label)
    style = "font-family:Segoe UI,Arial,sans-serif;font-size:8.5px;color:#535a67;width:100%;margin:0 0.45in;"
    head = (f'<div style="{style}display:flex;justify-content:space-between">'
            f"<span>KOC Monthly Review</span><span>{m}</span></div>")
    foot = (f'<div style="{style}text-align:center">'
            'Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>')
    return head, foot


class _Cdp:
    """A minimal DevTools-protocol client over one websocket (websocket-client, pure Python)."""

    def __init__(self, ws_url: str, timeout: float):
        import websocket
        self.ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        self.n = 0
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        my = self.n
        self.ws.send(json.dumps({"id": my, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == my:
                if "error" in msg:
                    raise PdfError(f"{method}: {msg['error'].get('message')}")
                return msg.get("result") or {}
            if "method" in msg:
                self.events.append(msg)

    def wait_event(self, name: str, timeout: float) -> bool:
        end = time.monotonic() + timeout
        if any(e["method"] == name for e in self.events):
            return True
        self.ws.settimeout(max(0.1, timeout))
        while time.monotonic() < end:
            try:
                msg = json.loads(self.ws.recv())
            except Exception:  # noqa: BLE001 - a timeout: give up waiting
                return False
            if msg.get("method") == name:
                return True
            if "method" in msg:
                self.events.append(msg)
        return False

    def eval(self, expr: str):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        return (r.get("result") or {}).get("value")

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


def _devtools_port(profile: Path, proc: subprocess.Popen, timeout: float) -> int:
    f = profile / "DevToolsActivePort"
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise PdfError(f"the browser exited at start (code {proc.returncode})")
        try:
            port = f.read_text(encoding="utf-8").splitlines()[0].strip()
            if port.isdigit():
                return int(port)
        except (OSError, IndexError):
            pass
        time.sleep(0.1)
    raise PdfError("the browser did not open its DevTools port in time")


def _page_ws(port: int, timeout: float) -> str:
    import requests
    s = requests.Session()
    s.trust_env = False                                         # localhost: never through a proxy
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            for t in s.get(f"http://127.0.0.1:{port}/json/list", timeout=5).json():
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        except Exception:  # noqa: BLE001 - not up yet
            pass
        time.sleep(0.2)
    raise PdfError("no browser page to print from")


def make_report_pdf(html_file: Path, pdf_file: Path, month_label: str, env: dict | None = None,
                    browser: str | None = None, timeout: float = 90) -> Path:
    """Print html_file (the dashboard) to pdf_file: print view, details open, A4, the month in the
    header, page numbers in the footer. Raises PdfError with the reason."""
    browser = browser or find_browser(env)
    if not browser:
        raise PdfError("no Edge or Chrome found: install one, or set BROWSER_PATH in .env")
    html_file = Path(html_file).resolve()
    if not html_file.exists():
        raise PdfError(f"{html_file} not found")
    profile = Path(tempfile.mkdtemp(prefix="koc-pdf-"))
    proc = subprocess.Popen([browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                             "--disable-extensions", "--hide-scrollbars", "--remote-debugging-port=0",
                             f"--user-data-dir={profile}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp = None
    try:
        port = _devtools_port(profile, proc, min(timeout, 30))
        cdp = _Cdp(_page_ws(port, 15), timeout)
        cdp.call("Page.enable")
        cdp.call("Emulation.setEmulatedMedia", {"media": "print"})
        cdp.call("Page.navigate", {"url": html_file.as_uri()})
        cdp.wait_event("Page.loadEventFired", 30)
        end = time.monotonic() + 15                              # the app renders from the inline data
        while time.monotonic() < end and not cdp.eval(READY_JS):
            time.sleep(0.2)
        cdp.eval(PREPARE_JS)
        time.sleep(0.6)                                          # re-render after beforeprint
        cdp.eval(PREPARE_JS)                                     # again, after the re-render
        head, foot = header_footer(month_label)
        r = cdp.call("Page.printToPDF", {**A4, "printBackground": True, "displayHeaderFooter": True,
                                         "headerTemplate": head, "footerTemplate": foot,
                                         "marginTop": 0.6, "marginBottom": 0.6, "marginLeft": 0.45,
                                         "marginRight": 0.45, "preferCSSPageSize": False})
        data = base64.b64decode(r.get("data") or "")
        if not data.startswith(b"%PDF"):
            raise PdfError("the browser returned no PDF")
        pdf_file = Path(pdf_file)
        pdf_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = pdf_file.with_suffix(".pdf.part")
        tmp.write_bytes(data)
        os.replace(tmp, pdf_file)
        return pdf_file
    except PdfError:
        raise
    except Exception as e:  # noqa: BLE001 - one message for the run log
        raise PdfError(f"{type(e).__name__}: {e}") from None
    finally:
        if cdp:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        for _ in range(10):                                      # Windows keeps the profile locked a moment
            shutil.rmtree(profile, ignore_errors=True)
            if not profile.exists():
                break
            time.sleep(0.3)


def pdf_pages(pdf: Path) -> int:
    """The page count, for the run log and tests: the page tree's largest /Count (its root), else the
    /Type /Page objects."""
    data = Path(pdf).read_bytes()
    counts = [int(n) for n in re.findall(rb"/Count (\d+)", data)]
    if counts:
        return max(counts)
    return data.count(b"/Type /Page") - data.count(b"/Type /Pages") or data.count(b"/Type/Page") - data.count(b"/Type/Pages")
