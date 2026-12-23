"""event 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import BigInteger, ForeignKeyConstraint, Index, Text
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
    for name in ("run_id", "card_id", "task_id"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    assert isinstance(t.c.payload.type, JSONB)
    assert t.c.occurred_at.type.timezone is True


def test_event_required_and_optional_columns():
    t = _event_table()
    for name in ("event_type", "payload", "occurred_at"):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("run_id", "card_id", "task_id"):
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


def test_event_has_run_card_task_indexes():
    names = {idx.name for idx in _event_table().indexes if isinstance(idx, Index)}
    assert {"ix_event_run_id", "ix_event_card_id", "ix_event_task_id"} <= names, (
        f"现有索引：{names}"
    )


def test_event_ddl_has_identity_jsonb_timestamptz_and_defaults():
    ddl = str(CreateTable(_event_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "JSONB" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DEFAULT '{}'::jsonb" in ddl
