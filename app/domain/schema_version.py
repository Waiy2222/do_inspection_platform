"""schema_version 计算（纯逻辑，零 I/O）。

design 6.9：用 pglast 从查询 SQL 提取涉及的表 → 对这些表的结构（列 / 约束 / 索引，
不含 oid、行数、统计信息）按名字排序拼规范文本 → SHA-256；附算法版本号。

task 幂等键 = card_id + schema_version；表结构变化 → 旧 task「已失效」。
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass

from pglast import parse_sql
from pglast.error import Error as PglastError
from pglast.visitors import Visitor

SCHEMA_VERSION_ALGO = 1


class SchemaParseError(Exception):
    """SQL 无法被 pglast 解析（拿不到涉及的表）。"""


@dataclass(frozen=True, slots=True)
class TableRef:
    schema: str
    name: str


@dataclass(frozen=True, slots=True)
class ColumnStructure:
    name: str
    data_type: str
    not_null: bool
    default: str | None = None


@dataclass(frozen=True, slots=True)
class ConstraintStructure:
    name: str
    definition: str


@dataclass(frozen=True, slots=True)
class IndexStructure:
    name: str
    definition: str


@dataclass(frozen=True, slots=True)
class TableStructure:
    """一张表的结构快照；exists=False 表示 SQL 引用了但库里没有这张表。"""

    schema: str
    name: str
    columns: tuple[ColumnStructure, ...] = ()
    constraints: tuple[ConstraintStructure, ...] = ()
    indexes: tuple[IndexStructure, ...] = ()
    exists: bool = True


class _RangeVarCollector(Visitor):
    def __init__(self) -> None:
        self.rels: list[tuple[str | None, str]] = []
        self.cte_names: set[str] = set()

    def visit_RangeVar(self, ancestors, node) -> None:
        self.rels.append((node.schemaname, node.relname))

    def visit_CommonTableExpr(self, ancestors, node) -> None:
        self.cte_names.add(node.ctename)


def extract_table_refs(
    sql: str, *, default_schema: str = "public"
) -> tuple[TableRef, ...]:
    """从 SQL 里解析出涉及的表（schema, 表名），去重并排序；CTE 别名不算表。"""
    try:
        trees = parse_sql(sql)
    except PglastError as exc:
        raise SchemaParseError(str(exc)) from exc

    collector = _RangeVarCollector()
    for tree in trees:
        collector(tree)

    refs = {
        (schema or default_schema, name)
        for schema, name in collector.rels
        if not (schema is None and name in collector.cte_names)
    }
    return tuple(TableRef(schema, name) for schema, name in sorted(refs))


def _canonical_text(tables: Sequence[TableStructure]) -> str:
    lines: list[str] = []
    for table in sorted(tables, key=lambda t: (t.schema, t.name)):
        lines.append(f"table {table.schema}.{table.name}")
        if not table.exists:
            lines.append("  missing")
            continue
        for column in table.columns:
            default = "<none>" if column.default is None else column.default
            lines.append(
                f"  column {column.name} | {column.data_type} | "
                f"not_null={column.not_null} | default={default}"
            )
        for constraint in table.constraints:
            lines.append(f"  constraint {constraint.name} | {constraint.definition}")
        for index in table.indexes:
            lines.append(f"  index {index.name} | {index.definition}")
    return "\n".join(lines)


def compute_schema_version(tables: Sequence[TableStructure]) -> str:
    """对一组表结构做规范化文本 + SHA-256，返回 64 位十六进制指纹。"""
    return hashlib.sha256(_canonical_text(tables).encode("utf-8")).hexdigest()
