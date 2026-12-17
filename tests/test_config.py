"""配置加载的测试：必填项、DSN 格式、缓存。"""

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings

_ASYNC_PG = "postgresql+asyncpg://user@127.0.0.1:5432/"


def _set_urls(monkeypatch, *, meta: str, target: str, admin: str) -> None:
    monkeypatch.setenv("META_DATABASE_URL", meta)
    monkeypatch.setenv("TARGET_DATABASE_URL", target)
    monkeypatch.setenv("ADMIN_DATABASE_URL", admin)


def test_settings_reads_three_dsns_from_env(monkeypatch):
    _set_urls(
        monkeypatch,
        meta=_ASYNC_PG + "db_inspection",
        target=_ASYNC_PG + "sample_target",
        admin=_ASYNC_PG + "postgres",
    )

    settings = Settings(_env_file=None)

    assert settings.meta_database_url == _ASYNC_PG + "db_inspection"
    assert settings.target_database_url == _ASYNC_PG + "sample_target"
    assert settings.admin_database_url == _ASYNC_PG + "postgres"


def test_settings_requires_all_three_dsns(monkeypatch):
    for name in ("META_DATABASE_URL", "TARGET_DATABASE_URL", "ADMIN_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_settings_rejects_sync_postgres_url(monkeypatch):
    _set_urls(
        monkeypatch,
        meta="postgresql://user@127.0.0.1:5432/db_inspection",
        target=_ASYNC_PG + "sample_target",
        admin=_ASYNC_PG + "postgres",
    )

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_get_settings_is_cached(monkeypatch):
    _set_urls(monkeypatch, meta=_ASYNC_PG + "a", target=_ASYNC_PG + "b", admin=_ASYNC_PG + "c")
    get_settings.cache_clear()

    assert get_settings() is get_settings()

    get_settings.cache_clear()
