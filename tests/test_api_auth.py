"""API: authentication, role enforcement, jurisdiction scoping (runs against synthetic DEMO fixtures in llw_test)."""
import time

from llw.api.security import decode_jwt, encode_jwt, hash_password, verify_password
from llw.api.testing import api, login  # noqa: F401  (pytest fixture)


def test_password_hash_roundtrip():
    h = hash_password("s3cret!")
    assert h.startswith("scrypt$") and verify_password("s3cret!", h)
    assert not verify_password("wrong", h) and not verify_password("x", None) and not verify_password("x", "garbage")


def test_jwt_signature_and_expiry():
    tok = encode_jwt({"sub": "a", "exp": time.time() + 60}, "k1")
    assert decode_jwt(tok, "k1")["sub"] == "a"
    for bad in (lambda: decode_jwt(tok, "k2"),
                lambda: decode_jwt(encode_jwt({"sub": "a", "exp": time.time() - 1}, "k1"), "k1"),
                lambda: decode_jwt(tok[:-2] + "xx", "k1")):
        try:
            bad()
            raise AssertionError("expected ValueError")
        except ValueError:
            pass


def test_health(api):
    r = api.get("/health")
    assert r.status_code == 200 and r.json()["db"] == "ok"
    assert "X-Request-ID" in r.headers and "Server-Timing" in r.headers


def test_login_and_me(api):
    assert api.post("/auth/login", json={"username": "officer", "password": "nope"}).status_code == 401
    assert api.post("/auth/login", json={"username": "ghost", "password": "nope"}).status_code == 401
    h = login(api, "officer")
    me = api.get("/me", headers=h).json()
    assert me["roles"] == ["MONITORING_OFFICER"] and not me["statewide"]
    assert set(me["jurisdictions"]) == {"DEMO North", "DEMO South"}


def test_unauthenticated_and_tampered(api):
    assert api.get("/alerts").status_code == 401
    assert api.get("/alerts", headers={"Authorization": "Bearer abc.def.ghi"}).status_code == 401
    h = login(api, "officer")
    tok = h["Authorization"].split()[1]
    head, payload, sig = tok.split(".")
    import base64
    import json
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["sub"] = "admin"
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    assert api.get("/me", headers={"Authorization": f"Bearer {head}.{forged}.{sig}"}).status_code == 401


def test_cookie_auth_only_for_safe_methods(api):
    r = api.post("/auth/login", json={"username": "officer", "password": "LLW-demo-2026"})
    assert "llw_token" in r.cookies or "llw_token" in api.cookies
    assert api.get("/me").status_code == 200                      # cookie works for GET (images, PDFs)
    r = api.post("/alerts/DEMO-ALT-0001/transition", json={"to_status": "TRIAGED"})
    assert r.status_code == 401                                   # but never for mutations (CSRF)
    api.cookies.clear()


def test_role_enforcement(api):
    assert api.get("/audit", headers=login(api, "officer")).status_code == 403
    assert api.get("/audit", headers=login(api, "auditor")).status_code == 200
    assert api.get("/audit/verify", headers=login(api, "admin")).status_code == 200
    senior = login(api, "senior")
    assert api.post("/alerts/DEMO-ALT-0001/review", json={"stage": "DESK"}, headers=senior).status_code == 403
    assert api.post("/alerts/DEMO-ALT-0001/transition", json={"to_status": "TRIAGED"}, headers=senior).status_code == 403
    auditor = login(api, "auditor")
    assert api.post("/alerts/DEMO-ALT-0001/inspection", data={"lon": "78.3", "lat": "17.5"},
                    headers=auditor).status_code == 403


def test_jurisdiction_scoping(api):
    south = login(api, "officer2")                                # DEMO South only
    codes = {a["alert_code"] for a in api.get("/alerts", headers=south).json()["items"]}
    assert codes == {"DEMO-ALT-0002", "DEMO-ALT-0004", "DEMO-ALT-0006"}
    assert all(a["district"] == "DEMO South" for a in api.get("/alerts", headers=south).json()["items"])
    assert api.get("/alerts/DEMO-ALT-0001", headers=south).status_code == 404    # North: invisible, not 403
    assert api.get("/assets/DEMO-0001", headers=south).status_code == 404
    assert api.get("/evidence/DEMO-ALT-0001/chip_after_2026-10-21.png", headers=south).status_code == 404
    assert api.post("/alerts/DEMO-ALT-0001/transition", json={"to_status": "TRIAGED"}, headers=south).status_code == 404
    assets = api.get("/assets", headers=south).json()
    assert assets["total"] == 3 and all(a["district_name"] == "DEMO South" for a in assets["items"])
    ov = api.get("/stats/overview", headers=south).json()
    assert ov["alerts"]["total"] == 3
    senior = login(api, "senior")                                 # statewide
    assert api.get("/alerts", headers=senior).json()["total"] == 6
    assert api.get("/stats/overview", headers=senior).json()["alerts"]["total"] == 6
