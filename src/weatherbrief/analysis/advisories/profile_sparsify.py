"""Server-side sparsify of stored profile settings (#405 / #402 slice 2).

The Python sibling of ``web/ts/helpers/profile-sparsify.ts``. Both implement the
same rule so the client's save path and the one-time backfill migration converge
on an identical stored shape: **persist only what differs from the default.**

Absence resolves to the same default at grading time — advisory params via
``evaluate_all``'s ``{**catalog_defaults, **user_params}`` merge, engine methods
via :data:`ENGINE_METHOD_DEFAULTS` — so pruning a value equal to its default is
lossless for grading and lets an already-dense profile shrink.

Three things are swept, and **nothing else is touched**:

1. **Advisory params** (``advisories.params[id][key]``): a stored param is
   dropped only when the catalog declares a default for that exact ``id:key``
   *and* the stored value equals it. A param with no catalog default (unknown /
   legacy key) is kept — we never delete a value we cannot prove is a default.
2. **Legacy ``cloud_method``** (pre-#410 fused ``<style>_<source>`` key): reduced
   to its bare source. NWP (the default) → the key is dropped (absence follows
   the default); DD (**not** the default) → rewritten to the canonical
   ``cloud_source: "dd"`` so the DD grade is preserved exactly. Either way the
   fused key is removed, which is what lets the #410 read-path fallback be
   deleted.
3. **Engine methods** (``icing_method`` / ``cloud_source`` / ``convective_method``):
   dropped when equal to :data:`ENGINE_METHOD_DEFAULTS`; a differing value is a
   deliberate override and is kept.

**``advisories.enabled`` is never touched** (#402): ``fronts`` declares
``default_enabled=False`` yet is injected by default when the
``auto_front_detection`` artifact exists, so an explicit ``fronts: false`` is a
real opt-out that a naive "equals default" rule would wrongly delete. Enable
flags are already centrally switchable via ``resolve_enabled_ids`` and stay out
of the sparsify entirely.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from weatherbrief.analysis.advisories.engine_methods import (
    ENGINE_METHOD_DEFAULTS,
    legacy_cloud_source,
)

if TYPE_CHECKING:
    from weatherbrief.models.advisories import AdvisoryCatalogEntry


@dataclass
class SparsifyStats:
    """Per-profile blast radius, summed by the migration for its dry-run report."""

    params_deleted: int = 0
    engine_deleted: int = 0
    cloud_method_dropped: int = 0  # legacy NWP/redundant key removed outright
    cloud_method_rewritten: int = 0  # legacy DD key canonicalized to cloud_source

    @property
    def touched(self) -> bool:
        return bool(
            self.params_deleted
            or self.engine_deleted
            or self.cloud_method_dropped
            or self.cloud_method_rewritten
        )


def build_param_defaults(
    catalog: list[AdvisoryCatalogEntry],
) -> dict[tuple[str, str], float]:
    """Lookup of catalog default keyed ``(advisory_id, param_key)``.

    ``catalog`` is the live ``get_catalog()`` list — imported at migration time
    (never snapshotted as a literal) so a default that moves between merge and
    deploy cannot silently turn the backfill from a no-op into a data change.
    """
    out: dict[tuple[str, str], float] = {}
    for entry in catalog:
        for p in entry.parameters:
            out[(entry.id, p.key)] = p.default
    return out


def sparsify_settings(
    settings: dict,
    param_defaults: dict[tuple[str, str], float],
) -> tuple[dict, SparsifyStats]:
    """Return a sparsified copy of ``settings`` plus a :class:`SparsifyStats`.

    Legacy (#405): kept for migration 079 and ``scripts/sparsify_profiles_dryrun.py``,
    which must keep replaying exactly what they did. It prunes against the catalog
    and code defaults only; live saves and migration 125 use :func:`prune_settings`,
    which prunes against the profile's resolved template. Don't call it from new code.

    Pure — the input dict is never mutated (the byte-identical test relies on
    comparing the original against the sparsified copy). Order matters: the
    legacy ``cloud_method`` sweep runs *before* the engine-method prune so a
    rewritten ``cloud_source: "dd"`` (an override) survives while a redundant
    ``cloud_source: "nwp"`` (the default) is then dropped.
    """
    out = copy.deepcopy(settings)
    stats = SparsifyStats()

    # 1. Advisory params equal to the catalog default.
    adv = out.get("advisories")
    if isinstance(adv, dict) and isinstance(adv.get("params"), dict):
        pruned: dict[str, dict] = {}
        for adv_id, params in adv["params"].items():
            if not isinstance(params, dict):
                pruned[adv_id] = params
                continue
            kept: dict[str, float] = {}
            for key, val in params.items():
                dflt = param_defaults.get((adv_id, key))
                if dflt is not None and val == dflt:
                    stats.params_deleted += 1
                    continue  # equals default → prune
                kept[key] = val
            if kept:
                pruned[adv_id] = kept
        adv["params"] = pruned

    # 2. Legacy fused ``cloud_method`` → canonical ``cloud_source`` (or dropped).
    if "cloud_method" in out:
        legacy = out.pop("cloud_method")
        if "cloud_source" in out:
            # New key already present and authoritative → the legacy key is
            # redundant regardless of its value.
            stats.cloud_method_dropped += 1
        else:
            source = legacy_cloud_source(legacy)
            if source is not None and source != ENGINE_METHOD_DEFAULTS["cloud_source"]:
                out["cloud_source"] = source  # DD: preserve the override
                stats.cloud_method_rewritten += 1
            else:
                # NWP (the default) or unparseable → absence follows the default.
                stats.cloud_method_dropped += 1

    # 3. Engine methods equal to their declared default.
    for key, dflt in ENGINE_METHOD_DEFAULTS.items():
        if out.get(key) == dflt:
            out.pop(key, None)
            stats.engine_deleted += 1

    return out, stats


# ---------------------------------------------------------------------------
# #1059: prune against the resolved template + code defaults
# ---------------------------------------------------------------------------


@dataclass
class PruneStats:
    """What :func:`prune_settings` removed (and what the migration pinned)."""

    keys_deleted: list[str] = field(default_factory=list)
    params_deleted: int = 0
    aggregation_deleted: bool = False
    cloud_method_dropped: int = 0
    cloud_method_rewritten: int = 0

    @property
    def touched(self) -> bool:
        return bool(
            self.keys_deleted
            or self.params_deleted
            or self.aggregation_deleted
            or self.cloud_method_dropped
            or self.cloud_method_rewritten
        )


def prune_settings(
    settings: dict,
    template: dict | None,
    param_defaults: dict[tuple[str, str], float],
) -> tuple[dict, PruneStats]:
    """Drop every stored value equal to what the profile resolves to without it.

    The server-side rule behind POST / PUT and migration 125 (#1059). A value is
    a default when it equals the template's value for that key (template-linked
    profiles) or else the code default (:mod:`profile_defaults`); advisory params
    compare against the template's param, else the catalog default.

    Never touched: ``advisory_models`` (its presence *is* the settings toggle),
    ``advisories.enabled`` (#402), and keys with no declared default (unknown /
    ``interview`` / legacy keys) — we never delete a value we cannot prove is a
    default. Pure: ``settings`` is not mutated.
    """
    from weatherbrief.analysis.advisories.profile_defaults import (
        ADVISORY_AGGREGATION_DEFAULT,
        code_defaults,
        layer_default,
        values_equal,
    )

    tpl = template or {}
    out = copy.deepcopy(settings) if isinstance(settings, dict) else {}
    stats = PruneStats()

    # Legacy fused cloud_method → canonical cloud_source first (as in 079).
    if "cloud_method" in out:
        legacy = out.pop("cloud_method")
        if "cloud_source" in out:
            stats.cloud_method_dropped += 1
        else:
            source = legacy_cloud_source(legacy)
            if source is not None:
                out["cloud_source"] = source
                stats.cloud_method_rewritten += 1
            else:
                stats.cloud_method_dropped += 1

    for key in code_defaults():
        if key not in out:
            continue
        if out[key] is None or values_equal(key, out[key], layer_default(key, tpl)):
            out.pop(key)
            stats.keys_deleted.append(key)

    adv = out.get("advisories")
    if isinstance(adv, dict):
        tpl_adv = tpl.get("advisories") if isinstance(tpl.get("advisories"), dict) else {}
        agg_default = tpl_adv.get("aggregation") or ADVISORY_AGGREGATION_DEFAULT
        if "aggregation" in adv and (adv["aggregation"] is None or adv["aggregation"] == agg_default):
            adv.pop("aggregation")
            stats.aggregation_deleted = True
        tpl_params = tpl_adv.get("params") if isinstance(tpl_adv.get("params"), dict) else {}
        if isinstance(adv.get("params"), dict):
            pruned: dict[str, dict] = {}
            for adv_id, params in adv["params"].items():
                if not isinstance(params, dict):
                    pruned[adv_id] = params
                    continue
                tpl_slot = tpl_params.get(adv_id) if isinstance(tpl_params.get(adv_id), dict) else {}
                kept: dict = {}
                for key, val in params.items():
                    dflt = tpl_slot[key] if key in tpl_slot else param_defaults.get((adv_id, key))
                    if dflt is not None and val == dflt:
                        stats.params_deleted += 1
                        continue
                    kept[key] = val
                if kept:
                    pruned[adv_id] = kept
            if pruned:
                adv["params"] = pruned
            else:
                adv.pop("params")  # absence = every param at its default

    return out, stats


#: The models every template used to seed into ``advisory_models``. A stored
#: list equal to it, under a wider ``models``, is the accidental seed subset
#: of feedback #228 (#1059 decision 1).
SEED_ADVISORY_MODELS = frozenset({"gfs", "ecmwf", "icon"})


@dataclass
class MigrationOutcome:
    """Per-profile result of :func:`migrate_profile_settings` (migration 125)."""

    settings: dict
    prune: PruneStats
    #: ``equal`` / ``seed_subset`` / ``empty`` (deleted), ``custom_subset`` /
    #: ``other`` (kept), or None when absent.
    advisory_models: str | None = None
    #: Keys written back so the profile grades exactly as before (template
    #: values the old semantics never applied).
    pinned: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.prune.touched or bool(self.pinned) or self.advisory_models in (
            "equal", "seed_subset", "empty",
        )

    @property
    def grading_changes(self) -> bool:
        """Only the seed-subset conversion is meant to change what is graded."""
        return self.advisory_models == "seed_subset"


def migrate_profile_settings(
    stored: dict,
    template: dict | None,
    param_defaults: dict[tuple[str, str], float],
) -> MigrationOutcome:
    """Turn a stored profile into overrides only, keeping its grades (#1059).

    1. ``advisory_models``: deleted when it equals ``models`` (as a set) or is
       empty — no behaviour change; deleted when it is exactly the template seed
       ``gfs, ecmwf, icon`` under a wider ``models`` — the intended change;
       kept otherwise (custom subsets, and "other" for review by hand).
    2. :func:`prune_settings` against the template + code defaults.
    3. **Pin**: before #1059 nothing read the template layer, so any key the
       profile did not store resolved to the code default. Wherever the new
       resolution (with the template) would differ, write the old value back.
       This is what keeps every profile but the seed-subset ones byte-identical.
    """
    from weatherbrief.analysis.advisories.profile_defaults import (
        code_defaults,
        resolve_profile_settings,
        values_equal,
    )

    tpl = template or {}
    work = copy.deepcopy(stored) if isinstance(stored, dict) else {}
    old = resolve_profile_settings(stored, None, template={}).values

    kind: str | None = None
    if "advisory_models" in work:
        adv_models = work.get("advisory_models")
        models = old["models"]
        if not adv_models:
            kind = "empty"
        elif set(adv_models) == set(models):
            kind = "equal"
        elif set(adv_models) == SEED_ADVISORY_MODELS and set(adv_models) < set(models):
            kind = "seed_subset"
        elif set(adv_models) < set(models):
            kind = "custom_subset"
        else:
            kind = "other"
        if kind in ("empty", "equal", "seed_subset"):
            work.pop("advisory_models")

    new_settings, stats = prune_settings(work, tpl, param_defaults)

    pinned: list[str] = []
    new = resolve_profile_settings(new_settings, None, template=tpl).values
    for key in code_defaults():
        if not values_equal(key, new.get(key), old.get(key)):
            new_settings[key] = copy.deepcopy(old[key])
            pinned.append(key)
    old_adv, new_adv = old["advisories"], new["advisories"]
    if new_adv.get("aggregation") != old_adv.get("aggregation"):
        new_settings.setdefault("advisories", {})["aggregation"] = old_adv["aggregation"]
        pinned.append("advisories.aggregation")
    ids = set(old_adv.get("params", {})) | set(new_adv.get("params", {}))
    for adv_id in sorted(ids):
        o_slot = old_adv.get("params", {}).get(adv_id, {})
        n_slot = new_adv.get("params", {}).get(adv_id, {})
        for key in sorted(set(o_slot) | set(n_slot)):
            o_val = o_slot.get(key, param_defaults.get((adv_id, key)))
            n_val = n_slot.get(key, param_defaults.get((adv_id, key)))
            if o_val != n_val and o_val is not None:
                (new_settings.setdefault("advisories", {})
                 .setdefault("params", {})
                 .setdefault(adv_id, {}))[key] = o_val
                pinned.append(f"advisories.params.{adv_id}.{key}")

    return MigrationOutcome(settings=new_settings, prune=stats, advisory_models=kind, pinned=pinned)
