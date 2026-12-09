"""migration_runs, fix_verifications: lease and heartbeat, so only the live worker finishes a row

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ("migration_runs", "fix_verifications"):
        op.add_column(table, sa.Column("lease", sa.Uuid(), nullable=True))
        op.add_column(table, sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fix_verifications", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("fix_verifications", "started_at")
    for table in ("migration_runs", "fix_verifications"):
        op.drop_column(table, "heartbeat_at")
        op.drop_column(table, "lease")
