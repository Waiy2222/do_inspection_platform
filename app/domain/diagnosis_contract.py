"""诊断阶段输出契约校验（design 10.1 + 行动计划）。"""

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

CATEGORIES = (
    "missing_index",
    "stale_stats",
    "query_rewrite",
    "param_sensitive",
    "data_skew",
    "no_fix",
    "uncertain",
)
NEXT_ACTIONS = ("optimize", "give_up", "need_human")
ACTION_KINDS = ("add_index", "rewrite_sql", "analyze")
MAX_SUMMARY_LENGTH = 200


class DiagnosisContractError(ValueError):
    """模型最终输出不符合诊断契约（可作为回喂信息发还给模型）。"""


class DiagnosisPayloadModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract_version: StrictInt
    category: Literal[
        "missing_index",
        "stale_stats",
        "query_rewrite",
        "param_sensitive",
        "data_skew",
        "no_fix",
        "uncertain",
    ]
    # 次要原因（可选）：category 是最主要的优化切入点，不代表其他原因不存在
    secondary_categories: list[
        Literal[
            "missing_index",
            "stale_stats",
            "query_rewrite",
            "param_sensitive",
            "data_skew",
            "no_fix",
            "uncertain",
        ]
    ] = []
    summary: str
    evidence_refs: list[StrictInt]
    next_action: Literal["optimize", "give_up", "need_human"]
    confidence: float | None = None

    @field_validator("summary")
    @classmethod
    def _check_summary(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("summary 不能为空")
        if len(value) > MAX_SUMMARY_LENGTH:
            raise ValueError(f"summary 不能超过 {MAX_SUMMARY_LENGTH} 字")
        return value

    @model_validator(mode="after")
    def _check_secondary_categories(self) -> "DiagnosisPayloadModel":
        if self.category in self.secondary_categories:
            raise ValueError("secondary_categories 不能包含主分类 category")
        if len(set(self.secondary_categories)) != len(self.secondary_categories):
            raise ValueError("secondary_categories 不能有重复项")
        return self

    @field_validator("confidence")
    @classmethod
    def _check_confidence(cls, value: float | None) -> float | None:
        if value is not None and not (0.0 <= value <= 1.0):
            raise ValueError("confidence 必须在 0 到 1 之间")
        return value


class PlanStepModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hypothesis: str
    action_kind: Literal["add_index", "rewrite_sql", "analyze"]
    target_table: str | None = None
    evidence_refs: list[StrictInt]
    expected_effect: str

    @field_validator("hypothesis", "expected_effect")
    @classmethod
    def _check_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("不能为空")
        return value

    @model_validator(mode="after")
    def _check_action_fields(self) -> "PlanStepModel":
        if self.action_kind in ("add_index", "analyze"):
            if not (self.target_table or "").strip():
                raise ValueError(f"action_kind={self.action_kind} 时必须填写 target_table")
        return self


class DiagnosisResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis: DiagnosisPayloadModel
    plan: list[PlanStepModel] = []

    @model_validator(mode="after")
    def _check_plan_required_when_optimize(self) -> "DiagnosisResponseModel":
        if self.diagnosis.next_action == "optimize" and not self.plan:
            raise ValueError("next_action=optimize 时 plan 至少包含 1 步")
        return self


@dataclass(frozen=True, slots=True)
class PlanStep:
    hypothesis: str
    action_kind: str
    target_table: str | None
    evidence_refs: tuple[int, ...]
    expected_effect: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis": self.hypothesis,
            "action_kind": self.action_kind,
            "target_table": self.target_table,
            "evidence_refs": list(self.evidence_refs),
            "expected_effect": self.expected_effect,
        }


@dataclass(frozen=True, slots=True)
class DiagnosisDecision:
    contract_version: int
    category: str
    summary: str
    evidence_refs: tuple[int, ...]
    next_action: str
    confidence: float | None
    plan: tuple[PlanStep, ...]
    secondary_categories: tuple[str, ...] = ()

    def diagnosis_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "contract_version": self.contract_version,
            "category": self.category,
            "summary": self.summary,
            "evidence_refs": list(self.evidence_refs),
            "next_action": self.next_action,
        }
        if self.secondary_categories:
            payload["secondary_categories"] = list(self.secondary_categories)
        if self.confidence is not None:
            payload["confidence"] = self.confidence
        return payload


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        msg = err.get("msg", "格式不正确")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "；".join(parts)


def parse_diagnosis_response(
    content: str,
    *,
    allowed_evidence_ids: set[int] | frozenset[int],
) -> DiagnosisDecision:
    """解析并校验模型阶段 1 最终回复；不合法抛 DiagnosisContractError。"""
    try:
        data = json.loads(content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise DiagnosisContractError(f"最终输出不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise DiagnosisContractError("最终输出必须是一个 JSON 对象")

    try:
        parsed = DiagnosisResponseModel.model_validate(data)
    except ValidationError as exc:
        raise DiagnosisContractError(_format_validation_error(exc)) from exc

    diagnosis = parsed.diagnosis
    if diagnosis.contract_version != 1:
        raise DiagnosisContractError(
            f"contract_version 必须为 1，收到 {diagnosis.contract_version}"
        )
    if diagnosis.category == "no_fix" and diagnosis.next_action != "give_up":
        raise DiagnosisContractError("category=no_fix 时 next_action 必须是 give_up")
    if diagnosis.category == "uncertain" and diagnosis.next_action == "optimize":
        raise DiagnosisContractError("category=uncertain 时 next_action 不能是 optimize")

    allowed = set(allowed_evidence_ids)
    missing: list[int] = []
    for ref in diagnosis.evidence_refs:
        if ref not in allowed:
            missing.append(ref)
    for index, step in enumerate(parsed.plan):
        for ref in step.evidence_refs:
            if ref not in allowed:
                missing.append(ref)
    if not diagnosis.evidence_refs:
        raise DiagnosisContractError("diagnosis.evidence_refs 不能为空")
    if missing:
        raise DiagnosisContractError(
            "evidence_refs 引用了不存在或不属于本任务的证据 id："
            + ", ".join(str(item) for item in sorted(set(missing)))
        )
    for index, step in enumerate(parsed.plan):
        if not step.evidence_refs:
            raise DiagnosisContractError(
                f"plan[{index}].evidence_refs 不能为空"
            )

    plan = tuple(
        PlanStep(
            hypothesis=step.hypothesis,
            action_kind=step.action_kind,
            target_table=step.target_table.strip() if step.target_table else None,
            evidence_refs=tuple(step.evidence_refs),
            expected_effect=step.expected_effect,
        )
        for step in parsed.plan
    )
    return DiagnosisDecision(
        contract_version=diagnosis.contract_version,
        category=diagnosis.category,
        summary=diagnosis.summary,
        evidence_refs=tuple(diagnosis.evidence_refs),
        next_action=diagnosis.next_action,
        confidence=diagnosis.confidence,
        plan=plan,
        secondary_categories=tuple(diagnosis.secondary_categories),
    )
