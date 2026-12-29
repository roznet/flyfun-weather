"""Re-run route advisories from a pack's saved data and diff vs the baseline.

Concept: a corpus pack stores ``route_analyses.json`` (the derived per-point
analyses) + ``cross_section.json`` + ``elevation_profile.json``, which is enough
to re-evaluate *all* advisory logic with no re-fetch (see
``run_advisories_from_pack``). Comparing that re-run against the pack's saved
``route_advisories.json`` answers "did an advisory-code change move the rating
for this real briefing?".

Caveats (dev-only tooling):
* ``cross_section.json`` is stripped from prod packs at T1 retention (~30 days),
  so a faithful re-run only works on packs captured fresh.
* The saved manifest records ``aggregation`` + ``models``. Packs from #1059 on
  also carry ``resolved_settings.json`` (the profile's settings as the briefing
  was graded: enable map, params, grading methods), which the re-run reads, so
  a later profile edit does not leak into the diff. Older packs fall back to
  current defaults for params / methods — read their diff as a change detector.
* Airport conditions are recomputed from the pack's own route (``briefing.json``)
  and ``AIRPORTS_DB``. Without nav.db there are no runways, elevations or
  procedures, so the airport-condition advisories differ spuriously; they are
  flagged in the diff.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path

from weatherbrief.models import AdvisoryAggregation, RouteAdvisoriesManifest

logger = logging.getLogger(__name__)

# Advisories whose re-run needs nav.db (``AIRPORTS_DB``: runways, elevations,
# procedures); flagged so a diff consumer can discount them where it is unset.
# There the IFR card's availability axis (#863) is a data gap too, never a fake
# "no approach". Declared approaches (#510) live in the user DB, not the pack,
# so a declared field re-runs as undeclared.
#
# NB ``airport_conditions`` matches no registered advisory id — the airport
# category is flight_category / airport_wind / density_altitude / llws — so the
# first two are currently unflagged. Pre-existing.
_AIRPORT_CONDITION_ADVISORIES = {
    "airport_conditions", "density_altitude", "llws", "approach_feasibility",
    "departure_feasibility",
}


def load_saved_manifest(pack_dir: Path) -> RouteAdvisoriesManifest | None:
    """The pack's saved advisory baseline, or None if absent."""
    path = pack_dir / "route_advisories.json"
    if not path.exists():
        return None
    return RouteAdvisoriesManifest.model_validate_json(path.read_text(encoding="utf-8"))


def pack_profile_kwargs(pack_dir: Path) -> dict:
    """``run_advisories_from_pack`` kwargs from the pack's ``resolved_settings.json``.

    Empty for packs written before #1059 (no record): the re-run then uses the
    current defaults, as it always did. That fallback is logged, so a pack whose
    record failed to write is not silently graded with later defaults.
    """
    from weatherbrief.analysis.advisories import resolve_enabled_ids
    from weatherbrief.analysis.advisories.profile_defaults import read_resolved_settings

    record = read_resolved_settings(pack_dir)
    values = (record or {}).get("values")
    if not isinstance(values, dict):
        logger.warning(
            "%s: no resolved_settings.json, re-run grades with current defaults "
            "(expected only for packs before #1059)", pack_dir,
        )
        return {}
    adv = values.get("advisories") or {}
    enabled_map = adv.get("enabled")
    return {
        "advisory_enabled": enabled_map,
        "enabled_ids": resolve_enabled_ids(enabled_map),
        "user_params": adv.get("params") or None,
        "icing_method": values.get("icing_method"),
        "cloud_source": values.get("cloud_source"),
        "convective_method": values.get("convective_method"),
        "corridor_grading": bool(values.get("corridor_grading", False)),
    }


def _airports_db_path() -> str | None:
    """nav.db for the endpoint approach lookups, as the API reads it (#863)."""
    return os.environ.get("AIRPORTS_DB") or None


def _conditions_recompute(pack_dir: Path) -> Callable | None:
    """``airport_conditions_recompute`` callback from the pack's own route.

    Without it every airport axis replays as a data gap, including the IFR
    card's availability at both ends (#863). None when the pack has no route or
    there is no nav.db, as in a live refresh.
    """
    from weatherbrief.models import RouteConfig
    from weatherbrief.tasks import advise

    airports_db = _airports_db_path()
    path = pack_dir / "briefing.json"
    if not airports_db or not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8")).get("route")
    if not data:
        return None
    route = RouteConfig.model_validate(data)
    return lambda analyses, cross_sections, models: advise._compute_airport_conditions(
        analyses, cross_sections, models, route, airports_db,
    )


