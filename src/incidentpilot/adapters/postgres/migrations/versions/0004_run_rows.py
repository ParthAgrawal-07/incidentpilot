"""Runs in rows: one per step, and each step's findings and evidence (IP-36, ADR-0030).

Existing runs are split in plain JSON, so this migration does not depend on today's models.
Checkpoints that referenced stored step results (``result_refs``) are filled in first.
"""

import json
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"

ITEMS = ("findings", "evidence")


def _items_table(name: str) -> None:
    op.create_table(
        name,
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("step_id", sa.String(200), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("item", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "step_id"],
            ["run_steps.run_id", "run_steps.step_id"],
            ondelete="CASCADE",
        ),
    )


def _whole(bind: sa.Connection, run_id: Any, document: dict[str, Any]) -> dict[str, Any]:
    """The full run document, with any referenced step results filled in."""
    refs = document.pop("result_refs", [])
    for step_id in refs:
        result = bind.execute(
            sa.text("SELECT result FROM step_results WHERE key = :key"),
            {"key": f"{run_id}:{step_id}"},
        ).scalar_one()
        document["steps"][step_id].update({k: result[k] for k in ("output", *ITEMS)})
    return document


def upgrade() -> None:
    op.create_table(
        "run_steps",
        sa.Column(
            "run_id", sa.Uuid(), sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("step_id", sa.String(200), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("definition", JSONB(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
    )
    _items_table("run_findings")
    _items_table("run_evidence")
    if op.get_context().as_sql:
        return  # offline (--sql): no rows to read; run the upgrade online to move existing runs
    bind = op.get_bind()
    for run_id, document in bind.execute(sa.text("SELECT id, document FROM runs")).all():
        whole = _whole(bind, run_id, dict(document))
        for position, step in enumerate(whole["graph"]["steps"]):
            state = dict(whole["steps"][step["id"]])
            items = {name: state.pop(name, []) for name in ITEMS}
            bind.execute(
                sa.text(
                    "INSERT INTO run_steps (run_id, step_id, position, definition, state) "
                    "VALUES (:run_id, :step_id, :position, CAST(:definition AS jsonb), "
                    "CAST(:state AS jsonb))"
                ),
                {
                    "run_id": run_id,
                    "step_id": step["id"],
                    "position": position,
                    "definition": json.dumps(step),
                    "state": json.dumps(state),
                },
            )
            for name in ITEMS:
                for n, item in enumerate(items[name]):
                    bind.execute(
                        sa.text(
                            f"INSERT INTO run_{name} (run_id, step_id, position, item) "  # noqa: S608 - fixed names
                            "VALUES (:run_id, :step_id, :position, CAST(:item AS jsonb))"
                        ),
                        {
                            "run_id": run_id,
                            "step_id": step["id"],
                            "position": n,
                            "item": json.dumps(item),
                        },
                    )
        header = {k: v for k, v in whole.items() if k not in ("graph", "steps")}
        bind.execute(
            sa.text("UPDATE runs SET document = CAST(:doc AS jsonb) WHERE id = :id"),
            {"id": run_id, "doc": json.dumps(header)},
        )


def downgrade() -> None:
    if op.get_context().as_sql:
        _drop_tables()
        return
    bind = op.get_bind()
    for run_id, header in bind.execute(sa.text("SELECT id, document FROM runs")).all():
        steps = bind.execute(
            sa.text(
                "SELECT step_id, definition, state FROM run_steps WHERE run_id = :id "
                "ORDER BY position"
            ),
            {"id": run_id},
        ).all()
        states: dict[str, Any] = {}
        for step_id, _definition, state in steps:
            whole_state = dict(state)
            for name in ITEMS:
                whole_state[name] = list(
                    bind.execute(
                        sa.text(
                            f"SELECT item FROM run_{name} WHERE run_id = :id AND step_id = :step "  # noqa: S608 - fixed names
                            "ORDER BY position"
                        ),
                        {"id": run_id, "step": step_id},
                    ).scalars()
                )
            states[step_id] = whole_state
        document = {
            **dict(header),
            "graph": {"steps": [definition for _id, definition, _state in steps]},
            "steps": states,
        }
        bind.execute(
            sa.text("UPDATE runs SET document = CAST(:doc AS jsonb) WHERE id = :id"),
            {"id": run_id, "doc": json.dumps(document)},
        )
    _drop_tables()


def _drop_tables() -> None:
    op.drop_table("run_evidence")
    op.drop_table("run_findings")
    op.drop_table("run_steps")
