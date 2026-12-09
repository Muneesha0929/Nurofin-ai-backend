"""Chief of Staff 2.0 engine schema (see app/engine/schema.py for every step).

Production's alembic history is broken, so the same steps also run at app startup
(app.engine.runtime.apply_schema). Both paths record steps in `cos2_schema`, so each runs once.

Revision ID: c2e0f1a9b8d7
Revises: 8fc18d0be8c3
Create Date: 2026-12-08
"""
from alembic import op

from app.engine import schema

revision = "c2e0f1a9b8d7"
down_revision = "8fc18d0be8c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema.apply(op.get_bind())


def downgrade() -> None:
    # Forward-only: the new columns and tables are additive and the old pages ignore them.
    pass
