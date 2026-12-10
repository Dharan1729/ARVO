"""Seed demo users, one per role (DEVELOPMENT ONLY — production uses Keycloak/state SSO).

    .venv/bin/python -m llw.api.seed                     # jurisdictions = districts present in `asset`
    .venv/bin/python -m llw.api.seed --districts "Sangareddy,Medchal-Malkajgiri"
    .venv/bin/python -m llw.api.seed --list

Idempotent: re-running updates roles/jurisdictions and resets passwords to the demo password.
"""
from __future__ import annotations

import argparse
import logging

from sqlalchemy import text

from llw.api.security import hash_password
from llw.api.settings import api_settings
from llw.db import engine, tx

log = logging.getLogger("llw.api.seed")

DEMO_PASSWORD = "LLW-demo-2026"
# Fallback when the registry has not been loaded yet (pilot cells C01–C05).
PILOT_DISTRICTS = ["Hyderabad", "Rangareddy", "Sangareddy", "Medchal-Malkajgiri", "Mahabubnagar", "Siddipet"]

# username, display name, designation, department, roles, scope ('all' | 'first' | 'none')
DEMO_USERS = [
    ("admin", "Nodal GIS Administrator", "State Nodal Officer", "IT", ["ADMIN"], "none"),
    ("analyst", "GIS Analyst (TGRAC cell)", "GIS Analyst", "TGRAC", ["GIS_ANALYST"], "all"),
    ("officer", "District Monitoring Officer", "Dy. Executive Engineer", "Irrigation & CAD", ["MONITORING_OFFICER"], "all"),
    ("officer2", "Monitoring Officer (single district)", "Dy. Collector", "Revenue", ["MONITORING_OFFICER"], "first"),
    ("inspector", "Field Inspector", "Assistant Engineer", "Irrigation & CAD", ["FIELD_INSPECTOR"], "all"),
    ("reviewer", "Department Reviewer", "Executive Engineer", "Irrigation & CAD", ["REVIEWER"], "all"),
    ("senior", "Senior Decision-Maker", "Secretary", "Irrigation & CAD", ["SENIOR_VIEWER"], "none"),
    ("auditor", "Auditor (read-only)", "Internal Auditor", "Finance", ["AUDITOR"], "none"),
]


def seed_users(districts: list[str] | None = None, password: str = DEMO_PASSWORD,
               scopes: dict[str, list[str]] | None = None) -> list[dict]:
    """Create/update demo users. ``scopes`` overrides jurisdictions per username."""
    with engine().connect() as c:
        if districts is None:
            districts = [r[0] for r in c.execute(text(
                "SELECT DISTINCT district_name FROM asset WHERE district_name IS NOT NULL AND valid_to IS NULL ORDER BY 1"))]
            districts = districts or PILOT_DISTRICTS
    out = []
    with tx(actor="seed") as c:
        for username, name, desig, dept, roles, scope in DEMO_USERS:
            jur = (scopes or {}).get(username)
            if jur is None:
                jur = districts if scope == "all" else districts[:1] if scope == "first" else []
            uid = c.execute(text("""
                INSERT INTO app_user(username, name, designation, department, roles, password_hash, active)
                VALUES (:u, :n, :d, :dep, :r, :p, true)
                ON CONFLICT (username) DO UPDATE SET name = EXCLUDED.name, designation = EXCLUDED.designation,
                    department = EXCLUDED.department, roles = EXCLUDED.roles, password_hash = EXCLUDED.password_hash,
                    active = true
                RETURNING user_id"""), {"u": username, "n": name, "d": desig, "dep": dept, "r": roles,
                                        "p": hash_password(password)}).scalar()
            c.execute(text("DELETE FROM user_jurisdiction WHERE user_id = :i"), {"i": uid})
            for j in jur:
                c.execute(text("INSERT INTO user_jurisdiction(user_id, admin_code) VALUES (:i, :j)"), {"i": uid, "j": j})
            c.execute(text("""INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, after)
                              VALUES ('seed', 'SYSTEM', 'app_user', :u, 'UPSERT',
                                      jsonb_build_object('roles', CAST(:r AS text[]), 'jurisdictions', CAST(:j AS text[])))"""),
                      {"u": username, "r": roles, "j": jur})
            out.append({"username": username, "roles": roles, "jurisdictions": jur})
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--districts", help="comma-separated district codes/names for scoped demo users")
    ap.add_argument("--password", default=DEMO_PASSWORD)
    ap.add_argument("--list", action="store_true", help="list users and exit")
    ap.add_argument("--force", action="store_true", help="allow seeding when LLW_ENV=production")
    a = ap.parse_args()
    if a.list:
        with engine().connect() as c:
            for r in c.execute(text("""SELECT u.username, u.roles, array_remove(array_agg(j.admin_code), NULL)
                                       FROM app_user u LEFT JOIN user_jurisdiction j USING (user_id)
                                       GROUP BY 1, 2 ORDER BY 1""")):
                print(f"{r[0]:<12} {','.join(r[1]):<22} {', '.join(r[2]) or '(statewide/none)'}")
        return
    if api_settings().env == "production" and not a.force:
        raise SystemExit("refusing to seed demo users in production (use --force if you really mean it)")
    d = [x.strip() for x in a.districts.split(",")] if a.districts else None
    for u in seed_users(d, a.password):
        print(f"{u['username']:<12} {','.join(u['roles']):<22} {', '.join(u['jurisdictions']) or '(statewide/none)'}")
    print(f"\nDemo password for all users: {a.password}   (development only)")


if __name__ == "__main__":
    main()
