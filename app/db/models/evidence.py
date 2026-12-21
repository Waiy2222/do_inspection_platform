"""evidence 表：每一次工具查证事实的留底（design 第八章 / 5.6 初筛 EXPLAIN）。"""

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
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Evidence(Base):
    """一行 = 一次工具调用（含失败）；原始计划等原文放 payload JSONB。"""

    __tablename__ = "evidence"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'error')", name="ck_evidence_status"),
        ForeignKeyConstraint(["run_id"], ["inspection.run.id"], name="fk_evidence_run"),
        ForeignKeyConstraint(["card_id"], ["inspection.card.id"], name="fk_evidence_card"),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_evidence_task"),
        Index("ix_evidence_card_id", "card_id"),
        Index("ix_evidence_task_id", "task_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    card_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    step_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    tool_version: Mapped[str] = mapped_column(Text, nullable=False)
    called_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    target: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    input: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Double, nullable=True)
    server_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    raw_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
