"""Fills the built frontend template (frontend/dist/index.html) with a month's data."""
from __future__ import annotations

import json
from pathlib import Path

from ..paths import TEMPLATE_FILE

PLACEHOLDER = '<script id="data" type="application/json">__KOC_DATA__</script>'


def render_dashboard(data: dict, out_file: Path, template: Path = TEMPLATE_FILE) -> Path:
    if not template.exists():
        raise FileNotFoundError(
            f"{template} not found. Build the frontend first: cd frontend && npm run build")
    html = template.read_text(encoding="utf-8")
    if PLACEHOLDER not in html:
        raise ValueError("Data placeholder missing from the template.")
    # Escape "</" so report text can never close the <script> tag early.
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace(PLACEHOLDER, PLACEHOLDER.replace("__KOC_DATA__", payload))
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(html, encoding="utf-8")
    return out_file
