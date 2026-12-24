"""过滤表达式事实分析纯逻辑测试（pglast JSON AST）。"""

import pytest

from app.domain.filter_analysis import (
    FilterParseError,
    analysis_to_dict,
    analyze_filter_expression,
)


def test_function_wrapping_column_and_columns():
    result = analyze_filter_expression("date(created_at) = DATE $1")
    assert result.columns == ("created_at",)
    assert result.functions_wrapping_columns == ("date",)
    assert result.leading_wildcard_like is False
    assert result.cast_types == ("date",)


def test_leading_wildcard_like():
    result = analyze_filter_expression("name LIKE '%abc'")
    assert result.columns == ("name",)
    assert result.leading_wildcard_like is True


def test_non_leading_wildcard_like_is_not_flagged():
    result = analyze_filter_expression("name LIKE 'abc%'")
    assert result.leading_wildcard_like is False


def test_ilike_leading_wildcard():
    result = analyze_filter_expression("name ILIKE '%abc%'")
    assert result.leading_wildcard_like is True


def test_type_cast_recorded():
    result = analyze_filter_expression("price::text = '1'")
    assert result.columns == ("price",)
    assert "text" in result.cast_types


def test_multiple_columns_and_functions_deduplicated():
    expr = "date(created_at) = $1 AND lower(name) = $2 AND status = 1"
    result = analyze_filter_expression(expr)
    assert result.columns == ("created_at", "name", "status")
    assert result.functions_wrapping_columns == ("date", "lower")


def test_comparison_without_functions_returns_empty_facts():
    result = analyze_filter_expression("status = 1 AND amount > 100")
    assert result.columns == ("status", "amount")
    assert result.functions_wrapping_columns == ()
    assert result.leading_wildcard_like is False
    assert result.cast_types == ()


def test_parse_error_raises():
    with pytest.raises(FilterParseError):
        analyze_filter_expression("status = = =")


def test_analysis_to_dict_shape():
    payload = analysis_to_dict(analyze_filter_expression("status = 1"))
    assert payload == {
        "columns": ["status"],
        "functions_wrapping_columns": [],
        "leading_wildcard_like": False,
        "cast_types": [],
    }
