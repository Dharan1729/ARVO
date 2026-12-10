"""Public demo: leave exactly one active account, a read-only viewer.

Run after ``python -m llw.api.dev_fixtures`` inside the demo container (see entrypoint.sh). It

* deactivates every other account and replaces its password hash with a random one, so the published development
  password (``LLW-demo-2026``) opens nothing, and
* creates or updates ``$DEMO_USER`` (default ``demo``) with roles SENIOR_VIEWER + AUDITOR: statewide read access to
  the queue, map, evidence, overview, reports and audit log, and no lifecycle, review, inspection or link-decision
  rights (none of those endpoints accept these roles).

Refuses to run against a database that holds anything other than synthetic ``DEMO-*`` assets.
"""
from __future__ import annotations

import os
import secrets

from sqlalchemy import text

from llw.api.security import hash_password
from llw.db import engine, tx

ROLES = ["SENIOR_VIEWER", "AUDITOR"]


def main() -> None:
    user = os.environ.get("DEMO_USER", "demo")
    password = os.environ.get("DEMO_PASSWORD", "arvo-demo")
    with engine().connect() as c:
        real = c.execute(text("SELECT count(*) FROM asset WHERE asset_code NOT LIKE 'DEMO-%'")).scalar()
    if real:
        raise SystemExit(f"refusing: database holds {real} non-synthetic assets; the public demo must be DEMO-* only")
    with tx(actor="demo-setup") as c:
        others = c.execute(text("SELECT username FROM app_user WHERE username <> :u"), {"u": user}).scalars().all()
        for name in others:
            c.execute(text("UPDATE app_user SET active = false, password_hash = :p WHERE username = :u"),
                      {"p": hash_password(secrets.token_urlsafe(32)), "u": name})
        c.execute(text("""
            INSERT INTO app_user(username, name, designation, department, roles, password_hash, active)
            VALUES (:u, 'Public demo (read-only)', 'Demo viewer', 'Demo', :r, :p, true)
            ON CONFLICT (username) DO UPDATE SET roles = EXCLUDED.roles, password_hash = EXCLUDED.password_hash,
                active = true, name = EXCLUDED.name"""), {"u": user, "r": ROLES, "p": hash_password(password)})
        c.execute(text("DELETE FROM user_jurisdiction WHERE user_id = (SELECT user_id FROM app_user WHERE username = :u)"),
                  {"u": user})
        c.execute(text("""INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, after)
                          VALUES ('demo-setup', 'SYSTEM', 'app_user', :u, 'UPSERT',
                                  jsonb_build_object('roles', CAST(:r AS text[]), 'deactivated', CAST(:o AS text[])))"""),
                  {"u": user, "r": ROLES, "o": others})
    print(f"[demo] active account: {user} ({', '.join(ROLES)}); deactivated: {', '.join(others) or '-'}")


if __name__ == "__main__":
    main()
