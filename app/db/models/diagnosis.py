"""diagnosis 表：一次诊断会话产出的、通过契约校验的最终诊断结论（design 10.1）。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKeyConstraint,
    Identity,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Diagnosis(Base):
    """一行 = 某个 task 的一次诊断会话的最终结论；过程在 event，原文证据在 evidence。"""

    __tablename__ = "diagnosis"
    __table_args__ = (
        CheckConstraint(
            "category IN ('missing_index', 'stale_stats', 'query_rewrite', "
            "'param_sensitive', 'data_skew', 'no_fix', 'uncertain')",
            name="ck_diagnosis_category",
        ),
        CheckConstraint(
            "next_action IN ('optimize', 'give_up', 'need_human')",
            name="ck_diagnosis_next_action",
        ),
        CheckConstraint(
            "summary <> '' AND char_length(summary) <= 200",
            name="ck_diagnosis_summary_len",
        ),
        CheckConstraint(
            "jsonb_typeof(evidence_refs) = 'array' "
            "AND jsonb_array_length(evidence_refs) >= 1",
            name="ck_diagnosis_evidence_refs",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_diagnosis_confidence",
        ),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_diagnosis_task"),
        ForeignKeyConstraint(
            ["session_id"], ["inspection.session.id"], name="fk_diagnosis_session"
        ),
        UniqueConstraint("session_id", name="uq_diagnosis_session_id"),
        Index("ix_diagnosis_task_id", "task_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    contract_version: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    category: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    # 引用的 evidence.id 数组，如 [12, 15]
    evidence_refs: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    next_action: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float | None] = mapped_column(Double, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
