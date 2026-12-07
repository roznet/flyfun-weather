"""Widen cost_ledger.reference_id 128 -> 256 (flyfun-common 0.6.14).

A live-highlight charge references its flight id, and a route-derived id
reached 183 characters (2026-12-07): every charge for that flight failed with
MySQL 1406 "Data too long for column 'reference_id'" and its LLM cost was never
recorded. 256 matches flights.id; flyfun-common's record_cost now clips
anything longer, so the column is the last line, not the only one.

MySQL: the utf8mb4 column crosses the 255-byte length-prefix boundary, so this
ALTER rebuilds the table (COPY). cost_ledger is ~37K rows / 13 MB on prod, no
index on the column: about a second.

Revision ID: 124
Revises: 123
Create Date: 2026-12-07
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "124"
down_revision: Union[str, None] = "123"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("cost_ledger") as batch_op:
        batch_op.alter_column(
            "reference_id",
            existing_type=sa.String(length=128),
            type_=sa.String(length=256),
            existing_nullable=True,
        )


def downgrade() -> None:
    # Values over 128 only exist because of this widening; cut them so the
    # narrower column accepts every row (MySQL strict mode would refuse).
    op.execute(
        "UPDATE cost_ledger SET reference_id = SUBSTR(reference_id, 1, 128) "
        "WHERE LENGTH(reference_id) > 128"
    )
    with op.batch_alter_table("cost_ledger") as batch_op:
        batch_op.alter_column(
            "reference_id",
            existing_type=sa.String(length=256),
            type_=sa.String(length=128),
            existing_nullable=True,
        )
