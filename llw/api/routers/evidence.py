"""Authenticated access to evidence files under ``data/evidence/{alert_code}/...``.

Visibility follows the alert's jurisdiction. Path traversal is rejected. Browsers authenticate image/PDF
requests with the HttpOnly session cookie (GET only).
"""
from __future__ import annotations

import mimetypes

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from llw.api.common import get_visible_alert
from llw.api.security import Principal, current_user
from llw.api.settings import api_settings

router = APIRouter(tags=["evidence"])


@router.get("/evidence/{path:path}", summary="Evidence file (chips, field photos) — jurisdiction-checked")
def get_evidence(path: str, user: Principal = Depends(current_user)):
    root = api_settings().evidence_dir.resolve()
    target = (root / path).resolve()
    try:
        rel = target.relative_to(root)
    except ValueError as e:
        raise HTTPException(404, "not found") from e
    if len(rel.parts) < 2:
        raise HTTPException(404, "not found")
    get_visible_alert(rel.parts[0], user)          # 404 if the alert is outside the user's jurisdiction
    if not target.is_file():
        raise HTTPException(404, "not found")
    media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media, headers={"Cache-Control": "private, max-age=3600",
                                                           "X-Content-Type-Options": "nosniff"})
