"""signup_events: new-account log for the signup limits (flyfun-common 0.6.16, #1065).

One row per account about to be created (outcome created or refused), counted
by flyfun_common.auth.signup_guard's per-IP and per-domain limits and grouped
for the admin digest. Kept 90 days by the scheduler's retention loop.

Plain create_table: no backfill. Accounts created before this migration have
no row, so the first 24 h / 7 days after deploy count from zero.

Revision ID: 126
Revises: 125
Create Date: 2026-12-09
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "126"
down_revision: Union[str, None] = "125"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "signup_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("email", sa.String(256), nullable=False, server_default=""),
        sa.Column("email_domain", sa.String(191), nullable=False, server_default=""),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column("user_id", sa.String(64), nullable=True),
    )
    op.create_index("ix_signup_events_created_at", "signup_events", ["created_at"])
    op.create_index("ix_signup_events_ip", "signup_events", ["ip"])
    op.create_index("ix_signup_events_email_domain", "signup_events", ["email_domain"])


def downgrade() -> None:
    op.drop_table("signup_events")
