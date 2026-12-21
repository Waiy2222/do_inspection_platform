"""schema_version 纯逻辑测试：SQL 涉及表提取 + 表结构规范化哈希（不连数据库）。"""

import pytest

from app.domain.schema_version import (
    SCHEMA_VERSION_ALGO,
    ColumnStructure,
    ConstraintStructure,
    IndexStructure,
    SchemaParseError,
    TableRef,
    TableStructure,
    compute_schema_version,
    extract_table_refs,
)


def _orders_columns():
    return (
        ColumnStructure("id", "bigint", True, "nextval('orders_id_seq'::regclass)"),
        ColumnStructure("user_id", "bigint", True, None),
        ColumnStructure("status", "character varying(20)", True, None),
        ColumnStructure("created_at", "timestamp with time zone", True, None),
        ColumnStructure("total_amount", "numeric(12,2)", True, None),
    )


def _orders_table(**overrides) -> TableStructure:
    values = dict(
        schema="public",
        name="orders",
        columns=_orders_columns(),
        constraints=(
            ConstraintStructure("orders_pkey", "PRIMARY KEY (id)"),
        ),
        indexes=(
            IndexStructure(
                "orders_pkey",
                "CREATE UNIQUE INDEX orders_pkey ON public.orders USING btree (id)",
            ),
        ),
        exists=True,
    )
    values.update(overrides)
    return TableStructure(**values)


def _users_table() -> TableStructure:
    return TableStructure(
        schema="public",
        name="users",
        columns=(ColumnStructure("id", "bigint", True, None),),
        constraints=(ConstraintStructure("users_pkey", "PRIMARY KEY (id)"),),
        indexes=(),
    )


# ---------- extract_table_refs ----------


def test_extracts_unqualified_table_with_default_public_schema():
    refs = extract_table_refs("SELECT id FROM orders WHERE user_id = $1 LIMIT 1")

    assert refs == (TableRef("public", "orders"),)


def test_keeps_explicit_schema_qualification():
    refs = extract_table_refs("SELECT * FROM audit.logs")

    assert refs == (TableRef("audit", "logs"),)


def test_join_tables_are_deduped_and_sorted():
    sql = (
        "SELECT * FROM users JOIN orders ON orders.user_id = users.id "
        "JOIN public.order_items ON order_items.order_id = orders.id "
        "WHERE users.id = $1"
    )

    refs = extract_table_refs(sql)

    assert refs == (
        TableRef("public", "order_items"),
        TableRef("public", "orders"),
        TableRef("public", "users"),
    )


def test_cte_alias_is_not_treated_as_a_table():
    sql = (
        "WITH recent AS (SELECT id FROM orders) "
        "SELECT * FROM recent JOIN users ON users.id = recent.id"
    )

    refs = extract_table_refs(sql)

    assert refs == (TableRef("public", "orders"), TableRef("public", "users"))


def test_query_without_tables_returns_empty_tuple():
    assert extract_table_refs("SELECT 1") == ()


def test_invalid_sql_raises_schema_parse_error():
    with pytest.raises(SchemaParseError):
        extract_table_refs("SELECT FROM WHERE")


# ---------- compute_schema_version ----------


def test_algorithm_version_is_one():
    assert SCHEMA_VERSION_ALGO == 1


def test_hash_is_stable_hex_sha256():
    first = compute_schema_version([_orders_table()])
    second = compute_schema_version([_orders_table()])

    assert first == second
    assert len(first) == 64
    int(first, 16)


def test_table_order_does_not_change_hash():
    a = compute_schema_version([_orders_table(), _users_table()])
    b = compute_schema_version([_users_table(), _orders_table()])

    assert a == b


def test_empty_table_list_is_supported():
    assert len(compute_schema_version([])) == 64


def test_different_tables_give_different_hash():
    assert compute_schema_version([_orders_table()]) != compute_schema_version(
        [_users_table()]
    )


@pytest.mark.parametrize(
    "mutated_columns",
    [
        pytest.param(_orders_columns()[:1] + _orders_columns()[2:], id="drop_column"),
        pytest.param(
            (
                ColumnStructure(
                    "id",
                    "integer",
                    True,
                    "nextval('orders_id_seq'::regclass)",
                ),
            )
            + _orders_columns()[1:],
            id="change_type",
        ),
        pytest.param(
            (
                ColumnStructure(
                    "id",
                    "bigint",
                    False,
                    "nextval('orders_id_seq'::regclass)",
                ),
            )
            + _orders_columns()[1:],
            id="change_not_null",
        ),
        pytest.param(
            (
                ColumnStructure("id", "bigint", True, None),
            )
            + _orders_columns()[1:],
            id="change_default",
        ),
        pytest.param(
            _orders_columns() + (ColumnStructure("note", "text", False, None),),
            id="add_column",
        ),
    ],
)
def test_any_column_change_changes_hash(mutated_columns):
    changed = _orders_table(columns=mutated_columns)

    assert compute_schema_version([changed]) != compute_schema_version([_orders_table()])


def test_constraint_change_changes_hash():
    changed = _orders_table(
        constraints=(
            ConstraintStructure("orders_pkey", "PRIMARY KEY (id)"),
            ConstraintStructure(
                "orders_user_id_fkey", "FOREIGN KEY (user_id) REFERENCES users(id)"
            ),
        )
    )

    assert compute_schema_version([changed]) != compute_schema_version([_orders_table()])


def test_index_change_changes_hash():
    changed = _orders_table(
        indexes=(
            IndexStructure(
                "orders_pkey",
                "CREATE UNIQUE INDEX orders_pkey ON public.orders USING btree (id)",
            ),
            IndexStructure(
                "idx_orders_user_id",
                "CREATE INDEX idx_orders_user_id ON public.orders USING btree (user_id)",
            ),
        )
    )

    assert compute_schema_version([changed]) != compute_schema_version([_orders_table()])


def test_missing_table_marker_changes_hash():
    missing = TableStructure(schema="public", name="ghost", exists=False)
    empty = TableStructure(schema="public", name="ghost", exists=True)

    assert compute_schema_version([missing]) != compute_schema_version([empty])
