"""Table definitions (SQLAlchemy Core). Alembic migrations create them; keep both in step."""

from sqlalchemy import Column, DateTime, Index, MetaData, String, Table, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

# One row per run: the whole Run model as JSON, plus columns to find runs without parsing it.
runs = Table(
    "runs",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("incident_id", Uuid, nullable=True),
    Column("status", String(32), nullable=False),
    Column("document", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("ix_runs_status", "status"),
    Index("ix_runs_incident_id", "incident_id"),
)

# Finished step results by idempotency key ("{run id}:{step id}"). Written once, never updated.
step_results = Table(
    "step_results",
    metadata,
    Column("key", String(200), primary_key=True),
    Column("result", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
