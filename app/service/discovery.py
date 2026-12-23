"""第 1 跳「发现」编排：把读取、校验、聚合、候选池、日志参数、初筛落库串起来。

对外入口：
- run_discovery(meta_conn, target_conn, ...)  连接由调用方提供（便于测试回滚）
- execute_discovery(settings)                开连接 + 全局 advisory lock + 事务（CLI 用）
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
from time import perf_counter
from typing import Any

import asyncpg
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings, load_global_config
from app.domain.candidate_pool import Candidate, filter_candidates
from app.domain.discovery_outcome import (
    CANNOT_SCREEN_HUMAN_THRESHOLD,
    assemble_candidate_outcome,
    check_task_gate,
)
from app.domain.events import EventType
from app.domain.log_params import (
    SnapshotParams,
    match_log_entries,
    resolve_snapshot_params,
)
from app.domain.query_log import QueryLogEntry
from app.domain.schema_version import (
    SCHEMA_VERSION_ALGO,
    SchemaParseError,
    compute_schema_version,
)
from app.domain.screening import (
    ParamInfo,
    ScreenInput,
    ScreenResult,
    screen_query,
    single_scan_relation,
)
from app.domain.stats_aggregation import aggregate_by_queryid
from app.domain.stats_validation import has_placeholders
from app.infra.discovery_store import (
    create_run,
    fetch_card,
    fetch_latest_task,
    fetch_recent_screen_verdicts,
    finish_run,
    insert_event,
    insert_evidence,
    insert_snapshot,
    insert_task,
    invalidate_old_tasks,
    reconcile_stale_runs,
    release_run_lock,
    try_acquire_run_lock,
    update_card_latest,
    upsert_card,
)
from app.infra.explain import explain_generic_plan, explain_query
from app.infra.log_cursor_store import fetch_log_cursor, upsert_log_cursor
from app.infra.query_log import read_new_log_entries
from app.infra.schema_version import compute_target_schema_version
from app.infra.table_stats import read_table_stats
from app.infra.target_stats import (
    TargetDataIntegrityError,
    TargetReadError,
    fetch_target_stats,
    to_asyncpg_dsn,
)


class DiscoveryAlreadyRunningError(Exception):
    """全局 advisory lock 被占用：已有巡检在跑。"""


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    run_id: int | None
    status: str
    candidate_count: int = 0
    snapshot_count: int = 0
    task_count: int = 0
    failed_count: int = 0
    error_kind: str | None = None
    error_detail: str | None = None


def target_identity(target_database_url: str) -> tuple[str, str]:
    """从目标库 DSN 里取出 (库名, 平台用户名)，用于过滤日志。"""
    url = make_url(target_database_url)
    if not url.database or not url.username:
        raise ValueError("target database URL must include username and database")
    return url.database, url.username


def _plan_hash(plan: dict[str, Any]) -> str:
    canonical = json.dumps(
        plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ScreeningEvidence:
    """初筛 EXPLAIN 要写进 evidence 表的内容（除 run/card/时间等外）。"""

    target: dict[str, Any]
    input: dict[str, Any]
    status: str
    error: str | None
    duration_ms: float
    payload: dict[str, Any] | None
    raw_hash: str | None


async def _resolve_schema_version(
    target_conn: asyncpg.Connection, query: str, snapshot_params: SnapshotParams
) -> str:
    """优先用统计里的 SQL 算 schema_version；解析不了再试日志里的原始 SQL。"""
    candidate_sqls = [query]
    params = snapshot_params.params
    if isinstance(params, dict):
        for sample in params.get("samples", []):
            sql = sample.get("sql") if isinstance(sample, dict) else None
            if isinstance(sql, str) and sql not in candidate_sqls:
                candidate_sqls.append(sql)
    for sql in candidate_sqls:
        try:
            return await compute_target_schema_version(target_conn, sql)
        except SchemaParseError:
            continue
    return compute_schema_version([])


async def _screen_candidate(
    *,
    target_conn: asyncpg.Connection,
    target_database_url: str,
    db_name: str,
    candidate: Candidate,
    snapshot_params: SnapshotParams,
) -> tuple[ScreenResult, ScreeningEvidence]:
    stat = candidate.stat
    explain_sql = stat.query
    raw_parameters: dict[str, Any] | None = None
    use_generic = False
    if snapshot_params.params_source == "log_sample":
        samples = (snapshot_params.params or {}).get("samples") or []
        sample = samples[0] if samples else None
        if sample is None:
            use_generic = True
        else:
            explain_sql = str(sample["sql"])
            sample_parameters = sample.get("parameters") or {}
            raw_parameters = dict(sample_parameters) if sample_parameters else None
    elif snapshot_params.params_source == "not_required":
        pass
    else:
        use_generic = True

    started = perf_counter()
    if use_generic:
        explain_result = await explain_generic_plan(
            target_database_url, explain_sql
        )
    elif raw_parameters:
        explain_result = await explain_query(
            target_conn, explain_sql, parameters=tuple(raw_parameters.items())
        )
    else:
        explain_result = await explain_query(target_conn, explain_sql)
    duration_ms = (perf_counter() - started) * 1000.0

    plan = explain_result.plan
    target_info: dict[str, Any] = {"db": db_name}
    table_stats = None
    if plan is not None:
        relation = single_scan_relation(plan)
        if relation is not None:
            schema, table = relation
            target_info = {"db": db_name, "schema": schema, "table": table}
            table_stats = await read_table_stats(target_conn, schema, table)

    screen_result = screen_query(
        ScreenInput(
            stat=stat,
            plan=plan,
            table_stats=table_stats,
            params=ParamInfo(
                has_placeholders=has_placeholders(stat.query),
                plan_source=explain_result.plan_source,
            ),
        )
    )
    ok = plan is not None
    evidence = ScreeningEvidence(
        target=target_info,
        input={
            "sql": explain_sql,
            "parameters": raw_parameters,
            "plan_source": explain_result.plan_source,
        },
        status="ok" if ok else "error",
        error=None if ok else "explain did not return a plan",
        duration_ms=duration_ms,
        payload={"plan": plan} if plan is not None else None,
        raw_hash=_plan_hash(plan) if plan is not None else None,
    )
    return screen_result, evidence


async def _finish_run_with_event(
    meta_conn: asyncpg.Connection,
    run_id: int,
    *,
    status: str,
    error_kind: str | None = None,
    error_detail: str | None = None,
    note: str | None = None,
    candidate_count: int = 0,
    snapshot_count: int = 0,
    task_count: int = 0,
    failed_count: int = 0,
) -> None:
    """改 run 状态并同事务追加 run/finished 事件。"""
    await finish_run(
        meta_conn,
        run_id,
        status=status,
        error_kind=error_kind,
        error_detail=error_detail,
        note=note,
    )
    await insert_event(
        meta_conn,
        event_type=EventType.RUN_FINISHED,
        run_id=run_id,
        payload={
            "status": status,
            "error_kind": error_kind,
            "error_detail": error_detail,
            "candidate_count": candidate_count,
            "snapshot_count": snapshot_count,
            "task_count": task_count,
            "failed_count": failed_count,
        },
    )


async def _process_candidate(
    meta_conn: asyncpg.Connection,
    target_conn: asyncpg.Connection,
    *,
    run_id: int,
    candidate: Candidate,
    matched: dict[int, tuple[QueryLogEntry, ...]],
    target_database_url: str,
    db_name: str,
    server_version: str | None,
    config: dict[str, Any],
) -> bool:
    """处理单条候选并在当前事务里写 card/snapshot/task/evidence；返回是否新建了 task。"""
    stat = candidate.stat
    entries = matched.get(stat.queryid, ())
    snapshot_params = resolve_snapshot_params(stat.query, entries)
    schema_version = await _resolve_schema_version(target_conn, stat.query, snapshot_params)

    card_state = await fetch_card(meta_conn, db_name, stat.queryid)
    if card_state is not None and card_state.schema_version != schema_version:
        invalidated_ids = await invalidate_old_tasks(
            meta_conn, card_state.id, old_schema_version=card_state.schema_version
        )
        for invalidated_id in invalidated_ids:
            await insert_event(
                meta_conn,
                event_type=EventType.TASK_INVALIDATED,
                run_id=run_id,
                card_id=card_state.id,
                task_id=invalidated_id,
                payload={
                    "reason": "schema_changed",
                    "old_schema_version": card_state.schema_version,
                    "new_schema_version": schema_version,
                },
            )
    latest_task = None
    prior_cannot_screen_streak = 0
    if card_state is not None:
        latest_task = await fetch_latest_task(meta_conn, card_state.id, schema_version)
        recent_verdicts = await fetch_recent_screen_verdicts(
            meta_conn,
            card_state.id,
            limit=CANNOT_SCREEN_HUMAN_THRESHOLD - 1,
        )
        for verdict in recent_verdicts:
            if verdict == "cannot_screen":
                prior_cannot_screen_streak += 1
            else:
                break

    gate = check_task_gate(candidate, latest_task)
    screening: ScreenResult | None = None
    screening_evidence: ScreeningEvidence | None = None
    if gate.should_screen:
        screening, screening_evidence = await _screen_candidate(
            target_conn=target_conn,
            target_database_url=target_database_url,
            db_name=db_name,
            candidate=candidate,
            snapshot_params=snapshot_params,
        )

    outcome = assemble_candidate_outcome(
        candidate=candidate,
        latest_task=latest_task,
        snapshot_params=snapshot_params,
        screening=screening,
        prior_cannot_screen_streak=prior_cannot_screen_streak,
    )

    card_id = await upsert_card(
        meta_conn,
        db_id=db_name,
        queryid=stat.queryid,
        sql_text=stat.query,
        schema_version=schema_version,
        schema_version_algo=SCHEMA_VERSION_ALGO,
        status=outcome.card_status,
        retry_count=outcome.task_retry_no if outcome.create_task else None,
    )
    if screening_evidence is not None:
        await insert_evidence(
            meta_conn,
            run_id=run_id,
            card_id=card_id,
            tool_name="explain_query",
            tool_version="1",
            target=screening_evidence.target,
            input_data=screening_evidence.input,
            status=screening_evidence.status,
            error=screening_evidence.error,
            duration_ms=screening_evidence.duration_ms,
            server_version=server_version,
            payload=screening_evidence.payload,
            raw_ref=None,
            raw_hash=screening_evidence.raw_hash,
        )
    snapshot_id = await insert_snapshot(
        meta_conn,
        run_id=run_id,
        card_id=card_id,
        stat=stat,
        snapshot=outcome.snapshot,
    )
    task_id = None
    if outcome.create_task:
        task_id = await insert_task(
            meta_conn,
            card_id=card_id,
            schema_version=schema_version,
            retry_no=outcome.task_retry_no,
            config=config,
        )
        await insert_event(
            meta_conn,
            event_type=EventType.TASK_CREATED,
            run_id=run_id,
            card_id=card_id,
            task_id=task_id,
            payload={
                "schema_version": schema_version,
                "retry_no": outcome.task_retry_no,
            },
        )
    previous_status = card_state.status if card_state is not None else None
    if outcome.card_status != previous_status and outcome.card_status in (
        "excluded",
        "needs_human",
    ):
        await insert_event(
            meta_conn,
            event_type=(
                EventType.CARD_EXCLUDED
                if outcome.card_status == "excluded"
                else EventType.CARD_NEEDS_HUMAN
            ),
            run_id=run_id,
            card_id=card_id,
            payload={
                "from_status": previous_status,
                "to_status": outcome.card_status,
                "screen_verdict": outcome.snapshot.screen_verdict,
                "screen_reason": outcome.snapshot.screen_reason,
            },
        )
    await update_card_latest(meta_conn, card_id, snapshot_id=snapshot_id, task_id=task_id)
    return outcome.create_task


async def run_discovery(
    meta_conn: asyncpg.Connection,
    target_conn: asyncpg.Connection,
    *,
    target_database_url: str,
    target_log_dir: str | Path | None = None,
    now: datetime | None = None,
    trigger_source: str = "manual",
    frozen_config: dict[str, Any] | None = None,
) -> DiscoveryReport:
    """执行一轮发现并把结果写入元数据库（run/card/snapshot/task/log_cursor）。"""
    current_time = now if now is not None else datetime.now(timezone.utc)
    db_name, platform_user = target_identity(target_database_url)
    config = (
        dict(frozen_config) if frozen_config is not None else load_global_config()
    )
    run_id = await create_run(meta_conn, trigger_source=trigger_source)
    await insert_event(
        meta_conn,
        event_type=EventType.RUN_STARTED,
        run_id=run_id,
        payload={"trigger_source": trigger_source},
    )

    try:
        stats_snapshot = await fetch_target_stats(target_conn, now=current_time)
    except (TargetDataIntegrityError, TargetReadError) as exc:
        error_kind = (
            "target_data_integrity"
            if isinstance(exc, TargetDataIntegrityError)
            else "target_read_error"
        )
        error_detail = str(exc)
        logger.error(
            "目标库读取失败 run#%s error_kind=%s: %s",
            run_id,
            error_kind,
            error_detail,
        )
        await _finish_run_with_event(
            meta_conn,
            run_id,
            status="failed",
            error_kind=error_kind,
            error_detail=error_detail,
        )
        return DiscoveryReport(
            run_id=run_id,
            status="failed",
            error_kind=error_kind,
            error_detail=error_detail,
        )

    try:
        server_version = await target_conn.fetchval("SHOW server_version")
    except asyncpg.PostgresError:
        server_version = None

    if stats_snapshot.issues:
        await insert_event(
            meta_conn,
            event_type=EventType.RUN_VALIDATION_ISSUES,
            run_id=run_id,
            payload={
                "issues": [
                    {
                        "level": issue.level,
                        "code": issue.code,
                        "field": issue.field,
                        "queryid": issue.queryid,
                        "detail": issue.detail,
                    }
                    for issue in stats_snapshot.issues
                ]
            },
        )
        issue_text = "; ".join(
            f"{issue.level}/{issue.code} queryid={issue.queryid} "
            f"field={issue.field} detail={issue.detail}"
            for issue in stats_snapshot.issues
        )
        logger.warning(
            "校验发现 %d 个行级问题 run#%s: %s",
            len(stats_snapshot.issues),
            run_id,
            issue_text,
        )

    aggregated = aggregate_by_queryid(
        stats_snapshot.stats, platform_userid=stats_snapshot.platform_userid
    )
    candidates = filter_candidates(
        aggregated,
        stats_reset=stats_snapshot.stats_reset,
        now=current_time,
        platform_userid=stats_snapshot.platform_userid,
    )

    try:
        stored_cursor = await fetch_log_cursor(meta_conn, db_name)
        if target_log_dir is None:
            entries: list[QueryLogEntry] = []
            new_cursor = stored_cursor
        else:
            entries, new_cursor = read_new_log_entries(target_log_dir, stored_cursor)
    except OSError as exc:
        error_kind = "log_read_error"
        error_detail = str(exc)
        logger.error(
            "日志目录读取失败 run#%s: %s",
            run_id,
            error_detail,
            exc_info=True,
        )
        await _finish_run_with_event(
            meta_conn,
            run_id,
            status="failed",
            error_kind=error_kind,
            error_detail=error_detail,
            candidate_count=len(candidates),
        )
        return DiscoveryReport(
            run_id=run_id,
            status="failed",
            candidate_count=len(candidates),
            error_kind=error_kind,
            error_detail=error_detail,
        )

    matched = match_log_entries(
        entries,
        query_ids=[candidate.stat.queryid for candidate in candidates],
        database_name=db_name,
        platform_user=platform_user,
    )

    snapshot_count = 0
    task_count = 0
    failures: list[str] = []
    for candidate in candidates:
        try:
            async with meta_conn.transaction():
                created_task = await _process_candidate(
                    meta_conn,
                    target_conn,
                    run_id=run_id,
                    candidate=candidate,
                    matched=matched,
                    target_database_url=target_database_url,
                    db_name=db_name,
                    server_version=server_version,
                    config=config,
                )
        except Exception as exc:  # 单卡失败不影响其他候选
            logger.exception(
                "候选处理失败 run#%s queryid=%s",
                run_id,
                candidate.stat.queryid,
            )
            failures.append(
                f"queryid={candidate.stat.queryid}: {type(exc).__name__}: {exc}"
            )
            continue
        snapshot_count += 1
        if created_task:
            task_count += 1

    if target_log_dir is not None:
        await upsert_log_cursor(meta_conn, db_name, new_cursor)

    if failures and snapshot_count == 0:
        status = "failed"
    elif failures:
        status = "partial_failed"
    else:
        status = "completed"
    error_kind = "candidate_failed" if failures else None
    error_detail = "; ".join(failures)[:2000] if failures else None
    note = (
        f"candidates={len(candidates)} snapshots={snapshot_count} "
        f"tasks={task_count} failed={len(failures)}"
    )
    await _finish_run_with_event(
        meta_conn,
        run_id,
        status=status,
        error_kind=error_kind,
        error_detail=error_detail,
        note=note,
        candidate_count=len(candidates),
        snapshot_count=snapshot_count,
        task_count=task_count,
        failed_count=len(failures),
    )
    return DiscoveryReport(
        run_id=run_id,
        status=status,
        candidate_count=len(candidates),
        snapshot_count=snapshot_count,
        task_count=task_count,
        failed_count=len(failures),
        error_kind=error_kind,
        error_detail=error_detail,
    )


async def execute_discovery(
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    trigger_source: str = "manual",
    frozen_config: dict[str, Any] | None = None,
) -> DiscoveryReport:
    """CLI 入口：连元数据库/目标库，拿全局 advisory lock，跑一轮发现。"""
    settings = settings or get_settings()
    meta_conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    try:
        if not await try_acquire_run_lock(meta_conn):
            raise DiscoveryAlreadyRunningError("another discovery run is already in progress")
        try:
            async with meta_conn.transaction():
                reconciled = await reconcile_stale_runs(meta_conn)
            if reconciled:
                logger.warning(
                    "启动对账：%d 个僵死 running run 收敛为 failed/process_restart: %s",
                    len(reconciled),
                    reconciled,
                )
            try:
                target_conn = await asyncpg.connect(
                    to_asyncpg_dsn(settings.target_database_url)
                )
            except (asyncpg.PostgresError, OSError, TimeoutError):
                error_kind = "target_unavailable"
                error_detail = "failed to connect to target database"
                logger.error("目标库连接失败 error_kind=%s: %s", error_kind, error_detail)
                async with meta_conn.transaction():
                    run_id = await create_run(meta_conn, trigger_source=trigger_source)
                    await insert_event(
                        meta_conn,
                        event_type=EventType.RUN_STARTED,
                        run_id=run_id,
                        payload={"trigger_source": trigger_source},
                    )
                    await _finish_run_with_event(
                        meta_conn,
                        run_id,
                        status="failed",
                        error_kind=error_kind,
                        error_detail=error_detail,
                    )
                return DiscoveryReport(
                    run_id=run_id,
                    status="failed",
                    error_kind=error_kind,
                    error_detail=error_detail,
                )
            try:
                async with meta_conn.transaction():
                    return await run_discovery(
                        meta_conn,
                        target_conn,
                        target_database_url=settings.target_database_url,
                        target_log_dir=settings.target_log_dir,
                        now=now,
                        trigger_source=trigger_source,
                        frozen_config=frozen_config,
                    )
            finally:
                await target_conn.close()
        finally:
            await release_run_lock(meta_conn)
    finally:
        await meta_conn.close()
