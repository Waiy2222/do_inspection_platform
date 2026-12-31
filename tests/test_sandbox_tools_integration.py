"""沙箱 3 工具集成测试：真连本机 PostgreSQL（任务沙箱 + 元库事务回滚）。"""

import json
import uuid

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.infra.agent_store import create_session
from app.infra.discovery_store import (
    create_run,
    insert_evidence,
    insert_task,
    upsert_card,
)
from app.infra.sandbox import create_sandbox, drop_sandbox, sandbox_database_url
from app.infra.target_stats import to_asyncpg_dsn
from app.tools.base import ToolContext, execute_tool
from app.tools.sandbox import SANDBOX_TOOLS_BY_NAME

pytestmark = pytest.mark.integration

QUERY = "SELECT id FROM orders WHERE user_id = $1"
PARAMS = (("$1", "42"),)


class Harness:
    def __init__(self, ctx, meta_conn, sandbox_conn, evidence_id):
        self.ctx = ctx
        self.meta_conn = meta_conn
        self.sandbox_conn = sandbox_conn
        self.evidence_id = evidence_id

    async def call(self, name: str, arguments: dict):
        return await execute_tool(SANDBOX_TOOLS_BY_NAME[name], self.ctx, arguments)

    async def try_change(self, **overrides):
        args = {
            "kind": "add_index",
            "sql": "CREATE INDEX idx_orders_user_probe ON orders (user_id)",
            "hypothesis": "按 user_id 过滤无可用索引",
            "evidence_refs": [self.evidence_id],
        }
        args.update(overrides)
        return await self.call("sandbox_try_change", args)

    async def attempts(self) -> list[dict]:
        rows = await self.meta_conn.fetch(
            "SELECT * FROM inspection.attempt WHERE task_id = $1 ORDER BY round_no",
            self.ctx.task_id,
        )
        return [dict(row) for row in rows]

    async def proposals(self) -> list[dict]:
        rows = await self.meta_conn.fetch(
            "SELECT * FROM inspection.proposal WHERE task_id = $1 ORDER BY id",
            self.ctx.task_id,
        )
        return [dict(row) for row in rows]


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def harness(settings):
    meta_conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    admin_conn = await asyncpg.connect(to_asyncpg_dsn(settings.admin_database_url))
    sandbox_conn = None
    meta_tx = meta_conn.transaction()
    await meta_tx.start()
    sandbox_tx = None
    sandbox_task_key = None
    try:
        run_id = await create_run(meta_conn, trigger_source="manual")
        card_id = await upsert_card(
            meta_conn,
            db_id=f"test_sandbox_{uuid.uuid4().hex}",
            queryid=uuid.uuid4().int % 10_000_000,
            sql_text=QUERY,
            schema_version="v1",
            schema_version_algo=1,
            status="pending",
            retry_count=None,
        )
        task_id = await insert_task(
            meta_conn, card_id=card_id, schema_version="v1", retry_no=0, config={}
        )
        session_id = await create_session(meta_conn, task_id=task_id, kind="optimize")
        evidence_id = await insert_evidence(
            meta_conn,
            run_id=run_id,
            card_id=card_id,
            task_id=task_id,
            tool_name="seed",
            tool_version="1",
            target=None,
            input_data=None,
            status="ok",
            error=None,
            duration_ms=None,
            server_version="18.4",
            payload={"seed": True},
        )
        sandbox_task_key = task_id
        await create_sandbox(admin_conn, task_id)
        sandbox_conn = await asyncpg.connect(
            to_asyncpg_dsn(
                sandbox_database_url(settings.admin_database_url, task_id)
            )
        )
        sandbox_tx = sandbox_conn.transaction(isolation="repeatable_read")
        await sandbox_tx.start()
        ctx = ToolContext(
            meta_conn=meta_conn,
            target_conn=None,  # type: ignore[arg-type]
            run_id=run_id,
            card_id=card_id,
            task_id=task_id,
            queryid=1,
            db_name="sample_target",
            query_sql=QUERY,
            explain_sql=QUERY,
            parameters=PARAMS,
            server_version="18.4",
            session_id=session_id,
            sandbox_conn=sandbox_conn,
            warmup=1,
            samples=3,
        )
        yield Harness(ctx, meta_conn, sandbox_conn, evidence_id)
    finally:
        if sandbox_conn is not None and not sandbox_conn.is_closed():
            try:
                if sandbox_tx is not None:
                    await sandbox_tx.rollback()
            except asyncpg.PostgresError:
                pass
            await sandbox_conn.close()
        await meta_tx.rollback()
        await meta_conn.close()
        if sandbox_task_key is not None:
            await drop_sandbox(admin_conn, sandbox_task_key)
        await admin_conn.close()


