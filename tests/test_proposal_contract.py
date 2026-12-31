"""方案契约：pglast SQL 审查 + Pydantic 字段校验。"""

import json

import pytest

from app.domain.proposal_contract import (
    ProposalContractError,
    ProposalDecision,
    ProposalSqlReview,
    parse_proposal,
    review_proposal_sql,
)
from app.domain.schema_version import TableRef

ORDERS = TableRef("public", "orders")
ITEMS = TableRef("public", "order_items")
PRODUCTS = TableRef("public", "products")


# ---------------------------------------------------------------------------
# add_index
# ---------------------------------------------------------------------------


def test_add_index_accepts_create_index_on_original_table():
    review = review_proposal_sql(
        "CREATE INDEX idx_orders_user ON orders (user_id)",
        kind="add_index",
        original_tables=[ORDERS],
    )
    assert review == ProposalSqlReview(
        kind="add_index",
        sql="CREATE INDEX idx_orders_user ON orders (user_id)",
        target=ORDERS,
        referenced_tables=(ORDERS,),
    )


def test_add_index_accepts_schema_qualified_partial_unique_index():
    sql = (
        "CREATE UNIQUE INDEX idx_orders_pending ON public.orders (user_id) "
        "WHERE status = 'pending'"
    )
    review = review_proposal_sql(
        sql, kind="add_index", original_tables=[ORDERS],
        target=("public", "orders"),
    )
    assert review.target == ORDERS


def test_add_index_accepts_unnamed_index():
    review = review_proposal_sql(
        "CREATE INDEX ON orders (user_id)",
        kind="add_index",
        original_tables=[ORDERS],
    )
    assert review.target == ORDERS


def test_add_index_rejects_concurrently():
    with pytest.raises(ProposalContractError, match="CONCURRENTLY"):
        review_proposal_sql(
            "CREATE INDEX CONCURRENTLY idx_orders_user ON orders (user_id)",
            kind="add_index",
            original_tables=[ORDERS],
        )


def test_add_index_rejects_table_outside_original_query():
    with pytest.raises(ProposalContractError, match="原查询涉及的表"):
        review_proposal_sql(
            "CREATE INDEX idx_products_name ON products (name)",
            kind="add_index",
            original_tables=[ORDERS],
        )


def test_add_index_rejects_target_mismatch():
    with pytest.raises(ProposalContractError, match="target"):
        review_proposal_sql(
            "CREATE INDEX idx_orders_user ON orders (user_id)",
            kind="add_index",
            original_tables=[ORDERS],
            target=("public", "order_items"),
        )


@pytest.mark.parametrize(
    "sql",
    [
        "DROP INDEX idx_orders_user",
        "ALTER TABLE orders ADD COLUMN x int",
        "DELETE FROM orders WHERE id = 1",
        "SELECT id FROM orders",
        "CREATE TABLE t (id int)",
    ],
)
def test_add_index_rejects_non_index_statement(sql):
    with pytest.raises(ProposalContractError, match="CREATE INDEX"):
        review_proposal_sql(sql, kind="add_index", original_tables=[ORDERS])


# ---------------------------------------------------------------------------
# analyze
# ---------------------------------------------------------------------------


def test_analyze_accepts_analyze_table():
    review = review_proposal_sql(
        "ANALYZE orders", kind="analyze", original_tables=[ORDERS]
    )
    assert review.target == ORDERS
    assert review.referenced_tables == (ORDERS,)


def test_analyze_accepts_schema_qualified_with_verbose_option():
    review = review_proposal_sql(
        "ANALYZE (VERBOSE) public.orders",
        kind="analyze",
        original_tables=[ORDERS],
    )
    assert review.target == ORDERS


@pytest.mark.parametrize(
    "sql",
    [
        "VACUUM orders",
        "VACUUM (ANALYZE) orders",
        "VACUUM FULL orders",
    ],
)
def test_analyze_rejects_vacuum(sql):
    with pytest.raises(ProposalContractError, match="ANALYZE"):
        review_proposal_sql(sql, kind="analyze", original_tables=[ORDERS])


def test_analyze_requires_explicit_table():
    with pytest.raises(ProposalContractError, match="指定表"):
        review_proposal_sql("ANALYZE", kind="analyze", original_tables=[ORDERS])


