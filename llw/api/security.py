"""Authentication & authorisation.

* Passwords: scrypt (stdlib ``hashlib.scrypt``), self-describing format ``scrypt$n$r$p$salt_b64$hash_b64``.
* Tokens: compact JWT, HS256 (stdlib ``hmac``), key from ``LLW_JWT_SECRET``.
* ``current_user`` is the **single** dependency every route uses. To move to Keycloak/OIDC, replace
  ``_principal_from_token`` with OIDC token verification (JWKS, RS256) and map the IdP's role /
  jurisdiction claims onto :class:`Principal` — no route changes.
* Jurisdiction scoping: ``Principal.scope_clause`` returns a SQL fragment + params restricting rows to the
  user's districts/mandals (codes or names, case-insensitive). ADMIN, SENIOR_VIEWER and AUDITOR are statewide.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import text

from llw.api.settings import api_settings
from llw.db import engine

ROLES = ("ADMIN", "GIS_ANALYST", "MONITORING_OFFICER", "FIELD_INSPECTOR", "REVIEWER", "SENIOR_VIEWER", "AUDITOR")
STATEWIDE_ROLES = {"ADMIN", "SENIOR_VIEWER", "AUDITOR"}
COOKIE_NAME = "llw_token"

# ----------------------------------------------------------------- passwords
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(_SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
                                          base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(hash_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


# ----------------------------------------------------------------- JWT (HS256)
def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64url_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def encode_jwt(claims: dict, secret: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(json.dumps(claims, separators=(",", ":"), default=str).encode())
    sig = hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(sig)}"


def decode_jwt(token: str, secret: str, issuer: str | None = None) -> dict:
    try:
        header_b64, payload_b64, sig_b64 = token.split(".")
        header = json.loads(_b64url_dec(header_b64))
    except Exception as e:  # noqa: BLE001
        raise ValueError("malformed token") from e
    if header.get("alg") != "HS256":
        raise ValueError("unsupported alg")
    expected = hmac.new(secret.encode(), f"{header_b64}.{payload_b64}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _b64url_dec(sig_b64)):
        raise ValueError("bad signature")
    claims = json.loads(_b64url_dec(payload_b64))
    if claims.get("exp", 0) < time.time():
        raise ValueError("expired")
    if issuer and claims.get("iss") != issuer:
        raise ValueError("bad issuer")
    return claims


def issue_token(username: str, roles: list[str]) -> tuple[str, int]:
    s = api_settings()
    now = int(time.time())
    exp = now + s.jwt_ttl_min * 60
    return encode_jwt({"sub": username, "roles": roles, "iat": now, "exp": exp, "iss": s.jwt_issuer},
                      s.jwt_secret), exp


# ----------------------------------------------------------------- principal
@dataclass
class Principal:
    username: str
    name: str | None
    roles: list[str]
    jurisdictions: list[str] = field(default_factory=list)
    designation: str | None = None
    department: str | None = None
    client_ip: str | None = None
    user_agent: str | None = None

    @property
    def statewide(self) -> bool:
        return bool(STATEWIDE_ROLES & set(self.roles))

    def has(self, *roles: str) -> bool:
        return bool(set(roles) & set(self.roles))

    def scope_clause(self, district_code: str, district_name: str | None = None,
                     mandal_code: str | None = None, mandal_name: str | None = None) -> tuple[str, dict]:
        """SQL predicate restricting rows to the user's jurisdiction (``TRUE`` for statewide roles)."""
        if self.statewide:
            return "TRUE", {}
        cols = [c for c in (district_code, district_name, mandal_code, mandal_name) if c]
        ors = " OR ".join(f"lower({c}) = ANY(:_jur)" for c in cols)
        return f"({ors})", {"_jur": [j.lower() for j in self.jurisdictions]}

    def as_dict(self) -> dict:
        return {"username": self.username, "name": self.name, "roles": self.roles,
                "jurisdictions": self.jurisdictions, "statewide": self.statewide,
                "designation": self.designation, "department": self.department}


def load_principal(username: str) -> Principal | None:
    with engine().connect() as c:
        u = c.execute(text("SELECT user_id, username, name, designation, department, roles FROM app_user "
                           "WHERE username = :u AND active"), {"u": username}).mappings().first()
        if not u:
            return None
        jur = c.execute(text("SELECT admin_code FROM user_jurisdiction WHERE user_id = :i ORDER BY 1"),
                        {"i": u["user_id"]}).scalars().all()
    return Principal(u["username"], u["name"], list(u["roles"] or []), list(jur), u["designation"], u["department"])


def _token_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # Cookie auth only for safe methods (images/PDF links in the browser); mutations need the header (CSRF).
    if request.method in ("GET", "HEAD"):
        return request.cookies.get(COOKIE_NAME)
    return None


def _principal_from_token(token: str) -> Principal:
    s = api_settings()
    try:
        claims = decode_jwt(token, s.jwt_secret, s.jwt_issuer)
    except ValueError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"invalid token: {e}",
                            headers={"WWW-Authenticate": "Bearer"}) from e
    p = load_principal(claims["sub"])
    if p is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "user inactive or unknown")
    return p


def current_user(request: Request) -> Principal:
    """The one authentication dependency. Swap the internals for OIDC; routes stay unchanged."""
    token = _token_from_request(request)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required",
                            headers={"WWW-Authenticate": "Bearer"})
    p = _principal_from_token(token)
    p.client_ip = request.client.host if request.client else None
    p.user_agent = (request.headers.get("user-agent") or "")[:300] or None
    request.state.user = p.username
    return p


def require_roles(*roles: str):
    """Dependency factory: 403 unless the user holds one of ``roles`` (ADMIN always passes)."""
    def dep(user: Principal = Depends(current_user)) -> Principal:
        if not user.has("ADMIN", *roles):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires one of roles: {', '.join(roles)}")
        return user
    return dep


# ----------------------------------------------------------------- login throttle (per process)
_failures: dict[str, list[float]] = {}


def throttle_check(key: str) -> None:
    s = api_settings()
    now = time.time()
    hits = [t for t in _failures.get(key, []) if now - t < s.login_window_s]
    _failures[key] = hits
    if len(hits) >= s.login_max_failures:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed logins; try again later")


def throttle_fail(key: str) -> None:
    _failures.setdefault(key, []).append(time.time())


def throttle_reset(key: str) -> None:
    _failures.pop(key, None)
