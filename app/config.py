"""应用配置：从 .env 读取运行环境与三个数据库 DSN。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
_ASYNC_PG_PREFIX = "postgresql+asyncpg://"


class Settings(BaseSettings):
    """进程级配置。所有 DSN 必须使用 asyncpg 驱动。"""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["dev", "test", "prod"] = "dev"

    # 平台元数据库（inspector_app 可写）
    meta_database_url: str
    # 被巡检库（inspector_ro 只读）
    target_database_url: str
    # 维护库 postgres（inspector_admin，创建/删除沙箱）
    admin_database_url: str

    @field_validator("meta_database_url", "target_database_url", "admin_database_url")
    @classmethod
    def _require_asyncpg_url(cls, value: str) -> str:
        if not value.startswith(_ASYNC_PG_PREFIX):
            raise ValueError(f"DSN must start with {_ASYNC_PG_PREFIX!r}")
        return value


@lru_cache
def get_settings() -> Settings:
    """返回进程内共享的配置实例。"""
    return Settings()
