"""task 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _task_table():
    table = Base.metadata.tables.get("inspection.task")
    assert table is not None, "ORM 模型里还没有注册 inspection.task 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_task_table_lives_in_inspection_schema():
    assert _task_table().schema == "inspection"


def test_task_has_expected_columns_in_order():
    assert list(_task_table().columns.keys()) == [
        "id",
        "card_id",
        "schema_version",
        "retry_no",
        "status",
        "config",
        "created_at",
        "started_at",
        "finished_at",
        "updated_at",
        "lease_until",
        "exec_attempts",
        "error_kind",
        "error_detail",
    ]


def test_task_id_is_bigint_identity_primary_key():
    col = _task_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_task_column_types():
    t = _task_table()
    for name in ("card_id",):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    for name in ("retry_no", "exec_attempts"):
        assert isinstance(t.c[name].type, Integer), f"{name} 应为 INTEGER"
    for name in ("schema_version", "status", "error_kind", "error_detail"):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    assert isinstance(t.c.config.type, JSONB)
    for name in ("created_at", "started_at", "finished_at", "updated_at", "lease_until"):
        assert t.c[name].type.timezone is True, f"{name} 应为 timestamptz"


def test_task_required_and_optional_columns():
    t = _task_table()
    for name in (
        "card_id",
        "schema_version",
        "retry_no",
        "status",
        "config",
        "created_at",
        "updated_at",
        "exec_attempts",
    ):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("started_at", "finished_at", "lease_until", "error_kind", "error_detail"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_task_foreign_key_to_card():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _task_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_task_card") == ("inspection.card.id",), f"现有外键：{fks}"


def test_task_unique_key_is_card_schema_retry_no():
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in _task_table().constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_task_card_schema_retry", ("card_id", "schema_version", "retry_no")) in uniques, (
        f"现有唯一约束：{uniques}"
    )


def test_task_check_status_values():
    checks = _check_texts(_task_table())
    expected = (
        "status IN ('pending', 'diagnosing', 'optimizing', 'completed', "
        "'unsolvable', 'needs_human', 'failed', 'cancelled', 'invalidated')"
    )
    assert any(expected in c for c in checks), f"缺少状态 CHECK，现有约束：{checks}"


def test_task_check_non_negative_counters():
    checks = _check_texts(_task_table())
    assert any("retry_no >= 0" in c for c in checks), f"现有约束：{checks}"
    assert any("exec_attempts >= 0" in c for c in checks), f"现有约束：{checks}"
    names = {c.name for c in _task_table().constraints if isinstance(c, CheckConstraint)}
    assert {"ck_task_retry_no", "ck_task_exec_attempts"} <= names


def test_task_ddl_has_identity_jsonb_timestamptz_and_defaults():
    ddl = str(CreateTable(_task_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "JSONB" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 'pending'" in ddl
    assert "DEFAULT 0" in ddl
