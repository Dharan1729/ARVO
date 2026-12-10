"""Alerts: queue, evidence package, lifecycle transitions, reviews, field inspections, dossier PDF."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text

from llw.api import lifecycle
from llw.api.common import (DISCLAIMER, RESOLVED_SQL, Page, alert_scope, csv_list, evidence_url, feature_collection,
                            get_visible_alert, parse_bbox, parse_month)
from llw.api.dbutil import audit, row, rows, user_tx
from llw.api.security import Principal, current_user, require_roles
from llw.api.settings import api_settings

router = APIRouter(tags=["alerts"])

SEVERITY_RANK_SQL = ("CASE upper(al.severity_label) WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 WHEN 'LOW' THEN 2 "
                     "WHEN 'INFO' THEN 3 ELSE 4 END")
REVERTED_SQL = "(al.candidate_state = 'TRANSIENT')"
INSIDE_SQL = "coalesce(al.inside_m2, (al.zone_areas->>'INSIDE_GOVERNING')::double precision, 0)"
_SORTS = {
    # reverted (TRANSIENT) alerts sort after every live alert (QA B3)
    "severity": f"{REVERTED_SQL} NULLS FIRST, {SEVERITY_RANK_SQL}, al.severity DESC NULLS LAST, "
                f"al.confidence DESC NULLS LAST, al.alert_code",
    "newest": "coalesce(al.first_seen, al.monitoring_month) DESC, al.alert_code",
    "oldest": "coalesce(al.first_seen, al.monitoring_month) ASC, al.alert_code",
    "area": f"{INSIDE_SQL} DESC, al.area_m2 DESC NULLS LAST, al.alert_code",     # area inside the boundary first
    "confidence": "al.confidence DESC NULLS LAST, al.alert_code",
}


def alert_filters(user: Principal, status=None, severity=None, district=None, mandal=None, month=None, asset=None,
                  zone=None, q=None, bbox=None, open_only=None, assignee=None, code=None, reverted=None,
                  change_type=None) -> tuple[str, dict]:
    sc, params = alert_scope(user)
    where = [sc]
    if reverted == "hide":
        where.append(f"NOT coalesce({REVERTED_SQL}, false)")
    elif reverted == "only":
        where.append(REVERTED_SQL)
    if change_type:
        where.append("al.change_type = ANY(:ctypes)")
        params["ctypes"] = csv_list(change_type)
    if code:
        where.append("al.alert_code = :code")
        params["code"] = code
    if status:
        where.append("al.status::text = ANY(:st)")
        params["st"] = csv_list(status)
    if open_only:
        where.append(f"al.status::text NOT IN {RESOLVED_SQL}")
    if severity:
        where.append("upper(al.severity_label) = ANY(:sev)")
        params["sev"] = csv_list(severity)
    if district:
        where.append("(lower(coalesce(al.district_code, a.district_code)) = ANY(:dist) OR lower(a.district_name) = ANY(:dist))")
        params["dist"] = [d.lower() for d in csv_list(district, upper=False)]
    if mandal:
        where.append("(lower(coalesce(al.mandal_code, a.mandal_code)) = ANY(:mand) OR lower(a.mandal_name) = ANY(:mand))")
        params["mand"] = [m.lower() for m in csv_list(mandal, upper=False)]
    if month:
        where.append("al.monitoring_month = :month")
        params["month"] = parse_month(month)
    if asset:
        where.append("a.asset_code = ANY(:assets)")
        params["assets"] = csv_list(asset, upper=False)
    if zone:
        where.append("al.zone::text = ANY(:zones)")
        params["zones"] = csv_list(zone)
    if assignee:
        where.append("al.assignee = :assignee")
        params["assignee"] = assignee
    if q:
        where.append("(al.alert_code ILIKE :q OR a.asset_code ILIKE :q OR a.primary_name ILIKE :q OR a.name_te ILIKE :q"
                     " OR EXISTS (SELECT 1 FROM asset_identifier ai WHERE ai.asset_id = a.asset_id AND ai.value ILIKE :q))")
        params["q"] = f"%{q.strip()}%"
    if bbox:
        where.append("ST_Intersects(al.geom, ST_MakeEnvelope(:bx0,:by0,:bx1,:by1,4326))")
        params.update(dict(zip(("bx0", "by0", "bx1", "by1"), bbox)))
    return " AND ".join(where), params


def list_alerts(user: Principal, page: Page, fmt: str = "json", sort: str = "severity", **filters) -> dict:
    where, params = alert_filters(user, **filters)
    if fmt == "geojson":
        geom = ", ST_AsGeoJSON(al.geom, 6)::json AS geometry"
    elif fmt == "centroids":     # light map payload: one point per alert (QA M2)
        geom = ", ST_AsGeoJSON(ST_PointOnSurface(al.geom), 6)::json AS geometry"
    else:
        geom = ""
    base = f"FROM alert al JOIN asset a ON a.asset_id = al.asset_id WHERE {where}"
    total = row(f"SELECT count(*) AS n {base}", params)["n"]
    items = rows(f"""
        SELECT al.alert_code, al.status::text AS status, upper(al.severity_label) AS severity_label, al.severity,
               al.confidence, round(al.area_m2::numeric, 1)::float AS area_m2, al.change_type, al.zone::text AS zone,
               al.monitoring_month::text AS monitoring_month, al.first_seen::text AS first_seen, al.provisional,
               al.assignee, al.due_at, al.created_at, al.updated_at,
               al.candidate_state, coalesce({REVERTED_SQL}, false) AS reverted, al.was_provisional,
               round({INSIDE_SQL}::numeric, 1)::float AS inside_m2,
               (now()::date - coalesce(al.first_seen, al.monitoring_month, al.created_at::date)) AS age_days,
               a.asset_code, a.primary_name AS asset_name, a.kind::text AS asset_kind,
               coalesce(a.district_name, al.district_code, a.district_code) AS district,
               coalesce(a.mandal_name, al.mandal_code, a.mandal_code) AS mandal,
               ST_X(ST_PointOnSurface(al.geom)) AS lon, ST_Y(ST_PointOnSurface(al.geom)) AS lat
               {geom}
        {base} ORDER BY {_SORTS.get(sort, _SORTS['severity'])} LIMIT :lim OFFSET :off""",
        {**params, "lim": page.limit, "off": page.offset})
    if fmt in ("geojson", "centroids"):
        return feature_collection(items, id_key="alert_code",
                                  extra={"numberMatched": total, "numberReturned": len(items)})
    return {"total": total, "limit": page.limit, "offset": page.offset, "items": items}


@router.get("/alerts", summary="Alert queue (filters; sort by severity; JSON or GeoJSON)")
def get_alerts(
    status: str | None = Query(None, description="Comma-separated statuses"),
    severity: str | None = Query(None, description="HIGH,MEDIUM,LOW"),
    district: str | None = None, mandal: str | None = None,
    month: str | None = Query(None, description="Monitoring month YYYY-MM"),
    asset: str | None = None, zone: str | None = None, assignee: str | None = None,
    q: str | None = None, bbox: str | None = None, open_only: bool = False,
    reverted: Literal["include", "hide", "only"] = Query("include", description="Reverted (TRANSIENT) alerts"),
    change_type: str | None = Query(None, description="FILL,BUILT,AGRI_INGRESS,WATER_LOSS"),
    sort: Literal["severity", "newest", "oldest", "area", "confidence"] = "severity",
    format: Literal["json", "geojson", "centroids"] = Query("json", description="centroids: one point per alert (map)"),
    limit: int = Query(50, ge=1, le=20000, description="≤ 1000, except format=centroids (≤ 20000)"),
    offset: int = Query(0, ge=0),
    user: Principal = Depends(current_user),
):
    # the map asks for every open alert as points (~70 B each); polygons and JSON pages stay capped at 1000
    if format != "centroids" and limit > 1000:
        raise HTTPException(422, "limit must be ≤ 1000 (use format=centroids for the full map)")
    page = Page(limit=limit, offset=offset)
    return list_alerts(user, page, format, sort, status=status, severity=severity, district=district, mandal=mandal,
                       month=month, asset=asset, zone=zone, q=q, bbox=parse_bbox(bbox), open_only=open_only,
                       assignee=assignee, reverted=reverted, change_type=change_type)


@router.get("/alerts/lifecycle", summary="Alert state machine: allowed transitions, roles, reason codes")
def get_lifecycle(user: Principal = Depends(current_user)):
    return lifecycle.as_table()


def _boundary(bid: int | None) -> dict | None:
    if not bid:
        return None
    b = row("""
        SELECT b.boundary_id, b.btype::text AS btype, b.lstatus::text AS legal_status,
               round(b.area_m2::numeric, 1)::float AS area_m2, b.derivation_rule, b.derived_from_boundary_id,
               b.positional_accuracy_m::float AS positional_accuracy_m, b.capture_method, b.valid_from,
               ST_AsGeoJSON(b.geom, 6)::json AS geometry,
               sr.native_id, ds.source_id, ds.publisher, ds.authority_level, ss.retrieved_at, ss.raw_sha256,
               li.kind AS instrument_kind, li.reference AS instrument_reference, li.issued_by, li.issued_on
        FROM asset_boundary b
        LEFT JOIN source_record sr ON sr.source_record_id = b.source_record_id
        LEFT JOIN source_snapshot ss ON ss.snapshot_id = sr.snapshot_id
        LEFT JOIN data_source ds ON ds.source_id = ss.source_id
        LEFT JOIN legal_instrument li ON li.instrument_id = b.instrument_id
        WHERE b.boundary_id = :b""", {"b": bid})
    if b:
        b["is_derived"] = b["btype"] in ("BUFFER_DERIVED", "OBSERVED_MAX_EXTENT")
    return b


def alert_package(code: str, user: Principal) -> dict:
    """Full evidence package (PRD §10) for one alert."""
    al = get_visible_alert(code, user)
    aid = al["alert_id"]
    asset = row("""SELECT asset_id, asset_code, kind::text AS kind, primary_name, name_te, district_code, district_name,
                          mandal_code, mandal_name, village_name, governing_reason, reference_status, priority
                   FROM asset WHERE asset_id = :a""", {"a": al["asset_id"]})
    asset["identifiers"] = rows("SELECT scheme, value FROM asset_identifier WHERE asset_id = :a ORDER BY scheme",
                                {"a": al["asset_id"]})
    buf = row("""SELECT boundary_id FROM asset_boundary WHERE asset_id = :a AND valid_to IS NULL
                 AND btype IN ('BUFFER_NOTIFIED','BUFFER_DERIVED') ORDER BY btype = 'BUFFER_NOTIFIED' DESC LIMIT 1""",
              {"a": al["asset_id"]})
    geo = row("""
        WITH g AS (SELECT geom FROM asset_boundary WHERE boundary_id = :gov),
             buf AS (SELECT geom FROM asset_boundary WHERE boundary_id = :buf)
        SELECT ST_AsGeoJSON(al.geom, 6)::json AS geometry,
               ST_X(ST_PointOnSurface(al.geom)) AS lon, ST_Y(ST_PointOnSurface(al.geom)) AS lat,
               ST_Area(al.geom::geography) AS polygon_area_m2,
               ST_Area(ST_Intersection(al.geom, (SELECT geom FROM g))::geography) AS inside_governing_m2,
               CASE WHEN EXISTS (SELECT 1 FROM buf) THEN ST_Area(ST_Intersection(al.geom,
                    ST_Difference((SELECT geom FROM buf), (SELECT geom FROM g)))::geography) END AS inside_buffer_m2,
               ST_Area(ST_Intersection(al.geom, ST_Difference(ST_Buffer((SELECT geom FROM g)::geography, 100)::geometry,
                    coalesce((SELECT geom FROM buf), (SELECT geom FROM g))))::geography) AS adjacent_100m_m2
        FROM alert al WHERE al.alert_id = :id""",
        {"id": aid, "gov": al["governing_boundary_id"], "buf": buf["boundary_id"] if buf else None})
    cands = rows("""
        SELECT c.candidate_id, c.from_class, c.to_class, c.zone::text AS zone, c.zone_areas, c.area_m2,
               c.first_seen::text AS first_seen, c.last_seen::text AS last_seen, c.n_obs_supporting,
               c.n_obs_contradicting, c.seasonal_test, c.confidence, c.severity, c.tier, c.state,
               c.supporting_obs::text[] AS supporting_obs, c.run_id::text AS run_id
        FROM alert_candidate ac JOIN change_candidate c ON c.candidate_id = ac.candidate_id
        WHERE ac.alert_id = :id ORDER BY c.first_seen""", {"id": aid})
    supp = sorted({d for c in cands for d in (c["supporting_obs"] or [])})
    last_seen = al.get("last_seen")      # change-engine columns (005_change.sql) take precedence when present
    persistence = {
        "first_seen": (al["first_seen"].isoformat() if al["first_seen"] else
                       min((c["first_seen"] for c in cands if c["first_seen"]), default=None)),
        "last_seen": (last_seen.isoformat() if last_seen else
                      max((c["last_seen"] for c in cands if c["last_seen"]), default=None)),
        "n_obs_supporting": (al.get("n_obs_supporting") if al.get("n_obs_supporting") is not None else
                             max((c["n_obs_supporting"] or 0 for c in cands), default=None)),
        "n_obs_contradicting": max((c["n_obs_contradicting"] or 0 for c in cands), default=None),
        "supporting_obs": supp, "provisional": al["provisional"], "confirmed": al.get("confirmed"),
        "candidate_state": al.get("candidate_state"),
    }
    zone_areas = al.get("zone_areas") or next((c["zone_areas"] for c in cands if c["zone_areas"]), None)
    evidence = rows("""
        SELECT evidence_id::text, kind, uri, sha256, obs_date::text AS obs_date, collection, captured_at, meta,
               inspection_id::text AS inspection_id,
               ST_X(capture_geom) AS lon, ST_Y(capture_geom) AS lat
        FROM evidence_item WHERE alert_id = :id ORDER BY kind, obs_date""", {"id": aid})
    for e in evidence:
        e["url"] = evidence_url(e.pop("uri"))
    transitions = rows("""SELECT from_status::text AS from_status, to_status::text AS to_status, reason_code, comment,
                                 actor, at FROM alert_transition WHERE alert_id = :id ORDER BY at, transition_id""",
                       {"id": aid})
    reviews = rows("""SELECT review_id::text, reviewer, stage, is_real_change, change_class_corrected, decision, comment, at
                      FROM review WHERE alert_id = :id ORDER BY at""", {"id": aid})
    inspections = rows("""SELECT inspection_id::text, inspector, visited_at, ST_X(visit_point) AS lon,
                                 ST_Y(visit_point) AS lat, checklist, finding, notes, synced_at
                          FROM field_inspection WHERE alert_id = :id ORDER BY visited_at""", {"id": aid})
    for i in inspections:
        i["photos"] = [e for e in evidence if e["inspection_id"] == i["inspection_id"]]
    referrals = rows("""SELECT referral_id::text, to_authority, reference_no, sent_at, outcome, outcome_at
                        FROM referral WHERE alert_id = :id ORDER BY sent_at""", {"id": aid})
    run_ids = list(dict.fromkeys([str(al["run_id"])] * bool(al["run_id"]) + [c["run_id"] for c in cands if c["run_id"]]))
    runs = rows("""
        SELECT r.run_id::text, r.kind, r.code_version, r.params_sha256, r.started_at, r.finished_at, r.status,
               m.name AS model_name, m.task AS model_task, m.architecture AS model_architecture,
               m.artifact_sha256 AS model_sha256, m.training_data_snapshot, m.approved_by AS model_approved_by,
               m.model_version_id::text AS model_version_id
        FROM pipeline_run r LEFT JOIN model_version m ON m.model_version_id = r.model_version_id
        WHERE r.run_id::text = ANY(:ids)""", {"ids": run_ids})
    # QA M8: the segmentation model(s) behind an ML-mode alert — from the run itself, else from the land-state
    # products of the alert's cell over the observations that supported it
    models = rows("""
        SELECT m.model_version_id::text, m.name, m.task, m.architecture, m.artifact_sha256, m.training_data_snapshot,
               m.approved_by, m.approved_at, m.created_at, count(cp.*) AS n_products,
               min(cp.obs_date)::text AS first_product, max(cp.obs_date)::text AS last_product
        FROM model_version m
        LEFT JOIN cell_product cp ON cp.model_version_id = m.model_version_id AND cp.cell_id = :cell
             AND cp.product = 'landstate' AND (cardinality(CAST(:sup AS date[])) = 0 OR cp.obs_date = ANY(CAST(:sup AS date[])))
        WHERE m.model_version_id IN (SELECT model_version_id FROM pipeline_run WHERE run_id::text = ANY(:ids))
           OR (:ml AND EXISTS (SELECT 1 FROM cell_product x WHERE x.model_version_id = m.model_version_id
                               AND x.cell_id = :cell AND x.product = 'landstate'))
        GROUP BY m.model_version_id ORDER BY count(cp.*) DESC""",
        {"ids": run_ids, "cell": al.get("cell_id"), "sup": supp,
         "ml": bool((al.get("engine_key") or "").startswith("ml-"))})
    merged_into = row("SELECT alert_code FROM alert WHERE alert_id = :m", {"m": al["merged_into"]}) \
        if al["merged_into"] else None
    return {
        "alert_code": al["alert_code"], "status": al["status"],
        "severity_label": (al["severity_label"] or "").upper() or None, "severity": al["severity"],
        "confidence": al["confidence"], "change_type": al["change_type"], "zone": al["zone"],
        "area_m2": al["area_m2"], "monitoring_month": al["monitoring_month"].isoformat()[:7],
        "first_seen": persistence["first_seen"], "provisional": al["provisional"], "summary": al["summary"],
        "from_class": al.get("from_class"), "to_class": al.get("to_class"), "confirmed": al.get("confirmed"),
        "candidate_state": al.get("candidate_state"),
        "reverted": al.get("candidate_state") == "TRANSIENT",
        "inside_m2": al.get("inside_m2") if al.get("inside_m2") is not None else
                     (al.get("zone_areas") or {}).get("INSIDE_GOVERNING"),
        "current_area_m2": al.get("current_area_m2"), "was_provisional": al.get("was_provisional"),
        "assignee": al["assignee"], "due_at": al["due_at"], "created_at": al["created_at"],
        "updated_at": al["updated_at"], "merged_into": merged_into["alert_code"] if merged_into else None,
        "geometry": geo["geometry"], "centroid": {"lon": geo["lon"], "lat": geo["lat"]},
        "zone_areas": zone_areas,
        "zone_areas_computed": {k: (round(geo[k], 1) if geo[k] is not None else None)
                                for k in ("polygon_area_m2", "inside_governing_m2", "inside_buffer_m2",
                                          "adjacent_100m_m2")},
        "persistence": persistence,
        "asset": {k: v for k, v in asset.items() if k != "asset_id"},
        "governing_boundary": _boundary(al["governing_boundary_id"]),
        "buffer_boundary": _boundary(buf["boundary_id"]) if buf else None,
        "candidates": cands, "evidence": [e for e in evidence if e["kind"] != "FIELD_PHOTO"],
        "transitions": transitions, "reviews": reviews, "inspections": inspections, "referrals": referrals,
        "provenance": {"runs": runs, "alert_run_id": str(al["run_id"]) if al["run_id"] else None,
                       "engine_key": al.get("engine_key"), "track_key": al.get("track_key"), "models": models},
        "allowed_transitions": [{"to": r.to, "requires_reason": r.requires_reason, "label": r.label}
                                for r in lifecycle.allowed_for(al["status"], user.roles)],
        "disclaimer": DISCLAIMER,
    }


@router.get("/alerts/{code}", summary="Full evidence package for an alert (PRD §10)")
def get_alert(code: str, user: Principal = Depends(current_user)):
    return alert_package(code, user)


# ---------------------------------------------------------------- transitions
class TransitionIn(BaseModel):
    to_status: str = Field(description="Target status, see GET /alerts/lifecycle")
    reason_code: str | None = Field(None, max_length=40)
    comment: str | None = Field(None, max_length=4000)
    merged_into: str | None = Field(None, description="alert_code of the surviving alert (MERGED only)")
    assignee: str | None = Field(None, max_length=100, description="username (ASSIGNED_FIELD)")
    due_at: dt.datetime | None = Field(None, description="SLA due date (ASSIGNED_FIELD)")
    expected_status: str | None = Field(None, description="Optimistic concurrency: fail with 409 if status changed")


ASSIGNABLE_ROLES = ("FIELD_INSPECTOR", "MONITORING_OFFICER")


def assignable_users(conn, al: dict | None = None, caller: Principal | None = None) -> list[dict]:
    """Active users who may receive field work: role FIELD_INSPECTOR / MONITORING_OFFICER whose own jurisdiction
    covers the alert (``al``), or, for a listing, overlaps the caller's jurisdiction (all of them if statewide)."""
    from llw.api.common import alert_scope
    from llw.api.security import load_principal
    cands = conn.execute(text("""SELECT username, name, designation, roles FROM app_user
                                 WHERE active AND roles && CAST(:r AS text[]) ORDER BY username"""),
                         {"r": list(ASSIGNABLE_ROLES)}).mappings().all()
    out = []
    for u in cands:
        p = load_principal(u["username"])
        if p is None:
            continue
        if al is not None:
            sc, sp = alert_scope(p)
            ok = bool(conn.execute(text(f"SELECT 1 FROM alert al JOIN asset a ON a.asset_id = al.asset_id "
                                        f"WHERE al.alert_id = :i AND {sc}"), {"i": al["alert_id"], **sp}).first())
        elif caller is not None and not caller.statewide:
            ok = p.statewide or bool(p.district_codes_covered() & caller.district_codes_covered()
                                     or set(p.jur_names) & set(caller.jur_names))
        else:
            ok = True
        if ok:
            out.append({"username": u["username"], "name": u["name"], "designation": u["designation"],
                        "roles": list(u["roles"] or [])})
    return out


