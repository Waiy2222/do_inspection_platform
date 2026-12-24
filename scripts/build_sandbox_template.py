"""构建沙箱母版库 sandbox_template（结构 + 数据 + 扩展 + ANALYZE + 权限）。

用法（以 postgres 超级用户身份，从系统 PATH 调 psql / pg_dump）：
    python scripts/build_sandbox_template.py
    python scripts/build_sandbox_template.py --source sample_target

做的事：
1. 删除旧母版（若存在），新建空库 sandbox_template；
2. 用 pg_dump 导出 source、psql 导入 sandbox_template（不导属主和授权）；
3. 把 public 下所有表/序列的属主改成 inspector_sandbox（沙箱里才能建索引、ANALYZE）；
4. 执行 ANALYZE 固化统计；
5. 锁住母版：禁止连接、标记为模板、收回 PUBLIC 权限。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check_ident(value: str, label: str) -> str:
    if not _IDENT_RE.match(value):
        raise ValueError(f"{label} 不是合法标识符：{value!r}")
    return value


def _pg_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PGCLIENTENCODING"] = "UTF8"
    return env


def _run(cmd: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess:
    completed = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=_pg_env(),
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"命令失败（rc={completed.returncode}）：{' '.join(cmd)}\n{detail}")
    return completed


def _psql_base(user: str, host: str | None, port: str | None) -> list[str]:
    cmd = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", user]
    if host:
        cmd += ["-h", host]
    if port:
        cmd += ["-p", port]
    return cmd


def _psql_sql(
    user: str,
    dbname: str,
    sql: str,
    *,
    host: str | None = None,
    port: str | None = None,
) -> subprocess.CompletedProcess:
    return _run(_psql_base(user, host, port) + ["-d", dbname], input_text=sql)


def build_sandbox_template(
    *,
    source: str = "sample_target",
    template: str = "sandbox_template",
    superuser: str = "postgres",
    sandbox_role: str = "inspector_sandbox",
    host: str | None = None,
    port: str | None = None,
) -> dict[str, float]:
    _check_ident(source, "source")
    _check_ident(template, "template")
    _check_ident(sandbox_role, "sandbox_role")
    if source == template:
        raise ValueError("source 和 template 不能是同一个库")

    started = time.perf_counter()
    _psql_sql(
        superuser,
        "postgres",
        f"""
SELECT format('ALTER DATABASE %I IS_TEMPLATE false', '{template}')
WHERE EXISTS (SELECT 1 FROM pg_database WHERE datname = '{template}')\\gexec
DROP DATABASE IF EXISTS {template} WITH (FORCE);
CREATE DATABASE {template};
""",
        host=host,
        port=port,
    )
    create_seconds = time.perf_counter() - started

    dump_started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="sandbox_template_") as tmp:
        dump_path = Path(tmp) / "dump.sql"
        dump_cmd = [
            "pg_dump",
            "-U",
            superuser,
            "--no-owner",
            "--no-privileges",
            "-d",
            source,
            "-f",
            str(dump_path),
        ]
        if host:
            dump_cmd += ["-h", host]
        if port:
            dump_cmd += ["-p", port]
        _run(dump_cmd)
        restore_cmd = _psql_base(superuser, host, port) + ["-d", template, "-f", str(dump_path)]
        _run(restore_cmd)
    dump_seconds = time.perf_counter() - dump_started

    fix_started = time.perf_counter()
    _psql_sql(
        superuser,
        template,
        f"""
DO $$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT schemaname, tablename
        FROM pg_tables
        WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
    LOOP
        EXECUTE format('ALTER TABLE %I.%I OWNER TO %I', r.schemaname, r.tablename, '{sandbox_role}');
    END LOOP;
    FOR r IN
        SELECT sequence_schema, sequence_name
        FROM information_schema.sequences
        WHERE sequence_schema NOT IN ('pg_catalog', 'information_schema')
    LOOP
        EXECUTE format('ALTER SEQUENCE %I.%I OWNER TO %I', r.sequence_schema, r.sequence_name, '{sandbox_role}');
    END LOOP;
END $$;

ANALYZE;
""",
        host=host,
        port=port,
    )
    # 不能在连着的库上改 ALLOW_CONNECTIONS，所以锁母版的语句走 postgres 维护库
    _psql_sql(
        superuser,
        "postgres",
        f"""
REVOKE ALL ON DATABASE {template} FROM PUBLIC;
ALTER DATABASE {template} IS_TEMPLATE true;
ALTER DATABASE {template} ALLOW_CONNECTIONS false;
""",
        host=host,
        port=port,
    )
    fix_seconds = time.perf_counter() - fix_started

    return {
        "create_seconds": round(create_seconds, 3),
        "dump_restore_seconds": round(dump_seconds, 3),
        "fix_and_analyze_seconds": round(fix_seconds, 3),
        "total_seconds": round(time.perf_counter() - started, 3),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建沙箱母版库 sandbox_template")
    parser.add_argument("--source", default="sample_target")
    parser.add_argument("--template", default="sandbox_template")
    parser.add_argument("--superuser", default="postgres")
    parser.add_argument("--sandbox-role", default="inspector_sandbox")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", default=None)
    args = parser.parse_args(argv)
    try:
        timings = build_sandbox_template(
            source=args.source,
            template=args.template,
            superuser=args.superuser,
            sandbox_role=args.sandbox_role,
            host=args.host,
            port=args.port,
        )
    except Exception as exc:
        print(f"构建失败：{exc}", file=sys.stderr)
        return 1
    print(f"已构建沙箱母版 {args.template}（来自 {args.source}）：{timings}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