def test_analyze_rejects_multiple_tables():
    with pytest.raises(ProposalContractError, match="只能针对一张表"):
        review_proposal_sql(
            "ANALYZE orders, order_items",
            kind="analyze",
            original_tables=[ORDERS, ITEMS],
        )


def test_analyze_rejects_table_outside_original_query():
    with pytest.raises(ProposalContractError, match="原查询涉及的表"):
        review_proposal_sql(
            "ANALYZE products", kind="analyze", original_tables=[ORDERS]
        )


def test_analyze_rejects_target_mismatch():
    with pytest.raises(ProposalContractError, match="target"):
        review_proposal_sql(
            "ANALYZE orders",
            kind="analyze",
            original_tables=[ORDERS],
            target=("public", "products"),
        )


# ---------------------------------------------------------------------------
# rewrite_sql
# ---------------------------------------------------------------------------


def test_rewrite_accepts_select_on_original_tables_and_collects_tables():
    sql = (
        "SELECT o.id FROM orders o JOIN order_items i ON i.order_id = o.id "
        "WHERE i.product_id = 1"
    )
    review = review_proposal_sql(
        sql, kind="rewrite_sql", original_tables=[ORDERS, ITEMS]
    )
    assert review.referenced_tables == (ITEMS, ORDERS)
    assert review.target is None


def test_rewrite_accepts_cte_and_ignores_cte_name_as_table():
    sql = (
        "WITH recent AS (SELECT id FROM orders WHERE created_at >= now()) "
        "SELECT * FROM recent"
    )
    review = review_proposal_sql(
        sql, kind="rewrite_sql", original_tables=[ORDERS]
    )
    assert review.referenced_tables == (ORDERS,)


def test_rewrite_accepts_constant_select_without_tables():
    review = review_proposal_sql(
        "SELECT 1", kind="rewrite_sql", original_tables=[ORDERS]
    )
    assert review.referenced_tables == ()


def test_rewrite_accepts_target_that_is_referenced():
    review = review_proposal_sql(
        "SELECT id FROM orders",
        kind="rewrite_sql",
        original_tables=[ORDERS],
        target=("public", "orders"),
    )
    assert review.target == ORDERS


def test_rewrite_rejects_target_not_referenced():
    with pytest.raises(ProposalContractError, match="target"):
        review_proposal_sql(
            "SELECT id FROM orders",
            kind="rewrite_sql",
            original_tables=[ORDERS, PRODUCTS],
            target=("public", "products"),
        )


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders WHERE id = 1",
        "UPDATE orders SET status = 'x' WHERE id = 1",
        "INSERT INTO orders (id) VALUES (1)",
        "CREATE INDEX idx ON orders (user_id)",
        "DROP TABLE orders",
        "EXPLAIN SELECT * FROM orders",
    ],
)
def test_rewrite_rejects_non_select_statement(sql):
    with pytest.raises(ProposalContractError, match="SELECT"):
        review_proposal_sql(
            sql, kind="rewrite_sql", original_tables=[ORDERS]
        )


def test_rewrite_rejects_data_modifying_cte():
    sql = "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x"
    with pytest.raises(ProposalContractError, match="数据修改"):
        review_proposal_sql(
            sql, kind="rewrite_sql", original_tables=[ORDERS]
        )


@pytest.mark.parametrize("lock_sql", ["FOR UPDATE", "FOR SHARE", "FOR UPDATE SKIP LOCKED"])
def test_rewrite_rejects_row_locking_clause(lock_sql):
    with pytest.raises(ProposalContractError, match="FOR UPDATE"):
        review_proposal_sql(
            f"SELECT * FROM orders WHERE id = 1 {lock_sql}",
            kind="rewrite_sql",
            original_tables=[ORDERS],
        )


def test_rewrite_rejects_nested_row_locking_clause():
    sql = "SELECT * FROM (SELECT * FROM orders FOR UPDATE) s"
    with pytest.raises(ProposalContractError, match="FOR UPDATE"):
        review_proposal_sql(
            sql, kind="rewrite_sql", original_tables=[ORDERS]
        )


def test_rewrite_rejects_select_into():
    with pytest.raises(ProposalContractError, match="SELECT INTO"):
        review_proposal_sql(
            "SELECT * INTO tmp FROM orders",
            kind="rewrite_sql",
            original_tables=[ORDERS],
        )


def test_rewrite_rejects_table_outside_original_query():
    sql = "SELECT o.id FROM orders o JOIN products p ON p.id = o.id"
    with pytest.raises(ProposalContractError, match="原查询涉及的表"):
        review_proposal_sql(
            sql, kind="rewrite_sql", original_tables=[ORDERS]
        )


