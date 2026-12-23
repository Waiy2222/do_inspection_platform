"""发现编排集成测试：真连 db_inspection 与 sample_target（元数据库事务回滚，不留脏数据）。"""

import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings, load_global_config
from app.domain.stats_validation import ValidationIssue
from app.infra.discovery_store import (
    RUN_ADVISORY_LOCK_KEY,
    reconcile_stale_runs,
)
from app.infra.log_cursor_store import upsert_log_cursor
from app.infra.query_log import LogCursor
from app.infra.target_stats import TargetStatsSnapshot, to_asyncpg_dsn
from app.service.discovery import (
    DiscoveryAlreadyRunningError,
    execute_discovery,
    run_discovery,
)

pytestmark = pytest.mark.integration

_MARKER_SQL = "SELECT id, category FROM products WHERE name = 'marker_e2e'"
_MARKER_NORMALIZED = "SELECT id, category FROM products WHERE name = $1"


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def db_pair(settings):
    meta = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    target = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    tx = meta.transaction()
    await tx.start()
    try:
        yield meta, target
    finally:
        await tx.rollback()
        await target.close()
        await meta.close()


async def _run_postgres_queries(settings: Settings, sql: str, times: int = 20) -> None:
    """以 postgres 角色在 sample_target 上跑标记查询，制造一条非平台用户的候选。"""
    url = make_url(settings.target_database_url)
    dsn = f"postgresql://postgres@{url.host}:{url.port}/{url.database}"
    conn = await asyncpg.connect(dsn)
    try:
        for _ in range(times):
            await conn.fetch(sql)
    finally:
        await conn.close()


async def _run_postgres_marker(settings: Settings, times: int = 20) -> None:
    await _run_postgres_queries(settings, _MARKER_SQL, times)


async def _find_marker_queryid(target, normalized_query: str) -> int:
    queryid = await target.fetchval(
        "SELECT queryid FROM pg_stat_statements WHERE query = $1 "
        "ORDER BY calls DESC LIMIT 1",
        normalized_query,
    )
    assert queryid is not None, f"pg_stat_statements 里找不到：{normalized_query}"
    return queryid


async def _card_snapshot(meta, run_id: int, queryid: int):
    return await meta.fetchrow(
        """
        SELECT c.id AS card_id, c.status AS card_status, c.retry_count,
               c.latest_task_id, c.latest_snapshot_id,
               s.id AS snapshot_id, s.params_source, s.screen_verdict,
               s.screen_reason, s.screen_detail, s.params
        FROM inspection.card c
        JOIN inspection.snapshot s
          ON s.card_id = c.id AND s.run_id = $2
        WHERE c.db_id = 'sample_target' AND c.queryid = $1
        """,
        queryid,
        run_id,
    )


