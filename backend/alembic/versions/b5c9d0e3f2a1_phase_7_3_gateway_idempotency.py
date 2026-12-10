"""phase_7_3_gateway_idempotency

Revision ID: b5c9d0e3f2a1
Revises: a4b8c9d2e1f0
Create Date: 2026-12-10 04:05:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b5c9d0e3f2a1"
down_revision: str | Sequence[str] | None = "a4b8c9d2e1f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "gateway_idempotency_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("gateway_key_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("usage_log_id", sa.Uuid(), nullable=True),
        sa.Column("response_status_code", sa.Integer(), nullable=True),
        sa.Column("response_payload", sa.JSON(), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["gateway_key_id"], ["gateway_keys.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["usage_log_id"], ["usage_logs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "gateway_key_id",
            "idempotency_key",
            name="uq_gateway_idempotency_key_scope",
        ),
    )
    with op.batch_alter_table("gateway_idempotency_records", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_gateway_idempotency_records_user_id"),
            ["user_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_gateway_idempotency_records_gateway_key_id"),
            ["gateway_key_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_gateway_idempotency_status_lease",
            ["status", "lease_expires_at"],
            unique=False,
        )
        batch_op.create_index(
            "ix_gateway_idempotency_expires_at",
            ["expires_at"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("gateway_idempotency_records", schema=None) as batch_op:
        batch_op.drop_index("ix_gateway_idempotency_expires_at")
        batch_op.drop_index("ix_gateway_idempotency_status_lease")
        batch_op.drop_index(batch_op.f("ix_gateway_idempotency_records_gateway_key_id"))
        batch_op.drop_index(batch_op.f("ix_gateway_idempotency_records_user_id"))

    op.drop_table("gateway_idempotency_records")
