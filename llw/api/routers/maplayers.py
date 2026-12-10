"""Map support: all current boundaries in a bbox (GeoJSON fallback when Martin tiles are unavailable), users list."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from llw.api.common import asset_scope, feature_collection, get_visible_alert, parse_bbox
from llw.api.dbutil import rows
from llw.api.security import Principal, current_user, require_roles
from llw.db import engine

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


@router.get("/users", summary="Users who can be assigned field work (desk roles only), scoped to the caller's "
                           "jurisdiction or, with ?alert=, to that alert", tags=["auth"])
def users(role: str | None = None, alert: str | None = None,
          user: Principal = Depends(require_roles("MONITORING_OFFICER", "GIS_ANALYST"))):
    from llw.api.routers.alerts import assignable_users
    with engine().connect() as c:
        al = get_visible_alert(alert, user, conn=c) if alert else None
        out = assignable_users(c, al=al, caller=user)
    return [u for u in out if not role or role.upper() in u["roles"]]


@router.get("/meta/classes", summary="Land-state classes (ids, codes, colours) from config/classes.yaml", tags=["system"])
def land_classes(user: Principal = Depends(current_user)):
    from llw.api.classes import classes
    return classes()
