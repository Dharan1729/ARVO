"""API: GeoJSON validity, asset detail/provenance, time series gaps, chips, OGC API Features."""
from llw.api.testing import api, login  # noqa: F401


def _valid_fc(fc):
    assert fc["type"] == "FeatureCollection" and isinstance(fc["features"], list)
    for f in fc["features"]:
        assert f["type"] == "Feature" and isinstance(f["properties"], dict)
        g = f["geometry"]
        assert g["type"] in ("Polygon", "MultiPolygon")
        rings = g["coordinates"] if g["type"] == "Polygon" else [r for p in g["coordinates"] for r in p]
        for ring in rings:
            assert len(ring) >= 4 and ring[0] == ring[-1]
            for lon, lat in ring:
                assert 77 < lon < 82 and 15 < lat < 20          # Telangana, lon/lat order (RFC 7946)


def test_alerts_geojson(api):
    h = login(api, "senior")
    fc = api.get("/alerts", params={"format": "geojson"}, headers=h).json()
    _valid_fc(fc)
    assert fc["numberMatched"] == 6 and fc["features"][0]["properties"]["severity_label"] == "HIGH"
    sev = [f["properties"]["severity_label"] for f in fc["features"]]
    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    assert sev == sorted(sev, key=order.get)                     # severity-sorted queue
    fc = api.get("/alerts", params={"format": "geojson", "status": "NEW", "severity": "high"}, headers=h).json()
    assert {f["id"] for f in fc["features"]} == {"DEMO-ALT-0001"}


def test_assets_geojson_and_search(api):
    h = login(api, "officer")
    fc = api.get("/assets", params={"format": "geojson"}, headers=h).json()
    _valid_fc(fc)
    assert fc["numberMatched"] == 6
    for q, code in (("DEMO-HMDA-101", "DEMO-0001"), ("Nalla", "DEMO-0003"), ("DEMO-123/3", "DEMO-0003")):
        items = api.get("/assets", params={"q": q}, headers=h).json()["items"]
        assert [i["asset_code"] for i in items] == [code], q
    open_ = api.get("/assets", params={"has_open_alert": True}, headers=h).json()["items"]
    assert {"DEMO-0001", "DEMO-0003"} <= {i["asset_code"] for i in open_}
    assert api.get("/assets", params={"kind": "KUNTA"}, headers=h).json()["total"] == 2


def test_asset_detail_provenance(api):
    d = api.get("/assets/DEMO-0001", headers=login(api, "analyst")).json()
    types = {b["btype"] for b in d["boundaries"]}
    assert {"MAPPED", "FTL_FINAL", "BUFFER_DERIVED", "OBSERVED_MAX_EXTENT"} <= types
    gov = [b for b in d["boundaries"] if b["is_governing"]]
    assert len(gov) == 1 and gov[0]["btype"] == "FTL_FINAL" and gov[0]["legal_status"] == "FINAL"
    assert gov[0]["legal_instrument"]["instrument_reference"].startswith("DEMO/FTL")
    assert gov[0]["provenance"]["source_id"] == "DEMO_SYNTHETIC"
    assert d["reference_status"]["note"] == "TGRAC reference status — not verified"
    assert {i["scheme"] for i in d["identifiers"]} == {"HMDA_LAKE_ID", "TGRAC_L29_FID", "SURVEY_NO"}
    assert d["source_links"] and d["source_links"][0]["match_score"] is not None


def test_timeseries_explicit_gaps(api):
    ts = api.get("/assets/DEMO-0001/timeseries", params={"months": 24}, headers=login(api, "officer")).json()
    assert len(ts["months"]) == 24 and ts["points"]
    months = {m["month"]: m for m in ts["months"]}
    if "2025-07" in months:
        assert months["2025-07"]["status"] == "NONE" and "2025-07" in ts["no_usable_observation_months"]
    assert all(p["usable"] == (p["valid_fraction"] >= ts["min_valid_fraction"]) for p in ts["points"])


def test_chips(api):
    h = login(api, "officer")
    dates = api.get("/assets/DEMO-0001/observations", headers=h).json()["dates"]
    assert len(dates) == 8 and all(d["has_landstate"] for d in dates)
    for product in ("rgb", "swir", "landstate"):
        r = api.get("/assets/DEMO-0001/observations/2026-10-21/chip.png",
                    params={"product": product, "alert": "DEMO-ALT-0001"}, headers=h)
        assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n", product
    assert api.get("/assets/DEMO-0001/observations/2020-01-01/chip.png", headers=h).status_code == 404
    assert api.get("/assets/DEMO-0001/observations/2026-10-21/chip.png", params={"product": "ndvi"},
                   headers=h).status_code == 422


def test_ogc_features(api):
    h = login(api, "senior")
    cols = api.get("/ogc/collections", headers=h).json()["collections"]
    assert {c["id"] for c in cols} == {"assets", "alerts"}
    r = api.get("/ogc/collections/assets/items", params={"bbox": "78.29,17.49,78.33,17.53", "limit": 2}, headers=h)
    assert r.headers["content-type"].startswith("application/geo+json")
    fc = r.json()
    _valid_fc(fc)
    assert fc["numberMatched"] == 6 and fc["numberReturned"] == 2 and any(l["rel"] == "next" for l in fc["links"])
    fc = api.get("/ogc/collections/alerts/items", params={"bbox": "80,18,80.1,18.1"}, headers=h).json()
    assert fc["numberMatched"] == 0
    f = api.get("/ogc/collections/alerts/items/DEMO-ALT-0001", headers=h).json()
    assert f["id"] == "DEMO-ALT-0001" and f["type"] == "Feature"
    assert api.get("/ogc/collections/nope/items", headers=h).status_code == 404


def test_source_link_review(api):
    analyst = login(api, "analyst")
    q = api.get("/source-links", headers=analyst).json()
    assert q["total"] == 6 and all(i["decision"] == "PROPOSED" for i in q["items"])
    link = next(i for i in q["items"] if i["asset_code"] == "DEMO-0001")
    path = f"/assets/DEMO-0001/source-links/{link['source_record_id']}/decision"
    assert api.post(path, json={"decision": "ACCEPTED"}, headers=login(api, "officer")).status_code == 403
    assert api.post(path, json={"decision": "MAYBE"}, headers=analyst).status_code == 422
    r = api.post(path, json={"decision": "REJECTED", "comment": "adjacent kunta"}, headers=analyst)
    assert r.status_code == 200 and r.json()["from"] == "PROPOSED"
    d = api.get("/assets/DEMO-0001", headers=analyst).json()
    assert any(l["decision"] == "REJECTED" and l["decided_by"] == "analyst" for l in d["source_links"])
    aud = api.get("/audit", params={"entity": "asset_source_link"}, headers=login(api, "auditor")).json()
    assert aud["items"][0]["actor"] == "analyst" and aud["items"][0]["after"]["decision"] == "REJECTED"
    assert api.get("/source-links", headers=analyst).json()["total"] == 5