async def test_run_discovery_end_to_end_and_idempotent_gate(settings, tmp_path):
    await _run_postgres_marker(settings)
    meta = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    target = await asyncpg.connect(to_asyncpg_dsn(settings.target_database_url))
    tx = meta.transaction()
    await tx.start()
    try:
        now = datetime.now(timezone.utc)
        marker_qid = await _find_marker_queryid(target, _MARKER_NORMALIZED)
        report = await run_discovery(
            meta,
            target,
            target_database_url=settings.target_database_url,
            target_log_dir=tmp_path,
            now=now,
            frozen_config={"warmup": 3},
        )

        assert report.status == "completed"
        assert report.candidate_count >= 1
        assert report.snapshot_count == report.candidate_count
        assert report.failed_count == 0
        assert report.run_id is not None

        run_row = await meta.fetchrow(
            "SELECT status, finished_at, note, error_kind FROM inspection.run WHERE id = $1",
            report.run_id,
        )
        assert run_row["status"] == "completed"
        assert run_row["finished_at"] is not None
        assert "candidates=" in run_row["note"]
        assert run_row["error_kind"] is None

        marker_card = await meta.fetchrow(
            "SELECT id, queryid, status, schema_version, schema_version_algo, "
            "latest_snapshot_id, latest_task_id "
            "FROM inspection.card WHERE db_id = 'sample_target' AND queryid = $1",
            marker_qid,
        )
        assert marker_card is not None
        assert len(marker_card["schema_version"]) == 64
        assert marker_card["schema_version_algo"] == 1
        assert marker_card["status"] == "pending"
        assert marker_card["latest_snapshot_id"] is not None
        assert marker_card["latest_task_id"] is not None

        snapshot_row = await meta.fetchrow(
            "SELECT params_source, screen_verdict, screen_reason, screen_detail "
            "FROM inspection.snapshot WHERE run_id = $1 AND card_id = $2",
            report.run_id,
            marker_card["id"],
        )
        assert snapshot_row["params_source"] == "none"
        assert snapshot_row["screen_verdict"] == "has_room"
        assert snapshot_row["screen_reason"] == "no_shape_matched"
        assert json.loads(snapshot_row["screen_detail"])["plan_source"] == "prod_generic"

        task_row = await meta.fetchrow(
            "SELECT id, status, retry_no, schema_version, config "
            "FROM inspection.task WHERE card_id = $1",
            marker_card["id"],
        )
        assert task_row is not None
        assert task_row["status"] == "pending"
        assert task_row["retry_no"] == 0
        assert task_row["schema_version"] == marker_card["schema_version"]
        assert json.loads(task_row["config"]) == {"warmup": 3}
        assert marker_card["latest_task_id"] == task_row["id"]

        evidence_row = await meta.fetchrow(
            "SELECT tool_name, tool_version, task_id, step_id, target, input, status, "
            "error, duration_ms, server_version, payload, raw_ref, raw_hash "
            "FROM inspection.evidence WHERE run_id = $1 AND card_id = $2",
            report.run_id,
            marker_card["id"],
        )
        assert evidence_row is not None
        assert evidence_row["tool_name"] == "explain_query"
        assert evidence_row["tool_version"] == "1"
        assert evidence_row["task_id"] is None
        assert evidence_row["step_id"] is None
        assert json.loads(evidence_row["target"]) == {
            "db": "sample_target",
            "schema": "public",
            "table": "products",
        }
        evidence_input = json.loads(evidence_row["input"])
        assert evidence_input["sql"] == _MARKER_NORMALIZED
        assert evidence_input["parameters"] is None
        assert evidence_input["plan_source"] == "prod_generic"
        assert evidence_row["status"] == "ok"
        assert evidence_row["error"] is None
        assert evidence_row["duration_ms"] >= 0
        assert evidence_row["server_version"]
        assert evidence_row["raw_ref"] is None
        assert len(evidence_row["raw_hash"]) == 64
        evidence_payload = json.loads(evidence_row["payload"])
        assert isinstance(evidence_payload["plan"], dict)

        cursor_before = await meta.fetchrow(
            "SELECT file_name, byte_offset FROM inspection.log_cursor WHERE db_id = $1",
            "sample_target",
        )

        events = await meta.fetch(
            "SELECT event_type, card_id, task_id, payload FROM inspection.event "
            "WHERE run_id = $1 ORDER BY id",
            report.run_id,
        )
        assert events[0]["event_type"] == "run/started"
        assert json.loads(events[0]["payload"]) == {
            "trigger_source": "manual",
        }
        last = events[-1]
        assert last["event_type"] == "run/finished"
        assert not any(
            e["event_type"] == "run/validation_issues" for e in events
        ), "没有校验问题时不写 validation_issues 事件"
        finished_payload = json.loads(last["payload"])
        assert finished_payload["status"] == "completed"
        assert finished_payload["error_kind"] is None
        assert finished_payload["candidate_count"] == report.candidate_count
        assert finished_payload["task_count"] == report.task_count
        task_events = [
            e
            for e in events
            if e["event_type"] == "task/created" and e["card_id"] == marker_card["id"]
        ]
        assert len(task_events) == 1
        assert task_events[0]["task_id"] == task_row["id"]
        assert json.loads(task_events[0]["payload"]) == {
            "schema_version": marker_card["schema_version"],
            "retry_no": 0,
        }

        # 第二次运行：同卡已有 pending task，守门跳过，不重复建 task
        second = await run_discovery(
            meta,
            target,
            target_database_url=settings.target_database_url,
            target_log_dir=tmp_path,
            now=now,
            frozen_config={"warmup": 3},
        )
        assert second.status == "completed"
        assert second.task_count == 0
        assert second.snapshot_count == second.candidate_count

        snapshot2 = await meta.fetchrow(
            "SELECT screen_verdict, screen_reason FROM inspection.snapshot "
            "WHERE run_id = $1 AND card_id = $2",
            second.run_id,
            marker_card["id"],
        )
        assert snapshot2["screen_verdict"] == "not_applicable"
        assert snapshot2["screen_reason"] == "existing_task"
        task_rows = await meta.fetchval(
            "SELECT count(*) FROM inspection.task WHERE card_id = $1",
            marker_card["id"],
        )
        assert task_rows == 1
        second_events = await meta.fetch(
            "SELECT event_type FROM inspection.event WHERE run_id = $1 ORDER BY id",
            second.run_id,
        )
        assert second_events[0]["event_type"] == "run/started"
        assert second_events[-1]["event_type"] == "run/finished"
        assert not any(
            e["event_type"] == "task/created" for e in second_events
        ), "守门跳过不应产生 task/created 事件"
        cursor_after = await meta.fetchrow(
            "SELECT file_name, byte_offset FROM inspection.log_cursor WHERE db_id = $1",
            "sample_target",
        )
        assert cursor_after == cursor_before
    finally:
        await tx.rollback()
        await target.close()
        await meta.close()


