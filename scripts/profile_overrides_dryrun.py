#!/usr/bin/env python
"""Read-only dry-run of migration 124 (#1059): profiles store overrides only.

Runs the exact plan the migration applies (``storage/profile_overrides_migration``)
against a database WITHOUT writing anything, and prints the report: how
``advisory_models`` is classified (equal / seed_subset / custom_subset / other),
which keys are deleted, which values are pinned to keep a grade, and the
upcoming flights whose advisories will start grading on every briefing model.

Usage::

    python scripts/profile_overrides_dryrun.py                      # dev DB (DATABASE_URL)
    python scripts/profile_overrides_dryrun.py --db sqlite:////tmp/prod_profiles.db
    python scripts/profile_overrides_dryrun.py -v                   # per-profile lines
"""

from __future__ import annotations

import argparse
import os

import sqlalchemy as sa

from weatherbrief.storage.profile_overrides_migration import plan_profile_migration


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # Same resolution as alembic/env.py: DATABASE_URL, else the dev sqlite file.
    default_db = os.environ.get("DATABASE_URL") or f"sqlite:///{os.environ.get('DATA_DIR', 'data')}/flyfun.db"
    parser.add_argument("--db", default=default_db, help="SQLAlchemy DB URL")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    engine = sa.create_engine(args.db)
    with engine.connect() as conn:
        report = plan_profile_migration(conn)
    for line in report.summary_lines():
        print(line)
    if args.verbose:
        for line in report.detail_lines():
            print(line)


if __name__ == "__main__":
    main()