def check_assignee(conn, username: str, al: dict) -> None:
    ok = {u["username"] for u in assignable_users(conn, al)}
    if username not in ok:
        raise HTTPException(422, f"{username} cannot be assigned this alert "
                                 f"(needs an active {' / '.join(ASSIGNABLE_ROLES)} covering its jurisdiction)")


def do_transition(code: str, body: TransitionIn, user: Principal) -> dict:
    to = body.to_status.upper()
    if to not in lifecycle.ALL_STATUSES:
        raise HTTPException(422, f"unknown status {to}")
    with user_tx(user) as c:
        al = get_visible_alert(code, user, conn=c)
        cur = c.execute(text("SELECT status::text FROM alert WHERE alert_id = :i FOR UPDATE"),
                        {"i": al["alert_id"]}).scalar()
        if body.expected_status and body.expected_status.upper() != cur:
            raise HTTPException(409, f"alert status is {cur}, expected {body.expected_status}")
        rule = lifecycle.find_rule(cur, to)
        if rule is None:
            allowed = [r.to for r in lifecycle.TRANSITIONS.get(cur, ())]
            raise HTTPException(409, f"transition {cur} → {to} is not allowed (allowed: {', '.join(allowed) or 'none'})")
        if not user.has("ADMIN", *rule.roles):
            raise HTTPException(403, f"{cur} → {to} requires one of roles: ADMIN, {', '.join(rule.roles)}")
        reason = body.reason_code.upper() if body.reason_code else None
        if rule.requires_reason and reason not in lifecycle.DISMISS_REASONS:
            raise HTTPException(422, f"reason_code required, one of {', '.join(lifecycle.DISMISS_REASONS)}")
        if reason == "OTHER" and not (body.comment or "").strip():
            raise HTTPException(422, "comment required when reason_code is OTHER")
        sets, params = ["status = CAST(:to AS alert_status)", "updated_at = now()"], {"to": to, "i": al["alert_id"]}
        comment = body.comment
        if to == "MERGED":
            if not body.merged_into or body.merged_into == code:
                raise HTTPException(422, "merged_into (another alert_code) is required for MERGED")
            target = get_visible_alert(body.merged_into, user, conn=c)
            # lock the target, then refuse closed/merged targets and cycles (A→B→…→A)
            tstat = c.execute(text("SELECT status::text FROM alert WHERE alert_id = :t FOR UPDATE"),
                              {"t": target["alert_id"]}).scalar()
            if tstat in lifecycle.RESOLVED:
                raise HTTPException(409, f"cannot merge into {body.merged_into}: it is {tstat}")
            cycle = c.execute(text("""
                WITH RECURSIVE chain(id, depth) AS (
                    SELECT CAST(:t AS uuid), 0
                    UNION ALL SELECT a.merged_into, chain.depth + 1 FROM alert a JOIN chain ON a.alert_id = chain.id
                    WHERE a.merged_into IS NOT NULL AND chain.depth < 100)
                SELECT EXISTS (SELECT 1 FROM chain WHERE id = :i)"""), {"t": target["alert_id"], "i": al["alert_id"]}).scalar()
            if cycle:
                raise HTTPException(409, "merge would create a cycle")
            sets.append("merged_into = :m")
            params["m"] = target["alert_id"]
            comment = f"[merged into {body.merged_into}] {comment or ''}".strip()
        if to == "ASSIGNED_FIELD":
            if body.assignee:
                check_assignee(c, body.assignee, al)
                sets.append("assignee = :as")
                params["as"] = body.assignee
                comment = f"[assigned to {body.assignee}] {comment or ''}".strip()
            if body.due_at:
                sets.append("due_at = :due")
                params["due"] = body.due_at
        # reason code and comment go into the hash-chained STATUS audit row (alert_audit trigger, migration 006)
        c.execute(text("SELECT set_config('llw.reason_code', :r, true), set_config('llw.comment', :cm, true)"),
                  {"r": reason or "", "cm": comment or ""})
        c.execute(text(f"UPDATE alert SET {', '.join(sets)} WHERE alert_id = :i"), params)
        t = c.execute(text("""INSERT INTO alert_transition(alert_id, from_status, to_status, reason_code, comment, actor)
                              VALUES (:i, CAST(:f AS alert_status), CAST(:to AS alert_status), :r, :cm, :a)
                              RETURNING transition_id, at"""),
                      {"i": al["alert_id"], "f": cur, "to": to, "r": reason, "cm": comment,
                       "a": user.username}).mappings().first()
    return {"alert_code": code, "from_status": cur, "to_status": to, "reason_code": reason,
            "transition_id": t["transition_id"], "at": t["at"], "actor": user.username}


