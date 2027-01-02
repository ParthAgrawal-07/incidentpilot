"""Table definitions (SQLAlchemy Core). Alembic migrations create them; keep both in step."""

from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.types import UserDefinedType

EMBEDDING_DIMENSION = 256
"""Length of stored embeddings. A different embedder needs a migration (ADR-0019)."""


class Vector(UserDefinedType[list[float]]):
    """pgvector's ``vector(n)`` column. Values are passed as text (``'[0.1,0.2]'``), so no
    pgvector Python package is needed."""

    cache_ok = True

    def __init__(self, dimension: int | None = None) -> None:
        self.dimension = dimension

    def get_col_spec(self, **_: Any) -> str:
        return "vector" if self.dimension is None else f"vector({self.dimension})"


ischema_names["vector"] = Vector

metadata = MetaData()

# One row per run: the run's header as JSON (everything but its graph and step states, which
# live in run_steps, IP-36), plus columns to find runs without parsing it.
runs = Table(
    "runs",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("incident_id", Uuid, nullable=True),
    Column("status", String(32), nullable=False),
    Column("document", JSONB, nullable=False),
    Column("owner", String(64)),
    Column("dispatch_pending", Boolean, nullable=False, server_default="false"),
    # Goes before the others when it is queued (ADR-0069).
    Column("urgent", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("ix_runs_status", "status"),
    Index("ix_runs_incident_id", "incident_id"),
)

Index("ix_runs_dispatch", runs.c.created_at, postgresql_where=runs.c.dispatch_pending)

# One row per step of a run: its place in the graph, its definition and its state (without
# findings and evidence). A checkpoint rewrites only the steps that changed (ADR-0030).
run_steps = Table(
    "run_steps",
    metadata,
    Column("run_id", Uuid, ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
    Column("step_id", String(200), primary_key=True),
    Column("position", Integer, nullable=False),
    Column("definition", JSONB, nullable=False),
    Column("state", JSONB, nullable=False),
)


def _step_items(name: str) -> Table:
    """A step's findings or evidence, one row each, in order."""
    return Table(
        name,
        metadata,
        Column("run_id", Uuid, primary_key=True),
        Column("step_id", String(200), primary_key=True),
        Column("position", Integer, primary_key=True),
        Column("item", JSONB, nullable=False),
        ForeignKeyConstraint(
            ["run_id", "step_id"],
            ["run_steps.run_id", "run_steps.step_id"],
            ondelete="CASCADE",
        ),
    )


run_findings = _step_items("run_findings")
run_evidence = _step_items("run_evidence")

# Finished step results by idempotency key ("{run id}:{step id}"). Written once, never updated.
step_results = Table(
    "step_results",
    metadata,
    Column("key", String(200), primary_key=True),
    Column("result", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# Retrieval documents (IP-18): runbook sections and resolved incidents, with an embedding for
# vector search and a generated tsvector (title weighted A, text B) for full-text search.
documents = Table(
    "documents",
    metadata,
    Column("id", String(300), primary_key=True),
    Column("kind", String(32), nullable=False),
    Column("title", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column("metadata", JSONB, nullable=False),
    Column("embedding", Vector(EMBEDDING_DIMENSION), nullable=False),
    Column(
        "search",
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('english', title), 'A') || "
            "setweight(to_tsvector('english', body), 'B')",
            persisted=True,
        ),
    ),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("ix_documents_kind", "kind"),
    Index("ix_documents_search", "search", postgresql_using="gin"),
    Index(
        "ix_documents_embedding",
        "embedding",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    ),
)

# People who signed up (ADR-0038). Passwords live in Cognito; only a session token's hash is kept.
accounts = Table(
    "accounts",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("email", String(320), nullable=False, index=True),
    # As Cognito said at the last sign-in or change (ADR-0061).
    Column("two_factor", Boolean, nullable=False, server_default="false"),
    # Changed from the command line only (ADR-0073).
    Column("plan", String(20), nullable=False, server_default="free"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("account_id", Uuid, ForeignKey("accounts.id", ondelete="CASCADE")),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    # For the list of signed-in devices (ADR-0068). The id names a session without its token.
    Column("id", Uuid, nullable=False, server_default=func.gen_random_uuid()),
    Column("device", String(60), nullable=False, server_default=""),
    Column("opened_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("last_seen_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("ix_sessions_account_id", "account_id"),
)

# No foreign key to runs: the link is written while the run is being saved.
account_runs = Table(
    "account_runs",
    metadata,
    Column("run_id", Uuid, primary_key=True),
    Column("account_id", Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
    Column("preset", String(50), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    # Set while the person has taken the run off their history (ADR-0058).
    Column("hidden_at", DateTime(timezone=True)),
    Index("ix_account_runs_account", "account_id", "started_at"),
)

# Flags someone changed from their default (ADR-0060).
feature_flags = Table(
    "feature_flags",
    metadata,
    Column("name", String(50), primary_key=True),
    Column("enabled", Boolean, nullable=False),
    Column("changed_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# Append-only audit log (ADR-0048). A trigger refuses to update or delete a row, and each row is
# sealed together with the one before it (ADR-0067). Rows from before that have no number or seal.
audit_events = Table(
    "audit_events",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("actor", String(100), nullable=False),
    Column("role", String(20)),
    Column("team", String(50)),
    Column("action", String(50), nullable=False),
    Column("target", String(200)),
    Column("outcome", String(10), nullable=False),
    Column("detail", String(500)),
    Column("number", BigInteger),
    Column("seal", String(64)),
    Index("ix_audit_events_number", "number", unique=True),
    Index("ix_audit_events_at", "at"),
    Index("ix_audit_events_actor_at", "actor", "at"),
)
