"""Shared helpers for routers: GeoJSON, pagination, evidence URLs, visibility checks."""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from fastapi import HTTPException, Query

from llw.api.dbutil import row
from llw.api.lifecycle import RESOLVED
from llw.api.security import Principal
from llw.config import settings

DISCLAIMER = ("Suspected change detected from satellite imagery — not a legal determination. "
              "Boundaries shown are as recorded in the registry with their stated provenance; "
              "field verification and the competent authority's decision are required before any action.")
REFERENCE_STATUS_NOTE = "TGRAC reference status — not verified"

RESOLVED_SQL = "(" + ",".join(f"'{s}'" for s in RESOLVED) + ")"
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def feature_collection(items: list[dict], geom_key: str = "geometry", id_key: str | None = None,
                       extra: dict | None = None) -> dict:
    feats = []
    for it in items:
        props = {k: v for k, v in it.items() if k != geom_key}
        f = {"type": "Feature", "geometry": it.get(geom_key), "properties": props}
        if id_key:
            f["id"] = it.get(id_key)
        feats.append(f)
    fc = {"type": "FeatureCollection", "features": feats}
    if extra:
        fc.update(extra)
    return fc


class Page:
    def __init__(self, limit: int = Query(50, ge=1, le=1000), offset: int = Query(0, ge=0)):
        self.limit, self.offset = limit, offset


def parse_month(month: str | None) -> dt.date | None:
    if month is None or month == "":
        return None
    if not MONTH_RE.match(month):
        raise HTTPException(422, "month must be YYYY-MM")
    y, m = map(int, month.split("-"))
    return dt.date(y, m, 1)


def parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if not bbox:
        return None
    try:
        v = [float(x) for x in bbox.split(",")]
    except ValueError as e:
        raise HTTPException(422, "bbox must be minLon,minLat,maxLon,maxLat") from e
    if len(v) != 4 or v[0] > v[2] or v[1] > v[3]:
        raise HTTPException(422, "bbox must be minLon,minLat,maxLon,maxLat")
    return v[0], v[1], v[2], v[3]


def csv_list(v: str | None, upper: bool = True) -> list[str] | None:
    if not v:
        return None
    out = [x.strip() for x in v.split(",") if x.strip()]
    return [x.upper() for x in out] if upper else out


def evidence_url(uri: str | None) -> str | None:
    """Map an evidence_item.uri (relative to data_dir, absolute under data_dir, or file://) to an API URL."""
    if not uri:
        return None
    if uri.startswith(("http://", "https://")):
        return uri
    p = Path(uri[7:] if uri.startswith("file://") else uri)
    base = settings().data_dir.resolve()
    try:
        rel = (p if p.is_absolute() else base / p).resolve().relative_to(base / "evidence")
    except ValueError:
        return None
    return f"/evidence/{rel.as_posix()}"


def alert_scope(user: Principal, alias: str = "al", asset_alias: str = "a") -> tuple[str, dict]:
    return user.scope_clause(f"coalesce({alias}.district_code, {asset_alias}.district_code)",
                             f"{asset_alias}.district_name", f"coalesce({alias}.mandal_code, {asset_alias}.mandal_code)",
                             f"{asset_alias}.mandal_name")


def asset_scope(user: Principal, alias: str = "a") -> tuple[str, dict]:
    return user.scope_clause(f"{alias}.district_code", f"{alias}.district_name", f"{alias}.mandal_code",
                             f"{alias}.mandal_name")


def get_visible_alert(code: str, user: Principal, conn=None) -> dict:
    """Return the alert row (with asset) or 404 — also 404 when outside the user's jurisdiction (no leakage)."""
    sc, sp = alert_scope(user)
    r = row(f"""SELECT al.*, a.asset_code, a.primary_name, a.district_name, a.mandal_name
                FROM alert al JOIN asset a ON a.asset_id = al.asset_id
                WHERE al.alert_code = :code AND {sc}""", {"code": code, **sp}, conn)
    if not r:
        raise HTTPException(404, "alert not found")
    return r


def get_visible_asset(code: str, user: Principal) -> dict:
    sc, sp = asset_scope(user)
    r = row(f"SELECT a.* FROM asset a WHERE a.asset_code = :code AND {sc}", {"code": code, **sp})
    if not r:
        raise HTTPException(404, "asset not found")
    return r


def month_range(start: dt.date, end: dt.date) -> list[dt.date]:
    out, cur = [], dt.date(start.year, start.month, 1)
    while cur <= end:
        out.append(cur)
        cur = dt.date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    return out


def has_table(name: str) -> bool:
    """True if the relation exists (optional tables from other components' migrations)."""
    from llw.api.dbutil import scalar
    return bool(scalar("SELECT to_regclass(:n) IS NOT NULL", {"n": name}))


def month_usable_sql(asset_expr: str = "a.asset_id", month: str = ":m", nxt: str = ":n", vf: str = ":vf") -> tuple[str, str, str]:
    """SQL predicates (usable, any_obs, status) for an asset-month.

    Prefer the change engine's ``asset_month_status`` (CONTRACTS §8, FR-C9); fall back to inferring from
    ``observation`` where no row exists (or the table is absent)."""
    inf_usable = (f"EXISTS (SELECT 1 FROM observation o WHERE o.asset_id = {asset_expr} AND o.obs_date >= {month} "
                  f"AND o.obs_date < {nxt} AND o.valid_fraction >= {vf})")
    inf_any = (f"EXISTS (SELECT 1 FROM observation o WHERE o.asset_id = {asset_expr} AND o.obs_date >= {month} "
               f"AND o.obs_date < {nxt})")
    if not has_table("asset_month_status"):
        status = f"CASE WHEN {inf_usable} THEN 'OBSERVED' WHEN {inf_any} THEN 'PARTIAL' ELSE 'NO_OBSERVATION' END"
        return inf_usable, inf_any, status
    ams = f"(SELECT s.status FROM asset_month_status s WHERE s.asset_id = {asset_expr} AND s.month = {month} LIMIT 1)"
    usable = f"coalesce({ams} = 'OBSERVED', {inf_usable})"
    anyobs = f"coalesce({ams} <> 'NO_OBSERVATION', {inf_any})"
    status = (f"coalesce({ams}, CASE WHEN {inf_usable} THEN 'OBSERVED' WHEN {inf_any} THEN 'PARTIAL' "
              f"ELSE 'NO_OBSERVATION' END)")
    return usable, anyobs, status
