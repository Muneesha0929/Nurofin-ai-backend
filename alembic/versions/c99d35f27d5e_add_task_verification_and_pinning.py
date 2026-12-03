"""add_task_verification_and_pinning

Revision ID: c99d35f27d5e
Revises: de529221ca51
Create Date: 2026-12-02 12:04:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c99d35f27d5e'
down_revision: Union[str, None] = 'a4d7e1b9c3f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if 'task' not in set(insp.get_table_names()):
        return
    cols = {c['name'] for c in insp.get_columns('task')}
    new_cols = [
        sa.Column('verification_status', sa.String(length=20), nullable=True),
        sa.Column('verified_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True),
        sa.Column('verified_at', sa.DateTime(), nullable=True),
        sa.Column('verification_note', sa.Text(), nullable=True),
        sa.Column('is_pinned', sa.Boolean(), server_default=sa.text('false'), nullable=True),
        sa.Column('pinned_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True),
        sa.Column('pinned_at', sa.DateTime(), nullable=True),
    ]
    for col in new_cols:
        if col.name not in cols:
            op.add_column('task', col)


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if 'task' not in set(insp.get_table_names()):
        return
    cols = {c['name'] for c in insp.get_columns('task')}
    for name in ('pinned_at', 'pinned_by_id', 'is_pinned', 'verification_note', 'verified_at', 'verified_by_id', 'verification_status'):
        if name in cols:
            op.drop_column('task', name)
