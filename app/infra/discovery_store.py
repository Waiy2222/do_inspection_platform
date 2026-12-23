"""发现阶段的元数据库存取（app/infra）：全局运行锁 + run/card/snapshot/task 读写。"""

import json
from dataclasses import dataclass
from typing import Any

import asyncpg

from app.domain.candidate_pool import QueryStat
from app.domain.discovery_outcome import LatestTask, SnapshotOutcome
from app.domain.events import EventType, validate_event

# 全局巡检锁的固定 advisory lock key（整个平台只允许一个 run 同时运行）
RUN_ADVISORY_LOCK_KEY = 620_212_021


@dataclass(frozen=True, slots=True)
class CardState:
    id: int
    status: str
    retry_count: int
    schema_version: str


async def try_acquire_run_lock(conn: asyncpg.Connection) -> bool:
    return bool(
        await conn.fetchval("SELECT pg_try_advisory_lock($1)", RUN_ADVISORY_LOCK_KEY)
    )


async def release_run_lock(conn: asyncpg.Connection) -> bool:
    return bool(
        await conn.fetchval("SELECT pg_advisory_unlock($1)", RUN_ADVISORY_LOCK_KEY)
    )


async def create_run(conn: asyncpg.Connection, *, trigger_source: str) -> int:
    return await conn.fetchval(
        "INSERT INTO inspection.run (trigger_source) VALUES ($1) RETURNING id",
        trigger_source,
    )


async def finish_run(
    conn: asyncpg.Connection,
    run_id: int,
    *,
    status: str,
    error_kind: str | None = None,
    error_detail: str | None = None,
    note: str | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE inspection.run
        SET finished_at = now(), status = $2, error_kind = $3,
            error_detail = $4, note = $5
        WHERE id = $1
        """,
        run_id,
        status,
        error_kind,
        error_detail,
        note,
    )


async def fetch_card(
    conn: asyncpg.Connection, db_id: str, queryid: int
) -> CardState | None:
    row = await conn.fetchrow(
        "SELECT id, status, retry_count, schema_version FROM inspection.card "
        "WHERE db_id = $1 AND queryid = $2",
        db_id,
        queryid,
    )
    if row is None:
        return None
    return CardState(
        id=row["id"],
        status=row["status"],
        retry_count=row["retry_count"],
        schema_version=row["schema_version"],
    )


async def fetch_recent_screen_verdicts(
    conn: asyncpg.Connection, card_id: int, *, limit: int
) -> tuple[str | None, ...]:
    """按时间倒序取这张卡最近 limit 条快照的 screen_verdict。"""
    rows = await conn.fetch(
        "SELECT screen_verdict FROM inspection.snapshot "
        "WHERE card_id = $1 ORDER BY id DESC LIMIT $2",
        card_id,
        limit,
    )
    return tuple(row["screen_verdict"] for row in rows)


async def invalidate_old_tasks(
    conn: asyncpg.Connection, card_id: int, *, old_schema_version: str
) -> list[int]:
    """表结构变化时，把旧 schema_version 下还没结束的 task 标为 invalidated。"""
    rows = await conn.fetch(
        """
        UPDATE inspection.task
        SET status = 'invalidated', error_kind = 'schema_changed',
            finished_at = now(), updated_at = now()
        WHERE card_id = $1
          AND schema_version = $2
          AND status IN ('pending', 'diagnosing', 'optimizing')
        RETURNING id
        """,
        card_id,
        old_schema_version,
    )
    return [row["id"] for row in rows]


async def insert_evidence(
    conn: asyncpg.Connection,
    *,
    run_id: int,
    card_id: int,
    tool_name: str,
    tool_version: str,
    target: dict[str, Any] | None,
    input_data: dict[str, Any] | None,
    status: str,
    error: str | None,
    duration_ms: float | None,
    server_version: str | None,
    payload: dict[str, Any] | None,
    task_id: int | None = None,
    step_id: int | None = None,
    raw_ref: str | None = None,
    raw_hash: str | None = None,
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO inspection.evidence
            (run_id, card_id, task_id, step_id, tool_name, tool_version,
             target, input, status, error, duration_ms, server_version,
             payload, raw_ref, raw_hash)
        VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9, $10,
                $11, $12, $13::jsonb, $14, $15)
        RETURNING id
        """,
        run_id,
        card_id,
        task_id,
        step_id,
        tool_name,
        tool_version,
        None if target is None else json.dumps(target, ensure_ascii=False),
        None if input_data is None else json.dumps(input_data, ensure_ascii=False),
        status,
        error,
        duration_ms,
        server_version,
        None if payload is None else json.dumps(payload, ensure_ascii=False),
        raw_ref,
        raw_hash,
    )


async def fetch_latest_task(
    conn: asyncpg.Connection, card_id: int, schema_version: str
) -> LatestTask | None:
    row = await conn.fetchrow(
        """
        SELECT status, retry_no
        FROM inspection.task
        WHERE card_id = $1 AND schema_version = $2
        ORDER BY retry_no DESC, id DESC
        LIMIT 1
        """,
        card_id,
        schema_version,
    )
    if row is None:
        return None
    return LatestTask(status=row["status"], retry_no=row["retry_no"])


