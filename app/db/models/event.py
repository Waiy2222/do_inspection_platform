"""event 表：只追加的业务事件流水账（design 13.5）。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Event(Base):
    """一行 = 一件发生过的事；只 INSERT，不 UPDATE / DELETE。"""

    __tablename__ = "event"
    __table_args__ = (
        CheckConstraint("seq IS NULL OR seq >= 1", name="ck_event_seq"),
        CheckConstraint(
            "(session_id IS NULL) = (seq IS NULL)",
            name="ck_event_session_seq_pair",
        ),
        ForeignKeyConstraint(["run_id"], ["inspection.run.id"], name="fk_event_run"),
        ForeignKeyConstraint(["card_id"], ["inspection.card.id"], name="fk_event_card"),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_event_task"),
        ForeignKeyConstraint(
            ["session_id"], ["inspection.session.id"], name="fk_event_session"
        ),
        UniqueConstraint("session_id", "seq", name="uq_event_session_seq"),
        Index("ix_event_run_id", "run_id"),
        Index("ix_event_card_id", "card_id"),
        Index("ix_event_task_id", "task_id"),
        Index("ix_event_session_id", "session_id"),
        Index("ix_event_event_type", "event_type"),
        Index("ix_event_occurred_at", "occurred_at"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    card_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 会话事件用：属于哪次 session、该 session 内第几步（从 1 连续递增）
    session_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
