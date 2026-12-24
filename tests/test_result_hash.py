"""结果集规范化哈希（纯逻辑单元测试）。"""

import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import pytest

from app.domain.result_hash import (
    DEFAULT_MAX_HASH_ROWS,
    ResultSetTooLargeError,
    result_set_hash,
)


def test_same_rows_any_order_hash_equal():
    rows = [[1, "b"], [2, "a"], [3, None]]
    assert result_set_hash(rows) == result_set_hash(list(reversed(rows)))
    assert result_set_hash(rows) == result_set_hash([tuple(row) for row in rows])


def test_multiset_semantics_duplicates_matter():
    assert result_set_hash([[1], [1]]) != result_set_hash([[1]])


def test_empty_result_is_stable_and_distinct_from_nonempty():
    assert result_set_hash([]) == result_set_hash(iter([]))
    assert result_set_hash([]) != result_set_hash([[None]])


def test_null_empty_string_zero_and_false_are_distinct():
    hashes = {
        result_set_hash([[value]])
        for value in (None, "", 0, False, Decimal("0"), 0.0)
    }
    assert len(hashes) == 6


def test_type_tags_keep_same_text_apart():
    assert result_set_hash([[1]]) != result_set_hash([["1"]])
    assert result_set_hash([[1]]) != result_set_hash([[True]])
    assert result_set_hash([[b"31"]]) != result_set_hash([["31"]])


def test_decimal_normalizes_scale_and_exponent():
    assert result_set_hash([[Decimal("1.20")]]) == result_set_hash([[Decimal("1.2")]])
    assert result_set_hash([[Decimal("100")]]) == result_set_hash([[Decimal("1E+2")]])
    assert result_set_hash([[Decimal("-0.00")]]) == result_set_hash([[Decimal("0")]])
    assert result_set_hash([[Decimal("0.10")]]) == result_set_hash([[Decimal("0.1")]])


def test_float_normalizes_signed_zero_and_handles_specials():
    assert result_set_hash([[0.0]]) == result_set_hash([[-0.0]])
    assert result_set_hash([[float("nan")]]) == result_set_hash([[float("nan")]])
    assert result_set_hash([[float("inf")]]) == result_set_hash([[float("inf")]])
    assert result_set_hash([[float("-inf")]]) != result_set_hash([[float("inf")]])
    assert result_set_hash([[1.5]]) != result_set_hash([[Decimal("1.5")]])


def test_timestamps_compare_as_utc_instants():
    utc = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    shanghai = utc.astimezone(timezone(timedelta(hours=8)))
    naive = datetime(2026, 1, 2, 3, 4, 5)
    assert result_set_hash([[utc]]) == result_set_hash([[shanghai]])
    assert result_set_hash([[utc]]) == result_set_hash([[naive]])
    assert result_set_hash([[utc]]) != result_set_hash(
        [[datetime(2026, 1, 2, 3, 4, 6, tzinfo=timezone.utc)]]
    )


def test_date_time_interval_uuid_and_bytes():
    assert result_set_hash([[date(2026, 1, 2)]]) == result_set_hash([[date(2026, 1, 2)]])
    assert result_set_hash([[date(2026, 1, 2)]]) != result_set_hash([["2026-01-02"]])
    assert result_set_hash([[time(3, 4, 5)]]) == result_set_hash([[time(3, 4, 5)]])
    assert result_set_hash([[timedelta(days=1)]]) == result_set_hash([[timedelta(days=1)]])
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert result_set_hash([[uid]]) == result_set_hash([[uid]])
    assert result_set_hash([[b"\x01\xff"]]) == result_set_hash([[bytearray(b"\x01\xff")]])
    assert result_set_hash([[b"\x01\xff"]]) == result_set_hash([[memoryview(b"\x01\xff")]])


def test_json_objects_ignore_key_order_but_not_array_order():
    assert result_set_hash([[{"b": 1, "a": 2}]]) == result_set_hash([[{"a": 2, "b": 1}]])
    assert result_set_hash([[1, [2, 3]]]) != result_set_hash([[1, [3, 2]]])


def test_column_positions_matter():
    assert result_set_hash([[1, 2]]) != result_set_hash([[2, 1]])


def test_max_rows_is_inclusive_and_enforced():
    assert DEFAULT_MAX_HASH_ROWS == 100_000
    assert result_set_hash([[1], [2]], max_rows=2)
    assert result_set_hash([], max_rows=0)
    with pytest.raises(ResultSetTooLargeError):
        result_set_hash([[1], [2], [3]], max_rows=2)
    with pytest.raises(ResultSetTooLargeError):
        result_set_hash([[1]], max_rows=0)


def test_negative_max_rows_rejected():
    with pytest.raises(ValueError):
        result_set_hash([], max_rows=-1)
