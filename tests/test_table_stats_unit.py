"""表统计映射纯逻辑测试（不连数据库）。"""

from datetime import datetime, timezone

from app.infra.table_stats import build_table_stats

_NOW = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)


def test_manual_analyze_marks_table_analyzed():
    stats = build_table_stats(
        reltuples=500000.0,
        last_analyze=_NOW,
        last_autoanalyze=None,
        n_mod_since_analyze=0,
    )

    assert stats.reltuples == 500000.0
    assert stats.analyzed is True
    assert stats.n_mod_since_analyze == 0


def test_autoanalyze_also_marks_table_analyzed():
    stats = build_table_stats(
        reltuples=100.0,
        last_analyze=None,
        last_autoanalyze=_NOW,
        n_mod_since_analyze=5,
    )

    assert stats.analyzed is True


def test_no_analyze_timestamp_means_not_analyzed():
    stats = build_table_stats(
        reltuples=-1.0,
        last_analyze=None,
        last_autoanalyze=None,
        n_mod_since_analyze=None,
    )

    assert stats.analyzed is False
    assert stats.reltuples == -1.0
    assert stats.n_mod_since_analyze is None