def rerun_manifest(
    pack_dir: Path, baseline: RouteAdvisoriesManifest | None
) -> RouteAdvisoriesManifest:
    """Recompute advisories from the pack's saved analyses without persisting.

    Reuses the baseline's aggregation + models + altitudes so the diff isolates
    the advisory logic rather than configuration. Raises RuntimeError if the
    pack lacks the artifacts needed to recompute (e.g. a T1-stripped pack with
    no ``cross_section.json``).
    """
    from weatherbrief.tasks.advise import run_advisories_from_pack

    # Pre-check the inputs the recompute needs. ``cross_section.json`` is stripped
    # from prod packs at T1 (~30 days), so stale packs can't be re-run — surface
    # that as a clean message rather than a deep traceback.
    missing = []
    if not (pack_dir / "route_analyses.json").exists():
        missing.append("route_analyses.json")
    if not (pack_dir / "cross_section.json").exists() and not (
        pack_dir / "cross_section.json.gz"
    ).exists():
        missing.append("cross_section.json")
    if missing:
        raise RuntimeError(
            f"missing {', '.join(missing)} (T1-stripped — pull this pack fresh)"
        )

    aggregation = (
        AdvisoryAggregation(baseline.aggregation)
        if baseline and baseline.aggregation
        else None
    )
    try:
        result = run_advisories_from_pack(
            pack_dir,
            cruise_altitude_ft=(baseline.cruise_altitude_ft or None) if baseline else None,
            flight_ceiling_ft=(baseline.flight_ceiling_ft or None) if baseline else None,
            advisory_models=(baseline.models or None) if baseline else None,
            aggregation=aggregation,
            # Grade the icing card for the aircraft the baseline was graded
            # for (#827). Pre-#827 baselines carry none: unknown, non-FIKI.
            equipage=baseline.aircraft if baseline else None,
            persist=False,
            airports_db_path=_airports_db_path(),
            airport_conditions_recompute=_conditions_recompute(pack_dir),
            **pack_profile_kwargs(pack_dir),
        )
    except Exception as exc:  # noqa: BLE001 — any failure becomes a clean 422
        raise RuntimeError(f"advisory re-run failed: {exc}") from exc
    if result.manifest is None:
        raise RuntimeError(result.error or "advisory re-run produced no manifest")
    return result.manifest


def diff_manifests(
    saved: RouteAdvisoriesManifest | None, candidate: RouteAdvisoriesManifest
) -> list[dict]:
    """Per-advisory changes between saved baseline and the re-run candidate.

    Returns a row per advisory whose aggregate status or any per-model status
    changed (or that appeared/disappeared). Each row:
    ``{advisory_id, saved, candidate, per_model_changes, airport_conditions_flag}``.
    """

    def by_id(m: RouteAdvisoriesManifest | None) -> dict:
        return {a.advisory_id: a for a in (m.advisories if m else [])}

    s_idx, c_idx = by_id(saved), by_id(candidate)
    changes: list[dict] = []
    for aid in sorted(set(s_idx) | set(c_idx)):
        s, c = s_idx.get(aid), c_idx.get(aid)
        s_agg = s.aggregate_status.value if s else None
        c_agg = c.aggregate_status.value if c else None

        def per_model(a):
            return {m.model: m.status.value for m in a.per_model} if a else {}

        s_pm, c_pm = per_model(s), per_model(c)
        pm_changes = {
            model: {"saved": s_pm.get(model), "candidate": c_pm.get(model)}
            for model in sorted(set(s_pm) | set(c_pm))
            if s_pm.get(model) != c_pm.get(model)
        }
        if s_agg == c_agg and not pm_changes:
            continue
        changes.append({
            "advisory_id": aid,
            "saved": s_agg,
            "candidate": c_agg,
            "per_model_changes": pm_changes,
            "airport_conditions_flag": aid in _AIRPORT_CONDITION_ADVISORIES,
        })
    return changes


