"""CSV 慢查询日志行解析纯逻辑测试（不读文件、不连库）。"""

from app.domain.query_log import parse_log_row, parse_parameters

_QID = "-7822650746234620615"


def _row(**overrides) -> list[str]:
    cols = [""] * 26
    cols[0] = "2026-12-19 15:23:31.355 CST"
    cols[1] = "inspector_ro"
    cols[2] = "sample_target"
    cols[13] = (
        "duration: 132.677 ms  statement: "
        "SELECT id FROM orders WHERE user_id = 54321 LIMIT 1;"
    )
    cols[22] = "psql"
    cols[23] = "client backend"
    cols[25] = _QID
    for index, value in overrides.items():
        cols[int(index.lstrip("c"))] = value
    return cols


def test_parses_simple_protocol_statement_row():
    entry = parse_log_row(_row())

    assert entry is not None
    assert entry.database_name == "sample_target"
    assert entry.user_name == "inspector_ro"
    assert entry.query_id == -7822650746234620615
    assert entry.phase == "statement"
    assert entry.query == "SELECT id FROM orders WHERE user_id = 54321 LIMIT 1;"
    assert entry.duration_ms == 132.677
    assert entry.parameters == ()


def test_parses_extended_execute_row_with_parameters():
    row = _row(
        c13="duration: 32.452 ms  execute __asyncpg_stmt_1__: "
        "SELECT id FROM orders WHERE user_id = $1 LIMIT 1",
        c14="Parameters: $1 = '54321'",
        c25="-1523023907130804154",
    )

    entry = parse_log_row(row)

    assert entry is not None
    assert entry.phase == "execute"
    assert entry.query == "SELECT id FROM orders WHERE user_id = $1 LIMIT 1"
    assert entry.parameters == (("$1", "'54321'"),)
    assert entry.query_id == -1523023907130804154


def test_parses_parse_and_bind_phases():
    for phase in ("parse", "bind"):
        row = _row(c13=f"duration: 3.000 ms  {phase} __asyncpg_stmt_1__: SELECT $1")
        entry = parse_log_row(row)

        assert entry is not None
        assert entry.phase == phase


def test_execute_with_unnamed_statement():
    row = _row(c13="duration: 5.000 ms  execute <unnamed>: SELECT $1")

    entry = parse_log_row(row)

    assert entry is not None
    assert entry.phase == "execute"
    assert entry.query == "SELECT $1"


def test_multiple_parameters_with_comma_quote_and_null():
    assert parse_parameters(
        "Parameters: $1 = 'a,b', $2 = 'it''s', $3 = NULL"
    ) == (
        ("$1", "'a,b'"),
        ("$2", "'it''s'"),
        ("$3", "NULL"),
    )


def test_non_duration_row_returns_none():
    row = _row(c13="database system is ready to accept connections")

    assert parse_log_row(row) is None


def test_short_row_returns_none():
    assert parse_log_row(["only", "two"]) is None


def test_empty_query_id_becomes_none_and_zero_stays_zero():
    assert parse_log_row(_row(c25="")).query_id is None
    assert parse_log_row(_row(c25="0")).query_id == 0


def test_multiline_statement_is_preserved():
    row = _row(c13="duration: 1.0 ms  statement: SELECT 1\nFROM orders")

    entry = parse_log_row(row)

    assert entry is not None
    assert entry.query == "SELECT 1\nFROM orders"
