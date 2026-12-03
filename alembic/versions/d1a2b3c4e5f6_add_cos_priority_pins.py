"""add_cos_priority_pins

Revision ID: d1a2b3c4e5f6
Revises: c99d35f27d5e
Create Date: 2026-12-02 16:34:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd1a2b3c4e5f6'
down_revision: Union[str, None] = 'c99d35f27d5e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if 'cos_priority_pin' not in tables:
        op.create_table(
            'cos_priority_pin',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('owner_user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('item_key', sa.String(length=64), nullable=False),
            sa.Column('pinned_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.Column('is_deleted', sa.Boolean(), server_default=sa.text('false'), nullable=True),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('owner_user_id', 'item_key', name='uix_cos_priority_pin'),
        )
        op.create_index('ix_cos_priority_pin_id', 'cos_priority_pin', ['id'])
        op.create_index('ix_cos_priority_pin_owner_user_id', 'cos_priority_pin', ['owner_user_id'])

    if 'cos_pin_delegate' not in tables:
        op.create_table(
            'cos_pin_delegate',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('granted_by_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.Column('is_deleted', sa.Boolean(), server_default=sa.text('false'), nullable=True),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('user_id', name='uix_cos_pin_delegate'),
        )
        op.create_index('ix_cos_pin_delegate_id', 'cos_pin_delegate', ['id'])
        op.create_index('ix_cos_pin_delegate_user_id', 'cos_pin_delegate', ['user_id'])


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if 'cos_pin_delegate' in tables:
        op.drop_index('ix_cos_pin_delegate_user_id', table_name='cos_pin_delegate')
        op.drop_index('ix_cos_pin_delegate_id', table_name='cos_pin_delegate')
        op.drop_table('cos_pin_delegate')
    if 'cos_priority_pin' in tables:
        op.drop_index('ix_cos_priority_pin_owner_user_id', table_name='cos_priority_pin')
        op.drop_index('ix_cos_priority_pin_id', table_name='cos_priority_pin')
        op.drop_table('cos_priority_pin')
