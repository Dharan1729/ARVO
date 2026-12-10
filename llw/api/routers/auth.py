"""Login, logout, session bootstrap, identity."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.exceptions import HTTPException
from pydantic import BaseModel, Field

from llw.api.dbutil import _valid_ip, audit, row, user_tx
from llw.api.security import (COOKIE_NAME, Principal, current_user, decode_token, issue_token, load_principal,
                              revoke_session, session_revoked, throttle_check, throttle_fail, throttle_reset,
                              user_fail, user_locked, user_reset, verify_password)
from llw.api.settings import api_settings
from llw.db import tx

router = APIRouter(tags=["auth"])
_DUMMY_HASH = "scrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class LoginOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: int
    user: dict


def _client(request: Request) -> tuple[str, str | None]:
    ip = request.client.host if request.client else "?"
    return ip, (request.headers.get("user-agent") or "")[:300] or None


def _audit_login_failed(username: str, ip: str, ua: str | None, reason: str) -> None:
    from types import SimpleNamespace
    who = SimpleNamespace(username=username[:100], client_ip=ip if _valid_ip(ip) else None, user_agent=ua)
    with tx(actor=who.username) as c:
        audit(c, who, "app_user", who.username, "LOGIN_FAILED", after={"reason": reason}, actor_kind="ANONYMOUS")


def _set_cookie(response: Response, token: str) -> None:
    s = api_settings()
    response.set_cookie(COOKIE_NAME, token, max_age=s.jwt_ttl_min * 60, httponly=True, samesite="lax",
                        secure=s.secure_cookie, path="/")


@router.post("/auth/login", response_model=LoginOut, summary="Username/password → JWT (also set as HttpOnly cookie)")
def login(body: LoginIn, request: Request, response: Response):
    ip, ua = _client(request)
    key = f"{body.username.lower()}|{ip}"
    throttle_check(key)                     # per username+IP, in-process
    if user_locked(body.username):          # per username across all IPs and workers (DB)
        raise HTTPException(429, "too many failed logins; try again later")
    u = row("SELECT username, password_hash, roles FROM app_user WHERE lower(username) = lower(:u) AND active",
            {"u": body.username})
    ok = verify_password(body.password, u["password_hash"] if u else _DUMMY_HASH)  # constant-ish time
    if not u or not ok:
        throttle_fail(key)
        user_fail(body.username, ip if _valid_ip(ip) else None)
        _audit_login_failed(body.username, ip, ua, "BAD_CREDENTIALS")
        raise HTTPException(401, "invalid username or password")
    throttle_reset(key)
    user_reset(u["username"])
    p = load_principal(u["username"])
    p.client_ip, p.user_agent = ip, ua
    token, exp = issue_token(p.username, p.roles)
    with user_tx(p) as c:
        audit(c, p, "app_user", p.username, "LOGIN")
    _set_cookie(response, token)
    return LoginOut(access_token=token, expires_at=exp, user=p.as_dict())


@router.get("/auth/session", response_model=LoginOut,
            summary="Bootstrap a new tab from the HttpOnly session cookie: returns a fresh bearer token")
def session(request: Request, response: Response, x_llw_session: str | None = Header(None)):
    """CSRF notes: GET with the SameSite=Lax cookie; the custom ``X-LLW-Session`` header forces a CORS preflight
    for any cross-origin caller, and CORS never lets another origin read the token. The new token shares the
    cookie's session id, so logout in any tab revokes both."""
    if x_llw_session != "1":
        raise HTTPException(400, "X-LLW-Session: 1 header required")
    tok = request.cookies.get(COOKIE_NAME)
    if not tok:
        raise HTTPException(401, "no session")
    try:
        claims = decode_token(tok)
    except ValueError as e:
        raise HTTPException(401, f"invalid session: {e}") from e
    if session_revoked(claims.get("sid")):
        raise HTTPException(401, "session ended (logged out)")
    p = load_principal(claims["sub"])
    if p is None:
        raise HTTPException(401, "user inactive or unknown")
    token, exp = issue_token(p.username, p.roles, sid=claims.get("sid"))
    response.headers["Cache-Control"] = "no-store"
    return LoginOut(access_token=token, expires_at=exp, user=p.as_dict())


@router.post("/auth/logout", status_code=204, summary="End the session: revoke its tokens server-side, clear the cookie")
def logout(request: Request, response: Response):
    for tok in (request.headers.get("authorization", "")[7:].strip() or None, request.cookies.get(COOKIE_NAME)):
        if not tok:
            continue
        try:
            revoke_session(decode_token(tok))
        except ValueError:
            pass
    response.delete_cookie(COOKIE_NAME, path="/")
    response.status_code = 204
    return response


@router.get("/auth/check", status_code=204, summary="Token check for reverse-proxy auth_request (e.g. /tiles)")
def auth_check(user: Principal = Depends(current_user)):
    return Response(status_code=204, headers={"X-User": user.username})


@router.get("/me", summary="Current user, roles and jurisdictions")
def me(user: Principal = Depends(current_user)):
    return user.as_dict()
