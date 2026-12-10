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
    """Recompute every row hash and check the chain is one unbroken linked list from GENESIS.

    * v1 rows (before migration 006) hash ``at::text``, whose rendering depends on the session TimeZone; they are
      recomputed in UTC (the server default). v2 rows use a canonical UTC form and cover every column.
    * Linking is checked by hash, not by event_id order.
    * Forks: the pre-006 trigger could fork under concurrent inserts (QA B1). Migration 006 recorded each legacy
      side row in a hash-chained REANCHOR event. A fork is accepted only if its extra child is listed there, still
      verifies against its own hash, is a leaf, and predates the re-anchor; anything else fails verification.
    * ``head_hash`` is the end of the walked chain; it is compared with ``audit_chain_head`` (truncation of the
      newest rows shows up as a mismatch there, unless the head row was also rewritten by the DB owner).
    """
    with engine().begin() as c:
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))   # one snapshot for rows + head
        c.execute(text("SET LOCAL TimeZone = 'UTC'"))
        v2 = bool(c.execute(text("SELECT to_regprocedure('audit_event_hash_v2(text,bigint,timestamptz,text,text,text,"
                                 "text,text,jsonb,jsonb,inet,text)') IS NOT NULL")).scalar())
        hv = "e.hash_version" if v2 else "1"
        v2expr = ("audit_event_hash_v2(prev_hash, event_id, at, actor, actor_kind, entity, entity_id, action, before, "
                  "after, client_ip, user_agent)") if v2 else "NULL"
        res = c.execute(text(f"""
            SELECT event_id, prev_hash, hash, {hv} AS hash_version, entity, action, after,
                   CASE WHEN {hv} = 2 THEN {v2expr}
                        ELSE encode(digest(prev_hash || coalesce(actor,'') || coalesce(entity,'') ||
                                 coalesce(entity_id,'') || coalesce(action,'') || coalesce(before::text,'') ||
                                 coalesce(after::text,'') || at::text, 'sha256'), 'hex') END AS recomputed
            FROM audit_event e ORDER BY event_id""")).mappings().all()
        head_row = c.execute(text("SELECT last_hash FROM audit_chain_head WHERE id")).scalar() \
            if c.execute(text("SELECT to_regclass('audit_chain_head') IS NOT NULL")).scalar() else None
    n = len(res)
    tampered = [r["event_id"] for r in res if r["recomputed"] != r["hash"]]
    by_hash = {r["hash"]: r for r in res}
    genesis = [r["event_id"] for r in res if r["prev_hash"] == "GENESIS"]
    dangling = [r["event_id"] for r in res if r["prev_hash"] != "GENESIS" and r["prev_hash"] not in by_hash]
    children: dict[str, list] = {}
    for r in res:
        children.setdefault(r["prev_hash"], []).append(r)
    # acknowledged legacy race side rows (only from verified REANCHOR events, only rows before the event)
    acked: dict[int, str] = {}
    anchors = []
    for r in res:
        if r["entity"] == "audit_chain" and r["action"] == "REANCHOR" and r["recomputed"] == r["hash"]:
            anchors.append(r["event_id"])
            for f in (r["after"] or {}).get("legacy_race_forks", []):
                if int(f["event_id"]) < r["event_id"]:
                    acked[int(f["event_id"])] = f["hash"]
    forks, legacy = [], []
    for h, kids in children.items():
        if len(kids) < 2 or h not in by_hash:   # several GENESIS rows are reported via genesis_rows
            continue
        extra = [k for k in kids if not (acked.get(k["event_id"]) == k["hash"] and k["hash"] not in children
                                         and k["recomputed"] == k["hash"])]
        side = [k["event_id"] for k in kids if k not in extra]
        if len(extra) <= 1:
            legacy.extend(side)
        else:
            forks.append(by_hash[h]["event_id"])
    legacy_set = set(legacy)
    # walk the main chain from GENESIS, skipping acknowledged side rows
    walked, cur, tail = 0, "GENESIS", None
    while walked <= n:
        nxt = [k for k in children.get(cur, []) if k["event_id"] not in legacy_set]
        if len(nxt) != 1:
            break
        tail = nxt[0]
        cur = tail["hash"]
        walked += 1
    head_hash = tail["hash"] if tail else None
    head_mismatch = head_row is not None and head_hash is not None and head_row != head_hash
    ok = n == 0 or (not tampered and not dangling and not forks and len(genesis) == 1
                    and walked + len(legacy_set) == n and not head_mismatch)
    return {"ok": ok, "events": n, "walked_from_genesis": walked, "genesis_rows": genesis[:10],
            "hash_mismatch_event_ids": tampered[:100], "dangling_prev_hash_event_ids": dangling[:100],
            "forked_at_event_ids": sorted(forks)[:100],
            "legacy_race_forks_acknowledged": len(legacy_set), "legacy_race_fork_event_ids": sorted(legacy_set)[:100],
            "reanchor_event_ids": anchors, "head_hash": head_hash, "chain_head_table_hash": head_row,
            "head_mismatch": head_mismatch,
            "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "note": "Detects modified or removed rows within the chain. Legacy forks from the pre-006 trigger race are "
                    "listed separately and accepted only as recorded by the hash-chained REANCHOR event. Truncation "
                    "of the newest rows is detectable against audit_chain_head and, fully, only against an "
                    "externally anchored head_hash (publish it periodically)."}


@router.get("/audit/verify", summary="Recompute the audit hash chain and report integrity")
def get_verify(user: Principal = Depends(_AUDITORS)):
    return verify_chain()


@router.get("/dossiers/verify/{code}", summary="Resolve a dossier verification code (SA-7)")
def verify_dossier(code: str, user: Principal = Depends(current_user)):
    """Anyone signed in can check that a code is genuine and compare the PDF's SHA-256; the alert, author and
    status are disclosed only to callers whose jurisdiction covers the alert (security review 10)."""
    from llw.api.common import get_visible_alert
    r = row("""SELECT at, actor, entity_id AS alert_code, after FROM audit_event
               WHERE entity = 'alert_dossier' AND after->>'verification_code' = :c ORDER BY event_id LIMIT 1""",
            {"c": code.upper()})
    if not r:
        raise HTTPException(404, "unknown verification code")
    out = {"verification_code": code.upper(), "valid": True, "pdf_sha256": r["after"].get("sha256")}
    try:
        get_visible_alert(r["alert_code"], user)
    except HTTPException:
        return out
    return {**out, "alert_code": r["alert_code"], "generated_at": r["at"], "generated_by": r["actor"],
            "status_at_export": r["after"].get("status")}