async def test_execute_discovery_rejects_when_run_lock_held(settings):
    blocker = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    try:
        assert await blocker.fetchval("SELECT pg_try_advisory_lock($1)", RUN_ADVISORY_LOCK_KEY)
        with pytest.raises(DiscoveryAlreadyRunningError):
            await execute_discovery(settings)
    finally:
        await blocker.fetchval("SELECT pg_advisory_unlock($1)", RUN_ADVISORY_LOCK_KEY)
        await blocker.close()


async def test_execute_discovery_records_failed_run_when_target_unreachable(settings, caplog):
    caplog.set_level(logging.ERROR)
    bad = settings.model_copy(
        update={
            "target_database_url": "postgresql+asyncpg://inspector_ro@127.0.0.1:1/sample_target"
        }
    )
    report = await execute_discovery(bad)
    try:
        assert report.status == "failed"
        assert report.error_kind == "target_unavailable"
        assert report.run_id is not None
        meta = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
        try:
            row = await meta.fetchrow(
                "SELECT status, error_kind, finished_at FROM inspection.run WHERE id = $1",
                report.run_id,
            )
            assert row["status"] == "failed"
            assert row["error_kind"] == "target_unavailable"
            assert row["finished_at"] is not None
            events = await meta.fetch(
                "SELECT event_type, payload FROM inspection.event "
                "WHERE run_id = $1 ORDER BY id",
                report.run_id,
            )
            assert [e["event_type"] for e in events] == [
                "run/started",
                "run/finished",
            ]
            assert json.loads(events[0]["payload"]) == {
                "trigger_source": "manual",
            }
            assert json.loads(events[1]["payload"])["error_kind"] == "target_unavailable"
        finally:
            await meta.close()
        assert "目标库连接失败" in caplog.text
        assert "target_unavailable" in caplog.text
    finally:
        meta = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
        try:
            await meta.execute("DELETE FROM inspection.event WHERE run_id = $1", report.run_id)
            await meta.execute("DELETE FROM inspection.run WHERE id = $1", report.run_id)
        finally:
            await meta.close()


