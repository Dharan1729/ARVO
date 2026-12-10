"""API-specific settings (env vars prefixed ``LLW_``). Shared settings (DB URL, data dir) come from ``llw.config``."""
from __future__ import annotations

import logging
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from llw.config import REPO_ROOT, settings as core_settings

log = logging.getLogger("llw.api")

DEFAULT_DB_PASSWORD = "llw_dev_pw"   # docker-compose / llw.config development default; refused in production


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LLW_", env_file=REPO_ROOT / ".env", extra="ignore", env_ignore_empty=True)

    env: str = "dev"                                  # dev | production
    jwt_secret: str = ""                              # REQUIRED in production (HS256 key)
    jwt_issuer: str = "llw-api"
    jwt_ttl_min: int = 12 * 60                        # one working day
    cookie_secure: bool | None = None                 # default: True when env=production (HTTPS), else False
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_upload_mb: int = 15
    field_photo_max_distance_m: float = 100.0         # SA-4
    login_max_failures: int = 8                       # per username+IP per window (in-process)
    login_window_s: int = 300
    login_user_max_failures: int = 25                 # per username across all IPs per window (DB, all workers)
    log_json: bool = True

    @property
    def secure_cookie(self) -> bool:
        return self.env == "production" if self.cookie_secure is None else self.cookie_secure

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def data_dir(self) -> Path:
        return core_settings().data_dir

    @property
    def evidence_dir(self) -> Path:
        return self.data_dir / "evidence"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache" / "api"


@lru_cache
def api_settings() -> ApiSettings:
    s = ApiSettings()
    if not s.jwt_secret:
        if s.env == "production":
            raise RuntimeError("LLW_JWT_SECRET must be set when LLW_ENV=production")
        # random per process: tokens cannot be forged from a public constant; sessions end on restart and are not
        # shared between worker processes (set LLW_JWT_SECRET for that)
        log.warning("LLW_JWT_SECRET not set: using a random per-process development secret "
                    "(sessions end when the API restarts; set LLW_JWT_SECRET to keep them)")
        s.jwt_secret = generate_secret()
    if s.env == "production":
        if len(s.jwt_secret) < 32:
            raise RuntimeError("LLW_JWT_SECRET must be at least 32 characters in production")
        if db_password_is_default():
            raise RuntimeError("the database password is the public development default; set LLW_DB_PASSWORD "
                               "(docker compose) / LLW_DB_URL before running with LLW_ENV=production")
    return s


def db_password_is_default(url: str | None = None) -> bool:
    from sqlalchemy.engine import make_url
    try:
        pw = make_url(url or core_settings().db_url).password
    except Exception:  # noqa: BLE001
        return False
    return pw == DEFAULT_DB_PASSWORD


def generate_secret() -> str:
    return secrets.token_urlsafe(48)
