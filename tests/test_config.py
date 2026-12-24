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


def test_settings_target_log_dir_is_optional_and_read_from_env(monkeypatch):
    _set_urls(
        monkeypatch,
        meta=_ASYNC_PG + "db_inspection",
        target=_ASYNC_PG + "sample_target",
        admin=_ASYNC_PG + "postgres",
    )
    monkeypatch.delenv("TARGET_LOG_DIR", raising=False)
    assert Settings(_env_file=None).target_log_dir is None

    monkeypatch.setenv("TARGET_LOG_DIR", "C:/pgdata/log")
    assert Settings(_env_file=None).target_log_dir == "C:/pgdata/log"


def test_settings_deepseek_defaults_and_env(monkeypatch):
    _set_urls(
        monkeypatch,
        meta=_ASYNC_PG + "db_inspection",
        target=_ASYNC_PG + "sample_target",
        admin=_ASYNC_PG + "postgres",
    )
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_API_URL", "DEEPSEEK_MODEL"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)
    assert settings.deepseek_api_key is None
    assert settings.deepseek_api_url == "https://api.deepseek.com/v1"
    assert settings.deepseek_model == "deepseek-chat"

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPSEEK_API_URL", "https://example.com/v1")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")
    settings = Settings(_env_file=None)
    assert settings.deepseek_api_key == "sk-test"
    assert settings.deepseek_api_url == "https://example.com/v1"
    assert settings.deepseek_model == "deepseek-reasoner"


def test_global_task_config_has_design_defaults():
    from app.config import load_global_config

    config = load_global_config()

    assert config["pass_threshold"] == 0.30
    assert config["warmup"] == 3
    assert config["samples"] == 20
    assert config["max_rounds"] == 3
    assert config["tool_call_limit_diagnosis"] == 8
    assert config["tool_call_limit_optimize"] == 12
    assert config["max_sandbox_changes"] == 3


def test_global_task_config_returns_independent_copy():
    from app.config import load_global_config

    first = load_global_config()
    first["warmup"] = 99

    assert load_global_config()["warmup"] == 3
