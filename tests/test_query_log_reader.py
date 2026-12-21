"""CSV 日志增量读取器测试（用临时目录，不连数据库）。"""

import csv
import io

from app.infra.query_log import LogCursor, read_new_log_entries


def _encode_row(message: str, *, detail: str = "", query_id: str = "-123") -> bytes:
    cols = [""] * 26
    cols[0] = "2026-12-19 15:23:31.355 CST"
    cols[1] = "inspector_ro"
    cols[2] = "sample_target"
    cols[13] = message
    cols[14] = detail
    cols[22] = "psql"
    cols[23] = "client backend"
    cols[25] = query_id
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(cols)
    return buf.getvalue().encode("utf-8")


_STATEMENT = "duration: 10.000 ms  statement: SELECT 1"


def test_first_call_starts_at_end_of_latest_file(tmp_path):
    path = tmp_path / "postgresql-2026-12-19_150000.csv"
    path.write_bytes(_encode_row(_STATEMENT))

    entries, cursor = read_new_log_entries(tmp_path)

    assert entries == []
    assert cursor == LogCursor(path.name, path.stat().st_size)


def test_appended_record_is_read_incrementally(tmp_path):
    path = tmp_path / "postgresql-2026-12-19_150000.csv"
    path.write_bytes(_encode_row(_STATEMENT))
    _, cursor = read_new_log_entries(tmp_path)

    path.write_bytes(path.read_bytes() + _encode_row(_STATEMENT, query_id="-999"))
    entries, cursor = read_new_log_entries(tmp_path, cursor)

    assert len(entries) == 1
    assert entries[0].query_id == -999
    assert cursor.byte_offset == path.stat().st_size

    entries2, cursor2 = read_new_log_entries(tmp_path, cursor)
    assert entries2 == []
    assert cursor2 == cursor


def test_partial_record_waits_until_newline_arrives(tmp_path):
    path = tmp_path / "postgresql-2026-12-19_150000.csv"
    path.write_bytes(_encode_row(_STATEMENT))
    _, cursor = read_new_log_entries(tmp_path)
    before = path.stat().st_size

    full = _encode_row(_STATEMENT, query_id="-777")
    path.write_bytes(path.read_bytes() + full[:-5])

    entries, cursor_after = read_new_log_entries(tmp_path, cursor)
    assert entries == []
    assert cursor_after.byte_offset == before

    path.write_bytes(path.read_bytes() + full[-5:])
    entries, cursor_after = read_new_log_entries(tmp_path, cursor_after)
    assert len(entries) == 1
    assert entries[0].query_id == -777


def test_rotation_reads_new_file_after_cursor(tmp_path):
    first = tmp_path / "postgresql-2026-12-19_150000.csv"
    first.write_bytes(_encode_row(_STATEMENT))
    _, cursor = read_new_log_entries(tmp_path)

    second = tmp_path / "postgresql-2026-12-19_160000.csv"
    second.write_bytes(_encode_row(_STATEMENT, query_id="-888"))

    entries, cursor_after = read_new_log_entries(tmp_path, cursor)

    assert [e.query_id for e in entries] == [-888]
    assert cursor_after.file_name == second.name


def test_deleted_cursor_file_falls_back_to_newer_files(tmp_path):
    old = tmp_path / "postgresql-2026-12-19_150000.csv"
    old.write_bytes(_encode_row(_STATEMENT))
    _, cursor = read_new_log_entries(tmp_path)
    old.unlink()

    newer = tmp_path / "postgresql-2026-12-19_160000.csv"
    newer.write_bytes(_encode_row(_STATEMENT, query_id="-555"))

    entries, cursor_after = read_new_log_entries(tmp_path, cursor)

    assert [e.query_id for e in entries] == [-555]
    assert cursor_after.file_name == newer.name


def test_multiline_quoted_record_is_read_as_one_entry(tmp_path):
    path = tmp_path / "postgresql-2026-12-19_150000.csv"
    path.write_bytes(b"")
    _, cursor = read_new_log_entries(tmp_path)
    assert cursor.file_name == path.name

    message = "duration: 1.500 ms  statement: SELECT 1\nFROM orders"
    path.write_bytes(_encode_row(message) + _encode_row(_STATEMENT, query_id="-444"))

    entries, _ = read_new_log_entries(tmp_path, cursor)

    assert len(entries) == 2
    assert entries[0].query == "SELECT 1\nFROM orders"
    assert entries[1].query_id == -444


def test_non_duration_log_rows_are_skipped_but_cursor_advances(tmp_path):
    path = tmp_path / "postgresql-2026-12-19_150000.csv"
    path.write_bytes(b"")
    _, cursor = read_new_log_entries(tmp_path)

    path.write_bytes(_encode_row("database system is ready to accept connections"))

    entries, cursor_after = read_new_log_entries(tmp_path, cursor)

    assert entries == []
    assert cursor_after.byte_offset == path.stat().st_size
