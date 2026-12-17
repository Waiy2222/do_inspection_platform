"""card 表：一条慢查询的长期身份卡片（库 + queryid）。"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Card(Base):
    """一行 = 某个被巡检库中的一条归一化查询；统计与诊断历史分别放 snapshot / task。"""

    __tablename__ = "card"
    __table_args__ = (
        CheckConstraint(
            "status IN ('excluded', 'pending', 'diagnosing', 'optimizing', "
            "'completed', 'unsolvable', 'needs_human', 'failed', 'cancelled', "
            "'invalidated')",
            name="ck_card_status",
        ),
        CheckConstraint("retry_count >= 0", name="ck_card_retry_count"),
        UniqueConstraint("db_id", "queryid", name="uq_card_db_queryid"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # v1 目标库由 .env 配置，db_id 先存库名（如 sample_target）；target_db 表启用后再迁移为外键
    db_id: Mapped[str] = mapped_column(Text, nullable=False)
    queryid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sql_text: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version_algo: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    latest_snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    latest_task_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
