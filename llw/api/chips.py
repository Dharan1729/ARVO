"""On-the-fly image chips for an asset & observation date, rendered from ARD / model products.

Products:
  * ``rgb``       true colour (B04,B03,B02), 2–98 percentile stretch over valid pixels
  * ``swir``      false colour (B12,B8A,B04) — water dark blue, bare/fill soil bright, vegetation green
  * ``landstate`` model class map coloured from config/classes.yaml

Overlays: governing boundary (solid yellow), buffer (dashed cyan), optional alert polygon (solid magenta).
Chips are cached on disk under ``data/cache/api/chips``; the cache key includes the source file's mtime and
the overlay geometries, so re-processing invalidates automatically.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from pyproj import Transformer

from llw.api.classes import lut
from llw.api.dbutil import row, rows
from llw.api.settings import api_settings
from llw.config import settings

PRODUCTS = ("rgb", "swir", "landstate")
S2_INVALID_SCL = (0, 1, 3, 8, 9, 10)
TARGET_PX = 384
NODATA_RGB = (70, 70, 70)
COLORS = {"governing": (255, 212, 0), "buffer": (0, 229, 255), "alert": (255, 0, 200)}


class ChipError(Exception):
    """Raised when a chip cannot be produced (missing source, outside raster)."""


@dataclass
class ChipContext:
    asset_code: str
    cell_ids: list[str]
    extent: tuple[float, float, float, float]            # lon/lat bbox incl. margin
    overlays: list[tuple[str, dict]]                      # (style, GeoJSON geometry)


@lru_cache(maxsize=32)
def _to_crs(crs: str) -> Transformer:
    return Transformer.from_crs("EPSG:4326", crs, always_xy=True)


def _resolve(uri: str) -> Path:
    p = uri[7:] if uri.startswith("file://") else uri
    path = Path(p)
    return path if path.is_absolute() else settings().data_dir / path


def chip_context(asset_code: str, alert_code: str | None = None, margin_frac: float = 0.35,
                 min_margin_m: float = 150.0) -> ChipContext:
    a = row("""
        SELECT a.asset_id, a.asset_code, a.cell_id,
               ST_AsGeoJSON(g.geom, 7)::json AS gov,
               (SELECT ST_AsGeoJSON(b.geom, 7)::json FROM asset_boundary b
                 WHERE b.asset_id = a.asset_id AND b.btype IN ('BUFFER_NOTIFIED','BUFFER_DERIVED') AND b.valid_to IS NULL
                 ORDER BY b.btype = 'BUFFER_NOTIFIED' DESC LIMIT 1) AS buf
        FROM asset a LEFT JOIN asset_boundary g ON g.boundary_id = a.governing_boundary_id
        WHERE a.asset_code = :c""", {"c": asset_code})
    if not a or not a["gov"]:
        raise ChipError("asset or governing boundary not found")
    overlays: list[tuple[str, dict]] = []
    if a["buf"]:
        overlays.append(("buffer", a["buf"]))
    overlays.append(("governing", a["gov"]))
    if alert_code:
        al = row("SELECT ST_AsGeoJSON(geom, 7)::json AS g FROM alert WHERE alert_code = :c AND asset_id = :a",
                 {"c": alert_code, "a": a["asset_id"]})
        if al:
            overlays.append(("alert", al["g"]))
    ext = row("""
        SELECT ST_XMin(e) x0, ST_YMin(e) y0, ST_XMax(e) x1, ST_YMax(e) y1 FROM (
          SELECT ST_Extent(geom) e FROM asset_boundary
          WHERE asset_id = :a AND valid_to IS NULL AND btype <> 'OBSERVED_MAX_EXTENT') t""", {"a": a["asset_id"]})
    x0, y0, x1, y1 = ext["x0"], ext["y0"], ext["x1"], ext["y1"]
    lat = (y0 + y1) / 2
    m_per_deg_lat = 111_320.0
    m_per_deg_lon = 111_320.0 * math.cos(math.radians(lat))
    w_m, h_m = (x1 - x0) * m_per_deg_lon, (y1 - y0) * m_per_deg_lat
    pad_m = max(min_margin_m, margin_frac * max(w_m, h_m))
    dx, dy = pad_m / m_per_deg_lon, pad_m / m_per_deg_lat
    extent = (x0 - dx, y0 - dy, x1 + dx, y1 + dy)
    cells = [a["cell_id"]] if a["cell_id"] else []
    cells += [r["cell_id"] for r in rows(
        "SELECT cell_id FROM processing_cell WHERE ST_Intersects(geom, ST_MakeEnvelope(:x0,:y0,:x1,:y1,4326)) "
        "ORDER BY ST_Area(ST_Intersection(geom, ST_MakeEnvelope(:x0,:y0,:x1,:y1,4326))) DESC",
        {"x0": x0, "y0": y0, "x1": x1, "y1": y1}) if r["cell_id"] not in cells]
    return ChipContext(asset_code, cells, extent, overlays)


def _source_path(cell_id: str, date: str, product: str) -> Path | None:
    d = settings().data_dir
    if product == "landstate":
        r = row("SELECT uri FROM cell_product WHERE cell_id=:c AND obs_date=:d AND product='landstate' "
                "ORDER BY collection LIMIT 1", {"c": cell_id, "d": date})
        cands = ([_resolve(r["uri"])] if r else []) + [d / "products" / cell_id / "s2" / f"{date}_landstate.tif"]
    else:
        r = row("SELECT ard_uri FROM cell_observation WHERE cell_id=:c AND obs_date=:d AND 'B04' = ANY(bands) LIMIT 1",
                {"c": cell_id, "d": date})
        cands = ([_resolve(r["ard_uri"])] if r else []) + [d / "ard" / cell_id / "s2" / f"{date}.tif"]
    return next((p for p in cands if p.exists()), None)


def _stretch(arr: np.ndarray, valid: np.ndarray) -> np.ndarray:
    out = np.zeros(arr.shape, dtype=np.uint8)
    for i in range(arr.shape[0]):
        band = arr[i].astype(np.float32)
        v = band[valid]
        if v.size == 0:
            continue
        lo, hi = np.percentile(v, [2, 98])
        hi = hi if hi > lo else lo + 1
        out[i] = np.clip((band - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    return out


def _dashed_line(draw: ImageDraw.ImageDraw, pts, fill, width, dash=7, gap=5):
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg == 0:
            continue
        pos = 0.0
        while pos < seg:
            e = min(pos + dash, seg)
            draw.line([(x0 + (x1 - x0) * pos / seg, y0 + (y1 - y0) * pos / seg),
                       (x0 + (x1 - x0) * e / seg, y0 + (y1 - y0) * e / seg)], fill=fill, width=width)
            pos += dash + gap


def _rings(geom: dict):
    t = geom["type"]
    if t == "Polygon":
        yield from geom["coordinates"]
    elif t == "MultiPolygon":
        for poly in geom["coordinates"]:
            yield from poly
    elif t == "GeometryCollection":
        for g in geom["geometries"]:
            yield from _rings(g)


def render_chip(asset_code: str, date: str, product: str, alert_code: str | None = None) -> bytes:
    if product not in PRODUCTS:
        raise ChipError(f"product must be one of {PRODUCTS}")
    import rasterio
    from rasterio.windows import from_bounds

    ctx = chip_context(asset_code, alert_code)
    src_path = next((p for p in (_source_path(c, date, product) for c in ctx.cell_ids) if p), None)
    if src_path is None:
        raise ChipError(f"no {product} raster for {asset_code} on {date}")

    # key on the RESOLVED alert only: an unknown / foreign ?alert= value renders (and caches) the same chip as no
    # alert, so arbitrary query strings cannot fill the disk (security review 11)
    resolved_alert = alert_code if any(style == "alert" for style, _ in ctx.overlays) else None
    key = hashlib.sha1(json.dumps([asset_code, date, product, resolved_alert, str(src_path), src_path.stat().st_mtime,
                                   ctx.overlays, ctx.extent], default=str).encode()).hexdigest()[:16]
    cache = api_settings().cache_dir / "chips" / asset_code / f"{date}_{product}_{key}.png"
    if cache.exists():
        return cache.read_bytes()

    with rasterio.open(src_path) as src:
        tf = _to_crs(src.crs.to_string())
        xs, ys = tf.transform([ctx.extent[0], ctx.extent[2], ctx.extent[0], ctx.extent[2]],
                              [ctx.extent[1], ctx.extent[1], ctx.extent[3], ctx.extent[3]])
        left, right, bottom, top = min(xs), max(xs), min(ys), max(ys)
        win = from_bounds(left, bottom, right, top, src.transform).round_offsets().round_lengths()
        if win.width < 2 or win.height < 2:
            raise ChipError("asset too small for raster")
        win_tf = src.window_transform(win)
        if product == "landstate":
            cls = src.read(1, window=win, boundless=True, fill_value=0)
            rgb = np.zeros((*cls.shape, 3), dtype=np.uint8)
            rgb[:] = NODATA_RGB
            for cid, colour in lut().items():
                rgb[cls == cid] = colour
        else:
            names = [d or "" for d in src.descriptions]
            want = ("B04", "B03", "B02") if product == "rgb" else ("B12", "B8A", "B04")
            fallback = (3, 2, 1) if product == "rgb" else (10, 8, 3)
            idx = [names.index(b) + 1 if b in names else fb for b, fb in zip(want, fallback)]
            data = src.read(idx, window=win, boundless=True, fill_value=0)
            valid = np.all(data > 0, axis=0)
            if "SCL" in names:
                scl = src.read(names.index("SCL") + 1, window=win, boundless=True, fill_value=0)
                valid &= ~np.isin(scl, S2_INVALID_SCL)
            rgb = np.moveaxis(_stretch(data, valid), 0, -1)
            rgb[~valid] = NODATA_RGB

    h, w = rgb.shape[:2]
    scale = max(1, int(round(TARGET_PX / max(h, w))))
    img = Image.fromarray(rgb, "RGB").resize((w * scale, h * scale), Image.NEAREST)
    draw = ImageDraw.Draw(img)
    inv = ~win_tf
    for style, geom in ctx.overlays:
        for ring in _rings(geom):
            xs, ys = (np.asarray(v) for v in tf.transform([p[0] for p in ring], [p[1] for p in ring]))
            cols = (inv.a * xs + inv.b * ys + inv.c) * scale
            rws = (inv.d * xs + inv.e * ys + inv.f) * scale
            pts = list(zip(cols.tolist(), rws.tolist()))
            if style == "buffer":
                _dashed_line(draw, pts, COLORS[style], 2)
            else:
                draw.line(pts, fill=COLORS[style], width=3 if style == "alert" else 2)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    out = buf.getvalue()
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_bytes(out)
    tmp.replace(cache)
    return out


def available_dates(asset_code: str) -> list[dict]:
    """S2 observation dates for the asset's cell(s) with per-asset quality where the change engine computed it."""
    ctx = chip_context(asset_code)
    if not ctx.cell_ids:
        return []
    return rows("""
        SELECT co.obs_date::text AS date, co.cell_id, co.collection, co.valid_fraction AS cell_valid_fraction,
               o.valid_fraction AS asset_valid_fraction,
               EXISTS (SELECT 1 FROM cell_product p WHERE p.cell_id = co.cell_id AND p.obs_date = co.obs_date
                       AND p.product = 'landstate') AS has_landstate
        FROM cell_observation co
        LEFT JOIN asset a ON a.asset_code = :code
        LEFT JOIN observation o ON o.asset_id = a.asset_id AND o.obs_date = co.obs_date AND o.collection = co.collection
        WHERE co.cell_id = ANY(:cells) AND 'B04' = ANY(co.bands)
        ORDER BY co.obs_date""", {"code": asset_code, "cells": ctx.cell_ids})