@router.post("/alerts/{code}/transition", summary="Move an alert through the lifecycle (state machine enforced)")
def post_transition(code: str, body: TransitionIn, user: Principal = Depends(current_user)):
    return do_transition(code, body, user)


class BulkTransitionIn(TransitionIn):
    alert_codes: list[str] = Field(min_length=1, max_length=200)


@router.post("/alerts/bulk-transition", summary="Bulk triage: apply one transition to many alerts (each checked)")
def post_bulk_transition(body: BulkTransitionIn, user: Principal = Depends(current_user)):
    results = []
    for code in body.alert_codes:
        try:
            results.append({"ok": True, **do_transition(code, body, user)})
        except HTTPException as e:
            results.append({"ok": False, "alert_code": code, "status_code": e.status_code, "error": e.detail})
    return {"applied": sum(r["ok"] for r in results), "failed": sum(not r["ok"] for r in results), "results": results}


# ---------------------------------------------------------------- reviews
class ReviewIn(BaseModel):
    stage: Literal["DESK", "HIRES", "FIELD", "FINAL"] = "DESK"
    is_real_change: bool | None = None
    change_class_corrected: str | None = Field(None, max_length=40)
    decision: str | None = Field(None, max_length=60)
    comment: str | None = Field(None, max_length=4000)


