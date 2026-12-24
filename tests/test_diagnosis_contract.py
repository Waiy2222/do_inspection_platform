"""诊断输出契约校验纯逻辑测试。"""

import json

import pytest

from app.domain.diagnosis_contract import DiagnosisContractError, parse_diagnosis_response

ALLOWED = {11, 12, 15}


def _payload(**overrides):
    diagnosis = {
        "contract_version": 1,
        "category": "missing_index",
        "summary": "orders 按 user_id 过滤走 Seq Scan，无可用索引",
        "evidence_refs": [11, 12],
        "next_action": "optimize",
        "confidence": 0.8,
    }
    plan = [
        {
            "hypothesis": "建组合索引可把扫描行数降下来",
            "action_kind": "add_index",
            "target_table": "orders",
            "evidence_refs": [11],
            "expected_effect": "P50 降幅 >= 30%",
        }
    ]
    diagnosis.update(overrides.pop("diagnosis", {}))
    data = {"diagnosis": diagnosis, "plan": overrides.pop("plan", plan)}
    return json.dumps(data, ensure_ascii=False)


def test_valid_optimize_response_parsed():
    decision = parse_diagnosis_response(_payload(), allowed_evidence_ids=ALLOWED)
    assert decision.category == "missing_index"
    assert decision.next_action == "optimize"
    assert decision.evidence_refs == (11, 12)
    assert decision.confidence == 0.8
    assert len(decision.plan) == 1
    assert decision.plan[0].action_kind == "add_index"
    assert decision.plan[0].target_table == "orders"
    assert decision.diagnosis_dict()["evidence_refs"] == [11, 12]


def test_secondary_categories_optional_and_parsed():
    decision = parse_diagnosis_response(
        _payload(
            diagnosis={
                "category": "query_rewrite",
                "secondary_categories": ["missing_index", "data_skew"],
            }
        ),
        allowed_evidence_ids=ALLOWED,
    )
    assert decision.category == "query_rewrite"
    assert decision.secondary_categories == ("missing_index", "data_skew")
    assert decision.diagnosis_dict()["secondary_categories"] == [
        "missing_index",
        "data_skew",
    ]


def test_secondary_categories_cannot_contain_primary_or_duplicates():
    with pytest.raises(DiagnosisContractError, match="secondary_categories"):
        parse_diagnosis_response(
            _payload(diagnosis={"secondary_categories": ["missing_index"]}),
            allowed_evidence_ids=ALLOWED,
        )
    with pytest.raises(DiagnosisContractError, match="secondary_categories"):
        parse_diagnosis_response(
            _payload(
                diagnosis={
                    "category": "query_rewrite",
                    "secondary_categories": ["data_skew", "data_skew"],
                }
            ),
            allowed_evidence_ids=ALLOWED,
        )


def test_secondary_categories_omitted_when_empty():
    decision = parse_diagnosis_response(_payload(), allowed_evidence_ids=ALLOWED)
    assert decision.secondary_categories == ()
    assert "secondary_categories" not in decision.diagnosis_dict()


def test_confidence_optional():
    data = json.loads(_payload())
    del data["diagnosis"]["confidence"]
    decision = parse_diagnosis_response(json.dumps(data), allowed_evidence_ids=ALLOWED)
    assert decision.confidence is None
    assert "confidence" not in decision.diagnosis_dict()


def test_non_json_content_rejected():
    with pytest.raises(DiagnosisContractError, match="合法 JSON"):
        parse_diagnosis_response("好的，我来分析一下", allowed_evidence_ids=ALLOWED)


def test_unknown_category_rejected():
    with pytest.raises(DiagnosisContractError, match="category"):
        parse_diagnosis_response(
            _payload(diagnosis={"category": "index_missing"}),
            allowed_evidence_ids=ALLOWED,
        )


def test_empty_evidence_refs_rejected():
    with pytest.raises(DiagnosisContractError, match="evidence_refs"):
        parse_diagnosis_response(
            _payload(diagnosis={"evidence_refs": []}), allowed_evidence_ids=ALLOWED
        )


def test_unknown_evidence_ref_rejected():
    with pytest.raises(DiagnosisContractError, match="不存在或不属于本任务"):
        parse_diagnosis_response(
            _payload(diagnosis={"evidence_refs": [11, 999]}),
            allowed_evidence_ids=ALLOWED,
        )


def test_plan_evidence_ref_checked_against_allowed():
    plan = [
        {
            "hypothesis": "h",
            "action_kind": "rewrite_sql",
            "evidence_refs": [888],
            "expected_effect": "e",
        }
    ]
    with pytest.raises(DiagnosisContractError, match="888"):
        parse_diagnosis_response(_payload(plan=plan), allowed_evidence_ids=ALLOWED)


def test_no_fix_requires_give_up():
    with pytest.raises(DiagnosisContractError, match="no_fix"):
        parse_diagnosis_response(
            _payload(
                diagnosis={"category": "no_fix", "next_action": "need_human"},
                plan=[],
            ),
            allowed_evidence_ids=ALLOWED,
        )


def test_uncertain_cannot_optimize():
    with pytest.raises(DiagnosisContractError, match="uncertain"):
        parse_diagnosis_response(
            _payload(diagnosis={"category": "uncertain", "next_action": "optimize"}),
            allowed_evidence_ids=ALLOWED,
        )


def test_give_up_allows_empty_plan():
    decision = parse_diagnosis_response(
        _payload(
            diagnosis={"category": "no_fix", "next_action": "give_up"},
            plan=[],
        ),
        allowed_evidence_ids=ALLOWED,
    )
    assert decision.next_action == "give_up"
    assert decision.plan == ()


def test_optimize_requires_non_empty_plan():
    with pytest.raises(DiagnosisContractError, match="plan"):
        parse_diagnosis_response(
            _payload(plan=[]), allowed_evidence_ids=ALLOWED
        )


def test_add_index_requires_target_table():
    plan = [
        {
            "hypothesis": "h",
            "action_kind": "add_index",
            "evidence_refs": [11],
            "expected_effect": "e",
        }
    ]
    with pytest.raises(DiagnosisContractError, match="target_table"):
        parse_diagnosis_response(_payload(plan=plan), allowed_evidence_ids=ALLOWED)


def test_summary_too_long_or_empty_rejected():
    with pytest.raises(DiagnosisContractError, match="summary"):
        parse_diagnosis_response(
            _payload(diagnosis={"summary": "x" * 201}), allowed_evidence_ids=ALLOWED
        )
    with pytest.raises(DiagnosisContractError, match="summary"):
        parse_diagnosis_response(
            _payload(diagnosis={"summary": "   "}), allowed_evidence_ids=ALLOWED
        )


def test_confidence_out_of_range_rejected():
    with pytest.raises(DiagnosisContractError, match="confidence"):
        parse_diagnosis_response(
            _payload(diagnosis={"confidence": 1.5}), allowed_evidence_ids=ALLOWED
        )


def test_extra_field_rejected():
    with pytest.raises(DiagnosisContractError):
        parse_diagnosis_response(
            _payload(diagnosis={"extra_field": 1}), allowed_evidence_ids=ALLOWED
        )
