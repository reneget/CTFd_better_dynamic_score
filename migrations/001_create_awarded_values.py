"""Create the table that stores the points awarded to each solve.

The migration is idempotent: CTFd creates the table from the model on SQLite
(``upgrade()`` short-circuits to ``db.create_all()``), so the same revision can
run against a database that already has it. Re-running it is a no-op.

Revision ID: fd000001
Revises: None
"""

from __future__ import annotations

import sqlalchemy as sa

revision = "fd000001"
down_revision = None
branch_labels = None
depends_on = None

TABLE_NAME = "fixed_dynamic_awarded_values"


def _table_exists(op: sa.engine.base.Engine) -> bool:
    """Return True when the snapshot table is already present."""
    inspector = sa.inspect(op.get_bind())
    return TABLE_NAME in inspector.get_table_names()


def upgrade(op=None) -> None:
    """Create the snapshot table if it does not exist yet."""
    if op is None:  # pragma: no cover - CTFd always passes an Operations object
        raise RuntimeError("upgrade() requires an Alembic Operations object")
    if _table_exists(op):
        return
    op.create_table(
        TABLE_NAME,
        sa.Column("solve_id", sa.Integer(), nullable=False),
        sa.Column("awarded_value", sa.Integer(), nullable=False),
        sa.Column("created", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["solve_id"], ["solves.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("solve_id"),
    )


def downgrade(op=None) -> None:
    """Drop the snapshot table. Awarded values are lost; solves remain."""
    if op is None:  # pragma: no cover - CTFd always passes an Operations object
        raise RuntimeError("downgrade() requires an Alembic Operations object")
    if _table_exists(op):
        op.drop_table(TABLE_NAME)
