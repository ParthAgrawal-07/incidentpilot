"""Row level security: a person's rows open only to that person (ADR-0059).

``incidentpilot_person`` is a role without a login. The account store switches to it for each
transaction and says who is asking; these policies then hide every other person's rows, whatever the
query says. The database's own user still sees everything: it runs the migrations and the backups,
and the workers save runs that belong to nobody.
"""

from alembic import op

revision = "0008"
down_revision = "0007"

ACCOUNT = "nullif(current_setting('incidentpilot.account', true), '')::uuid"
SESSION = "current_setting('incidentpilot.session', true)"
EMAIL = "nullif(current_setting('incidentpilot.email', true), '')"

OWN_ROWS = {
    # Signing in names the account; a session cookie or a password reset leads to it.
    "accounts": f"id = {ACCOUNT} or email = {EMAIL}"  # noqa: S608 - constants only
    f" or id in (select account_id from sessions where token_hash = {SESSION})",
    "sessions": f"account_id = {ACCOUNT} or token_hash = {SESSION}",
    "account_runs": f"account_id = {ACCOUNT}",
    # Only for deleting an account together with its runs. Anyone with a link reads a run through
    # the API's own connection (ADR-0035).
    "runs": "id in (select run_id from account_runs)",
}


def upgrade() -> None:
    # Roles belong to the whole server, so another database on it may have made this one already.
    op.execute(
        """
        do $$ begin
            create role incidentpilot_person nologin;
        exception when duplicate_object or unique_violation then null;
        end $$
        """
    )
    op.execute("grant incidentpilot_person to current_user")
    op.execute("grant usage on schema public to incidentpilot_person")
    op.execute(
        "grant select, insert, update, delete on accounts, sessions, account_runs"
        " to incidentpilot_person"
    )
    op.execute("grant select (id), delete on runs to incidentpilot_person")
    for table, own in OWN_ROWS.items():
        op.execute(f"alter table {table} enable row level security")
        op.execute(
            f"create policy own_rows on {table} to incidentpilot_person"
            f" using ({own}) with check ({own})"
        )


def downgrade() -> None:
    # The role stays: another database may use it, and without grants it can do nothing here.
    for table in OWN_ROWS:
        op.execute(f"drop policy own_rows on {table}")
        op.execute(f"alter table {table} disable row level security")
        op.execute(f"revoke all on {table} from incidentpilot_person")
