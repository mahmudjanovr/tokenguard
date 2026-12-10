"""phase_7_3_budget_reservations

Revision ID: c6d0e1f4a3b2
Revises: b5c9d0e3f2a1
Create Date: 2026-12-10 04:08:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c6d0e1f4a3b2"
down_revision: str | Sequence[str] | None = "b5c9d0e3f2a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("budget_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("gateway_key_id", sa.Uuid(), nullable=True),
        sa.Column("request_token", sa.String(length=64), nullable=False),
        sa.Column("period", sa.String(length=16), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reserved_amount", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column("actual_amount", sa.Numeric(precision=18, scale=8), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("usage_log_id", sa.Uuid(), nullable=True),
        sa.Column("release_reason", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["budget_id"], ["budgets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["gateway_key_id"], ["gateway_keys.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["usage_log_id"], ["usage_logs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("budget_reservations", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_budget_reservations_budget_id"),
            ["budget_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_budget_reservations_user_id"),
            ["user_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_budget_reservations_gateway_key_id"),
            ["gateway_key_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_budget_reservations_request_token"),
            ["request_token"],
            unique=False,
        )
        batch_op.create_index(
            "ix_budget_res_budget_period_status",
            ["budget_id", "period_start", "status", "expires_at"],
            unique=False,
        )
        batch_op.create_index(
            "ix_budget_res_status_expires",
            ["status", "expires_at"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("budget_reservations", schema=None) as batch_op:
        batch_op.drop_index("ix_budget_res_status_expires")
        batch_op.drop_index("ix_budget_res_budget_period_status")
        batch_op.drop_index(batch_op.f("ix_budget_reservations_request_token"))
        batch_op.drop_index(batch_op.f("ix_budget_reservations_gateway_key_id"))
        batch_op.drop_index(batch_op.f("ix_budget_reservations_user_id"))
        batch_op.drop_index(batch_op.f("ix_budget_reservations_budget_id"))

    op.drop_table("budget_reservations")
