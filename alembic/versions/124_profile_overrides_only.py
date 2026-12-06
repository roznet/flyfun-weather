"""Profiles store overrides only; templates are a live link (#1059).

Rewrites every ``flight_profiles.settings_json`` with
:func:`weatherbrief.storage.profile_overrides_migration.plan_profile_migration`
(the same code as ``scripts/profile_overrides_dryrun.py``):

* ``advisory_models`` deleted where it equals ``models`` (no change), where it
  is empty (no change), and where it is the old template seed
  ``gfs, ecmwf, icon`` under a wider ``models`` (**intended change**: those
  profiles start grading advisories on every briefing model, UKV and AROME
  included). Custom subsets and "other" lists are kept.
* ``models``, ``gramet_enabled``, ``llm_digest_enabled``, ``compute_alternates``,
  ``digest_guidance``, ``flight_rules``, the altitudes, the engine methods,
  advisory params and aggregation deleted wherever they equal the resolved
  template or code default.
* ``advisories.enabled`` is never touched (#402).
* Any key whose resolution would change now that the template layer is read
  is pinned to its old value, so every other profile grades byte-identically.

Imports the live templates file and catalog (never a snapshot), so the rule is
computed against what the deployed code resolves.

**Dry-run.** ``SPARSIFY_DRY_RUN=1`` prints the report and aborts before commit,
which rolls back the whole ``alembic upgrade`` invocation: run it only when 124
is the sole pending revision, or use the read-only
``scripts/profile_overrides_dryrun.py --db <url>``. Snapshot ``flight_profiles``
before the real upgrade: the downgrade cannot restore the deleted values.

**Sequencing.** Deploy the #1059 code first (``docker compose up`` runs before
``alembic upgrade head``): the old code does not read the template layer, so a
profile pruned against it would lose its template values.

Revision ID: 124
Revises: 123
Create Date: 2026-12-06
"""
from __future__ import annotations

import os
from typing import Sequence, Union

from alembic import op

revision: str = "124"
down_revision: Union[str, None] = "123"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from weatherbrief.storage.profile_overrides_migration import (
        apply_profile_migration,
        plan_profile_migration,
    )

    dry_run = os.environ.get("SPARSIFY_DRY_RUN") == "1"
    conn = op.get_bind()
    report = plan_profile_migration(conn)
    for line in report.summary_lines():
        print(f"[124] {line}")
    if dry_run:
        for line in report.detail_lines():
            print(f"[124][dry-run] {line}")
        raise RuntimeError(
            "[124] SPARSIFY_DRY_RUN=1 — aborting before commit; no rows written. "
            "This rolls back the entire `alembic upgrade` invocation; run only "
            "when 124 is the sole pending revision (else use "
            "scripts/profile_overrides_dryrun.py)."
        )
    written = apply_profile_migration(conn, report)
    print(f"[124] rewrote {written} profiles")


def downgrade() -> None:
    """Irreversible: deleted defaults are indistinguishable from never-set ones,
    and the old code reads absence as the code default, not the template.
    Rollback is the pre-upgrade ``flight_profiles`` snapshot."""
    pass
