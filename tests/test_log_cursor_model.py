"""log_cursor 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _log_cursor_table():
    table = Base.metadata.tables.get("inspection.log_cursor")
    assert table is not None, "ORM 模型里还没有注册 inspection.log_cursor 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_log_cursor_table_lives_in_inspection_schema():
    assert _log_cursor_table().schema == "inspection"


def test_log_cursor_has_expected_columns_in_order():
    assert list(_log_cursor_table().columns.keys()) == [
        "id",
        "db_id",
        "file_name",
        "byte_offset",
        "updated_at",
    ]


def test_log_cursor_id_is_bigint_identity_primary_key():
    col = _log_cursor_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_log_cursor_column_types_and_nullability():
    t = _log_cursor_table()
    assert isinstance(t.c.db_id.type, Text)
    assert isinstance(t.c.file_name.type, Text)
    assert isinstance(t.c.byte_offset.type, BigInteger)
    assert t.c.updated_at.type.timezone is True
    for name in ("db_id", "byte_offset", "updated_at"):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    assert t.c.file_name.nullable is True


def test_log_cursor_unique_per_db_id():
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in _log_cursor_table().constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_log_cursor_db_id", ("db_id",)) in uniques, (
        f"缺少 db_id 唯一约束，现有唯一约束：{uniques}"
    )


def test_log_cursor_check_byte_offset_non_negative():
    checks = _check_texts(_log_cursor_table())
    assert any("byte_offset >= 0" in c for c in checks), f"现有约束：{checks}"
    assert "ck_log_cursor_byte_offset" in {
        c.name for c in _log_cursor_table().constraints if isinstance(c, CheckConstraint)
    }


def test_log_cursor_ddl_has_identity_defaults_and_schema():
    ddl = str(CreateTable(_log_cursor_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 0" in ddl
