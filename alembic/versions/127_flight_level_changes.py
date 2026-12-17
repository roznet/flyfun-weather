"""flights.level_changes_json: planned cruise level changes along the route (#1106).

A JSON list of ``{"waypoint": "BILGO", "level_ft": 15000}`` from the flight's
ICAO speed / level groups (``BILGO/N0120F150``). NULL (every existing flight):
one cruise level, ``cruise_altitude_ft``, as before. Nullable TEXT with no
server default (MySQL error 1101, see designs/migrations.md); no backfill.

Revision ID: 127
Revises: 126
Create Date: 2026-12-17
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "127"
down_revision: Union[str, None] = "126"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("flights") as batch_op:
        batch_op.add_column(sa.Column("level_changes_json", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("flights") as batch_op:
        batch_op.drop_column("level_changes_json")