async def test_reconcile_stale_runs_marks_failed_and_writes_event(settings, db_pair):
    meta, _ = db_pair
    stale_id = await meta.fetchval(
        "INSERT INTO inspection.run (trigger_source, status) "
        "VALUES ('manual', 'running') RETURNING id"
    )

    reconciled = await reconcile_stale_runs(meta)

    assert stale_id in reconciled
    row = await meta.fetchrow(
        "SELECT status, error_kind, error_detail, finished_at "
        "FROM inspection.run WHERE id = $1",
        stale_id,
    )
    assert row["status"] == "failed"
    assert row["error_kind"] == "process_restart"
    assert row["error_detail"]
    assert row["finished_at"] is not None
    event_row = await meta.fetchrow(
        "SELECT payload FROM inspection.event "
        "WHERE run_id = $1 AND event_type = 'run/finished'",
        stale_id,
    )
    assert event_row is not None
    payload = json.loads(event_row["payload"])
    assert payload["status"] == "failed"
    assert payload["error_kind"] == "process_restart"
    assert payload["candidate_count"] == 0


async def test_execute_discovery_reconciles_stale_run_on_start(settings):
    meta = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    stale_id = await meta.fetchval(
        "INSERT INTO inspection.run (trigger_source, status) "
        "VALUES ('manual', 'running') RETURNING id"
    )
    report = None
    try:
        bad = settings.model_copy(
            update={
                "target_database_url": "postgresql+asyncpg://inspector_ro@127.0.0.1:1/sample_target"
            }
        )
        report = await execute_discovery(bad)

        row = await meta.fetchrow(
            "SELECT status, error_kind FROM inspection.run WHERE id = $1", stale_id
        )
        assert row["status"] == "failed"
        assert row["error_kind"] == "process_restart"
        event_row = await meta.fetchrow(
            "SELECT payload FROM inspection.event "
            "WHERE run_id = $1 AND event_type = 'run/finished'",
            stale_id,
        )
        assert json.loads(event_row["payload"])["error_kind"] == "process_restart"
        assert report.run_id != stale_id
        assert report.error_kind == "target_unavailable"
    finally:
        run_ids = [rid for rid in (stale_id, report.run_id if report else None) if rid]
        for rid in run_ids:
            await meta.execute("DELETE FROM inspection.event WHERE run_id = $1", rid)
            await meta.execute("DELETE FROM inspection.run WHERE id = $1", rid)
        await meta.close()


async def test_already_optimal_and_no_room_exclude_cards(settings, tmp_path, db_pair):
    meta, target = db_pair
    await _run_postgres_queries(settings, "SELECT id FROM products WHERE id = 1", 15)
    await _run_postgres_queries(settings, "SELECT count(*) FROM products", 15)
    optimal_qid = await _find_marker_queryid(
        target, "SELECT id FROM products WHERE id = $1"
    )
    no_room_qid = await _find_marker_queryid(target, "SELECT count(*) FROM products")

    report = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=datetime.now(timezone.utc),
    )

    assert report.status == "completed"
    optimal = await _card_snapshot(meta, report.run_id, optimal_qid)
    assert optimal["screen_verdict"] == "already_optimal"
    assert optimal["screen_reason"] == "matches_shape_a"
    assert optimal["card_status"] == "excluded"
    assert optimal["latest_task_id"] is None
    assert (
        await meta.fetchval(
            "SELECT count(*) FROM inspection.task WHERE card_id = $1",
            optimal["card_id"],
        )
        == 0
    )

    no_room = await _card_snapshot(meta, report.run_id, no_room_qid)
    assert no_room["screen_verdict"] == "no_room"
    assert no_room["screen_reason"] == "matches_shape_b"
    assert no_room["card_status"] == "excluded"
    assert no_room["latest_task_id"] is None
    assert (
        await meta.fetchval(
            "SELECT count(*) FROM inspection.task WHERE card_id = $1",
            no_room["card_id"],
        )
        == 0
    )

    for row, verdict, reason in (
        (optimal, "already_optimal", "matches_shape_a"),
        (no_room, "no_room", "matches_shape_b"),
    ):
        event_row = await meta.fetchrow(
            "SELECT payload FROM inspection.event "
            "WHERE run_id = $1 AND card_id = $2 AND event_type = 'card/excluded'",
            report.run_id,
            row["card_id"],
        )
        assert event_row is not None
        assert json.loads(event_row["payload"]) == {
            "from_status": None,
            "to_status": "excluded",
            "screen_verdict": verdict,
            "screen_reason": reason,
        }


