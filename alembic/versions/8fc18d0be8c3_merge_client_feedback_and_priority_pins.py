"""merge_client_feedback_and_priority_pins

Revision ID: 8fc18d0be8c3
Revises: c3e8f1a2b4d5, d1a2b3c4e5f6
Create Date: 2026-12-03 09:45:26.699991

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8fc18d0be8c3'
down_revision: Union[str, None] = ('c3e8f1a2b4d5', 'd1a2b3c4e5f6')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    for tname in ('cos_priority_pin', 'cos_pin_delegate'):
        if tname in tables:
            cols = {c['name'] for c in insp.get_columns(tname)}
            if 'created_at' not in cols:
                op.add_column(tname, sa.Column('created_at', sa.DateTime(), nullable=True))
            if 'updated_at' not in cols:
                op.add_column(tname, sa.Column('updated_at', sa.DateTime(), nullable=True))
            if 'is_deleted' not in cols:
                op.add_column(tname, sa.Column('is_deleted', sa.Boolean(), server_default=sa.text('false'), nullable=True))


def downgrade() -> None:
    pass
