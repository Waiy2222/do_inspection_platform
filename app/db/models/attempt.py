"""attempt 表：沙箱里一轮验证的实验记录与代码判定（design 9.3 / 11）。"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Attempt(Base):
    """一行 = 某 task 第 round_no 轮验证（上一个 proposal），由确定性代码写入。"""

    __tablename__ = "attempt"
    __table_args__ = (
        CheckConstraint("round_no >= 1", name="ck_attempt_round_no"),
        CheckConstraint("warmup >= 0", name="ck_attempt_warmup"),
        CheckConstraint("samples >= 1", name="ck_attempt_samples"),
        CheckConstraint("row_count >= 0", name="ck_attempt_row_count"),
        CheckConstraint("sql_before <> ''", name="ck_attempt_sql_before_nonempty"),
        CheckConstraint("sql_after <> ''", name="ck_attempt_sql_after_nonempty"),
        CheckConstraint(
            "hash_before <> '' AND hash_after <> ''",
            name="ck_attempt_hash_nonempty",
        ),
        CheckConstraint(
            "verdict IN ('pass', 'fail')",
            name="ck_attempt_verdict",
        ),
        CheckConstraint(
            "(verdict = 'pass' AND failure_reason IS NULL) OR "
            "(verdict = 'fail' AND failure_reason IS NOT NULL "
            "AND failure_reason <> '')",
            name="ck_attempt_failure_reason",
        ),
        ForeignKeyConstraint(["task_id"], ["inspection.task.id"], name="fk_attempt_task"),
        ForeignKeyConstraint(
            ["proposal_id"], ["inspection.proposal.id"], name="fk_attempt_proposal"
        ),
        ForeignKeyConstraint(
            ["session_id"], ["inspection.session.id"], name="fk_attempt_session"
        ),
        UniqueConstraint("task_id", "round_no", name="uq_attempt_task_round"),
        Index("ix_attempt_proposal_id", "proposal_id"),
        Index("ix_attempt_session_id", "session_id"),
        {"schema": "inspection"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    proposal_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)
    # 本轮改前/改后实际执行的查询 SQL（add_index/analyze 两者相同；多轮叠加时是累积状态）
    sql_before: Mapped[str] = mapped_column(Text, nullable=False)
    sql_after: Mapped[str] = mapped_column(Text, nullable=False)
    warmup: Mapped[int] = mapped_column(Integer, nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)
    baseline_p50_ms: Mapped[float] = mapped_column(Double, nullable=False)
    baseline_p95_ms: Mapped[float] = mapped_column(Double, nullable=False)
    after_p50_ms: Mapped[float] = mapped_column(Double, nullable=False)
    after_p95_ms: Mapped[float] = mapped_column(Double, nullable=False)
    # 降幅 = (改前 - 改后) / 改前，可为负（变慢）；改前为 0 时为 NULL
    p50_improvement: Mapped[float | None] = mapped_column(Double, nullable=True)
    p95_improvement: Mapped[float | None] = mapped_column(Double, nullable=True)
    hash_before: Mapped[str] = mapped_column(Text, nullable=False)
    hash_after: Mapped[str] = mapped_column(Text, nullable=False)
    hash_match: Mapped[bool] = mapped_column(Boolean, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    # 如 hash_mismatch / too_many_rows / below_threshold / sql_error
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
