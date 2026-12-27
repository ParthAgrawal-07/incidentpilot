"""Whether an account signs in with a second factor (ADR-0061). Cognito decides."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column("two_factor", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    op.drop_column("accounts", "two_factor")
