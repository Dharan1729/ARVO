"""Security-review and QA fixes: audit chain v2 under concurrency, append-only guards, hashed transition payload,
merge cycles, assignee checks, /users scope, session bootstrap, logout revocation, failed-login audit and lockout,
jurisdiction resolution by code."""
import threading

import pytest
from sqlalchemy import text

from llw.api.testing import api, login  # noqa: F401


def _db():
    from llw.db import engine
    return engine()


# ---------------------------------------------------------------- audit chain (QA B1, security 5)
def test_audit_chain_serialised_under_concurrent_inserts(api):
    """Many writers in overlapping transactions: the old trigger forked here, v2 must stay one linear chain."""
    errors: list[Exception] = []
    barrier = threading.Barrier(8)

    def writer(i: int):
        try:
            with _db().begin() as c:
                barrier.wait(timeout=10)
                for k in range(5):
                    c.execute(text("INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action) "
                                   "VALUES (:a, 'PIPELINE', 'test', :e, 'CONCURRENT')"), {"a": f"w{i}", "e": f"{i}-{k}"})
                    c.execute(text("SELECT pg_sleep(0.005)"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    v = api.get("/audit/verify", headers=login(api, "auditor")).json()
    # (an earlier module forges a second GENESIS row on purpose, so only fork/head properties are asserted here)
    assert v["forked_at_event_ids"] == [], v
    with _db().connect() as c:
        assert c.execute(text("SELECT hash FROM audit_event ORDER BY event_id DESC LIMIT 1")).scalar() == \
            v["chain_head_table_hash"]
    with _db().connect() as c:   # chain order == event_id order, v2 hashes
        r = c.execute(text("""SELECT count(*) FILTER (WHERE e.prev_hash <> p.hash), count(*) FILTER (WHERE e.hash_version <> 2)
                              FROM audit_event e JOIN LATERAL (SELECT hash FROM audit_event x WHERE x.event_id < e.event_id
                              ORDER BY x.event_id DESC LIMIT 1) p ON true WHERE e.action = 'CONCURRENT'""")).one()
    assert tuple(r) == (0, 0)


def test_v2_hash_covers_ip_user_agent_and_kind(api):
    with _db().connect() as c:
        r = c.execute(text("""SELECT hash = audit_event_hash_v2(prev_hash, event_id, at, actor, actor_kind, entity, entity_id,
                                       action, before, after, client_ip, user_agent) AS same,
                                     hash = audit_event_hash_v2(prev_hash, event_id, at, actor, actor_kind, entity, entity_id,
                                       action, before, after, '10.9.9.9'::inet, user_agent) AS same_other_ip
                              FROM audit_event WHERE hash_version = 2 ORDER BY event_id DESC LIMIT 1""")).one()
    assert r.same and not r.same_other_ip


def test_unacknowledged_fork_fails_verification(api):
    """A fork that is not a recorded legacy race row is reported (simulated by bypassing the trigger)."""
    with _db().begin() as c:
        prev = c.execute(text("SELECT prev_hash FROM audit_event ORDER BY event_id DESC LIMIT 1")).scalar()
        c.execute(text("ALTER TABLE audit_event DISABLE TRIGGER trg_audit_chain"))
        c.execute(text("""INSERT INTO audit_event(actor, entity, action, prev_hash, hash_version, hash, at)
                          VALUES ('mallory', 'alert', 'STATUS', :p, 2, 'x', now())"""), {"p": prev})
        c.execute(text("ALTER TABLE audit_event ENABLE TRIGGER trg_audit_chain"))
    v = api.get("/audit/verify", headers=login(api, "auditor")).json()
    assert v["ok"] is False and v["forked_at_event_ids"] and v["legacy_race_forks_acknowledged"] == 0


def test_append_only_guards(api):
    from sqlalchemy.exc import DBAPIError
    with _db().connect() as c:
        assert c.execute(text("SELECT count(*) FROM alert_transition")).scalar() > 0
    for sql in ("TRUNCATE audit_event", "TRUNCATE alert_transition", "UPDATE alert_transition SET comment = 'x'",
                "DELETE FROM alert_transition", "DELETE FROM audit_chain_head",
                "UPDATE audit_chain_head SET last_hash = 'x'", "DELETE FROM audit_event"):
        with pytest.raises(DBAPIError, match="append-only|maintained by"):
            with _db().begin() as c:
                c.execute(text(sql))


# ---------------------------------------------------------------- transitions
def test_reason_code_and_comment_in_hashed_payload(api):
    h = login(api, "officer")
    assert api.post("/alerts/DEMO-ALT-0002/transition", headers=h,
                    json={"to_status": "DISMISSED", "reason_code": "OTHER", "comment": "shadow of a tree"}).status_code == 200
    aud = api.get("/audit", params={"entity": "alert", "entity_id": "DEMO-ALT-0002", "action": "STATUS"},
                  headers=login(api, "auditor")).json()["items"][0]
    assert aud["after"] == {"status": "DISMISSED", "reason_code": "OTHER", "comment": "shadow of a tree"}


def test_merge_rejects_resolved_target_and_cycles(api):
    h = login(api, "officer")
    # DEMO-ALT-0002 was dismissed above → resolved target refused
    r = api.post("/alerts/DEMO-ALT-0003/transition", headers=h, json={"to_status": "MERGED", "merged_into": "DEMO-ALT-0002"})
    assert r.status_code == 409 and "DISMISSED" in r.json()["detail"]
    # cycle: force B.merged_into = A on an open alert, then try A → B
    with _db().begin() as c:
        c.execute(text("""UPDATE alert SET merged_into = (SELECT alert_id FROM alert WHERE alert_code = 'DEMO-ALT-0003')
                          WHERE alert_code = 'DEMO-ALT-0001'"""))
    r = api.post("/alerts/DEMO-ALT-0003/transition", headers=h, json={"to_status": "MERGED", "merged_into": "DEMO-ALT-0001"})
    assert r.status_code == 409 and "cycle" in r.json()["detail"]
    with _db().begin() as c:
        c.execute(text("UPDATE alert SET merged_into = NULL WHERE alert_code = 'DEMO-ALT-0001'"))


def test_assignee_must_hold_field_role_and_jurisdiction(api):
    h = login(api, "officer")
    code = "DEMO-ALT-0001"
    if api.get(f"/alerts/{code}", headers=h).json()["status"] == "NEW":
        assert api.post(f"/alerts/{code}/transition", headers=h, json={"to_status": "TRIAGED"}).status_code == 200
    for bad in ("auditor", "senior", "officer2"):   # wrong role / North alert outside officer2's DEMO South
        r = api.post(f"/alerts/{code}/transition", headers=h, json={"to_status": "ASSIGNED_FIELD", "assignee": bad})
        assert r.status_code == 422, (bad, r.text)
    r = api.post(f"/alerts/{code}/transition", headers=h, json={"to_status": "ASSIGNED_FIELD", "assignee": "inspector"})
    assert r.status_code == 200, r.text


def test_users_endpoint_desk_roles_and_scope(api):
    assert api.get("/users", headers=login(api, "inspector")).status_code == 403
    assert api.get("/users", headers=login(api, "auditor")).status_code == 403
    names = {u["username"] for u in api.get("/users", headers=login(api, "officer")).json()}
    assert names == {"inspector", "officer", "officer2"} and "admin" not in names
    north = {u["username"] for u in api.get("/users", params={"alert": "DEMO-ALT-0001"},
                                            headers=login(api, "officer")).json()}
    assert "officer2" not in north and "inspector" in north
    assert api.get("/users", params={"alert": "DEMO-ALT-0001"}, headers=login(api, "officer2")).status_code == 404


# ---------------------------------------------------------------- sessions (QA M7, security 6)
def test_new_tab_bootstraps_from_cookie_and_can_write(api):
    api.cookies.clear()
    api.post("/auth/login", json={"username": "analyst", "password": "LLW-demo-2026"})
    assert api.get("/auth/session").status_code == 400                       # custom header required
    r = api.get("/auth/session", headers={"X-LLW-Session": "1"})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    tok = r.json()["access_token"]
    api.cookies.clear()
    r = api.post("/alerts/DEMO-ALT-0003/review", json={"stage": "DESK", "comment": "from a new tab"},
                 headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 201
    assert api.get("/auth/session", headers={"X-LLW-Session": "1"}).status_code == 401   # no cookie


def test_logout_revokes_tokens_of_the_session(api):
    api.cookies.clear()
    r = api.post("/auth/login", json={"username": "reviewer", "password": "LLW-demo-2026"})
    t1 = r.json()["access_token"]
    t2 = api.get("/auth/session", headers={"X-LLW-Session": "1"}).json()["access_token"]   # second tab
    assert api.get("/me", headers={"Authorization": f"Bearer {t2}"}).status_code == 200
    api.cookies.clear()
    assert api.post("/auth/logout", headers={"Authorization": f"Bearer {t1}"}).status_code == 204
    for t in (t1, t2):
        r = api.get("/me", headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 401 and "logged out" in r.json()["detail"]


def test_failed_logins_audited_and_per_username_lockout(api, monkeypatch):
    from llw.api.settings import api_settings
    api.post("/auth/login", json={"username": "ghost-user", "password": "nope"})
    aud = api.get("/audit", params={"action": "LOGIN_FAILED"}, headers=login(api, "auditor")).json()["items"]
    assert any(e["entity_id"] == "ghost-user" and e["actor_kind"] == "ANONYMOUS" for e in aud)
    monkeypatch.setattr(api_settings(), "login_user_max_failures", 3)
    monkeypatch.setattr(api_settings(), "login_max_failures", 1000)
    for i in range(3):   # the per-IP throttle is lifted above, so only the per-username DB counter applies
        assert api.post("/auth/login", json={"username": "senior", "password": f"bad{i}"}).status_code == 401
    r = api.post("/auth/login", json={"username": "senior", "password": "LLW-demo-2026"})
    assert r.status_code == 429
    with _db().begin() as c:
        c.execute(text("DELETE FROM login_failure"))
    login(api, "senior")


def test_settings_secret_and_cookie_defaults(monkeypatch):
    from llw.api import settings as S
    monkeypatch.delenv("LLW_JWT_SECRET", raising=False)
    monkeypatch.setenv("LLW_ENV", "dev")
    S.api_settings.cache_clear()
    try:
        a = S.api_settings().jwt_secret
        S.api_settings.cache_clear()
        b = S.api_settings().jwt_secret
        assert a != b and len(a) >= 32 and "insecure" not in a          # random per process, never a constant
        assert S.api_settings().secure_cookie is False
        monkeypatch.setenv("LLW_ENV", "production")
        S.api_settings.cache_clear()
        with pytest.raises(RuntimeError, match="LLW_JWT_SECRET"):
            S.api_settings()
        monkeypatch.setenv("LLW_JWT_SECRET", "x" * 40)
        monkeypatch.setenv("LLW_DB_URL", "postgresql+psycopg://llw:llw_dev_pw@db:5432/llw")
        from llw import config
        config.settings.cache_clear()
        S.api_settings.cache_clear()
        with pytest.raises(RuntimeError, match="database password"):
            S.api_settings()
        monkeypatch.setenv("LLW_DB_URL", "postgresql+psycopg://llw:Str0ng-and-l0ng@db:5432/llw")
        config.settings.cache_clear()
        S.api_settings.cache_clear()
        assert S.api_settings().secure_cookie is True                       # production default
    finally:
        S.api_settings.cache_clear()
        from llw import config
        config.settings.cache_clear()


# ---------------------------------------------------------------- jurisdiction (security 12)
def test_jurisdiction_resolves_to_codes_not_names(api):
    from llw.api.security import load_principal
    p = load_principal("officer2")
    assert p.jur_districts == ["demo-ds"] and not p.jur_names
    sc, params = p.scope_clause("x.dc", "x.dn", "x.mc", "x.mn")
    assert "x.dn" not in sc and "x.mn" not in sc and params == {"_jd": ["demo-ds"]}


# ---------------------------------------------------------------- reverted alerts (QA B3), map payload (M2), M8
def test_reverted_alerts_flagged_filtered_and_down_ranked(api):
    with _db().begin() as c:
        c.execute(text("UPDATE alert SET candidate_state = 'TRANSIENT' WHERE alert_code = 'DEMO-ALT-0004'"))
    h = login(api, "senior")
    items = api.get("/alerts", params={"sort": "severity", "limit": 50}, headers=h).json()["items"]
    row = next(i for i in items if i["alert_code"] == "DEMO-ALT-0004")
    assert row["reverted"] is True and row["candidate_state"] == "TRANSIENT" and "inside_m2" in row
    assert items[-1]["alert_code"] == "DEMO-ALT-0004"                     # High but reverted → after live alerts
    hide = {i["alert_code"] for i in api.get("/alerts", params={"reverted": "hide"}, headers=h).json()["items"]}
    only = {i["alert_code"] for i in api.get("/alerts", params={"reverted": "only"}, headers=h).json()["items"]}
    assert "DEMO-ALT-0004" not in hide and only == {"DEMO-ALT-0004"}
    ov = api.get("/stats/overview", headers=h).json()["alerts"]
    assert ov["open_reverted"] == 1
    total_open = sum(r["n"] for r in ov["by_status"] if r["status"] not in ("DISMISSED", "MERGED", "CLOSED",
                                                                              "NO_ENCROACHMENT", "AUTHORISED_WORK"))
    assert ov["open"] == total_open - 1
    pkg = api.get("/alerts/DEMO-ALT-0004", headers=h).json()
    assert pkg["reverted"] is True
    r = api.get("/alerts/DEMO-ALT-0004/dossier.pdf", headers=login(api, "officer"))
    assert r.status_code == 200
    with _db().begin() as c:
        c.execute(text("UPDATE alert SET candidate_state = NULL WHERE alert_code = 'DEMO-ALT-0004'"))


def test_map_centroids_beyond_1000_and_cap_for_polygons(api):
    h = login(api, "senior")
    fc = api.get("/alerts", params={"format": "centroids", "limit": 5000, "open_only": True}, headers=h).json()
    assert fc["type"] == "FeatureCollection" and fc["numberMatched"] == fc["numberReturned"]
    assert all(f["geometry"]["type"] == "Point" for f in fc["features"])
    assert api.get("/alerts", params={"format": "geojson", "limit": 5000}, headers=h).status_code == 422
    assert api.get("/alerts", params={"limit": 1001}, headers=h).status_code == 422


def test_provenance_lists_model_versions(api):
    pkg = api.get("/alerts/DEMO-ALT-0001", headers=login(api, "senior")).json()
    assert "models" in pkg["provenance"] and isinstance(pkg["provenance"]["models"], list)


# ---------------------------------------------------------------- remaining security items
def test_dossier_verify_outside_jurisdiction_is_minimal(api):
    r = api.get("/alerts/DEMO-ALT-0001/dossier.pdf", headers=login(api, "officer"))     # DEMO North
    code = r.headers["X-Verification-Code"]
    full = api.get(f"/dossiers/verify/{code}", headers=login(api, "officer")).json()
    assert full["valid"] and full["alert_code"] == "DEMO-ALT-0001" and full["generated_by"] == "officer"
    mini = api.get(f"/dossiers/verify/{code}", headers=login(api, "officer2")).json()   # DEMO South only
    assert mini == {"verification_code": code, "valid": True, "pdf_sha256": full["pdf_sha256"]}


def test_chip_cache_keyed_on_resolved_alert_only(api):
    from llw.api.settings import api_settings
    h = login(api, "officer")
    cache = api_settings().cache_dir / "chips" / "DEMO-0001"
    assert api.get("/assets/DEMO-0001/observations/2026-10-21/chip.png", headers=h).status_code == 200
    before = set(cache.glob("*.png"))
    for junk in ("nope-1", "nope-2", "nope-3"):
        r = api.get("/assets/DEMO-0001/observations/2026-10-21/chip.png", params={"alert": junk}, headers=h)
        assert r.status_code == 200
    assert set(cache.glob("*.png")) == before            # unknown alert codes reuse the plain chip's cache entry


def test_ogc_links_not_double_prefixed():
    from fastapi.testclient import TestClient
    from llw.api.testing import isolated_env, login as _login
    with isolated_env():
        from llw.api.main import create_app
        with TestClient(create_app(), root_path="/api") as c:
            h = _login(c, "officer")
            links = c.get("/ogc/collections", headers=h).json()["collections"][0]["links"]
            assert all("/api/api/" not in l["href"] and "/api/ogc/" in l["href"] for l in links), links


def test_source_link_cannot_be_redecided_silently(api):
    analyst = login(api, "analyst")
    link = next(l for code in ("DEMO-0003", "DEMO-0002", "DEMO-0004")
                for l in api.get(f"/assets/{code}", headers=analyst).json()["source_links"] if l["decision"] == "PROPOSED")
    owner = next(code for code in ("DEMO-0003", "DEMO-0002", "DEMO-0004")
                 if any(l["source_record_id"] == link["source_record_id"]
                        for l in api.get(f"/assets/{code}", headers=analyst).json()["source_links"]))
    path = f"/assets/{owner}/source-links/{link['source_record_id']}/decision"
    assert api.post(path, json={"decision": "ACCEPTED"}, headers=analyst).status_code == 200
    r = api.post(path, json={"decision": "REJECTED"}, headers=analyst)
    assert r.status_code == 409
    admin = login(api, "admin")
    assert api.post(path, json={"decision": "REJECTED"}, headers=admin).status_code == 422          # needs comment
    assert api.post(path, json={"decision": "REJECTED", "comment": "wrong kunta"}, headers=admin).status_code == 200


def test_inspection_photo_cap_and_closed_alert(api):
    import io
    from llw.api.routers.alerts import MAX_PHOTOS
    insp = login(api, "inspector")
    files = [("photos", (f"p{i}.jpg", io.BytesIO(b"x"), "image/jpeg")) for i in range(MAX_PHOTOS + 1)]
    r = api.post("/alerts/DEMO-ALT-0006/inspection", headers=insp, data={"lon": "78.3", "lat": "17.5"}, files=files)
    assert r.status_code == 413
    with _db().begin() as c:
        c.execute(text("UPDATE alert SET status = 'CLOSED' WHERE alert_code = 'DEMO-ALT-0005'"))
    r = api.post("/alerts/DEMO-ALT-0005/inspection", headers=insp, data={"lon": "78.3", "lat": "17.5"})
    assert r.status_code == 409


def test_month_options_follow_the_data(api):
    r = api.get("/stats/months", headers=login(api, "officer2")).json()
    with _db().connect() as c:
        want = c.execute(text("""SELECT DISTINCT to_char(al.monitoring_month, 'YYYY-MM') FROM alert al
                                 JOIN asset a ON a.asset_id = al.asset_id WHERE a.district_code = 'DEMO-DS'
                                 ORDER BY 1 DESC""")).scalars().all()
    assert r["alert_months"] == want and r["report_months"][0] >= want[0]
    assert r["report_months"][-1] <= min(want[-1], r["observations"]["first"] or want[-1])
