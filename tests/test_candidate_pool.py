"""候选池过滤纯逻辑测试（不连数据库）。"""

from datetime import datetime, timedelta, timezone

from app.domain.candidate_pool import Candidate, QueryStat, filter_candidates

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
PLATFORM_USERID = 16385


def _stat(**overrides) -> QueryStat:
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
    return QueryStat(**base)


def _filter(stats, *, stats_reset=NOW - timedelta(days=1), **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("platform_userid", PLATFORM_USERID)
    return filter_candidates(stats, stats_reset=stats_reset, **kwargs)


def test_empty_input_returns_empty_list():
    assert _filter([]) == []


def test_excludes_zero_queryid():
    result = _filter([_stat(queryid=0)])
    assert result == []


def test_negative_queryid_is_valid_candidate():
    result = _filter([_stat(queryid=-5713514384180245007)])
    assert [c.stat.queryid for c in result] == [-5713514384180245007]


def test_calls_threshold_is_inclusive_at_ten():
    stats = [_stat(queryid=1, calls=10), _stat(queryid=2, calls=9)]
    result = _filter(stats)
    assert [c.stat.queryid for c in result] == [1]


def test_min_calls_threshold_is_configurable():
    result = _filter([_stat(queryid=1, calls=5)], min_calls=5)
    assert [c.stat.queryid for c in result] == [1]


def test_excludes_pg_stat_statements_queries_case_insensitively():
    stats = [
        _stat(
            queryid=1,
            query="SELECT queryid, calls FROM pg_stat_statements WHERE calls > $1",
        ),
        _stat(queryid=2, query="SELECT * FROM PG_STAT_STATEMENTS"),
        _stat(queryid=3, query="SELECT * FROM orders"),
    ]
    result = _filter(stats)
    assert [c.stat.queryid for c in result] == [3]


def test_excludes_platform_user_queries():
    stats = [
        _stat(queryid=1, userid=PLATFORM_USERID, query="SELECT * FROM orders"),
        _stat(queryid=2, userid=10, query="SELECT * FROM orders"),
    ]
    result = _filter(stats)
    assert [c.stat.queryid for c in result] == [2]


def test_sorted_by_total_exec_time_descending():
    stats = [
        _stat(queryid=1, total_ms=100.0),
        _stat(queryid=2, total_ms=500.0),
        _stat(queryid=3, total_ms=200.0),
    ]
    result = _filter(stats)
    assert [c.stat.queryid for c in result] == [2, 3, 1]


def test_total_time_tie_broken_by_density_descending():
    stats_reset = NOW - timedelta(days=10)
    stats = [
        _stat(queryid=1, calls=10, total_ms=100.0),   # 1 次/天
        _stat(queryid=2, calls=90, total_ms=100.0),   # 9 次/天
        _stat(queryid=3, calls=50, total_ms=100.0),   # 5 次/天
    ]
    result = _filter(stats, stats_reset=stats_reset)
    assert [c.stat.queryid for c in result] == [2, 3, 1]


def test_low_reuse_flag_when_density_below_one_per_day():
    stats_reset = NOW - timedelta(days=11)
    result = _filter([_stat(calls=10)], stats_reset=stats_reset)
    assert len(result) == 1
    assert result[0].low_reuse is True
    assert result[0].calls_per_day == 10 / 11


def test_density_exactly_one_per_day_is_not_low_reuse():
    stats_reset = NOW - timedelta(days=10)
    result = _filter([_stat(calls=10)], stats_reset=stats_reset)
    assert result[0].low_reuse is False
    assert result[0].calls_per_day == 1.0


def test_unknown_or_non_positive_elapsed_time_is_not_low_reuse():
    stat = _stat(calls=10)
    for stats_reset in (None, NOW, NOW + timedelta(minutes=5)):
        result = _filter([stat], stats_reset=stats_reset)
        assert result[0].low_reuse is False
        assert result[0].calls_per_day is None


def test_low_reuse_candidate_is_kept_not_dropped():
    stats_reset = NOW - timedelta(days=100)
    result = _filter(
        [
            _stat(queryid=1, calls=10, total_ms=300.0),
            _stat(queryid=2, calls=200, total_ms=100.0),
        ],
        stats_reset=stats_reset,
    )
    assert [c.stat.queryid for c in result] == [1, 2]
    assert result[0].low_reuse is True
    assert result[1].low_reuse is False


def test_returns_candidate_objects():
    result = _filter([_stat()])
    assert isinstance(result[0], Candidate)
    assert result[0].stat.queryid == 101
