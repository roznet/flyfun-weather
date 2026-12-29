"""flight_forecast_records: forecast vs observed along each flight (#792).

One row per route bin (or airport) × domain × model, written once at window
close. A new table only: no ALTER, no backfill (flights closed before deploy
get none). Kept forever; cascade-deletes with the flight.

Revision ID: 129
Revises: 128
Create Date: 2026-12-29
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# DateTime(timezone=True) renders the same DDL as the model's TZDateTime()
# (designs/time-alignment-audit.md): built_at and at are not keys.

revision: str = "129"
down_revision: Union[str, None] = "128"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "flight_forecast_records",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("flight_id", sa.String(length=256),
                  sa.ForeignKey("flights.id", ondelete="CASCADE", name="fk_flight_forecast_records_flight_id"),
                  nullable=False),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rules_version", sa.String(length=16), nullable=False),
        sa.Column("domain", sa.String(length=24), nullable=False),
        sa.Column("model", sa.String(length=16), nullable=False),
        sa.Column("from_nm", sa.Float(), nullable=True),
        sa.Column("to_nm", sa.Float(), nullable=True),
        sa.Column("place", sa.String(length=8), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pack_timestamp", sa.String(length=40), nullable=True),
        sa.Column("lead_h", sa.Float(), nullable=True),
        sa.Column("time_base", sa.String(length=16), nullable=True),
        sa.Column("cancelled", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("forecast", sa.String(length=32), nullable=False),
        sa.Column("observed", sa.String(length=32), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("raw_json", sa.Text(), nullable=True),
    )
    op.create_index("ix_flight_forecast_records_flight_id", "flight_forecast_records", ["flight_id"])


def downgrade() -> None:
    # The index goes with the table: MySQL refuses to drop it on its own while
    # the foreign key uses it (error 1553).
    op.drop_table("flight_forecast_records")
