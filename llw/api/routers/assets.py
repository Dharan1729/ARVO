"""Asset registry read API: list/search, detail with provenance, time series, chips."""
from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from llw.api import chips
from llw.api.common import (REFERENCE_STATUS_NOTE, RESOLVED_SQL, Page, asset_scope, csv_list, feature_collection,
                            get_visible_asset, has_table, month_range, parse_bbox)
from llw.api.dbutil import row, rows
from llw.api.security import Principal, current_user
from llw.config import settings

router = APIRouter(tags=["assets"])

_SORTS = {"code": "a.asset_code", "name": "a.primary_name NULLS LAST, a.asset_code",
          "open_alerts": "open_alerts DESC, a.asset_code", "area": "gb.area_m2 DESC NULLS LAST"}


def asset_filters(user: Principal, district=None, mandal=None, cell=None, kind=None, has_open_alert=None, q=None,
                  monitoring_state=None, bbox=None, code=None) -> tuple[str, dict]:
    sc, params = asset_scope(user)
    where = ["a.valid_to IS NULL", sc]
    if code:
        where.append("a.asset_code = :code")
        params["code"] = code
    if district:
        where.append("(lower(a.district_code) = ANY(:dist) OR lower(a.district_name) = ANY(:dist))")
        params["dist"] = [d.lower() for d in csv_list(district, upper=False)]
    if mandal:
        where.append("(lower(a.mandal_code) = ANY(:mand) OR lower(a.mandal_name) = ANY(:mand))")
        params["mand"] = [m.lower() for m in csv_list(mandal, upper=False)]
    if cell:
        where.append("a.cell_id = ANY(:cells)")
        params["cells"] = csv_list(cell)
    if kind:
        where.append("a.kind::text = ANY(:kinds)")
        params["kinds"] = csv_list(kind)
    if monitoring_state:
        where.append("a.monitoring_state = ANY(:ms)")
        params["ms"] = csv_list(monitoring_state)
    if has_open_alert is not None:
        where.append(("" if has_open_alert else "NOT ") +
                     f"EXISTS (SELECT 1 FROM alert x WHERE x.asset_id = a.asset_id AND x.status::text NOT IN {RESOLVED_SQL})")
    if q:
        where.append("""(a.asset_code ILIKE :q OR a.primary_name ILIKE :q OR a.name_te ILIKE :q
                         OR a.village_name ILIKE :q OR EXISTS (SELECT 1 FROM asset_identifier i
                         WHERE i.asset_id = a.asset_id AND (lower(i.value) = lower(:qe) OR i.value ILIKE :q)))""")
        params["q"], params["qe"] = f"%{q.strip()}%", q.strip()
    if bbox:
        where.append("ST_Intersects(gb.geom, ST_MakeEnvelope(:bx0,:by0,:bx1,:by1,4326))")
        params.update(dict(zip(("bx0", "by0", "bx1", "by1"), bbox)))
    return " AND ".join(where), params


def list_assets(user: Principal, page: Page, fmt: str = "json", sort: str = "code", **filters) -> dict:
    where, params = asset_filters(user, **filters)
    geom = ", ST_AsGeoJSON(gb.geom, 6)::json AS geometry" if fmt == "geojson" else \
           ", ST_X(ST_PointOnSurface(gb.geom)) AS lon, ST_Y(ST_PointOnSurface(gb.geom)) AS lat"
    base = f"FROM asset a LEFT JOIN asset_boundary gb ON gb.boundary_id = a.governing_boundary_id WHERE {where}"
    total = row(f"SELECT count(*) AS n {base}", params)["n"]
    items = rows(f"""
        SELECT a.asset_code, a.kind::text AS kind, a.primary_name, a.name_te, a.district_code, a.district_name,
               a.mandal_code, a.mandal_name, a.village_name, a.cell_id, a.monitoring_state, a.priority,
               gb.btype::text AS governing_type, gb.lstatus::text AS governing_legal_status,
               round(gb.area_m2::numeric, 1)::float AS governing_area_m2,
               (SELECT count(*) FROM alert x WHERE x.asset_id = a.asset_id
                  AND x.status::text NOT IN {RESOLVED_SQL}) AS open_alerts,
               (SELECT max(obs_date)::text FROM observation o WHERE o.asset_id = a.asset_id
                  AND o.valid_fraction >= :vf) AS last_usable_obs
               {geom}
        {base} ORDER BY {_SORTS.get(sort, _SORTS['code'])} LIMIT :lim OFFSET :off""",
        {**params, "vf": settings().min_valid_fraction, "lim": page.limit, "off": page.offset})
    if fmt == "geojson":
        return feature_collection(items, id_key="asset_code",
                                  extra={"numberMatched": total, "numberReturned": len(items)})
    return {"total": total, "limit": page.limit, "offset": page.offset, "items": items}


