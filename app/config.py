"""应用配置：从 .env 读取运行环境与三个数据库 DSN，以及全局 task 行为配置默认值。"""

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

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

    # 目标库 PG 的 CSV 日志目录（用于读取带参数的原始 SQL；可不配）
    target_log_dir: str | None = None
    # 平台运维日志目录（Python logging 按天文件；不配则用项目根目录下 logs/）
    log_dir: str | None = None

    # DeepSeek API（OpenAI 兼容）：凭据与地址
    deepseek_api_key: str | None = None
    deepseek_api_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-chat"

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


# 全局 task 行为配置默认值（design 6.7）；建 task 时整份冻结进 task.config。
# v1 放代码默认值；以后要换文件/数据库表，只改 load_global_config()。
# 不放 DSN、密码、日志路径等部署配置。
DEFAULT_TASK_CONFIG: dict[str, Any] = {
    "pass_threshold": 0.30,
    "warmup": 3,
    "samples": 20,
    "max_rounds": 3,
    "tool_call_limit_diagnosis": 8,
    "tool_call_limit_optimize": 12,
    "max_sandbox_changes": 3,
    "token_budget": None,
    "wall_clock_limit_s": None,
    "model": None,
    "prompt_version": None,
    "tool_version": None,
}


def load_global_config() -> dict[str, Any]:
    """返回一份独立的全局 task 配置副本。"""
    return copy.deepcopy(DEFAULT_TASK_CONFIG)
