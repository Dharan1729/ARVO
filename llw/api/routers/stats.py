"""Overview statistics for dashboards (scoped to the user's jurisdiction)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends

from llw.api.common import RESOLVED_SQL, alert_scope, asset_scope, month_usable_sql
from llw.api.dbutil import row, rows
from llw.api.lifecycle import RESOLVED
from llw.api.security import Principal, current_user
from llw.config import settings

router = APIRouter(tags=["stats"])


def _prev_month(d: dt.date) -> dt.date:
    return (d.replace(day=1) - dt.timedelta(days=1)).replace(day=1)


def coverage(user: Principal, month: dt.date, district: str | None = None) -> dict:
    """Share of MONITORED assets with ≥ 1 usable observation in ``month`` (FR-C9, coverage metric)."""
    sc, p = asset_scope(user)
    dist = ""
    if district:
        dist, p["dist"] = " AND (lower(a.district_code) = lower(:dist) OR lower(a.district_name) = lower(:dist))", district
    nxt = (month + dt.timedelta(days=32)).replace(day=1)
    usable, anyobs, _ = month_usable_sql()
    r = row(f"""
        SELECT count(*) AS monitored, count(*) FILTER (WHERE {usable}) AS observed,
               count(*) FILTER (WHERE {anyobs}) AS any_obs
        FROM asset a WHERE a.valid_to IS NULL AND a.monitoring_state = 'MONITORED' AND {sc}{dist}""",
            {**p, "m": month, "n": nxt, "vf": settings().min_valid_fraction})
    mon = r["monitored"] or 0
    return {"month": month.strftime("%Y-%m"), "monitored_assets": mon, "with_usable_observation": r["observed"],
            "with_partial_observation_only": max(0, r["any_obs"] - r["observed"]),
            "without_usable_observation": mon - r["observed"],
            "coverage_fraction": round(r["observed"] / mon, 4) if mon else None}


# Open = not resolved AND not reverted: a TRANSIENT (reverted) alert stays in its status until a human closes it,
# but it is not counted as an open/high case in the KPIs (QA B3); it is reported separately as open_reverted.
LIVE_SQL = "NOT coalesce(al.candidate_state = 'TRANSIENT', false)"


@router.get("/stats/overview", summary="KPIs: alerts by status/severity/district, ageing, assets, coverage")
def overview(user: Principal = Depends(current_user)):
    asc, ap = alert_scope(user)
    base = f"FROM alert al JOIN asset a ON a.asset_id = al.asset_id WHERE {asc}"
    open_sql = f"al.status::text NOT IN {RESOLVED_SQL} AND {LIVE_SQL}"
    by_status = rows(f"""SELECT al.status::text AS status, count(*) AS n,
                                count(*) FILTER (WHERE NOT ({LIVE_SQL})) AS reverted
                         {base} GROUP BY 1 ORDER BY 2 DESC""", ap)
    by_sev = rows(f"""SELECT coalesce(upper(al.severity_label), 'UNRATED') AS severity, count(*) AS n,
                             count(*) FILTER (WHERE {open_sql}) AS open
                      {base} GROUP BY 1 ORDER BY 2 DESC""", ap)
    by_district = rows(f"""
        SELECT coalesce(a.district_name, al.district_code, a.district_code, 'UNKNOWN') AS district, count(*) AS total,
               count(*) FILTER (WHERE {open_sql}) AS open,
               count(*) FILTER (WHERE {open_sql} AND upper(al.severity_label) = 'HIGH') AS open_high,
               count(*) FILTER (WHERE al.status::text NOT IN {RESOLVED_SQL} AND NOT ({LIVE_SQL})) AS open_reverted,
               count(*) FILTER (WHERE al.status::text = 'SUSPECTED_ENCROACHMENT' OR al.status::text IN
                                ('REFERRED','ACTION_RECORDED')) AS actionable,
               count(*) FILTER (WHERE al.status::text = 'DISMISSED') AS dismissed
        {base} GROUP BY 1 ORDER BY open DESC, total DESC""", ap)
    ageing = rows(f"""
        SELECT bucket, count(*) AS n FROM (
          SELECT CASE WHEN d <= 30 THEN '0-30' WHEN d <= 60 THEN '31-60' WHEN d <= 90 THEN '61-90' ELSE '>90' END AS bucket
          FROM (SELECT current_date - coalesce(al.first_seen, al.monitoring_month, al.created_at::date) AS d
                {base} AND {open_sql}) x) t GROUP BY 1""", ap)
    order = ["0-30", "31-60", "61-90", ">90"]
    ageing_d = {r["bucket"]: r["n"] for r in ageing}
    overdue = row(f"SELECT count(*) AS n {base} AND al.status::text NOT IN {RESOLVED_SQL} AND al.due_at < now()", ap)["n"]
    open_reverted = row(f"SELECT count(*) AS n {base} AND al.status::text NOT IN {RESOLVED_SQL} AND NOT ({LIVE_SQL})",
                        ap)["n"]
    dismiss = rows(f"""SELECT t.reason_code, count(*) AS n FROM alert_transition t JOIN alert al ON al.alert_id = t.alert_id
                       JOIN asset a ON a.asset_id = al.asset_id WHERE {asc} AND t.to_status = 'DISMISSED'
                       GROUP BY 1 ORDER BY 2 DESC""", ap)
    ssc, sp = asset_scope(user)
    assets = row(f"""
        SELECT count(*) AS total, count(*) FILTER (WHERE monitoring_state = 'MONITORED') AS monitored,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM alert x WHERE x.asset_id = a.asset_id
                                AND x.status::text NOT IN {RESOLVED_SQL}
                                AND x.candidate_state IS DISTINCT FROM 'TRANSIENT')) AS with_open_alerts,
               round((sum(gb.area_m2) / 10000.0)::numeric, 1)::float AS governed_area_ha
        FROM asset a LEFT JOIN asset_boundary gb ON gb.boundary_id = a.governing_boundary_id
        WHERE a.valid_to IS NULL AND {ssc}""", sp)
    latest_month = row(f"SELECT max(al.monitoring_month)::text AS m {base}", ap)["m"]
    today = dt.date.today()
    last_full = _prev_month(today)
    open_total = sum(r["n"] - r["reverted"] for r in by_status if r["status"] not in RESOLVED)
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "scope": "statewide" if user.statewide else user.jurisdictions,
        "alerts": {"total": sum(r["n"] for r in by_status), "open": open_total, "open_reverted": open_reverted,
                   "overdue": overdue,
                   "latest_monitoring_month": latest_month[:7] if latest_month else None,
                   "by_status": by_status, "by_severity": by_sev, "by_district": by_district,
                   "ageing_open": [{"bucket": b, "n": ageing_d.get(b, 0)} for b in order],
                   "dismissal_reasons": dismiss},
        "assets": assets,
        "coverage": {"last_month": coverage(user, last_full), "current_month": coverage(user, today.replace(day=1))},
    }


@router.get("/stats/districts", summary="Districts visible to the user (for filters)")
def districts(user: Principal = Depends(current_user)):
    sc, p = asset_scope(user)
    return rows(f"""SELECT coalesce(a.district_code, a.district_name) AS code, a.district_name AS name,
                           count(*) AS assets,
                           array_remove(array_agg(DISTINCT a.mandal_name), NULL) AS mandals
                    FROM asset a WHERE a.valid_to IS NULL AND {sc} AND coalesce(a.district_code, a.district_name) IS NOT NULL
                    GROUP BY 1, 2 ORDER BY 2""", p)


@router.get("/stats/months", summary="Months that hold data (alert monitoring months, observation range) for filters")
def months(user: Principal = Depends(current_user)):
    """Month dropdowns follow the data (QA M3), not the calendar: alert months within the user's scope, and the
    observation range for reports (which also cover months without alerts)."""
    asc, ap = alert_scope(user)
    alert_months = [r["m"] for r in rows(f"""
        SELECT DISTINCT to_char(al.monitoring_month, 'YYYY-MM') AS m
        FROM alert al JOIN asset a ON a.asset_id = al.asset_id WHERE {asc} ORDER BY 1 DESC""", ap)]
    rng = row("SELECT to_char(min(obs_date), 'YYYY-MM') AS first, to_char(max(obs_date), 'YYYY-MM') AS last "
              "FROM cell_observation")
    first = min([m for m in [rng["first"], alert_months[-1] if alert_months else None] if m], default=None)
    today = dt.date.today().strftime("%Y-%m")
    report_months: list[str] = []
    if first:
        y, m = map(int, first.split("-"))
        cur = dt.date(y, m, 1)
        while cur.strftime("%Y-%m") <= today:
            report_months.append(cur.strftime("%Y-%m"))
            cur = (cur + dt.timedelta(days=32)).replace(day=1)
    return {"alert_months": alert_months, "report_months": report_months[::-1],
            "observations": {"first": rng["first"], "last": rng["last"]}}
