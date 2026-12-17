"""snapshot 表 ORM 模型结构测试（不连数据库，只查 SQLAlchemy 元数据）。"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Double,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.schema import CreateTable

import app.db.models  # noqa: F401  注册所有 ORM 模型
from app.db.base import Base


def _snapshot_table():
    table = Base.metadata.tables.get("inspection.snapshot")
    assert table is not None, "ORM 模型里还没有注册 inspection.snapshot 表"
    return table


def _check_texts(table) -> list[str]:
    return [
        str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_snapshot_table_lives_in_inspection_schema():
    assert _snapshot_table().schema == "inspection"


def test_snapshot_has_expected_columns_in_order():
    assert list(_snapshot_table().columns.keys()) == [
        "id",
        "run_id",
        "card_id",
        "captured_at",
        "calls",
        "mean_ms",
        "total_ms",
        "rows",
        "shared_blks_read",
        "temp_blks_written",
        "stddev_ms",
        "min_ms",
        "max_ms",
        "params",
        "params_source",
        "screen_verdict",
        "screen_reason",
        "screen_detail",
    ]


def test_snapshot_id_is_bigint_identity_primary_key():
    col = _snapshot_table().c.id
    assert isinstance(col.type, BigInteger)
    assert col.primary_key
    assert col.nullable is False
    assert col.identity is not None
    assert col.identity.always is True


def test_snapshot_column_types():
    t = _snapshot_table()
    for name in ("run_id", "card_id", "calls", "rows", "shared_blks_read", "temp_blks_written"):
        assert isinstance(t.c[name].type, BigInteger), f"{name} 应为 BIGINT"
    for name in ("mean_ms", "total_ms", "stddev_ms", "min_ms", "max_ms"):
        assert isinstance(t.c[name].type, Double), f"{name} 应为 DOUBLE PRECISION"
    for name in ("params", "screen_detail"):
        assert isinstance(t.c[name].type, JSONB), f"{name} 应为 JSONB"
    for name in ("params_source", "screen_verdict", "screen_reason"):
        assert isinstance(t.c[name].type, Text), f"{name} 应为 TEXT"
    assert t.c.captured_at.type.timezone is True


def test_snapshot_required_and_optional_columns():
    t = _snapshot_table()
    for name in (
        "run_id",
        "card_id",
        "captured_at",
        "calls",
        "mean_ms",
        "total_ms",
        "rows",
        "shared_blks_read",
        "temp_blks_written",
        "stddev_ms",
        "min_ms",
        "max_ms",
        "params_source",
    ):
        assert t.c[name].nullable is False, f"{name} 应为必填"
    for name in ("params", "screen_verdict", "screen_reason", "screen_detail"):
        assert t.c[name].nullable is True, f"{name} 应可空"


def test_snapshot_foreign_keys_to_run_and_card():
    t = _snapshot_table()
    fks = {
        c.name: tuple(fk.target_fullname for fk in c.elements)
        for c in t.constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks.get("fk_snapshot_run") == ("inspection.run.id",), f"现有外键：{fks}"
    assert fks.get("fk_snapshot_card") == ("inspection.card.id",), f"现有外键：{fks}"


def test_snapshot_unique_one_row_per_run_and_card():
    t = _snapshot_table()
    uniques = [
        (c.name, tuple(col.name for col in c.columns))
        for c in t.constraints
        if isinstance(c, UniqueConstraint)
    ]
    assert ("uq_snapshot_run_card", ("run_id", "card_id")) in uniques, (
        f"缺少 (run_id, card_id) 唯一约束，现有唯一约束：{uniques}"
    )


def test_snapshot_has_card_id_index():
    names = {idx.name for idx in _snapshot_table().indexes if isinstance(idx, Index)}
    assert "ix_snapshot_card_id" in names, f"缺少 card_id 索引，现有索引：{names}"


def test_snapshot_ddl_has_identity_and_captured_at_default():
    ddl = str(CreateTable(_snapshot_table()).compile(dialect=postgresql.dialect()))
    assert "GENERATED ALWAYS AS IDENTITY" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DEFAULT now()" in ddl
    assert "DOUBLE PRECISION" in ddl
    assert "JSONB" in ddl


def test_snapshot_check_params_source_values():
    checks = _check_texts(_snapshot_table())
    expected = (
        "params_source IN ('activity_sample', 'synthesized', 'user_provided', "
        "'not_required', 'none')"
    )
    assert any(expected in c for c in checks), (
        f"缺少 params_source 的 CHECK 约束，现有约束：{checks}"
    )


def test_snapshot_check_screen_verdict_values():
    checks = _check_texts(_snapshot_table())
    expected = (
        "screen_verdict IN ('already_optimal', 'no_room', 'has_room', "
        "'cannot_screen', 'not_applicable')"
    )
    assert any(expected in c for c in checks), (
        f"缺少 screen_verdict 的 CHECK 约束，现有约束：{checks}"
    )
