"""沙箱生命周期：从母版克隆沙箱库、删除沙箱库、列出现有沙箱。

连接约定：
- admin_conn 用 inspector_admin 连维护库 postgres（有 CREATEDB，且是 inspector_sandbox 成员）。
- 沙箱内的业务连接用 inspector_sandbox 连 sandbox_<task_id>（由 sandbox_database_url 派生）。
"""

from __future__ import annotations

import asyncpg
from sqlalchemy.engine import URL, make_url

from app.domain.sandbox_policy import (
    SANDBOX_ROLE,
    TEMPLATE_DATABASE,
    sandbox_database_name,
)


def sandbox_database_url(admin_database_url: str, task_id: int) -> str:
    """从管理库 DSN 派生沙箱连接 DSN（同 host/port，换成 inspector_sandbox 与 sandbox_<task_id>）。"""
    url = make_url(admin_database_url)
    sandbox_url = URL.create(
        drivername=url.drivername,
        username=SANDBOX_ROLE,
        password=None,
        host=url.host,
        port=url.port,
        database=sandbox_database_name(task_id),
    )
    return sandbox_url.render_as_string(hide_password=False)


async def sandbox_exists(admin_conn: asyncpg.Connection, task_id: int) -> bool:
    name = sandbox_database_name(task_id)
    return bool(
        await admin_conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = $1)", name
        )
    )


async def list_sandboxes(admin_conn: asyncpg.Connection) -> list[str]:
    """列出所有 task 沙箱库（不含母版 sandbox_template）。"""
    rows = await admin_conn.fetch(
        "SELECT datname FROM pg_database "
        "WHERE datname LIKE 'sandbox\\_%' AND datname <> $1 "
        "ORDER BY datname",
        TEMPLATE_DATABASE,
    )
    return [row["datname"] for row in rows]


async def create_sandbox(
    admin_conn: asyncpg.Connection,
    task_id: int,
    *,
    template: str = TEMPLATE_DATABASE,
) -> str:
    """从母版克隆一个 task 沙箱库；返回库名。"""
    name = sandbox_database_name(task_id)
    # CREATE/DROP DATABASE 不能在事务块里执行，asyncpg 默认自动提交可满足
    try:
        # 母版禁止连接，可安全用 FILE_COPY（直接拷文件，比默认 WAL_LOG 快约一半）
        await admin_conn.execute(
            f'CREATE DATABASE "{name}" OWNER "{SANDBOX_ROLE}" TEMPLATE "{template}" '
            "STRATEGY FILE_COPY"
        )
    except asyncpg.InsufficientPrivilegeError as exc:
        raise PermissionError(
            f"创建沙箱 {name} 权限不足（检查 inspector_admin 是否为 {SANDBOX_ROLE} 成员）"
        ) from exc
    try:
        await admin_conn.execute(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC')
    except Exception:
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        raise
    return name


async def drop_sandbox(admin_conn: asyncpg.Connection, task_id: int) -> None:
    """删除沙箱库；有活动连接也会强制断开。"""
    name = sandbox_database_name(task_id)
    await admin_conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
