"""OGC API – Features (Part 1 core, read-only, GeoJSON) for assets and alerts (NFR-11).

Lightweight implementation so TGRAC/HMDA GIS clients (QGIS ≥ 3.16, ArcGIS Pro, GDAL 'OAPIF') can consume
layers. Auth: same Bearer token / jurisdiction scoping as the rest of the API.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from llw.api.common import Page, parse_bbox
from llw.api.routers.alerts import list_alerts
from llw.api.routers.assets import list_assets
from llw.api.security import Principal, current_user

router = APIRouter(prefix="/ogc", tags=["ogc"])
GEOJSON = "application/geo+json"

COLLECTIONS = {
    "assets": {"title": "Monitored waterbodies / protected assets (governing boundary)",
               "description": "Canonical registry assets with their governing boundary geometry."},
    "alerts": {"title": "Change alerts (suspected change — not a legal determination)",
               "description": "Monthly change alerts with lifecycle status, scoped to the caller's jurisdiction."},
}
CONFORMANCE = ["http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/core",
               "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/geojson",
               "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/oas30"]


def _base(request: Request) -> str:
    # Starlette's base_url already includes root_path (e.g. /api behind nginx); appending it again gave /api/api
    return str(request.base_url).rstrip("/")


def _coll(cid: str, base: str) -> dict:
    return {"id": cid, **COLLECTIONS[cid], "itemType": "feature",
            "crs": ["http://www.opengis.net/def/crs/OGC/1.3/CRS84"],
            "extent": {"spatial": {"bbox": [[77.0, 15.8, 81.8, 19.95]]}},  # Telangana
            "links": [{"href": f"{base}/ogc/collections/{cid}/items", "rel": "items", "type": GEOJSON},
                      {"href": f"{base}/ogc/collections/{cid}", "rel": "self", "type": "application/json"}]}


@router.get("", summary="OGC API landing page")
def landing(request: Request, user: Principal = Depends(current_user)):
    b = _base(request)
    return {"title": "Lake & Land Watch — OGC API Features", "links": [
        {"href": f"{b}/ogc", "rel": "self", "type": "application/json"},
        {"href": f"{b}/openapi.json", "rel": "service-desc", "type": "application/vnd.oai.openapi+json;version=3.0"},
        {"href": f"{b}/ogc/conformance", "rel": "conformance", "type": "application/json"},
        {"href": f"{b}/ogc/collections", "rel": "data", "type": "application/json"}]}


@router.get("/conformance")
def conformance(user: Principal = Depends(current_user)):
    return {"conformsTo": CONFORMANCE}


@router.get("/collections")
def collections(request: Request, user: Principal = Depends(current_user)):
    b = _base(request)
    return {"collections": [_coll(c, b) for c in COLLECTIONS],
            "links": [{"href": f"{b}/ogc/collections", "rel": "self", "type": "application/json"}]}


@router.get("/collections/{cid}")
def collection(cid: str, request: Request, user: Principal = Depends(current_user)):
    if cid not in COLLECTIONS:
        raise HTTPException(404, "no such collection")
    return _coll(cid, _base(request))


def _items(cid: str, user: Principal, limit: int, offset: int, bbox: str | None) -> dict:
    page = Page(limit, offset)
    bb = parse_bbox(bbox)
    if cid == "assets":
        return list_assets(user, page, "geojson", "code", bbox=bb)
    if cid == "alerts":
        return list_alerts(user, page, "geojson", "severity", bbox=bb)
    raise HTTPException(404, "no such collection")


@router.get("/collections/{cid}/items", summary="Features as GeoJSON (bbox, limit, offset)")
def items(cid: str, request: Request, bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
          limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
          user: Principal = Depends(current_user)):
    fc = _items(cid, user, limit, offset, bbox)
    b = _base(request)
    q = f"&bbox={bbox}" if bbox else ""
    links = [{"href": f"{b}/ogc/collections/{cid}/items?limit={limit}&offset={offset}{q}", "rel": "self",
              "type": GEOJSON}]
    if offset + limit < fc["numberMatched"]:
        links.append({"href": f"{b}/ogc/collections/{cid}/items?limit={limit}&offset={offset + limit}{q}",
                      "rel": "next", "type": GEOJSON})
    fc["links"] = links
    return JSONResponse(jsonable_encoder(fc), media_type=GEOJSON)


@router.get("/collections/{cid}/items/{fid}", summary="Single feature")
def item(cid: str, fid: str, user: Principal = Depends(current_user)):
    if cid == "assets":
        fc = list_assets(user, Page(1, 0), "geojson", "code", code=fid)
    elif cid == "alerts":
        fc = list_alerts(user, Page(1, 0), "geojson", "severity", code=fid)
    else:
        raise HTTPException(404, "no such collection")
    if not fc["features"]:
        raise HTTPException(404, "feature not found")
    return JSONResponse(jsonable_encoder(fc["features"][0]), media_type=GEOJSON)
