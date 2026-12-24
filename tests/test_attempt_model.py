"""attempt 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Double,
    ForeignKeyConstraint,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _attempt_table():
    table = Base.metadata.tables.get("inspection.attempt")
    assert table is not None, "ORM 模型里还没有注册 inspection.attempt 表"
    return table


def _check_texts(table) -> list[str]:
    return [str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)]


def test_attempt_table_lives_in_inspection_schema():
    assert _attempt_table().schema == "inspection"


def test_attempt_has_expected_columns_in_order():
    assert list(_attempt_table().columns.keys()) == [
        "id",
        "task_id",
        "proposal_id",
        "session_id",
        "round_no",
        "sql_before",
        "sql_after",
        "warmup",
        "samples",
        "baseline_p50_ms",
        "baseline_p95_ms",
        "after_p50_ms",
        "after_p95_ms",
        "p50_improvement",
        "p95_improvement",
        "hash_before",
        "hash_after",
        "hash_match",
        "row_count",
        "verdict",
        "failure_reason",
        "created_at",
    ]


def test_attempt_id_is_bigint_identity_primary_key():
    col = _attempt_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_attempt_column_types():
    t = _attempt_table()
    for name in ("task_id", "proposal_id", "session_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    for name in ("round_no", "warmup", "samples", "row_count"):
        assert isinstance(t.c[name].type, Integer), f"{name} 应为 INTEGER"
    for name in (
        "sql_before",
        "sql_after",
        "hash_before",
        "hash_after",
        "verdict",
        "failure_reason",
    ):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    for name in (
        "baseline_p50_ms",
        "baseline_p95_ms",
        "after_p50_ms",
        "after_p95_ms",
        "p50_improvement",
        "p95_improvement",
    ):
        assert isinstance(t.c[name].type, Double), f"{name} 应为 DOUBLE PRECISION"
    assert isinstance(t.c.hash_match.type, Boolean)
    assert t.c.created_at.type.timezone is True


def test_attempt_required_and_optional_columns():
    t = _attempt_table()
    for name in (
        "task_id",
        "proposal_id",
        "session_id",
        "round_no",
        "sql_before",
        "sql_after",
        "warmup",
        "samples",
        "baseline_p50_ms",
        "baseline_p95_ms",
        "after_p50_ms",
        "after_p95_ms",
        "hash_before",
        "hash_after",
        "hash_match",
        "row_count",
        "verdict",
        "created_at",
    ):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("p50_improvement", "p95_improvement", "failure_reason"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_attempt_foreign_keys():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _attempt_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_attempt_task") == ("inspection.task.id",), f"现有外键：{fks}"
    assert fks.get("fk_attempt_proposal") == ("inspection.proposal.id",), (
        f"现有外键：{fks}"
    )
    assert fks.get("fk_attempt_session") == ("inspection.session.id",), (
        f"现有外键：{fks}"
    )


def test_attempt_round_unique_per_task():
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in _attempt_table().constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_attempt_task_round", ("task_id", "round_no")) in uniques, (
        f"现有唯一约束：{uniques}"
    )


def test_attempt_indexes():
    indexes = {
        (idx.name, tuple(col.name for col in idx.columns))
        for idx in _attempt_table().indexes
    }
    assert ("ix_attempt_proposal_id", ("proposal_id",)) in indexes
    assert ("ix_attempt_session_id", ("session_id",)) in indexes


def test_attempt_checks():
    checks = _check_texts(_attempt_table())
    for fragment in (
        "round_no >= 1",
        "warmup >= 0",
        "samples >= 1",
        "row_count >= 0",
        "sql_before <> ''",
        "sql_after <> ''",
        "hash_before <> '' AND hash_after <> ''",
        "verdict IN ('pass', 'fail')",
    ):
        assert any(fragment in c for c in checks), f"缺少 CHECK：{fragment}，现有：{checks}"
    assert any(
        "verdict = 'pass' AND failure_reason IS NULL" in c
        and "verdict = 'fail' AND failure_reason IS NOT NULL" in c
        for c in checks
    ), f"缺少 verdict/failure_reason 一致性 CHECK，现有：{checks}"
    names = {c.name for c in _attempt_table().constraints if isinstance(c, CheckConstraint)}
    assert {
        "ck_attempt_round_no",
        "ck_attempt_warmup",
        "ck_attempt_samples",
        "ck_attempt_row_count",
        "ck_attempt_sql_before_nonempty",
        "ck_attempt_sql_after_nonempty",
        "ck_attempt_hash_nonempty",
        "ck_attempt_verdict",
        "ck_attempt_failure_reason",
    } <= names


def test_attempt_ddl_defaults():
    ddl = str(CreateTable(_attempt_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "DOUBLE PRECISION" in ddl
    assert "BOOLEAN" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
