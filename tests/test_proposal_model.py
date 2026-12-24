"""proposal 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _proposal_table():
    table = Base.metadata.tables.get("inspection.proposal")
    assert table is not None, "ORM 模型里还没有注册 inspection.proposal 表"
    return table


def _check_texts(table) -> list[str]:
    return [str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)]


def test_proposal_table_lives_in_inspection_schema():
    assert _proposal_table().schema == "inspection"


def test_proposal_has_expected_columns_in_order():
    assert list(_proposal_table().columns.keys()) == [
        "id",
        "task_id",
        "session_id",
        "contract_version",
        "kind",
        "sql",
        "target_schema",
        "target_table",
        "rationale",
        "evidence_refs",
        "expected_effect",
        "risk",
        "raw",
        "created_at",
    ]


def test_proposal_id_is_bigint_identity_primary_key():
    col = _proposal_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_proposal_column_types():
    t = _proposal_table()
    for name in ("task_id", "session_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    assert isinstance(t.c.contract_version.type, SmallInteger)
    for name in (
        "kind",
        "sql",
        "target_schema",
        "target_table",
        "rationale",
        "expected_effect",
        "risk",
    ):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    assert isinstance(t.c.evidence_refs.type, JSONB)
    assert isinstance(t.c.raw.type, JSONB)
    assert t.c.created_at.type.timezone is True


def test_proposal_required_and_optional_columns():
    t = _proposal_table()
    for name in (
        "task_id",
        "session_id",
        "contract_version",
        "kind",
        "sql",
        "rationale",
        "evidence_refs",
        "raw",
        "created_at",
    ):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("target_schema", "target_table", "expected_effect", "risk"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_proposal_foreign_keys():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _proposal_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_proposal_task") == ("inspection.task.id",), f"现有外键：{fks}"
    assert fks.get("fk_proposal_session") == ("inspection.session.id",), (
        f"现有外键：{fks}"
    )


def test_proposal_indexes():
    indexes = {
        (idx.name, tuple(col.name for col in idx.columns))
        for idx in _proposal_table().indexes
    }
    assert ("ix_proposal_task_id", ("task_id",)) in indexes, f"现有索引：{indexes}"
    assert ("ix_proposal_session_id", ("session_id",)) in indexes, f"现有索引：{indexes}"


def test_proposal_checks():
    checks = _check_texts(_proposal_table())
    for fragment in (
        "kind IN ('add_index', 'rewrite_sql', 'analyze')",
        "sql <> ''",
        "rationale <> ''",
        "jsonb_typeof(evidence_refs) = 'array' "
        "AND jsonb_array_length(evidence_refs) >= 1",
        "jsonb_typeof(raw) = 'object'",
    ):
        assert any(fragment in c for c in checks), f"缺少 CHECK：{fragment}，现有：{checks}"
    names = {c.name for c in _proposal_table().constraints if isinstance(c, CheckConstraint)}
    assert {
        "ck_proposal_kind",
        "ck_proposal_sql_nonempty",
        "ck_proposal_rationale_nonempty",
        "ck_proposal_evidence_refs",
        "ck_proposal_raw_object",
    } <= names


def test_proposal_ddl_defaults():
    ddl = str(CreateTable(_proposal_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "JSONB" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT 1" in ddl
