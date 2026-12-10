"""Step 2 — populate ``processing_cell`` from the pilot cell definitions (``llw.grid.load_pilot_cells``).

* ``transform`` = affine (a, b, c, d, e, f) of the fixed 10 m grid in ``cell.crs`` (EPSG:32644).
* ``geom`` = the cell's configured WGS84 bounding box (the AOI in ``config/pilot_aois.geojson``).
  The raster grid is the projected bbox snapped outward to 10 m, so it always *covers* this polygon.

Run: ``python -m llw.registry.cells``
"""
from __future__ import annotations

import json

from sqlalchemy import text

from llw.db import finish_run, start_run, tx
from llw.grid import load_pilot_cells


def run() -> dict:
    cells = load_pilot_cells()
    run_id = start_run("REGISTRY_CELLS", {"cells": [c.cell_id for c in cells]})
    try:
        with tx() as c:
            for cell in cells:
                c.execute(text(
                    "INSERT INTO processing_cell(cell_id, name, stratum, crs, res_m, transform, width, height, geom) "
                    "VALUES (:id,:n,:s,:crs,:res,:tf,:w,:h, ST_GeomFromText(:g, 4326)) "
                    "ON CONFLICT (cell_id) DO UPDATE SET name=EXCLUDED.name, stratum=EXCLUDED.stratum, crs=EXCLUDED.crs, "
                    "res_m=EXCLUDED.res_m, transform=EXCLUDED.transform, width=EXCLUDED.width, height=EXCLUDED.height, "
                    "geom=EXCLUDED.geom"),
                    {"id": cell.cell_id, "n": cell.name, "s": cell.stratum, "crs": cell.crs, "res": cell.transform.a,
                     "tf": [float(v) for v in tuple(cell.transform)[:6]], "w": cell.width, "h": cell.height,
                     "g": cell.geometry_wgs84().wkt})
        stats = {"cells": len(cells)}
        finish_run(run_id, "OK", stats)
        return stats
    except Exception as e:
        finish_run(run_id, "FAILED", {"error": repr(e)})
        raise


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
