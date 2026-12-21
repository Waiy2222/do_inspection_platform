"""从计划树找单一扫描节点的辅助函数测试（纯逻辑）。"""

from app.domain.screening import single_scan_relation


def test_single_scan_returns_schema_and_relation():
    plan = {
        "Node Type": "Limit",
        "Plans": [
            {
                "Node Type": "Seq Scan",
                "Schema": "public",
                "Relation Name": "orders",
            }
        ],
    }

    assert single_scan_relation(plan) == ("public", "orders")


def test_missing_schema_defaults_to_public():
    plan = {"Node Type": "Seq Scan", "Relation Name": "orders"}

    assert single_scan_relation(plan) == ("public", "orders")


def test_multiple_scans_return_none():
    plan = {
        "Node Type": "Hash Join",
        "Plans": [
            {"Node Type": "Seq Scan", "Schema": "public", "Relation Name": "users"},
            {"Node Type": "Seq Scan", "Schema": "public", "Relation Name": "orders"},
        ],
    }

    assert single_scan_relation(plan) is None


def test_plan_without_scan_returns_none():
    assert single_scan_relation({"Node Type": "Result"}) is None
