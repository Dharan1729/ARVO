"""Registry against the running PostGIS: idempotency and referential integrity.

Runs ``llw.registry.cli.run_all('pilot')`` (≈ 15 s once sources are loaded; the first ever run also
loads ~300k source records, ≈ 1 min). Skipped when the database is not reachable.
"""
from pathlib import Path

import pytest
from sqlalchemy import text

from llw.db import engine
from llw.registry.boundaries import buffer_distance_m


def _db_ok() -> bool:
    try:
        with engine().connect() as c:
            c.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


_RAW = Path(__file__).resolve().parents[1] / "research" / "outputs" / "raw" / "tis_29_wb_status.gpkg"

pytestmark = [
    pytest.mark.skipif(not _db_ok(), reason="PostGIS not reachable (docker compose up -d db)"),
    # Source layers are third-party data and are not in the repo: fetch them with research/arcgis_download.py
    pytest.mark.skipif(not _RAW.exists(), reason="raw source layers not downloaded (research/arcgis_download.py)"),
]

TABLES = ["data_source", "source_snapshot", "source_record", "admin_unit", "processing_cell", "asset",
          "asset_identifier", "asset_source_link", "asset_boundary", "legal_instrument"]


def _fingerprint() -> dict:
    with engine().connect() as c:
        fp = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in TABLES}
        fp["max_boundary_id"] = c.execute(text("SELECT max(boundary_id) FROM asset_boundary")).scalar()
        fp["codes"] = c.execute(text("SELECT md5(string_agg(asset_code || seed_key || coalesce(governing_boundary_id::text,''), ',' "
                                     "ORDER BY asset_code)) FROM asset")).scalar()
        fp["links"] = c.execute(text("SELECT md5(string_agg(asset_id::text || source_record_id || decision || match_score, ',' "
                                     "ORDER BY asset_id, source_record_id)) FROM asset_source_link")).scalar()
    return fp


@pytest.fixture(scope="module")
def pipeline():
    from llw.registry.cli import run_all
    first = run_all("pilot")
    fp1 = _fingerprint()
    second = run_all("pilot")
    fp2 = _fingerprint()
    return first, second, fp1, fp2


def q(sql: str, **p):
    with engine().connect() as c:
        return c.execute(text(sql), p).all()


def test_idempotent_rerun_same_counts(pipeline):
    _, second, fp1, fp2 = pipeline
    assert fp1 == fp2
    w = second["steps"]["reconcile"]["result"]["write"]
    assert w["assets_inserted"] == 0 and w["links_written"] == 0 and w["identifiers_inserted"] == 0
    b = second["steps"]["boundaries"]["result"]
    assert b["mapped_inserted"] == 0 and b["buffers_inserted"] == 0
    assert all(f["status"].startswith("skipped") for f in second["steps"]["sources"]["result"]["files"])


def test_every_monitored_asset_has_current_mapped_governing_boundary(pipeline):
    bad = q("SELECT a.asset_code FROM asset a LEFT JOIN asset_boundary b ON b.boundary_id=a.governing_boundary_id "
            "WHERE a.monitoring_state='MONITORED' AND a.valid_to IS NULL AND (b.boundary_id IS NULL OR b.asset_id<>a.asset_id "
            "OR b.valid_to IS NOT NULL OR b.btype<>'MAPPED')")
    assert bad == []
    assert q("SELECT count(*) FROM asset WHERE monitoring_state='MONITORED'")[0][0] > 0


def test_every_boundary_geometry_valid_and_nonempty(pipeline):
    assert q("SELECT boundary_id FROM asset_boundary WHERE NOT ST_IsValid(geom) OR ST_IsEmpty(geom) "
             "OR area_m2 IS NULL OR area_m2 <= 0") == []


def test_buffer_rows_follow_rule_and_cover_governing(pipeline):
    rows = q("SELECT a.asset_code, g.area_m2, b.derivation_rule, ST_Covers(b.geom, g.geom) AS covers, "
             "b.instrument_id IS NOT NULL AS has_go, b.lstatus::text FROM asset a "
             "JOIN asset_boundary g ON g.boundary_id=a.governing_boundary_id "
             "JOIN asset_boundary b ON b.asset_id=a.asset_id AND b.btype='BUFFER_DERIVED' AND b.valid_to IS NULL "
             "AND b.derived_from_boundary_id=g.boundary_id WHERE a.valid_to IS NULL")
    n_assets = q("SELECT count(*) FROM asset WHERE governing_boundary_id IS NOT NULL AND valid_to IS NULL")[0][0]
    assert len(rows) == n_assets
    for code, area, rule, covers, has_go, lstatus in rows:
        assert f"by {buffer_distance_m(area):g} m" in rule, code
        assert covers and has_go and lstatus == "NONE", code


def test_mapped_boundaries_trace_to_accepted_links(pipeline):
    assert q("SELECT b.boundary_id FROM asset_boundary b WHERE b.btype='MAPPED' AND b.valid_to IS NULL AND NOT EXISTS ("
             "SELECT 1 FROM asset_source_link l WHERE l.asset_id=b.asset_id AND l.source_record_id=b.source_record_id "
             "AND l.decision='ACCEPTED')") == []


def test_one_seed_link_per_asset_and_codes_well_formed(pipeline):
    assert q("SELECT a.asset_code FROM asset a WHERE a.valid_to IS NULL AND (SELECT count(*) FROM asset_source_link l WHERE "
             "l.asset_id=a.asset_id AND l.match_method='seed') <> 1") == []
    assert q("SELECT asset_code FROM asset WHERE cell_id IS NOT NULL AND asset_code !~ ('^TG-' || cell_id || '-[0-9]{4}$')") == []


def test_auto_accepted_records_are_one_to_one(pipeline):
    """A source record is auto-ACCEPTED by at most one asset."""
    assert q("SELECT l.source_record_id FROM asset_source_link l JOIN asset a USING (asset_id) WHERE a.valid_to IS NULL "
             "AND l.decision='ACCEPTED' AND l.match_method <> 'seed' GROUP BY 1 HAVING count(*) > 1") == []


def test_identifiers_reference_accepted_links(pipeline):
    assert q("SELECT i.asset_id, i.scheme FROM asset_identifier i WHERE i.source_record_id IS NOT NULL AND NOT EXISTS ("
             "SELECT 1 FROM asset_source_link l WHERE l.asset_id=i.asset_id AND l.source_record_id=i.source_record_id "
             "AND l.decision='ACCEPTED')") == []


def test_assets_located_in_admin_and_cells(pipeline):
    assert q("SELECT asset_code FROM asset WHERE cell_id IS NOT NULL AND (village_code IS NULL OR district_code IS NULL)") == []
    assert q("SELECT a.asset_code FROM asset a JOIN asset_boundary g ON g.boundary_id=a.governing_boundary_id "
             "JOIN processing_cell c ON c.cell_id=a.cell_id WHERE NOT ST_Intersects(g.geom, c.geom)") == []


def test_source_snapshots_match_record_counts(pipeline):
    assert q("SELECT s.snapshot_id FROM source_snapshot s WHERE s.record_count <> "
             "(SELECT count(*) FROM source_record r WHERE r.snapshot_id=s.snapshot_id)") == []
    assert q("SELECT snapshot_id FROM source_snapshot WHERE server_count IS NOT NULL AND server_count <> record_count") == []