async def test_low_reuse_marks_card_needs_human_without_task(settings, tmp_path, db_pair):
    meta, target = db_pair
    await _run_postgres_queries(
        settings, "SELECT count(*) FROM products WHERE price > 12345", 15
    )
    qid = await _find_marker_queryid(
        target, "SELECT count(*) FROM products WHERE price > $1"
    )
    future = datetime.now(timezone.utc) + timedelta(days=365)

    report = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=future,
    )

    assert report.status == "completed"
    row = await _card_snapshot(meta, report.run_id, qid)
    assert row["screen_verdict"] == "not_applicable"
    assert row["screen_reason"] == "low_reuse"
    assert row["card_status"] == "needs_human"
    assert row["params_source"] == "none"
    assert row["latest_task_id"] is None
    detail = json.loads(row["screen_detail"])
    assert 0 < detail["calls_per_day"] < 1
    assert (
        await meta.fetchval(
            "SELECT count(*) FROM inspection.task WHERE card_id = $1", row["card_id"]
        )
        == 0
    )
    event_row = await meta.fetchrow(
        "SELECT payload FROM inspection.event "
        "WHERE run_id = $1 AND card_id = $2 AND event_type = 'card/needs_human'",
        report.run_id,
        row["card_id"],
    )
    assert event_row is not None
    assert json.loads(event_row["payload"]) == {
        "from_status": None,
        "to_status": "needs_human",
        "screen_verdict": "not_applicable",
        "screen_reason": "low_reuse",
    }


async def test_cannot_screen_when_explain_permission_denied(
    settings, tmp_path, db_pair
):
    meta, target = db_pair
    await _run_postgres_queries(
        settings, "SELECT rolname FROM pg_authid WHERE oid = 10", 15
    )
    qid = await _find_marker_queryid(
        target, "SELECT rolname FROM pg_authid WHERE oid = $1"
    )
    now = datetime.now(timezone.utc)

    card_statuses = []
    card_id = None
    for _ in range(3):
        report = await run_discovery(
            meta,
            target,
            target_database_url=settings.target_database_url,
            target_log_dir=tmp_path,
            now=now,
        )
        assert report.status == "completed"
        row = await _card_snapshot(meta, report.run_id, qid)
        assert row["params_source"] == "none"
        assert row["screen_verdict"] == "cannot_screen"
        assert row["screen_reason"] == "no_plan"
        assert row["latest_task_id"] is None
        card_statuses.append(row["card_status"])
        card_id = row["card_id"]
        assert (
            await meta.fetchval(
                "SELECT count(*) FROM inspection.task WHERE card_id = $1",
                card_id,
            )
            == 0
        )

    assert card_statuses == ["pending", "pending", "needs_human"]

    needs_human_events = await meta.fetch(
        "SELECT payload FROM inspection.event "
        "WHERE card_id = $1 AND event_type = 'card/needs_human'",
        card_id,
    )
    assert len(needs_human_events) == 1, "只在状态变成 needs_human 时写一次事件"
    assert json.loads(needs_human_events[0]["payload"]) == {
        "from_status": "pending",
        "to_status": "needs_human",
        "screen_verdict": "cannot_screen",
        "screen_reason": "no_plan",
    }

    evidence_rows = await meta.fetch(
        "SELECT status, error, payload, raw_hash, input FROM inspection.evidence "
        "WHERE card_id = $1 ORDER BY id",
        card_id,
    )
    assert len(evidence_rows) == 3
    for evidence in evidence_rows:
        assert evidence["status"] == "error"
        assert evidence["error"]
        assert evidence["payload"] is None
        assert evidence["raw_hash"] is None
        assert json.loads(evidence["input"])["plan_source"] is None


