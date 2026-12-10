"""Source-link review (journey J1, FR-A5): analysts accept/reject PROPOSED registry matches. Audited.

The API only records the human decision (``decision``, ``decided_by``, ``decided_at``) on ``asset_source_link``;
the registry derives identifiers from ACCEPTED links on its next run and must preserve human decisions.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from llw.api.common import Page, asset_scope, csv_list, get_visible_asset
from llw.api.dbutil import audit, row, rows, user_tx
from llw.api.security import Principal, current_user, require_roles

router = APIRouter(tags=["registry review"])

_LINK_SQL = """
    SELECT a.asset_code, a.primary_name, a.district_name, a.mandal_name, l.source_record_id, sr.native_id,
           ds.source_id, ds.publisher, l.match_method, l.match_score::float AS match_score, l.iou::float AS iou,
           l.decision, l.decided_by, l.decided_at, to_jsonb(l) -> 'match_detail' AS match_detail
    FROM asset_source_link l JOIN asset a ON a.asset_id = l.asset_id
    JOIN source_record sr ON sr.source_record_id = l.source_record_id
    JOIN source_snapshot ss ON ss.snapshot_id = sr.snapshot_id JOIN data_source ds ON ds.source_id = ss.source_id
"""


@router.get("/source-links", summary="Registry source links for review (default: PROPOSED), jurisdiction-scoped")
def list_links(decision: str = Query("PROPOSED", description="PROPOSED,ACCEPTED,REJECTED (comma-separated)"),
               district: str | None = None, source: str | None = None, page: Page = Depends(),
               user: Principal = Depends(current_user)):
    sc, p = asset_scope(user)
    where = ["a.valid_to IS NULL", sc, "l.decision = ANY(:dec)"]
    p["dec"] = csv_list(decision)
    if district:
        where.append("(lower(a.district_code) = lower(:d) OR lower(a.district_name) = lower(:d))")
        p["d"] = district
    if source:
        where.append("ds.source_id = :src")
        p["src"] = source
    w = " AND ".join(where)
    total = row(f"SELECT count(*) AS n FROM ({_LINK_SQL} WHERE {w}) t", p)["n"]
    items = rows(f"{_LINK_SQL} WHERE {w} ORDER BY l.match_score DESC NULLS LAST, a.asset_code LIMIT :lim OFFSET :off",
                 {**p, "lim": page.limit, "off": page.offset})
    return {"total": total, "limit": page.limit, "offset": page.offset, "items": items}


class LinkDecisionIn(BaseModel):
    decision: Literal["ACCEPTED", "REJECTED"]
    comment: str | None = Field(None, max_length=2000)


@router.post("/assets/{code}/source-links/{source_record_id}/decision",
             summary="Accept / reject a proposed source match (GIS_ANALYST, ADMIN; audited)")
def decide_link(code: str, source_record_id: int, body: LinkDecisionIn,
                user: Principal = Depends(require_roles("GIS_ANALYST"))):
    a = get_visible_asset(code, user)
    if a["valid_to"] is not None:
        raise HTTPException(409, "asset is retired")
    with user_tx(user) as c:
        cur = c.execute(text("""SELECT decision, decided_by, decided_at FROM asset_source_link
                                WHERE asset_id = :a AND source_record_id = :s FOR UPDATE"""),
                        {"a": a["asset_id"], "s": source_record_id}).mappings().first()
        if not cur:
            raise HTTPException(404, "source link not found")
        if cur["decision"] != "PROPOSED" and not user.has("ADMIN"):
            raise HTTPException(409, f"link already {cur['decision']} by {cur['decided_by']}; only an ADMIN can change it")
        if cur["decision"] != "PROPOSED" and not (body.comment or "").strip():
            raise HTTPException(422, "a comment is required to change an earlier decision")
        c.execute(text("""UPDATE asset_source_link SET decision = :d, decided_by = :u, decided_at = now()
                          WHERE asset_id = :a AND source_record_id = :s"""),
                  {"d": body.decision, "u": user.username, "a": a["asset_id"], "s": source_record_id})
        audit(c, user, "asset_source_link", f"{code}:{source_record_id}", "DECISION",
              before={"decision": cur["decision"], "decided_by": cur["decided_by"]},
              after={"decision": body.decision, "comment": body.comment, "asset_code": code})
    return {"asset_code": code, "source_record_id": source_record_id, "from": cur["decision"], "to": body.decision,
            "decided_by": user.username,
            "note": "identifiers are derived from ACCEPTED links on the next registry run"}
