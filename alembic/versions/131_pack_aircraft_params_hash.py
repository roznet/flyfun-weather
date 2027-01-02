"""Stamp each briefing pack with the aircraft it was computed for (#1170).

Since #1005 the aircraft sets the climb and descent path, which is stored in
the pack and read by the cards. ``flight_params_hash`` (088) leaves the
aircraft out, so an aircraft edit with no newer model run left the old path
in place: the refresh gate answered ``none`` (``realtime`` on the day).

This column carries a hash of what the briefing used from the *resolved*
aircraft (``storage.flights.compute_aircraft_params_hash``): climb/descent
performance, FIKI, ceiling and cruise IAS. The gate compares it with the
hash of the aircraft the flight resolves to now and forces ``mode="full"``
when they differ.

Nullable with no backfill, for the same reason as 088: NULL means "don't
know", never "changed", so existing packs keep their model-freshness decision.

Revision ID: 131
Revises: 130
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "131"
down_revision: Union[str, None] = "130"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("briefing_packs") as batch_op:
        batch_op.add_column(
            sa.Column("aircraft_params_hash", sa.String(length=32), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("briefing_packs") as batch_op:
        batch_op.drop_column("aircraft_params_hash")
