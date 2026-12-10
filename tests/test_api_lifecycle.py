"""API: alert state machine, reason codes, audit trail with actor, reviews, field inspections, chain verification."""
import io

from sqlalchemy import text

from llw.api import lifecycle
from llw.api.testing import api, login  # noqa: F401


def _status(api, h, code):
    return api.get(f"/alerts/{code}", headers=h).json()["status"]


def test_lifecycle_table_matches_schema_enum(api):
    from llw.db import engine
    with engine().connect() as c:
        enum = set(c.execute(text("SELECT unnest(enum_range(NULL::alert_status))::text")).scalars())
    assert set(lifecycle.ALL_STATUSES) == enum
    for rules in lifecycle.TRANSITIONS.values():
        assert all(r.to in enum for r in rules)
    t = api.get("/alerts/lifecycle", headers=login(api, "officer")).json()
    assert "SEASONAL_WATER" in t["dismiss_reasons"] and t["transitions"]["TRIAGED"]


def test_allowed_transition_writes_transition_and_audit_with_actor(api):
    h = login(api, "officer")
    pkg = api.get("/alerts/DEMO-ALT-0001", headers=h).json()
    assert pkg["status"] == "NEW" and {"to": "TRIAGED", "requires_reason": False, "label": "Desk triage"} in pkg["allowed_transitions"]
    r = api.post("/alerts/DEMO-ALT-0001/transition", json={"to_status": "TRIAGED", "comment": "fill visible"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["from_status"] == "NEW" and r.json()["actor"] == "officer"
    pkg = api.get("/alerts/DEMO-ALT-0001", headers=h).json()
    assert pkg["status"] == "TRIAGED" and pkg["transitions"][-1]["actor"] == "officer"
    aud = api.get("/audit", params={"entity": "alert", "entity_id": "DEMO-ALT-0001"}, headers=login(api, "auditor")).json()
    status_rows = [e for e in aud["items"] if e["action"] == "STATUS"]
    assert status_rows and status_rows[0]["actor"] == "officer"
    # reason code / comment are part of the hash-chained payload (security review 5)
    assert status_rows[0]["before"] == {"status": "NEW"}
    assert status_rows[0]["after"] == {"status": "TRIAGED", "comment": "fill visible"}


def test_forbidden_transitions(api):
    h = login(api, "officer")
    r = api.post("/alerts/DEMO-ALT-0003/transition", json={"to_status": "CLOSED"}, headers=h)
    assert r.status_code == 409 and "not allowed" in r.json()["detail"]
    assert api.post("/alerts/DEMO-ALT-0003/transition", json={"to_status": "BOGUS"}, headers=h).status_code == 422
    # inspector may not triage
    assert api.post("/alerts/DEMO-ALT-0003/transition", json={"to_status": "TRIAGED"},
                    headers=login(api, "inspector")).status_code == 403
    # FIELD_VERIFIED -> SUSPECTED_ENCROACHMENT is a reviewer decision
    assert api.post("/alerts/DEMO-ALT-0006/transition", json={"to_status": "SUSPECTED_ENCROACHMENT"},
                    headers=h).status_code == 403
    r = api.post("/alerts/DEMO-ALT-0006/transition", json={"to_status": "SUSPECTED_ENCROACHMENT"},
                 headers=login(api, "reviewer"))
    assert r.status_code == 200
    assert _status(api, h, "DEMO-ALT-0003") == "NEW"


def test_dismiss_requires_reason(api):
    h = login(api, "officer")
    assert api.post("/alerts/DEMO-ALT-0002/transition", json={"to_status": "DISMISSED"}, headers=h).status_code == 422
    assert api.post("/alerts/DEMO-ALT-0002/transition", json={"to_status": "DISMISSED", "reason_code": "BECAUSE"},
                    headers=h).status_code == 422
    assert api.post("/alerts/DEMO-ALT-0002/transition", json={"to_status": "DISMISSED", "reason_code": "OTHER"},
                    headers=h).status_code == 422
    assert _status(api, h, "DEMO-ALT-0002") == "TRIAGED"
    r = api.post("/alerts/DEMO-ALT-0002/transition",
                 json={"to_status": "DISMISSED", "reason_code": "seasonal_water", "comment": "drawdown"}, headers=h)
    assert r.status_code == 200 and r.json()["reason_code"] == "SEASONAL_WATER"
    pkg = api.get("/alerts/DEMO-ALT-0002", headers=h).json()
    assert pkg["status"] == "DISMISSED" and pkg["transitions"][-1]["reason_code"] == "SEASONAL_WATER"


def test_optimistic_concurrency_and_merge(api):
    h = login(api, "officer")
    r = api.post("/alerts/DEMO-ALT-0003/transition", json={"to_status": "TRIAGED", "expected_status": "ASSIGNED_FIELD"},
                 headers=h)
    assert r.status_code == 409
    assert api.post("/alerts/DEMO-ALT-0003/transition", json={"to_status": "MERGED"}, headers=h).status_code == 422
    r = api.post("/alerts/DEMO-ALT-0003/transition", json={"to_status": "MERGED", "merged_into": "DEMO-ALT-0001"},
                 headers=h)
    assert r.status_code == 200
    pkg = api.get("/alerts/DEMO-ALT-0003", headers=h).json()
    assert pkg["merged_into"] == "DEMO-ALT-0001" and pkg["allowed_transitions"] == []


def test_bulk_triage(api):
    h = login(api, "officer")
    r = api.post("/alerts/bulk-transition", json={"alert_codes": ["DEMO-ALT-0004", "DEMO-ALT-9999"],
                                                   "to_status": "FIELD_VERIFIED"}, headers=h).json()
    assert r["applied"] == 1 and r["failed"] == 1
    assert [x["status_code"] for x in r["results"] if not x["ok"]] == [404]


def test_review_and_field_inspection(api, tmp_path):
    h = login(api, "reviewer")
    r = api.post("/alerts/DEMO-ALT-0004/review", json={"stage": "FIELD", "is_real_change": True,
                                                        "decision": "CONFIRMED", "comment": "built-up"}, headers=h)
    assert r.status_code == 201
    insp = login(api, "inspector")
    pkg = api.get("/alerts/DEMO-ALT-0004", headers=insp).json()
    lon, lat = pkg["centroid"]["lon"], pkg["centroid"]["lat"]
    from PIL import Image

    def img(fmt):
        b = io.BytesIO()
        Image.new("RGB", (64, 48), (120, 90, 60)).save(b, fmt)
        return b.getvalue()
    jpg = img("JPEG")
    # fake JPEG (magic bytes only) and a polyglot are refused whatever the declared Content-Type (security review 8)
    for fake in (b"\xff\xd8\xff\xe0" + b"fake-jpeg-bytes" * 10, b"MZ\x90\x00" + b"x" * 100):
        assert api.post("/alerts/DEMO-ALT-0004/inspection", headers=insp, data={"lon": str(lon), "lat": str(lat)},
                        files=[("photos", ("site.jpg", io.BytesIO(fake), "image/jpeg"))]).status_code == 415
    r = api.post("/alerts/DEMO-ALT-0004/inspection", headers=insp,
                 data={"lon": str(lon), "lat": str(lat), "finding": "STRUCTURE_PRESENT", "checklist": '{"wall": true}'},
                 files=[("photos", ("site.jpg", io.BytesIO(jpg), "image/jpeg"))])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["far_from_alert"] is False and len(body["photos"]) == 1
    url = body["photos"][0]["url"]
    got = api.get(url, headers=insp)
    assert got.status_code == 200 and got.content[:3] == b"\xff\xd8\xff"     # re-encoded JPEG
    assert Image.open(io.BytesIO(got.content)).size == (64, 48)
    # ~0.01 deg away (> 1 km): flagged
    r = api.post("/alerts/DEMO-ALT-0004/inspection", headers=insp,
                 data={"lon": str(lon + 0.01), "lat": str(lat)},
                 files=[("photos", ("far.png", io.BytesIO(img("PNG")), "application/octet-stream"))])
    assert r.status_code == 201 and r.json()["far_from_alert"] is True and r.json()["warning"]
    assert api.post("/alerts/DEMO-ALT-0004/inspection", headers=insp, data={"lon": str(lon), "lat": str(lat)},
                    files=[("photos", ("x.exe", io.BytesIO(b"MZ"), "application/octet-stream"))]).status_code == 415
    pkg = api.get("/alerts/DEMO-ALT-0004", headers=insp).json()
    assert len(pkg["inspections"]) == 2 and pkg["reviews"][0]["decision"] == "CONFIRMED"
    assert api.get("/evidence/../../etc/passwd", headers=insp).status_code == 404
    assert api.get("/evidence/DEMO-ALT-0004/..%2F..%2Fsecret", headers=insp).status_code == 404


def test_audit_chain_verifies_and_detects_tamper(api):
    v = api.get("/audit/verify", headers=login(api, "auditor")).json()
    assert v["ok"] is True and v["events"] > 10 and v["walked_from_genesis"] == v["events"]
    # Tamper detection: the table is append-only (trigger); simulate a forged row bypassing the chain trigger.
    from llw.db import engine
    with engine().begin() as c:
        c.execute(text("ALTER TABLE audit_event DISABLE TRIGGER trg_audit_chain"))
        c.execute(text("INSERT INTO audit_event(actor, entity, action, prev_hash, hash) "
                       "VALUES ('mallory', 'alert', 'STATUS', 'GENESIS', 'deadbeef')"))
        c.execute(text("ALTER TABLE audit_event ENABLE TRIGGER trg_audit_chain"))
    v = api.get("/audit/verify", headers=login(api, "auditor")).json()
    assert v["ok"] is False and v["hash_mismatch_event_ids"]


def test_dossier_pdf_and_verification(api):
    h = login(api, "officer")
    r = api.get("/alerts/DEMO-ALT-0001/dossier.pdf", headers=h)
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and len(r.content) > 20_000
    code = r.headers["X-Verification-Code"]
    v = api.get(f"/dossiers/verify/{code}", headers=h).json()
    assert v["alert_code"] == "DEMO-ALT-0001" and v["generated_by"] == "officer"
