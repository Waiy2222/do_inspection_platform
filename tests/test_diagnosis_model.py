"""diagnosis 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Double,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _diagnosis_table():
    table = Base.metadata.tables.get("inspection.diagnosis")
    assert table is not None, "ORM 模型里还没有注册 inspection.diagnosis 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_diagnosis_table_lives_in_inspection_schema():
    assert _diagnosis_table().schema == "inspection"


def test_diagnosis_has_expected_columns_in_order():
    assert list(_diagnosis_table().columns.keys()) == [
        "id",
        "task_id",
        "session_id",
        "contract_version",
        "category",
        "summary",
        "evidence_refs",
        "next_action",
        "confidence",
        "created_at",
    ]


def test_diagnosis_id_is_bigint_identity_primary_key():
    col = _diagnosis_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_diagnosis_column_types():
    t = _diagnosis_table()
    for name in ("task_id", "session_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    assert isinstance(t.c.contract_version.type, SmallInteger)
    for name in ("category", "summary", "next_action"):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    assert isinstance(t.c.evidence_refs.type, JSONB)
    assert isinstance(t.c.confidence.type, Double)
    assert t.c.created_at.type.timezone is True


def test_diagnosis_required_and_optional_columns():
    t = _diagnosis_table()
    for name in (
        "task_id",
        "session_id",
        "contract_version",
        "category",
        "summary",
        "evidence_refs",
        "next_action",
        "created_at",
    ):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    assert t.c.confidence.nullable is True


def test_diagnosis_foreign_keys():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _diagnosis_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_diagnosis_task") == ("inspection.task.id",), f"现有外键：{fks}"
    assert fks.get("fk_diagnosis_session") == ("inspection.session.id",), (
        f"现有外键：{fks}"
    )


def test_diagnosis_session_id_unique():
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in _diagnosis_table().constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_diagnosis_session_id", ("session_id",)) in uniques, (
        f"现有唯一约束：{uniques}"
    )


def test_diagnosis_category_check():
    checks = _check_texts(_diagnosis_table())
    expected = (
        "category IN ('missing_index', 'stale_stats', 'query_rewrite', "
        "'param_sensitive', 'data_skew', 'no_fix', 'uncertain')"
    )
    assert any(expected in c for c in checks), f"缺少 category CHECK，现有约束：{checks}"


def test_diagnosis_next_action_check():
    checks = _check_texts(_diagnosis_table())
    expected = "next_action IN ('optimize', 'give_up', 'need_human')"
    assert any(expected in c for c in checks), f"缺少 next_action CHECK，现有约束：{checks}"


def test_diagnosis_summary_and_evidence_and_confidence_checks():
    checks = _check_texts(_diagnosis_table())
    names = {
        c.name
        for c in _diagnosis_table().constraints
        if isinstance(c, CheckConstraint)
    }
    assert {
        "ck_diagnosis_summary_len",
        "ck_diagnosis_evidence_refs",
        "ck_diagnosis_confidence",
    } <= names, f"现有 CHECK：{names}"
    assert any("char_length(summary) <= 200" in c for c in checks)
    assert any("summary <> ''" in c for c in checks)
    assert any("jsonb_typeof(evidence_refs) = 'array'" in c for c in checks)
    assert any("jsonb_array_length(evidence_refs) >= 1" in c for c in checks)
    assert any(
        "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)" in c
        for c in checks
    )


def test_diagnosis_has_task_id_index():
    indexes = {
        idx.name: tuple(col.name for col in idx.columns)
        for idx in _diagnosis_table().indexes
        if isinstance(idx, Index)
    }
    assert indexes.get("ix_diagnosis_task_id") == ("task_id",), f"现有索引：{indexes}"


def test_diagnosis_ddl_has_identity_jsonb_timestamptz_and_defaults():
    ddl = str(CreateTable(_diagnosis_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "JSONB" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 1" in ddl
