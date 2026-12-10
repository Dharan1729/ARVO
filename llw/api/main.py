"""FastAPI application factory.

Run (dev):   .venv/bin/uvicorn llw.api.main:app --reload --port 8000
Run (prod):  uvicorn llw.api.main:app --host 0.0.0.0 --port 8000 --workers 2 --proxy-headers --root-path /api
"""
from __future__ import annotations

import json
import logging
import sys
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from llw.api.routers import alerts, assets, audit, auth, evidence, maplayers, ogc, reconcile, reports, stats
from llw.api.settings import api_settings
from llw.db import code_version, engine

log = logging.getLogger("llw.api")
access_log = logging.getLogger("llw.api.access")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"), "level": record.levelname, "logger": record.name,
               "msg": record.getMessage()}
        out.update(getattr(record, "extra_fields", {}))
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def _setup_logging(as_json: bool) -> None:
    root = logging.getLogger("llw")
    if any(getattr(h, "_llw", False) for h in root.handlers):
        return
    h = logging.StreamHandler(sys.stdout)
    h._llw = True  # type: ignore[attr-defined]
    h.setFormatter(JsonFormatter() if as_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(h)
    root.setLevel(logging.INFO)
    root.propagate = False


DESCRIPTION = """
Satellite change-surveillance & case management for protected waterbodies (Telangana).

**All alerts are suspected changes — not legal determinations.**

Auth: `POST /auth/login` → Bearer JWT (also set as an HttpOnly cookie for browser image/PDF links).
Roles: ADMIN, GIS_ANALYST, MONITORING_OFFICER, FIELD_INSPECTOR, REVIEWER, SENIOR_VIEWER, AUDITOR.
Data is scoped to the user's jurisdiction (districts/mandals) except for ADMIN, SENIOR_VIEWER and AUDITOR.
"""


def create_app() -> FastAPI:
    s = api_settings()
    _setup_logging(s.log_json)
    app = FastAPI(title="Lake & Land Watch API", version="0.1.0", description=DESCRIPTION,
                  openapi_tags=[{"name": n} for n in ("auth", "alerts", "assets", "stats", "reports", "audit",
                                                      "evidence", "ogc", "system")])
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_list, allow_credentials=True,
                       allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "X-LLW-Session"],
                       expose_headers=["X-Request-ID", "X-Verification-Code", "Content-Disposition"])

    @app.middleware("http")
    async def timing(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        t0 = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            ms = (time.perf_counter() - t0) * 1000
            access_log.info("request", extra={"extra_fields": {
                "rid": rid, "method": request.method, "path": request.url.path, "status": status,
                "ms": round(ms, 1), "user": getattr(request.state, "user", None),
                "ip": request.client.host if request.client else None}})
        response.headers["X-Request-ID"] = rid
        response.headers["Server-Timing"] = f"app;dur={ms:.1f}"
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "internal server error"}, status_code=500)

    for r in (auth.router, alerts.router, assets.router, stats.router, reports.router, audit.router,
              evidence.router, maplayers.router, ogc.router, reconcile.router):
        app.include_router(r)

    cv = code_version()

    @app.get("/health", tags=["system"], summary="Liveness + DB connectivity + data freshness")
    def health():
        out = {"status": "ok", "version": app.version, "code_version": cv}
        try:
            with engine().connect() as c:
                c.execute(text("SELECT 1"))
                r = c.execute(text("""SELECT (SELECT count(*) FROM asset WHERE valid_to IS NULL) AS assets,
                                             (SELECT count(*) FROM alert) AS alerts,
                                             (SELECT max(obs_date)::text FROM cell_observation) AS latest_cell_obs,
                                             (SELECT max(monitoring_month)::text FROM alert) AS latest_alert_month"""
                                      )).mappings().first()
            out["db"] = "ok"
            out["data"] = dict(r)
        except Exception as e:  # noqa: BLE001
            out.update(status="degraded", db=f"error: {type(e).__name__}")
        return JSONResponse(out, status_code=200 if out["status"] == "ok" else 503)

    return app


app = create_app()