async def _index_exists(conn: asyncpg.Connection, name: str) -> bool:
    return bool(
        await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_indexes "
            "WHERE schemaname = 'public' AND indexname = $1)",
            name,
        )
    )


async def test_add_index_passes_persists_and_keeps_change(harness):
    result = await harness.try_change(target={"schema": "public", "table": "orders"})
    assert result["ok"] is True
    payload = result["result"]
    assert payload["passed"] is True
    assert payload["verdict"] == "pass"
    assert payload["failure_reason"] is None
    assert payload["hash_match"] is True
    assert payload["p50_improvement"] >= 0.30
    assert payload["remaining_changes"] == 2
    assert payload["remaining_rounds"] == 2

    assert await _index_exists(
        harness.sandbox_conn, "idx_orders_user_probe"
    ) is True
    assert harness.ctx.sandbox_query_sql is None

    proposals = await harness.proposals()
    assert len(proposals) == 1
    proposal = proposals[0]
    assert proposal["id"] == payload["proposal_id"]
    assert proposal["kind"] == "add_index"
    assert proposal["sql"] == "CREATE INDEX idx_orders_user_probe ON orders (user_id)"
    assert proposal["target_schema"] == "public"
    assert proposal["target_table"] == "orders"
    assert proposal["session_id"] == harness.ctx.session_id
    assert json.loads(proposal["evidence_refs"]) == [harness.evidence_id]
    raw = proposal["raw"]
    if isinstance(raw, str):
        raw = json.loads(raw)
    assert raw["hypothesis"] == "按 user_id 过滤无可用索引"
    assert raw["evidence_refs"] == [harness.evidence_id]

    attempts = await harness.attempts()
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["id"] == payload["attempt_id"]
    assert attempt["proposal_id"] == proposal["id"]
    assert attempt["round_no"] == 1
    assert attempt["sql_before"] == QUERY
    assert attempt["sql_after"] == QUERY
    assert attempt["warmup"] == 1
    assert attempt["samples"] == 3
    assert attempt["verdict"] == "pass"
    assert attempt["failure_reason"] is None
    assert attempt["hash_match"] is True
    assert attempt["hash_before"] == attempt["hash_after"]
    assert attempt["row_count"] == 7
    assert attempt["p50_improvement"] == pytest.approx(payload["p50_improvement"])
    assert attempt["baseline_p50_ms"] > 0

    evidence = await harness.meta_conn.fetchrow(
        "SELECT tool_name, status, payload FROM inspection.evidence WHERE id = $1",
        result["evidence_id"],
    )
    assert evidence["tool_name"] == "sandbox_try_change"
    assert evidence["status"] == "ok"


