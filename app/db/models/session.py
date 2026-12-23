"""session 表：一次 Agent 会话（task 内的一轮 tool-use 循环）的持久化档案。"""

from datetime import datetime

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
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Session(Base):
    """一行 = 某个 task 在某种 kind 下的第 session_no 次 Agent 会话。

    会话过程（消息、工具调用）不在这里存，全部进 event 表；本表只记身份、状态与失败原因。
    """

    __tablename__ = "session"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('diagnosis', 'optimize')",
            name="ck_session_kind",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'cancelled')",
            name="ck_session_status",
        ),
        CheckConstraint("session_no >= 1", name="ck_session_session_no"),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_session_task"),
        UniqueConstraint(
            "task_id",
            "kind",
            "session_no",
            name="uq_session_task_kind_no",
        ),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    # 同一 (task_id, kind) 下第几次会话：1 首次，2+ 重试
    session_no: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'running'")
    )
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
    error_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
