"""Durable run dispatch and fencing for checkpoint writers."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.add_column("runs", sa.Column("owner", sa.String(64)))
    op.add_column(
        "runs", sa.Column("dispatch_pending", sa.Boolean(), nullable=False, server_default="false")
    )
    op.execute("UPDATE runs SET dispatch_pending=true WHERE status='pending'")
    op.execute("CREATE INDEX ix_runs_dispatch ON runs (created_at) WHERE dispatch_pending")


def downgrade() -> None:
    op.drop_index("ix_runs_dispatch", table_name="runs")
    op.drop_column("runs", "dispatch_pending")
    op.drop_column("runs", "owner")
