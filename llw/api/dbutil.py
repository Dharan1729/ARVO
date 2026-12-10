"""Thin SQL helpers for the API (SQLAlchemy Core + raw PostGIS SQL)."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import text
from sqlalchemy.engine import Connection

from llw.db import engine, tx


def rows(sql: str, params: dict | None = None, conn: Connection | None = None) -> list[dict]:
    if conn is not None:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings()]
    with engine().connect() as c:
        return [dict(r) for r in c.execute(text(sql), params or {}).mappings()]


def row(sql: str, params: dict | None = None, conn: Connection | None = None) -> dict | None:
    r = rows(sql, params, conn)
    return r[0] if r else None


def scalar(sql: str, params: dict | None = None, conn: Connection | None = None) -> Any:
    if conn is not None:
        return conn.execute(text(sql), params or {}).scalar()
    with engine().connect() as c:
        return c.execute(text(sql), params or {}).scalar()


@contextmanager
def user_tx(user) -> Iterator[Connection]:
    """Write transaction attributed to ``user``: DB audit triggers record actor, client IP and user agent."""
    with tx(actor=user.username) as c:
        if _valid_ip(getattr(user, "client_ip", None)):
            c.execute(text("SELECT set_config('llw.client_ip', :v, true)"), {"v": user.client_ip})
        if getattr(user, "user_agent", None):
            c.execute(text("SELECT set_config('llw.user_agent', :v, true)"), {"v": user.user_agent})
        yield c


def audit(conn: Connection, user, entity: str, entity_id: str, action: str,
          before: dict | None = None, after: dict | None = None, actor_kind: str = "USER") -> None:
    """Append an explicit audit event (hash-chained by the DB trigger)."""
    ip = getattr(user, "client_ip", None)
    conn.execute(text(
        "INSERT INTO audit_event(actor, actor_kind, entity, entity_id, action, before, after, client_ip, user_agent) "
        "VALUES (:a, :k, :e, :i, :act, CAST(:b AS jsonb), CAST(:af AS jsonb), CAST(:ip AS inet), :ua)"),
        {"a": getattr(user, "username", str(user)), "k": actor_kind, "e": entity, "i": entity_id, "act": action,
         "b": json.dumps(before, default=str) if before is not None else None,
         "af": json.dumps(after, default=str) if after is not None else None,
         "ip": ip if _valid_ip(ip) else None, "ua": getattr(user, "user_agent", None)})


def _valid_ip(ip: str | None) -> bool:
    if not ip:
        return False
    import ipaddress
    try:
        ipaddress.ip_address(ip)
        return True
    except ValueError:
        return False
