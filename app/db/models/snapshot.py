"""snapshot 表：每轮巡检中每张卡的一行统计快照。"""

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
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Snapshot(Base):
    """一行 = 某次 run 对某张 card 的一次观测（统计、参数、初筛结果）。"""

    __tablename__ = "snapshot"
    __table_args__ = (
        CheckConstraint(
            "params_source IN ('activity_sample', 'synthesized', 'user_provided', "
            "'not_required', 'none')",
            name="ck_snapshot_params_source",
        ),
        CheckConstraint(
            "screen_verdict IN ('already_optimal', 'no_room', 'has_room', "
            "'cannot_screen', 'not_applicable')",
            name="ck_snapshot_screen_verdict",
        ),
        ForeignKeyConstraint(
            ["run_id"], ["inspection.run.id"], name="fk_snapshot_run"
        ),
        ForeignKeyConstraint(
            ["card_id"], ["inspection.card.id"], name="fk_snapshot_card"
        ),
        UniqueConstraint("run_id", "card_id", name="uq_snapshot_run_card"),
        Index("ix_snapshot_card_id", "card_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    card_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    calls: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mean_ms: Mapped[float] = mapped_column(Double, nullable=False)
    total_ms: Mapped[float] = mapped_column(Double, nullable=False)
    rows: Mapped[int] = mapped_column(BigInteger, nullable=False)
    shared_blks_read: Mapped[int] = mapped_column(BigInteger, nullable=False)
    temp_blks_written: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stddev_ms: Mapped[float] = mapped_column(Double, nullable=False)
    min_ms: Mapped[float] = mapped_column(Double, nullable=False)
    max_ms: Mapped[float] = mapped_column(Double, nullable=False)
    params: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    params_source: Mapped[str] = mapped_column(Text, nullable=False)
    screen_verdict: Mapped[str | None] = mapped_column(Text, nullable=True)
    screen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    screen_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