@router.get("/assets", summary="List / search monitored assets (JSON or GeoJSON)")
def get_assets(
    district: str | None = Query(None, description="District code(s) or name(s), comma-separated"),
    mandal: str | None = None, cell: str | None = None,
    kind: str | None = Query(None, description="LAKE,TANK,KUNTA,..."),
    has_open_alert: bool | None = None,
    monitoring_state: str | None = None,
    q: str | None = Query(None, description="Name (EN/TE), asset code, or any identifier (HMDA LakeID, TGRAC id, survey no)"),
    bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
    sort: Literal["code", "name", "open_alerts", "area"] = "code",
    format: Literal["json", "geojson"] = "json",
    page: Page = Depends(), user: Principal = Depends(current_user),
):
    return list_assets(user, page, format, sort, district=district, mandal=mandal, cell=cell, kind=kind,
                       has_open_alert=has_open_alert, q=q, monitoring_state=monitoring_state, bbox=parse_bbox(bbox))


@router.get("/assets/{code}", summary="Asset detail: typed boundaries with provenance, identifiers, source links")
def get_asset(code: str, include_superseded: bool = False, user: Principal = Depends(current_user)):
    a = get_visible_asset(code, user)
    aid = a["asset_id"]
    bounds = rows(f"""
        SELECT b.boundary_id, b.btype::text AS btype, b.lstatus::text AS legal_status,
               round(b.area_m2::numeric, 1)::float AS area_m2, (b.boundary_id = :gov) AS is_governing,
               b.derived_from_boundary_id, b.derivation_rule, b.positional_accuracy_m::float AS positional_accuracy_m,
               b.capture_method, b.edited_reason, b.valid_from, b.valid_to, (b.valid_to IS NULL) AS current,
               ST_AsGeoJSON(b.geom, 6)::json AS geometry,
               sr.source_record_id, sr.native_id, ss.snapshot_id::text AS snapshot_id, ss.retrieved_at,
               ss.method AS retrieval_method, ss.raw_sha256, ds.source_id, ds.publisher, ds.authority_level,
               ds.licence_note, ds.endpoint_url,
               li.kind AS instrument_kind, li.reference AS instrument_reference, li.issued_by, li.issued_on,
               li.document_uri
        FROM asset_boundary b
        LEFT JOIN source_record sr ON sr.source_record_id = b.source_record_id
        LEFT JOIN source_snapshot ss ON ss.snapshot_id = sr.snapshot_id
        LEFT JOIN data_source ds ON ds.source_id = ss.source_id
        LEFT JOIN legal_instrument li ON li.instrument_id = b.instrument_id
        WHERE b.asset_id = :a {'' if include_superseded else 'AND b.valid_to IS NULL'}
        ORDER BY (b.boundary_id = :gov) DESC, b.btype, b.valid_from DESC""",
        {"a": aid, "gov": a["governing_boundary_id"]})
    for b in bounds:
        b["provenance"] = {k: b.pop(k) for k in ("source_record_id", "native_id", "snapshot_id", "retrieved_at",
                                                 "retrieval_method", "raw_sha256", "source_id", "publisher",
                                                 "authority_level", "licence_note", "endpoint_url")}
        inst = {k: b.pop(k) for k in ("instrument_kind", "instrument_reference", "issued_by", "issued_on",
                                      "document_uri")}
        b["legal_instrument"] = inst if any(inst.values()) else None
    idents = rows("""
        SELECT i.scheme, i.value, i.source_record_id, ds.source_id
        FROM asset_identifier i LEFT JOIN source_record sr ON sr.source_record_id = i.source_record_id
        LEFT JOIN source_snapshot ss ON ss.snapshot_id = sr.snapshot_id
        LEFT JOIN data_source ds ON ds.source_id = ss.source_id
        WHERE i.asset_id = :a ORDER BY i.scheme, i.value""", {"a": aid})
    links = rows("""
        SELECT l.source_record_id, sr.native_id, ds.source_id, ds.publisher, l.match_method,
               l.match_score::float AS match_score, l.iou::float AS iou, l.decision, l.decided_by, l.decided_at,
               to_jsonb(l) -> 'match_detail' AS match_detail
        FROM asset_source_link l JOIN source_record sr ON sr.source_record_id = l.source_record_id
        JOIN source_snapshot ss ON ss.snapshot_id = sr.snapshot_id JOIN data_source ds ON ds.source_id = ss.source_id
        WHERE l.asset_id = :a ORDER BY l.decision, l.match_score DESC NULLS LAST""", {"a": aid})
    alerts = rows("""
        SELECT alert_code, status::text AS status, upper(severity_label) AS severity_label, severity, confidence,
               area_m2, zone::text AS zone, change_type, monitoring_month::text AS monitoring_month,
               first_seen::text AS first_seen, candidate_state, coalesce(candidate_state = 'TRANSIENT', false) AS reverted,
               coalesce(inside_m2, (zone_areas->>'INSIDE_GOVERNING')::double precision, 0) AS inside_m2
        FROM alert WHERE asset_id = :a
        ORDER BY coalesce(candidate_state = 'TRANSIENT', false), monitoring_month DESC, severity DESC NULLS LAST""",
                  {"a": aid})
    obs = row("""SELECT count(*) AS n_obs, count(*) FILTER (WHERE valid_fraction >= :vf) AS n_usable,
                        min(obs_date)::text AS first_obs, (max(obs_date) FILTER (WHERE valid_fraction >= :vf))::text AS last_usable
                 FROM observation WHERE asset_id = :a""", {"a": aid, "vf": settings().min_valid_fraction})
    cent = row("SELECT ST_X(c) lon, ST_Y(c) lat FROM (SELECT ST_PointOnSurface(geom) c FROM asset_boundary "
               "WHERE boundary_id = :g) t", {"g": a["governing_boundary_id"]}) if a["governing_boundary_id"] else None
    return {
        "asset_code": a["asset_code"], "kind": a["kind"], "primary_name": a["primary_name"], "name_te": a["name_te"],
        "monitoring_state": a["monitoring_state"], "priority": a["priority"], "cell_id": a["cell_id"],
        "admin": {k: a[k] for k in ("district_code", "district_name", "mandal_code", "mandal_name",
                                    "village_code", "village_name", "ulb_code")},
        "governing_boundary_id": a["governing_boundary_id"], "governing_reason": a["governing_reason"],
        "reference_status": {"values": a["reference_status"], "note": REFERENCE_STATUS_NOTE},
        "valid_from": a["valid_from"], "valid_to": a["valid_to"],
        "centroid": cent, "boundaries": bounds, "identifiers": idents, "source_links": links,
        "alerts": alerts, "observation_summary": obs,
    }


