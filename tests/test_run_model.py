"""run 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import BigInteger, CheckConstraint, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _run_table():
    table = Base.metadata.tables.get("inspection.run")
    assert table is not None, "ORM 模型里还没有注册 inspection.run 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_run_table_lives_in_inspection_schema():
    assert _run_table().schema == "inspection"


def test_run_has_expected_columns_in_order():
    assert list(_run_table().columns.keys()) == [
        "id",
        "started_at",
        "finished_at",
        "status",
        "trigger_source",
        "error_kind",
        "error_detail",
        "note",
    ]


def test_run_id_is_bigint_identity_primary_key():
    col = _run_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_run_required_and_optional_columns():
    t = _run_table()
    for name in ("started_at", "status", "trigger_source"):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("finished_at", "error_kind", "error_detail", "note"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_run_text_columns_use_text_type():
    t = _run_table()
    for name in ("status", "trigger_source", "error_kind", "error_detail", "note"):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"


def test_run_time_columns_are_timestamptz():
    t = _run_table()
    for name in ("started_at", "finished_at"):
        assert t.c[name].type.timezone is True, f"{name} 应为 timestamptz"


def test_run_ddl_has_identity_now_default_and_running_default():
    ddl = str(CreateTable(_run_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 'running'" in ddl


def test_run_check_constraint_allows_only_five_statuses():
    checks = _check_texts(_run_table())
    assert any(
        "status IN ('running', 'completed', 'partial_failed', 'failed', 'cancelled')" in c
        for c in checks
    ), f"缺少 status 的 5 值 CHECK 约束，现有约束：{checks}"


def test_run_check_constraint_allows_only_two_trigger_sources():
    checks = _check_texts(_run_table())
    assert any(
        "trigger_source IN ('manual', 'scheduled')" in c
        for c in checks
    ), f"缺少 trigger_source 的 2 值 CHECK 约束，现有约束：{checks}"
