"""Shared helpers for the imagery component: GDAL environment, retries, paths, hashing, DB cell bootstrap."""
from __future__ import annotations

import functools
import hashlib
import logging
import os
import random
import time
from pathlib import Path
from typing import Callable, TypeVar

from llw.config import settings
from llw.grid import Cell, load_pilot_cells

log = logging.getLogger("llw.imagery")

# GDAL configuration for public-bucket COG reads. Set as process env vars *before* any dataset
# is opened so every thread sees them (rasterio.Env is thread-local; env vars are global).
GDAL_ENV: dict[str, str] = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",   # never list S3 "directories"
    "AWS_NO_SIGN_REQUEST": "YES",                   # Earth Search buckets are public
    "GDAL_HTTP_MAX_RETRY": "5",
    "GDAL_HTTP_RETRY_DELAY": "2",
    "GDAL_HTTP_TIMEOUT": "60",
    "GDAL_HTTP_CONNECTTIMEOUT": "20",
    "GDAL_HTTP_MULTIRANGE": "YES",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "GDAL_HTTP_VERSION": "2",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.TIF,.tiff",
    "CPL_VSIL_CURL_CACHE_SIZE": str(256 * 1024 * 1024),   # shared in-process VSI block cache
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": str(32 * 1024 * 1024),               # per-file cache
    "GDAL_CACHEMAX": "1024",                               # MB raster block cache
    "GDAL_NUM_THREADS": "1",                               # we parallelise at task level
}


def configure_gdal() -> None:
    """Install GDAL_ENV into the process environment (idempotent; explicit user env wins)."""
    for k, v in GDAL_ENV.items():
        os.environ.setdefault(k, v)


configure_gdal()

T = TypeVar("T")


def retry(tries: int = 5, base: float = 2.0, max_sleep: float = 60.0,
          exceptions: tuple[type[BaseException], ...] = (Exception,)) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Retry decorator with exponential backoff + jitter (network politeness)."""
    def deco(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapper(*a, **kw) -> T:
            for i in range(tries):
                try:
                    return fn(*a, **kw)
                except exceptions as e:  # noqa: PERF203
                    if i == tries - 1:
                        raise
                    sl = min(max_sleep, base ** i + random.random())
                    log.warning("%s failed (%s: %s); retry %d/%d in %.1fs", fn.__name__, type(e).__name__,
                                str(e)[:200], i + 1, tries - 1, sl)
                    time.sleep(sl)
            raise AssertionError("unreachable")
        return wrapper
    return deco


def ard_dir(cell_id: str, sensor: str) -> Path:
    """`data/ard/{cell}/{sensor}` (CONTRACTS §3)."""
    p = settings().data_dir / "ard" / cell_id / sensor
    p.mkdir(parents=True, exist_ok=True)
    return p


def rel_uri(path: Path) -> str:
    """Path relative to data_dir, as stored in cell_observation.ard_uri."""
    return str(Path(path).resolve().relative_to(settings().data_dir.resolve()))


def sha256_file(path: Path, chunk: int = 4 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def cells_by_id(ids: list[str] | None = None) -> list[Cell]:
    cells = load_pilot_cells()
    if ids:
        want = [i.strip() for i in ids if i.strip()]
        known = {c.cell_id: c for c in cells}
        missing = [i for i in want if i not in known]
        if missing:
            raise SystemExit(f"unknown cell ids: {missing}")
        return [known[i] for i in want]
    return cells


def ensure_processing_cells(cells: list[Cell]) -> int:
    """Insert pilot cells into processing_cell if absent (registry owns the table; this only
    guarantees FK integrity for cell_observation and never overwrites registry rows)."""
    from sqlalchemy import text

    from llw.db import tx
    n = 0
    with tx() as c:
        for cell in cells:
            t = cell.transform
            r = c.execute(text(
                "INSERT INTO processing_cell(cell_id,name,stratum,crs,res_m,transform,width,height,geom) "
                "VALUES (:id,:n,:s,:crs,:res,:tf,:w,:h,ST_MakeEnvelope(:x0,:y0,:x1,:y1,4326)) "
                "ON CONFLICT (cell_id) DO NOTHING"),
                {"id": cell.cell_id, "n": cell.name, "s": cell.stratum, "crs": cell.crs, "res": t.a,
                 "tf": [t.a, t.b, t.c, t.d, t.e, t.f], "w": cell.width, "h": cell.height,
                 "x0": cell.bbox_wgs84[0], "y0": cell.bbox_wgs84[1], "x1": cell.bbox_wgs84[2], "y1": cell.bbox_wgs84[3]})
            n += r.rowcount
    if n:
        log.info("inserted %d processing_cell rows (registry had not yet populated them)", n)
    return n


def system_rx_bytes() -> int | None:
    """Machine-wide received bytes on non-loopback interfaces (macOS/BSD `netstat -ib`, Linux /proc).

    Used only to estimate download throughput of a run (delta start->end); other traffic on the
    machine is included, so the figure is an upper bound."""
    import subprocess
    try:
        if os.path.exists("/proc/net/dev"):
            tot = 0
            for line in open("/proc/net/dev").read().splitlines()[2:]:
                name, rest = line.split(":", 1)
                if name.strip() != "lo":
                    tot += int(rest.split()[0])
            return tot
        out = subprocess.check_output(["netstat", "-ib"], text=True)
        tot, seen = 0, set()
        for line in out.splitlines()[1:]:
            f = line.split()
            if len(f) >= 7 and f[2].startswith("<Link#") and not f[0].startswith("lo") and f[0] not in seen:
                seen.add(f[0])
                tot += int(f[6]) if len(f) == 11 else int(f[5])
        return tot
    except Exception:  # noqa: BLE001
        return None
