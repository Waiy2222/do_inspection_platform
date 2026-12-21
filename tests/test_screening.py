"""初筛纯逻辑测试（不连数据库）。"""

import pytest

from app.domain.candidate_pool import QueryStat
from app.domain.screening import (
    ParamInfo,
    ScreenInput,
    ScreeningThresholds,
    TableStats,
    screen_query,
)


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


def _plan(**overrides) -> dict:
    plan = {
        "Node Type": "Seq Scan",
        "Relation Name": "orders",
        "Plan Rows": 1000,
        "Plans": [],
    }
    plan.update(overrides)
    return plan


def _has_room_plan() -> dict:
    """带 Filter 的 Seq Scan：过 P2/P4/P3，但不命中形状 A/B。"""
    return _plan(Filter="(user_id = $1)")


def _index_plan(**overrides) -> dict:
    plan = {
        "Node Type": "Index Scan",
        "Index Name": "idx_orders_user_id",
        "Relation Name": "orders",
        "Index Cond": "(user_id = $1)",
        "Plans": [],
    }
    plan.update(overrides)
    return plan


def _screen(*, plan=None, stat=None, table_stats=None, params=None, thresholds=None):
    return screen_query(
        ScreenInput(
            stat=stat or _stat(),
            plan=plan,
            table_stats=table_stats,
            params=params or ParamInfo(has_placeholders=True, plan_source="prod_generic"),
            thresholds=thresholds or ScreeningThresholds(),
        )
    )


# ---- P1: 计划拿得到 ----

def test_missing_plan_returns_cannot_screen():
    result = _screen(plan=None)

    assert result.verdict == "cannot_screen"
    assert result.reason == "no_plan"


def test_available_plan_passes_p1():
    result = _screen(plan=_plan())

    assert result.verdict != "cannot_screen"


# ---- P2: 单表、单扫描节点 ----

def test_join_with_two_scans_fails_p2_with_has_room():
    plan = {
        "Node Type": "Hash Join",
        "Plans": [
            _plan(**{"Node Type": "Seq Scan", "Relation Name": "orders"}),
            _plan(**{"Node Type": "Seq Scan", "Relation Name": "users"}),
        ],
    }

    result = _screen(plan=plan)

    assert result.verdict == "has_room"
    assert result.reason == "not_single_table_single_scan"
    assert result.detail["scan_count"] == 2
    assert result.detail["relations"] == ["orders", "users"]


def test_two_scans_of_same_table_fail_p2():
    plan = {
        "Node Type": "Nested Loop",
        "Plans": [
            _plan(**{"Relation Name": "orders"}),
            _plan(**{"Relation Name": "orders"}),
        ],
    }

    result = _screen(plan=plan)

    assert result.verdict == "has_room"
    assert result.detail["scan_count"] == 2


def test_plan_without_any_scan_fails_p2():
    plan = {"Node Type": "Result", "Plans": []}

    result = _screen(plan=plan)

    assert result.verdict == "has_room"
    assert result.reason == "not_single_table_single_scan"
    assert result.detail["scan_count"] == 0


def test_single_scan_without_relation_name_fails_p2():
    plan = {"Node Type": "Subquery Scan", "Plans": [_plan()]}

    result = _screen(plan=plan)

    assert result.verdict == "has_room"
    assert result.reason == "not_single_table_single_scan"


def test_bitmap_plan_has_two_scan_nodes_and_fails_p2():
    plan = {
        "Node Type": "Bitmap Heap Scan",
        "Relation Name": "orders",
        "Plans": [
            {
                "Node Type": "Bitmap Index Scan",
                "Index Name": "orders_pkey",
                "Plans": [],
            }
        ],
    }

    result = _screen(plan=plan)

    assert result.verdict == "has_room"
    assert result.detail["scan_count"] == 2


def test_single_parallel_seq_scan_passes_p2():
    plan = {
        "Node Type": "Gather",
        "Plans": [
            {
                "Node Type": "Aggregate",
                "Plans": [
                    _plan(**{"Node Type": "Parallel Seq Scan", "Relation Name": "orders"})
                ],
            }
        ],
    }

    result = _screen(plan=plan)

    assert result.reason != "not_single_table_single_scan"
    assert result.verdict == "has_room"  # 后续形状判定尚未实现


# ---- P4: 统计新鲜 ----

_FRESH = TableStats(reltuples=500_000.0, analyzed=True, n_mod_since_analyze=1_000)


def test_fresh_stats_passes_p4():
    result = _screen(plan=_has_room_plan(), table_stats=_FRESH)

    assert result.reason == "no_shape_matched"


