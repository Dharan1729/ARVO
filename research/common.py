"""Shared helpers for read-only probing of public ArcGIS REST services.

All requests are plain HTTP GETs against publicly exposed endpoints, cached to
disk, and rate-limited to be polite to government servers.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "outputs"
RAW = OUT / "raw"
CACHE = OUT / "cache"
for d in (OUT, RAW, CACHE):
    d.mkdir(parents=True, exist_ok=True)

SERVICES = {
    "TIS": "https://tgrac.telangana.gov.in/arcgis/rest/services/TIS_Folder/Tank_Information_System/MapServer",
    "TIS_Query": "https://tgrac.telangana.gov.in/arcgis/rest/services/TIS_Folder/Tank_Information_System_Query/MapServer",
    "BaseLayers": "https://tgrac.telangana.gov.in/arcgis/rest/services/TGIIC_Folder/BaseLayers/MapServer",
}

HEADERS = {"User-Agent": "lake-monitoring-research-probe/0.1 (read-only)"}
_session = requests.Session()
_session.headers.update(HEADERS)
_last = [0.0]
MIN_INTERVAL = 0.5  # seconds between uncached requests


def get_json(url: str, params: dict | None = None, use_cache: bool = True, timeout: int = 120) -> dict:
    params = dict(params or {})
    params.setdefault("f", "json")
    key = hashlib.sha1((url + json.dumps(params, sort_keys=True)).encode()).hexdigest()
    cpath = CACHE / f"{key}.json"
    if use_cache and cpath.exists():
        return json.loads(cpath.read_text())
    wait = MIN_INTERVAL - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    for attempt in range(4):
        try:
            r = _session.get(url, params=params, timeout=timeout)
            _last[0] = time.time()
            r.raise_for_status()
            data = r.json()
            break
        except (requests.RequestException, ValueError) as e:  # noqa: PERF203
            if attempt == 3:
                raise
            time.sleep(2 ** attempt * 2)
    if "error" not in data:
        cpath.write_text(json.dumps(data))
    return data
