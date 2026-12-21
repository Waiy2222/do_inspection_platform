"""目标库 CSV 慢查询日志行解析（纯逻辑，零 I/O）。

在链路里的位置：第 1 跳「发现」的参数来源（design 9.1）。
解析 PostgreSQL 18 的 csvlog 行（固定 26 列），支持两种形态：
- 简单协议：`duration: X ms  statement: <带字面量的 SQL>`
- 扩展协议：parse / bind / execute 三行，SQL 是 `$n` 模板，参数在 detail 列 `Parameters: $1 = '...'`
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

# PostgreSQL CSV 日志固定 26 列（顺序见 PG 文档 CSV Log Format）
COL_LOG_TIME = 0
COL_USER_NAME = 1
COL_DATABASE_NAME = 2
COL_MESSAGE = 13
COL_DETAIL = 14
COL_QUERY_ID = 25
CSV_LOG_COLUMN_COUNT = 26

_DURATION_RE = re.compile(r"^duration:\s+(?P<ms>[0-9.]+)\s+ms\s+(?P<rest>.*)$", re.DOTALL)
_NAMED_PHASE_RE = re.compile(r"^(?P<action>[A-Za-z_]+)\s+\S+?:\s?(?P<sql>.*)$", re.DOTALL)
_PARAMS_PREFIX_RE = re.compile(r"^parameters:\s+", re.IGNORECASE)
_PARAM_SPLIT_RE = re.compile(r",\s*(?=\$\d+\s*=)")
_PARAM_ITEM_RE = re.compile(r"^\$(\d+)\s*=\s*(.*)$", re.DOTALL)

Phase = Literal["statement", "parse", "bind", "execute", "other"]


@dataclass(frozen=True, slots=True)
class QueryLogEntry:
    """从一行 CSV 日志中解析出的一次查询执行记录。"""

    log_time: str
    user_name: str
    database_name: str
    query_id: int | None
    phase: Phase
    query: str
    duration_ms: float
    # 形如 (("$1", "'54321'"), ("$2", "NULL"))，值是日志里的原始文本表示
    parameters: tuple[tuple[str, str], ...] = ()


def parse_parameters(detail: str) -> tuple[tuple[str, str], ...]:
    """从 detail 列解析 `Parameters: $1 = '54321', $2 = ...`。"""
    if not detail or not _PARAMS_PREFIX_RE.match(detail):
        return ()
    body = _PARAMS_PREFIX_RE.sub("", detail, count=1).strip()
    if not body:
        return ()
    pairs: list[tuple[str, str]] = []
    for part in _PARAM_SPLIT_RE.split(body):
        match = _PARAM_ITEM_RE.match(part.strip())
        if match is not None:
            pairs.append((f"${match.group(1)}", match.group(2).strip()))
    return tuple(pairs)


def _parse_phase(rest: str) -> tuple[Phase, str]:
    if rest.startswith("statement:"):
        return "statement", rest[len("statement:") :].lstrip()
    match = _NAMED_PHASE_RE.match(rest)
    if match is None:
        return "other", rest
    action = match.group("action").lower()
    phase: Phase = action if action in ("parse", "bind", "execute") else "other"
    return phase, match.group("sql").lstrip()


def parse_log_row(row: Sequence[str]) -> QueryLogEntry | None:
    """解析一行 CSV 日志；不是带 duration 的查询记录则返回 None。"""
    if len(row) < CSV_LOG_COLUMN_COUNT:
        return None
    message = row[COL_MESSAGE]
    match = _DURATION_RE.match(message)
    if match is None:
        return None

    phase, query = _parse_phase(match.group("rest"))
    raw_query_id = row[COL_QUERY_ID].strip()
    query_id = int(raw_query_id) if raw_query_id else None
    return QueryLogEntry(
        log_time=row[COL_LOG_TIME],
        user_name=row[COL_USER_NAME],
        database_name=row[COL_DATABASE_NAME],
        query_id=query_id,
        phase=phase,
        query=query,
        duration_ms=float(match.group("ms")),
        parameters=parse_parameters(row[COL_DETAIL]),
    )
