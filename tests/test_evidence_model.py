"""evidence 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Double,
    ForeignKeyConstraint,
    Index,
    Text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _evidence_table():
    table = Base.metadata.tables.get("inspection.evidence")
    assert table is not None, "ORM 模型里还没有注册 inspection.evidence 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_evidence_table_lives_in_inspection_schema():
    assert _evidence_table().schema == "inspection"


def test_evidence_has_expected_columns_in_order():
    assert list(_evidence_table().columns.keys()) == [
        "id",
        "run_id",
        "card_id",
        "task_id",
        "step_id",
        "tool_name",
        "tool_version",
        "called_at",
        "target",
        "input",
        "status",
        "error",
        "duration_ms",
        "server_version",
        "payload",
        "raw_ref",
        "raw_hash",
    ]


def test_evidence_id_is_bigint_identity_primary_key():
    col = _evidence_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_evidence_column_types():
    t = _evidence_table()
    for name in ("run_id", "card_id", "task_id", "step_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    for name in (
        "tool_name",
        "tool_version",
        "status",
        "error",
        "server_version",
        "raw_ref",
        "raw_hash",
    ):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    assert isinstance(t.c.duration_ms.type, Double)
    for name in ("target", "input", "payload"):
        assert isinstance(t.c[name].type, JSONB), f"{name} 应为 JSONB"
    assert t.c.called_at.type.timezone is True


def test_evidence_required_and_optional_columns():
    t = _evidence_table()
    for name in ("run_id", "card_id", "tool_name", "tool_version", "status", "called_at"):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in (
        "task_id",
        "step_id",
        "target",
        "input",
        "error",
        "duration_ms",
        "server_version",
        "payload",
        "raw_ref",
        "raw_hash",
    ):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_evidence_foreign_keys():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _evidence_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_evidence_run") == ("inspection.run.id",), f"现有外键：{fks}"
    assert fks.get("fk_evidence_card") == ("inspection.card.id",), f"现有外键：{fks}"
    assert fks.get("fk_evidence_task") == ("inspection.task.id",), f"现有外键：{fks}"


def test_evidence_check_status_values():
    checks = _check_texts(_evidence_table())
    expected = "status IN ('ok', 'error')"
    assert any(expected in c for c in checks), f"缺少状态 CHECK，现有约束：{checks}"


def test_evidence_has_card_and_task_indexes():
    names = {idx.name for idx in _evidence_table().indexes if isinstance(idx, Index)}
    assert {"ix_evidence_card_id", "ix_evidence_task_id"} <= names, f"现有索引：{names}"


def test_evidence_ddl_has_identity_jsonb_timestamptz_and_defaults():
    ddl = str(CreateTable(_evidence_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "JSONB" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DOUBLE PRECISION" in ddl
