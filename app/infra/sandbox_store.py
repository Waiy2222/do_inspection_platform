"""沙箱优化阶段的元数据库存取：proposal / attempt 写入与查询。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import asyncpg

from app.domain.proposal_contract import ProposalDecision


@dataclass(frozen=True, slots=True)
class AttemptState:
    id: int
    proposal_id: int
    session_id: int
    round_no: int
    verdict: str
    failure_reason: str | None


async def insert_proposal(
    conn: asyncpg.Connection,
    *,
    task_id: int,
    session_id: int,
    decision: ProposalDecision,
    raw: dict[str, Any],
) -> int:
    target_schema = decision.target.schema if decision.target else None
    target_table = decision.target.name if decision.target else None
    return await conn.fetchval(
        """
        INSERT INTO inspection.proposal
            (task_id, session_id, contract_version, kind, sql,
             target_schema, target_table, rationale, evidence_refs,
             expected_effect, risk, raw)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10, $11, $12::jsonb)
        RETURNING id
        """,
        task_id,
        session_id,
        decision.contract_version,
        decision.kind,
        decision.sql,
        target_schema,
        target_table,
        decision.rationale,
        json.dumps(list(decision.evidence_refs), ensure_ascii=False),
        decision.expected_effect,
        decision.risk,
        json.dumps(raw, ensure_ascii=False),
    )


async def insert_attempt(
    conn: asyncpg.Connection,
    *,
    task_id: int,
    proposal_id: int,
    session_id: int,
    round_no: int,
    sql_before: str,
    sql_after: str,
    warmup: int,
    samples: int,
    baseline_p50_ms: float,
    baseline_p95_ms: float,
    after_p50_ms: float,
    after_p95_ms: float,
    p50_improvement: float | None,
    p95_improvement: float | None,
    hash_before: str,
    hash_after: str,
    hash_match: bool,
    row_count: int,
    verdict: str,
    failure_reason: str | None,
) -> int:
    return await conn.fetchval(
        """
        INSERT INTO inspection.attempt
            (task_id, proposal_id, session_id, round_no,
             sql_before, sql_after, warmup, samples,
             baseline_p50_ms, baseline_p95_ms, after_p50_ms, after_p95_ms,
             p50_improvement, p95_improvement,
             hash_before, hash_after, hash_match, row_count,
             verdict, failure_reason)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                $13, $14, $15, $16, $17, $18, $19, $20)
        RETURNING id
        """,
        task_id,
        proposal_id,
        session_id,
        round_no,
        sql_before,
        sql_after,
        warmup,
        samples,
        baseline_p50_ms,
        baseline_p95_ms,
        after_p50_ms,
        after_p95_ms,
        p50_improvement,
        p95_improvement,
        hash_before,
        hash_after,
        hash_match,
        row_count,
        verdict,
        failure_reason,
    )


async def count_task_attempts(conn: asyncpg.Connection, task_id: int) -> int:
    count = await conn.fetchval(
        "SELECT count(*) FROM inspection.attempt WHERE task_id = $1", task_id
    )
    return int(count or 0)


async def fetch_latest_attempt(
    conn: asyncpg.Connection, task_id: int
) -> AttemptState | None:
    row = await conn.fetchrow(
        """
        SELECT id, proposal_id, session_id, round_no, verdict, failure_reason
        FROM inspection.attempt
        WHERE task_id = $1
        ORDER BY round_no DESC
        LIMIT 1
        """,
        task_id,
    )
    if row is None:
        return None
    return AttemptState(
        id=row["id"],
        proposal_id=row["proposal_id"],
        session_id=row["session_id"],
        round_no=row["round_no"],
        verdict=row["verdict"],
        failure_reason=row["failure_reason"],
    )
