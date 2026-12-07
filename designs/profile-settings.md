# Profile settings: live defaults (#1059)

A flight profile stores **only what the pilot deliberately overrode**. Everything
else follows a default that can move later and reach every profile that never
overrode it. Builds on #402/#403 (sparse advisory params + engine methods), which
did this for three keys; #1059 extends it to every key and makes the template a
live link.

## One resolver, three layers

`analysis/advisories/profile_defaults.py::resolve_profile_settings(stored, template_key)
-> ResolvedSettings` (`values` dict in the stored shape, `sources` per key). Later wins:

1. **code defaults**: `code_defaults()`: altitudes 8000 / 18000, `flight_rules`
   `vfr_ifr`, `models` = the `MODEL_ENDPOINTS` slots flagged `default`, GRAMET / AI
   digest / alternates on, front detection and icing enhance off, `digest_guidance`
   `balanced` (pinned by a test to `llm_config.DEFAULT_GUIDANCE`), the engine methods
   (`engine_methods.ENGINE_METHOD_DEFAULTS`), aggregation `majority`. Advisory params
   still default to the catalog, merged by `evaluate_all`.
2. **template**: `configs/system_profiles.json` entry of `system_template_key`. Lists
   only what differs from the code defaults; never `advisory_models`. Profiles with no
   template skip the layer.
3. **stored overrides**: `settings_json`.

Two keys break "later wins":

- **`advisory_models`** has no default. Absent = advisories grade on every briefing
  model (`tasks/advise._compute_advisory_model_names`). Present = the settings toggle
  "Use a different set of models for advisories" is on; stored even when equal to
  `models`, never pruned. No separate flag. The settings page refuses to save the
  toggle on with no box ticked (that would encode `null` and reload with it off).
- **`advisories.enabled`** comes from the stored profile only (out of scope for the
  live link: `fronts: false` equals the catalog default yet is an opt-out, #402).
  Seeding / reset copy the template's enable map once (`template_seed_settings`).

Readers: `api/profiles.load_profile_context` / `load_profile_settings` return the
**resolved** dict, so every pipeline reader (refresh `_prepare_refresh`, advisory
recalc / preview / timing scan via `_load_advisory_profile`, GRAMET gate, flight
warm, trip digest gate, flight create / profile switch altitudes) sees the same
values. `storage/aircraft._default_profile_settings` resolves too (placeholder
`is_ifr` reads `flight_rules`, which a seeded VFR Only profile no longer stores).
Do not read `settings_json` directly for a setting; go through the resolver.

## API

`ProfileResponse.settings` is the **resolved** view; `overrides` is what is stored.
Kept that way round on purpose: released iOS / Android builds read the flight-form
altitudes and the wizard's flight rules from `settings`, and a seeded profile no
longer stores them. `GET /system-templates` returns each template resolved over the
code defaults.

Writes prune on the server (`api/profiles._prune_to_overrides` →
`profile_sparsify.prune_settings`): any value equal to the resolved template or code
default is dropped, advisory params against the template's value else the catalog's.
POST prunes against code defaults (no template). PUT keeps the omit / null-deletes /
replace merge, then prunes. Duplicate writes the source's template layer into the
copy (`materialize_template`), because the copy has no template link. Reset stores
the template's enable map only. The admin template PUT prunes the template against
the code defaults and drops `advisory_models`.

The web settings page sends every form value; the server decides what is a default.
It no longer prunes advisory params client-side: pruning against the catalog alone
dropped a value the pilot set back to the catalog default under a template that
differs. `pruneEngineMethod` stays (harmless: the server would prune the same).

## Resolved settings per briefing

`_prepare_refresh` writes `resolved_settings.json` into each pack
(`write_resolved_settings`): `values`, `sources`, `profile_id`, `template_key`,
`template_hash` (sha256/16 of the templates file), `code_commit` (`WB_GIT_COMMIT`,
else `git rev-parse`, else null: the Docker image carries no `.git`), `written_at`,
and `written_by`: `refresh`, or `recalculate_advisories` when a persisting advisory
recalc rewrites it (it re-grades `route_advisories.json` with the current profile,
while the pack's cross-section and digest keep the refresh's settings). Old
briefings are not re-graded. A failed write never fails a refresh but logs at error
level. `eval_workbench/rerun.pack_profile_kwargs` feeds the record's enable map,
params and engine methods to reruns, and logs a warning when a pack has no record
(expected only for packs before #1059) instead of silently using current defaults.

## Migration 125

`storage/profile_overrides_migration.py` (shared with
`scripts/profile_overrides_dryrun.py`), per-profile rule
`profile_sparsify.migrate_profile_settings`:

- `advisory_models` deleted when it equals `models` as a set, is empty, or is the old
  seed `gfs, ecmwf, icon` under a wider `models` (**the intended grading change**,
  feedback #228: UKV / AROME start grading). Custom subsets and "other" are kept.
- Everything else equal to the resolved template / code default is pruned.
- **Pinning**: before #1059 nothing read the template layer, so a key a profile did
  not store resolved to the code default. Where the template would now change that,
  the old value is written back. This is what keeps every other profile's grades
  identical; pinned values are reported. A pinned value is an override like any other.
- Dry-run: `SPARSIFY_DRY_RUN=1` (rolls back the whole `alembic upgrade`) or the
  read-only script. Snapshot `flight_profiles` first; downgrade is a no-op.
- Runs after 124 (`cost_ledger.reference_id` → 256, flyfun-common 0.6.14). On a
  database still at 123, `alembic upgrade 124` first, so 125 is the sole pending
  revision when `SPARSIFY_DRY_RUN=1` aborts the invocation.

## Gotchas

- Model lists compare as sets when pruning: order never changed what is fetched.
- The VFR Only template's params use pre-#571 names (`bkn_pct_amber`, `imc_pct_amber`,
  …) that the catalog no longer declares, so they are not read by any evaluator.
  Renaming them now would change every untouched VFR Only profile's grades: a
  deliberate decision, not a cleanup.
- A template edit now reaches existing profiles at their next refresh; old packs keep
  their `resolved_settings.json`.
