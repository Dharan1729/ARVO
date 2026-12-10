"""Login, logout, identity."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import HTTPException
from pydantic import BaseModel, Field

from llw.api.dbutil import audit, row, user_tx
from llw.api.security import (COOKIE_NAME, Principal, current_user, issue_token, load_principal, throttle_check,
                              throttle_fail, throttle_reset, verify_password)
from llw.api.settings import api_settings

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


@router.post("/auth/login", response_model=LoginOut, summary="Username/password → JWT (also set as HttpOnly cookie)")
def login(body: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    key = f"{body.username.lower()}|{ip}"
    throttle_check(key)
    u = row("SELECT username, password_hash, roles FROM app_user WHERE lower(username) = lower(:u) AND active",
            {"u": body.username})
    ok = verify_password(body.password, u["password_hash"] if u else _DUMMY_HASH)  # constant-ish time
    if not u or not ok:
        throttle_fail(key)
        raise HTTPException(401, "invalid username or password")
    throttle_reset(key)
    p = load_principal(u["username"])
    p.client_ip, p.user_agent = ip, (request.headers.get("user-agent") or "")[:300] or None
    token, exp = issue_token(p.username, p.roles)
    with user_tx(p) as c:
        audit(c, p, "app_user", p.username, "LOGIN")
    s = api_settings()
    response.set_cookie(COOKIE_NAME, token, max_age=s.jwt_ttl_min * 60, httponly=True, samesite="lax",
                        secure=s.cookie_secure, path="/")
    return LoginOut(access_token=token, expires_at=exp, user=p.as_dict())


@router.post("/auth/logout", status_code=204, summary="Clear the session cookie")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    response.status_code = 204
    return response


@router.get("/auth/check", status_code=204, summary="Token check for reverse-proxy auth_request (e.g. /tiles)")
def auth_check(user: Principal = Depends(current_user)):
    return Response(status_code=204, headers={"X-User": user.username})


@router.get("/me", summary="Current user, roles and jurisdictions")
def me(user: Principal = Depends(current_user)):
    return user.as_dict()
