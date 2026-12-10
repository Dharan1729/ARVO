"""Test harness for the API: an isolated ``llw_test`` database + temporary data dir loaded with DEMO fixtures.

Used by ``tests/test_api_*.py``. Never touches the main ``llw`` database or ``data/``: the environment is
switched for the duration of a test module and restored afterwards (so other components' tests in the same
pytest session are unaffected).
"""
from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import pytest

TEST_DB = os.environ.get("LLW_TEST_DB", "llw_test")   # set per worker when suites run in parallel
PASSWORD = "LLW-demo-2026"


def _clear_caches() -> None:
    from llw import config as llw_config
    from llw import db as llw_db
    llw_config.settings.cache_clear()
    llw_db.engine.cache_clear()


def _drop_database(url: str) -> None:
    import psycopg
    from sqlalchemy.engine import make_url
    from llw.api.dev_fixtures import _pg_dsn
    u = make_url(url)
    assert u.database == TEST_DB
    with psycopg.connect(_pg_dsn(u.set(database="postgres").render_as_string(hide_password=False)),
                         autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')


@lru_cache
def _test_targets() -> tuple[str, str]:
    from llw.api.dev_fixtures import demo_db_url, ensure_database
    from llw.config import settings
    url = demo_db_url(settings().db_url, TEST_DB)
    _drop_database(url)             # fresh per session: audit_event is append-only, tests tamper with it
    ensure_database(url)
    data_dir = tempfile.mkdtemp(prefix="llw_api_test_")
    return url, data_dir


@contextmanager
def isolated_env():
    url, data_dir = _test_targets()
    saved = {k: os.environ.get(k) for k in ("LLW_DB_URL", "LLW_DATA_DIR")}
    os.environ["LLW_DB_URL"], os.environ["LLW_DATA_DIR"] = url, data_dir
    _clear_caches()
    try:
        yield url, Path(data_dir)
    finally:
        from llw.db import engine
        engine().dispose()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _clear_caches()


@pytest.fixture(scope="module")
def api():
    """Fresh fixtures per test module; yields a FastAPI TestClient."""
    from fastapi.testclient import TestClient
    with isolated_env() as (_url, data_dir):
        from llw.api import dev_fixtures
        dev_fixtures.load(data_dir)
        from llw.api.main import create_app
        with TestClient(create_app()) as c:
            yield c


def login(client, username: str, password: str = PASSWORD) -> dict:
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.cookies.clear()          # tests authenticate explicitly via the header
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
