"""日志参数匹配与 snapshot 参数解析纯逻辑测试（不读文件、不连库）。"""

import pytest

from app.domain.log_params import (
    MAX_PARAM_SAMPLES,
    SnapshotParams,
    match_log_entries,
    resolve_snapshot_params,
)
from app.domain.query_log import QueryLogEntry

_TARGET_DB = "sample_target"
_PLATFORM_USER = "inspector_ro"
_QID = -1523023907130804154
_TEMPLATE_SQL = "SELECT id FROM orders WHERE user_id = $1 LIMIT 1"


def _entry(**overrides) -> QueryLogEntry:
    values = dict(
        log_time="2026-12-19 15:23:31.355 CST",
        user_name="app_user",
        database_name=_TARGET_DB,
        query_id=_QID,
        phase="execute",
        query=_TEMPLATE_SQL,
        duration_ms=32.452,
        parameters=(("$1", "'54321'"),),
    )
    values.update(overrides)
    return QueryLogEntry(**values)


def _exec(value: str, **overrides) -> QueryLogEntry:
    return _entry(parameters=(("$1", value),), **overrides)


def _match(entries, *, query_ids=(_QID,), max_samples=MAX_PARAM_SAMPLES):
    return match_log_entries(
        entries,
        query_ids=query_ids,
        database_name=_TARGET_DB,
        platform_user=_PLATFORM_USER,
        max_samples=max_samples,
    )


def test_matches_execute_entry_for_candidate_queryid():
    entry = _entry()

    matched = _match([entry])

    assert matched == {_QID: (entry,)}


def test_ignores_entries_from_other_databases():
    other = _entry(database_name="db_inspection")

    assert _match([other]) == {}


def test_excludes_platform_user_own_queries():
    own = _entry(user_name=_PLATFORM_USER)

    assert _match([own]) == {}


def test_ignores_query_ids_not_in_candidate_set():
    stranger = _entry(query_id=-999)

    assert _match([stranger]) == {}


def test_keeps_only_statement_and_execute_phases():
    parse_row = _entry(phase="parse", parameters=())
    bind_row = _entry(phase="bind")
    execute_row = _entry(phase="execute")

    matched = _match([parse_row, bind_row, execute_row])

    assert matched == {_QID: (execute_row,)}


def test_statement_row_is_accepted_as_sample():
    statement = _entry(
        phase="statement",
        query="SELECT id FROM orders WHERE user_id = 54321 LIMIT 1;",
        parameters=(),
    )

    assert _match([statement]) == {_QID: (statement,)}


def test_keeps_distinct_parameter_sets_in_chronological_order():
    older = _exec("'11111'", log_time="2026-12-19 15:23:31.355 CST")
    newer = _exec("'22222'", log_time="2026-12-19 15:24:02.100 CST")

    matched = _match([older, newer])

    assert matched == {_QID: (older, newer)}


def test_same_parameter_values_are_deduplicated_keeping_latest():
    older = _exec("'54321'", duration_ms=40.0, log_time="2026-12-19 15:23:31.355 CST")
    newer = _exec("'54321'", duration_ms=12.5, log_time="2026-12-19 15:24:02.100 CST")

    matched = _match([older, newer])

    assert matched == {_QID: (newer,)}


def test_same_params_are_deduplicated_even_when_not_adjacent():
    a1 = _exec("'1'")
    b = _exec("'2'")
    a2 = _exec("'1'", duration_ms=9.0)

    matched = _match([a1, b, a2])

    assert matched == {_QID: (b, a2)}


def test_default_sample_limit_is_twenty():
    assert MAX_PARAM_SAMPLES == 20


def test_keeps_all_distinct_samples_when_under_limit():
    entries = [_exec(f"'{i}'") for i in range(7)]

    matched = _match(entries)

    assert len(matched[_QID]) == 7
    assert [e.parameters[0][1] for e in matched[_QID]] == [f"'{i}'" for i in range(7)]


def test_over_limit_picks_fastest_slowest_and_most_recent():
    # 3 个名额：最快(10ms)、最慢(50ms)、最近一次(40ms)，按发生顺序排列
    durations = [10.0, 30.0, 50.0, 20.0, 40.0]
    entries = [_exec(f"'{i}'", duration_ms=d) for i, d in enumerate(durations)]

    matched = _match(entries, max_samples=3)
    picked = matched[_QID]

    assert len(picked) == 3
    assert [e.duration_ms for e in picked] == [10.0, 50.0, 40.0]


