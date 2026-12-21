"""log_cursor 表：目标库 CSV 日志增量读取的书签（每个库一行）。"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class LogCursorState(Base):
    """一行 = 某个目标库的日志读取进度（文件名 + 已消费字节数）。"""

    __tablename__ = "log_cursor"
    __table_args__ = (
        CheckConstraint("byte_offset >= 0", name="ck_log_cursor_byte_offset"),
        UniqueConstraint("db_id", name="uq_log_cursor_db_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # v1 目标库由 .env 配置，db_id 先存库名（如 sample_target），与 card.db_id 一致
    db_id: Mapped[str] = mapped_column(Text, nullable=False)
    file_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    byte_offset: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
