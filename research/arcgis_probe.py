"""Enumerate layers of the TGRAC ArcGIS services and record metadata + counts.

Usage:  .venv/bin/python -I research/arcgis_probe.py
Output: research/outputs/layers.json, research/outputs/layers_summary.md
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT, SERVICES, get_json  # noqa: E402


def probe_service(name: str, url: str) -> dict:
    svc = get_json(url)
    if "error" in svc:
        return {"service": name, "url": url, "error": svc["error"]}
    info = {
        "service": name,
        "url": url,
        "currentVersion": svc.get("currentVersion"),
        "description": (svc.get("serviceDescription") or svc.get("description") or "").strip(),
        "copyright": (svc.get("copyrightText") or "").strip(),
        "spatialReference": svc.get("spatialReference"),
        "capabilities": svc.get("capabilities"),
        "maxRecordCount": svc.get("maxRecordCount"),
        "layers": [],
    }
    for lyr in svc.get("layers", []):
        lid = lyr["id"]
        meta = get_json(f"{url}/{lid}")
        entry = {
            "id": lid,
            "name": lyr.get("name"),
            "type": meta.get("type"),
            "geometryType": meta.get("geometryType"),
            "fields": [f["name"] for f in meta.get("fields") or []],
            "supportsStatistics": meta.get("supportsStatistics"),
            "supportsAdvancedQueries": meta.get("supportsAdvancedQueries"),
            "supportsPagination": (meta.get("advancedQueryCapabilities") or {}).get("supportsPagination"),
            "maxRecordCount": meta.get("maxRecordCount"),
            "objectIdField": next(
                (f["name"] for f in meta.get("fields") or [] if f.get("type") == "esriFieldTypeOID"), None
            ),
            "description": (meta.get("description") or "").strip(),
            "copyright": (meta.get("copyrightText") or "").strip(),
            "count": None,
        }
        if meta.get("type") == "Feature Layer":
            c = get_json(f"{url}/{lid}/query", {"where": "1=1", "returnCountOnly": "true"})
            entry["count"] = c.get("count", c.get("error"))
            ids = get_json(f"{url}/{lid}/query", {"where": "1=1", "returnIdsOnly": "true"})
            oids = ids.get("objectIds") or []
            entry["oid_min"] = min(oids) if oids else None
            entry["oid_max"] = max(oids) if oids else None
            entry["oid_n"] = len(oids)
        info["layers"].append(entry)
        print(f"  [{name}] {lid:>3} {entry['name']!s:45} {entry['geometryType']!s:24} n={entry['count']}")
    return info


def main() -> None:
    results = []
    for name, url in SERVICES.items():
        print(f"== {name}")
        results.append(probe_service(name, url))
    (OUT / "layers.json").write_text(json.dumps(results, indent=2))

    lines = ["# TGRAC ArcGIS service probe", ""]
    for s in results:
        lines.append(f"## {s['service']}  \n`{s['url']}`\n")
        if "error" in s:
            lines.append(f"ERROR: {s['error']}\n")
            continue
        sr = s.get("spatialReference") or {}
        lines.append(
            f"- ArcGIS version: {s['currentVersion']}; capabilities: {s['capabilities']}; "
            f"maxRecordCount: {s['maxRecordCount']}; SR wkid: {sr.get('wkid')} latestWkid: {sr.get('latestWkid')}"
        )
        lines.append(f"- Description: {s['description'] or '(empty)'}; copyright: {s['copyright'] or '(empty)'}\n")
        lines.append("| id | name | geometry | count | OID range | stats | pagination | #fields |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for l in s["layers"]:
            rng = f"{l.get('oid_min')}–{l.get('oid_max')}" if l.get("oid_n") else ""
            lines.append(
                f"| {l['id']} | {l['name']} | {(l['geometryType'] or l['type'] or '').replace('esriGeometry', '')} | "
                f"{l['count'] if l['count'] is not None else ''} | {rng} | {l['supportsStatistics']} | "
                f"{l['supportsPagination']} | {len(l['fields'])} |"
            )
        lines.append("")
    (OUT / "layers_summary.md").write_text("\n".join(lines))
    print("wrote", OUT / "layers_summary.md")


if __name__ == "__main__":
    main()
