"""6 个只读诊断工具集成测试：真连 sample_target（只读）+ db_inspection（事务回滚）。"""

import json
import uuid

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.infra.discovery_store import create_run, insert_task, upsert_card
from app.infra.target_stats import to_asyncpg_dsn
from app.tools.base import ToolContext, execute_tool
from app.tools.diagnostic import DIAGNOSTIC_TOOLS_BY_NAME

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


async def _make_context(settings: Settings, *, queryid: int, **overrides) -> ToolContext:
    """在已开启的元数据库事务里建 run/card/task 并返回工具上下文。"""
    meta_conn = overrides.pop("meta_conn")
    target_conn = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    run_id = await create_run(meta_conn, trigger_source="manual")
    card_id = await upsert_card(
        meta_conn,
        db_id=f"test_db_{uuid.uuid4().hex}",
        queryid=queryid,
        sql_text="SELECT id FROM products WHERE name = $1",
        schema_version="v1",
        schema_version_algo=1,
        status="pending",
        retry_count=None,
    )
    task_id = await insert_task(
        meta_conn, card_id=card_id, schema_version="v1", retry_no=0, config={}
    )
    ctx = ToolContext(
        meta_conn=meta_conn,
        target_conn=target_conn,
        run_id=run_id,
        card_id=card_id,
        task_id=task_id,
        queryid=queryid,
        db_name="sample_target",
        query_sql="SELECT id FROM products WHERE name = $1",
        explain_sql="SELECT id FROM products WHERE name = $1",
        parameters=(("$1", "'books'"),),
        target_database_url=settings.target_database_url,
        server_version="18.4",
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


async def _run(settings: Settings, **overrides) -> list[dict]:
    """在回滚事务里执行一组工具调用，返回结果 + 写下的 evidence 行。"""
    queryid = overrides.pop("queryid", 424242)
    calls = overrides.pop("calls", [])
    meta_conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    tx = meta_conn.transaction()
    await tx.start()
    ctx = None
    try:
        ctx = await _make_context(
            settings, meta_conn=meta_conn, queryid=queryid, **overrides
        )
        results = []
        for tool_name, arguments in calls:
            spec = DIAGNOSTIC_TOOLS_BY_NAME[tool_name]
            results.append(await execute_tool(spec, ctx, arguments))
        evidence_rows = await meta_conn.fetch(
            "SELECT id, tool_name, status, error, task_id, payload, raw_hash "
            "FROM inspection.evidence WHERE task_id = $1 ORDER BY id",
            ctx.task_id,
        )
        return [results, [dict(row) for row in evidence_rows]]
    finally:
        if ctx is not None:
            await ctx.target_conn.close()
        await tx.rollback()
        await meta_conn.close()


async def test_collect_stats_returns_facts_and_writes_evidence(settings):
    target_conn = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    try:
        row = await target_conn.fetchrow(
            "SELECT queryid FROM pg_stat_statements "
            "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
            "AND queryid <> 0 ORDER BY calls DESC LIMIT 1"
        )
    finally:
        await target_conn.close()
    assert row is not None

    [results, evidence] = await _run(
        settings,
        queryid=row["queryid"],
        calls=[("collect_stats", {})],
    )
    result = results[0]
    assert result["ok"] is True
    payload = result["result"]
    assert payload["found"] is True
    assert payload["queryid"] == row["queryid"]
    assert payload["calls"] > 0
    assert payload["total_ms"] >= 0
    assert payload["mean_ms"] >= 0
    assert "stats_reset" in payload

    assert len(evidence) == 1
    ev = evidence[0]
    assert ev["id"] == result["evidence_id"]
    assert ev["tool_name"] == "collect_stats"
    assert ev["status"] == "ok"
    assert ev["task_id"] is not None
    assert ev["raw_hash"] is not None
    assert json.loads(ev["payload"])["calls"] == payload["calls"]


async def test_explain_query_returns_plan_with_estimated_source(settings):
    [results, evidence] = await _run(
        settings, calls=[("explain_query", {})]
    )
    result = results[0]
    assert result["ok"] is True
    payload = result["result"]
    assert payload["plan_source"] == "prod_estimated"
    assert isinstance(payload["plan"], dict)
    assert "Node Type" in payload["plan"]
    assert evidence[0]["status"] == "ok"


async def test_explain_query_bad_sql_records_error_evidence(settings):
    [results, evidence] = await _run(
        settings,
        explain_sql="SELECT * FROM no_such_table_xyz",
        parameters=None,
        calls=[("explain_query", {})],
    )
    result = results[0]
    assert result["ok"] is False
    assert "plan" in result["error"]
    assert evidence[0]["status"] == "error"
    assert evidence[0]["raw_hash"] is None


async def test_list_indexes_returns_products_pkey(settings):
    [results, evidence] = await _run(
        settings, calls=[("list_indexes", {"table": "products"})]
    )
    result = results[0]
    assert result["ok"] is True
    payload = result["result"]
    assert payload["table_exists"] is True
    names = [idx["index_name"] for idx in payload["indexes"]]
    assert "products_pkey" in names
    pkey = next(idx for idx in payload["indexes"] if idx["index_name"] == "products_pkey")
    assert pkey["is_primary"] is True
    assert pkey["is_unique"] is True
    assert pkey["is_valid"] is True
    assert pkey["index_type"] == "btree"
    assert pkey["key_columns"] == ["id"]
    assert evidence[0]["status"] == "ok"


async def test_list_indexes_missing_table_returns_exists_false(settings):
    [results, _] = await _run(
        settings, calls=[("list_indexes", {"table": "no_such_table_xyz"})]
    )
    assert results[0]["ok"] is True
    assert results[0]["result"]["table_exists"] is False
    assert results[0]["result"]["indexes"] == []


async def test_table_stats_returns_products_facts(settings):
    [results, _] = await _run(
        settings, calls=[("table_stats", {"table": "products"})]
    )
    result = results[0]
    assert result["ok"] is True
    payload = result["result"]
    assert payload["exists"] is True
    assert payload["reltuples"] > 0
    assert payload["size_bytes"] > 0
    assert payload["last_analyze"] is not None or payload["last_autoanalyze"] is not None
    for key in (
        "relpages",
        "n_live_tup",
        "n_dead_tup",
        "last_vacuum",
        "last_autovacuum",
        "n_mod_since_analyze",
        "size_pretty",
    ):
        assert key in payload


async def test_table_stats_missing_table_returns_exists_false(settings):
    [results, _] = await _run(
        settings, calls=[("table_stats", {"table": "no_such_table_xyz"})]
    )
    assert results[0]["ok"] is True
    assert results[0]["result"] == {"exists": False}


async def test_column_stats_returns_product_columns_with_stats(settings):
    [results, _] = await _run(
        settings,
        calls=[("column_stats", {"table": "products", "columns": ["category"]})],
    )
    result = results[0]
    assert result["ok"] is True
    columns = result["result"]["columns"]
    assert len(columns) == 1
    col = columns[0]
    assert col["column"] == "category"
    assert col["data_type"] == "character varying(30)"
    assert col["has_stats"] is True
    assert col["n_distinct"] is not None
    assert col["most_common_vals"] is not None
    assert col["most_common_freqs"] is not None
    assert len(col["most_common_vals"]) <= 520


async def test_column_stats_without_filter_returns_all_columns(settings):
    [results, _] = await _run(
        settings, calls=[("column_stats", {"table": "products"})]
    )
    columns = results[0]["result"]["columns"]
    assert [c["column"] for c in columns] == ["id", "name", "category", "price"]


async def test_check_filter_expression_analyzes_user_expr(settings):
    expr = "date(created_at) = DATE $1 AND name LIKE '%abc%'"
    [results, evidence] = await _run(
        settings, calls=[("check_filter_expression", {"expr": expr})]
    )
    result = results[0]
    assert result["ok"] is True
    filters = result["result"]["filters"]
    assert len(filters) == 1
    analysis = filters[0]["analysis"]
    assert analysis["functions_wrapping_columns"] == ["date"]
    assert analysis["leading_wildcard_like"] is True
    assert analysis["cast_types"] == ["date"]
    assert "created_at" in analysis["columns"]
    assert evidence[0]["status"] == "ok"


async def test_check_filter_expression_without_expr_reads_plan_filters(settings):
    [results, _] = await _run(
        settings,
        explain_sql="SELECT id FROM products WHERE name = 'books'",
        parameters=None,
        calls=[("check_filter_expression", {})],
    )
    result = results[0]
    assert result["ok"] is True
    payload = result["result"]
    assert payload["plan_source"] == "prod_estimated"
    assert isinstance(payload["filters"], list)
    # products 只有主键索引，按 name 过滤应为 Seq Scan + Filter
    assert len(payload["filters"]) >= 1
    first = payload["filters"][0]
    assert first["expression"]
    assert first["analysis"] is not None


async def test_check_filter_expression_invalid_expr_records_error(settings):
    [results, evidence] = await _run(
        settings, calls=[("check_filter_expression", {"expr": "a = = b"})]
    )
    result = results[0]
    assert result["ok"] is False
    assert evidence[0]["status"] == "error"


async def test_unknown_argument_is_recorded_as_error_evidence(settings):
    [results, evidence] = await _run(
        settings, calls=[("table_stats", {"table": "products", "oops": 1})]
    )
    result = results[0]
    assert result["ok"] is False
    assert "TypeError" in result["error"]
    assert evidence[0]["status"] == "error"