async def upsert_card(
    conn: asyncpg.Connection,
    *,
    db_id: str,
    queryid: int,
    sql_text: str,
    schema_version: str,
    schema_version_algo: int,
    status: str,
    retry_count: int | None,
) -> int:
    """按 (db_id, queryid) 插入或更新卡片；retry_count=None 时保留旧值。"""
    return await conn.fetchval(
        """
        INSERT INTO inspection.card
            (db_id, queryid, sql_text, schema_version, schema_version_algo, status, retry_count)
        VALUES ($1, $2, $3, $4, $5, $6, COALESCE($7, 0))
        ON CONFLICT (db_id, queryid) DO UPDATE SET
            sql_text = EXCLUDED.sql_text,
            last_seen = now(),
            schema_version = EXCLUDED.schema_version,
            schema_version_algo = EXCLUDED.schema_version_algo,
            status = EXCLUDED.status,
            retry_count = COALESCE($7, inspection.card.retry_count)
        RETURNING id
        """,
        db_id,
        queryid,
        sql_text,
        schema_version,
        schema_version_algo,
        status,
        retry_count,
    )


async def insert_snapshot(
    conn: asyncpg.Connection,
    *,
    run_id: int,
    card_id: int,
    stat: QueryStat,
    snapshot: SnapshotOutcome,
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO inspection.snapshot
            (run_id, card_id, calls, mean_ms, total_ms, rows, shared_blks_read,
             temp_blks_written, stddev_ms, min_ms, max_ms,
             params, params_source, screen_verdict, screen_reason, screen_detail)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                $12::jsonb, $13, $14, $15, $16::jsonb)
        RETURNING id
        """,
        run_id,
        card_id,
        stat.calls,
        stat.mean_ms,
        stat.total_ms,
        stat.rows,
        stat.shared_blks_read,
        stat.temp_blks_written,
        stat.stddev_ms,
        stat.min_ms,
        stat.max_ms,
        None if snapshot.params is None else json.dumps(snapshot.params, ensure_ascii=False),
        snapshot.params_source,
        snapshot.screen_verdict,
        snapshot.screen_reason,
        json.dumps(snapshot.screen_detail, ensure_ascii=False),
    )


async def insert_task(
    conn: asyncpg.Connection,
    *,
    card_id: int,
    schema_version: str,
    retry_no: int,
    config: dict[str, Any],
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO inspection.task (card_id, schema_version, retry_no, config)
        VALUES ($1, $2, $3, $4::jsonb)
        RETURNING id
        """,
        card_id,
        schema_version,
        retry_no,
        json.dumps(config, ensure_ascii=False),
    )


async def insert_event(
    conn: asyncpg.Connection,
    *,
    event_type: str,
    run_id: int | None = None,
    card_id: int | None = None,
    task_id: int | None = None,
    session_id: int | None = None,
    seq: int | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """追加一条业务事件（只 INSERT，不更新；写入前按事件注册表校验）。"""
    validate_event(
        event_type,
        run_id=run_id,
        card_id=card_id,
        task_id=task_id,
        session_id=session_id,
        seq=seq,
        payload=payload,
    )
    return await conn.fetchval(
        """
        INSERT INTO inspection.event
            (event_type, run_id, card_id, task_id, session_id, seq, payload)
        VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
        RETURNING id
        """,
        event_type,
        run_id,
        card_id,
        task_id,
        session_id,
        seq,
        json.dumps(payload or {}, ensure_ascii=False),
    )


async def reconcile_stale_runs(conn: asyncpg.Connection) -> list[int]:
    """启动对账：把上次进程被杀后遗留的 running run 收敛为 failed/process_restart。"""
    rows = await conn.fetch(
        "SELECT id FROM inspection.run WHERE status = 'running' ORDER BY id"
    )
    reconciled: list[int] = []
    for row in rows:
        run_id = row["id"]
        await finish_run(
            conn,
            run_id,
            status="failed",
            error_kind="process_restart",
            error_detail="inspection process stopped before finishing",
        )
        await insert_event(
            conn,
            event_type=EventType.RUN_FINISHED,
            run_id=run_id,
            payload={
                "status": "failed",
                "error_kind": "process_restart",
                "error_detail": "inspection process stopped before finishing",
                "candidate_count": 0,
                "snapshot_count": 0,
                "task_count": 0,
                "failed_count": 0,
            },
        )
        reconciled.append(run_id)
    return reconciled


async def update_card_latest(
    conn: asyncpg.Connection,
    card_id: int,
    *,
    snapshot_id: int,
    task_id: int | None,
) -> None:
    await conn.execute(
        """
        UPDATE inspection.card
        SET latest_snapshot_id = $2,
            latest_task_id = COALESCE($3, latest_task_id)
        WHERE id = $1
        """,
        card_id,
        snapshot_id,
        task_id,
    )
