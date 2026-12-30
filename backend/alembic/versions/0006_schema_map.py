"""projects.schema_map (+ version) and migration_runs.schema_map: per-project schema maps, run snapshots

Additive and backward compatible (approved 16 Dec):
* projects.schema_map: JSONB, NOT NULL. Existing projects get the default map, the upload schema to
  public ({"legacy": "public"} unless ORACLE_USER names another schema), which is what every run did
  before schema maps existed.
* projects.schema_map_version: INTEGER NOT NULL DEFAULT 1, bumped by every change (a change based on
  an older version is refused).
* migration_runs.schema_map: JSONB, NULL. Existing runs keep NULL, read as the default map.

Downgrade drops the three columns (any non-default maps are lost; runs are otherwise unchanged).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-16
"""
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _default_map() -> dict:
    try:
        from app.schema.schema_map import default_schema_map

        return default_schema_map()
    except Exception:  # noqa: BLE001 - the app's settings may not import here: the documented default
        return {"legacy": "public"}


def upgrade() -> None:
    default = json.dumps(_default_map())
    op.add_column("projects", sa.Column("schema_map", postgresql.JSONB(), nullable=True))
    op.execute(sa.text("UPDATE projects SET schema_map = CAST(:m AS jsonb)").bindparams(m=default))
    op.alter_column("projects", "schema_map", nullable=False,
                    server_default=sa.text(f"'{default}'::jsonb"))
    op.add_column("projects", sa.Column("schema_map_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("migration_runs", sa.Column("schema_map", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("migration_runs", "schema_map")
    op.drop_column("projects", "schema_map_version")
    op.drop_column("projects", "schema_map")
