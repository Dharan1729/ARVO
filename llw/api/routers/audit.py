"""Audit trail (SA-2) and hash-chain verification; dossier verification codes (SA-7)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text

from llw.api.dbutil import row, rows
from llw.api.security import Principal, current_user, require_roles
from llw.db import engine

router = APIRouter(tags=["audit"])
_AUDITORS = require_roles("AUDITOR")


@router.get("/audit", summary="Audit events (AUDITOR/ADMIN). entity=alert accepts an alert_code or alert_id")
def get_audit(entity: str | None = None, entity_id: str | None = None, actor: str | None = None,
              action: str | None = None, since: dt.datetime | None = None,
              limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0),
              user: Principal = Depends(_AUDITORS)):
    where, p = ["TRUE"], {"lim": limit, "off": offset}
    if entity == "alert" and entity_id:
        al = row("SELECT alert_id::text AS id, alert_code FROM alert WHERE alert_code = :v OR alert_id::text = :v",
                 {"v": entity_id})
        if al:  # full alert history: status trigger rows + reviews, inspections, dossier exports referencing it
            where.append("((entity = 'alert' AND entity_id = :aid) OR (entity = 'alert_dossier' AND entity_id = :acode)"
                         " OR after->>'alert_code' = :acode)")
            p.update(aid=al["id"], acode=al["alert_code"])
        else:
            where.append("entity = 'alert' AND entity_id = :eid")
            p["eid"] = entity_id
    else:
        if entity:
            where.append("entity = :entity")
            p["entity"] = entity
        if entity_id:
            where.append("entity_id = :eid")
            p["eid"] = entity_id
    if actor:
        where.append("actor = :actor")
        p["actor"] = actor
    if action:
        where.append("action = :action")
        p["action"] = action
    if since:
        where.append("at >= :since")
        p["since"] = since
    w = " AND ".join(where)
    total = row(f"SELECT count(*) AS n FROM audit_event WHERE {w}", p)["n"]
    items = rows(f"""SELECT e.event_id, e.at, e.actor, e.actor_kind, e.entity, e.entity_id, e.action, e.before, e.after,
                            host(e.client_ip) AS client_ip, e.user_agent, e.prev_hash, e.hash,
                            CASE WHEN e.entity = 'alert' THEN (SELECT alert_code FROM alert WHERE alert_id::text = e.entity_id)
                            END AS alert_code
                     FROM audit_event e WHERE {w} ORDER BY e.event_id DESC LIMIT :lim OFFSET :off""", p)
    return {"total": total, "limit": limit, "offset": offset, "items": items}


def verify_chain() -> dict:
    """Recompute every row hash and check the chain is a single unbroken linked list from GENESIS.

    The trigger hashes ``at::text``, whose rendering depends on the session TimeZone; we recompute in UTC
    (the server default). Linking is checked by hash, not by event_id order, so concurrent inserts are fine.
    """
    with engine().begin() as c:
        c.execute(text("SET LOCAL TimeZone = 'UTC'"))
        res = c.execute(text("""
            SELECT event_id, prev_hash, hash,
                   encode(digest(prev_hash || coalesce(actor,'') || coalesce(entity,'') || coalesce(entity_id,'') ||
                                 coalesce(action,'') || coalesce(before::text,'') || coalesce(after::text,'') ||
                                 at::text, 'sha256'), 'hex') AS recomputed
            FROM audit_event ORDER BY event_id""")).mappings().all()
    n = len(res)
    tampered = [r["event_id"] for r in res if r["recomputed"] != r["hash"]]
    hashes = {r["hash"]: r["event_id"] for r in res}
    genesis = [r["event_id"] for r in res if r["prev_hash"] == "GENESIS"]
    dangling = [r["event_id"] for r in res if r["prev_hash"] != "GENESIS" and r["prev_hash"] not in hashes]
    ref_count: dict[str, int] = {}
    for r in res:
        ref_count[r["prev_hash"]] = ref_count.get(r["prev_hash"], 0) + 1
    forks = sorted(hashes[h] for h, k in ref_count.items() if k > 1 and h in hashes)
    # walk from genesis
    nxt = {r["prev_hash"]: r for r in res}
    walked, cur = 0, "GENESIS"
    while cur in nxt and walked <= n:
        cur = nxt[cur]["hash"]
        walked += 1
    ok = n == 0 or (not tampered and not dangling and not forks and len(genesis) == 1 and walked == n)
    return {"ok": ok, "events": n, "walked_from_genesis": walked, "genesis_rows": genesis[:10],
            "hash_mismatch_event_ids": tampered[:100], "dangling_prev_hash_event_ids": dangling[:100],
            "forked_at_event_ids": forks[:100], "head_hash": res[-1]["hash"] if res else None,
            "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "note": "Detects modified or removed rows within the chain; truncation of the newest rows is only "
                    "detectable against an externally anchored head_hash (publish it periodically)."}


@router.get("/audit/verify", summary="Recompute the audit hash chain and report integrity")
def get_verify(user: Principal = Depends(_AUDITORS)):
    return verify_chain()


@router.get("/dossiers/verify/{code}", summary="Resolve a dossier verification code (SA-7)")
def verify_dossier(code: str, user: Principal = Depends(current_user)):
    r = row("""SELECT at, actor, entity_id AS alert_code, after FROM audit_event
               WHERE entity = 'alert_dossier' AND after->>'verification_code' = :c ORDER BY event_id LIMIT 1""",
            {"c": code.upper()})
    if not r:
        raise HTTPException(404, "unknown verification code")
    return {"verification_code": code.upper(), "alert_code": r["alert_code"], "generated_at": r["at"],
            "generated_by": r["actor"], "pdf_sha256": r["after"].get("sha256"), "status_at_export": r["after"].get("status")}
