"""The audit log only grows, and each event is sealed together with the one before it (ADR-0067).

Events from before this have no number and no seal. The trigger keeps them as they are too.
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade() -> None:
    op.add_column("audit_events", sa.Column("number", sa.BigInteger()))
    op.add_column("audit_events", sa.Column("seal", sa.String(64)))
    op.create_index("ix_audit_events_number", "audit_events", ["number"], unique=True)
    op.execute(
        """
        create function audit_events_only_grow() returns trigger language plpgsql as $$
        begin
            raise exception 'the audit log only grows: % is refused', tg_op;
        end $$
        """
    )
    op.execute(
        "create trigger only_grow before update or delete or truncate on audit_events"
        " for each statement execute function audit_events_only_grow()"
    )


def downgrade() -> None:
    op.execute("drop trigger only_grow on audit_events")
    op.execute("drop function audit_events_only_grow()")
    op.drop_index("ix_audit_events_number", "audit_events")
    op.drop_column("audit_events", "seal")
    op.drop_column("audit_events", "number")
