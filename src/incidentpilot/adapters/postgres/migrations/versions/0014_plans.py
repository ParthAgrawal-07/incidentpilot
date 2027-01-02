"""Which plan an account is on (ADR-0073).

The role that account requests run as loses the right to write whole rows of ``accounts``: it keeps
the columns a person's own requests change. So no such request can move an account to another plan.
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"

OWN_COLUMNS = "id, email, two_factor"


def upgrade() -> None:
    op.add_column(
        "accounts", sa.Column("plan", sa.String(20), nullable=False, server_default="free")
    )
    op.execute("revoke insert, update on accounts from incidentpilot_person")
    op.execute(f"grant insert ({OWN_COLUMNS}) on accounts to incidentpilot_person")
    op.execute("grant update (email, two_factor) on accounts to incidentpilot_person")


def downgrade() -> None:
    op.execute("grant insert, update on accounts to incidentpilot_person")
    op.drop_column("accounts", "plan")
