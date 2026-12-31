"""沙箱 3 工具注册表与 schema（纯逻辑，不连库）。"""

from app.tools.diagnostic import diagnostic_tool_schemas
from app.tools.sandbox import (
    SANDBOX_TOOLS,
    SANDBOX_TOOLS_BY_NAME,
    get_optimize_tool,
    optimize_tool_schemas,
    sandbox_tool_schemas,
)


def test_three_sandbox_tools_registered():
    assert [spec.name for spec in SANDBOX_TOOLS] == [
        "sandbox_try_change",
        "sandbox_explain_analyze",
        "sandbox_run_sql",
    ]
    assert set(SANDBOX_TOOLS_BY_NAME) == {
        "sandbox_try_change",
        "sandbox_explain_analyze",
        "sandbox_run_sql",
    }


def test_try_change_schema_lists_required_fields():
    schema = SANDBOX_TOOLS_BY_NAME["sandbox_try_change"].openai_schema()["function"]
    params = schema["parameters"]
    assert params["additionalProperties"] is False
    assert set(params["required"]) == {
        "kind",
        "sql",
        "hypothesis",
        "evidence_refs",
    }
    assert params["properties"]["kind"]["enum"] == [
        "add_index",
        "analyze",
        "rewrite_sql",
    ] or set(params["properties"]["kind"]["enum"]) == {
        "add_index",
        "analyze",
        "rewrite_sql",
    }
    assert set(params["properties"]) >= {
        "target",
        "previous_attempt_id",
        "adjustment",
    }


def test_read_tools_schema_shape():
    explain = SANDBOX_TOOLS_BY_NAME["sandbox_explain_analyze"].openai_schema()
    assert (
        explain["function"]["parameters"]["additionalProperties"] is False
    )
    assert explain["function"]["parameters"]["required"] == []

    run_sql = SANDBOX_TOOLS_BY_NAME["sandbox_run_sql"].openai_schema()
    assert run_sql["function"]["parameters"]["required"] == ["sql"]


def test_optimize_tools_combine_diagnostic_and_sandbox():
    names = [t["function"]["name"] for t in optimize_tool_schemas()]
    assert len(names) == len(diagnostic_tool_schemas()) + len(sandbox_tool_schemas())
    assert "sandbox_try_change" in names
    assert "collect_stats" in names
    assert get_optimize_tool("sandbox_run_sql") is not None
    assert get_optimize_tool("nope") is None
