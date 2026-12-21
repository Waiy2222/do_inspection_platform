"""读取结果完整性校验测试（纯逻辑，不连数据库）。"""

from datetime import datetime, timedelta, timezone

from app.domain.stats_validation import (
    RawQueryStat,
    RawTargetSnapshot,
    has_placeholders,
    validate_snapshot,
)

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
RESET = NOW - timedelta(days=1)


def _row(**overrides) -> RawQueryStat:
    base = dict(
        queryid=101,
        userid=10,
        query="SELECT * FROM orders WHERE user_id = $1",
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


def _validate(rows, *, stats_reset=RESET, platform_userid=16385, now=NOW):
    raw = RawTargetSnapshot(
        stats=tuple(rows),
        stats_reset=stats_reset,
        platform_userid=platform_userid,
    )
    return validate_snapshot(raw, now=now)


def _codes(result):
    return [issue.code for issue in result.issues]


def test_valid_snapshot_is_accepted_without_issues():
    result = _validate([_row()])

    assert result.snapshot_valid
    assert result.issues == ()
    assert len(result.stats) == 1
    assert result.stats[0].queryid == 101
    assert result.stats[0].total_ms == 100.0


def test_missing_stats_reset_is_snapshot_issue():
    result = _validate([_row()], stats_reset=None)

    assert not result.snapshot_valid
    assert "stats_reset_missing" in _codes(result)


def test_future_stats_reset_is_snapshot_issue():
    result = _validate([_row()], stats_reset=NOW + timedelta(minutes=1))

    assert not result.snapshot_valid
    assert "stats_reset_in_future" in _codes(result)


def test_missing_platform_userid_is_snapshot_issue():
    result = _validate([_row()], platform_userid=None)

    assert not result.snapshot_valid
    assert "platform_userid_missing" in _codes(result)


def test_row_missing_field_is_dropped():
    result = _validate([_row(queryid=1), _row(queryid=2, calls=None)])

    assert result.snapshot_valid
    assert [s.queryid for s in result.stats] == [1]
    assert any(i.code == "missing_field" and i.field == "calls" and i.queryid == 2 for i in result.issues)


def test_row_missing_stddev_is_not_silently_defaulted():
    result = _validate([_row(stddev_ms=None)])

    assert result.stats == ()
    assert any(i.code == "missing_field" and i.field == "stddev_ms" for i in result.issues)


def test_empty_query_is_dropped():
    result = _validate([_row(query="   ")])

    assert result.stats == ()
    assert "query_empty" in _codes(result)


def test_non_positive_calls_is_dropped():
    result = _validate([_row(calls=0, total_ms=0.0, mean_ms=0.0)])

    assert result.stats == ()
    assert "non_positive_calls" in _codes(result)


def test_negative_value_is_dropped():
    result = _validate([_row(total_ms=-1.0, mean_ms=-0.1)])

    assert result.stats == ()
    assert any(i.code == "negative_value" and i.field == "total_ms" for i in result.issues)


def test_min_greater_than_max_is_dropped():
    result = _validate([_row(min_ms=30.0, max_ms=20.0)])

    assert result.stats == ()
    assert "min_greater_than_max" in _codes(result)


def test_mean_out_of_min_max_range_is_dropped():
    result = _validate([_row(min_ms=5.0, mean_ms=25.0, max_ms=20.0)])

    assert result.stats == ()
    assert "mean_out_of_range" in _codes(result)


def test_mean_total_mismatch_is_dropped():
    result = _validate([_row(calls=2, total_ms=100.0, mean_ms=60.0)])

    assert result.stats == ()
    assert "mean_total_mismatch" in _codes(result)


def test_mean_total_rounding_within_tolerance_is_accepted():
    result = _validate([_row(calls=3, total_ms=100.0, mean_ms=33.3335, max_ms=40.0)])

    assert result.issues == ()
    assert len(result.stats) == 1


def test_same_queryid_different_users_is_not_duplicate():
    result = _validate(
        [
            _row(queryid=7, userid=10),
            _row(queryid=7, userid=20),
        ]
    )

    assert result.issues == ()
    assert len(result.stats) == 2


def test_duplicate_userid_and_queryid_keeps_first_drops_second():
    result = _validate(
        [
            _row(queryid=7, calls=10, total_ms=100.0, mean_ms=10.0),
            _row(queryid=7, calls=12, total_ms=120.0, mean_ms=10.0),
        ]
    )

    assert len(result.stats) == 1
    assert result.stats[0].calls == 10
    assert any(i.code == "duplicate_queryid" and i.queryid == 7 for i in result.issues)


def test_has_placeholders_detects_dollar_number_placeholders():
    assert has_placeholders("SELECT * FROM orders WHERE id = $1") is True
    assert has_placeholders("SELECT * FROM orders WHERE a = $1 AND b = $12") is True
    assert has_placeholders("SELECT count(*) FROM orders") is False