async def test_log_sample_uses_bound_parameters_for_estimated_explain(
    settings, tmp_path, db_pair
):
    meta, target = db_pair
    await _run_postgres_queries(
        settings, "SELECT id FROM products WHERE category = 'books'", 15
    )
    qid = await _find_marker_queryid(
        target, "SELECT id FROM products WHERE category = $1"
    )

    log_path = tmp_path / "postgresql-2099-01-01_000000.csv"
    row = [""] * 26
    row[0] = "2026-12-21 11:30:00.000 CST"
    row[1] = "postgres"
    row[2] = "sample_target"
    row[13] = (
        "duration: 1.234 ms  execute __asyncpg_stmt_1__: "
        "SELECT id FROM products WHERE category = $1"
    )
    row[14] = "Parameters: $1 = 'books'"
    row[25] = str(qid)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(row)
    log_path.write_bytes(buf.getvalue().encode("utf-8"))
    await upsert_log_cursor(
        meta, "sample_target", LogCursor("postgresql-2000-01-01_000000.csv", 0)
    )

    report = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=datetime.now(timezone.utc),
    )

    assert report.status == "completed"
    snapshot = await _card_snapshot(meta, report.run_id, qid)
    assert snapshot["params_source"] == "log_sample"
    params = json.loads(snapshot["params"])
    assert params["samples"][0]["parameters"] == {"$1": "'books'"}
    assert params["samples"][0]["phase"] == "execute"
    assert params["samples"][0]["sql"] == (
        "SELECT id FROM products WHERE category = $1"
    )
    assert snapshot["screen_verdict"] == "has_room"
    detail = json.loads(snapshot["screen_detail"])
    assert detail["plan_source"] == "prod_estimated"
    task_row = await meta.fetchrow(
        "SELECT retry_no, status FROM inspection.task WHERE card_id = $1",
        snapshot["card_id"],
    )
    assert task_row is not None and task_row["retry_no"] == 0
    cursor_row = await meta.fetchrow(
        "SELECT file_name, byte_offset FROM inspection.log_cursor WHERE db_id = 'sample_target'"
    )
    assert cursor_row["file_name"] == log_path.name
    assert cursor_row["byte_offset"] == log_path.stat().st_size


async def test_failed_task_is_retried_with_next_retry_no(settings, tmp_path, db_pair):
    meta, target = db_pair
    await _run_postgres_queries(
        settings, "SELECT id, price FROM products WHERE name = 'retry_marker'", 20
    )
    qid = await _find_marker_queryid(
        target, "SELECT id, price FROM products WHERE name = $1"
    )
    now = datetime.now(timezone.utc)

    first = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=now,
        frozen_config={"warmup": 3},
    )
    assert first.status == "completed"
    row1 = await _card_snapshot(meta, first.run_id, qid)
    assert row1["screen_verdict"] == "has_room"
    assert row1["card_status"] == "pending"
    task1 = await meta.fetchrow(
        "SELECT id, retry_no, status FROM inspection.task WHERE card_id = $1",
        row1["card_id"],
    )
    assert task1 is not None
    assert task1["retry_no"] == 0 and task1["status"] == "pending"

    await meta.execute(
        "UPDATE inspection.task SET status = 'failed', error_kind = 'process_restart', "
        "finished_at = now(), updated_at = now() WHERE id = $1",
        task1["id"],
    )
    second = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=now,
        frozen_config={"warmup": 3},
    )

    assert second.status == "completed"
    assert second.task_count >= 1
    row2 = await _card_snapshot(meta, second.run_id, qid)
    assert row2["screen_verdict"] == "has_room"
    assert row2["card_status"] == "pending"
    assert row2["retry_count"] == 1
    tasks = await meta.fetch(
        "SELECT id, retry_no, status FROM inspection.task WHERE card_id = $1 ORDER BY retry_no",
        row2["card_id"],
    )
    assert [(t["retry_no"], t["status"]) for t in tasks] == [
        (0, "failed"),
        (1, "pending"),
    ]
    assert row2["latest_task_id"] == tasks[1]["id"]


