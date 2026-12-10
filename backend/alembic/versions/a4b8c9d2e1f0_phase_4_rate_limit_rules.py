"""phase_4_rate_limit_rules

Revision ID: a4b8c9d2e1f0
Revises: 2843deb9fb11
Create Date: 2026-12-10 02:50:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a4b8c9d2e1f0"
down_revision: str | Sequence[str] | None = "2843deb9fb11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rate_limit_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("gateway_key_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("rpm_limit", sa.Integer(), nullable=True),
        sa.Column("tpm_limit", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["gateway_key_id"], ["gateway_keys.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("rate_limit_rules", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_rate_limit_rules_gateway_key_id"),
            ["gateway_key_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_rate_limit_rules_user_id"),
            ["user_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("rate_limit_rules", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_rate_limit_rules_user_id"))
        batch_op.drop_index(batch_op.f("ix_rate_limit_rules_gateway_key_id"))

    op.drop_table("rate_limit_rules")