@router.post("/alerts/{code}/review", status_code=201, summary="Record a review (feeds model QA / training labels)")
def post_review(code: str, body: ReviewIn,
                user: Principal = Depends(require_roles("REVIEWER", "GIS_ANALYST", "MONITORING_OFFICER"))):
    with user_tx(user) as c:
        al = get_visible_alert(code, user, conn=c)
        r = c.execute(text("""INSERT INTO review(alert_id, reviewer, stage, is_real_change, change_class_corrected,
                                                 decision, comment)
                              VALUES (:i, :u, :s, :rc, :cc, :d, :cm) RETURNING review_id::text, at"""),
                      {"i": al["alert_id"], "u": user.username, "s": body.stage, "rc": body.is_real_change,
                       "cc": body.change_class_corrected, "d": body.decision, "cm": body.comment}).mappings().first()
        audit(c, user, "review", r["review_id"], "CREATE", after={"alert_code": code, **body.model_dump()})
    return {"review_id": r["review_id"], "at": r["at"], "alert_code": code}


# ---------------------------------------------------------------- field inspection
_IMG_FORMATS = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"), "WEBP": ("image/webp", ".webp")}
MAX_PHOTOS = 12
MAX_PIXELS = 40_000_000           # ~40 MP; larger images (or decompression bombs) are refused


