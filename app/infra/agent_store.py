"""Agent 会话相关的元数据库存取：task 现场、session、diagnosis。"""

import json
from dataclasses import dataclass
from typing import Any

import asyncpg

from app.domain.diagnosis_contract import DiagnosisDecision


@dataclass(frozen=True, slots=True)
class AgentTaskContext:
    """诊断会话开始前，从 task/card/snapshot 读出的现场信息。"""

    task_id: int
    card_id: int
    db_id: str
    queryid: int
    sql_text: str
    task_status: str
    config: dict[str, Any]
    snapshot_id: int | None
    snapshot_params: dict[str, Any] | None
    params_source: str


def _loads_jsonb(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        return json.loads(value)
    return value


async def fetch_agent_task_context(
    conn: asyncpg.Connection, task_id: int
) -> AgentTaskContext:
    row = await conn.fetchrow(
        """
        SELECT
            t.id AS task_id,
            t.card_id,
            t.status AS task_status,
            t.config,
            c.db_id,
            c.queryid,
            c.sql_text,
            c.latest_snapshot_id
        FROM inspection.task t
        JOIN inspection.card c ON c.id = t.card_id
        WHERE t.id = $1
        """,
        task_id,
    )
    if row is None:
        raise ValueError(f"task {task_id} 不存在")

    snapshot_row = None
    if row["latest_snapshot_id"] is not None:
        snapshot_row = await conn.fetchrow(
            "SELECT id, params, params_source FROM inspection.snapshot "
            "WHERE id = $1 AND card_id = $2",
            row["latest_snapshot_id"],
            row["card_id"],
        )
    if snapshot_row is None:
        snapshot_row = await conn.fetchrow(
            "SELECT id, params, params_source FROM inspection.snapshot "
            "WHERE card_id = $1 ORDER BY id DESC LIMIT 1",
            row["card_id"],
        )

    config = _loads_jsonb(row["config"], {}) or {}
    return AgentTaskContext(
        task_id=row["task_id"],
        card_id=row["card_id"],
        db_id=row["db_id"],
        queryid=row["queryid"],
        sql_text=row["sql_text"],
        task_status=row["task_status"],
        config=dict(config),
        snapshot_id=snapshot_row["id"] if snapshot_row is not None else None,
        snapshot_params=(
            _loads_jsonb(snapshot_row["params"]) if snapshot_row is not None else None
        ),
        params_source=(
            snapshot_row["params_source"] if snapshot_row is not None else "not_required"
        ),
    )


async def resolve_task_run_id(conn: asyncpg.Connection, task_id: int) -> int:
    """找该 task 的创建 run（写 evidence 需要 run_id）；找不到回退到最近一次 run。"""
    run_id = await conn.fetchval(
        "SELECT run_id FROM inspection.event "
        "WHERE task_id = $1 AND event_type = 'task/created' AND run_id IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        task_id,
    )
    if run_id is None:
        run_id = await conn.fetchval("SELECT id FROM inspection.run ORDER BY id DESC LIMIT 1")
    if run_id is None:
        raise ValueError("元数据库里没有任何 run，无法为 evidence 关联 run_id")
    return run_id


async def create_session(
    conn: asyncpg.Connection, *, task_id: int, kind: str = "diagnosis"
) -> int:
    """新建一次会话（session_no 取同 task 同 kind 下一个序号），返回 session_id。"""
    return await conn.fetchval(
        """
        INSERT INTO inspection.session (task_id, kind, session_no, started_at)
        VALUES (
            $1,
            $2,
            (
                SELECT COALESCE(MAX(session_no), 0) + 1
                FROM inspection.session
                WHERE task_id = $1 AND kind = $2
            ),
            now()
        )
        RETURNING id
        """,
        task_id,
        kind,
    )


async def finish_session(
    conn: asyncpg.Connection,
    session_id: int,
    *,
    status: str,
    error_kind: str | None = None,
    error_detail: str | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE inspection.session
        SET status = $2,
            error_kind = $3,
            error_detail = $4,
            finished_at = now(),
            updated_at = now()
        WHERE id = $1
        """,
        session_id,
        status,
        error_kind,
        error_detail,
    )


async def insert_diagnosis(
    conn: asyncpg.Connection,
    *,
    task_id: int,
    session_id: int,
    decision: DiagnosisDecision,
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO inspection.diagnosis
            (task_id, session_id, contract_version, category, summary,
             evidence_refs, next_action, confidence)
        VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)
        RETURNING id
        """,
        task_id,
        session_id,
        decision.contract_version,
        decision.category,
        decision.summary,
        json.dumps(list(decision.evidence_refs), ensure_ascii=False),
        decision.next_action,
        decision.confidence,
    )


async def fetch_task_evidence_ids(
    conn: asyncpg.Connection, task_id: int
) -> set[int]:
    rows = await conn.fetch(
        "SELECT id FROM inspection.evidence WHERE task_id = $1", task_id
    )
    return {row["id"] for row in rows}
