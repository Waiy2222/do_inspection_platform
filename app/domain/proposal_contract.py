"""优化方案契约（design 10.2）：字段结构 + SQL 审查（纯逻辑，零 I/O）。

两层：
- Pydantic 字段结构：contract_version / kind / sql / target / rationale /
  evidence_refs / expected_effect / risk，多余字段拒绝；
- pglast 审查 SQL 文本：
    - 必须且只能是一条语句、语法合法；
    - 按 kind 限语句类型：
        add_index   -> CREATE INDEX（禁 CONCURRENTLY）
        analyze     -> ANALYZE 单表（禁 VACUUM）
        rewrite_sql -> 仅 SELECT（禁 DML/DDL、禁 CTE 内数据修改、禁 FOR UPDATE/SHARE、禁 SELECT INTO）
    - 涉及的表只能落在原查询涉及的表内；与显式 target 交叉核对。

不负责：改动次数上限（编排层）、沙箱 dry-run（工具层）。
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from pglast import ast, parse_sql
from pglast.error import Error as PglastError
from pglast.visitors import Visitor
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    field_validator,
)

from app.domain.schema_version import SchemaParseError, TableRef, extract_table_refs

PROPOSAL_KINDS = ("add_index", "rewrite_sql", "analyze")

TableRefInput = TableRef | tuple[str | None, str]


class ProposalContractError(ValueError):
    """方案不符合契约（可作为回喂信息发还给模型）。"""


@dataclass(frozen=True, slots=True)
class ProposalSqlReview:
    """SQL 审查通过后的结果；target 仅 rewrite_sql 未显式给出时为 None。"""

    kind: str
    sql: str
    target: TableRef | None
    referenced_tables: tuple[TableRef, ...]


def _table_ref(value: TableRefInput, default_schema: str) -> TableRef:
    if isinstance(value, TableRef):
        return value
    schema, name = value
    return TableRef(schema or default_schema, name)


def _format(table: TableRef) -> str:
    return f"{table.schema}.{table.name}"


class _RewriteWalker(Visitor):
    """扫描 SELECT 整棵树：找数据修改语句、行锁子句、SELECT INTO。"""

    def __init__(self) -> None:
        self.dml_nodes: set[str] = set()
        self.has_locking = False
        self.has_into = False

    def visit_InsertStmt(self, ancestors, node) -> None:
        self.dml_nodes.add("INSERT")

    def visit_UpdateStmt(self, ancestors, node) -> None:
        self.dml_nodes.add("UPDATE")

    def visit_DeleteStmt(self, ancestors, node) -> None:
        self.dml_nodes.add("DELETE")

    def visit_MergeStmt(self, ancestors, node) -> None:
        self.dml_nodes.add("MERGE")

    def visit_SelectStmt(self, ancestors, node) -> None:
        if node.lockingClause:
            self.has_locking = True
        if node.intoClause:
            self.has_into = True


def _check_allowed(
    table: TableRef, allowed: set[TableRef], *, kind: str
) -> None:
    if table not in allowed:
        raise ProposalContractError(
            f"{kind} 只能针对原查询涉及的表，目标表 {_format(table)} 不在原查询中"
        )


def _check_target(
    table: TableRef, target: TableRef | None
) -> None:
    if target is not None and target != table:
        raise ProposalContractError(
            f"target（{_format(target)}）与 SQL 中的表（{_format(table)}）不一致"
        )


def _review_add_index(
    stmt, *, sql: str, target: TableRef | None, allowed: set[TableRef],
    default_schema: str,
) -> ProposalSqlReview:
    if not isinstance(stmt, ast.IndexStmt):
        raise ProposalContractError("kind=add_index 时 sql 必须是 CREATE INDEX 语句")
    if stmt.concurrent:
        raise ProposalContractError(
            "沙箱事务内不支持 CREATE INDEX CONCURRENTLY，请使用普通 CREATE INDEX"
        )
    relation = stmt.relation
    table = TableRef(relation.schemaname or default_schema, relation.relname)
    _check_allowed(table, allowed, kind="add_index")
    _check_target(table, target)
    return ProposalSqlReview(
        kind="add_index", sql=sql, target=table, referenced_tables=(table,)
    )


def _review_analyze(
    stmt, *, sql: str, target: TableRef | None, allowed: set[TableRef],
    default_schema: str,
) -> ProposalSqlReview:
    if not isinstance(stmt, ast.VacuumStmt) or stmt.is_vacuumcmd:
        raise ProposalContractError("kind=analyze 时 sql 必须是 ANALYZE 语句（不能是 VACUUM）")
    rels = tuple(stmt.rels or ())
    if not rels:
        raise ProposalContractError("ANALYZE 必须指定表名（不允许不带表名分析全库）")
    if len(rels) != 1:
        raise ProposalContractError("ANALYZE 只能针对一张表")
    relation = rels[0].relation
    table = TableRef(relation.schemaname or default_schema, relation.relname)
    _check_allowed(table, allowed, kind="analyze")
    _check_target(table, target)
    return ProposalSqlReview(
        kind="analyze", sql=sql, target=table, referenced_tables=(table,)
    )


def _review_rewrite_sql(
    stmt, *, sql: str, target: TableRef | None, allowed: set[TableRef],
    default_schema: str,
) -> ProposalSqlReview:
    if not isinstance(stmt, ast.SelectStmt):
        raise ProposalContractError("kind=rewrite_sql 时 sql 必须是 SELECT 语句")
    walker = _RewriteWalker()
    walker(stmt)
    if walker.dml_nodes:
        names = "/".join(sorted(walker.dml_nodes))
        raise ProposalContractError(
            f"rewrite_sql 不允许包含数据修改语句：{names}"
        )
    if walker.has_locking:
        raise ProposalContractError(
            "rewrite_sql 不允许使用 FOR UPDATE / FOR SHARE 等行锁子句"
        )
    if walker.has_into:
        raise ProposalContractError("rewrite_sql 不允许使用 SELECT INTO")
    referenced = extract_table_refs(sql, default_schema=default_schema)
    out_of_scope = [table for table in referenced if table not in allowed]
    if out_of_scope:
        names = "、".join(_format(table) for table in out_of_scope)
        raise ProposalContractError(
            f"rewrite_sql 只能引用原查询涉及的表，越界：{names}"
        )
    if target is not None and target not in referenced:
        raise ProposalContractError(
            f"target（{_format(target)}）必须是改写后 SQL 引用的表之一"
        )
    return ProposalSqlReview(
        kind="rewrite_sql", sql=sql, target=target, referenced_tables=referenced
    )


def review_proposal_sql(
    sql: str,
    *,
    kind: str,
    original_tables: Iterable[TableRefInput],
    target: TableRefInput | None = None,
    default_schema: str = "public",
) -> ProposalSqlReview:
    """审查一条优化方案的 SQL；不通过抛 ProposalContractError。"""
    if kind not in PROPOSAL_KINDS:
        raise ProposalContractError(
            f"未知的 kind：{kind!r}（可选 {', '.join(PROPOSAL_KINDS)}）"
        )
    text = (sql or "").strip()
    if not text:
        raise ProposalContractError("sql 不能为空")
    try:
        stmts = parse_sql(text)
    except PglastError as exc:
        raise ProposalContractError(f"sql 语法错误：{exc}") from exc
    if len(stmts) != 1:
        raise ProposalContractError(
            f"sql 必须且只能包含一条语句（解析到 {len(stmts)} 条）"
        )

    allowed = {
        _table_ref(item, default_schema) for item in original_tables
    }
    target_ref = _table_ref(target, default_schema) if target is not None else None
    stmt = stmts[0].stmt
    common = dict(
        sql=text,
        target=target_ref,
        allowed=allowed,
        default_schema=default_schema,
    )
    if kind == "add_index":
        return _review_add_index(stmt, **common)
    if kind == "analyze":
        return _review_analyze(stmt, **common)
    return _review_rewrite_sql(stmt, **common)


@dataclass(frozen=True, slots=True)
class ProposalDecision:
    contract_version: int
    kind: str
    sql: str
    target: TableRef | None
    rationale: str
    evidence_refs: tuple[int, ...]
    expected_effect: str | None
    risk: str | None
    referenced_tables: tuple[TableRef, ...]


class ProposalTargetModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_name: str | None = Field(default=None, alias="schema")
    table: str

    @field_validator("schema_name", "table")
    @classmethod
    def _check_non_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("不能为空")
        return value


class ProposalPayloadModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_version: StrictInt
    kind: Literal["add_index", "rewrite_sql", "analyze"]
    sql: str
    target: ProposalTargetModel | None = None
    rationale: str
    evidence_refs: list[StrictInt]
    expected_effect: str | None = None
    risk: str | None = None

    @field_validator("sql", "rationale")
    @classmethod
    def _check_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("不能为空")
        return value

    @field_validator("expected_effect", "risk")
    @classmethod
    def _normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        msg = err.get("msg", "格式不正确")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "；".join(parts)


def parse_proposal(
    content: str,
    *,
    allowed_evidence_ids: set[int] | frozenset[int],
    original_tables: Iterable[TableRefInput],
    default_schema: str = "public",
) -> ProposalDecision:
    """解析并校验模型阶段 3 输出的一条优化方案；不合法抛 ProposalContractError。"""
    try:
        data = json.loads(content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ProposalContractError(f"方案不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ProposalContractError("方案必须是一个 JSON 对象")

    try:
        parsed = ProposalPayloadModel.model_validate(data)
    except ValidationError as exc:
        raise ProposalContractError(_format_validation_error(exc)) from exc

    if parsed.contract_version != 1:
        raise ProposalContractError(
            f"contract_version 必须为 1，收到 {parsed.contract_version}"
        )
    if not parsed.evidence_refs:
        raise ProposalContractError("evidence_refs 不能为空")
    allowed = set(allowed_evidence_ids)
    missing = sorted({ref for ref in parsed.evidence_refs if ref not in allowed})
    if missing:
        raise ProposalContractError(
            "evidence_refs 引用了不存在或不属于本任务的证据 id："
            + ", ".join(str(item) for item in missing)
        )

    target_input = None
    if parsed.target is not None:
        target_input = (parsed.target.schema_name, parsed.target.table)
    review = review_proposal_sql(
        parsed.sql,
        kind=parsed.kind,
        original_tables=original_tables,
        target=target_input,
        default_schema=default_schema,
    )
    return ProposalDecision(
        contract_version=parsed.contract_version,
        kind=review.kind,
        sql=review.sql,
        target=review.target,
        rationale=parsed.rationale,
        evidence_refs=tuple(parsed.evidence_refs),
        expected_effect=parsed.expected_effect,
        risk=parsed.risk,
        referenced_tables=review.referenced_tables,
    )


def review_readonly_select(sql: str, *, default_schema: str = "public") -> str:
    """审查沙箱只读查询：单条 SELECT，禁 DML/DDL/行锁/SELECT INTO。"""
    text = (sql or "").strip()
    if not text:
        raise ProposalContractError("sql 不能为空")
    try:
        referenced = extract_table_refs(text, default_schema=default_schema)
    except SchemaParseError:
        # 语法错误交给 review_proposal_sql 报更明确的「语法错误」
        referenced = ()
    review = review_proposal_sql(
        text,
        kind="rewrite_sql",
        original_tables=referenced,
        default_schema=default_schema,
    )
    return review.sql