def rerun_manifest_deep(
    pack_dir: Path, baseline: RouteAdvisoriesManifest | None
) -> RouteAdvisoriesManifest:
    """Like rerun_manifest but ALSO recomputes the soundings first.

    Use this when the code change is in the *sounding/analysis* layer
    (assess_convective_thermo etc.), not just the advisory evaluator — the saved
    route_analyses.json holds the OLD soundings, so a plain re-grade would show
    no diff. Works in a throwaway copy so the saved pack is never mutated.
    Needs cross_section + route_points.
    """
    import shutil
    import tempfile

    from weatherbrief.eval_workbench.situations import load_snapshot_from_pack
    from weatherbrief.tasks.advise import run_advisories_from_pack
    from weatherbrief.tasks.analyze import run_analysis_from_pack
    from weatherbrief.tasks.artifacts import save_route_analyses

    has_cs = (pack_dir / "cross_section.json").exists() or (
        pack_dir / "cross_section.json.gz"
    ).exists()
    if not has_cs or not (pack_dir / "route_points.json").exists():
        raise RuntimeError("missing cross_section / route_points (pull this pack fresh)")
    snap = load_snapshot_from_pack(pack_dir)
    if snap is None:
        raise RuntimeError("no snapshot")

    tmp = Path(tempfile.mkdtemp(prefix="rerun_deep_"))
    try:
        dst = tmp / "pack"
        shutil.copytree(pack_dir, dst)
        # Recompute the soundings with current code AND write them back, because
        # ``run_advisories_from_pack`` below re-reads ``route_analyses.json`` off
        # disk. ``run_analysis_from_pack`` only *returns* the manifest — it
        # writes nothing — so for two years this call recomputed 4,000+ soundings
        # and threw every one away, and ``--deep`` reported "no change" for
        # exactly the sounding-layer changes it exists to validate (#578).
        analysis = run_analysis_from_pack(dst, snap.route, snap.departure_time)
        if analysis.route_analyses_manifest is None:
            raise RuntimeError("deep re-run recomputed no analyses")
        # No sidecar: nothing downstream of here reads it, and it costs a gzip
        # of every profile in the pack.
        save_route_analyses(dst, analysis.route_analyses_manifest, sidecar=False)
        aggregation = (
            AdvisoryAggregation(baseline.aggregation)
            if baseline and baseline.aggregation
            else None
        )
        result = run_advisories_from_pack(
            dst,
            cruise_altitude_ft=(baseline.cruise_altitude_ft or None) if baseline else None,
            flight_ceiling_ft=(baseline.flight_ceiling_ft or None) if baseline else None,
            advisory_models=(baseline.models or None) if baseline else None,
            aggregation=aggregation,
            # Grade the icing card for the aircraft the baseline was graded
            # for (#827). Pre-#827 baselines carry none: unknown, non-FIKI.
            equipage=baseline.aircraft if baseline else None,
            persist=False,
            airports_db_path=_airports_db_path(),
            airport_conditions_recompute=_conditions_recompute(pack_dir),
            **pack_profile_kwargs(pack_dir),
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if result.manifest is None:
        raise RuntimeError(result.error or "deep re-run produced no manifest")
    return result.manifest


def rerun_diff(
    pack_dir: Path, deep: bool = False, check_invariants: bool = False
) -> dict:
    """Full re-run + diff for one pack. Returns a JSON-serialisable summary.

    ``deep=True`` recomputes the soundings first (for sounding/analysis-layer
    changes); otherwise only the advisory evaluators are re-run.

    ``check_invariants=True`` also runs the published-extent invariants
    (``analysis/advisories/invariants.py``) over the re-run manifest and counts
    the aggregates that mask a flagged model. A diff answers "did this change
    move a rating?"; the invariants answer "is what we publish self-consistent
    at all?" — and only real packs carry the geometry that breaks it (#578).
    """
    from weatherbrief.analysis.advisories import invariants

    saved = load_saved_manifest(pack_dir)
    candidate = (
        rerun_manifest_deep(pack_dir, saved) if deep else rerun_manifest(pack_dir, saved)
    )
    changes = diff_manifests(saved, candidate)
    out = {
        "had_baseline": saved is not None,
        "changed_count": len(changes),
        "changes": changes,
    }
    if check_invariants:
        out["invariant_violations"] = [
            str(v) for v in invariants.check_manifest(candidate)
        ]
        out["masked_flagged"] = [
            f"{advisory_id}/{m.model} {m.status.value} at {m.affected_pct}%"
            for advisory_id, m in invariants.masked_pairs(candidate.advisories)
        ]
    return out
