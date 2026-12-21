"""replace activity_sample with log_sample

Revision ID: 5b74e89fcbe0
Revises: 6fea32fe8ab2
Create Date: 2026-12-19 15:24:44.312453

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5b74e89fcbe0'
down_revision: Union[str, Sequence[str], None] = '6fea32fe8ab2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD = "'activity_sample', 'synthesized', 'user_provided', 'not_required', 'none'"
_NEW = "'log_sample', 'synthesized', 'user_provided', 'not_required', 'none'"


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint(
        'ck_snapshot_params_source', 'snapshot', schema='inspection', type_='check'
    )
    op.create_check_constraint(
        'ck_snapshot_params_source',
        'snapshot',
        f'params_source IN ({_NEW})',
        schema='inspection',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        'ck_snapshot_params_source', 'snapshot', schema='inspection', type_='check'
    )
    op.create_check_constraint(
        'ck_snapshot_params_source',
        'snapshot',
        f'params_source IN ({_OLD})',
        schema='inspection',
    )
