"""API-specific settings (env vars prefixed ``LLW_``). Shared settings (DB URL, data dir) come from ``llw.config``."""
from __future__ import annotations

import logging
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from llw.config import REPO_ROOT, settings as core_settings

log = logging.getLogger("llw.api")

_DEV_SECRET = "llw-dev-insecure-secret-change-me"


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LLW_", env_file=REPO_ROOT / ".env", extra="ignore")

    env: str = "dev"                                  # dev | production
    jwt_secret: str = ""                              # REQUIRED in production (HS256 key)
    jwt_issuer: str = "llw-api"
    jwt_ttl_min: int = 12 * 60                        # one working day
    cookie_secure: bool = False                       # True behind TLS
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_upload_mb: int = 15
    field_photo_max_distance_m: float = 100.0         # SA-4
    login_max_failures: int = 8                       # per username+IP per window
    login_window_s: int = 300
    log_json: bool = True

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
        log.warning("LLW_JWT_SECRET not set — using the insecure development secret")
        s.jwt_secret = _DEV_SECRET
    if s.env == "production" and len(s.jwt_secret) < 32:
        raise RuntimeError("LLW_JWT_SECRET must be at least 32 characters in production")
    return s


def generate_secret() -> str:
    return secrets.token_urlsafe(48)
