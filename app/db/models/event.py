"""event 表：只追加的业务事件流水账（design 13.5）。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    Text,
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
        ForeignKeyConstraint(["run_id"], ["inspection.run.id"], name="fk_event_run"),
        ForeignKeyConstraint(["card_id"], ["inspection.card.id"], name="fk_event_card"),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_event_task"),
        Index("ix_event_run_id", "run_id"),
        Index("ix_event_card_id", "card_id"),
        Index("ix_event_task_id", "task_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    card_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