async def test_failed_verdict_rolls_back_and_requires_adjustment_next(harness):
    harness.ctx.pass_threshold = 0.99
    result = await harness.try_change(
        sql="CREATE INDEX idx_orders_status_probe ON orders (status)"
    )
    assert result["ok"] is True
    payload = result["result"]
    assert payload["passed"] is False
    assert payload["verdict"] == "fail"
    assert payload["failure_reason"] == "below_threshold"
    first_attempt_id = payload["attempt_id"]
    assert await _index_exists(
        harness.sandbox_conn, "idx_orders_status_probe"
    ) is False

    attempts = await harness.attempts()
    assert len(attempts) == 1
    assert attempts[0]["verdict"] == "fail"
    assert attempts[0]["failure_reason"] == "below_threshold"

    # 不带上轮失败信息 -> 拒绝，且不产生新的 attempt
    missing = await harness.try_change(
        sql="CREATE INDEX idx_orders_user_probe ON orders (user_id)"
    )
    assert missing["ok"] is False
    assert "previous_attempt_id" in missing["error"]
    assert len(await harness.attempts()) == 1

    wrong = await harness.try_change(
        sql="CREATE INDEX idx_orders_user_probe ON orders (user_id)",
        previous_attempt_id=first_attempt_id + 999,
        adjustment="换一列",
    )
    assert wrong["ok"] is False
    assert "previous_attempt_id" in wrong["error"]

    blank = await harness.try_change(
        sql="CREATE INDEX idx_orders_user_probe ON orders (user_id)",
        previous_attempt_id=first_attempt_id,
        adjustment="   ",
    )
    assert blank["ok"] is False
    assert "adjustment" in blank["error"]

    # 带上正确的上轮失败信息 -> 允许继续，第 2 轮
    harness.ctx.pass_threshold = 0.30
    retry = await harness.try_change(
        sql="CREATE INDEX idx_orders_user_probe ON orders (user_id)",
        previous_attempt_id=first_attempt_id,
        adjustment="上轮索引列与过滤条件不匹配，改为 user_id",
    )
    assert retry["ok"] is True
    assert retry["result"]["passed"] is True
    assert retry["result"]["attempt_id"] != first_attempt_id
    attempts = await harness.attempts()
    assert [a["round_no"] for a in attempts] == [1, 2]
    assert attempts[1]["verdict"] == "pass"


async def test_rewrite_sql_updates_current_query_and_detects_hash_mismatch(harness):
    harness.ctx.pass_threshold = -100.0
    rewritten = "SELECT p.id FROM orders p WHERE p.user_id = $1"
    result = await harness.try_change(
        kind="rewrite_sql", sql=rewritten, hypothesis="仅改写别名，语义不变"
    )
    assert result["ok"] is True
    payload = result["result"]
    assert payload["passed"] is True
    assert harness.ctx.sandbox_query_sql == rewritten
    assert payload["proposal_id"] > 0

    attempts = await harness.attempts()
    assert attempts[0]["sql_before"] == QUERY
    assert attempts[0]["sql_after"] == rewritten

    # 改写后 explain_analyze 用新的当前查询
    explained = await harness.call("sandbox_explain_analyze", {})
    assert explained["ok"] is True
    assert explained["result"]["sql"] == rewritten

    # 改变结果集的改写 -> 哈希不一致，回滚且不更新当前查询
    bad = "SELECT id FROM orders WHERE user_id = $1 LIMIT 1"
    mismatch = await harness.try_change(
        kind="rewrite_sql",
        sql=bad,
        hypothesis="只取一行",
        previous_attempt_id=payload["attempt_id"],
    )
    assert mismatch["ok"] is True
    bad_payload = mismatch["result"]
    assert bad_payload["passed"] is False
    assert bad_payload["failure_reason"] == "hash_mismatch"
    assert bad_payload["hash_match"] is False
    assert harness.ctx.sandbox_query_sql == rewritten
    attempts = await harness.attempts()
    assert attempts[1]["sql_before"] == rewritten
    assert attempts[1]["sql_after"] == bad
    assert attempts[1]["verdict"] == "fail"
    assert attempts[1]["failure_reason"] == "hash_mismatch"


async def test_analyze_change_passes(harness):
    harness.ctx.pass_threshold = -100.0
    result = await harness.try_change(
        kind="analyze", sql="ANALYZE orders", hypothesis="统计信息可能过时"
    )
    assert result["ok"] is True
    assert result["result"]["passed"] is True
    proposals = await harness.proposals()
    assert proposals[0]["kind"] == "analyze"
    assert proposals[0]["target_table"] == "orders"


