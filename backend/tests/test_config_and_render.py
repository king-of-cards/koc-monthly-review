import json

from koc_review.config import load_config
from koc_review.render.dashboard import PLACEHOLDER, render_dashboard


def test_config_loads():
    cfg = load_config()
    assert len(cfg.departments) == 8
    assert all(d.kpis for d in cfg.departments)
    assert "Inventory" not in {d.name for d in cfg.departments}
    assert cfg.excluded_reports == [
        "POS dashboard_final", "KOC Daily stock adding Report", "KOC Cross selling report",
        "KOC Callyzer Analytics (1)", "Report Usage Metrics Report"]


def test_config_reports_are_the_8_power_bi_reports():
    reports = {d.name: d.report for d in load_config().departments}
    assert reports == {
        "Amazon": "Amazon order shipment details",
        "Logistics": "KOC Logistics",
        "Production Workflow": "KOC Work flow Dashboard",
        "Store Sales (POS)": "KOC POS Analytics Dashboard (Beta)",
        "Customer Support": "KOC customer support",
        "Sales Calls": "KOC Callyzer Analytics",
        "Social Media Ads": "Social media ads report",
        "HR": "HR Analytics Dashboard",
    }


def test_config_rejects_report_that_is_also_excluded(tmp_path):
    import pytest
    p = tmp_path / "kpis.yaml"
    p.write_text("settings:\n  excluded_reports: [R1]\n"
                 "departments:\n- name: D\n  report: R1\n  kpis: [{name: K, page: P, measure: M, date_column: 'T[D]'}]\n")
    with pytest.raises(ValueError, match="R1"):
        load_config(p)


def test_config_clash_check_ignores_case_and_spacing(tmp_path):
    import pytest
    p = tmp_path / "kpis.yaml"
    p.write_text("settings:\n  excluded_reports: ['my  REPORT']\n"
                 "departments:\n- name: D\n  report: My Report\n  kpis: [{name: K, page: P, measure: M, date_column: 'T[D]'}]\n")
    with pytest.raises(ValueError, match="My Report"):
        load_config(p)


def test_render_injects_data_safely(tmp_path):
    tpl = tmp_path / "tpl.html"
    tpl.write_text(f"<html>{PLACEHOLDER}</html>")
    out = render_dashboard({"note": "</script><b>x"}, tmp_path / "out.html", template=tpl)
    html = out.read_text()
    assert "__KOC_DATA__" not in html
    assert "</script><b>" not in html
    start = html.index(">", html.index('id="data"')) + 1
    assert json.loads(html[start:html.index("</script>", start)]) == {"note": "</script><b>x"}