async def test_schema_change_invalidates_only_non_terminal_old_tasks(
    settings, tmp_path, db_pair
):
    meta, target = db_pair
    await _run_postgres_queries(
        settings,
        "SELECT id, category, price FROM products WHERE name = 'schema_marker'",
        20,
    )
    qid = await _find_marker_queryid(
        target, "SELECT id, category, price FROM products WHERE name = $1"
    )
    now = datetime.now(timezone.utc)
    first = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=now,
    )
    row1 = await _card_snapshot(meta, first.run_id, qid)
    assert row1["screen_verdict"] == "has_room"
    card_id = row1["card_id"]
    old_task = await meta.fetchrow(
        "SELECT id, schema_version FROM inspection.task WHERE card_id = $1",
        card_id,
    )
    assert old_task is not None and len(old_task["schema_version"]) == 64

    # 模拟「上次看到的结构指纹与现在不同」：把卡和旧 task 都改成旧版本
    await meta.execute(
        "UPDATE inspection.task SET schema_version = 'old-schema' WHERE id = $1",
        old_task["id"],
    )
    await meta.execute(
        "UPDATE inspection.card SET schema_version = 'old-schema' WHERE id = $1",
        card_id,
    )
    completed_task_id = await meta.fetchval(
        "INSERT INTO inspection.task (card_id, schema_version, retry_no, status, config) "
        "VALUES ($1, 'old-schema', 1, 'completed', '{}'::jsonb) RETURNING id",
        card_id,
    )

    second = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=now,
    )
    assert second.status == "completed"

    old_pending = await meta.fetchrow(
        "SELECT status, error_kind, finished_at FROM inspection.task WHERE id = $1",
        old_task["id"],
    )
    assert old_pending["status"] == "invalidated"
    assert old_pending["error_kind"] == "schema_changed"
    assert old_pending["finished_at"] is not None

    old_completed = await meta.fetchrow(
        "SELECT status, error_kind FROM inspection.task WHERE id = $1",
        completed_task_id,
    )
    assert old_completed["status"] == "completed"
    assert old_completed["error_kind"] is None

    card_row = await meta.fetchrow(
        "SELECT status, schema_version, latest_snapshot_id, latest_task_id "
        "FROM inspection.card WHERE id = $1",
        card_id,
    )
    assert card_row["status"] == "pending"
    assert card_row["schema_version"] != "old-schema"
    new_task = await meta.fetchrow(
        "SELECT id, schema_version, retry_no, status FROM inspection.task WHERE id = $1",
        card_row["latest_task_id"],
    )
    assert new_task["schema_version"] == card_row["schema_version"]
    assert new_task["retry_no"] == 0
    assert new_task["status"] == "pending"
    snapshot2 = await _card_snapshot(meta, second.run_id, qid)
    assert snapshot2["screen_verdict"] == "has_room"

    invalidated_events = await meta.fetch(
        "SELECT task_id, payload FROM inspection.event "
        "WHERE run_id = $1 AND card_id = $2 AND event_type = 'task/invalidated'",
        second.run_id,
        card_id,
    )
    assert [e["task_id"] for e in invalidated_events] == [old_task["id"]]
    assert json.loads(invalidated_events[0]["payload"]) == {
        "reason": "schema_changed",
        "old_schema_version": "old-schema",
        "new_schema_version": card_row["schema_version"],
    }