@router.get("/assets/{code}/timeseries",
            summary="Per-observation water area / class fractions + explicit months without usable observation")
def get_timeseries(code: str, months: int = Query(24, ge=1, le=120), collection: str | None = None,
                   user: Principal = Depends(current_user)):
    a = get_visible_asset(code, user)
    vf = settings().min_valid_fraction
    today = dt.date.today()
    start = dt.date(today.year, today.month, 1)
    for _ in range(months - 1):
        start = (start - dt.timedelta(days=1)).replace(day=1)
    params = {"a": a["asset_id"], "s": start, "vf": vf}
    coll = ""
    if collection:
        coll, params["coll"] = " AND collection = :coll", collection
    pts = rows(f"""
        SELECT obs_date::text AS date, collection, valid_fraction, water_area_m2, class_fractions, indices,
               (valid_fraction >= :vf) AS usable, run_id::text AS run_id
        FROM observation WHERE asset_id = :a AND obs_date >= :s {coll} ORDER BY obs_date, collection""", params)
    by_month: dict[str, dict] = {}
    for p in pts:
        m = by_month.setdefault(p["date"][:7], {"n_obs": 0, "n_usable": 0})
        m["n_obs"] += 1
        m["n_usable"] += int(bool(p["usable"]))
    ams = {}
    if has_table("asset_month_status"):   # change engine's authoritative per-month status (CONTRACTS §8)
        ams = {r["m"]: r for r in rows("""SELECT to_char(month, 'YYYY-MM') AS m, status, s2_usable_obs, s2_partial_obs,
                                                 s1_obs, asset_coverage FROM asset_month_status
                                          WHERE asset_id = :a AND month >= :s""", {"a": a["asset_id"], "s": start})}
    cov = []
    for m in month_range(start, today):
        k = m.strftime("%Y-%m")
        st = by_month.get(k, {"n_obs": 0, "n_usable": 0})
        status = "OBSERVED" if st["n_usable"] else ("PARTIAL" if st["n_obs"] else "NONE")
        src = "inferred"
        if k in ams:
            status = {"NO_OBSERVATION": "NONE"}.get(ams[k]["status"], ams[k]["status"])
            src = "asset_month_status"
            st = {**st, "s2_usable_obs": ams[k]["s2_usable_obs"], "s2_partial_obs": ams[k]["s2_partial_obs"],
                  "s1_obs": ams[k]["s1_obs"]}
        cov.append({"month": k, **st, "status": status, "status_source": src})
    return {"asset_code": code, "min_valid_fraction": vf, "start": start.isoformat(), "points": pts,
            "months": cov, "no_usable_observation_months": [c["month"] for c in cov if c["status"] != "OBSERVED"]}


@router.get("/assets/{code}/observations", summary="Imagery dates available for chips over this asset")
def get_observation_dates(code: str, user: Principal = Depends(current_user)):
    get_visible_asset(code, user)
    try:
        return {"asset_code": code, "dates": chips.available_dates(code)}
    except chips.ChipError as e:
        raise HTTPException(404, str(e)) from e


@router.get("/assets/{code}/observations/{date}/chip.png", response_class=Response,
            responses={200: {"content": {"image/png": {}}}},
            summary="Image chip rendered on the fly from ARD / products (cached)")
def get_chip(code: str, date: dt.date, product: Literal["rgb", "landstate", "swir"] = "rgb",
             alert: str | None = Query(None, description="alert_code whose polygon to overlay"),
             user: Principal = Depends(current_user)):
    get_visible_asset(code, user)
    try:
        png = chips.render_chip(code, date.isoformat(), product, alert)
    except chips.ChipError as e:
        raise HTTPException(404, str(e)) from e
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})
