"""按 queryid 聚合统计的纯逻辑测试（不连数据库）。"""

import pytest

from app.domain.candidate_pool import QueryStat
from app.domain.stats_aggregation import aggregate_by_queryid

PLATFORM_USERID = 73819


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


def test_empty_input_returns_empty_list():
    assert aggregate_by_queryid([], platform_userid=PLATFORM_USERID) == []


def test_single_row_is_preserved():
    row = _stat()

    result = aggregate_by_queryid([row], platform_userid=PLATFORM_USERID)

    assert result == [row]


def test_platform_user_rows_are_excluded_before_grouping():
    rows = [
        _stat(userid=PLATFORM_USERID, calls=99, total_ms=999.0, mean_ms=999.0 / 99),
        _stat(userid=10, calls=10, total_ms=100.0, mean_ms=10.0),
    ]

    result = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    assert len(result) == 1
    assert result[0].calls == 10
    assert result[0].total_ms == 100.0


def test_only_platform_rows_yield_empty():
    rows = [_stat(userid=PLATFORM_USERID)]

    assert aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID) == []


def test_sums_and_weighted_mean_min_max():
    rows = [
        _stat(userid=10, calls=1, total_ms=5.0, mean_ms=5.0, stddev_ms=0.0, min_ms=3.0, max_ms=6.0,
              rows=1, shared_blks_read=10, temp_blks_written=2),
        _stat(userid=20, calls=3, total_ms=45.0, mean_ms=15.0, stddev_ms=0.0, min_ms=10.0, max_ms=16.0,
              rows=2, shared_blks_read=20, temp_blks_written=5),
    ]

    (merged,) = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    assert merged.queryid == 101
    assert merged.calls == 4
    assert merged.total_ms == 50.0
    assert merged.mean_ms == pytest.approx(12.5)  # 50 / 4，不是 (5+15)/2
    assert merged.min_ms == 3.0
    assert merged.max_ms == 16.0
    assert merged.rows == 3
    assert merged.shared_blks_read == 30
    assert merged.temp_blks_written == 7


def test_pooled_stddev():
    # 组 1：[10, 10]；组 2：[20, 20] → 合并后 [10,10,20,20]，均值 15，方差 25，stddev 5
    rows = [
        _stat(userid=10, calls=2, total_ms=20.0, mean_ms=10.0, stddev_ms=0.0, min_ms=10.0, max_ms=10.0),
        _stat(userid=20, calls=2, total_ms=40.0, mean_ms=20.0, stddev_ms=0.0, min_ms=20.0, max_ms=20.0),
    ]

    (merged,) = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    assert merged.stddev_ms == pytest.approx(5.0)


def test_pooled_stddev_with_nonzero_group_stddev():
    # 组 1：calls=2, mean=10, stddev=2 → 平方和 2*(4+100)=208
    # 组 2：calls=1, mean=8, stddev=0 → 平方和 1*(0+64)=64
    # N=3, 总=28, mean=28/3, sum_sq=272, var=272/3-(28/3)^2, sd=sqrt(var)
    rows = [
        _stat(userid=10, calls=2, total_ms=20.0, mean_ms=10.0, stddev_ms=2.0, min_ms=8.0, max_ms=12.0),
        _stat(userid=20, calls=1, total_ms=8.0, mean_ms=8.0, stddev_ms=0.0, min_ms=8.0, max_ms=8.0),
    ]

    (merged,) = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    expected_var = 272.0 / 3.0 - (28.0 / 3.0) ** 2
    assert merged.stddev_ms == pytest.approx(expected_var**0.5)


def test_uses_longest_query_text_deterministically():
    rows = [
        _stat(userid=10, query="select $1", calls=1, total_ms=1.0, mean_ms=1.0, stddev_ms=0.0,
              min_ms=1.0, max_ms=1.0),
        _stat(userid=20, query="SELECT id FROM orders WHERE user_id = $1", calls=1, total_ms=1.0,
              mean_ms=1.0, stddev_ms=0.0, min_ms=1.0, max_ms=1.0),
    ]

    (merged,) = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    assert merged.query == "SELECT id FROM orders WHERE user_id = $1"


def test_different_queryids_stay_separate_and_keep_first_seen_order():
    rows = [
        _stat(queryid=2, userid=10, calls=1, total_ms=2.0, mean_ms=2.0, stddev_ms=0.0, min_ms=2.0, max_ms=2.0),
        _stat(queryid=1, userid=10, calls=1, total_ms=1.0, mean_ms=1.0, stddev_ms=0.0, min_ms=1.0, max_ms=1.0),
        _stat(queryid=2, userid=20, calls=1, total_ms=3.0, mean_ms=3.0, stddev_ms=0.0, min_ms=3.0, max_ms=3.0),
    ]

    result = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    assert [r.queryid for r in result] == [2, 1]
    assert result[0].calls == 2
    assert result[0].total_ms == 5.0


def test_merged_row_userid_has_no_single_user_meaning():
    rows = [
        _stat(userid=10, calls=1, total_ms=1.0, mean_ms=1.0, stddev_ms=0.0, min_ms=1.0, max_ms=1.0),
        _stat(userid=20, calls=1, total_ms=1.0, mean_ms=1.0, stddev_ms=0.0, min_ms=1.0, max_ms=1.0),
    ]

    (merged,) = aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)

    assert merged.userid == 0


def test_non_positive_calls_raises_value_error():
    rows = [_stat(calls=0, total_ms=0.0, mean_ms=0.0, min_ms=0.0, max_ms=0.0, stddev_ms=0.0)]

    with pytest.raises(ValueError):
        aggregate_by_queryid(rows, platform_userid=PLATFORM_USERID)
