"""Step 1 — register data sources, snapshot raw files and load every feature into ``source_record``.

* One ``source_snapshot`` per raw file, keyed by the file's SHA-256: a file already loaded is skipped,
  so re-runs never duplicate records. A changed file becomes a new snapshot (history is kept).
* ``source_record.attributes`` is the **verbatim** attribute row (whitespace strings kept as served;
  float NaN from the driver = SQL/JSON null). Readers normalise on read (``common.attr``).
* ``geom`` is stored as served, 2-D, EPSG:4326 (no repair here); ``geom_valid`` flags validity.
* ``content_sha256`` = sha256 of canonical JSON {native_id, attributes, geom WKB hex}.
* Loaded statewide with COPY (one transaction per file).

Run: ``python -m llw.registry.sources``
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio
import shapely
from sqlalchemy import text

from llw.config import REPO_ROOT
from llw.db import finish_run, start_run, tx
from llw.registry import common as C

TGRAC_LICENCE = "no licence published (copyright field empty on every layer); reuse terms unknown — research use only until TGRAC permission"
TIS = "https://tgrac.telangana.gov.in/arcgis/rest/services/TIS_Folder/Tank_Information_System/MapServer"
BASE = "https://tgrac.telangana.gov.in/arcgis/rest/services/TGIIC_Folder/BaseLayers/MapServer"
TGRAC_PUB = "Telangana Remote Sensing Applications Centre (TGRAC), Tank Information System"
ARCGIS_METHOD = "arcgis_rest_oid_paging (outSR=4326; research/arcgis_download.py)"


@dataclass(frozen=True)
class SourceDef:
    source_id: str
    publisher: str
    endpoint_url: str
    licence_note: str
    authority_level: str
    notes: str
    files: tuple[str, ...]          # relative to research/outputs
    id_field: str | None            # attribute holding the native id; None = GeoPackage FID / Sno
    method: str
    fid_attr: str | None = None     # when the server OID was 'FID' (became the GPKG fid), re-add it under this key


SOURCES: tuple[SourceDef, ...] = (
    SourceDef(C.L29, TGRAC_PUB, f"{TIS}/29", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "Waterbodies Status (WBS_2011/WBS_2023). Identical to L28. Mapped outlines, not legal FTL. "
              "FID is service-local (not guaranteed stable across server republishing).",
              ("raw/tis_29_wb_status.gpkg",), None, ARCGIS_METHOD, "FID"),
    SourceDef(C.L34, TGRAC_PUB, f"{TIS}/34", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "Water Bodies / Tank (irrigation tank attributes; pre-2016 district names; 70% unnamed).",
              ("raw/tis_34_wb_tank.gpkg",), "OBJECTID", ARCGIS_METHOD),
    SourceDef(C.B14, "Telangana State Industrial Infrastructure Corporation (TGIIC) BaseLayers, hosted by TGRAC",
              f"{BASE}/14", TGRAC_LICENCE.replace("copyright field empty on every layer", "copyright field = 't'"),
              "OFFICIAL_REFERENCE", "Lakes/Ponds/Tanks for industrial planning; single undated epoch. "
              "Service OID = OBJECTID_1 (OBJECTID has 4 duplicate pairs).",
              ("raw/base_14_lakes_ponds_tanks.gpkg",), "OBJECTID_1", ARCGIS_METHOD),
    SourceDef(C.SOI, TGRAC_PUB, f"{TIS}/32", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "Survey of India waterbodies as served by TGRAC (toposheet epoch unstated).",
              ("raw/tis_32_soi_wb.gpkg",), None, ARCGIS_METHOD, "FID"),
    SourceDef(C.L31, TGRAC_PUB, f"{TIS}/31", TGRAC_LICENCE, "DERIVED",
              "Water Bodies – Satellite Image 2022 (image-derived; sensor/method unstated).",
              ("raw/tis_31_wb_sat_2022.gpkg",), None, ARCGIS_METHOD, "FID"),
    SourceDef(C.VIL, TGRAC_PUB, f"{TIS}/10", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "Village boundaries (vlgcd11 = Census 2011 village code; 230 blank, some duplicated).",
              ("raw/tis_10_village.gpkg",), "OBJECTID", ARCGIS_METHOD),
    SourceDef(C.DIS, TGRAC_PUB, f"{TIS}/5", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "District boundaries (33).", ("raw/tis_05_district.gpkg",), "OBJECTID_1", ARCGIS_METHOD),
    SourceDef(C.L25, TGRAC_PUB, f"{TIS}/25", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "Geotagged waterbody points (mostly irrigation-project structures); only 50.9% fall inside an L29 polygon.",
              ("raw/tis_25_geotagged_wb.gpkg",), None, ARCGIS_METHOD, "FID"),
    SourceDef(C.L27, TGRAC_PUB, f"{TIS}/27", TGRAC_LICENCE, "OFFICIAL_REFERENCE",
              "HMDA / ORR / GHMC zone polygons (3). Used for asset priority of assets without an L29 'Admin' tag.",
              ("raw/tis_27_hmda_orr_ghmc.gpkg",), None, ARCGIS_METHOD, "FID"),
    SourceDef(C.JD, "Ministry of Jal Shakti — 1st Waterbody Census 2018-19 (Jal Dharohar / India-WRIS); "
              "files via OpenCity mirror", "https://data.opencity.in/dataset/hyderabad-and-telangana-water-bodies-census-data",
              "OpenCity lists 'Other (Public Domain)'; origin MoJS / India-WRIS — terms to be confirmed with MoJS",
              "OFFICIAL_REFERENCE", "Points only (enumerator GPS); encroached flag self-reported; native_id = KML objectid "
              "(unique_id has a malformed duplicate 's').",
              ("raw/jaldharohar/tg_part1.kml", "raw/jaldharohar/tg_part2.kml"), "objectid",
              "file_download (KML, OpenCity mirror)"),
    SourceDef(C.HMDA, "Hyderabad Metropolitan Development Authority (HMDA) — Lakes portal", "https://lakes.hmda.gov.in/",
              "no licence statement published; public viewing", "LEGAL",
              "Lake list scraped from the portal GridView (research/hmda_table.py). No geometry. Legal force lies in "
              "the notified FTL documents (scanned PDFs), not in this list. LakeID not unique (29 repeats) → native_id = Sno.",
              ("hmda_lakes.csv",), "Sno", "html_scrape (portal landing-page GridView)"),
)


# ----------------------------------------------------------------- canonical JSON
def _json_value(v):
    if v is None:
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return None if math.isnan(f) else f
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if v is pd.NA or v is pd.NaT:
        return None
    if isinstance(v, (dt.datetime, dt.date, np.datetime64)):
        return None if pd.isna(v) else pd.Timestamp(v).isoformat()
    if isinstance(v, bytes):
        return v.hex()
    return v if isinstance(v, (int, str)) else str(v)


def canonical(o) -> str:
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def content_hash(native_id: str, attributes: dict, wkb_hex: str | None) -> str:
    return hashlib.sha256(canonical({"native_id": native_id, "attributes": attributes, "geom": wkb_hex}).encode()).hexdigest()


# ----------------------------------------------------------------- readers
def _read_vector(path: Path, sd: SourceDef):
    """Yield (native_id, attributes, geometry) from a GPKG/KML."""
    df = pyogrio.read_dataframe(path, fid_as_index=True)
    cols = [c for c in df.columns if c != "geometry"]
    geoms = shapely.force_2d(df.geometry.values)
    fids = df.index.to_numpy()
    recs = df[cols].to_dict("records")
    for fid, a, g in zip(fids, recs, geoms):
        attrs = {k: _json_value(v) for k, v in a.items()}
        if sd.fid_attr:
            attrs = {sd.fid_attr: int(fid), **attrs}
        nid = str(attrs[sd.id_field]) if sd.id_field else str(int(fid))
        yield nid, attrs, g


def _read_csv(path: Path, sd: SourceDef):
    with open(path, newline="", encoding="utf-8") as f:
        r = csv.reader(f)
        header = next(r)
        for row in r:
            row = row + [""] * (len(header) - len(row))
            attrs = dict(zip(header, row))
            yield attrs[sd.id_field], attrs, None


def _server_counts() -> dict[str, int]:
    """Server-reported counts from the download log ('<key>: downloaded N / server count M')."""
    p = REPO_ROOT / "research" / "outputs" / "download_log.txt"
    out = {}
    if p.exists():
        for m in re.finditer(r"^(\w+): downloaded (\d+) / server count (\d+)", p.read_text(), re.M):
            out[m.group(1)] = int(m.group(3))
    return out


# ----------------------------------------------------------------- loader
def register_sources() -> None:
    with tx() as c:
        for sd in SOURCES:
            c.execute(text(
                "INSERT INTO data_source(source_id, publisher, endpoint_url, licence_note, authority_level, notes) "
                "VALUES (:i,:p,:e,:l,:a,:n) ON CONFLICT (source_id) DO UPDATE SET publisher=EXCLUDED.publisher, "
                "endpoint_url=EXCLUDED.endpoint_url, licence_note=EXCLUDED.licence_note, "
                "authority_level=EXCLUDED.authority_level, notes=EXCLUDED.notes"),
                {"i": sd.source_id, "p": sd.publisher, "e": sd.endpoint_url, "l": sd.licence_note,
                 "a": sd.authority_level, "n": sd.notes})


def load_file(sd: SourceDef, relpath: str, server_counts: dict[str, int]) -> dict:
    path = REPO_ROOT / "research" / "outputs" / relpath
    sha = C.file_sha256(path)
    with tx() as c:
        existing = c.execute(text("SELECT snapshot_id, record_count FROM source_snapshot "
                                  "WHERE source_id=:s AND raw_sha256=:h"), {"s": sd.source_id, "h": sha}).first()
    if existing:
        return {"file": relpath, "status": "skipped (sha256 already loaded)", "records": existing.record_count}

    t0 = time.time()
    reader = _read_csv if path.suffix == ".csv" else _read_vector
    rows, seen, dup = [], set(), 0
    n_geom = n_invalid = 0
    for nid, attrs, g in reader(path, sd):
        if nid in seen:   # native ids must be unique per snapshot; disambiguate (and count) rather than drop
            dup += 1
            k = 2
            while f"{nid}~{k}" in seen:
                k += 1
            nid = f"{nid}~{k}"
        seen.add(nid)
        if g is not None and not g.is_empty:
            wkb = shapely.to_wkb(shapely.set_srid(g, 4326), hex=True, include_srid=True)
            valid = bool(shapely.is_valid(g))
            n_geom += 1
            n_invalid += (not valid)
        else:
            wkb, valid = None, None
        rows.append((nid, canonical(attrs), wkb, valid, content_hash(nid, attrs, wkb)))

    retrieved = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc)
    key = path.stem
    with tx() as c:
        snap = c.execute(text(
            "INSERT INTO source_snapshot(source_id, retrieved_at, method, raw_uri, raw_sha256, record_count, server_count) "
            "VALUES (:s,:r,:m,:u,:h,:n,:sc) RETURNING snapshot_id"),
            {"s": sd.source_id, "r": retrieved, "m": sd.method, "u": C.rel(path), "h": sha, "n": len(rows),
             "sc": server_counts.get(key)}).scalar()
        cur = c.connection.driver_connection.cursor()
        with cur.copy("COPY source_record (snapshot_id, native_id, attributes, geom, geom_valid, content_sha256) "
                      "FROM STDIN") as cp:
            for nid, aj, wkb, valid, h in rows:
                cp.write_row((snap, nid, aj, wkb, valid, h))
    return {"file": relpath, "status": "loaded", "snapshot_id": str(snap), "records": len(rows),
            "with_geometry": n_geom, "invalid_geometry": n_invalid, "duplicate_native_ids_suffixed": dup,
            "server_count": server_counts.get(key), "seconds": round(time.time() - t0, 1)}


def run() -> dict:
    run_id = start_run("REGISTRY_SOURCES", {"sources": [s.source_id for s in SOURCES]})
    stats: dict = {"files": []}
    try:
        register_sources()
        sc = _server_counts()
        for sd in SOURCES:
            for f in sd.files:
                r = load_file(sd, f, sc)
                r["source_id"] = sd.source_id
                C.log.info("sources: %s", r)
                stats["files"].append(r)
        stats["loaded"] = sum(1 for f in stats["files"] if f["status"] == "loaded")
        stats["skipped"] = len(stats["files"]) - stats["loaded"]
        finish_run(run_id, "OK", stats)
    except Exception as e:
        stats["error"] = repr(e)
        finish_run(run_id, "FAILED", stats)
        raise
    return stats


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    print(json.dumps(run(), indent=1))
