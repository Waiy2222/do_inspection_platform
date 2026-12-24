"""沙箱 benchmark：受控对照采样（warmup + samples）并计算结果集哈希（design 9.3 / 11.3）。

调用约定：
- conn 必须是连到任务沙箱的 inspector_sandbox 连接；
- 调用方必须已经开启事务（建议 isolation='repeatable_read'），因为 DDL 改动要在
  同一个连接、同一个事务里才看得见；
- 本函数在原事务内执行，不会提交或回滚事务。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Any

import asyncpg

from app.domain.benchmark_stats import DurationSummary, summarize_durations
from app.domain.result_hash import DEFAULT_MAX_HASH_ROWS, result_set_hash
from app.infra.pg_params import convert_text_values, fetch_type_names, unwrap_log_literal

BENCHMARK_APPLICATION_NAME = "inspector_sandbox"


@dataclass(frozen=True, slots=True)
class BenchmarkSummary:
    warmup: int
    samples: int
    row_count: int
    result_hash: str
    p50_ms: float
    p95_ms: float
    min_ms: float
    max_ms: float
    mean_ms: float


async def _resolve_values(
    conn: asyncpg.Connection,
    stmt: asyncpg.prepared_stmt.PreparedStatement,
    parameters: Sequence[tuple[str, str]] | None,
) -> tuple[Any, ...]:
    param_types = stmt.get_parameters()
    if parameters is None:
        if param_types:
            raise ValueError(f"SQL 有 {len(param_types)} 个占位符但没有提供参数")
        return ()
    raw_by_name: dict[str, str] = {}
    for name, raw in parameters:
        if not (name.startswith("$") and name[1:].isdigit()):
            raise ValueError(f"参数名不合法：{name!r}")
        raw_by_name[name] = raw
    expected = {f"${index}" for index in range(1, len(param_types) + 1)}
    if set(raw_by_name) != expected:
        raise ValueError(
            f"参数与 SQL 占位符不匹配：期望 {sorted(expected)}，实际 {sorted(raw_by_name)}"
        )
    type_names = await fetch_type_names(conn, param_types)
    texts = [
        unwrap_log_literal(raw_by_name[f"${index}"])
        for index in range(1, len(param_types) + 1)
    ]
    return await convert_text_values(conn, type_names, texts)


async def run_benchmark(
    conn: asyncpg.Connection,
    sql: str,
    *,
    parameters: Sequence[tuple[str, str]] | None = None,
    warmup: int = 3,
    samples: int = 20,
    max_hash_rows: int = DEFAULT_MAX_HASH_ROWS,
) -> BenchmarkSummary:
    """在已有事务内对 sql 采样：warmup 次不统计，samples 次计耗时并取结果集哈希。"""
    if warmup < 0:
        raise ValueError(f"warmup 不能为负：{warmup}")
    if samples < 1:
        raise ValueError(f"samples 必须 >= 1：{samples}")
    if not conn.is_in_transaction():
        raise RuntimeError("benchmark 必须在调用方开启的事务内执行")

    await conn.execute(f"SET application_name = '{BENCHMARK_APPLICATION_NAME}'")
    await conn.execute("SET LOCAL plan_cache_mode = force_custom_plan")

    stmt = await conn.prepare(sql)
    values = await _resolve_values(conn, stmt, parameters)

    for _ in range(warmup):
        await stmt.fetch(*values)

    durations_ms: list[float] = []
    result_hash = ""
    row_count = 0
    for index in range(samples):
        started = perf_counter()
        rows = await stmt.fetch(*values)
        elapsed_ms = (perf_counter() - started) * 1000.0
        durations_ms.append(elapsed_ms)
        if index == 0:
            row_count = len(rows)
            result_hash = result_set_hash(rows, max_rows=max_hash_rows)

    summary: DurationSummary = summarize_durations(durations_ms)
    return BenchmarkSummary(
        warmup=warmup,
        samples=samples,
        row_count=row_count,
        result_hash=result_hash,
        p50_ms=summary.p50_ms,
        p95_ms=summary.p95_ms,
        min_ms=summary.min_ms,
        max_ms=summary.max_ms,
        mean_ms=summary.mean_ms,
    )
