"""proposal 表：Agent 在优化会话中提出的单个改动方案（design 10.2 / 10.4）。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Proposal(Base):
    """一行 = 一个改动方案（add_index / rewrite_sql / analyze）；是否有效看后续 attempt。"""

    __tablename__ = "proposal"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('add_index', 'rewrite_sql', 'analyze')",
            name="ck_proposal_kind",
        ),
        CheckConstraint("sql <> ''", name="ck_proposal_sql_nonempty"),
        CheckConstraint("rationale <> ''", name="ck_proposal_rationale_nonempty"),
        CheckConstraint(
            "jsonb_typeof(evidence_refs) = 'array' "
            "AND jsonb_array_length(evidence_refs) >= 1",
            name="ck_proposal_evidence_refs",
        ),
        CheckConstraint("jsonb_typeof(raw) = 'object'", name="ck_proposal_raw_object"),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_proposal_task"),
        ForeignKeyConstraint(
            ["session_id"], ["inspection.session.id"], name="fk_proposal_session"
        ),
        Index("ix_proposal_task_id", "task_id"),
        Index("ix_proposal_session_id", "session_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    contract_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    # 完整单条 SQL 原文
    sql: Mapped[str] = mapped_column(Text, nullable=False)
    target_schema: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_table: Mapped[str | None] = mapped_column(Text, nullable=True)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    # 引用的 evidence.id 数组，如 [12, 15]
    evidence_refs: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    expected_effect: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Agent 输出的原始方案 JSON
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
