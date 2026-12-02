"""Add client feedback links and submissions

Revision ID: c3e8f1a2b4d5
Revises: a4d7e1b9c3f6
Create Date: 2026-12-02 18:35:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c3e8f1a2b4d5"
down_revision: Union[str, None] = "a4d7e1b9c3f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "client_feedback_link" not in tables:
        op.create_table(
            "client_feedback_link",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("token", sa.String(length=128), nullable=False),
            sa.Column("client_name", sa.String(length=255), nullable=True),
            sa.Column("client_email", sa.String(length=255), nullable=True),
            sa.Column("created_by_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used_at", sa.DateTime(), nullable=True),
            sa.Column("is_revoked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("is_deleted", sa.Boolean(), nullable=True),
        )
        op.create_index("ix_client_feedback_link_id", "client_feedback_link", ["id"])
        op.create_index("ix_client_feedback_link_token", "client_feedback_link", ["token"], unique=True)

    if "client_feedback_submission" not in tables:
        op.create_table(
            "client_feedback_submission",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "link_id",
                sa.Integer(),
                sa.ForeignKey("client_feedback_link.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("designation", sa.String(length=255), nullable=True),
            sa.Column("company", sa.String(length=255), nullable=False),
            sa.Column("industry", sa.String(length=255), nullable=True),
            sa.Column("email", sa.String(length=255), nullable=False),
            sa.Column("phone", sa.String(length=100), nullable=True),
            sa.Column("tenure", sa.String(length=100), nullable=True),
            sa.Column("pain_points", sa.JSON(), nullable=False),
            sa.Column("biggest_pain_point", sa.Text(), nullable=True),
            sa.Column("overall_rating", sa.Integer(), nullable=False),
            sa.Column("area_ratings", sa.JSON(), nullable=False),
            sa.Column("liked_most", sa.Text(), nullable=True),
            sa.Column("improve_first", sa.Text(), nullable=True),
            sa.Column("desired_features", sa.JSON(), nullable=False),
            sa.Column("other_feature_request", sa.Text(), nullable=True),
            sa.Column("nps_score", sa.Integer(), nullable=False),
            sa.Column("nps_reason", sa.Text(), nullable=True),
            sa.Column("referral_contact_name", sa.String(length=255), nullable=True),
            sa.Column("referral_contact_info", sa.String(length=255), nullable=True),
            sa.Column("testimonial", sa.Text(), nullable=True),
            sa.Column("testimonial_consent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("solutions_feedback", sa.JSON(), nullable=False),
            sa.Column("other_solution_request", sa.Text(), nullable=True),
            sa.Column("arrange_demo", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("submitted_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("is_deleted", sa.Boolean(), nullable=True),
            sa.UniqueConstraint("link_id", name="uq_client_feedback_submission_link_id"),
        )
        op.create_index("ix_client_feedback_submission_id", "client_feedback_submission", ["id"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "client_feedback_submission" in tables:
        op.drop_table("client_feedback_submission")
    if "client_feedback_link" in tables:
        op.drop_table("client_feedback_link")
