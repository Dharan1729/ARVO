"""Inputs for the change engine: assets → zone rasters on the cell grid, and compact per-cell stacks.

Memory model
------------
A pilot cell is ~1000×1000 px with ~500 S2 dates (2019–2026). Holding all 11 bands of all dates would be
~11 GB, so nothing of that sort is ever loaded. Instead:

* Only pixels inside some asset's area of interest (governing ∪ buffer ∪ 0–100 m outer ring) are kept —
  the **packed AOI** (typically 10–20 % of a cell). Every per-date array is a vector over those pixels.
* Each ARD date is read once (7 of 11 bands), reduced to int8 indices / uint8 state+flags, and written as
  one row of on-disk ``.npy`` memmaps under ``data/baselines/_cache/{cell}/`` (T×N, ~1 byte/px/date/array).
  Later steps open them with ``mmap_mode='r'`` and touch only the months they need.
* The cache is keyed by (AOI hash, land-state config hash). New ARD dates are appended incrementally
  (existing rows are copied, only missing dates are read).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
import shapely
from affine import Affine
from pyproj import Transformer
from rasterio.features import rasterize
from scipy import ndimage

from llw.change import landstate as LS
from llw.change.config import ChangeConfig
from llw.config import settings
from llw.grid import Cell

log = logging.getLogger("llw.change.io")

# zone codes stored per packed pixel (relative to the pixel's owning asset); 0 = not in any AOI
Z_GOV, Z_BAND, Z_BUF, Z_OUTER = 1, 2, 3, 4
ZONE_NAME = {Z_GOV: "INSIDE_GOVERNING", Z_BAND: "BOUNDARY_UNCERTAIN", Z_BUF: "INSIDE_BUFFER",
             Z_OUTER: "ADJACENT_OUTER", 0: "OUTSIDE"}
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.tif$")
S2_DEFAULT_ORDER = ["B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12", "SCL"]


# ============================================================ assets
@dataclass
class AssetInfo:
    asset_id: str
    asset_code: str
    cell_id: str
    governing: shapely.Geometry            # cell CRS
    buffer: shapely.Geometry | None        # cell CRS, full buffer polygon (incl. governing) or None
    governing_boundary_id: int | None = None
    governing_btype: str | None = None
    buffer_btype: str | None = None
    priority: int = 3
    reference_status: dict | None = None
    monitoring_state: str = "MONITORED"
    district_code: str | None = None
    mandal_code: str | None = None
    kind: str | None = None
    name: str | None = None
    positional_accuracy_m: float | None = None


def reproject(g, src_crs: str, dst_crs: str):
    tf = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
    return shapely.transform(g, lambda x, y: tf.transform(x, y), interleaved=False)


def _to_cell_crs(g, cell: Cell, src_crs: str = "EPSG:4326"):
    return reproject(g, src_crs, cell.crs)


def to_wgs84(g, cell: Cell):
    return reproject(g, cell.crs, "EPSG:4326")


def load_assets_db(cell: Cell, states: list[str]) -> list[AssetInfo]:
    """Assets of a cell from the registry tables (governing + current buffer boundary)."""
    from sqlalchemy import text

    from llw.db import engine
    q = text("""
        SELECT a.asset_id::text, a.asset_code, a.cell_id, a.governing_boundary_id, a.priority, a.reference_status,
               a.monitoring_state, a.district_code, a.mandal_code, a.kind::text, a.primary_name,
               g.btype::text AS gov_btype, g.positional_accuracy_m, ST_AsBinary(g.geom) AS gov,
               b.btype::text AS buf_btype, ST_AsBinary(b.geom) AS buf
        FROM asset a
        JOIN asset_boundary g ON g.boundary_id = a.governing_boundary_id AND g.valid_to IS NULL
        LEFT JOIN LATERAL (
            SELECT btype, geom FROM asset_boundary bb
            WHERE bb.asset_id = a.asset_id AND bb.btype IN ('BUFFER_NOTIFIED','BUFFER_DERIVED') AND bb.valid_to IS NULL
            ORDER BY (bb.btype = 'BUFFER_NOTIFIED') DESC, bb.boundary_id DESC LIMIT 1) b ON true
        WHERE a.cell_id = :c AND a.monitoring_state = ANY(:st) AND a.valid_to IS NULL
        ORDER BY a.asset_code""")
    with engine().connect() as c:
        rows = c.execute(q, {"c": cell.cell_id, "st": list(states)}).all()
    out = []
    for r in rows:
        gov = _to_cell_crs(shapely.from_wkb(bytes(r.gov)), cell)
        buf = _to_cell_crs(shapely.from_wkb(bytes(r.buf)), cell) if r.buf is not None else None
        out.append(AssetInfo(
            asset_id=r.asset_id, asset_code=r.asset_code, cell_id=r.cell_id, governing=gov, buffer=buf,
            governing_boundary_id=r.governing_boundary_id, governing_btype=r.gov_btype, buffer_btype=r.buf_btype,
            priority=int(r.priority or 3), reference_status=r.reference_status, monitoring_state=r.monitoring_state,
            district_code=r.district_code, mandal_code=r.mandal_code, kind=r.kind, name=r.primary_name,
            positional_accuracy_m=float(r.positional_accuracy_m) if r.positional_accuracy_m is not None else None))
    return out


def load_assets_gpkg(cell: Cell, path: Path | None = None, states: list[str] | None = None) -> list[AssetInfo]:
    """Fallback reader of the registry export (layer 'assets' = governing geometry, 'boundaries')."""
    import geopandas as gpd
    path = path or settings().data_dir / "registry" / "assets_pilot.gpkg"
    a = gpd.read_file(path, layer="assets")
    if "cell_id" in a.columns:
        a = a[a["cell_id"] == cell.cell_id]
    if states and "monitoring_state" in a.columns:
        a = a[a["monitoring_state"].isin(states)]
    a = a.to_crs(cell.crs)
    bufs: dict[str, tuple] = {}
    try:
        b = gpd.read_file(path, layer="boundaries").to_crs(cell.crs)
        key = "asset_code" if "asset_code" in b.columns else None
        if key and "btype" in b.columns:
            b = b[b["btype"].isin(["BUFFER_NOTIFIED", "BUFFER_DERIVED"])]
            for _, r in b.sort_values("btype", ascending=False).iterrows():
                bufs.setdefault(r[key], (r.geometry, r["btype"]))
    except Exception as e:  # noqa: BLE001
        log.warning("no usable 'boundaries' layer in %s (%s); buffers derived from config", path, e)
    out = []
    for _, r in a.iterrows():
        code = r["asset_code"]
        bg, bt = bufs.get(code, (None, None))
        out.append(AssetInfo(
            asset_id=str(r.get("asset_id", code)), asset_code=code, cell_id=cell.cell_id, governing=r.geometry,
            buffer=bg, buffer_btype=bt,
            governing_boundary_id=int(r["governing_boundary_id"]) if "governing_boundary_id" in r and r["governing_boundary_id"] == r["governing_boundary_id"] else None,
            priority=int(r.get("priority", 3) or 3), monitoring_state=str(r.get("monitoring_state", "MONITORED")),
            district_code=r.get("district_code"), mandal_code=r.get("mandal_code"), name=r.get("primary_name")))
    return out


def load_assets(cell: Cell, cfg: ChangeConfig, include_draft: bool = False) -> list[AssetInfo]:
    states = list(cfg["geometry"]["monitoring_states"]) + (["DRAFT"] if include_draft else [])
    try:
        assets = load_assets_db(cell, states)
        if assets:
            return assets
        log.warning("%s: no assets with monitoring_state in %s in DB", cell.cell_id, states)
    except Exception as e:  # noqa: BLE001
        log.warning("%s: DB asset read failed (%s); trying registry gpkg", cell.cell_id, e)
    p = settings().data_dir / "registry" / "assets_pilot.gpkg"
    return load_assets_gpkg(cell, p, states) if p.exists() else []


# ============================================================ zone rasters
@dataclass
class AssetRaster:
    info: AssetInfo
    index: int
    window: tuple[int, int, int, int]       # row0, row1, col0, col1 (cell pixel coords, end exclusive)
    gov_pos: np.ndarray                     # packed positions of governing pixels (ownership-agnostic)
    aoi_pos: np.ndarray                     # packed positions of the asset's whole AOI
    owned_pos: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int32))
    band_px: int = 1
    gov_area_m2: float = 0.0
    buffer_derived_by_engine: bool = False
    coverage: float = 1.0                   # share of the governing area inside the cell raster grid
    aoi_coverage: float = 1.0               # share of governing ∪ buffer ∪ outer ring inside the grid

    @property
    def partial(self) -> bool:
        return self.coverage < 0.999


@dataclass
class CellGeometry:
    """Packed AOI of a cell and per-pixel owner/zone. `pos_of_flat[r*W+c]` → packed index or −1."""
    cell: Cell
    assets: list[AssetRaster]
    flat_idx: np.ndarray        # (N,) int64 flat pixel indices in the cell (sorted)
    pos_of_flat: np.ndarray     # (H*W,) int32
    owner: np.ndarray           # (N,) int32 index into `assets`
    zone: np.ndarray            # (N,) uint8 Z_* relative to owner
    stats: dict

    @property
    def n(self) -> int:
        return int(self.flat_idx.size)

    @property
    def shape(self) -> tuple[int, int]:
        return self.cell.height, self.cell.width

    def aoi_hash(self) -> str:
        return hashlib.sha256(self.flat_idx.astype(np.int64).tobytes()).hexdigest()[:16]

    def to_2d(self, v: np.ndarray, fill=0) -> np.ndarray:
        out = np.full(self.cell.height * self.cell.width, fill, dtype=v.dtype)
        out[self.flat_idx] = v
        return out.reshape(self.shape)

    def from_2d(self, a: np.ndarray) -> np.ndarray:
        return a.reshape(-1)[self.flat_idx]

    def by_code(self, code: str) -> AssetRaster:
        for a in self.assets:
            if a.info.asset_code == code:
                return a
        raise KeyError(code)


def _window_for(geom, cell: Cell, pad_px: int) -> tuple[int, int, int, int] | None:
    minx, miny, maxx, maxy = geom.bounds
    inv = ~cell.transform
    c0, r0 = inv @ (minx, maxy)
    c1, r1 = inv @ (maxx, miny)
    r0, c0 = max(0, int(math.floor(r0)) - pad_px), max(0, int(math.floor(c0)) - pad_px)
    r1, c1 = min(cell.height, int(math.ceil(r1)) + pad_px), min(cell.width, int(math.ceil(c1)) + pad_px)
    if r1 <= r0 or c1 <= c0:
        return None
    return r0, r1, c0, c1


def _rast(geom, shape, tf, all_touched=False) -> np.ndarray:
    if geom is None or geom.is_empty:
        return np.zeros(shape, bool)
    return rasterize([(geom, 1)], out_shape=shape, transform=tf, fill=0, dtype="uint8",
                     all_touched=all_touched).astype(bool)


def build_geometry(cell: Cell, assets: list[AssetInfo], cfg: ChangeConfig) -> CellGeometry:
    """Rasterise governing / uncertainty band / buffer ring / outer ring for every asset onto the cell grid
    and resolve pixel ownership (best zone rank wins; ties → the smaller asset)."""
    g = cfg["geometry"]
    H, W = cell.height, cell.width
    res = abs(cell.transform.a)
    best = np.full((H, W), 255, np.uint8)
    owner2d = np.full((H, W), -1, np.int32)
    stats = {"assets": len(assets), "all_touched_fallback": 0, "no_pixels": 0, "engine_buffer": 0,
             "outside_cell": 0, "partially_covered": 0, "partially_covered_assets": {}}
    cell_box = shapely.box(*cell.bounds)
    per: list[tuple] = []
    for i, a in enumerate(assets):
        gov = shapely.make_valid(a.governing) if not a.governing.is_valid else a.governing
        derived = False
        buf = a.buffer
        if buf is None or buf.is_empty:
            buf = gov.buffer(g["default_buffer_m"])
            derived = True
            stats["engine_buffer"] += 1
        buf = shapely.union(buf, gov)
        outer = buf.buffer(g["outer_ring_m"])
        # the registry may assign an asset to a cell its geometry extends beyond: clip to the grid, record coverage
        cov = float(shapely.intersection(gov, cell_box).area / gov.area) if gov.area > 0 else 0.0
        aoi_cov = float(shapely.intersection(outer, cell_box).area / outer.area) if outer.area > 0 else 0.0
        band_px = int(g["boundary_uncertainty_px"])
        if g.get("use_positional_accuracy") and a.positional_accuracy_m:
            band_px = max(band_px, int(math.ceil(float(a.positional_accuracy_m) / res)))
        win = _window_for(outer, cell, band_px + 2)
        if win is None:
            stats["outside_cell"] += 1
            per.append((a, None, None, None, band_px, derived, gov.area, cov, aoi_cov))
            continue
        r0, r1, c0, c1 = win
        tf = cell.transform @ Affine.translation(c0, r0)
        shp = (r1 - r0, c1 - c0)
        gm = _rast(gov, shp, tf)
        if not gm.any():
            gm = _rast(gov, shp, tf, all_touched=True)
            stats["all_touched_fallback"] += 1
        bm = _rast(buf, shp, tf) | gm
        om = _rast(outer, shp, tf) | bm
        st = np.ones((3, 3), bool)
        dil = ndimage.binary_dilation(gm, st, iterations=band_px) if band_px > 0 else gm
        ero = ndimage.binary_erosion(gm, st, iterations=band_px, border_value=1) if band_px > 0 else gm
        band = dil & ~ero
        rank = np.zeros(shp, np.uint8)
        rank[om] = Z_OUTER
        rank[bm] = Z_BUF
        rank[gm] = Z_GOV
        rank[band] = Z_BAND
        per.append((a, win, rank, gm, band_px, derived, gov.area, cov, aoi_cov))
    # ownership: process large → small so that on equal rank the smaller (more specific) asset wins
    order = sorted(range(len(per)), key=lambda k: -per[k][6])
    for k in order:
        a, win, rank, gm, *_ = per[k]
        if win is None:
            continue
        r0, r1, c0, c1 = win
        sub_b, sub_o = best[r0:r1, c0:c1], owner2d[r0:r1, c0:c1]
        upd = (rank > 0) & (rank <= sub_b)
        sub_b[upd] = rank[upd]
        sub_o[upd] = k
    aoi = owner2d >= 0
    flat_idx = np.flatnonzero(aoi.reshape(-1)).astype(np.int64)
    pos = np.full(H * W, -1, np.int32)
    pos[flat_idx] = np.arange(flat_idx.size, dtype=np.int32)
    rasters = []
    for k, (a, win, rank, gm, band_px, derived, garea, cov, aoi_cov) in enumerate(per):
        if cov < 0.999:
            stats["partially_covered"] += 1
            stats["partially_covered_assets"][a.asset_code] = round(cov, 4)
        if win is None:
            rasters.append(AssetRaster(a, k, (0, 0, 0, 0), np.zeros(0, np.int32), np.zeros(0, np.int32),
                                       band_px=band_px, gov_area_m2=garea, buffer_derived_by_engine=derived,
                                       coverage=cov, aoi_coverage=aoi_cov))
            stats["no_pixels"] += 1
            continue
        r0, r1, c0, c1 = win
        rr, cc = np.nonzero(gm)
        gov_pos = pos[(rr + r0) * W + (cc + c0)]
        rr, cc = np.nonzero(rank > 0)
        aoi_pos = pos[(rr + r0) * W + (cc + c0)]
        rasters.append(AssetRaster(a, k, win, np.sort(gov_pos[gov_pos >= 0]).astype(np.int32),
                                   np.sort(aoi_pos[aoi_pos >= 0]).astype(np.int32), band_px=band_px,
                                   gov_area_m2=garea, buffer_derived_by_engine=derived, coverage=cov,
                                   aoi_coverage=aoi_cov))
    owner = owner2d.reshape(-1)[flat_idx]
    zone = best.reshape(-1)[flat_idx]
    for r in rasters:
        r.owned_pos = np.flatnonzero(owner == r.index).astype(np.int32)
    stats["aoi_px"] = int(flat_idx.size)
    stats["aoi_share"] = round(flat_idx.size / float(H * W), 4)
    return CellGeometry(cell, rasters, flat_idx, pos, owner.astype(np.int32), zone.astype(np.uint8), stats)


# ============================================================ ARD discovery
def list_dates(folder: Path) -> list[tuple[date, Path]]:
    if not folder.exists():
        return []
    out = []
    for p in sorted(folder.iterdir()):
        m = _DATE_RE.match(p.name)
        if m:
            out.append((date.fromisoformat(m.group(1)), p))
    return out


def ard_dir(cell_id: str, sensor: str, data_dir: Path | None = None) -> Path:
    return (data_dir or settings().data_dir) / "ard" / cell_id / sensor


def product_paths(cell_id: str, d: date, data_dir: Path | None = None) -> tuple[Path, Path]:
    base = (data_dir or settings().data_dir) / "products" / cell_id / "s2"
    return base / f"{d.isoformat()}_landstate.tif", base / f"{d.isoformat()}_prob.tif"


def _band_indexes(src, names) -> list[int]:
    desc = [d.upper() if d else None for d in (src.descriptions or [])]
    out = []
    for n in names:
        if n in desc:
            out.append(desc.index(n) + 1)
        else:
            out.append(S2_DEFAULT_ORDER.index(n) + 1)
    return out


def _check_grid(src, cell: Cell, path: Path):
    if src.width != cell.width or src.height != cell.height or not src.transform.almost_equals(cell.transform):
        raise ValueError(f"{path} is not on the {cell.cell_id} grid ({src.width}x{src.height} {src.transform})")


def read_s2_packed(path: Path, cell: Cell, flat_idx: np.ndarray) -> dict[str, np.ndarray]:
    with rasterio.open(path) as src:
        _check_grid(src, cell, path)
        idx = _band_indexes(src, LS.S2_NEEDED)
        a = src.read(idx)
    a = a.reshape(len(idx), -1)[:, flat_idx]
    return {n: a[i] for i, n in enumerate(LS.S2_NEEDED)}


def read_s1_packed(path: Path, cell: Cell, flat_idx: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    with rasterio.open(path) as src:
        _check_grid(src, cell, path)
        a = src.read([1, 2]).astype(np.float32)
        if src.nodata is not None and not np.isnan(src.nodata):
            a[a == src.nodata] = np.nan
    a = a.reshape(2, -1)[:, flat_idx]
    return a[0], a[1]


def read_ml_packed(cell_id: str, d: date, cell: Cell, flat_idx: np.ndarray, data_dir: Path | None
                   ) -> tuple[np.ndarray, np.ndarray | None] | None:
    lp, pp = product_paths(cell_id, d, data_dir)
    if not lp.exists():
        return None
    with rasterio.open(lp) as src:
        _check_grid(src, cell, lp)
        ls = src.read(1).reshape(-1)[flat_idx]
    prob = None
    if pp.exists():
        with rasterio.open(pp) as src:
            prob = src.read().reshape(src.count, -1)[:, flat_idx]
    return ls, prob


# ============================================================ cache
S2_ARRAYS = {"mndwi": np.int8, "ndvi": np.int8, "ndbi": np.int8, "bsi": np.int8, "flags": np.uint8,
             "state_index_raw": np.uint8, "conf_index": np.uint8, "state_ml_raw": np.uint8, "conf_ml_raw": np.uint8}
S1_ARRAYS = {"vv": np.int16, "vh": np.int16, "code": np.uint8}
I16_NAN = np.iinfo(np.int16).min


class CellCache:
    """On-disk compact stacks for one cell (see module docstring)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.meta: dict = json.loads((self.root / "meta.json").read_text()) if (self.root / "meta.json").exists() else {}

    @property
    def s2_dates(self) -> list[date]:
        return [date.fromisoformat(d) for d in self.meta.get("s2_dates", [])]

    @property
    def s1_dates(self) -> list[date]:
        return [date.fromisoformat(d) for d in self.meta.get("s1_dates", [])]

    def arr(self, name: str, writable: bool = False) -> np.ndarray:
        p = self.root / f"{name}.npy"
        return np.load(p, mmap_mode="r+" if writable else "r")

    def has(self, name: str) -> bool:
        return (self.root / f"{name}.npy").exists()

    def state(self, mode: str) -> np.ndarray:
        return self.arr(f"s2_state_{mode}")

    def conf(self, mode: str) -> np.ndarray:
        return self.arr(f"s2_conf_{mode}")

    def write_array(self, name: str, a: np.ndarray):
        tmp = self.root / f"{name}.npy.tmp"
        np.save(tmp, a)
        os.replace(tmp, self.root / f"{name}.npy")

    def save_meta(self):
        tmp = self.root / "meta.json.tmp"
        tmp.write_text(json.dumps(self.meta, indent=1))
        os.replace(tmp, self.root / "meta.json")


