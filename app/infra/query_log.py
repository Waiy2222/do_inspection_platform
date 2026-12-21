"""目标库 CSV 慢查询日志的增量读取器（I/O 层）。

发现阶段调用 read_new_log_entries(log_dir, cursor)：返回新解析出的日志条目和新的游标
（文件名 + 字节偏移），只消费「完整的记录」，没写完的半行留到下次。
"""

import csv
import io
from dataclasses import dataclass
from pathlib import Path

from app.domain.query_log import QueryLogEntry, parse_log_row


@dataclass(frozen=True, slots=True)
class LogCursor:
    file_name: str | None = None
    byte_offset: int = 0


def _record_end_offsets(data: bytes) -> list[int]:
    """找出 data 中每条完整 CSV 记录的结束字节偏移（换行在引号内不算）。"""
    ends: list[int] = []
    in_quotes = False
    field_start = True
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if in_quotes:
            if b == 0x22:  # "
                if i + 1 < n and data[i + 1] == 0x22:  # "" 转义
                    i += 2
                    continue
                in_quotes = False
        else:
            if b == 0x22 and field_start:
                in_quotes = True
                field_start = False
            elif b == 0x0A:  # \n
                ends.append(i + 1)
                field_start = True
            elif b == 0x0D:  # \r 忽略
                pass
            elif b == 0x2C:  # ,
                field_start = True
            elif b in (0x20, 0x09):
                pass
            else:
                field_start = False
        i += 1
    return ends


def _parse_records(data: bytes) -> tuple[list[QueryLogEntry], int]:
    entries: list[QueryLogEntry] = []
    consumed = 0
    for end in _record_end_offsets(data):
        raw = data[consumed:end]
        consumed = end
        try:
            text = raw.decode("utf-8")
            row = next(csv.reader(io.StringIO(text)))
        except (UnicodeDecodeError, csv.Error, StopIteration):
            continue
        entry = parse_log_row(row)
        if entry is not None:
            entries.append(entry)
    return entries, consumed


def read_new_log_entries(
    log_dir: str | Path, cursor: LogCursor | None = None
) -> tuple[list[QueryLogEntry], LogCursor]:
    """增量读取 log_dir 下 postgresql-*.csv 的新日志。

    - cursor 为 None：首次运行，从最新文件末尾开始，返回空列表
    - 同一文件：从 byte_offset 继续读到文件尾
    - 日志轮转：cursor 文件读完后续读更新的文件；旧文件被删则从比它新的第一个文件开头读
    """
    directory = Path(log_dir)
    files = sorted(directory.glob("postgresql-*.csv"), key=lambda p: p.name)
    if not files:
        return [], cursor or LogCursor()

    if cursor is None or cursor.file_name is None:
        latest = files[-1]
        return [], LogCursor(latest.name, latest.stat().st_size)

    names = [f.name for f in files]
    if cursor.file_name in names:
        start_index = names.index(cursor.file_name)
    else:
        start_index = next(
            (i for i, name in enumerate(names) if name > cursor.file_name), None
        )
        if start_index is None:
            return [], cursor

    entries: list[QueryLogEntry] = []
    current = cursor
    for index in range(start_index, len(files)):
        path = files[index]
        same_file = path.name == cursor.file_name
        start = cursor.byte_offset if same_file else 0
        data = path.read_bytes()
        if start > len(data):
            start = 0  # 文件被截断/重建
        parsed, consumed = _parse_records(data[start:])
        entries.extend(parsed)
        current = LogCursor(path.name, start + consumed)
    return entries, current
