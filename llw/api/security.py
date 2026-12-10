"""Authentication & authorisation.

* Passwords: scrypt (stdlib ``hashlib.scrypt``), self-describing format ``scrypt$n$r$p$salt_b64$hash_b64``.
* Tokens: compact JWT, HS256 (stdlib ``hmac``), key from ``LLW_JWT_SECRET``.
* ``current_user`` is the **single** dependency every route uses. To move to Keycloak/OIDC, replace
  ``_principal_from_token`` with OIDC token verification (JWKS, RS256) and map the IdP's role /
  jurisdiction claims onto :class:`Principal` — no route changes.
* Jurisdiction scoping: ``Principal.scope_clause`` returns a SQL fragment + params restricting rows to the
  user's districts/mandals. Each ``user_jurisdiction.admin_code`` is resolved once, at login/token use, against
  ``admin_unit``: an exact code, else a DISTRICT name, else a unique MANDAL name. Rows are then matched on
  district/mandal **codes** only, so a mandal that shares its name with a district (e.g. Sangareddy) or with a
  mandal elsewhere (e.g. Balanagar) never widens the scope. Entries that do not resolve (no admin_unit table
  loaded) fall back to an exact district-name match. ADMIN, SENIOR_VIEWER and AUDITOR are statewide.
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


def issue_token(username: str, roles: list[str], sid: str | None = None) -> tuple[str, int]:
    """New token. ``sid`` (session id) is shared by every token derived from one login (see /auth/session) so
    that logout revokes all of them; ``jti`` is unique per token."""
    import uuid
    s = api_settings()
    now = int(time.time())
    exp = now + s.jwt_ttl_min * 60
    return encode_jwt({"sub": username, "roles": roles, "iat": now, "exp": exp, "iss": s.jwt_issuer,
                       "jti": uuid.uuid4().hex, "sid": sid or uuid.uuid4().hex}, s.jwt_secret), exp


def decode_token(token: str) -> dict:
    s = api_settings()
    return decode_jwt(token, s.jwt_secret, s.jwt_issuer)


def session_revoked(sid: str | None) -> bool:
    if not sid:
        return False
    with engine().connect() as c:
        if not c.execute(text("SELECT to_regclass('revoked_session') IS NOT NULL")).scalar():
            return False
        return bool(c.execute(text("SELECT 1 FROM revoked_session WHERE sid = :s"), {"s": sid}).first())


def revoke_session(claims: dict) -> None:
    from datetime import datetime, timezone
    sid = claims.get("sid")
    if not sid:
        return
    with engine().begin() as c:
        c.execute(text("""INSERT INTO revoked_session(sid, username, expires_at) VALUES (:s, :u, :e)
                          ON CONFLICT (sid) DO NOTHING"""),
                  {"s": sid, "u": claims.get("sub"),
                   "e": datetime.fromtimestamp(int(claims.get("exp", 0)), tz=timezone.utc)})
        c.execute(text("DELETE FROM revoked_session WHERE expires_at < now() - interval '1 day'"))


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
    jur_districts: list[str] = field(default_factory=list)   # resolved admin_unit codes (lower case)
    jur_mandals: list[str] = field(default_factory=list)
    jur_names: list[str] = field(default_factory=list)       # unresolved entries → district-name fallback
    jur_mandal_parents: list[str] = field(default_factory=list)
    token_sid: str | None = None
    token_exp: int | None = None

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
        ors, params = [], {}
        if self.jur_districts:
            ors.append(f"lower({district_code}) = ANY(:_jd)")
            params["_jd"] = self.jur_districts
        if self.jur_mandals and mandal_code:
            ors.append(f"lower({mandal_code}) = ANY(:_jm)")
            params["_jm"] = self.jur_mandals
        if self.jur_names and district_name:
            ors.append(f"lower({district_name}) = ANY(:_jn)")
            params["_jn"] = self.jur_names
        return (f"({' OR '.join(ors)})" if ors else "FALSE"), params

    def district_codes_covered(self) -> set[str]:
        """Districts (lower-case codes) this principal touches, incl. the parents of its mandals."""
        return set(self.jur_districts) | set(self.jur_mandal_parents)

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
        res = resolve_jurisdictions(c, list(jur))
    p = Principal(u["username"], u["name"], list(u["roles"] or []), list(jur), u["designation"], u["department"])
    p.jur_districts, p.jur_mandals, p.jur_names, p.jur_mandal_parents = res
    return p


def resolve_jurisdictions(c, entries: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    """user_jurisdiction entries → (district codes, mandal codes, unresolved names, parent districts of mandals)."""
    if not entries:
        return [], [], [], []
    if not c.execute(text("SELECT to_regclass('admin_unit') IS NOT NULL")).scalar():
        return [], [], [e.lower() for e in entries], []
    rows_ = c.execute(text("""
        SELECT e AS raw,
               coalesce(
                 (SELECT jsonb_build_object('code', code, 'level', level, 'parent', parent_code) FROM admin_unit
                  WHERE code = e AND level IN ('DISTRICT','MANDAL')),
                 (SELECT jsonb_build_object('code', code, 'level', level, 'parent', parent_code) FROM admin_unit
                  WHERE level = 'DISTRICT' AND lower(name) = lower(e) LIMIT 1),
                 (SELECT jsonb_build_object('code', min(code), 'level', 'MANDAL', 'parent', min(parent_code))
                  FROM admin_unit WHERE level = 'MANDAL' AND lower(name) = lower(e) HAVING count(*) = 1)) AS hit
        FROM unnest(CAST(:e AS text[])) AS e"""), {"e": entries}).mappings().all()
    dist, mand, names, parents = [], [], [], []
    for r in rows_:
        h = r["hit"]
        if not h:
            names.append(r["raw"].lower())
        elif h["level"] == "DISTRICT":
            dist.append(h["code"].lower())
        else:
            mand.append(h["code"].lower())
            if h.get("parent"):
                parents.append(h["parent"].lower())
    return dist, mand, names, parents


def _token_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # Cookie auth only for safe methods (images/PDF links in the browser); mutations need the header (CSRF).
    if request.method in ("GET", "HEAD"):
        return request.cookies.get(COOKIE_NAME)
    return None


def _principal_from_token(token: str) -> Principal:
    try:
        claims = decode_token(token)
    except ValueError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"invalid token: {e}",
                            headers={"WWW-Authenticate": "Bearer"}) from e
    if session_revoked(claims.get("sid")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token: session ended (logged out)",
                            headers={"WWW-Authenticate": "Bearer"})
    p = load_principal(claims["sub"])
    if p is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "user inactive or unknown")
    p.token_sid, p.token_exp = claims.get("sid"), claims.get("exp")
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


# ----------------------------------------------------------------- per-username failures (DB, all workers)
def user_locked(username: str) -> bool:
    s = api_settings()
    with engine().connect() as c:
        if not c.execute(text("SELECT to_regclass('login_failure') IS NOT NULL")).scalar():
            return False
        return bool(c.execute(text("""SELECT 1 FROM login_failure WHERE username = lower(:u) AND failures >= :n
                                      AND window_start > now() - make_interval(secs => :w)"""),
                              {"u": username, "n": s.login_user_max_failures, "w": s.login_window_s}).first())


def user_fail(username: str, ip: str | None) -> None:
    s = api_settings()
    with engine().begin() as c:
        if not c.execute(text("SELECT to_regclass('login_failure') IS NOT NULL")).scalar():
            return
        c.execute(text("""
            INSERT INTO login_failure(username, failures, window_start, last_ip) VALUES (lower(:u), 1, now(), CAST(:ip AS inet))
            ON CONFLICT (username) DO UPDATE SET
              failures = CASE WHEN login_failure.window_start > now() - make_interval(secs => :w)
                              THEN login_failure.failures + 1 ELSE 1 END,
              window_start = CASE WHEN login_failure.window_start > now() - make_interval(secs => :w)
                                  THEN login_failure.window_start ELSE now() END,
              last_ip = EXCLUDED.last_ip"""), {"u": username[:100], "ip": ip, "w": s.login_window_s})


def user_reset(username: str) -> None:
    with engine().begin() as c:
        if c.execute(text("SELECT to_regclass('login_failure') IS NOT NULL")).scalar():
            c.execute(text("DELETE FROM login_failure WHERE username = lower(:u)"), {"u": username})
