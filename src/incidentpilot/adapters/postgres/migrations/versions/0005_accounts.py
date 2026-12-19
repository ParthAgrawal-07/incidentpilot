"""Accounts, their sessions and their run history (ADR-0038)."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def _when(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, index=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    account = "accounts.id"
    op.create_table(
        "sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey(account, ondelete="CASCADE")),
        _when("expires_at"),
    )
    op.create_index("ix_sessions_account_id", "sessions", ["account_id"])
    op.create_table(
        "account_runs",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id", sa.Uuid(), sa.ForeignKey(account, ondelete="CASCADE"), nullable=False
        ),
        sa.Column("preset", sa.String(50), nullable=False),
        _when("started_at"),
    )
    op.create_index("ix_account_runs_account", "account_runs", ["account_id", "started_at"])


def downgrade() -> None:
    for table in ("account_runs", "sessions", "accounts"):
        op.drop_table(table)