def cache_dir(cell_id: str, data_dir: Path | None = None) -> Path:
    return (data_dir or settings().data_dir) / "baselines" / "_cache" / cell_id


def _ls_hash(cfg: ChangeConfig) -> str:
    return hashlib.sha256(json.dumps({"ls": cfg["landstate"], "scale": cfg["cache"]["index_scale"]},
                                     sort_keys=True).encode()).hexdigest()[:12]


def _q(x: np.ndarray, scale: float) -> np.ndarray:
    return np.clip(np.round(x * scale), -127, 127).astype(np.int8)


def build_cache(geo: CellGeometry, cfg: ChangeConfig, data_dir: Path | None = None,
                with_ml: bool = True) -> tuple[CellCache, dict]:
    """Create/extend the compact stacks for a cell. Returns (cache, stats)."""
    cell = geo.cell
    data_dir = data_dir or settings().data_dir
    root = cache_dir(cell.cell_id, data_dir)
    root.mkdir(parents=True, exist_ok=True)
    old = CellCache(root)
    key = {"aoi": geo.aoi_hash(), "ls": _ls_hash(cfg)}
    reuse = old.meta.get("key") == key
    if old.meta and not reuse:
        log.info("%s: cache key changed (%s -> %s) – full rebuild", cell.cell_id, old.meta.get("key"), key)
    ls = cfg["landstate"]
    scale = float(cfg["cache"]["index_scale"])
    s2 = list_dates(ard_dir(cell.cell_id, "s2", data_dir))
    s1 = list_dates(ard_dir(cell.cell_id, "s1", data_dir))
    N = geo.n
    stats = {"s2_dates": len(s2), "s1_dates": len(s1), "s2_read": 0, "s1_read": 0, "ml_dates": 0,
             "ml_missing": 0, "s1_otsu_fitted": 0, "s1_otsu_default": 0, "read_errors": []}
    old_s2 = {d: i for i, d in enumerate(old.s2_dates)} if reuse else {}
    old_s1 = {d: i for i, d in enumerate(old.s1_dates)} if reuse else {}
    old_ml = set(old.meta.get("ml_dates", [])) if reuse else set()

    # ---------------- S2
    T = len(s2)
    new = {k: np.lib.format.open_memmap(root / f"s2_{k}.npy.tmp", mode="w+", dtype=dt, shape=(T, N))
           for k, dt in S2_ARRAYS.items()}
    olda = {k: old.arr(f"s2_{k}") for k in S2_ARRAYS if reuse and old.has(f"s2_{k}")}
    ml_dates: list[str] = []
    todo = []
    for t, (d, p) in enumerate(s2):
        ds = d.isoformat()
        if d in old_s2 and len(olda) == len(S2_ARRAYS) and (not with_ml or ds in old_ml
                                                            or not product_paths(cell.cell_id, d, data_dir)[0].exists()):
            for k in S2_ARRAYS:
                new[k][t] = olda[k][old_s2[d]]
            if ds in old_ml:
                ml_dates.append(ds)
        else:
            todo.append((t, d, p))

    def work(item):
        t, d, p = item
        try:
            b = read_s2_packed(p, cell, geo.flat_idx)
        except Exception as e:  # noqa: BLE001
            return t, d, None, None, str(e)
        f = LS.s2_features(b)
        st, cf = LS.index_state_raw(f, ls)
        ml = read_ml_packed(cell.cell_id, d, cell, geo.flat_idx, data_dir) if with_ml else None
        return t, d, (f, st, cf), ml, None

    with ThreadPoolExecutor(max_workers=int(cfg["cache"]["read_threads"])) as ex:
        for t, d, res, ml, err in ex.map(work, todo):
            if err:
                stats["read_errors"].append(f"{d}: {err}")
                continue   # row stays zero = invalid everywhere
            f, st, cf = res
            new["mndwi"][t] = _q(f["MNDWI"], scale)
            new["ndvi"][t] = _q(f["NDVI"], scale)
            new["ndbi"][t] = _q(f["NDBI"], scale)
            new["bsi"][t] = _q(f["BSI"], scale)
            new["flags"][t] = LS.pack_flags(f, ls)
            new["state_index_raw"][t] = st
            new["conf_index"][t] = cf
            if ml is not None:
                mst, mcf = LS.ml_state(ml[0], ml[1], ls)
                new["state_ml_raw"][t] = mst
                new["conf_ml_raw"][t] = mcf
                ml_dates.append(d.isoformat())
            stats["s2_read"] += 1
    for k, a in new.items():
        a.flush()
        del a
    new.clear()
    olda.clear()
    for k in S2_ARRAYS:
        os.replace(root / f"s2_{k}.npy.tmp", root / f"s2_{k}.npy")

    # ---------------- S1
    T1 = len(s1)
    n1 = {k: np.lib.format.open_memmap(root / f"s1_{k}.npy.tmp", mode="w+", dtype=dt, shape=(T1, N))
          for k, dt in S1_ARRAYS.items()}
    old1 = {k: old.arr(f"s1_{k}") for k in S1_ARRAYS if reuse and old.has(f"s1_{k}")}
    todo1 = []
    for t, (d, p) in enumerate(s1):
        if d in old_s1 and len(old1) == len(S1_ARRAYS):
            for k in S1_ARRAYS:
                n1[k][t] = old1[k][old_s1[d]]
        else:
            todo1.append((t, d, p))

    def work1(item):
        t, d, p = item
        try:
            return t, d, read_s1_packed(p, cell, geo.flat_idx), None
        except Exception as e:  # noqa: BLE001
            return t, d, None, str(e)

    with ThreadPoolExecutor(max_workers=int(cfg["cache"]["read_threads"])) as ex:
        for t, d, res, err in ex.map(work1, todo1):
            if err:
                stats["read_errors"].append(f"s1 {d}: {err}")
                n1["vv"][t] = I16_NAN
                n1["vh"][t] = I16_NAN
                continue
            vv, vh = res
            thr = np.full(N, ls["s1_vv_default_db"], np.float32)
            for ar in geo.assets:
                if ar.aoi_pos.size == 0:
                    continue
                th, fitted = LS.s1_asset_threshold(vv[ar.aoi_pos], ls)
                stats["s1_otsu_fitted" if fitted else "s1_otsu_default"] += 1
                thr[ar.owned_pos] = th
            n1["code"][t] = LS.s1_water(vv, thr)
            n1["vv"][t] = np.where(np.isfinite(vv), np.clip(np.round(vv * 100), -32000, 32000), I16_NAN)
            n1["vh"][t] = np.where(np.isfinite(vh), np.clip(np.round(vh * 100), -32000, 32000), I16_NAN)
            stats["s1_read"] += 1
    for k, a in n1.items():
        a.flush()
        del a
    n1.clear()
    old1.clear()
    for k in S1_ARRAYS:
        os.replace(root / f"s1_{k}.npy.tmp", root / f"s1_{k}.npy")

    np.save(root / "aoi_flat.npy", geo.flat_idx)
    stats["ml_dates"] = len(ml_dates)
    stats["ml_missing"] = T - len(ml_dates)
    cache = CellCache(root)
    cache.meta = {"key": key, "cell_id": cell.cell_id, "N": N, "H": cell.height, "W": cell.width,
                  "s2_dates": [d.isoformat() for d, _ in s2], "s1_dates": [d.isoformat() for d, _ in s1],
                  "ml_dates": sorted(ml_dates), "index_scale": scale,
                  "built_at": datetime.now(timezone.utc).isoformat(), "stats": {k: v for k, v in stats.items()
                                                                                 if k != "read_errors"}}
    cache.save_meta()
    return cache, stats


def clear_cache(cell_id: str, data_dir: Path | None = None):
    shutil.rmtree(cache_dir(cell_id, data_dir), ignore_errors=True)


def month_of(d: date) -> date:
    return date(d.year, d.month, 1)


def month_range(a: date, b: date) -> list[date]:
    out, m = [], month_of(a)
    while m <= month_of(b):
        out.append(m)
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    return out


def next_month(m: date) -> date:
    return date(m.year + (m.month == 12), m.month % 12 + 1, 1)
