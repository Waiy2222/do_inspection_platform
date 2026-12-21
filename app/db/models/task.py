"""task 表：一张慢查询卡片的一次完整优化流程（工单）。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Task(Base):
    """一行 = 某张 card 在某个 schema_version 下的第 retry_no 次优化任务。"""

    __tablename__ = "task"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'diagnosing', 'optimizing', 'completed', "
            "'unsolvable', 'needs_human', 'failed', 'cancelled', 'invalidated')",
            name="ck_task_status",
        ),
        CheckConstraint("retry_no >= 0", name="ck_task_retry_no"),
        CheckConstraint("exec_attempts >= 0", name="ck_task_exec_attempts"),
        ForeignKeyConstraint(["card_id"], ["inspection.card.id"], name="fk_task_card"),
        UniqueConstraint(
            "card_id",
            "schema_version",
            "retry_no",
            name="uq_task_card_schema_retry",
        ),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    card_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    # 同一 (card_id, schema_version) 下第几次创建：0 首次，1+ 自动重试 / 手动重跑
    retry_no: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    # 创建时冻结的全局配置（design 6.7）
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 由应用层在每次 UPDATE 时显式写 now()（now() 不会随 UPDATE 自动刷新）
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    exec_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    error_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
