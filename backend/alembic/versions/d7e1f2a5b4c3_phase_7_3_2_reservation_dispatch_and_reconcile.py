"""phase_7_3_2_reservation_dispatch_and_reconcile

Revision ID: d7e1f2a5b4c3
Revises: c6d0e1f4a3b2
Create Date: 2026-12-10 04:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d7e1f2a5b4c3"
down_revision: str | Sequence[str] | None = "c6d0e1f4a3b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("budget_reservations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index(
            "ix_budget_res_status_dispatched_expires",
            ["status", "dispatched_at", "expires_at"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("budget_reservations", schema=None) as batch_op:
        batch_op.drop_index("ix_budget_res_status_dispatched_expires")
        batch_op.drop_column("reconciled_at")
        batch_op.drop_column("dispatched_at")
