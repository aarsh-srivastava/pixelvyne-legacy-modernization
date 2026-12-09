"""fix_verifications: an expert's fix for a ticket and what checking it found (G10 part 2)

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "fix_verifications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("migration_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("object_id", sa.String(300), nullable=False),
        sa.Column("ticket_id", sa.String(400), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("shown_code", sa.Text(), nullable=False),
        sa.Column("submitted_by", sa.String(200), nullable=True),
        sa.Column("verdict", sa.String(40), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="ck_fix_verifications_status"),
    )
    op.create_index("ix_fix_verifications_run_object", "fix_verifications", ["run_id", "object_id"])


def downgrade() -> None:
    op.drop_index("ix_fix_verifications_run_object", table_name="fix_verifications")
    op.drop_table("fix_verifications")