def test_rewrite_rejects_unqualified_table_matched_to_wrong_schema():
    sql = "SELECT id FROM products"
    with pytest.raises(ProposalContractError, match="原查询涉及的表"):
        review_proposal_sql(
            sql,
            kind="rewrite_sql",
            original_tables=[TableRef("sales", "products")],
        )


# ---------------------------------------------------------------------------
# 通用规则：单语句、语法、空串、未知 kind
# ---------------------------------------------------------------------------


def test_multiple_statements_rejected():
    with pytest.raises(ProposalContractError, match="一条语句"):
        review_proposal_sql(
            "SELECT id FROM orders; DROP TABLE orders",
            kind="rewrite_sql",
            original_tables=[ORDERS],
        )


def test_comment_wrapped_second_statement_rejected():
    with pytest.raises(ProposalContractError, match="一条语句"):
        review_proposal_sql(
            "/* 注释 */ SELECT id FROM orders;\n-- 再删表\nDROP TABLE orders",
            kind="rewrite_sql",
            original_tables=[ORDERS],
        )


def test_trailing_semicolon_is_still_single_statement():
    review = review_proposal_sql(
        "SELECT id FROM orders;", kind="rewrite_sql", original_tables=[ORDERS]
    )
    assert review.referenced_tables == (ORDERS,)


def test_syntax_error_rejected():
    with pytest.raises(ProposalContractError, match="语法错误"):
        review_proposal_sql(
            "SELEC id FROM orders", kind="rewrite_sql", original_tables=[ORDERS]
        )


@pytest.mark.parametrize("sql", ["", "   \n\t "])
def test_empty_sql_rejected(sql):
    with pytest.raises(ProposalContractError, match="不能为空"):
        review_proposal_sql(sql, kind="rewrite_sql", original_tables=[ORDERS])


def test_unknown_kind_rejected():
    with pytest.raises(ProposalContractError, match="kind"):
        review_proposal_sql(
            "SELECT 1", kind="drop_table", original_tables=[ORDERS]
        )


def test_custom_default_schema_applies_to_unqualified_sql():
    review = review_proposal_sql(
        "CREATE INDEX idx ON orders (user_id)",
        kind="add_index",
        original_tables=[TableRef("app", "orders")],
        default_schema="app",
    )
    assert review.target == TableRef("app", "orders")


# ---------------------------------------------------------------------------
# 方案 JSON 字段契约（Pydantic）与完整解析
# ---------------------------------------------------------------------------

ALLOWED_EVIDENCE = {11, 12, 15}


def _proposal_dict(**overrides):
    data = {
        "contract_version": 1,
        "kind": "add_index",
        "sql": "CREATE INDEX idx_orders_user ON orders (user_id)",
        "target": {"schema": "public", "table": "orders"},
        "rationale": "orders 按 user_id 过滤无可用索引，建索引避免全表扫描",
        "evidence_refs": [11, 12],
    }
    data.update(overrides)
    return data


def _proposal(**overrides) -> str:
    return json.dumps(_proposal_dict(**overrides), ensure_ascii=False)


def _parse(content: str, **kwargs):
    kwargs.setdefault("allowed_evidence_ids", ALLOWED_EVIDENCE)
    kwargs.setdefault("original_tables", [ORDERS])
    return parse_proposal(content, **kwargs)


def test_valid_proposal_parsed_with_sql_review():
    decision = _parse(_proposal())
    assert decision == ProposalDecision(
        contract_version=1,
        kind="add_index",
        sql="CREATE INDEX idx_orders_user ON orders (user_id)",
        target=ORDERS,
        rationale="orders 按 user_id 过滤无可用索引，建索引避免全表扫描",
        evidence_refs=(11, 12),
        expected_effect=None,
        risk=None,
        referenced_tables=(ORDERS,),
    )


def test_optional_fields_kept_when_present():
    decision = _parse(
        _proposal(expected_effect="P50 降幅 >= 30%", risk="建索引期间写入变慢")
    )
    assert decision.expected_effect == "P50 降幅 >= 30%"
    assert decision.risk == "建索引期间写入变慢"


