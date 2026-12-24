"""沙箱命名、DSN 派生与母版重建判断（纯逻辑，不连库）。"""

import pytest

from app.domain.sandbox_policy import (
    TEMPLATE_REBUILD_THRESHOLD,
    sandbox_database_name,
    template_rebuild_reason,
)
from app.infra.sandbox import sandbox_database_url


def test_sandbox_name_uses_task_id():
    assert sandbox_database_name(1) == "sandbox_1"
    assert sandbox_database_name(42) == "sandbox_42"


@pytest.mark.parametrize("bad", [0, -1, True, "1", 1.5, None])
def test_sandbox_name_rejects_invalid_task_id(bad):
    with pytest.raises(ValueError):
        sandbox_database_name(bad)


def test_sandbox_database_url_switches_role_and_database():
    admin = "postgresql+asyncpg://inspector_admin@127.0.0.1:5432/postgres"
    assert (
        sandbox_database_url(admin, 7)
        == "postgresql+asyncpg://inspector_sandbox@127.0.0.1:5432/sandbox_7"
    )


def test_sandbox_database_url_drops_admin_password():
    admin = "postgresql+asyncpg://inspector_admin:secret@127.0.0.1:5432/postgres"
    url = sandbox_database_url(admin, 7)
    assert url == "postgresql+asyncpg://inspector_sandbox@127.0.0.1:5432/sandbox_7"
    assert "secret" not in url


def test_no_rebuild_when_everything_matches():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 100, "users": 10},
        template_row_counts={"orders": 100, "users": 10},
    )
    assert reason is None


def test_schema_change_forces_rebuild():
    reason = template_rebuild_reason(
        schema_changed=True,
        source_row_counts={"orders": 100},
        template_row_counts={"orders": 100},
    )
    assert reason == "schema_changed"


def test_table_set_change_forces_rebuild():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 100, "users": 10},
        template_row_counts={"orders": 100},
    )
    assert reason == "table_set_changed"


def test_volume_change_below_threshold_keeps_template():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 119},
        template_row_counts={"orders": 100},
    )
    assert reason is None


def test_volume_change_at_threshold_rebuilds():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 120},
        template_row_counts={"orders": 100},
    )
    assert reason == "data_volume_changed:orders"
    assert TEMPLATE_REBUILD_THRESHOLD == 0.20


def test_volume_shrink_also_rebuilds():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 80},
        template_row_counts={"orders": 100},
    )
    assert reason == "data_volume_changed:orders"


def test_empty_template_with_new_rows_rebuilds():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 1},
        template_row_counts={"orders": 0},
    )
    assert reason == "data_volume_changed:orders"


def test_custom_threshold_is_respected():
    reason = template_rebuild_reason(
        schema_changed=False,
        source_row_counts={"orders": 110},
        template_row_counts={"orders": 100},
        threshold=0.10,
    )
    assert reason == "data_volume_changed:orders"


def test_negative_row_count_rejected():
    with pytest.raises(ValueError):
        template_rebuild_reason(
            schema_changed=False,
            source_row_counts={"orders": -1},
            template_row_counts={"orders": 100},
        )