def _validated_photo(name: str | None, data: bytes) -> tuple[bytes, str, str, dict]:
    """Decode with Pillow (the bytes must really be a JPEG/PNG/WebP image, whatever the Content-Type says), then
    re-encode: strips any trailing payload / polyglot content. EXIF (GPS, capture time) is kept for JPEG."""
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            if fmt not in _IMG_FORMATS:
                raise HTTPException(415, f"{name}: unsupported image format {fmt} (JPEG, PNG or WebP)")
            if im.width * im.height > MAX_PIXELS:
                raise HTTPException(413, f"{name}: image larger than {MAX_PIXELS // 1_000_000} MP")
            im.load()
            exif = im.info.get("exif")
            meta = {"width": im.width, "height": im.height, "format": fmt}
            out = io.BytesIO()
            if fmt == "JPEG":
                im.convert("RGB").save(out, "JPEG", quality=92, **({"exif": exif} if exif else {}))
            elif fmt == "PNG":
                im.save(out, "PNG", optimize=True)
            else:
                im.save(out, "WEBP", quality=92)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        raise HTTPException(415, f"{name}: not a valid image") from e
    ct, ext = _IMG_FORMATS[fmt]
    return out.getvalue(), ct, ext, meta


@router.post("/alerts/{code}/inspection", status_code=201,
             summary="Field inspection with geotagged photos (multipart). Flags capture > 100 m from alert centroid")