async def test_sql_error_returns_error_no_attempt_and_transaction_recovers(harness):
    bad = await harness.try_change(
        sql="CREATE INDEX idx_bad_probe ON orders (no_such_column)"
    )
    assert bad["ok"] is False
    assert "no_such_column" in bad["error"]
    assert await harness.attempts() == []
    assert await harness.proposals() == []

    # 事务没有卡死在 aborted 状态，后续工具仍能工作
    harness.ctx.pass_threshold = -100.0
    ok = await harness.try_change(kind="analyze", sql="ANALYZE orders")
    assert ok["ok"] is True
    assert len(await harness.attempts()) == 1


async def test_contract_violations_rejected_without_side_effects(harness):
    concurrent = await harness.try_change(
        sql="CREATE INDEX CONCURRENTLY idx_c ON orders (user_id)"
    )
    assert concurrent["ok"] is False
    assert "CONCURRENTLY" in concurrent["error"]

    outside = await harness.try_change(
        sql="CREATE INDEX idx_p ON products (name)",
        target={"table": "products"},
    )
    assert outside["ok"] is False
    assert "原查询涉及的表" in outside["error"]

    bad_evidence = await harness.try_change(evidence_refs=[999_999_999])
    assert bad_evidence["ok"] is False
    assert "evidence_refs" in bad_evidence["error"]

    assert await harness.attempts() == []
    assert await harness.proposals() == []


async def test_budget_exhausted_rejects_further_changes(harness):
    harness.ctx.max_sandbox_changes = 1
    harness.ctx.pass_threshold = -100.0
    first = await harness.try_change(kind="analyze", sql="ANALYZE orders")
    assert first["ok"] is True
    assert first["result"]["remaining_changes"] == 0

    second = await harness.try_change(kind="analyze", sql="ANALYZE orders")
    assert second["ok"] is False
    assert "改动次数" in second["error"]
    assert len(await harness.attempts()) == 1


async def test_explain_analyze_sees_uncommitted_sandbox_change(harness):
    await harness.sandbox_conn.execute(
        "CREATE INDEX idx_orders_user_inline ON orders (user_id)"
    )
    harness.ctx.sandbox_query_sql = None
    explained = await harness.call("sandbox_explain_analyze", {})
    assert explained["ok"] is True
    payload = explained["result"]
    assert payload["plan_source"] == "sandbox_analyze"
    assert payload["sql"] == QUERY

    node_types: list[str] = []

    def walk(node: dict) -> None:
        node_types.append(str(node.get("Node Type", "")))
        for child in node.get("Plans") or []:
            if isinstance(child, dict):
                walk(child)

    walk(payload["plan"])
    assert any("Index" in node for node in node_types)


async def test_run_sql_limits_rows_and_rejects_writes(harness):
    result = await harness.call(
        "sandbox_run_sql",
        {"sql": "SELECT id, name, price FROM products ORDER BY id"},
    )
    assert result["ok"] is True
    payload = result["result"]
    assert payload["row_count"] == 100
    assert payload["truncated"] is True
    assert len(payload["rows"]) == 100
    assert payload["columns"] == ["id", "name", "price"]
    json.dumps(payload, ensure_ascii=False)

    small = await harness.call(
        "sandbox_run_sql",
        {"sql": "SELECT id, name FROM products WHERE id = 1"},
    )
    assert small["ok"] is True
    assert small["result"]["row_count"] == 1
    assert small["result"]["truncated"] is False

    for sql in (
        "DELETE FROM products WHERE id = 1",
        "CREATE INDEX idx_x ON products (name)",
        "SELECT * FROM products FOR UPDATE",
        "SELECT 1; DROP TABLE products",
    ):
        rejected = await harness.call("sandbox_run_sql", {"sql": sql})
        assert rejected["ok"] is False, sql

    runtime_error = await harness.call(
        "sandbox_run_sql", {"sql": "SELECT * FROM no_such_table_xyz"}
    )
    assert runtime_error["ok"] is False

    # 失败后沙箱事务仍可继续使用
    still_ok = await harness.call(
        "sandbox_run_sql", {"sql": "SELECT count(*) AS n FROM products"}
    )
    assert still_ok["ok"] is True
    assert still_ok["result"]["rows"][0]["n"] == 5000
