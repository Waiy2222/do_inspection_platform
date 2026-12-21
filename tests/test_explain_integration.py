"""EXPLAIN 读取层集成测试：真连本机 PostgreSQL 的 sample_target（不 mock）。"""

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.infra.explain import ExplainResult, explain_generic_plan, explain_query
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def conn(settings):
    connection = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    try:
        yield connection
    finally:
        await connection.close()


def _iter_nodes(plan):
    yield plan
    for child in plan.get("Plans") or []:
        yield from _iter_nodes(child)


def _all_filters_text(plan) -> str:
    return " | ".join(
        str(node.get("Filter")) for node in _iter_nodes(plan) if node.get("Filter")
    )


async def test_plain_query_returns_verbose_json_plan_tree(conn):
    sql = "SELECT id FROM orders WHERE user_id = 54321 LIMIT 1"

    result = await explain_query(conn, sql)

    assert isinstance(result, ExplainResult)
    assert result.plan_source == "prod_estimated"
    assert isinstance(result.plan, dict)
    assert result.plan["Node Type"] == "Limit"
    scan = result.plan["Plans"][0]
    assert scan["Node Type"] == "Seq Scan"
    assert scan["Relation Name"] == "orders"
    assert "Output" in scan  # VERBOSE 才带 Output
    assert "54321" in str(scan["Filter"])


async def test_trailing_semicolon_is_tolerated(conn):
    result = await explain_query(
        conn, "SELECT id FROM orders WHERE user_id = 54321 LIMIT 1;"
    )

    assert result.plan is not None
    assert result.plan["Node Type"] == "Limit"


async def test_parameterized_query_with_log_literals_returns_estimated_plan(conn):
    sql = "SELECT id FROM orders WHERE user_id = $1 AND status = $2 LIMIT 5"

    result = await explain_query(
        conn, sql, parameters=(("$1", "'54321'"), ("$2", "'paid'"))
    )

    assert result.plan_source == "prod_estimated"
    assert result.plan is not None
    filters = _all_filters_text(result.plan)
    assert "'54321'" in filters
    assert "'paid'" in filters


async def test_log_literal_escaped_quote_and_rich_types_are_converted(conn):
    sql = (
        "SELECT id FROM orders WHERE user_id = $1 AND status = $2 "
        "AND created_at >= $3 AND total_amount > $4 LIMIT 5"
    )

    result = await explain_query(
        conn,
        sql,
        parameters=(
            ("$1", "'54321'"),
            ("$2", "'it''s'"),
            ("$3", "'2026-01-02 00:00:00+08'"),
            ("$4", "'12.50'"),
        ),
    )

    assert result.plan is not None
    filters = _all_filters_text(result.plan)
    assert "2026-01-02 00:00:00+08" in filters
    assert "12.50" in filters
    assert "it''s" in filters


async def test_boolean_date_and_array_literals_are_converted(conn):
    sql = "SELECT $1::boolean AS b, $2::date AS d, $3::int4[] AS arr"

    result = await explain_query(
        conn,
        sql,
        parameters=(("$1", "'t'"), ("$2", "'2026-01-02'"), ("$3", "'{1,2,3}'")),
    )

    assert result.plan is not None
    assert result.plan_source == "prod_estimated"


async def test_null_log_literal_is_bound_as_null(conn):
    sql = "SELECT id FROM orders WHERE status IS DISTINCT FROM $1 LIMIT 1"

    result = await explain_query(conn, sql, parameters=(("$1", "NULL"),))

    assert result.plan is not None
    assert "NULL" in _all_filters_text(result.plan)


async def test_placeholder_query_without_parameters_yields_no_plan(conn):
    sql = "SELECT id FROM orders WHERE user_id = $1 LIMIT 1"

    result = await explain_query(conn, sql)

    assert result == ExplainResult(plan=None, plan_source=None)


async def test_generic_plan_keeps_placeholders_unbound(settings):
    sql = "SELECT count(*) FROM orders WHERE user_id = $1"

    result = await explain_generic_plan(settings.target_database_url, sql)

    assert result.plan_source == "prod_generic"
    assert result.plan is not None
    assert any(node.get("Node Type") == "Seq Scan" for node in _iter_nodes(result.plan))
    assert "$1" in _all_filters_text(result.plan)


async def test_generic_plan_supports_multiple_parameter_types(settings):
    sql = (
        "SELECT count(*) FROM orders WHERE user_id = $1 AND status = $2 "
        "AND created_at >= $3 AND total_amount > $4"
    )

    result = await explain_generic_plan(settings.target_database_url, sql)

    assert result.plan_source == "prod_generic"
    assert result.plan is not None
    filters = _all_filters_text(result.plan)
    assert "$1" in filters and "$4" in filters
    assert any(node.get("Node Type") == "Seq Scan" for node in _iter_nodes(result.plan))


async def test_generic_plan_invalid_sql_yields_no_plan(settings):
    result = await explain_generic_plan(
        settings.target_database_url, "SELECT * FROM no_such_table_xyz_123"
    )

    assert result == ExplainResult(plan=None, plan_source=None)


async def test_missing_parameter_value_yields_no_plan(conn):
    sql = "SELECT id FROM orders WHERE user_id = $1 AND status = $2 LIMIT 5"

    result = await explain_query(conn, sql, parameters=(("$1", "'54321'"),))

    assert result == ExplainResult(plan=None, plan_source=None)


async def test_unknown_parameter_name_yields_no_plan(conn):
    sql = "SELECT id FROM orders WHERE user_id = $1 LIMIT 5"

    result = await explain_query(conn, sql, parameters=(("$2", "'54321'"),))

    assert result == ExplainResult(plan=None, plan_source=None)


async def test_literal_failing_type_cast_yields_no_plan(conn):
    sql = "SELECT id FROM orders WHERE user_id = $1 LIMIT 5"

    result = await explain_query(conn, sql, parameters=(("$1", "'not-a-number'"),))

    assert result == ExplainResult(plan=None, plan_source=None)


async def test_invalid_sql_yields_no_plan(conn):
    result = await explain_query(conn, "SELECT * FROM no_such_table_xyz_123")

    assert result == ExplainResult(plan=None, plan_source=None)
