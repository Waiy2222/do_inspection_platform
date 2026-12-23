"""event 写入集成测试：真连本机 PostgreSQL 的 db_inspection（事务回滚，不留脏数据）。"""

import json
import uuid

import asyncpg
import pytest

from app.config import Settings, get_settings
from app.domain.events import EventType, EventValidationError
from app.infra.discovery_store import (
    create_run,
    insert_event,
    insert_task,
    upsert_card,
)
from app.infra.target_stats import to_asyncpg_dsn

pytestmark = pytest.mark.integration


@pytest.fixture
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


async def _run_in_rolled_back_tx(settings: Settings, body):
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    tx = conn.transaction()
    await tx.start()
    try:
        return await body(conn)
    finally:
        await tx.rollback()
        await conn.close()


async def test_insert_event_stores_type_payload_and_occurred_at(settings):
    async def body(conn):
        run_id = await create_run(conn, trigger_source="manual")
        event_id = await insert_event(
            conn,
            event_type="run/started",
            run_id=run_id,
            payload={"trigger_source": "manual"},
        )
        return await conn.fetchrow(
            "SELECT * FROM inspection.event WHERE id = $1", event_id
        )

    row = await _run_in_rolled_back_tx(settings, body)
    assert isinstance(row["id"], int)
    assert row["event_type"] == "run/started"
    assert row["run_id"] is not None
    assert row["card_id"] is None
    assert row["task_id"] is None
    assert json.loads(row["payload"]) == {"trigger_source": "manual"}
    assert row["occurred_at"] is not None


async def test_payload_defaults_to_empty_json_object(settings):
    async def body(conn):
        run_id = await create_run(conn, trigger_source="manual")
        event_id = await insert_event(
            conn, event_type="run/started", run_id=run_id
        )
        return await conn.fetchval(
            "SELECT payload FROM inspection.event WHERE id = $1", event_id
        )

    assert json.loads(await _run_in_rolled_back_tx(settings, body)) == {}


async def test_insert_event_rejects_nonexistent_run_id(settings):
    async def body(conn):
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await insert_event(
                conn, event_type="run/started", run_id=2_000_000_000
            )

    await _run_in_rolled_back_tx(settings, body)


async def test_event_can_reference_run_card_and_task(settings):
    db_id = f"test_db_{uuid.uuid4().hex}"

    async def body(conn):
        run_id = await create_run(conn, trigger_source="manual")
        card_id = await upsert_card(
            conn,
            db_id=db_id,
            queryid=424242,
            sql_text="SELECT 1",
            schema_version="v1",
            schema_version_algo=1,
            status="pending",
            retry_count=None,
        )
        task_id = await insert_task(
            conn,
            card_id=card_id,
            schema_version="v1",
            retry_no=0,
            config={},
        )
        event_id = await insert_event(
            conn,
            event_type="task/created",
            run_id=run_id,
            card_id=card_id,
            task_id=task_id,
            payload={"retry_no": 0},
        )
        return await conn.fetchrow(
            "SELECT run_id, card_id, task_id FROM inspection.event WHERE id = $1",
            event_id,
        )

    row = await _run_in_rolled_back_tx(settings, body)
    assert row["run_id"] is not None
    assert row["card_id"] is not None
    assert row["task_id"] is not None


async def test_insert_event_validates_before_hitting_db(settings):
    conn = await asyncpg.connect(to_asyncpg_dsn(settings.meta_database_url))
    try:
        with pytest.raises(EventValidationError, match="未注册"):
            await insert_event(conn, event_type="run/startedd", run_id=1)
        with pytest.raises(EventValidationError, match="payload"):
            await insert_event(
                conn,
                event_type=EventType.RUN_STARTED,
                run_id=1,
                payload={"typo": 1},
            )
    finally:
        await conn.close()


async def test_session_event_stores_session_id_and_seq(settings, monkeypatch):
    from app.domain.events import EVENT_SPECS, EventSpec

    monkeypatch.setitem(
        EVENT_SPECS,
        "session/started",
        EventSpec(
            "session/started",
            required_ids=("session_id",),
            allowed_payload_keys=frozenset({"kind"}),
            requires_seq=True,
        ),
    )
    db_id = f"test_db_{uuid.uuid4().hex}"

    async def body(conn):
        card_id = await upsert_card(
            conn,
            db_id=db_id,
            queryid=424243,
            sql_text="SELECT 1",
            schema_version="v1",
            schema_version_algo=1,
            status="pending",
            retry_count=None,
        )
        task_id = await insert_task(
            conn, card_id=card_id, schema_version="v1", retry_no=0, config={}
        )
        session_id = await conn.fetchval(
            "INSERT INTO inspection.session (task_id, kind) VALUES ($1, 'diagnosis') "
            "RETURNING id",
            task_id,
        )
        first_id = await insert_event(
            conn,
            event_type="session/started",
            session_id=session_id,
            seq=1,
            payload={"kind": "diagnosis"},
        )
        second_id = await insert_event(
            conn,
            event_type="session/started",
            session_id=session_id,
            seq=2,
            payload={"kind": "diagnosis"},
        )
        row = await conn.fetchrow(
            "SELECT session_id, seq, task_id, run_id FROM inspection.event WHERE id = $1",
            first_id,
        )
        assert second_id > first_id
        return row

    row = await _run_in_rolled_back_tx(settings, body)
    assert row["session_id"] is not None
    assert row["seq"] == 1
    assert row["task_id"] is None
    assert row["run_id"] is None


async def test_duplicate_session_seq_rejected_by_db(settings, monkeypatch):
    from app.domain.events import EVENT_SPECS, EventSpec

    monkeypatch.setitem(
        EVENT_SPECS,
        "session/started",
        EventSpec(
            "session/started",
            required_ids=("session_id",),
            allowed_payload_keys=frozenset({"kind"}),
            requires_seq=True,
        ),
    )
    db_id = f"test_db_{uuid.uuid4().hex}"

    async def body(conn):
        card_id = await upsert_card(
            conn,
            db_id=db_id,
            queryid=424244,
            sql_text="SELECT 1",
            schema_version="v1",
            schema_version_algo=1,
            status="pending",
            retry_count=None,
        )
        task_id = await insert_task(
            conn, card_id=card_id, schema_version="v1", retry_no=0, config={}
        )
        session_id = await conn.fetchval(
            "INSERT INTO inspection.session (task_id, kind) VALUES ($1, 'diagnosis') "
            "RETURNING id",
            task_id,
        )
        await insert_event(
            conn,
            event_type="session/started",
            session_id=session_id,
            seq=1,
            payload={"kind": "diagnosis"},
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await insert_event(
                conn,
                event_type="session/started",
                session_id=session_id,
                seq=1,
                payload={"kind": "diagnosis"},
            )

    await _run_in_rolled_back_tx(settings, body)