def post_inspection(
    code: str,
    lon: float = Form(..., ge=-180, le=180), lat: float = Form(..., ge=-90, le=90),
    visited_at: dt.datetime | None = Form(None), finding: str | None = Form(None, max_length=60),
    notes: str | None = Form(None, max_length=8000), checklist: str | None = Form(None, description="JSON object"),
    photos: list[UploadFile] = File(default_factory=list),
    user: Principal = Depends(require_roles("FIELD_INSPECTOR", "MONITORING_OFFICER")),
):
    # plain def (not async): DB and file IO run in the threadpool instead of blocking the event loop
    s = api_settings()
    try:
        checklist_obj = json.loads(checklist) if checklist else None
    except json.JSONDecodeError as e:
        raise HTTPException(422, "checklist must be JSON") from e
    if len(photos) > MAX_PHOTOS:
        raise HTTPException(413, f"at most {MAX_PHOTOS} photos per inspection")
    al = get_visible_alert(code, user)
    if al["status"] in lifecycle.RESOLVED:
        raise HTTPException(409, f"alert is {al['status']}; reopen it before recording an inspection")
    dist = row("""SELECT ST_Distance(ST_SetSRID(ST_MakePoint(:x,:y),4326)::geography,
                                     ST_Centroid(geom)::geography) AS d_centroid,
                         ST_Distance(ST_SetSRID(ST_MakePoint(:x,:y),4326)::geography, geom::geography) AS d_polygon
                  FROM alert WHERE alert_id = :i""", {"x": lon, "y": lat, "i": al["alert_id"]})
    far = dist["d_centroid"] > s.field_photo_max_distance_m
    # read & validate all photos before writing anything
    blobs = []
    for f in photos:
        raw = f.file.read(s.max_upload_mb * 1024 * 1024 + 1)
        if len(raw) > s.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"{f.filename}: larger than {s.max_upload_mb} MB")
        data, ctype, ext, imeta = _validated_photo(f.filename, raw)
        blobs.append((f, ext, data, hashlib.sha256(data).hexdigest(),
                      {**imeta, "content_type": ctype, "declared_content_type": f.content_type,
                       "original_sha256": hashlib.sha256(raw).hexdigest(), "original_bytes": len(raw)}))
    insp_id = str(uuid.uuid4())
    field_dir = s.evidence_dir / code / "field"
    received = dt.datetime.now(dt.timezone.utc)
    written: list[Path] = []
    try:
        with user_tx(user) as c:
            c.execute(text("""INSERT INTO field_inspection(inspection_id, alert_id, inspector, visited_at, visit_point,
                                                           checklist, finding, notes, synced_at)
                              VALUES (:id, :a, :u, :v, ST_SetSRID(ST_MakePoint(:x,:y),4326), CAST(:cl AS jsonb),
                                      :f, :n, now())"""),
                      {"id": insp_id, "a": al["alert_id"], "u": user.username, "v": visited_at or received,
                       "x": lon, "y": lat, "cl": json.dumps(checklist_obj) if checklist_obj is not None else None,
                       "f": finding, "n": notes})
            items = []
            for f, ext, data, sha, imeta in blobs:
                field_dir.mkdir(parents=True, exist_ok=True)
                # one file per inspection: a rolled-back upload never deletes a file another inspection references
                path = field_dir / f"{insp_id[:8]}_{sha[:16]}{ext}"
                if not path.exists():
                    path.write_bytes(data)
                    written.append(path)
                rel = path.relative_to(s.data_dir).as_posix()
                meta = {"original_filename": f.filename, **imeta, "bytes": len(data),
                        "server_received_at": received.isoformat(), "distance_to_centroid_m": round(dist["d_centroid"], 1),
                        "distance_to_polygon_m": round(dist["d_polygon"], 1), "far_from_alert": far,
                        "max_distance_m": s.field_photo_max_distance_m}
                ev = c.execute(text("""INSERT INTO evidence_item(alert_id, inspection_id, kind, uri, sha256, captured_at,
                                                                 capture_geom, meta)
                                       VALUES (:a, :ins, 'FIELD_PHOTO', :uri, :sha, :cap,
                                               ST_SetSRID(ST_MakePoint(:x,:y),4326), CAST(:m AS jsonb))
                                       RETURNING evidence_id::text"""),
                               {"a": al["alert_id"], "ins": insp_id, "uri": rel, "sha": sha,
                                "cap": visited_at or received, "x": lon, "y": lat, "m": json.dumps(meta)}).scalar()
                items.append({"evidence_id": ev, "sha256": sha, "url": evidence_url(rel), "bytes": len(data)})
            audit(c, user, "field_inspection", insp_id, "CREATE",
                  after={"alert_code": code, "finding": finding, "photos": [i["sha256"] for i in items],
                         "far_from_alert": far, "distance_to_centroid_m": round(dist["d_centroid"], 1)})
    except Exception:
        for p in written:  # keep disk consistent with DB on rollback
            p.unlink(missing_ok=True)
        raise
    return {"inspection_id": insp_id, "alert_code": code, "photos": items,
            "distance_to_centroid_m": round(dist["d_centroid"], 1), "far_from_alert": far,
            "warning": (f"capture point is {dist['d_centroid']:.0f} m from the alert centroid "
                        f"(> {s.field_photo_max_distance_m:.0f} m)") if far else None}


# ---------------------------------------------------------------- dossier
@router.get("/alerts/{code}/dossier.pdf", response_class=Response,
            responses={200: {"content": {"application/pdf": {}}}}, summary="Alert dossier PDF with verification code")
def get_dossier(code: str, user: Principal = Depends(current_user)):
    from llw.api import pdf
    pkg = alert_package(code, user)
    data, vcode = pdf.alert_dossier(pkg, user)
    with user_tx(user) as c:
        audit(c, user, "alert_dossier", code, "EXPORT",
              after={"verification_code": vcode, "sha256": hashlib.sha256(data).hexdigest(), "status": pkg["status"]})
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{code}_dossier.pdf"',
                             "X-Verification-Code": vcode})
