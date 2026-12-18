import json

from koc_review.config import load_config
from koc_review.render.dashboard import PLACEHOLDER, render_dashboard


def test_config_loads():
    cfg = load_config()
    assert len(cfg.departments) == 9
    assert all(d.kpis for d in cfg.departments)


def test_render_injects_data_safely(tmp_path):
    tpl = tmp_path / "tpl.html"
    tpl.write_text(f"<html>{PLACEHOLDER}</html>")
    out = render_dashboard({"note": "</script><b>x"}, tmp_path / "out.html", template=tpl)
    html = out.read_text()
    assert "__KOC_DATA__" not in html
    assert "</script><b>" not in html
    start = html.index(">", html.index('id="data"')) + 1
    assert json.loads(html[start:html.index("</script>", start)]) == {"note": "</script><b>x"}
