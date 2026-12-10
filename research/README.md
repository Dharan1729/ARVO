# research/ — reproducible source probes

Read-only scripts that turn data-source claims in `docs/02-data-source-assessment.md` into measured facts. All network calls are public HTTP GETs (one HMDA postback test was done manually; see docs/02), rate-limited and cached in `outputs/cache/`.

## Setup
```bash
python3 -m venv .venv
.venv/bin/pip install requests geopandas shapely pyogrio pystac-client rasterio pandas tabulate
```

## Scripts (run from repo root, with `-I` isolated mode)
| Script | What it does | Output |
|---|---|---|
| `arcgis_probe.py` | Enumerates every layer of the 3 TGRAC services: geometry, fields, server counts, OID ranges, capabilities | `outputs/layers.json`, `outputs/layers_summary.md` |
| `arcgis_download.py [keys]` | Downloads selected layers by OID-range paging (server is ArcGIS 10.22: max 1000 records, no pagination/statistics, no f=geojson); verifies count = server count | `outputs/raw/*.gpkg`, `outputs/download_log.txt` |
| `quality_report.py` | Geometry validity, duplicates, blank-as-whitespace fields, size distribution, WBS_2011→2023 transition matrix, cross-source IoU agreement | `outputs/quality_summary.md`, `outputs/wbs_2011_2023_transition.csv` |
| `hmda_table.py <saved html>` | Parses the HMDA lakes portal GridView to CSV | `outputs/hmda_lakes.csv` |
| `jaldharohar_summary.py` | Summarises Jal Dharohar Telangana KMLs (download first, see docs/02) | `outputs/jaldharohar_summary.md` |
| `s2_availability.py` | Sentinel-2 L2A cadence over 3 test AOIs: catalogue counts 2017–2026 and AOI-level SCL clear fraction 2023–2025 | `outputs/s2_availability_*.csv`, `outputs/s2_availability_summary.md` |

```bash
.venv/bin/python -I research/arcgis_probe.py
.venv/bin/python -I research/arcgis_download.py
.venv/bin/python -I research/quality_report.py
.venv/bin/python -I research/s2_availability.py
```

## Notes
- `outputs/raw/` holds third-party data (~400 MB). No licence is published for the TGRAC services; treat downloads as research copies, do not redistribute.
- Geometries are stored *as served* (no repair) so validity statistics are honest.
