"""沙箱命名与母版重建判断（纯逻辑，零 I/O）。"""

from __future__ import annotations

from collections.abc import Mapping

SANDBOX_ROLE = "inspector_sandbox"
TEMPLATE_DATABASE = "sandbox_template"
# 数据量变化达到该比例（含等于）就需要重建母版；开发期待校准
TEMPLATE_REBUILD_THRESHOLD = 0.20


def sandbox_database_name(task_id: int) -> str:
    """每个 task 一个独立沙箱库：sandbox_<task_id>。"""
    if isinstance(task_id, bool) or not isinstance(task_id, int) or task_id <= 0:
        raise ValueError(f"task_id 必须是正整数：{task_id!r}")
    return f"sandbox_{task_id}"


def template_rebuild_reason(
    *,
    schema_changed: bool,
    source_row_counts: Mapping[str, int],
    template_row_counts: Mapping[str, int],
    threshold: float = TEMPLATE_REBUILD_THRESHOLD,
) -> str | None:
    """判断母版是否需要重建；不需要返回 None。"""
    if schema_changed:
        return "schema_changed"
    if set(source_row_counts) != set(template_row_counts):
        return "table_set_changed"
    for table in sorted(source_row_counts):
        source = source_row_counts[table]
        template = template_row_counts[table]
        if source < 0 or template < 0:
            raise ValueError(f"行数不能为负：{table}")
        if source == template:
            continue
        if template == 0:
            return f"data_volume_changed:{table}"
        if abs(source - template) / template >= threshold:
            return f"data_volume_changed:{table}"
    return None
