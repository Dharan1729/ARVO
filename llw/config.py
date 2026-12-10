"""Central configuration. Every component reads settings from here (env vars prefixed LLW_)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LLW_", env_file=REPO_ROOT / ".env", extra="ignore")

    # Database
    db_url: str = "postgresql+psycopg://llw:llw_dev_pw@localhost:5433/llw"

    # Storage: local filesystem root now; S3-compatible later (s3://bucket/prefix)
    data_dir: Path = REPO_ROOT / "data"

    # Processing grid: one metric CRS statewide so all cells/assets share pixel alignment
    grid_crs: str = "EPSG:32644"     # WGS84 / UTM 44N (Telangana 77–81.5 E; slight distortion west of 78 E is acceptable)
    grid_res_m: float = 10.0         # Sentinel-2 10 m bands; 20 m bands resampled onto this grid

    # STAC sources
    stac_s2_url: str = "https://earth-search.aws.element84.com/v1"
    stac_s2_collection: str = "sentinel-2-c1-l2a"
    stac_s1_url: str = "https://planetarycomputer.microsoft.com/api/stac/v1"
    stac_s1_collection: str = "sentinel-1-rtc"

    # Observation quality
    min_valid_fraction: float = 0.9  # per-asset usable-observation threshold (see docs/02 §2.6)

    # Raw source data downloaded by research/ scripts
    sources_dir: Path = REPO_ROOT / "research" / "outputs" / "raw"
    pilot_aois: Path = REPO_ROOT / "config" / "pilot_aois.geojson"


@lru_cache
def settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s
