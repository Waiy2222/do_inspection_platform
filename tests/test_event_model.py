"""event 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _event_table():
    table = Base.metadata.tables.get("inspection.event")
    assert table is not None, "ORM 模型里还没有注册 inspection.event 表"
    return table


def test_event_table_lives_in_inspection_schema():
    assert _event_table().schema == "inspection"


def test_event_has_expected_columns_in_order():
    assert list(_event_table().columns.keys()) == [
        "id",
        "event_type",
        "run_id",
        "card_id",
        "task_id",
        "session_id",
        "seq",
        "payload",
        "occurred_at",
    ]


def test_event_id_is_bigint_identity_primary_key():
    col = _event_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_event_column_types():
    t = _event_table()
    assert isinstance(t.c.event_type.type, Text)
    for name in ("run_id", "card_id", "task_id", "session_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    assert isinstance(t.c.seq.type, Integer)
    assert isinstance(t.c.payload.type, JSONB)
    assert t.c.occurred_at.type.timezone is True


def test_event_required_and_optional_columns():
    t = _event_table()
    for name in ("event_type", "payload", "occurred_at"):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("run_id", "card_id", "task_id", "session_id", "seq"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_event_foreign_keys():
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in _event_table().constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_event_run") == ("inspection.run.id",), f"现有外键：{fks}"
    assert fks.get("fk_event_card") == ("inspection.card.id",), f"现有外键：{fks}"
    assert fks.get("fk_event_task") == ("inspection.task.id",), f"现有外键：{fks}"
    assert fks.get("fk_event_session") == ("inspection.session.id",), f"现有外键：{fks}"


def test_event_unique_key_is_session_seq():
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in _event_table().constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_event_session_seq", ("session_id", "seq")) in uniques, (
        f"现有唯一约束：{uniques}"
    )


def test_event_check_seq_and_session_pair():
    checks = [
        str(c.sqltext)
        for c in _event_table().constraints
        if isinstance(c, CheckConstraint)
    ]
    names = {
        c.name
        for c in _event_table().constraints
        if isinstance(c, CheckConstraint)
    }
    assert {"ck_event_seq", "ck_event_session_seq_pair"} <= names, f"现有 CHECK：{names}"
    assert any("seq >= 1" in c for c in checks), f"现有 CHECK：{checks}"
    assert any("(session_id IS NULL) = (seq IS NULL)" in c for c in checks), (
        f"现有 CHECK：{checks}"
    )


def test_event_has_run_card_task_session_indexes():
    names = {idx.name for idx in _event_table().indexes if isinstance(idx, Index)}
    assert {
        "ix_event_run_id",
        "ix_event_card_id",
        "ix_event_task_id",
        "ix_event_session_id",
    } <= names, f"现有索引：{names}"


def test_event_has_type_and_occurred_at_indexes():
    indexes = {
        idx.name: tuple(col.name for col in idx.columns)
        for idx in _event_table().indexes
        if isinstance(idx, Index)
    }
    assert indexes.get("ix_event_event_type") == ("event_type",), f"现有索引：{indexes}"
    assert indexes.get("ix_event_occurred_at") == ("occurred_at",), f"现有索引：{indexes}"


def test_event_ddl_has_identity_jsonb_timestamptz_and_defaults():
    ddl = str(CreateTable(_event_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "JSONB" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT '{}'::jsonb" in ddl
