"""card 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _card_table():
    table = Base.metadata.tables.get("inspection.card")
    assert table is not None, "ORM 模型里还没有注册 inspection.card 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_card_table_lives_in_inspection_schema():
    assert _card_table().schema == "inspection"


def test_card_has_expected_columns_in_order():
    assert list(_card_table().columns.keys()) == [
        "id",
        "db_id",
        "queryid",
        "sql_text",
        "first_seen",
        "last_seen",
        "schema_version",
        "schema_version_algo",
        "latest_snapshot_id",
        "latest_task_id",
        "status",
        "retry_count",
    ]


def test_card_id_is_bigint_identity_primary_key():
    col = _card_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_card_column_types():
    t = _card_table()
    for name in ("db_id", "sql_text", "schema_version", "status"):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    for name in ("queryid", "latest_snapshot_id", "latest_task_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    assert isinstance(t.c.schema_version_algo.type, SmallInteger)
    assert isinstance(t.c.retry_count.type, Integer)
    for name in ("first_seen", "last_seen"):
        assert t.c[name].type.timezone is True, f"{name} 应为 timestamptz"


def test_card_required_and_optional_columns():
    t = _card_table()
    for name in (
        "db_id",
        "queryid",
        "sql_text",
        "first_seen",
        "last_seen",
        "schema_version",
        "schema_version_algo",
        "status",
        "retry_count",
    ):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("latest_snapshot_id", "latest_task_id"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_card_natural_key_is_db_id_plus_queryid_unique():
    t = _card_table()
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in t.constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_card_db_queryid", ("db_id", "queryid")) in uniques, (
        f"缺少 (db_id, queryid) 唯一约束，现有唯一约束：{uniques}"
    )


def test_card_ddl_has_identity_and_defaults():
    ddl = str(CreateTable(_card_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 1" in ddl
    assert "DEFAULT 0" in ddl


def test_card_check_constraint_allows_only_known_statuses():
    checks = _check_texts(_card_table())
    expected = (
        "status IN ('excluded', 'pending', 'diagnosing', 'optimizing', "
        "'completed', 'unsolvable', 'needs_human', 'failed', 'cancelled', "
        "'invalidated')"
    )
    assert any(expected in c for c in checks), (
        f"缺少 card.status 的 CHECK 约束，现有约束：{checks}"
    )


def test_card_check_constraint_retry_count_non_negative():
    checks = _check_texts(_card_table())
    assert any("retry_count >= 0" in c for c in checks), (
        f"缺少 retry_count >= 0 的 CHECK 约束，现有约束：{checks}"
    )