def test_missing_table_stats_returns_has_room():
    result = _screen(plan=_plan(), table_stats=None)

    assert result.verdict == "has_room"
    assert result.reason == "stats_unavailable"


def test_non_positive_reltuples_returns_has_room():
    for reltuples in (0.0, -5.0, None):
        result = _screen(
            plan=_plan(),
            table_stats=TableStats(reltuples=reltuples, analyzed=True, n_mod_since_analyze=0),
        )
        assert result.verdict == "has_room"
        assert result.reason == "stats_reltuples_not_positive"


def test_never_analyzed_table_returns_has_room():
    result = _screen(
        plan=_plan(),
        table_stats=TableStats(reltuples=500_000.0, analyzed=False, n_mod_since_analyze=0),
    )

    assert result.verdict == "has_room"
    assert result.reason == "stats_not_analyzed"


def test_missing_mod_count_returns_has_room():
    result = _screen(
        plan=_plan(),
        table_stats=TableStats(reltuples=500_000.0, analyzed=True, n_mod_since_analyze=None),
    )

    assert result.verdict == "has_room"
    assert result.reason == "stats_mod_count_missing"


def test_stale_stats_returns_has_room():
    result = _screen(
        plan=_plan(),
        table_stats=TableStats(reltuples=500_000.0, analyzed=True, n_mod_since_analyze=60_000),
    )

    assert result.verdict == "has_room"
    assert result.reason == "stats_stale"
    assert result.detail["mod_ratio"] == 0.12
    assert result.detail["threshold"] == 0.10


def test_freshness_ratio_at_threshold_passes():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=TableStats(reltuples=1000.0, analyzed=True, n_mod_since_analyze=100),
    )

    assert result.reason == "no_shape_matched"


def test_custom_freshness_threshold_is_respected():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=TableStats(reltuples=1000.0, analyzed=True, n_mod_since_analyze=150),
        thresholds=ScreeningThresholds(stats_freshness_ratio=0.20),
    )

    assert result.reason == "no_shape_matched"


# ---- P3: 参数 ----

def test_no_placeholders_passes_without_param_detail():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=_FRESH,
        params=ParamInfo(has_placeholders=False, plan_source=None),
    )

    assert result.verdict == "has_room"
    assert result.reason == "no_shape_matched"
    assert "params_source" not in result.detail


def test_placeholders_with_generic_plan_passes():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=_FRESH,
        params=ParamInfo(has_placeholders=True, plan_source="prod_generic"),
    )

    assert result.reason == "no_shape_matched"
    assert result.detail["plan_source"] == "prod_generic"


def test_placeholders_with_estimated_plan_passes():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=_FRESH,
        params=ParamInfo(has_placeholders=True, plan_source="prod_estimated"),
    )

    assert result.reason == "no_shape_matched"
    assert result.detail["plan_source"] == "prod_estimated"


def test_placeholders_without_plan_source_returns_cannot_screen():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=_FRESH,
        params=ParamInfo(has_placeholders=True, plan_source=None),
    )

    assert result.verdict == "cannot_screen"
    assert result.reason == "param_plan_source_missing"


def test_placeholders_with_unknown_plan_source_returns_cannot_screen():
    result = _screen(
        plan=_has_room_plan(),
        table_stats=_FRESH,
        params=ParamInfo(has_placeholders=True, plan_source="made_up"),
    )

    assert result.verdict == "cannot_screen"
    assert result.reason == "param_plan_source_unknown"
    assert result.detail["plan_source"] == "made_up"


# ---- 形状 A：已最优 ----

def test_index_scan_small_result_matches_shape_a():
    result = _screen(plan=_index_plan(), table_stats=_FRESH)

    assert result.verdict == "already_optimal"
    assert result.reason == "matches_shape_a"
    assert result.detail["avg_rows_per_call"] == 10.0
    assert result.detail["selectivity"] == pytest.approx(10.0 / 500_000.0)
    assert result.detail["plan_source"] == "prod_generic"


def test_index_only_scan_matches_shape_a():
    plan = _index_plan(**{"Node Type": "Index Only Scan"})

    result = _screen(plan=plan, table_stats=_FRESH)

    assert result.verdict == "already_optimal"


def test_shape_a_rejected_when_filter_present():
    plan = _index_plan(Filter="(status = 'paid')")

    result = _screen(plan=plan, table_stats=_FRESH)

    assert result.verdict == "has_room"
    assert result.reason == "no_shape_matched"


def test_shape_a_rejected_when_sort_or_window_present():
    for node_type in ("Sort", "WindowAgg"):
        plan = {
            "Node Type": node_type,
            "Plans": [_index_plan()],
        }
        result = _screen(plan=plan, table_stats=_FRESH)
        assert result.verdict == "has_room"


