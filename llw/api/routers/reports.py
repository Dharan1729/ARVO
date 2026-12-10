"""Monthly district / statewide report (FR-P1, FR-P2): JSON and PDF."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query, Response

from llw.api.common import alert_scope, asset_scope, month_usable_sql, parse_month
from llw.api.dbutil import rows
from llw.api.routers.stats import coverage
from llw.api.security import Principal, current_user
from llw.config import settings

router = APIRouter(tags=["reports"])


def _district_clause(alias_al: str | None, district: str | None, p: dict) -> str:
    if not district:
        return ""
    p["dist"] = district.lower()
    al = f"lower(coalesce({alias_al}.district_code, a.district_code)) = :dist OR " if alias_al else \
         "lower(a.district_code) = :dist OR "
    return f" AND ({al}lower(a.district_name) = :dist)"


def monthly_report(user: Principal, month: str, district: str | None = None) -> dict:
    m = parse_month(month)
    nxt = (m + dt.timedelta(days=32)).replace(day=1)
    asc, ap = alert_scope(user)
    ap = {**ap, "m": m, "n": nxt}
    dc = _district_clause("al", district, ap)
    new_alerts = rows(f"""
        SELECT al.alert_code, a.asset_code, a.primary_name AS asset_name, coalesce(a.district_name, al.district_code) AS district,
               a.mandal_name AS mandal, upper(al.severity_label) AS severity_label, al.severity, al.confidence,
               round(al.area_m2::numeric, 1)::float AS area_m2, al.change_type, al.zone::text AS zone,
               al.status::text AS status, al.first_seen::text AS first_seen, al.provisional,
               al.candidate_state, coalesce(al.candidate_state = 'TRANSIENT', false) AS reverted,
               round(coalesce(al.inside_m2, (al.zone_areas->>'INSIDE_GOVERNING')::double precision, 0)::numeric, 1)::float
                 AS inside_m2
        FROM alert al JOIN asset a ON a.asset_id = al.asset_id
        WHERE {asc}{dc} AND al.monitoring_month = :m
        ORDER BY coalesce(al.candidate_state = 'TRANSIENT', false), CASE upper(al.severity_label) WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 WHEN 'LOW' THEN 2 ELSE 3 END,
                 al.severity DESC NULLS LAST""", ap)
    changes = rows(f"""
        SELECT al.alert_code, a.asset_code, t.from_status::text AS from_status, t.to_status::text AS to_status,
               t.reason_code, t.actor, t.at
        FROM alert_transition t JOIN alert al ON al.alert_id = t.alert_id JOIN asset a ON a.asset_id = al.asset_id
        WHERE {asc}{dc} AND t.at >= :m AND t.at < :n ORDER BY t.at""", ap)
    # one row per alert closed this month (a reopen-then-close counts once, at its latest closure)
    closed = list({c["alert_code"]: c for c in changes if c["to_status"] == "CLOSED"}.values())
    ssc, sp = asset_scope(user)
    sp = {**sp, "m": m, "n": nxt, "vf": settings().min_valid_fraction}
    sdc = _district_clause(None, district, sp)
    usable, _any, mstatus = month_usable_sql()
    no_obs = rows(f"""
        SELECT a.asset_code, {mstatus} AS month_status, a.primary_name AS asset_name, a.district_name AS district, a.mandal_name AS mandal,
               (SELECT count(*) FROM observation o WHERE o.asset_id = a.asset_id AND o.obs_date >= :m AND o.obs_date < :n) AS n_obs,
               (SELECT max(o.valid_fraction) FROM observation o WHERE o.asset_id = a.asset_id
                  AND o.obs_date >= :m AND o.obs_date < :n) AS best_valid_fraction
        FROM asset a
        WHERE a.valid_to IS NULL AND a.monitoring_state = 'MONITORED' AND {ssc}{sdc}
          AND NOT {usable}
        ORDER BY a.district_name, a.asset_code""", sp)
    by_sev: dict[str, int] = {}
    for a in new_alerts:
        by_sev[a["severity_label"] or "UNRATED"] = by_sev.get(a["severity_label"] or "UNRATED", 0) + 1
    by_to: dict[str, int] = {}
    for c in changes:
        by_to[c["to_status"]] = by_to.get(c["to_status"], 0) + 1
    return {
        "month": month, "district": district or "ALL (within your jurisdiction)",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(), "generated_by": user.username,
        "summary": {"new_alerts": len(new_alerts), "new_alerts_by_severity": by_sev,
                    "new_alerts_reverted": sum(1 for a in new_alerts if a["reverted"]),
                    "status_changes": len(changes), "status_changes_by_target": by_to, "closed_cases": len(closed),
                    "assets_without_usable_observation": len(no_obs),
                    "coverage": coverage(user, m, district)},
        "new_alerts": new_alerts, "status_changes": changes, "closed_cases": closed,
        "assets_without_usable_observation": no_obs,
        "min_valid_fraction": settings().min_valid_fraction,
    }


@router.get("/reports/monthly", summary="Monthly report: new alerts, status changes, no-observation assets, closures")
def get_monthly(month: str = Query(..., description="YYYY-MM"), district: str | None = None,
                user: Principal = Depends(current_user)):
    return monthly_report(user, month, district)


@router.get("/reports/monthly.pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}},
            summary="Monthly report as PDF")
def get_monthly_pdf(month: str = Query(..., description="YYYY-MM"), district: str | None = None,
                    user: Principal = Depends(current_user)):
    from llw.api import pdf
    rep = monthly_report(user, month, district)
    data = pdf.monthly_report_pdf(rep)
    fname = f"llw_monthly_{month}_{(district or 'all').replace(' ', '_')}.pdf"
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{fname}"'})
