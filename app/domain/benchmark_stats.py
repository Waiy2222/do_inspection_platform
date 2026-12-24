"""benchmark 耗时统计（纯逻辑）：最近秩法算 P50 / P95。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DurationSummary:
    count: int
    min_ms: float
    max_ms: float
    mean_ms: float
    p50_ms: float
    p95_ms: float


def nearest_rank(values: Sequence[float], percentile: float) -> float:
    """最近秩法分位数：排序后取第 ceil(percentile/100 * n) 个（1-based）。"""
    if not values:
        raise ValueError("values 不能为空")
    if not 0 < percentile <= 100:
        raise ValueError(f"percentile 必须在 (0, 100] 内：{percentile}")
    ordered = sorted(values)
    rank = math.ceil(percentile / 100.0 * len(ordered))
    rank = min(max(rank, 1), len(ordered))
    return ordered[rank - 1]


def summarize_durations(durations_ms: Sequence[float]) -> DurationSummary:
    if not durations_ms:
        raise ValueError("durations_ms 不能为空")
    return DurationSummary(
        count=len(durations_ms),
        min_ms=min(durations_ms),
        max_ms=max(durations_ms),
        mean_ms=sum(durations_ms) / len(durations_ms),
        p50_ms=nearest_rank(durations_ms, 50),
        p95_ms=nearest_rank(durations_ms, 95),
    )
