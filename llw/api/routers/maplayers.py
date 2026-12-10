"""Map support: all current boundaries in a bbox (GeoJSON fallback when Martin tiles are unavailable), users list."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from llw.api.common import asset_scope, feature_collection, parse_bbox
from llw.api.dbutil import rows
from llw.api.security import Principal, current_user

router = APIRouter(tags=["assets"])


@router.get("/map/boundaries", summary="Current typed boundaries in a bbox (GeoJSON), for map display")
def boundaries(bbox: str = Query(..., description="minLon,minLat,maxLon,maxLat"),
               limit: int = Query(5000, ge=1, le=20000), user: Principal = Depends(current_user)):
    bb = parse_bbox(bbox)
    sc, p = asset_scope(user)
    items = rows(f"""
        SELECT b.boundary_id, a.asset_code, a.primary_name, a.kind::text AS kind, b.btype::text AS btype,
               b.lstatus::text AS lstatus, (a.governing_boundary_id = b.boundary_id) AS is_governing,
               a.monitoring_state,
               EXISTS (SELECT 1 FROM alert x WHERE x.asset_id = a.asset_id AND x.status::text NOT IN
                       ('DISMISSED','MERGED','CLOSED','NO_ENCROACHMENT','AUTHORISED_WORK')) AS has_open_alert,
               ST_AsGeoJSON(ST_SimplifyPreserveTopology(b.geom, 0.000005), 6)::json AS geometry
        FROM asset_boundary b JOIN asset a ON a.asset_id = b.asset_id
        WHERE b.valid_to IS NULL AND a.valid_to IS NULL AND {sc}
          AND b.geom && ST_MakeEnvelope(:x0, :y0, :x1, :y1, 4326)
        ORDER BY (b.btype = 'OBSERVED_MAX_EXTENT'), b.boundary_id LIMIT :lim""",
                 {**p, "x0": bb[0], "y0": bb[1], "x1": bb[2], "y1": bb[3], "lim": limit})
    return feature_collection(items, id_key="boundary_id", extra={"truncated": len(items) == limit})


@router.get("/users", summary="Active users (for assignment), optionally filtered by role", tags=["auth"])
def users(role: str | None = None, user: Principal = Depends(current_user)):
    return rows("""SELECT username, name, designation, roles FROM app_user
                   WHERE active AND (CAST(:r AS text) IS NULL OR :r = ANY(roles)) ORDER BY username""", {"r": role})


@router.get("/meta/classes", summary="Land-state classes (ids, codes, colours) from config/classes.yaml", tags=["system"])
def land_classes(user: Principal = Depends(current_user)):
    from llw.api.classes import classes
    return classes()
