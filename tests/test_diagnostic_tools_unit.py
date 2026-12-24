"""诊断工具注册与 schema 结构测试（不连数据库）。"""

from app.tools.diagnostic import (
    DIAGNOSTIC_TOOLS,
    diagnostic_tool_schemas,
    get_diagnostic_tool,
)


def test_six_diagnostic_tools_registered():
    names = [spec.name for spec in DIAGNOSTIC_TOOLS]
    assert names == [
        "collect_stats",
        "explain_query",
        "list_indexes",
        "table_stats",
        "column_stats",
        "check_filter_expression",
    ]


def test_schemas_are_openai_function_format():
    schemas = diagnostic_tool_schemas()
    assert len(schemas) == 6
    for spec, schema in zip(DIAGNOSTIC_TOOLS, schemas):
        assert schema["type"] == "function"
        function = schema["function"]
        assert function["name"] == spec.name
        assert function["description"]
        assert function["parameters"]["type"] == "object"
        assert "properties" in function["parameters"]


def test_table_tools_require_table_argument():
    for name in ("list_indexes", "table_stats", "column_stats"):
        spec = get_diagnostic_tool(name)
        assert spec is not None
        assert spec.parameters["required"] == ["table"]
        assert "table" in spec.parameters["properties"]


def test_no_argument_tools_declare_empty_properties():
    for name in ("collect_stats", "explain_query", "check_filter_expression"):
        spec = get_diagnostic_tool(name)
        assert spec is not None
        assert spec.parameters["required"] == []


def test_unknown_tool_returns_none():
    assert get_diagnostic_tool("drop_database") is None
