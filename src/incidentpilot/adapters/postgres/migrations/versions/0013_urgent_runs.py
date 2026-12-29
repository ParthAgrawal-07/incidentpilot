"""Runs for critical alerts are queued before the others (ADR-0069)."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade() -> None:
    op.add_column("runs", sa.Column("urgent", sa.Boolean(), nullable=False, server_default="false"))


def downgrade() -> None:
    op.drop_column("runs", "urgent")
