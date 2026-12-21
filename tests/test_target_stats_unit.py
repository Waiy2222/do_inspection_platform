"""读取层纯逻辑测试：DSN 转换（不连数据库）。"""

import pytest

from app.infra.target_stats import to_asyncpg_dsn


def test_to_asyncpg_dsn_strips_asyncpg_driver_prefix():
    assert (
        to_asyncpg_dsn("postgresql+asyncpg://inspector_ro@127.0.0.1:5432/sample_target")
        == "postgresql://inspector_ro@127.0.0.1:5432/sample_target"
    )


def test_to_asyncpg_dsn_rejects_non_asyncpg_url():
    with pytest.raises(ValueError):
        to_asyncpg_dsn("postgresql://inspector_ro@127.0.0.1:5432/sample_target")
