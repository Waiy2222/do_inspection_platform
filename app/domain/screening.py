"""第 1 跳「发现」：初筛规则纯逻辑（零 I/O）。

在链路里的位置：候选池过滤之后、建 task 之前（design 5.6）。
只回答「有没有救」，拿不准一律 has_room 交给 Agent。

判定顺序：
    P1 计划拿得到 → P2 单表单扫描 → P4 统计新鲜 → P3 参数
    → 形状 A（already_optimal）→ 形状 B（no_room）→ 其余 has_room

输入的计划树来自 EXPLAIN (VERBOSE, FORMAT JSON) 的 Plan 节点（VERBOSE 才带 Output，
形状 B 用它判断输出里有没有 min/max）。
not_applicable（幂等守门 / low_reuse）由入库编排层在调用初筛前判断。
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from app.domain.candidate_pool import QueryStat

Verdict = Literal[
    "already_optimal",
    "no_room",
    "has_room",
    "cannot_screen",
    "not_applicable",
]

_SHAPE_A_SCAN_TYPES = frozenset({"Index Scan", "Index Only Scan"})
_SHAPE_B_SCAN_TYPES = frozenset({"Seq Scan", "Parallel Seq Scan"})
_SHAPE_B_ALLOWED_NODE_TYPES = frozenset(
    {
        "Seq Scan",
        "Parallel Seq Scan",
        "Aggregate",
        "GroupAggregate",
        "HashAggregate",
        "Gather",
        "Gather Merge",
        "Result",
    }
)
_ORDER_NODE_TYPES = frozenset({"Sort", "Incremental Sort", "WindowAgg"})
_SHAPE_B_FORBIDDEN_NODE_TYPES = _ORDER_NODE_TYPES | {"Limit"}
_MIN_MAX_OUTPUT_RE = re.compile(r"\b(?:min|max)\s*\(", re.IGNORECASE)
_ALLOWED_PARAM_PLAN_SOURCES = frozenset({"prod_estimated", "prod_generic"})


@dataclass(frozen=True, slots=True)
class ScreeningThresholds:
    tiny_rows: int = 1000
    max_selectivity: float = 0.10
    stats_freshness_ratio: float = 0.10


@dataclass(frozen=True, slots=True)
class TableStats:
    """P4 用的表统计事实（来自 pg_class / pg_stat_user_tables）。"""

    reltuples: float | None
    analyzed: bool
    n_mod_since_analyze: int | None


@dataclass(frozen=True, slots=True)
class ParamInfo:
    """P3 用的参数事实。"""

    has_placeholders: bool
    plan_source: str | None = None


@dataclass(frozen=True, slots=True)
class ScreenInput:
    stat: QueryStat
    # EXPLAIN (VERBOSE, FORMAT JSON) 解析后的 Plan 节点（顶层 {"Plan": {...}} 的 Plan 值）
    plan: dict[str, Any] | None
    table_stats: TableStats | None
    params: ParamInfo
    thresholds: ScreeningThresholds = field(default_factory=ScreeningThresholds)


@dataclass(frozen=True, slots=True)
class ScreenResult:
    verdict: Verdict
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


def _iter_plan_nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """先序遍历计划树（含根节点）。"""
    yield plan
    for child in plan.get("Plans") or []:
        yield from _iter_plan_nodes(child)


def _is_scan_node(node: dict[str, Any]) -> bool:
    return str(node.get("Node Type", "")).endswith(" Scan")


def single_scan_relation(plan: dict[str, Any]) -> tuple[str, str] | None:
    """计划树恰有 1 个带 Relation Name 的扫描节点时返回 (schema, 表名)，否则 None。"""
    scan_nodes = [node for node in _iter_plan_nodes(plan) if _is_scan_node(node)]
    if len(scan_nodes) != 1:
        return None
    relation = scan_nodes[0].get("Relation Name")
    if not relation:
        return None
    schema = scan_nodes[0].get("Schema") or "public"
    return str(schema), str(relation)


def _has_filter(nodes: list[dict[str, Any]]) -> bool:
    return any(node.get("Filter") not in (None, "") for node in nodes)


def _has_min_max_output(nodes: list[dict[str, Any]]) -> bool:
    for node in nodes:
        for expr in node.get("Output") or []:
            if isinstance(expr, str) and _MIN_MAX_OUTPUT_RE.search(expr):
                return True
    return False


def _check_stats_freshness(inp: ScreenInput) -> ScreenResult | None:
    """P4：不满足时返回 has_room 结果；通过返回 None。"""
    stats = inp.table_stats
    if stats is None:
        return ScreenResult("has_room", "stats_unavailable", {})

    if stats.reltuples is None or stats.reltuples <= 0:
        return ScreenResult(
            "has_room",
            "stats_reltuples_not_positive",
            {"reltuples": stats.reltuples},
        )

    if not stats.analyzed:
        return ScreenResult(
            "has_room",
            "stats_not_analyzed",
            {"reltuples": stats.reltuples, "analyzed": stats.analyzed},
        )

    if stats.n_mod_since_analyze is None:
        return ScreenResult(
            "has_room",
            "stats_mod_count_missing",
            {"reltuples": stats.reltuples, "n_mod_since_analyze": None},
        )

    ratio = stats.n_mod_since_analyze / stats.reltuples
    threshold = inp.thresholds.stats_freshness_ratio
    if ratio > threshold:
        return ScreenResult(
            "has_room",
            "stats_stale",
            {
                "reltuples": stats.reltuples,
                "n_mod_since_analyze": stats.n_mod_since_analyze,
                "mod_ratio": ratio,
                "threshold": threshold,
            },
        )
    return None


def _check_params(inp: ScreenInput) -> tuple[ScreenResult | None, dict[str, Any]]:
    """P3：返回 (不通过时的结果, 通过时记进 detail 的事实)。"""
    params = inp.params
    if not params.has_placeholders:
        return None, {}
    if params.plan_source is None:
        return (
            ScreenResult("cannot_screen", "param_plan_source_missing", {}),
            {},
        )
    if params.plan_source not in _ALLOWED_PARAM_PLAN_SOURCES:
        return (
            ScreenResult(
                "cannot_screen",
                "param_plan_source_unknown",
                {"plan_source": params.plan_source},
            ),
            {},
        )
    return None, {"plan_source": params.plan_source}


def _check_shape_a(
    inp: ScreenInput,
    scan_node: dict[str, Any],
    nodes: list[dict[str, Any]],
    p3_detail: dict[str, Any],
) -> ScreenResult | None:
    """形状 A「已最优」→ already_optimal；不命中返回 None。"""
    if scan_node.get("Node Type") not in _SHAPE_A_SCAN_TYPES:
        return None
    if _has_filter(nodes):
        return None
    if any(node.get("Node Type") in _ORDER_NODE_TYPES for node in nodes):
        return None
    if inp.stat.temp_blks_written != 0:
        return None

    avg_rows_per_call = inp.stat.rows / inp.stat.calls
    if avg_rows_per_call > inp.thresholds.tiny_rows:
        return None

    reltuples = inp.table_stats.reltuples  # P4 已保证非空且 > 0
    selectivity = avg_rows_per_call / reltuples
    if selectivity > inp.thresholds.max_selectivity:
        return None

    return ScreenResult(
        "already_optimal",
        "matches_shape_a",
        {
            **p3_detail,
            "scan_node_type": scan_node.get("Node Type"),
            "avg_rows_per_call": avg_rows_per_call,
            "selectivity": selectivity,
        },
    )


def _check_shape_b(
    inp: ScreenInput,
    scan_node: dict[str, Any],
    nodes: list[dict[str, Any]],
    p3_detail: dict[str, Any],
) -> ScreenResult | None:
    """形状 B「无空间」→ no_room；不命中返回 None。"""
    if scan_node.get("Node Type") not in _SHAPE_B_SCAN_TYPES:
        return None
    if _has_filter(nodes):
        return None
    if any(node.get("Node Type") in _SHAPE_B_FORBIDDEN_NODE_TYPES for node in nodes):
        return None
    if _has_min_max_output(nodes):
        return None
    if any(node.get("Node Type") not in _SHAPE_B_ALLOWED_NODE_TYPES for node in nodes):
        return None
    if inp.stat.temp_blks_written != 0:
        return None

    return ScreenResult(
        "no_room",
        "matches_shape_b",
        {
            **p3_detail,
            "scan_node_type": scan_node.get("Node Type"),
        },
    )


def screen_query(inp: ScreenInput) -> ScreenResult:
    """按 design 5.6 判定初筛结论。"""
    # P1：计划拿得到
    if inp.plan is None:
        return ScreenResult("cannot_screen", "no_plan", {})

    # P2：单表、单扫描节点（否则交给 Agent）
    nodes = list(_iter_plan_nodes(inp.plan))
    scan_nodes = [node for node in nodes if _is_scan_node(node)]
    relations = [node.get("Relation Name") for node in scan_nodes]
    if len(scan_nodes) != 1 or not relations[0]:
        return ScreenResult(
            "has_room",
            "not_single_table_single_scan",
            {
                "scan_count": len(scan_nodes),
                "relations": sorted({r for r in relations if r}),
            },
        )
    scan_node = scan_nodes[0]

    # P4：统计新鲜（reltuples > 0、分析过、改动比例 ≤ 阈值；否则交给 Agent）
    p4_result = _check_stats_freshness(inp)
    if p4_result is not None:
        return p4_result

    # P3：参数（无占位符 not_required；有占位符要求计划来源合法）
    p3_result, p3_detail = _check_params(inp)
    if p3_result is not None:
        return p3_result

    # 形状 A：已最优 → 不建 task
    shape_a = _check_shape_a(inp, scan_node, nodes, p3_detail)
    if shape_a is not None:
        return shape_a

    # 形状 B：无空间 → 不建 task
    shape_b = _check_shape_b(inp, scan_node, nodes, p3_detail)
    if shape_b is not None:
        return shape_b

    # 其余 → 建 task 交给 Agent
    return ScreenResult("has_room", "no_shape_matched", dict(p3_detail))
