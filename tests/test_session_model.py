"""session 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _session_table():
    table = Base.metadata.tables.get("inspection.session")
    assert table is not None, "ORM 模型里还没有注册 inspection.session 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_session_table_lives_in_inspection_schema():
    assert _session_table().schema == "inspection"


def test_session_has_expected_columns_in_order():
    assert list(_session_table().columns.keys()) == [
        "id",
        "task_id",
        "kind",
        "session_no",
        "status",
        "created_at",
        "started_at",
        "finished_at",
        "updated_at",
        "error_kind",
        "error_detail",
    ]


def test_session_id_is_bigint_identity_primary_key():
    col = _session_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_session_column_types():
    t = _session_table()
    assert isinstance(t.c.task_id.type, BigInteger)
    assert isinstance(t.c.session_no.type, Integer)
    for name in ("kind", "status", "error_kind", "error_detail"):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    for name in ("created_at", "started_at", "finished_at", "updated_at"):
        assert t.c[name].type.timezone is True, f"{name} 应为 timestamptz"


def test_session_required_and_optional_columns():
    t = _session_table()
    for name in ("task_id", "kind", "session_no", "status", "created_at", "updated_at"):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("started_at", "finished_at", "error_kind", "error_detail"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_session_foreign_key_to_task():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _session_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_session_task") == ("inspection.task.id",), f"现有外键：{fks}"


def test_session_unique_key_is_task_kind_session_no():
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in _session_table().constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_session_task_kind_no", ("task_id", "kind", "session_no")) in uniques, (
        f"现有唯一约束：{uniques}"
    )


def test_session_check_kind_values():
    checks = _check_texts(_session_table())
    expected = "kind IN ('diagnosis', 'optimize')"
    assert any(expected in c for c in checks), f"缺少 kind CHECK，现有约束：{checks}"


def test_session_check_status_values():
    checks = _check_texts(_session_table())
    expected = "status IN ('running', 'completed', 'failed', 'cancelled')"
    assert any(expected in c for c in checks), f"缺少状态 CHECK，现有约束：{checks}"


def test_session_check_session_no_positive():
    checks = _check_texts(_session_table())
    assert any("session_no >= 1" in c for c in checks), f"现有约束：{checks}"
    names = {c.name for c in _session_table().constraints if isinstance(c, CheckConstraint)}
    assert "ck_session_session_no" in names


def test_session_ddl_has_identity_timestamptz_and_defaults():
    ddl = str(CreateTable(_session_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 1" in ddl
    assert "DEFAULT 'running'" in ddl