def test_rewrite_sql_may_omit_target():
    decision = _parse(
        _proposal(
            kind="rewrite_sql",
            sql="SELECT id FROM orders WHERE user_id = 1",
            target=None,
        )
    )
    assert decision.kind == "rewrite_sql"
    assert decision.target is None
    assert decision.referenced_tables == (ORDERS,)


def test_rewrite_sql_target_must_be_referenced_table():
    with pytest.raises(ProposalContractError, match="target"):
        _parse(
            _proposal(
                kind="rewrite_sql",
                sql="SELECT id FROM orders",
                target={"schema": "public", "table": "products"},
            ),
            original_tables=[ORDERS, PRODUCTS],
        )


def test_target_schema_optional_defaults_to_default_schema():
    decision = _parse(
        _proposal(target={"table": "orders"}),
        original_tables=[TableRef("app", "orders")],
        default_schema="app",
    )
    assert decision.target == TableRef("app", "orders")


def test_add_index_without_target_infers_target_from_sql():
    data = _proposal_dict()
    data.pop("target")
    decision = _parse(json.dumps(data, ensure_ascii=False))
    assert decision.target == ORDERS


def test_analyze_without_target_infers_target_from_sql():
    data = _proposal_dict(kind="analyze", sql="ANALYZE orders")
    data.pop("target")
    decision = _parse(json.dumps(data, ensure_ascii=False))
    assert decision.target == ORDERS


def test_target_requires_table():
    with pytest.raises(ProposalContractError, match="target.table"):
        _parse(_proposal(target={"schema": "public"}))


@pytest.mark.parametrize(
    "overrides",
    [
        {"contract_version": 2},
        {"contract_version": "1"},
        {"kind": "drop_table"},
        {"sql": "   "},
        {"rationale": "  "},
        {"evidence_refs": []},
    ],
)
def test_invalid_field_values_rejected(overrides):
    with pytest.raises(ProposalContractError):
        _parse(_proposal(**overrides))


def test_missing_required_field_rejected():
    data = _proposal_dict()
    data.pop("rationale")
    with pytest.raises(ProposalContractError, match="rationale"):
        _parse(json.dumps(data, ensure_ascii=False))


def test_extra_field_rejected():
    with pytest.raises(ProposalContractError, match="extra_field"):
        _parse(_proposal(extra_field="不该出现"))


def test_evidence_refs_must_belong_to_task():
    with pytest.raises(ProposalContractError, match="99"):
        _parse(_proposal(evidence_refs=[11, 99]))


def test_invalid_json_rejected():
    with pytest.raises(ProposalContractError, match="JSON"):
        _parse("不是 JSON")


def test_non_object_json_rejected():
    with pytest.raises(ProposalContractError, match="JSON 对象"):
        _parse("[1, 2, 3]")


def test_sql_review_runs_on_parsed_payload():
    with pytest.raises(ProposalContractError, match="原查询涉及的表"):
        _parse(
            _proposal(
                sql="CREATE INDEX idx_products_name ON products (name)",
                target={"schema": "public", "table": "products"},
            )
        )


def test_target_mismatch_between_json_and_sql_rejected():
    with pytest.raises(ProposalContractError, match="target"):
        _parse(
            _proposal(
                sql="CREATE INDEX idx_orders_user ON orders (user_id)",
                target={"schema": "public", "table": "order_items"},
            ),
            original_tables=[ORDERS, ITEMS],
        )


def test_rewrite_sql_with_dml_rejected_through_parse():
    with pytest.raises(ProposalContractError, match="SELECT"):
        _parse(
            _proposal(
                kind="rewrite_sql", sql="DELETE FROM orders WHERE id = 1", target=None
            )
        )


# ---------------------------------------------------------------------------
# 沙箱只读查询审查（sandbox_run_sql 用）
# ---------------------------------------------------------------------------

from app.domain.proposal_contract import review_readonly_select


def test_readonly_select_accepts_single_select():
    assert review_readonly_select("SELECT id FROM products;") == (
        "SELECT id FROM products;"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM products WHERE id = 1",
        "UPDATE products SET name = 'x'",
        "CREATE INDEX idx ON products (name)",
        "SELECT id FROM products; DROP TABLE products",
        "SELECT * FROM products FOR UPDATE",
        "SELECT * INTO tmp FROM products",
        "WITH x AS (DELETE FROM products RETURNING *) SELECT * FROM x",
    ],
)
def test_readonly_select_rejects_non_readonly_or_multi_statement(sql):
    with pytest.raises(ProposalContractError):
        review_readonly_select(sql)