def test_shape_a_rejected_when_temp_blocks_written():
    result = _screen(
        plan=_index_plan(),
        table_stats=_FRESH,
        stat=_stat(temp_blks_written=1),
    )

    assert result.verdict == "has_room"


def test_shape_a_rejected_when_avg_rows_exceeds_tiny_rows():
    result = _screen(
        plan=_index_plan(),
        table_stats=_FRESH,
        stat=_stat(calls=10, rows=10_001, total_ms=100.0, mean_ms=10.0),
    )

    assert result.verdict == "has_room"


def test_shape_a_rejected_when_selectivity_exceeds_threshold():
    # avg_rows = 100 / 10 = 10；reltuples = 50 → 选择性 20% > 10%
    result = _screen(
        plan=_index_plan(),
        table_stats=TableStats(reltuples=50.0, analyzed=True, n_mod_since_analyze=0),
    )

    assert result.verdict == "has_room"


def test_shape_a_accepts_boundary_selectivity_and_tiny_rows():
    # avg_rows = 10000 / 10 = 1000（正好 tiny_rows）；reltuples = 10000 → 选择性 0.10（正好阈值）
    result = _screen(
        plan=_index_plan(),
        table_stats=TableStats(reltuples=10_000.0, analyzed=True, n_mod_since_analyze=0),
        stat=_stat(calls=10, rows=10_000, total_ms=100.0, mean_ms=10.0),
    )

    assert result.verdict == "already_optimal"
    assert result.detail["avg_rows_per_call"] == 1000.0
    assert result.detail["selectivity"] == pytest.approx(0.10)


# ---- 形状 B：无空间 ----

def test_seq_scan_without_filter_matches_shape_b():
    result = _screen(plan=_plan(), table_stats=_FRESH)

    assert result.verdict == "no_room"
    assert result.reason == "matches_shape_b"
    assert result.detail["scan_node_type"] == "Seq Scan"


def test_parallel_seq_scan_with_aggregate_and_gather_matches_shape_b():
    plan = {
        "Node Type": "Aggregate",
        "Partial Mode": "Finalize",
        "Output": ["count(*)"],
        "Plans": [
            {
                "Node Type": "Gather",
                "Plans": [
                    {
                        "Node Type": "Aggregate",
                        "Partial Mode": "Partial",
                        "Output": ["count(*)"],
                        "Plans": [
                            _plan(
                                **{
                                    "Node Type": "Parallel Seq Scan",
                                    "Relation Name": "orders",
                                }
                            )
                        ],
                    }
                ],
            }
        ],
    }

    result = _screen(plan=plan, table_stats=_FRESH)

    assert result.verdict == "no_room"
    assert result.reason == "matches_shape_b"


def test_shape_b_rejected_when_filter_present_anywhere():
    plan = {
        "Node Type": "Aggregate",
        "Plans": [_plan(Filter="(user_id = $1)")],
    }

    result = _screen(plan=plan, table_stats=_FRESH)

    assert result.verdict == "has_room"


def test_shape_b_rejected_when_sort_window_or_limit_present():
    for node_type in ("Sort", "WindowAgg", "Limit"):
        plan = {"Node Type": node_type, "Plans": [_plan()]}
        result = _screen(plan=plan, table_stats=_FRESH)
        assert result.verdict == "has_room"
        assert result.reason == "no_shape_matched"


def test_shape_b_rejected_when_output_has_min_or_max():
    for expr in ("min(created_at)", "max(orders.created_at)"):
        plan = {
            "Node Type": "Aggregate",
            "Output": [expr],
            "Plans": [_plan()],
        }
        result = _screen(plan=plan, table_stats=_FRESH)
        assert result.verdict == "has_room"


def test_shape_b_rejected_when_disallowed_node_present():
    plan = {"Node Type": "Memoize", "Plans": [_plan()]}

    result = _screen(plan=plan, table_stats=_FRESH)

    assert result.verdict == "has_room"


def test_shape_b_rejected_when_temp_blocks_written():
    result = _screen(
        plan=_plan(),
        table_stats=_FRESH,
        stat=_stat(temp_blks_written=3),
    )

    assert result.verdict == "has_room"


def test_no_placeholders_shape_b_detail_has_no_param_fields():
    result = _screen(
        plan=_plan(),
        table_stats=_FRESH,
        params=ParamInfo(has_placeholders=False, plan_source=None),
    )

    assert result.verdict == "no_room"
    assert "params_source" not in result.detail