async def test_one_candidate_failure_leaves_run_partial_failed(
    settings, tmp_path, db_pair, monkeypatch, caplog
):
    import app.service.discovery as discovery_module

    caplog.set_level(logging.ERROR)
    meta, target = db_pair
    await _run_postgres_queries(
        settings, "SELECT id, name FROM products WHERE name = 'fail_marker'", 20
    )
    await _run_postgres_queries(
        settings, "SELECT id, price, name FROM products WHERE name = 'ok_marker'", 20
    )
    fail_qid = await _find_marker_queryid(
        target, "SELECT id, name FROM products WHERE name = $1"
    )
    ok_qid = await _find_marker_queryid(
        target, "SELECT id, price, name FROM products WHERE name = $1"
    )

    real_screen = discovery_module.screen_query

    def flaky_screen(screen_input):
        if screen_input.stat.queryid == fail_qid:
            raise RuntimeError("boom")
        return real_screen(screen_input)

    monkeypatch.setattr(discovery_module, "screen_query", flaky_screen)

    report = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=datetime.now(timezone.utc),
    )

    assert report.status == "partial_failed"
    assert report.failed_count == 1
    assert report.error_kind == "candidate_failed"
    assert f"queryid={fail_qid}" in report.error_detail
    assert "boom" in report.error_detail
    assert report.snapshot_count == report.candidate_count - 1

    run_row = await meta.fetchrow(
        "SELECT status, error_kind, error_detail, note FROM inspection.run WHERE id = $1",
        report.run_id,
    )
    assert run_row["status"] == "partial_failed"
    assert run_row["error_kind"] == "candidate_failed"
    assert "boom" in run_row["error_detail"]
    assert "failed=1" in run_row["note"]

    # 失败的候选整卡回滚，不留半截数据
    assert (
        await meta.fetchval(
            "SELECT count(*) FROM inspection.card WHERE queryid = $1", fail_qid
        )
        == 0
    )

    ok_row = await _card_snapshot(meta, report.run_id, ok_qid)
    assert ok_row["screen_verdict"] == "has_room"
    assert ok_row["card_status"] == "pending"
    ok_task = await meta.fetchrow(
        "SELECT retry_no, status, config FROM inspection.task WHERE card_id = $1",
        ok_row["card_id"],
    )
    assert ok_task is not None and ok_task["retry_no"] == 0
    assert json.loads(ok_task["config"]) == load_global_config()

    finished_event = await meta.fetchrow(
        "SELECT payload FROM inspection.event WHERE run_id = $1 "
        "AND event_type = 'run/finished'",
        report.run_id,
    )
    finished_payload = json.loads(finished_event["payload"])
    assert finished_payload["status"] == "partial_failed"
    assert finished_payload["error_kind"] == "candidate_failed"
    assert finished_payload["failed_count"] == 1
    assert "boom" in finished_payload["error_detail"]

    assert f"queryid={fail_qid}" in caplog.text
    assert "RuntimeError: boom" in caplog.text, "运维日志应带 traceback"


async def test_validation_issues_are_written_to_ops_log(
    settings, tmp_path, db_pair, monkeypatch, caplog
):
    import app.service.discovery as discovery_module

    caplog.set_level(logging.WARNING)
    meta, target = db_pair
    now = datetime.now(timezone.utc)
    issue = ValidationIssue(
        level="row",
        code="query_empty",
        field="query",
        queryid=123,
        detail="query is empty",
    )

    async def fake_fetch_target_stats(conn, *, now=None):
        return TargetStatsSnapshot(
            stats=(),
            stats_reset=now,
            platform_userid=1,
            issues=(issue,),
        )

    monkeypatch.setattr(discovery_module, "fetch_target_stats", fake_fetch_target_stats)

    report = await run_discovery(
        meta,
        target,
        target_database_url=settings.target_database_url,
        target_log_dir=tmp_path,
        now=now,
    )

    assert report.status == "completed"
    assert "校验" in caplog.text
    assert "query_empty" in caplog.text
    assert "queryid=123" in caplog.text

    event_row = await meta.fetchrow(
        "SELECT payload FROM inspection.event "
        "WHERE run_id = $1 AND event_type = 'run/validation_issues'",
        report.run_id,
    )
    assert event_row is not None
    assert json.loads(event_row["payload"]) == {
        "issues": [
            {
                "level": "row",
                "code": "query_empty",
                "field": "query",
                "queryid": 123,
                "detail": "query is empty",
            }
        ]
    }
