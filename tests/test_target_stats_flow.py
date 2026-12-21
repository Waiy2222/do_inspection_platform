"""读取层「读原始行 → 校验 → 重读」流程测试（用假连接驱动，不依赖数据库）。"""

from datetime import datetime, timedelta, timezone

import pytest

from app.domain.stats_validation import RawQueryStat, RawTargetSnapshot
from app.infra.target_stats import TargetDataIntegrityError, fetch_target_stats

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
RESET = NOW - timedelta(days=1)


def _row(**overrides) -> RawQueryStat:
    base = dict(
        queryid=101,
        userid=10,
        query="SELECT * FROM orders WHERE id = $1",
        calls=10,
        total_ms=100.0,
        mean_ms=10.0,
        stddev_ms=1.0,
        min_ms=5.0,
        max_ms=20.0,
        rows=100,
        shared_blks_read=50,
        temp_blks_written=0,
    )
    base.update(overrides)
    return RawQueryStat(**base)


class FakeConn:
    """按顺序吐出预设快照的最小连接替身，只用于驱动重读流程。"""

    def __init__(self, snapshots: list[RawTargetSnapshot]) -> None:
        self._snapshots = iter(snapshots)
        self._current: RawTargetSnapshot | None = None
        self.fetch_calls = 0

    async def fetch(self, sql):
        self._current = next(self._snapshots)
        self.fetch_calls += 1
        return [
            {
                "userid": r.userid,
                "queryid": r.queryid,
                "query": r.query,
                "calls": r.calls,
                "total_exec_time": r.total_ms,
                "mean_exec_time": r.mean_ms,
                "stddev_exec_time": r.stddev_ms,
                "min_exec_time": r.min_ms,
                "max_exec_time": r.max_ms,
                "rows": r.rows,
                "shared_blks_read": r.shared_blks_read,
                "temp_blks_written": r.temp_blks_written,
            }
            for r in self._current.stats
        ]

    async def fetchrow(self, sql):
        assert self._current is not None
        return {"stats_reset": self._current.stats_reset}

    async def fetchval(self, sql):
        assert self._current is not None
        return self._current.platform_userid


async def test_snapshot_issue_triggers_one_reread_and_recovers():
    bad = RawTargetSnapshot(stats=(_row(),), stats_reset=None, platform_userid=16385)
    good = RawTargetSnapshot(stats=(_row(),), stats_reset=RESET, platform_userid=16385)
    conn = FakeConn([bad, good])

    snapshot = await fetch_target_stats(conn, now=NOW)

    assert conn.fetch_calls == 2
    assert snapshot.issues == ()
    assert len(snapshot.stats) == 1
    assert snapshot.stats_reset == RESET


async def test_snapshot_still_invalid_after_reread_raises():
    bad1 = RawTargetSnapshot(stats=(_row(),), stats_reset=None, platform_userid=16385)
    bad2 = RawTargetSnapshot(stats=(_row(),), stats_reset=None, platform_userid=16385)
    conn = FakeConn([bad1, bad2])

    with pytest.raises(TargetDataIntegrityError) as exc_info:
        await fetch_target_stats(conn, now=NOW)

    assert conn.fetch_calls == 2
    assert any(i.code == "stats_reset_missing" for i in exc_info.value.issues)


async def test_row_issue_drops_row_without_reread():
    bad_row = _row(queryid=1, calls=0, total_ms=0.0, mean_ms=0.0)
    good_row = _row(queryid=2)
    raw = RawTargetSnapshot(stats=(bad_row, good_row), stats_reset=RESET, platform_userid=16385)
    conn = FakeConn([raw])

    snapshot = await fetch_target_stats(conn, now=NOW)

    assert conn.fetch_calls == 1
    assert [s.queryid for s in snapshot.stats] == [2]
    assert any(i.code == "non_positive_calls" and i.queryid == 1 for i in snapshot.issues)
