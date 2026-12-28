"""Widen flights.route_name 256 -> 512.

A route may have 32 waypoints, and an unnamed flight's route name joins them
all. With inline DMS coordinates (``473224N0094500E``) that is up to 511
characters: on 2026-12-28 a 17-point route failed to save with MySQL 1406
"Data too long for column 'route_name'".

MySQL: both widths use a 2-byte length prefix (utf8mb4), so this is an in-place
metadata change, and the column has no index.

Revision ID: 128
Revises: 127
Create Date: 2026-12-28
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "128"
down_revision: Union[str, None] = "127"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("flights") as batch_op:
        batch_op.alter_column(
            "route_name",
            existing_type=sa.String(length=256),
            type_=sa.String(length=512),
            existing_nullable=False,
            # MySQL restates the whole column: without this the default is lost.
            existing_server_default="",
        )


def downgrade() -> None:
    # Longer names only exist because of this widening; cut them so the narrower
    # column accepts every row (MySQL strict mode would refuse).
    op.execute(
        "UPDATE flights SET route_name = SUBSTR(route_name, 1, 256) "
        "WHERE LENGTH(route_name) > 256"
    )
    with op.batch_alter_table("flights") as batch_op:
        batch_op.alter_column(
            "route_name",
            existing_type=sa.String(length=512),
            type_=sa.String(length=256),
            existing_nullable=False,
            # MySQL restates the whole column: without this the default is lost.
            existing_server_default="",
        )
