"""API: monthly report contents (JSON + PDF) and overview statistics."""
import datetime as dt

from llw.api.dev_fixtures import MONITOR_MONTH
from llw.api.testing import api, login  # noqa: F401

M = MONITOR_MONTH.strftime("%Y-%m")
NOW = dt.date.today().strftime("%Y-%m")


def test_monthly_report_new_alerts(api):
    rep = api.get("/reports/monthly", params={"month": M}, headers=login(api, "officer")).json()
    assert {a["alert_code"] for a in rep["new_alerts"]} == {"DEMO-ALT-0001", "DEMO-ALT-0002", "DEMO-ALT-0003"}
    assert rep["summary"]["new_alerts"] == 3 and rep["summary"]["new_alerts_by_severity"]["HIGH"] == 1
    assert rep["new_alerts"][0]["severity_label"] == "HIGH"
    south = api.get("/reports/monthly", params={"month": M, "district": "DEMO South"},
                    headers=login(api, "officer")).json()
    assert {a["alert_code"] for a in south["new_alerts"]} == {"DEMO-ALT-0002"}
    assert api.get("/reports/monthly", params={"month": "2026-13"}, headers=login(api, "officer")).status_code == 422


def test_monthly_report_status_changes_and_closures(api):
    rep = api.get("/reports/monthly", params={"month": NOW}, headers=login(api, "senior")).json()
    assert rep["summary"]["status_changes"] >= 9                 # fixture lifecycle history happens "now"
    assert [c["alert_code"] for c in rep["closed_cases"]] == ["DEMO-ALT-0005"]
    dismissed = [c for c in rep["status_changes"] if c["to_status"] == "DISMISSED"]
    assert dismissed and dismissed[0]["reason_code"] == "SEASONAL_WATER"


def test_monthly_report_assets_without_observation(api):
    # 2025-07 has no acquisitions at all in the fixtures → every MONITORED asset is listed (DEMO-0006 is DRAFT)
    rep = api.get("/reports/monthly", params={"month": "2025-07"}, headers=login(api, "senior")).json()
    codes = {a["asset_code"] for a in rep["assets_without_usable_observation"]}
    if dt.date(2025, 7, 1) >= (dt.date.today().replace(day=1) - dt.timedelta(days=730)):
        assert codes == {"DEMO-0001", "DEMO-0002", "DEMO-0003", "DEMO-0004", "DEMO-0005"}
        assert rep["summary"]["coverage"]["coverage_fraction"] == 0
    rep = api.get("/reports/monthly", params={"month": "2026-08"}, headers=login(api, "senior")).json()
    assert "DEMO-0005" in {a["asset_code"] for a in rep["assets_without_usable_observation"]}  # cloudy asset


def test_monthly_report_pdf(api):
    r = api.get("/reports/monthly.pdf", params={"month": M}, headers=login(api, "senior"))
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert "attachment" in r.headers["content-disposition"]


def test_overview(api):
    ov = api.get("/stats/overview", headers=login(api, "senior")).json()
    assert ov["alerts"]["total"] == 6 and ov["assets"]["total"] == 6 and ov["assets"]["monitored"] == 5
    by_status = {r["status"]: r["n"] for r in ov["alerts"]["by_status"]}
    assert by_status["NEW"] == 2 and by_status["CLOSED"] == 1
    assert {d["district"] for d in ov["alerts"]["by_district"]} == {"DEMO North", "DEMO South"}
    assert sum(b["n"] for b in ov["alerts"]["ageing_open"]) == ov["alerts"]["open"]
    assert ov["coverage"]["last_month"]["monitored_assets"] == 5
