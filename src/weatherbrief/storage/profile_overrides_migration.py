"""Plan and apply the #1059 "overrides only" rewrite of ``flight_profiles``.

Shared by migration 125 and ``scripts/profile_overrides_dryrun.py`` so the
dry-run reports exactly what the migration writes. The per-profile rule lives
in :func:`weatherbrief.analysis.advisories.profile_sparsify.migrate_profile_settings`;
this module walks the table, groups the outcomes into a report and lists the
upcoming flights whose resolved settings change.

Raw SQL with named binds over the ``settings_json`` Text column (cf. 069 / 079):
dialect-agnostic (SQLite dev / MySQL prod), no ALTER.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

import sqlalchemy as sa


@dataclass
class ProfilePlan:
    profile_id: int
    template_key: str | None
    before: dict
    after: dict
    advisory_models: str | None
    pinned: list[str]
    keys_deleted: list[str]
    params_deleted: int

    @property
    def changed(self) -> bool:
        return self.before != self.after


@dataclass
class MigrationReport:
    plans: list[ProfilePlan] = field(default_factory=list)
    upcoming_flights: list[tuple[str, int]] = field(default_factory=list)  # (flight id, profile id)

    @property
    def changed(self) -> list[ProfilePlan]:
        return [p for p in self.plans if p.changed]

    def summary_lines(self) -> list[str]:
        kinds = Counter(p.advisory_models or "absent" for p in self.plans)
        deleted = Counter(k for p in self.plans for k in p.keys_deleted)
        # advisories.params.<id>.<key> counts under "advisories.params".
        pinned = Counter(".".join(k.split(".")[:2]) for p in self.plans for k in p.pinned)
        lines = [
            f"profiles: {len(self.plans)}, rewritten: {len(self.changed)}",
            "advisory_models: " + ", ".join(f"{k}={v}" for k, v in sorted(kinds.items())),
            "  deleted: equal / empty (no change), seed_subset (intended: now grades on every briefing model)",
            "  kept: custom_subset, other (review 'other' by hand)",
            "keys deleted (equal to template / code default): "
            + (", ".join(f"{k}={v}" for k, v in sorted(deleted.items())) or "none"),
            f"advisory params deleted: {sum(p.params_deleted for p in self.plans)}",
            "pinned (old value written back to keep the grade): "
            + (", ".join(f"{k}={v}" for k, v in sorted(pinned.items())) or "none"),
            f"upcoming flights on a seed_subset profile (grades change): {len(self.upcoming_flights)}",
        ]
        return lines

    def detail_lines(self) -> list[str]:
        out = []
        for p in self.plans:
            if p.advisory_models in ("seed_subset", "custom_subset", "other") or p.pinned:
                out.append(
                    f"profile {p.profile_id} [{p.template_key or '-'}]: advisory_models={p.advisory_models} "
                    f"pinned={','.join(p.pinned) or '-'}"
                )
        for flight_id, profile_id in self.upcoming_flights:
            out.append(f"upcoming flight {flight_id} (profile {profile_id}): advisories now on every briefing model")
        return out


def plan_profile_migration(conn, *, now: datetime | None = None) -> MigrationReport:
    """Compute the rewrite of every profile without writing anything."""
    from weatherbrief.analysis.advisories.profile_defaults import template_settings
    from weatherbrief.analysis.advisories.profile_sparsify import (
        build_param_defaults,
        migrate_profile_settings,
    )
    from weatherbrief.analysis.advisories.registry import get_catalog

    param_defaults = build_param_defaults(get_catalog())
    rows = conn.execute(
        sa.text("SELECT id, settings_json, system_template_key FROM flight_profiles")
    ).fetchall()

    report = MigrationReport()
    for row_id, raw, template_key in rows:
        try:
            before = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            continue  # unreadable: leave it alone
        if not isinstance(before, dict):
            continue
        outcome = migrate_profile_settings(before, template_settings(template_key), param_defaults)
        report.plans.append(ProfilePlan(
            profile_id=row_id,
            template_key=template_key,
            before=before,
            after=outcome.settings,
            advisory_models=outcome.advisory_models,
            pinned=outcome.pinned,
            keys_deleted=list(outcome.prune.keys_deleted),
            params_deleted=outcome.prune.params_deleted,
        ))

    converted = [p.profile_id for p in report.plans if p.advisory_models == "seed_subset"]
    if converted:
        now = now or datetime.now(timezone.utc)
        # Naive UTC, as TZDateTime stores it (time-alignment-audit.md).
        cutoff = now.astimezone(timezone.utc).replace(tzinfo=None)
        flights = conn.execute(
            sa.text(
                "SELECT id, profile_id FROM flights "
                "WHERE profile_id IN :ids AND departure_time >= :cutoff ORDER BY departure_time"
            ).bindparams(sa.bindparam("ids", expanding=True)),
            {"ids": converted, "cutoff": cutoff},
        ).fetchall()
        report.upcoming_flights = [(f_id, p_id) for f_id, p_id in flights]
    return report


def apply_profile_migration(conn, report: MigrationReport) -> int:
    """Write every changed profile; returns how many were written.

    ``updated_at`` is left alone: a system-driven rewrite, not a user edit.
    """
    n = 0
    for plan in report.changed:
        conn.execute(
            sa.text("UPDATE flight_profiles SET settings_json = :s WHERE id = :id"),
            {"s": json.dumps(plan.after), "id": plan.profile_id},
        )
        n += 1
    return n
