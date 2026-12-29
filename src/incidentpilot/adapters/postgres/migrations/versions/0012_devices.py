"""Which device each session belongs to, for the list of signed-in devices (ADR-0068).

Sessions from before this say nothing about their device, and count as opened now.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"


def upgrade() -> None:
    now = sa.func.now()
    op.add_column(
        "sessions",
        sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.func.gen_random_uuid()),
    )
    op.add_column("sessions", sa.Column("device", sa.String(60), nullable=False, server_default=""))
    for name in ("opened_at", "last_seen_at"):
        op.add_column(
            "sessions",
            sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=now),
        )


def downgrade() -> None:
    for name in ("last_seen_at", "opened_at", "device", "id"):
        op.drop_column("sessions", name)
