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
    op.add_column('task', sa.Column('verification_status', sa.String(length=20), nullable=True))
    op.add_column('task', sa.Column('verified_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True))
    op.add_column('task', sa.Column('verified_at', sa.DateTime(), nullable=True))
    op.add_column('task', sa.Column('verification_note', sa.Text(), nullable=True))
    op.add_column('task', sa.Column('is_pinned', sa.Boolean(), nullable=True))
    op.add_column('task', sa.Column('pinned_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=True))
    op.add_column('task', sa.Column('pinned_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('task', 'pinned_at')
    op.drop_column('task', 'pinned_by_id')
    op.drop_column('task', 'is_pinned')
    op.drop_column('task', 'verification_note')
    op.drop_column('task', 'verified_at')
    op.drop_column('task', 'verified_by_id')
    op.drop_column('task', 'verification_status')
