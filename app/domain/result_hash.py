"""结果集规范化哈希（纯逻辑，design 9.4）。

把查询结果行按列位置规范化成带类型标签的字节串，全部行按字节排序（多重集语义，
不比较行顺序）后拼接，算 SHA-256。改前/改后结果集相同 ⇔ 哈希一致。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import uuid
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

RESULT_HASH_VERSION = 1
DEFAULT_MAX_HASH_ROWS = 100_000


class ResultSetTooLargeError(Exception):
    """结果集行数超过上限，不自动比对（应转待人工）。"""


def _encode(tag: bytes, payload: bytes) -> bytes:
    # 值编码：V<tag>:<payload 字节数>:<payload>，长度前缀保证拼接无歧义
    return b"V" + tag + b":" + str(len(payload)).encode("ascii") + b":" + payload


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")


def canonical_value(value: Any) -> bytes:
    """把一个列值规范化成唯一字节表示（不同类型用不同标签，避免碰撞）。"""
    if value is None:
        return _encode(b"N", b"")
    if isinstance(value, bool):
        return _encode(b"B", b"1" if value else b"0")
    if isinstance(value, int):
        return _encode(b"I", str(value).encode("ascii"))
    if isinstance(value, Decimal):
        if value.is_nan():
            payload = b"NaN"
        elif value.is_infinite():
            payload = b"-Infinity" if value.is_signed() else b"Infinity"
        elif value == 0:
            payload = b"0"
        else:
            # 去掉无意义的尾随零，且不用科学计数法（Decimal('1.20') 与 1.2 等价）
            payload = format(value.normalize(), "f").encode("ascii")
        return _encode(b"D", payload)
    if isinstance(value, float):
        if math.isnan(value):
            payload = b"NaN"
        elif math.isinf(value):
            payload = b"-Infinity" if value < 0 else b"Infinity"
        elif value == 0:
            payload = b"0.0"  # -0.0 与 0.0 等价
        else:
            payload = repr(value).encode("ascii")  # Python repr 即最短往返表示
        return _encode(b"F", payload)
    if isinstance(value, str):
        return _encode(b"S", value.encode("utf-8"))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _encode(b"X", bytes(value).hex().encode("ascii"))
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return _encode(b"T", value.isoformat().encode("ascii"))
    if isinstance(value, date):
        return _encode(b"A", value.isoformat().encode("ascii"))
    if isinstance(value, time):
        return _encode(b"M", value.isoformat().encode("ascii"))
    if isinstance(value, timedelta):
        return _encode(b"U", str(value).encode("ascii"))
    if isinstance(value, uuid.UUID):
        return _encode(b"G", str(value).encode("ascii"))
    if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address,
                          ipaddress.IPv4Network, ipaddress.IPv6Network)):
        return _encode(b"P", str(value).encode("ascii"))
    if isinstance(value, (dict, list, tuple)):
        return _encode(b"J", _canonical_json(value))
    # 未知类型：带类型名兜底，避免和已知类型碰撞
    kind = type(value)
    payload = f"{kind.__module__}.{kind.__qualname__}:{value}".encode("utf-8")
    return _encode(b"O", payload)


def canonical_row(row: Sequence[Any]) -> bytes:
    encoded = b"".join(canonical_value(value) for value in row)
    return b"R" + str(len(row)).encode("ascii") + b":" + encoded


def result_set_hash(
    rows: Iterable[Sequence[Any]],
    *,
    max_rows: int = DEFAULT_MAX_HASH_ROWS,
) -> str:
    """计算结果集 SHA-256；行数超过 max_rows 抛 ResultSetTooLargeError。"""
    if max_rows < 0:
        raise ValueError(f"max_rows 不能为负：{max_rows}")
    encoded_rows: list[bytes] = []
    for row in rows:
        if len(encoded_rows) >= max_rows:
            raise ResultSetTooLargeError(f"结果集行数超过上限 {max_rows}")
        encoded_rows.append(canonical_row(row))
    encoded_rows.sort()
    digest = hashlib.sha256()
    digest.update(f"result_hash:v{RESULT_HASH_VERSION}\n".encode("ascii"))
    for row in encoded_rows:
        digest.update(row)
    return digest.hexdigest()
