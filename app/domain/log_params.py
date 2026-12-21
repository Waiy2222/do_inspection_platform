"""第 1 跳「发现」：用 CSV 慢查询日志给候选查询匹配参数样本（纯逻辑，零 I/O）。

在链路里的位置：读取日志（app/infra/query_log.py）之后、写 snapshot 之前。
- match_log_entries: 过滤到目标库 / 排除平台自身用户 / 候选 queryid，只留执行类日志行
  （statement / execute；parse / bind 不算一次执行）；同一 queryid 按
  (SQL, 参数文本) 去重后保留最近一次执行，最多留 MAX_PARAM_SAMPLES 组；
  超出上限时按耗时均匀取样（含最快、最慢），并额外保留最近一次执行
- resolve_snapshot_params: 按候选 SQL 是否有 `$n` 占位符，给出 snapshot.params 与
  params_source（log_sample / not_required / none）

设计 9.1「原样存、原样执行」：日志里的 SQL 与参数文本原样保留，不做「值填回模板」拼接。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.domain.query_log import QueryLogEntry
from app.domain.stats_validation import has_placeholders

_EXECUTION_PHASES = ("statement", "execute")

# 每个 queryid 写入 snapshot 的去重参数样本上限（超出时按耗时代表取样）
MAX_PARAM_SAMPLES = 20

_ParamKey = tuple[str, tuple[tuple[str, str], ...]]
_DedupSamples = dict[_ParamKey, tuple[int, QueryLogEntry]]


@dataclass(frozen=True, slots=True)
class SnapshotParams:
    """准备写入 snapshot.params / params_source 的结果。"""

    params: dict[str, object] | None
    params_source: str


def _quantile_positions(length: int, count: int) -> list[int]:
    """在 0..length-1 中均匀取 count 个下标（含首尾）。要求 length >= count >= 1。"""
    if count == 1:
        return [0]
    return [i * (length - 1) // (count - 1) for i in range(count)]


def _select_samples(samples: _DedupSamples, *, max_samples: int) -> tuple[QueryLogEntry, ...]:
    """从去重后的样本里选出要写入 snapshot 的代表，按最后出现顺序返回。"""
    ordered = sorted(samples.values(), key=lambda item: item[0])
    if len(ordered) <= max_samples:
        return tuple(entry for _, entry in ordered)

    latest_index, latest_entry = ordered[-1]
    if max_samples == 1:
        return (latest_entry,)

    # 按耗时排序后均匀抽样（覆盖最快 / 最慢 / 中位附近），再补上最近一次执行
    by_duration = sorted(ordered, key=lambda item: (item[1].duration_ms, item[0]))
    picked: dict[int, QueryLogEntry] = {}
    for position in _quantile_positions(len(by_duration), max_samples - 1):
        index, entry = by_duration[position]
        picked[index] = entry
    picked[latest_index] = latest_entry
    return tuple(entry for _, entry in sorted(picked.items()))


def match_log_entries(
    entries: Iterable[QueryLogEntry],
    *,
    query_ids: Iterable[int],
    database_name: str,
    platform_user: str | None = None,
    max_samples: int = MAX_PARAM_SAMPLES,
) -> dict[int, tuple[QueryLogEntry, ...]]:
    """按 queryid 给候选查询挑出去重后的代表参数样本。

    - 过滤：queryid 在候选里、database_name 是目标库、user_name 不是平台自身、
      phase 为 statement / execute
    - 去重：同一 queryid 下「SQL 文本 + 参数文本」相同视为同一组，只保留最近一次执行
      （一次遍历、哈希去重；不随样本数平方增长）
    - 每组最多 max_samples 条：未超限全留；超限时按耗时均匀取样（含最快 / 最慢）
      并额外保留最近一次执行；结果按最后出现顺序排列
    """
    if max_samples < 1:
        raise ValueError("max_samples must be >= 1")

    wanted = set(query_ids)
    matched: dict[int, _DedupSamples] = {}
    for index, entry in enumerate(entries):
        if entry.query_id is None or entry.query_id not in wanted:
            continue
        if entry.database_name != database_name:
            continue
        if platform_user is not None and entry.user_name == platform_user:
            continue
        if entry.phase not in _EXECUTION_PHASES:
            continue

        key: _ParamKey = (entry.query, entry.parameters)
        matched.setdefault(entry.query_id, {})[key] = (index, entry)

    return {
        queryid: _select_samples(samples, max_samples=max_samples)
        for queryid, samples in matched.items()
    }


def _sample_payload(entry: QueryLogEntry) -> dict[str, object]:
    return {
        "sql": entry.query,
        "parameters": {name: value for name, value in entry.parameters},
        "phase": entry.phase,
        "log_time": entry.log_time,
        "user_name": entry.user_name,
        "duration_ms": entry.duration_ms,
    }


def resolve_snapshot_params(
    query: str, entries: Sequence[QueryLogEntry]
) -> SnapshotParams:
    """决定候选查询的 snapshot 参数列。

    - 查询本身无 `$n` 占位符 → params_source=not_required，params 留空
    - 有占位符且有可用日志样本 → params_source=log_sample，
      params = {"samples": [...]}，原样存 SQL + 参数（每条样本带执行证据）
    - 有占位符但没抓到可用样本（或 execute 行没带参数值）→ params_source=none
    """
    if not has_placeholders(query):
        return SnapshotParams(params=None, params_source="not_required")

    usable = [
        entry
        for entry in entries
        if not (has_placeholders(entry.query) and not entry.parameters)
    ]
    if not usable:
        return SnapshotParams(params=None, params_source="none")

    payload: dict[str, object] = {
        "samples": [_sample_payload(entry) for entry in usable],
    }
    return SnapshotParams(params=payload, params_source="log_sample")