def test_over_default_limit_is_capped_and_keeps_extremes_and_latest():
    durations = [
        15, 3, 25, 7, 1, 30, 12, 22, 9, 18, 5, 28, 14, 2, 20, 11, 26, 8, 16, 4,
        24, 13, 6, 19, 10,
    ]
    entries = [
        _exec(f"'{i}'", duration_ms=float(d), log_time=f"2026-12-19 15:{i:02d}:00.000 CST")
        for i, d in enumerate(durations)
    ]

    matched = _match(entries)
    picked = matched[_QID]

    assert len(picked) <= MAX_PARAM_SAMPLES == 20
    assert min(e.duration_ms for e in picked) == 1.0
    assert max(e.duration_ms for e in picked) == 30.0
    assert picked[-1] is entries[-1]  # 最近一次执行总是保留，且排在最后


def test_max_samples_must_be_positive():
    with pytest.raises(ValueError):
        _match([_exec("'1'")], max_samples=0)


def test_samples_are_independent_per_queryid():
    first_qid = _exec("'1'")
    second_qid = _exec("'2'", query_id=-999)

    matched = _match([first_qid, second_qid], query_ids=(_QID, -999))

    assert matched == {_QID: (first_qid,), -999: (second_qid,)}


def test_ignores_entries_without_query_id():
    plain_log = _entry(query_id=None, query="checkpoint complete", parameters=())

    assert _match([plain_log]) == {}


def test_query_without_placeholders_is_not_required_even_with_entries():
    entry = _entry(phase="statement", query="SELECT count(*) FROM orders", parameters=())

    result = resolve_snapshot_params("SELECT count(*) FROM orders", [entry])

    assert result == SnapshotParams(params=None, params_source="not_required")


def test_placeholder_query_without_log_entries_is_none():
    result = resolve_snapshot_params(_TEMPLATE_SQL, [])

    assert result == SnapshotParams(params=None, params_source="none")


def test_execute_sample_becomes_log_sample_payload():
    entry = _entry(parameters=(("$1", "'54321'"), ("$2", "NULL")))

    result = resolve_snapshot_params(
        "SELECT id FROM orders WHERE user_id = $1 AND status = $2 LIMIT 1", [entry]
    )

    assert result == SnapshotParams(
        params={
            "samples": [
                {
                    "sql": _TEMPLATE_SQL,
                    "parameters": {"$1": "'54321'", "$2": "NULL"},
                    "phase": "execute",
                    "log_time": "2026-12-19 15:23:31.355 CST",
                    "user_name": "app_user",
                    "duration_ms": 32.452,
                }
            ]
        },
        params_source="log_sample",
    )


def test_multiple_distinct_samples_are_all_kept():
    first = _exec("'11111'")
    second = _exec("'22222'")

    result = resolve_snapshot_params(_TEMPLATE_SQL, [first, second])

    assert result.params_source == "log_sample"
    assert [s["parameters"] for s in result.params["samples"]] == [
        {"$1": "'11111'"},
        {"$1": "'22222'"},
    ]


def test_statement_sample_keeps_raw_sql_with_empty_parameters():
    entry = _entry(
        phase="statement",
        query="SELECT id FROM orders WHERE user_id = 54321 LIMIT 1;",
        parameters=(),
    )

    result = resolve_snapshot_params(_TEMPLATE_SQL, [entry])

    assert result.params_source == "log_sample"
    sample = result.params["samples"][0]
    assert sample["sql"] == "SELECT id FROM orders WHERE user_id = 54321 LIMIT 1;"
    assert sample["parameters"] == {}
    assert sample["phase"] == "statement"


def test_execute_sample_without_parameter_values_is_dropped():
    unusable = _entry(parameters=())
    usable = _exec("'54321'")

    result = resolve_snapshot_params(_TEMPLATE_SQL, [unusable, usable])

    assert result.params_source == "log_sample"
    assert len(result.params["samples"]) == 1
    assert result.params["samples"][0]["parameters"] == {"$1": "'54321'"}


def test_only_unusable_samples_falls_back_to_none():
    result = resolve_snapshot_params(_TEMPLATE_SQL, [_entry(parameters=())])

    assert result == SnapshotParams(params=None, params_source="none")
