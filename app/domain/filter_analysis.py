"""过滤表达式事实分析（纯逻辑）：函数包列 / 前导 % LIKE / 类型转换 / 涉及列。"""

import json
from dataclasses import dataclass
from typing import Any, Iterator

from pglast.parser import ParseError, parse_sql_json

# 这些 A_Expr kind 属于 LIKE 家族（含 ILIKE）
_LIKE_KINDS = frozenset({"AEXPR_LIKE", "AEXPR_ILIKE"})


@dataclass(frozen=True, slots=True)
class FilterAnalysis:
    """对一个 SQL 布尔表达式的事实提取；只描述结构，不下结论。"""

    columns: tuple[str, ...]
    functions_wrapping_columns: tuple[str, ...]
    leading_wildcard_like: bool
    cast_types: tuple[str, ...]


class FilterParseError(ValueError):
    """表达式无法被 pglast 解析。"""


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _string_values(items: Any) -> list[str]:
    """把 pglast 的 [{"String": {"sval": "x"}}, ...] 拆成字符串列表。"""
    result: list[str] = []
    if not isinstance(items, list):
        return result
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("String"), dict):
            value = item["String"].get("sval")
            if isinstance(value, str):
                result.append(value)
    return result


def analyze_filter_expression(expr: str) -> FilterAnalysis:
    """把 WHERE/Filter 片段包进 SELECT 1 WHERE ... 用 pglast 解析并提取事实。"""
    try:
        tree = json.loads(parse_sql_json(f"SELECT 1 WHERE {expr}"))
    except ParseError as exc:
        raise FilterParseError(f"无法解析过滤表达式：{exc}") from exc

    columns: list[str] = []
    wrapped_functions: list[str] = []
    cast_types: list[str] = []
    leading_wildcard_like = False

    for node in _walk(tree):
        if "ColumnRef" in node and isinstance(node["ColumnRef"], dict):
            fields = _string_values(node["ColumnRef"].get("fields"))
            # 跳过 SELECT * 的 A_Star
            if any(isinstance(f, dict) and "A_Star" in f for f in node["ColumnRef"].get("fields", [])):
                continue
            name = ".".join(fields)
            if name and name not in columns:
                columns.append(name)

        if "FuncCall" in node and isinstance(node["FuncCall"], dict):
            call = node["FuncCall"]
            has_column_arg = any("ColumnRef" in inner for inner in _walk(call.get("args", [])))
            if has_column_arg:
                func_names = _string_values(call.get("funcname"))
                func_name = ".".join(func_names) if func_names else "<unknown>"
                if func_name not in wrapped_functions:
                    wrapped_functions.append(func_name)

        if "A_Expr" in node and isinstance(node["A_Expr"], dict):
            a_expr = node["A_Expr"]
            if a_expr.get("kind") in _LIKE_KINDS:
                rexpr = a_expr.get("rexpr")
                const = rexpr.get("A_Const") if isinstance(rexpr, dict) else None
                sval = const.get("sval") if isinstance(const, dict) else None
                pattern = sval.get("sval") if isinstance(sval, dict) else None
                if isinstance(pattern, str) and pattern.startswith("%"):
                    leading_wildcard_like = True

        if "TypeCast" in node and isinstance(node["TypeCast"], dict):
            type_name = node["TypeCast"].get("typeName")
            names: list[str] = []
            if isinstance(type_name, dict):
                for inner in _walk(type_name):
                    if "names" in inner:
                        names = _string_values(inner["names"])
                        break
            cast_name = names[-1] if names else "<unknown>"
            if cast_name not in cast_types:
                cast_types.append(cast_name)

    return FilterAnalysis(
        columns=tuple(columns),
        functions_wrapping_columns=tuple(wrapped_functions),
        leading_wildcard_like=leading_wildcard_like,
        cast_types=tuple(cast_types),
    )


def analysis_to_dict(analysis: FilterAnalysis) -> dict[str, Any]:
    return {
        "columns": list(analysis.columns),
        "functions_wrapping_columns": list(analysis.functions_wrapping_columns),
        "leading_wildcard_like": analysis.leading_wildcard_like,
        "cast_types": list(analysis.cast_types),
    }
