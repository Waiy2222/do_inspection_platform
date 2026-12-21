"""读取结果的完整性校验与 SQL 占位符判断（纯逻辑，零 I/O）。

在链路里的位置：读取层映射出原始行之后、候选池过滤之前。
- 快照级问题（stats_reset / platform_userid 等）→ 交给上层重读或整轮失败
- 行级问题（字段遗漏、数值矛盾）→ 丢弃该行并记 issue
- SQL 是否有 `$n` 占位符由 has_placeholders() 统一判断（日志参数、初筛共用）
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.domain.candidate_pool import QueryStat

_PLACEHOLDER_RE = re.compile(r"\$\d+")
_MEAN_TOLERANCE_ABS = 1e-6
_MEAN_TOLERANCE_REL = 1e-3

_REQUIRED_ROW_FIELDS = (
    "queryid",
    "userid",
    "query",
    "calls",
    "total_ms",
    "mean_ms",
    "stddev_ms",
    "min_ms",
    "max_ms",
    "rows",
    "shared_blks_read",
    "temp_blks_written",
)
_NON_NEGATIVE_FIELDS = (
    "total_ms",
    "mean_ms",
    "stddev_ms",
    "min_ms",
    "max_ms",
    "rows",
    "shared_blks_read",
    "temp_blks_written",
)


@dataclass(frozen=True, slots=True)
class RawQueryStat:
    """读取层映射出的原始行：保留 NULL，便于校验层发现遗漏。"""

    queryid: int | None
    userid: int | None
    query: str | None
    calls: int | None
    total_ms: float | None
    mean_ms: float | None
    stddev_ms: float | None
    min_ms: float | None
    max_ms: float | None
    rows: int | None
    shared_blks_read: int | None
    temp_blks_written: int | None


@dataclass(frozen=True, slots=True)
class RawTargetSnapshot:
    """一次原始读取结果（未校验、未丢弃任何行）。"""

    stats: tuple[RawQueryStat, ...]
    stats_reset: datetime | None
    platform_userid: int | None


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """一条校验发现的事实。level=snapshot 影响整轮，level=row 只影响该行。"""

    level: Literal["snapshot", "row"]
    code: str
    field: str | None = None
    queryid: int | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ValidationResult:
    stats: tuple[QueryStat, ...]
    issues: tuple[ValidationIssue, ...]

    @property
    def snapshot_valid(self) -> bool:
        return not any(issue.level == "snapshot" for issue in self.issues)


def has_placeholders(sql: str) -> bool:
    """SQL 文本是否含 `$n` 占位符。"""
    return bool(_PLACEHOLDER_RE.search(sql))


def _validate_row(row: RawQueryStat) -> tuple[list[ValidationIssue], QueryStat | None]:
    qid = row.queryid
    issues: list[ValidationIssue] = []

    def add(code: str, *, field: str | None = None, detail: str = "") -> None:
        issues.append(ValidationIssue("row", code, field=field, queryid=qid, detail=detail))

    for field_name in _REQUIRED_ROW_FIELDS:
        if getattr(row, field_name) is None:
            add("missing_field", field=field_name)
    if row.query is not None and not row.query.strip():
        add("query_empty", field="query")

    if row.calls is not None and row.calls <= 0:
        add("non_positive_calls", field="calls", detail=f"calls={row.calls}")

    for field_name in _NON_NEGATIVE_FIELDS:
        value = getattr(row, field_name)
        if value is not None and value < 0:
            add("negative_value", field=field_name, detail=f"{field_name}={value}")

    if row.min_ms is not None and row.max_ms is not None and row.min_ms > row.max_ms:
        add("min_greater_than_max", field="min_ms", detail=f"min={row.min_ms} max={row.max_ms}")

    if (
        row.min_ms is not None
        and row.max_ms is not None
        and row.mean_ms is not None
        and not (row.min_ms <= row.mean_ms <= row.max_ms)
    ):
        add("mean_out_of_range", field="mean_ms", detail=f"min={row.min_ms} mean={row.mean_ms} max={row.max_ms}")

    if row.calls is not None and row.calls > 0 and row.total_ms is not None and row.mean_ms is not None:
        expected = row.total_ms / row.calls
        tolerance = max(_MEAN_TOLERANCE_ABS, abs(expected) * _MEAN_TOLERANCE_REL)
        if abs(row.mean_ms - expected) > tolerance:
            add(
                "mean_total_mismatch",
                field="mean_ms",
                detail=f"mean={row.mean_ms} total/calls={expected}",
            )

    if issues:
        return issues, None

    stat = QueryStat(
        queryid=row.queryid,  # type: ignore[arg-type]
        userid=row.userid,  # type: ignore[arg-type]
        query=row.query,  # type: ignore[arg-type]
        calls=row.calls,  # type: ignore[arg-type]
        total_ms=row.total_ms,  # type: ignore[arg-type]
        mean_ms=row.mean_ms,  # type: ignore[arg-type]
        stddev_ms=row.stddev_ms,  # type: ignore[arg-type]
        min_ms=row.min_ms,  # type: ignore[arg-type]
        max_ms=row.max_ms,  # type: ignore[arg-type]
        rows=row.rows,  # type: ignore[arg-type]
        shared_blks_read=row.shared_blks_read,  # type: ignore[arg-type]
        temp_blks_written=row.temp_blks_written,  # type: ignore[arg-type]
    )
    return issues, stat


def validate_snapshot(raw: RawTargetSnapshot, *, now: datetime) -> ValidationResult:
    """校验快照完整性；合法行映射为 QueryStat，问题行丢弃并记 issue。"""
    issues: list[ValidationIssue] = []

    if raw.stats_reset is None:
        issues.append(ValidationIssue("snapshot", "stats_reset_missing", field="stats_reset"))
    elif raw.stats_reset > now:
        issues.append(
            ValidationIssue(
                "snapshot",
                "stats_reset_in_future",
                field="stats_reset",
                detail=f"stats_reset={raw.stats_reset.isoformat()} now={now.isoformat()}",
            )
        )
    if raw.platform_userid is None:
        issues.append(ValidationIssue("snapshot", "platform_userid_missing", field="platform_userid"))

    accepted: list[QueryStat] = []
    # pg_stat_statements 按 (userid, dbid, queryid) 分组：同一 queryid 不同用户是多行，属正常
    seen_keys: set[tuple[int, int]] = set()

    for row in raw.stats:
        row_issues, stat = _validate_row(row)
        if row_issues:
            issues.extend(row_issues)
            continue
        assert stat is not None
        key = (stat.userid, stat.queryid)
        if key in seen_keys:
            issues.append(
                ValidationIssue(
                    "row",
                    "duplicate_queryid",
                    field="queryid",
                    queryid=stat.queryid,
                    detail=f"(userid={stat.userid}, queryid={stat.queryid}) appears more than once",
                )
            )
            continue
        seen_keys.add(key)
        accepted.append(stat)

    return ValidationResult(
        stats=tuple(accepted),
        issues=tuple(issues),
    )
