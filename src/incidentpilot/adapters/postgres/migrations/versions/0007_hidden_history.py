"""A run can be taken off a person's history and put back (ADR-0058)."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.add_column("account_runs", sa.Column("hidden_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("account_runs", "hidden_at")
