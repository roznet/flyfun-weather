"""app_user_handles: FlyFun users as known to an app that uses app tickets (flyfun-common 0.6.22).

An app without JWT_SECRET (flyfunboarding) gets a handle for each user who signs
in, and asks POST /auth/app-ticket/users with it whether the account is still
there. The model and its rules are flyfun-common's (designs/app-ticket.md,
"Handles"); this only creates the table, empty.

No foreign key and no unique key on user_id: a row whose user is gone is how
the app learns of a deletion, and scripts/ops/merge_users.py moves rows to the
surviving account, which may then have two.

Revision ID: 130
Revises: 129
Create Date: 2026-12-30
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "130"
down_revision: Union[str, None] = "129"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "app_user_handles",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("handle", sa.String(64), nullable=False),
        sa.Column("app", sa.String(32), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("handle", name="uq_app_user_handles_handle"),
    )
    op.create_index("ix_app_user_handles_user_id", "app_user_handles", ["user_id"])


def downgrade() -> None:
    op.drop_table("app_user_handles")
