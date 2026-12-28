"""Shared test setup: no test launches a browser unless it asks for the real PDF maker (real_pdf)."""
from pathlib import Path

import pytest

FAKE_PDF = b"%PDF-1.4\n% fake report for tests\n1 0 obj << /Type /Page >> endobj\n%%EOF\n"


def fake_make_pdf(html_file, pdf_file, month_label, env=None, **_):
    assert Path(html_file).exists()
    Path(pdf_file).parent.mkdir(parents=True, exist_ok=True)
    Path(pdf_file).write_bytes(FAKE_PDF + month_label.encode())
    return Path(pdf_file)


@pytest.fixture(autouse=True)
def _no_browser(request, monkeypatch):
    if "real_pdf" not in request.keywords:
        from koc_review.delivery import pdf
        monkeypatch.setattr(pdf, "make_report_pdf", fake_make_pdf)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_pdf: print a real PDF with the installed Edge / Chrome")
