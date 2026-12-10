"""ARD grid alignment: every written raster uses exactly the cell grid (CONTRACTS §2)."""
import numpy as np
import rasterio
from affine import Affine
from rasterio.enums import Resampling

from llw.grid import load_pilot_cells
from llw.imagery.s2_ard import BANDS, read_on_grid, write_cog


def _cell():
    return load_pilot_cells()[0]


def test_write_cog_matches_cell_grid(tmp_path):
    cell = _cell()
    data = np.random.default_rng(0).integers(1, 5000, (len(BANDS), cell.height, cell.width)).astype(np.uint16)
    p = tmp_path / "2021-01-01.tif"
    write_cog(p, data, cell, BANDS, nodata=0, tags={"acquisition_ids": "a,b", "processing_baseline": "05.00"})
    with rasterio.open(p) as src:
        assert src.transform == cell.transform
        assert src.crs.to_string() == cell.crs
        assert (src.width, src.height) == (cell.width, cell.height)
        assert list(src.descriptions) == BANDS
        assert src.nodata == 0
        assert src.tags()["acquisition_ids"] == "a,b"
        assert src.profile["compress"].lower() == "deflate"
        assert src.profile["tiled"]
        np.testing.assert_array_equal(src.read(), data)


def test_read_on_grid_aligned_source_is_identity(tmp_path):
    """A same-CRS 10 m source aligned to the grid (like S2 tiles of zone 44) is copied exactly,
    even with bilinear resampling, and the output has exactly the cell shape."""
    cell = _cell()
    t = cell.transform
    # source extends 50 px beyond the cell on every side
    src_tf = Affine(10, 0, t.c - 500, 0, -10, t.f + 500)
    arr = np.random.default_rng(1).integers(1, 10000, (cell.height + 100, cell.width + 100)).astype(np.uint16)
    p = tmp_path / "src.tif"
    with rasterio.open(p, "w", driver="GTiff", width=arr.shape[1], height=arr.shape[0], count=1, dtype="uint16",
                       crs=cell.crs, transform=src_tf, nodata=0) as d:
        d.write(arr, 1)
    out = read_on_grid(str(p), cell, Resampling.bilinear)
    assert out.shape == (cell.height, cell.width)
    np.testing.assert_array_equal(out, arr[50:50 + cell.height, 50:50 + cell.width])


def test_read_on_grid_other_utm_zone(tmp_path):
    """A source in UTM 43N (S2 tile 43QHV) is warped onto the cell grid (EPSG:32644) with exact shape."""
    cell = _cell()
    from rasterio.warp import transform_bounds
    l, b, r, tp = transform_bounds(cell.crs, "EPSG:32643", *cell.bounds)
    src_tf = Affine(20, 0, np.floor(l / 20) * 20 - 200, 0, -20, np.ceil(tp / 20) * 20 + 200)
    w = int((r - l) / 20) + 30
    h = int((tp - b) / 20) + 30
    arr = np.full((h, w), 1234, np.uint16)
    p = tmp_path / "src43.tif"
    with rasterio.open(p, "w", driver="GTiff", width=w, height=h, count=1, dtype="uint16", crs="EPSG:32643",
                       transform=src_tf, nodata=0) as d:
        d.write(arr, 1)
    out = read_on_grid(str(p), cell, Resampling.bilinear)
    assert out.shape == (cell.height, cell.width)
    assert (out == 1234).mean() > 0.99
