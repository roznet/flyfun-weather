> **Frozen record, 2027-01-01.** The complete text of the decision log before it was shortened. The rules in force are in
> [meteorology-decisions.md](../meteorology-decisions.md), under the same section numbers. Statuses here may be out of date.

# Meteorology Design Decisions

Decisions around weather signal interpretation that have meaningful meteorological
trade-offs. Written so that a domain expert can review the reasoning and suggest
improvements.

---

## 1. Ceiling derivation: DD vs NWP-adjusted cloud layers

**Date:** 2026-04-01
**Status:** **Superseded 2026-08-16 — see "Revision" at the end of this section.**
The ceiling now follows the resolved cloud source (NWP when the model has a native
one, DD otherwise) instead of always being DD-derived.
**Context:** Discovered via an inconsistency bug where the advisory showed LIFR/IFR
at an airport while the cross-section showed nearly clear skies at the same location.

### Background

The system computes ceiling from two independent sources, then takes the lower
(more conservative):

1. **Sounding-derived ceiling** — analyse the vertical temperature/dewpoint
   profile from the NWP model output. Where the dewpoint depression is small
   enough, flag a cloud layer with a coverage category (FEW/SCT/BKN/OVC).
   The lowest BKN or OVC base becomes the ceiling. When that layer starts at
   the first pressure level (surface), the Lifting Condensation Level (LCL)
   is used as a more physical cloud-base estimate.

2. **NWP cloud diagnostics ceiling** — some models (GFS, ICON) output their own
   cloud base/ceiling from their internal cloud parameterization. This is a
   direct model product, not derived from the profile.

The reconciled ceiling is `min(sounding_ceiling, nwp_ceiling)`.

### The cloud layer pipeline

The sounding analysis produces cloud layers in two stages:

1. **DD cloud layers** — pure dewpoint-depression detection from the vertical
   profile. Coverage (FEW/SCT/BKN/OVC) is assigned based on layer thickness,
   dewpoint depression magnitude, and number of consecutive saturated levels.

2. **NWP-adjusted cloud layers** — the DD layers are modified using the model's
   own bulk cloud cover percentages (`cloud_cover_low_pct`, `cloud_cover_mid_pct`,
   `cloud_cover_high_pct`). This adjustment can both *reduce* and *increase*
   coverage:
   - DD found BKN but model says 16% low cloud → downgraded to FEW
   - DD found SCT but model says 100% low cloud → upgraded to OVC

The cross-section visualization renders the NWP-adjusted layers. The advisory
ceiling uses the DD layers.

### The decision

**`sounding_ceiling_ft` is computed from DD cloud layers (stage 1), not
NWP-adjusted cloud layers (stage 2).**

### Reasoning

1. **Signal independence** — `reconcile_ceiling = min(sounding, nwp)` is designed
   to compare two independent estimates. If the sounding estimate already
   incorporates NWP cloud percentages, the NWP signal is double-counted: once
   in the sounding ceiling (via coverage adjustment), once in the NWP diagnostic
   ceiling. This can produce phantom ceilings that neither pure source supports.

2. **Observed artifact** — in the triggering case (EFNU→EEKE, 2026-04-02), GFS
   at EEKE demonstrated this problem:
   - DD detected SCT at 374ft (not enough moisture for BKN)
   - NWP `cloud_cover_low_pct` = 100% → coverage upgraded to OVC
   - LCL correction applied → ceiling = 1555ft (MVFR)
   - NWP diagnostic ceiling = 6348ft
   - Reconciled = min(1555, 6348) = 1555ft
   - This 1555ft ceiling was a hybrid artifact: DD alone would give 3179ft
     (BKN higher up), NWP alone would give 6348ft. Neither source predicted
     a 1555ft ceiling.

3. **Consistency** — the airport conditions code (`_ceiling_from_sounding()`)
   already used DD cloud layers for its fallback path. Having `sounding_ceiling_ft`
   use the NWP-adjusted version created a divergence where the same sounding
   could report different ceilings depending on code path.

4. **Serialization integrity** — DD cloud layers were not serialized to JSON
   (excluded to save space). On reload, they were reconstructed from the
   NWP-adjusted layers, losing the original DD coverage. This meant
   advisory results could change after a save/load cycle.

### What we decided against

**Using NWP-adjusted cloud layers for `sounding_ceiling_ft`** (the previous
behaviour).

Arguments that favoured this approach:

1. **Implicit false-alarm suppression** — for ECMWF, which lacks NWP cloud
   diagnostic output in our pipeline, there is no second estimate to reconcile
   with. The NWP cloud percentage adjustment was the only check on DD
   over-prediction. In the triggering case, ECMWF at EEKE had:
   - DD: BKN at 364ft (moist boundary layer)
   - `cloud_cover_low_pct` = 16% → NWP adjustment downgraded to FEW
   - Old behaviour: no BKN/OVC → `sounding_ceiling_ft` = None → VFR
   - New behaviour: BKN at 364ft → LCL correction → 920ft → IFR
   - If the 16% cloud cover is correct, the old result (VFR) was closer to
     reality and the new result (IFR) is a false alarm.

2. **More conservative in some cases** — the signal mixing could produce lower
   ceilings than either pure source (as in the GFS 1555ft case), which
   happened to be the cautious choice.

3. **DD over-prediction is a known issue** — a small dewpoint depression can
   reflect stable moist air that is not lifting to form cloud, or where
   turbulent mixing suppresses condensation. The model's cloud parameterization
   accounts for subgrid processes that a simple saturation diagnostic does not.

### Why we chose DD anyway

The old behaviour was accidental — it was conservative in some cases (ECMWF)
but created phantom ceilings in others (GFS). The conservatism was a side effect
of signal mixing, not a deliberate design choice. Better to have clean, predictable
logic and address the gaps explicitly:

- **ECMWF gap**: pending access to ECMWF full-precision GRIB data, which would
  provide cloud diagnostic ceiling as a proper second estimate.
- **Potential enhancement**: use `cloud_cover_low_pct` as an explicit third signal
  in `reconcile_ceiling()` rather than baking it into the sounding estimate.
  For example, if `cloud_cover_low_pct > 80%` and DD found any cloud near the
  surface (even SCT/FEW), that could inform the ceiling independently.

### Real-world validation needed

The triggering flight is EFNU→EEKE on 2026-04-02. Comparing METARs at EEKE
against the model predictions would ground-truth which approach was closer to
reality. Key questions:

- Did EEKE actually have low ceilings around 11Z? (DD prediction)
- Or was it clear/scattered as ECMWF's cloud scheme suggested?
- Did GFS's 100% low cloud verify, or was it a model bias?

### Files changed

- `src/weatherbrief/analysis/sounding/__init__.py` — `sounding_ceiling_ft`
  now computed from `dd_cloud_layers`
- `src/weatherbrief/tasks/artifacts.py` — `dd_cloud_layers` and
  `icing_ogimet_dd_zones` now serialized to `route_analyses.json`
- `src/weatherbrief/models/analysis.py` — comment update reflecting
  serialization change

### Revision 2026-08-16 — the ceiling follows the resolved cloud source

**Status:** Implemented. **Supersedes the 2026-04-01 decision above.**

**Trigger.** A pilot thumbs-downed the EGKB→EGJB briefing of 2026-08-16 (RED VFR
Feasibility, "overcast below 650 ft at Guernsey") on a day that was CAVOK. The
trace is the same failure this section's own "What we decided against" §1
predicted and left unvalidated — only worse, because the destination was graded
IFR off a deck **no model reported**:

| Evidence at EGJB, 17Z | ECMWF | ICON |
|---|---|---|
| GRIB low cloud cover | 0.0 % | 58.6 % |
| Model 3D cloud fraction @1000 hPa | 0.0 % | 17.3 % (FEW) |
| Model's own ceiling diagnostic | none | 4,577 ft |
| DD deck → published ceiling | BKN 503–632 ft → **666 ft, IFR** | OVC 509–562 ft → **344 ft, LIFR** |

The entire signal came from **one level** — 1000 hPa, the lowest in the dataset,
~170 ft AGL — with a dewpoint depression of 0.8–1.6 °C. Every level above was
DD 3–8 °C. A 53–130 ft thick "overcast" is not a deck; it is threshold-crossing
interpolation around a single moist sample in a marine boundary layer. EGJB
itself reported **CAVOK at 17/16 (DD 1 °C)** at 03:50Z that night — feed those
numbers to `_classify_coverage` and it returns OVC.

**The bug underneath the decision.** `cloud_source` has defaulted to `"nwp"`
since #403 (`ENGINE_METHOD_DEFAULTS`), and `_resolve_analyses` correctly swaps
`cloud_layers` to the model-native set. But `indices.sounding_ceiling_ft` is
derived from `cloud_layers` at *analysis* time and was never re-pointed when the
slot swapped, and `_ceiling_from_sounding` pinned its fallback to
`dd_cloud_layers` outright. So the ceiling graded on DD **whatever the profile
asked for** — verified on the real pack: `cloud_source="nwp"` empties ECMWF's low
layers and still published 666 ft.

**What changed.**

- `ThermodynamicIndices` gains `dd_sounding_ceiling_ft` / `nwp_sounding_ceiling_ft`,
  stamped in `analyze_sounding`. They must be computed there, not at resolve time:
  the LCL floor needs `derived_levels`, which the pack does not serialize.
- `_resolve_analyses` re-points `sounding_ceiling_ft` at the slot it selected,
  recomputing from the layers for packs written before those fields existed
  (never erasing a ceiling on `None`).
- `_ceiling_from_sounding` reads the active slot instead of `dd_cloud_layers`.

Effect on the triggering pack: all three models → VFR at EGJB, `flight_category`
and `vfr_feasibility` → GREEN.

**The D-0 observation comparison resolves too.** `run_observation_comparison`
takes a `cloud_source` and resolves the analyses it is handed — the live pipeline
passes `options.cloud_source`, the realtime-refresh endpoint the flight profile's.
Callers hand it *unresolved* analyses (`analysis_result.route_analyses`, or a
reloaded `route_analyses.json`) and `_resolve_analyses` copies rather than
mutating, so without this the METAR-vs-model panel kept grading on DD while the
advisory beside it graded on NWP: one briefing could show a VFR headline next to
a "model says IFR, conflicting" comparison for the same airport and hour. Both
review bots on PR #559 found this independently.

**`_SoundingProxy` has to track the attribute surface.** The scoring path is fed
a duck-typed stand-in (`standalone_verification.py`), not a real
`SoundingAnalysis`, so it must carry every attribute that path reads. Moving
`_ceiling_from_sounding` onto the active slot made it raise `AttributeError` on
every clear-sky snapshot row until the proxy gained `cloud_layers`. Duck-typing
against a model that keeps growing is fragile by construction — worth replacing
with a narrow explicit interface when that path is next touched.

**What we knowingly gave up.** The 2026-04-01 rationale was *signal independence*
— `reconcile_ceiling = min(sounding, nwp)` combining two independent estimates.
With the sounding estimate now NWP-derived, for ICON/ECMWF both sides come from
the same family and the reconciliation collapses toward one source. That was
accepted deliberately: an independent second estimate is only worth having if it
is *informative*, and a DD deck that contradicts every native cloud product the
model publishes is noise, not signal.

**The precondition this section named is now met.** It deferred the revisit
"pending access to ECMWF full-precision GRIB data, which would provide cloud
diagnostic ceiling as a proper second estimate" — live since 2026-04-20.

**Residual limits, deliberately not addressed here.**

- The GRIB enrichment window is narrow (in the triggering pack: ECMWF from 13Z,
  ICON/GFS from 16Z). Outside it `nwp_cloud_layers is None` and DD is still the
  only source, so this policy is not uniform across a day.
- Neither method caught the *real* fog at EGJB that morning (06:20–08:20Z,
  `BKN000/001`, 550 m): DD produced a token SCT at 07Z, NWP had no data at all.
  Preferring NWP loses nothing there — but it gains nothing either, so
  under-forecast low stratus remains an open exposure.
- `dd_nwp_agreement` (written, default-disabled) is the natural place to surface
  DD-vs-NWP divergence as a "model struggling" signal instead of a silent override.
- **The verification/forecast-map surface is now the only one still grading on DD.**
  `snapshot_fields.py` reads `indices.sounding_ceiling_ft` straight off
  `analyze_sounding`, and its callers (`standalone_verification`,
  `decode_worker`) never run `_resolve_analyses` — there is no user profile in
  that path. Aligning it would move the verification baseline and break
  comparability with stored history, so it needs its own decision rather than
  riding along with this one.


### Revision 2026-09-27 — the LCL is not a ceiling on the alternates / forecast-map path

**Status:** Implemented.

**Trigger.** KSEA→KSFO briefing for 2026-09-24: the alternates card graded the
KSFO destination **IFR, ceiling 767 ft** while the arrival card showed VFR for
every pack model. ECMWF at KSFO, 11Z, forecast no cloud at all (0 % low/mid/high,
no NWP ceiling, no cloud base) with a surface T/Td spread of 1.92 °C.

**The bug.** `airport_consensus.best_ceiling` (shared by the alternates stage and
the forecast map) ended its fallback chain on `lcl_ft` — the Espy surface
approximation `400 × (T2m − Td2m)`. With every cloud rung empty it returned
400 × 1.918 = 767.2 ft, so a clear-sky model voted IFR. On a three-way model
split, majority mode's worst-category tiebreak then made that the consensus.
`reconcile_ceiling` (the arrival-card path) never had this rung, so the two
surfaces the alternates design pins as identical disagreed.

**Decision.** Drop the `lcl_ft` rung: with no sounding/NWP ceiling and no cloud
base, `best_ceiling` returns `None` (no ceiling → VFR), matching
`reconcile_ceiling`. A lifted-parcel condensation height says where cloud *would*
form if surface air were lifted; it is not a forecast of a deck, and in a moist
marine boundary layer the spread is routinely 1–2 °C under a clear sky.

**Validation (Tier A, verification Parquet archive, 2026-08-09 → 08-31, Europe).**
212,457 watchlist snapshot rows reached the LCL rung; on 70,165 (33 %) it changed
the category, i.e. graded MVFR/IFR/LIFR off the spread alone. Against the nearest
METAR within ±30 min (66,327 rows, 18,197 airport-hours, 615 airports) the
airport was actually **VFR 95.6 %** of the time (ECMWF 95.9 %, ICON 94.7 %, GFS
91.6 %). Even the most favourable slices stay mostly VFR — spread < 1 °C 88.9 %,
low cloud > 50 % 82.1 %, D-0 97.1 % — so no gated LCL rule is worth keeping. The
cost: of the 4,265 LCL-rung rows where METAR was sub-VFR, the old rung flagged
69 % and the new chain 1.7 % — but those hits came with ~64 k false alarms (a
~4 % hit rate among its alarms, about twice the base rate: weak skill,
not a usable ceiling). The triggering case confirms it: KSFO 24/09 09–13Z was
`10SM FEW200 16/12` throughout. Script: `scratch/lcl-ceiling-validation/lcl_flip.py`
(gitignored).

**Scope.** `lcl_ft` stays on the snapshot row — verification scoring still
records `lcl_delta_ft` against observed ceilings. Verification grading does not
use `best_ceiling`, so stored history is unaffected. The forecast map changes
along with alternates (clear-sky airports with a small spread go from
MVFR/IFR to VFR); purge the `forecast_map:*` response cache after deploy.

---

## 2. Ogimet icing zone width: convective contribution at moderate CAPE

**Date:** 2026-04-26
**Status:** Documented as-is (no algorithm change)
**Context:** Pilot review of an LFLW→LEHC briefing flagged Ogimet icing zones
extending ~8500 ft (10000–18580 ft for ECMWF), much wider than what GRAMET
displays for the same conditions. Investigated to confirm the calculation is
correct.

### Background

The Ogimet icing index has two components, blended by CAPE:

```
raw = layered_frac · layered_index(T) + convective_frac · convective_index(T, ρv)
```

- `_compute_layered_index` (icing.py:70): parabola peaking at −7 °C, returns 0
  outside −14 °C ≤ T ≤ 0 °C.
- `_compute_convective_index` (icing.py:78): vapor-density-driven term,
  returns 0 outside −20 °C ≤ T ≤ 0 °C, requires moisture decrease from
  cloud base (`vapor_density_base − vapor_density > 0`).
- `_cape_to_cloud_split` (icing.py:100):
  - CAPE < 100  → layered=1.0, convective=0.0
  - CAPE < 500  → 0.8 / 0.2
  - CAPE < 1500 → **0.5 / 0.5**
  - else        → 0.2 / 0.8

The investigation case: CAPE = 509.6 J/kg → layered/convective split = 0.5/0.5.
At 500 hPa (T = −17.1 °C), `layered_index = 0` (out of the −14..0 range), but
`convective_index > 0` (moisture differential is positive, T = −17 °C is
within the −20..0 convective window). Half-weighted, the level is admitted to
the icing zone, pushing the top from 14012 ft (last layered-eligible level) to
18580 ft. **+4500 ft of zone width entirely from the convective term firing
on a stratiform-looking sounding.**

### Method comparison on the same flight (LFLW, ECMWF, 2026-04-26)

| Method | Width | Convective gate |
|---|---|---|
| Ogimet-DD | 8554 ft | Always on at CAPE > 100 — **no cloud-type or coverage gate** |
| Ogimet-NWP | 8554 ft | Same as DD |
| IENG | 3986 ft | Gated by `nwp_cloud_diagnostics.convective_cover_pct`. ECMWF often has this null → IENG falls back to layered-only |
| SFIP "full" | 8554 ft | Gated by per-level CLW > 0. Model says supercooled liquid is present at −17 °C → level qualifies. |

So three distinct visual widths fall out of three different convective gates,
all algorithmically correct for their respective definitions.

### Decision

**Keep Ogimet (DD and NWP) as-is.** The convective contribution at moderate
CAPE is part of the standard Ogimet formulation as we found it in the
literature; changing it muddies the algorithm provenance. Pilots who want
the narrower view can switch the icing method to IENG or SFIP-proxy in the
cross-section, both of which gate convective contribution more tightly.

### Implications

- **Ogimet zones can extend ~4500 ft above the layered (−14..0) range** when
  CAPE > 100 and there's a moisture gradient through the cloud. This will
  feel "wide" compared to commercial products like GRAMET that likely either
  (a) don't include a convective term, (b) require explicit convective cloud
  presence, or (c) cap the icing band at a narrower T range (e.g. −15..−2 °C).
- **Method-to-method variance is genuine signal**, not bug — the spread from
  3986 ft (IENG) to 8554 ft (Ogimet, SFIP-full) at the same waypoint reflects
  three different definitions of "is there icing here." The user-facing
  takeaway is: pick a method whose conservatism matches the operational
  context.
- **Cross-section visual mismatch with GRAMET is expected.** GRAMET is a
  black-box product with proprietary criteria; we shouldn't be surprised if
  our conservative Ogimet bands look fatter.

### Tightening options (rejected for now)

If real-world validation later shows Ogimet over-predicts:

1. **Mirror IENG's convective gate in Ogimet**: only fire the convective
   component when `convective_cover_pct ≥ threshold` (e.g. 25 %). On flights
   without explicit convective cloud the diagnostic is often null, so this
   would degrade Ogimet to layered-only most of the time. Tightest available
   change.
2. **Tighten convective T range**: cap the convective contribution to a
   warmer band (e.g. −15..−2 °C instead of −20..0 °C). Half-step compromise.
3. **Lower convective weight at moderate CAPE**: change the
   `_cape_to_cloud_split` table so that 500 J/kg gets, say, 0.3 weight
   instead of 0.5. Less invasive than (1) or (2) but harder to defend
   meteorologically.

All three are calibration choices that need PIREP-based validation before
landing. For now we surface multiple methods and let the operator choose.

### Real-world validation needed

PIREPs at altitudes where Ogimet says icing but layered-only does not (e.g.
−15 to −20 °C in cloud) would tell us whether the convective extension is
catching real icing or false-alarming. If most PIREPs at those altitudes
are RIME-only and weak, we'd lean toward option (2). If they're MIXED or
absent, option (1) is justified.

### Files (no changes)

Algorithm code in `src/weatherbrief/analysis/sounding/icing.py` is unchanged.
This entry exists to document the decision so the next reviewer doesn't
re-investigate the same width and conclude it's a bug.

---

## 3. GFS cloud diagnostics: window-midpoint interp + RH/condensate gate

**Date:** 2026-05-13
**Status:** Implemented (issue #148, PR #149)
**Context:** Investigation of a 14:00 Z snapshot at pt11 of flight
`lfrq_ercoz_jsy_revtu_tujag_rudmo_egtf-2026-05-17` showed
`nwp_cloud_diagnostics.mid.cover_pct = 100%` at FL180–222 while every
instantaneous signal at the same point disagreed: Open-Meteo bulk
`cloud_cover_mid_pct` = 33 %, GFS pressure-level RH at 500–450 hPa = 11–26 %,
CLMR + ICMR = 0, and GRAMET showed no mid deck. The pilot saw a phantom
layer that no other source supported.

### Background

Two compounding effects in the GFS pgrb2 product:

1. **Averaged cloud cover past f0.** NCEP publishes the time-averaged form of
   LCDC/MCDC/HCDC for forecast hours > 0, and publishes the matching
   cloud-band PRES bottoms/tops and TMP cloud-top temperatures *only* in
   averaged form. Because the geometry has no instantaneous variant, the cover
   must use the averaged form too, so the two share the same statistical
   processing and temporal alignment (`gfs_idx.py: _PREFER_AVERAGED_PAIRS`);
   `decode.py: _CLOUD_DIAG_FIELD_MAP` maps both onto the same internal slots.

   **The averaging window resets at every multiple of 6 and grows to the next
   reset** — `0-1`, `0-2`, … `0-6`, then `6-7` … `6-12`, and so on — so
   `window_length = fhour - 6*((fhour-1)//6)`, i.e. 1–6 h depending on step
   position. Past f120 the 3-hourly output cadence makes the widths alternate
   3 / 6 (`120-123`, `120-126`, `126-129`, `126-132`), and that pattern holds
   to the end of the run (`174-180`, `234-240`, `378-384`).

   > **Corrected 2026-07-22 (#480).** This section previously described a
   > repeating 1/2/3-hour cycle capped at 3 h past f120. That model was an
   > assumption, never checked against NCEP metadata, and it was wrong. The
   > values above are read directly from live `.idx` files. The error made
   > `_gfs_window_length_hours` misplace window midpoints by up to 1.5 h.

2. **3-hourly cadence past f120.** GRIB enrichment snaps to native steps
   (… f120, f123, f126, f129 …). Gap hours between those steps used to
   inherit the preceding step's diagnostics via forward-fill.

For the pt11 case the chain was: f132 native step carries the average over
**06–12 Z** (window `126-132`, 100 % cover), forward-fill propagated that
value across 13:00 and 14:00 Z, the next native step f135 (window `132-135`
= 12–15 Z, 0 % cover) overwrote 15:00 Z. The 100 % at 14:00 Z was thus a
back-smear of a window that had ended two hours earlier.

Note the two neighbouring windows are **not** the same width — f132 spans 6 h
because the window resets at f132 (a multiple of 6), while f135 spans 3 h.
Midpoint spacing is therefore uneven, which is why the anchor has to be
computed from the real window rather than assumed. (The original write-up of
this incident said f132 covered 09–12 Z, following the incorrect uniform-3 h
model corrected above.)

ICON-EU and ECMWF publish instantaneous cloud cover and are not affected.

### The decision

Three coupled changes, GFS-only:

**A. Window-midpoint linear interpolation** (in
`src/weatherbrief/fetch/grib/fill.py`). When `gfs_init` is provided to
`propagate_all`, GFS cloud diagnostics are interpolated linearly between
native steps in **window-midpoint space** rather than forward-filled.
Each averaged native step's anchor sits at `step - window_length/2`. For
the pt11 case f135's midpoint is 13:30 Z, so 14:00 Z sits past it and
interpolates toward the next anchor's 0 % rather than holding f132's 100 %.

> **Extended 2026-07-26 (#481).** As first written, A only rewrote *gap*
> hours. Inside f120 GFS publishes hourly, so there are no gap hours and A
> was a complete no-op there — every native step still carried its window
> mean labelled at the window's END, a lag of half the window width that
> sawtooths through each 6-hour cycle (0.5 h at f001/f007, 3.0 h at
> f006/f012). Since #481 the averaged half — low/mid/high plus
> `NWP_CLOUD_DIAG_AVERAGED_SCALARS` — is resampled onto the hour grid at
> **every** hour, native steps included.
>
> **The knots are DISJOINT windows, not the published nested ones.** This is
> the part that is easy to get wrong, and the first cut of #481 did. Within a
> cycle the published windows share a start (`0-4`, `0-5`, `0-6`), so
> consecutive means are not independent samples and their midpoints are not
> evenly spaced: f001…f006 sit at 0.5–3.0 h, then the reset jumps the next
> knot to 6.5 h. Hours 4, 5 and 6 fall in that 3.5 h hole. Interpolating them
> across it ignores the very windows that cover them and drags them toward
> the *next* cycle's first value — which does not merely blur the field, it
> can invert it. With a deck arriving at the reset (published `0 %` for
> f001–f006, `100 %` from f007) it reported 28.6 / 57.1 / 85.7 % at
> f004/f005/f006 with an invented base: three hours of phantom overcast,
> where a published mean of 0 % over 0–6 h *proves* the cover is 0 across
> that whole span. Differencing the nested means first —
>
> ```
> mean(0-5)·5 and mean(0-6)·6  →  mean over (5, 6]  at midpoint 5.5
> ```
>
> recovers one disjoint window per anchor, evenly spaced at 0.5, 1.5, 2.5 …
> with no hole (`_deaveraged_anchor_knots`). It also sharpens the fix #481 is
> after: the published `mean(0-6)` lags its label by 3 h, the de-averaged
> `mean(5,6]` by 0.5 h. An anchor that is the **first of its cycle** has no
> earlier window to subtract and is left alone at `f - width/2` — f001/f007,
> and f123/f129 past f120 where the cadence turns 3-hourly.
>
> Three consequences worth stating:
>
> - The reported value at a native step is no longer any single published
>   NCEP number. That is the unavoidable price of A's own premise: a
>   time-mean cannot simultaneously be correct in value and correct in time.
> - Only **cover** is differenced. Layer geometry is carried from the
>   published anchor unchanged: `base_ft`/`top_ft` have no de-averaged form,
>   and per B they are never numerically interpolated anyway — `_interp_layer`
>   holds them from the higher-cover endpoint, now the higher *disjoint*
>   cover, which is the more meaningful of the two. So the
>   `_PREFER_AVERAGED_PAIRS` coupling is preserved, not broken; the earlier
>   worry that de-averaging would sever it mistook "cover and geometry come
>   from the same published step" (still true) for "cover is used raw".
> - Differencing amplifies the inputs' packing noise (at f006 the value is
>   `6·m6 − 5·m5`, ~11× a one-sided rounding error), so knots are clamped to
>   [0, 100]. A knot whose inputs are incomplete on either step is `None`,
>   and the anchor falls back to what NCEP published rather than inventing a
>   value.
>
> Instantaneous and rate fields are untouched at native steps — they are
> published *at* the step and remain exactly as decoded.
>
> **Still not done: re-deriving cover from RH + condensate.** De-averaging
> fixes the *timing* of the averaged form; it does not remove the averaged
> form. The end-state below (diagnose cover from instantaneous pressure-level
> RH + condensate) remains the clean answer and is unaffected by this change.

**B. Geometry hold-over with sub-5% drop.** `base_ft`, `top_ft`, and
`top_temp_c` are not numerically interpolatable — interpolating altitudes
between two dissimilar layer geometries would create phantom intermediate
layers. The gap-hour layer reuses the geometry of whichever bracketing
endpoint has the higher cover; when interpolated cover falls below
`_GFS_LAYER_DROP_THRESHOLD_PCT` (5 %) the entire `NWPCloudLayerDiag` is
emptied. Visually a dissipating deck thins toward zero and then drops out.

> **#481 refinement at native steps.** At a *native* step the sub-5 % rule
> drops the geometry but keeps the cover number, because there the
> alternative is erasing a value the model actually published: 0 % ("clear")
> must not degrade into `None` ("unknown"), which `_has_native_cloud_content`
> and the DD-vs-NWP comparisons read as a real distinction. Gap hours keep
> the original empty-the-band behaviour — they have no published value to
> protect. A band whose cover is missing on either knot is left entirely
> alone at a native step, so a decode gap at one hour cannot delete a
> decoded band at another.

**C. RH/condensate gate** (`apply_gfs_rh_condensate_gate` in `fill.py`).
After interpolation, for each GFS hourly with both pressure_levels and
diagnostics, each low/mid/high band is rechecked: compute `max(RH)` and
`sum(CLMR + ICMR)` over the pressure levels falling inside `[base_ft,
top_ft]`. If the band has positive cover but `max(RH) < threshold` AND
`sum(CLMR + ICMR) == 0`, the layer is dropped. Per-band thresholds are
conservative starting values:

| Band | RH threshold |
|------|------:|
| low | `_GFS_GATE_RH_LOW_PCT` = 60 % |
| mid | `_GFS_GATE_RH_MID_PCT` = 70 % |
| high | `_GFS_GATE_RH_HIGH_PCT` = 70 % |

The gate requires at least one observed condensate value inside the band —
otherwise it cannot distinguish "no condensate" from "no data" and leaves
the forecast as-is. Convective cover is instantaneous in GFS pgrb2;
boundary-layer cover is published averaged-only and so is window-midpoint
aligned like low/mid/high (#441). Neither the convective nor the boundary
band is gated.

### Reasoning

1. **Time-truth of the averaged value.** A 3-h-averaged 09–12 Z cover
   carries no information about 14:00 Z. The cleanest way to use it is to
   place it where its time-mean actually applies — the window midpoint —
   and trust the next anchor to constrain the snapshot. Forward-fill silently
   asserted "this 09–12 Z mean still applies 2 hours after the window ended";
   midpoint interp makes the temporal logic explicit.

2. **Geometry interpolation creates noise.** Two adjacent native steps can
   report cloud at very different altitudes (deck rising, deck dissipating,
   different deck altogether). Linearly blending their `base_ft` / `top_ft`
   yields a halfway altitude that neither step supports. The higher-cover
   hold-over biases toward the better-resolved deck and the 5 % drop
   threshold prevents thin phantom layers from outliving their forecast
   support.

3. **The RH/condensate gate is the truth check.** Even with correct timing,
   the averaged cover can be inflated relative to instantaneous reality
   (e.g. when half of the 3-h window had cloud and half was clear). The
   pressure-level RH + CLMR/ICMR at the snapshot hour are instantaneous by
   construction. Requiring **both** sources to agree before declaring a
   cloud-free band keeps the gate conservative — a single moist or
   condensate-bearing level survives.

4. **GFS-only by design.** ICON-EU and ECMWF publish instantaneous cover.
   Applying the same gate there would compete with model physics rather
   than catch a pipeline artifact.

### What we decided against

**Dropping the averaged MCDC/LCDC/HCDC entirely** and re-deriving cloud
cover from instantaneous pressure-level RH + condensate (Sundqvist-style
diagnostic). This is the cleaner long-term end-state — no averaged-window
back-smear is possible if we never read the averaged value — but the change
surface is much larger (new diagnostic, new calibration against
observations, replaces the current GRIB-bulk path used by ceiling and other
downstream consumers). Tracked as a follow-up.

**Step-time linear interp without the midpoint adjustment.** This would
have fixed the forward-fill smear in one direction but still anchored the
3-h-averaged value at the step time, so 14:00 Z would have interpolated
between values that mis-represent their own time bracket. Midpoint
anchoring is the correct fix for averaged data.

### Real-world validation needed

- **Marine stratocumulus calibration of `_GFS_GATE_RH_LOW_PCT`.** Sub-grid
  inversion-trapped sheets can produce real low cover at pressure-level
  RH below 60 %. The conservative 60 % threshold may suppress these. A
  coastal SW UK / Brittany briefing on a stable-PBL day is the canonical
  test case.
- **Negative-control surveillance.** Confirm that strongly-supported decks
  (e.g. ERCOZ low layer 86.9 % @ 4781–10383 ft with RH 80–98 % and non-zero
  CLMR) survive both the interpolation and the gate unchanged.

### Files changed

- `src/weatherbrief/fetch/grib/fill.py` — `_fill_cloud_diagnostics` now
  branches on `gfs_init`: GFS sections use `_interp_gfs_diag_hourly`
  (window-midpoint linear), others fall back to `_fill_diag_hourly`
  (forward-fill). `_fill_cloud_water` similarly branches between
  `_interp_gfs_clw_hourly` (step-time linear) and `_fill_clw_hourly`
  (forward-fill). New `apply_gfs_rh_condensate_gate` runs after
  `propagate_all` and drops phantom layers per the gate rule.
- `src/weatherbrief/fetch/grib/__init__.py` — wires `gfs_init` through
  `propagate_all` and invokes `apply_gfs_rh_condensate_gate` after
  enrichment completes.

---

## 4. Convective risk: regime discrimination, realizable CAPE, and the DD/NWP boundary

**Date:** 2026-05-20
**Status:** Implemented (regime discrimination: PR #165, merged. Realizable-CAPE
tier + elevated flag: this change. DD-vs-NWP advisory comment: since shipped as
the dedicated `analysis/advisories/dd_nwp_agreement.py` advisory.)
**Superseded in part by §18 (2026-07-16, #442):** reasoning 2's safety asymmetry
stays *inside the per-model DD thermo tier*, but its **advisory-level**
consequence — flooring the advisory *colour* to the DD tier — is being replaced
by an NWP-native grade with a DD-trigger AMBER cap (DD alone can no longer floor
the colour to red). The thermo tier itself is unchanged.
**Context:** Investigation of `lsgs_odina_srn_adosa_chi_pul_ldlo-2026-05-25`
(Po Valley, 25 May). At pt15 the surface-based CAPE was high (GFS SB/MU 1125,
ECMWF 661 J/kg) and our convective rating read HIGH/MODERATE, yet **all three
models produced zero convective precipitation all day** — GFS CAPE climbed to
~3000 J/kg by 18 Z with no precip. A classic dry, capped, unforced air mass:
high latent instability the models never realize.

### Background — why surface CAPE over-reads

Our convective tier was scored on `effective_cape = max(SB, MU, ML)` against
European-calibrated thresholds (50 LOW / 300 MOD / 1000 HIGH / 2000 EXTREME),
modulated only by a strong-CIN suppression at CIN < −200. Since MU ≥ SB ≥ ML,
`max()` is effectively MU-CAPE — the *most optimistic* parcel. It ignores three
things the model's own convective scheme accounts for: the diurnal/forcing
*trigger*, the *cap* (CIN), and dry-mid-level *entrainment*. So a moist shallow
boundary layer under a dry mid-troposphere (SB high, mid-levels 20–30 % RH)
reads HIGH even though the column won't convect.

### The three CAPE parcels (and the Europe point)

- **SB** (surface-based): lift the surface parcel. Sensitive to a thin moist skin.
- **ML** (mixed-layer, lowest ~100 hPa): lift the layer mean — what a well-mixed
  daytime boundary layer actually realizes. The **Europe-preferred** measure for
  surface-based convection (ESSL/ESTOFEX), and European severe convection occurs
  at much lower CAPE than the US (our thresholds already reflect this).
- **MU** (most-unstable, max-θe parcel in lowest ~300 hPa): captures **elevated**
  convection (instability above the boundary layer). MU ≥ SB always; MU = SB ⇒
  surface-rooted.

For aviation at cruise both matter: ML answers "will surface storms initiate",
MU answers "is there an unstable layer aloft I could meet at altitude".

### The decisions

**(a) Regime discrimination (PR #165).** Classify from potential CAPE + CIN:
THERMAL (<300), WEAK_INSTABILITY (300–800), ACTIVE (≥800, cap weaker than −50),
LOADED_GUN (≥800, CIN ≤ −50). LOADED_GUN is held down one level unless 700 hPa
ω shows large-scale ascent (≤ −0.1 Pa/s) that could erode the cap; an
unassessable cap (no ω) is *not* downgraded.

**(b) Realizable-CAPE tier, scoped to ACTIVE only (this change).** The ACTIVE
regime is scored on **ML-CAPE** (realizable), floored at **one level below** the
potential tier, and **not** tempered when ω₇₀₀ shows ascent (ascent can realize
the latent CAPE). LOADED_GUN keeps scoring on **potential** — the cap, not poor
mixing, holds it, and a capped gun must never be dismissed on low ML (that is
the dangerous case). WEAK_INSTABILITY / THERMAL keep the potential tier with the
generic strong-CIN suppression.

**(c) Elevated-convection flag (this change).** `elevated_convection` fires when
MU − SB ≥ 200 J/kg and MU ≥ 300 — the most-unstable parcel sits above the
surface. It is an **additive warning** (driver string + bool), independent of
the surface tier, surfaced regardless of regime.

**(d) DD stays pure; DD-vs-NWP comparison lives in the advisory (planned).** The
thermo tier uses only **DD-derived** quantities (parcel CAPE variants, cloud
from RH) and **raw model state** (RH, ω — the inputs the DD track derives from).
Model-native *parameterized* diagnostics — `nwp_cape_jkg`, convective-cloud
cover — are deliberately **kept out of the tier**. The DD-vs-NWP divergence
(e.g. our parcel CAPE ≫ the model's own CAPE: GFS 1125 vs 470, ECMWF 661 vs 96)
is a real "model not realizing it" signal, but it is surfaced as a **comment in
the advisory layer** (`dd_nwp_agreement`), not blended into the per-model thermo
tier. Mixing the two tracks would blur a line the codebase intentionally draws.

### Reasoning

1. **ML is the honest realizable measure**; on the motivating case it drops GFS
   pt15 from HIGH (potential 1125) to MODERATE (ML 563), matching the model's
   zero precip. The SB→ML collapse *is* the dry/shallow-moisture story.
2. **Loaded gun on potential, safety asymmetry.** Under-warning (calling a real
   loaded gun "fine") is worse than over-warning. Hence: one-level cap on any
   downgrade, ascent-protection, ML absent ⇒ stay conservative, and loaded-gun
   never softened by ML.
3. **Scope to ACTIVE, not all regimes (Option B over A).** Because ML ≪ SB
   almost everywhere, ML-scoring *all* non-loaded-gun regimes pulled the whole
   route down ~one level (the one-level floor dominated, since ML alone is
   usually too low to set the tier). That is a sweeping recalibration disguised
   as a fix. Scoping to ACTIVE targets the surface-CAPE false-HIGH directly and
   warns more elsewhere — consistent with the safety asymmetry.
4. **Keeping nwp_cape out of the tier** preserves two independent derivations so
   their disagreement remains a usable diagnostic; folding it in would
   double-count and erase the signal `dd_nwp_agreement` exists to expose.

### Architecture note (necessary enabler)

MU-CAPE and ML-CAPE were computed in `compute_indices_extended` (heavy pass),
which runs *after* the convective assessment in `analyze_sounding_lite`. So the
tier saw `ml = mu = None` and silently scored on SB. Moved both into
`compute_indices_core` so the single convective call — used by **both** the
briefing pipeline and standalone verification — sees them. Consequence: the
convective tier now genuinely uses `max(SB, MU, ML)` as always intended (a few
low-CAPE points tick up where MU > SB), and standalone verification scores the
same logic the briefing uses.

### What we decided against

- **NWP-divergence gate inside the thermo tier** — rejected; mixes DD and NWP
  (decision d). The comparison belongs in the advisory.
- **Pure ML for the whole tier** — rejected; erases loaded-gun warnings (ML is
  low precisely when a cap is holding back high potential).
- **ML-tempering across all regimes (Option A)** — rejected; route-wide softening
  (reasoning 3). Revisit only as part of a deliberate threshold recalibration.

### Deferred / calibration items

- **`OMEGA_SUBSIDENCE = 0.05 Pa/s` likely too sensitive** — European anticyclonic
  summer subsidence is routinely 0.05–0.15; consider 0.10 to match the ascent
  threshold's "clear signal" spirit. Fold into the calibration pass.
- **CAPE=800 hard regime boundary** — 1 J/kg can flip a tier; the deferred
  continuous 0–1 score + calibration breakpoints is the right home.
- **Explicit mid-level-RH entrainment suppressor** — currently the SB→ML gap
  carries the dry-column story; a direct mean-600–850-hPa-RH annotation (threaded
  like ω) would name the mechanism. Deferred.
- **Open-Meteo `showers` (convective-only precip)** — *is* fetched and stored
  (`HourlyForecast.showers_mm`, `fetch/open_meteo.py`, `fetch/variables.py`);
  used in precipitation phase, and as the uniform cross-model realized-convection
  signal for the convective character advisory (§14). (Earlier text said "not
  fetched" — corrected 2026-06-24.)
- **Cross-model NWP-consensus override** — belongs in the advisory aggregation
  layer (1 model HIGH while others dry → temper/annotate the aggregate).

### Real-world validation needed

- Did the Po Valley corridor (ODINA–ADOSA) actually stay convection-free on
  2026-05-25? Lightning/radar/METAR-TS would tell us whether ML-MODERATE beats
  SB-HIGH, or whether afternoon cells fired after all (which would argue for
  keeping more of the potential tier under weak forcing).
- Tune `ELEVATED_MU_SB_EXCESS` (200 J/kg) and the one-level floor against PIREPs /
  observed elevated convection.

### Files changed

- `src/weatherbrief/analysis/sounding/convective.py` — `_realizable_risk`
  (ACTIVE-only ML tier + one-level floor + ascent-protection),
  `_elevated_instability`, regime-scoped scoring in `assess_convective_thermo`.
- `src/weatherbrief/analysis/sounding/thermodynamics.py` — MU/ML-CAPE moved from
  `compute_indices_extended` to `compute_indices_core`.
- `src/weatherbrief/models/analysis.py` — `ConvectiveRegime` (+`label`),
  `regime`/`drivers`/`suppressors`/`elevated_convection` on `ConvectiveAssessment`.
- `src/weatherbrief/digest/{prompt_builder,text}.py` — render regime label +
  drivers/suppressors.
- `tests/test_convective.py` — regime, realizable-tier, floor, ascent, elevated,
  and loaded-gun-not-hidden coverage.

---

## 5. GRAMET convective "tower" vs our NWP convective-cover: different GFS fields

**Date:** 2026-05-30
**Status:** Documented as-is (no algorithm change)
**Context:** Pilot review of `lsgs_sapre_djl_somda_vatri_dikol_lfqa-2026-05-31`
(LSGS→LFQA, pack 2026-05-30 12:50 Z) flagged that the GRAMET's convective
tower sits "much earlier in the flight" than where our analysis puts convective
risk. Asked to confirm we did the time/location interpolation right. The doubt
specifically targeted the **NWP convective** signal (the model's own convective
scheme), which the pilot believed GRAMET renders — not the DD/CAPE thermo risk
that drives the route-level "78% of route" advisory (see §4).

### Verification — interpolation is exact, no bug

The GRAMET footer cites `GFS RefTime 2026-05-30 06Z`; our pipeline used the same
run. We re-downloaded the raw GFS GRIB2 (`TCDC@convectiveCloudLayer`, init
2026-05-30 06 Z, f026/f027/f028 = valid 2026-05-31 08/09/10 Z) straight from
NOAA S3 and sampled it independently at the route points.

1. **Time interpolation — exact.** Each point is placed linearly by
   distance-fraction × duration from the departure time. That matches the
   GRAMET's *own* x-axis time labels to the minute (50 nm→08:25, 100→08:50,
   150→09:14, 200→09:39). LSGS 08:00 Z → LFQA 10:00 Z lines up.
2. **Location interpolation — exact.** Route-point NWP fields are sampled
   **directly from the GFS grid at each point's lat/lon** (bilinear, 4-corner) —
   `spatial_interpolation.py` only *gap-fills* `None`s, it does not lerp between
   waypoints. So a value between two waypoints can legitimately exceed both (a
   cell sitting between them). Every stored `convective_cover_pct` reproduced
   the raw GFS to within rounding (e.g. 153 nm: 08 Z 20.5 / 09 Z 57.0 / 10 Z 4.0).
3. **Per-point hour selection — correct.** SOMDA (186 nm) has a transient
   54.7 % convective-cover spike at 08 Z that collapses to 0 % by 09 Z. We reach
   SOMDA at 09:32 (→ forecast hour 10:00) and correctly read ~0 %, **not** the
   08 Z spike — demonstrating the time selection does not smear a transient cell
   onto a later arrival.

### The finding — it's a field/interpretation difference, GFS-internal

The apparent mismatch is not an error; it's two different GFS products that
genuinely disagree on *where* convection is:

- **Our `convective_cover_pct`** comes from GFS `TCDC@convectiveCloudLayer`
  (the convective scheme's cloud fraction). Along this route at flight time it
  is a modest ~19 % at 49–69 nm but **peaks at 53–57 % over 143–163 nm at 09 Z**,
  in a region where parcel CAPE is actually *low* (~160–260 J/kg).
- **The GRAMET's prominent white tower at ~50 nm** sits exactly where GFS has
  **high CAPE (~2066 J/kg at 69 nm)** and a deep cloud column — i.e. it tracks
  parcel buoyancy / deep-cloud depth, **not** the convective-cloud-fraction
  scalar. Our own *thermo/CAPE* convective agrees with the GRAMET here (thermo
  tier reads HIGH at 69 nm, early).

So GRAMET's tower aligns with our CAPE-derived view (early), while our
NWP-cover signal peaks later (~150 nm) because GFS's convective-cloud-cover
diagnostic disagrees with its own CAPE field there.

### Framing — what NWP and DD each mean

The two convective methods are, by definition, two different questions:

- **DD** = derived from the thermodynamic state (CAPE/CIN/LI/shear, cloud from
  RH). "Is the column buoyantly unstable?"
- **NWP** = what the model *natively* tells us about convection — its own
  convective-scheme output (GFS `convective_cover_pct`; ICON/ECMWF convective
  base/top geometry). "Is the model's own scheme producing convective cloud
  here?"

They are *supposed* to be able to disagree. This case is a textbook instance:
GFS's native convective cloud peaks mid-route (~150 nm, low CAPE) while the
buoyancy/deep-cloud view — which the GRAMET tower tracks — peaks early
(~50–69 nm). Surfacing that disagreement is the **product goal**: the app exists
to expose forecast complexity, uncertainty, and model inconsistency, and the
DD/NWP cross-section toggle plus `dd_nwp_agreement` advisory are how a pilot
sees it. So this divergence is the feature working, not a defect.

### Decision

**No code change.** `convective_cover_pct` is a faithful sample of the GFS
convective-cloud-layer field; the time/location placement is exact, so the NWP
signal is correctly located. The divergence from DD is real model
inconsistency, surfaced (not hidden) — exactly what we want.

**Known nuance (cross-ref §4d) — RESOLVED in §14 (2026-06-23, #283):** when this
was written the NWP convective *risk tier* was itself derived from CAPE
thresholds on every model path (GFS cover branch included) —
`convective_cover_pct` was attached as informational, and the convective
base/top provided geometry, but the **risk level** was CAPE. So the genuinely
model-native signal that exposed this divergence was the `cover_pct` diagnostic
and the cross-section NWP cloud layer, **not** the NWP risk *level* (which
mostly tracked DD, by §4's design). Making the NWP tier itself
cover/geometry-driven — so "NWP = native" holds end-to-end and
`dd_nwp_agreement`'s convective category (then near-circular) starts firing on
real divergence — was **deferred** here. **§14 implements it** (tower-top primary
scale + cover modifier, CAPE fallback only for models with no native scheme).

### Implications

- **Don't expect the GRAMET convective tower to match our `convective_cover_pct`
  geographically.** GRAMET's tower is the deep-cloud/CAPE view; our cover scalar
  is the convective-scheme fraction. They are different GFS fields and can peak
  tens of nm apart. (Same lesson as §2's "GRAMET is a black box" for icing.)
- **Bracketing invariant confirmed (incidental).** While investigating, the
  serialized 24 h cross-section was seen to forward-fill a constant convective
  cover past the last fetched native step. This is **benign**: all three GRIB
  paths fetch a step at/after arrival — GFS/ICON via `ceil(dur)+1+extra`
  (`compute_flight_window_hours` / `compute_icon_eu_flight_window_hours`), ECMWF
  via `flight_end + 3 h` margin — so every consumed route point is bracketed by
  real anchors and the forward-filled tail (hours past the flight) is never read
  by analysis. A defensive tidy-up (set trailing *instantaneous* convective
  fields to `None` rather than freeze them, per §3's philosophy) is deferred —
  cosmetic unless a consumer reads the post-arrival tail.

### Real-world validation needed

- Lightning / radar / satellite over the LSGS→LFQA corridor on 2026-05-31:
  did convection fire near the ~50 nm CAPE tower (early), or over the 143–163 nm
  convective-cover band (mid-route, low CAPE), or both? This would tell us which
  GFS field verified and whether the cover scalar is catching real elevated
  convective cloud or a scheme artefact in a low-CAPE column.

### Files (no changes)

Investigation only. Relevant code: `analysis/spatial_interpolation.py`
(gap-fill-only spatial interp), `fetch/grib/decode.py` (bilinear grid sampling),
`fetch/grib/fill.py` (time-axis interp + trailing forward-fill),
`analysis/sounding/convective.py` (`assess_convective_nwp` vs
`assess_convective_thermo`).

---

## 6. Front co-location: realized vs potential convection, and the parcel EL

**Date:** 2026-06-06
**Status:** Implemented (PR #217, #216).
**Context:** The experimental `fronts` advisory red-flagged a stable
high-pressure day (`lsgs_…_egtf-2026-06-07`) with "convective tops to FL272". A
single GFS 925 hPa θe crossing over Alpine terrain was co-located as
*convective* off a `risk_level="moderate"` that was CIN-capped potential CAPE
(CIN −59.5, ML-CAPE 147 J/kg, NWP LI −1), and its `weather_top_ft` was taken as
the **parcel equilibrium level** (27,233 ft) — clearing the deep-convection RED
cutoff (cruise + 15,000 ft) by 233 ft. No convection existed; the EL is high
simply because it's a deep summer troposphere.

### The decision

A front crossing is co-located as **convective only when convection is
*realized***, and the parcel EL is used as a tower-depth proxy **only on that
realized path**. Realized when:
- NWP convective cloud is present (`method != "thermo"`), **or**
- the cap is weak (CIN > −50 J/kg), **or**
- there is positive evidence of usable instability — ML-CAPE ≥ 300 J/kg or a
  lifted index ≤ −2.

A strongly-capped (CIN ≤ −50) thermo risk falls through to the cloud-coverage
category (wet/partly/dry) — and the EL is never used as a realized top — when both
available instability signals confirm the air mass is *not* realizable (ML-CAPE <
300 **and** LI > −2). This mirrors §4's realizable-CAPE logic, one level down: §4
stops surface CAPE over-reading the *route* convective tier; this stops the same
potential CAPE over-reading a *front's* relevance.

### Thresholds (front realized-gate)

- **CIN cap −50 J/kg** — moderate-cap boundary; ECMWF/GFS agree well at this scale.
- **ML-CAPE 300 J/kg** — ESSL "appreciable convection" anchor (same value as §4's
  MOD tier).
- **LI −2** — weak/moderate instability boundary (0…−2 stable/weak; < −2 moderate+).

Tuned on the single LSGS GFS case; revisit if a strong-front case disagrees.

### Two conservative biases (don't silently hide a front)

- **Unknown data → realized.** We downgrade only on *positive* evidence the
  instability is weak. When CIN is the sole available signal (ML-CAPE and LI both
  absent — e.g. ICON emits no lifted index), we keep the crossing convective.
- **Vertical coherence for overflown convection.** A convective crossing seen
  only on a single *below-cruise* θe level (the 925 hPa terrain case) needs a
  second level to RED; a free-atmosphere detection at/above the primary level
  still REDs single-level by depth.

The LI fallback (DD-derived → `nwp_lifted_index`) deliberately crosses the §4
DD/NWP tier separation: here LI is a binary gate signal, not a tier input, so the
mixing is acceptable.

### Where the logic lives (refactor, PR for #216 Fix 3)

The realized/potential decision is a public `convection_realized()` in
`analysis/sounding/convective.py`, reusing `REGIME_CIN_CAP` (−50) and
`REGIME_CAPE_LOW` (300) — the same anchors `classify_regime` uses — rather than
duplicating constants. This keeps it next to the convective tier and shareable.
The two answer different questions and must not be conflated: the **tier**
(`risk_level`) deliberately keeps a moderate cap's risk at its potential level
(WEAK_INSTABILITY only suppresses at CIN < −200), because a moderate-CAPE air mass
is worth flagging on the route; the **realized predicate** uses the stricter −50
cap, because using the parcel EL as a cloud top demands more confidence. Callers
own data extraction (incl. the DD→NWP LI fallback); the module owns logic + thresholds.

### Real-world validation needed

- A strong, genuinely active front (deep CAPE, weak cap) crossing the route at a
  low level: confirm it still REDs and that the EL-as-top proxy isn't suppressed.
- ICON / MeteoFrance partial-coverage points (CIN present, ML-CAPE/LI absent):
  confirm the unknown-data-→-realized bias behaves as intended.

### Files changed

`analysis/advisories/fronts.py` (`_grade_crossing`: overflown-convective
coherence gate), `tasks/fronts.py` (`_colocate`: realized gate via shared
predicate, EL only on realized path), `analysis/sounding/convective.py`
(`convection_realized`). Tests: `tests/test_tasks_fronts.py`,
`tests/analysis/advisories/test_fronts_advisory.py`, `tests/test_convective.py`.


---

## 7. Level-aware terrain masking for front detection

**Date:** 2026-06-06
**Status:** Implemented (PR for #216 Fix 3).
**Context:** Front detection masks grid cells where terrain generates orographic
θe gradients. The mask used a single flat threshold — terrain > **1500 m**
(≈ the 850 hPa surface) — applied to *every* detection level (925 / 850 / 700 hPa).
That is two-sided wrong, because the pressure surfaces sit at very different
heights:

| level | ISA height | flat-1500 m behaviour |
|-------|-----------|------------------------|
| 925 hPa | ~762 m  | **under-masks**: terrain 762–1500 m lets near-ground crossings through |
| 850 hPa | ~1457 m | ≈ correct (the threshold was calibrated here) |
| 700 hPa | ~3012 m | **over-masks**: terrain 1500–3012 m wrongly rejects genuine *free-atmosphere* fronts |

The 700 hPa over-masking is the worse failure — a **false negative** that hides a
real front, against this codebase's "never silently hide a front" bias.

### The decision

Mask a cell at level *P* when terrain reaches *P*'s standard-atmosphere height:
`terrain_m > pressure_hpa_to_altitude_m(P)`. The flat boolean mask is replaced by
a cached **elevation grid** (`terrain_mask_for_level(elevation, level)`), so the
*same* upstream change makes both `fill_terrain` (θe smoothing before gradients)
and the per-crossing terrain gate level-aware with no change to their logic.
925 hPa now masks terrain above ~762 m; 700 hPa only above ~3012 m.

NaN elevation (ocean / no SRTM) is always valid. A `buffer_m` knob can lower the
threshold if a sub-surface margin is ever wanted (default 0 = mask only at/above
the surface).

### Note on the triggering LSGS case

This does **not** change the 2026-06-07 LSGS crossing: it sits over Lake Geneva
(SRTM 370 m), where 925 hPa is *above* ground — a real shallow lake/pre-Alps θe
boundary, already handled by §6 (dry co-location → green). Fix 3 is an independent
detector-correctness improvement, not the fix for that bug. Its value is the
general 925 under-masking / 700 over-masking correction above.

### Migration

The precompute cache (`{DATA_DIR}/hewson/terrain_mask.npz`) now also stores the
elevation grid; a pre-elevation cache is treated as stale and rebuilt on next
precompute. Until rebuilt, the route path falls back to the flat mask (current
behaviour) — graceful, no manual wipe required.

### Real-world validation needed

- A genuine 700 hPa front over the Alps (terrain 1500–3000 m): confirm it now
  surfaces instead of being smoothed/rejected.
- Spot-check that low-level (925) detections over real high terrain (not lakes)
  are suppressed as intended.

### Files changed

`frontal/grid.py` (`build_terrain_elevation`, `terrain_mask_for_level`),
`hewson/precompute.py` (cache elevation, auto-rebuild pre-elevation caches),
`tasks/fronts.py` (per-level mask in the detection loop), `api/hewson_map.py`
(level-aware overlay). Tests: `tests/test_frontal_grid.py`,
`tests/test_tasks_fronts.py`, `tests/test_hewson_precompute.py`.

---

## 8. Review-driven fixes: descent escape, E-Shear units, negative Ri, IENG moisture

**Date:** 2026-06-11
**Status:** Implemented.
**Context:** A full meteorological review of the advisory + cross-section
approach ([meteorology-approach-review-2026-06.md](../meteorology-approach-review-2026-06.md))
surfaced four computation bugs. Each fix changes a calibrated output, so the
reasoning is recorded here.

### (a) Descend-below-icing: max() not min(), terrain floor, freezing-rain guard

`_descend_below_icing` computed `min(freezing_level, lowest icing-cloud base)
− 500` despite its own docstring saying max. **Either** condition alone exits
airframe icing — warm air (below the FZL, even in cloud) or clear air (below
the lowest icing-bearing cloud base, even sub-zero) — so the *higher* of the
two is the least-penalising valid escape; min() over-descended by thousands of
feet in winter profiles. Two guards added:

- **Terrain feasibility.** The per-point terrain elevation (SRTM profile,
  plumbed `pipeline → run_analysis → analyze_all_route_points`) marks an
  escape leaving < 1000 ft AGL as `feasible=False`. The meteorological
  altitude is kept (still true), only flyability is flagged — consistent with
  how `climb_above_icing` treats the service ceiling. The route-level
  `IcingEscapeEvaluator` already did its own terrain check; the per-waypoint
  advisory now agrees with it.
- **Freezing-rain guard.** A model whose precipitation profile sets
  `freezing_rain_risk` (warm nose over a sub-zero surface layer) has NO
  descent escape — "below the freezing level" is the sub-zero layer *under*
  supercooled rain, the worst place available. That model's escape is None;
  when all models flag FZRA the advisory renders with no altitude and
  `feasible=False` instead of a dangerous number.

### (b) E-Shear scale factors converted to the formula's calibration units

The CloudPath formula `E = (5·HWS + VWS² + 42)/4` is calibrated with VWS in
kt/1000 ft and HWS in kt/100 nm. The implementation scaled SI shear by 1e3/1e5
(m/s-per-km, m/s-per-100 km), which **overstated VWS ×1.69 (×2.85 squared) and
understated HWS ×3.6** relative to those units. Scale factors are now exact
conversions (≈592.5, ≈360 000) and `tests/test_e_shear.py` pins kt-unit
profiles to expected severities. Net effect: fewer VWS-driven E-Shear bands,
more weight on horizontal (jet-flank) shear — closer to the index's published
intent. Thresholds (40/80/160) unchanged.

### (c) Negative Richardson number stored; elevated unstable layers are CAT

`compute_stability_indicators` skipped Ri when N² < 0, so statically unstable
layers — classically Ri < 0.25 ⇒ turbulent, and N² < 0 the strongest case —
read as *missing data* and produced no CAT layer. Now stored (negative) and
classified **MODERATE**, with two deliberate caps:

- **MODERATE, not SEVERE**: buoyancy-driven overturning intensity belongs to
  the convective tier; the Ri path only asserts "turbulent layer here".
- **Surface-adjacent layer excluded** (index ≤ 1): a negative-Ri lowest layer
  is the routine daytime superadiabatic surface layer (thermals) — flagging it
  as CAT would paint summer-afternoon noise at the bottom of every
  cross-section.

EDR calibration is unaffected: `richardson_to_d` floors at `RI_FLOOR`, so a
negative Ri maps to the maximum diagnostic — consistent.

### (d) IENG convective term uses the level's real vapor density

`assess_icing_zones_ieng` passed `vapor_density=0.0` to
`_compute_convective_index`, making the cloud-base moisture differential the
maximum possible at every level — a constant convective inflation whenever
CAPE > 100 and `convective_cover_pct` was present. It now passes
`_vapor_density(lv.dewpoint_c)` like Ogimet-DD/NWP do, restoring the
moisture-*decrease* semantics of the Ogimet convective formula and making the
cross-method comparison (§2's table) apples-to-apples.

### Real-world validation needed

- (a): a winter stratus case (FZL well above cloud base) — confirm the new
  escape sits just below the FZL and reads sane against GRAMET; an Alpine case
  where the escape goes infeasible.
- (b): compare E-Shear band frequency before/after on a jet-crossing route;
  the expectation is fewer low-level VWS bands, occasional new jet-flank bands.
- (c): verify elevated negative-Ri CAT layers appear above frontal surfaces
  and NOT at the surface on hot afternoons.

---

## 9. Freezing-precipitation advisory: binary RED on active FZRA/PL, primed-profile AMBER

**Date:** 2026-06-11
**Status:** Implemented (`analysis/advisories/freezing_precip.py`).
**Context:** The review (§8's source) found the deadliest GA icing scenario —
freezing rain below cloud — was computed (`precipitation.py` warm-nose
detection, FZRA/PL surface phase) but surfaced by no advisory, and is
*structurally invisible* to the in-cloud icing methods (all four gate on
`is_in_cloud_layer`; FZRA happens beneath the deck).

### Grading choices

- **Any active FZRA/PL point → RED, no percentage threshold.** Freezing rain
  exceeds every icing certification envelope including FIKI; areal coverage
  doesn't temper it the way it does for in-cloud icing (one transit through a
  freezing-rain shaft is sufficient to be unrecoverable). Ice pellets grade
  identically: PL at the surface *proves* freezing rain in the layer above
  (refreeze completed before the ground).
- **Primed tier (AMBER)** — the freezing-rain profile *shape* (sub-zero
  surface wet-bulb under a warm nose, ≥2 warm levels) without active precip,
  re-checked from `derived_levels` via the now-public `detect_warm_nose`.
  Needed because `assess_precipitation` early-returns on dry hours, so
  `freezing_rain_risk` alone cannot warn about precip-onset timing risk.
  Coverage-gated (`primed_pct_amber`, default 5% ≈ one point) — the shape
  occurs benignly in dry warm-front pre-fields, so a single-point flicker
  shouldn't amber a route, but a corridor of primed profiles should.
- **UNAVAILABLE, never green-by-absence**, when a model has neither a
  precipitation assessment nor derived levels (old packs).

### Companion change

`_descend_below_icing` (§8a) consults the same `freezing_rain_risk`: a model
in FZRA has no descent escape.

### Real-world validation needed

- A verified FZRA event (e.g. METAR FZRA at an en-route airport) — confirm the
  route grades RED and the primed tier ambered the preceding hours.
- Winter inversion days without precip — confirm the 5% primed threshold
  doesn't over-amber routine warm-nose-shaped dry profiles; raise the default
  if it does.

---

## 10. VFR feasibility: climb-out / descent corridor check (vertical column vs cruise line)

**Date:** 2026-06-12
**Status:** Implemented (`analysis/advisories/vfr_feasibility.py`,
`_check_corridor_vfr`).
**Context:** The VFR feasibility advisory combined two checks — departure/arrival
flight category (METAR/TAF ceiling+visibility buckets) and en-route cloud
clearance **at cruise altitude** along the route. A real flight
(EGNE→GAM→OLNEY→EGTF, cruise 8000ft) read **GREEN "VFR conditions throughout"**
on all three models while both GFS and ECMWF showed a BKN/OVC deck around
3800–5350ft — below cruise. Cruise was genuinely clear and both airport ceilings
were just above the 3000ft VFR floor, so neither existing check fired.

### The gap

VFR is a *whole-flight, surface-to-cruise* constraint, not a cruise-line one. The
old model only ever inspected:

1. the airport ceiling **category** (a ground-level ceiling/vis bucket), and
2. cloud **at the cruise altitude** horizontally along the route.

Nothing checked whether the aircraft can physically **climb from the surface up
to cruise, and descend back down, in VMC**. A solid deck sitting between the
field and a clear cruise is invisible to both checks: the ceiling can still grade
VFR (lowest BKN base > 3000ft) while that same BKN/OVC deck blocks the climb-out.

### Decision

Add a third sub-check, folded into the existing worst-of aggregation. Within a
**terminal corridor** (`terminal_corridor_nm`, default **5nm**) of departure and
arrival, scan the full vertical column for a BKN/OVC layer whose **base is below
cruise and top is above field elevation** — a deck the flight must transit on
climb-out or descent. Grading:

- **OVC deck in a corridor → RED.** Overcast is >7/8 by definition — no holes to
  climb or descend through legally VMC. Categorical, like cruise-in-cloud.
- **BKN deck in a corridor → AMBER.** Broken usually has gaps; transit is often
  possible at pilot discretion, so it degrades rather than blocks.
- **SCT and below → no flag.** Scattered is VMC-transitable.

The field-elevation floor (nearest terrain sample from the elevation profile)
prevents a layer buried below the airport from false-triggering. The corridor is
deliberately **terminal-only**: a sub-cruise deck mid-route is irrelevant to VFR
because the aircraft cruises above it — only the climb and descent ends matter.

### Rejected / deferred

- **Replacing the cruise-line check** — no. The two measure different phases
  (cruise vs terminal transit); both are kept and aggregated worst-of.
- **OVC → AMBER (softer)** — rejected. An overcast deck is a hard VMC stop for
  climb/descent; calling it amber would under-warn the exact case that motivated
  this. Chosen explicitly: OVC=red, BKN=amber.
- **Treating SCT as a partial block** — deferred. SCT is legally transitable;
  revisit only if real cases show SCT decks routinely trap VFR climbs.

### Note

This is a deliberate sharpening: a flight that read GREEN can now read RED. On the
motivating flight, GFS and ECMWF both go RED (OVC in the EGNE climb-out; GFS also
BKN in the EGTF descent) while ICON — which shows no significant low cloud —
stays GREEN, preserving the model-disagreement signal.

### Real-world validation needed

- A day with a known low overcast deck under a clear cruise — confirm the route
  grades RED for climb-out and the digest/advisory names the blocking airport.
- A scattered-only terminal deck — confirm it stays GREEN (no over-flagging of
  routine VMC-transitable cumulus).
- Tune `terminal_corridor_nm` if 5nm proves too tight/loose against the real
  climb/descent footprint of GA profiles.

---

## 11. Four advisory additions: terminal convective, en-route precipitation, winds aloft, wave corroboration

**Date:** 2026-06-12
**Status:** Implemented.
**Context:** Follow-ups from the second advisory review (after
[meteorology-approach-review-2026-06.md](../meteorology-approach-review-2026-06.md)
items landed): terminal-area convective dilution, the missing en-route
visibility axis, no aggregation of the computed cruise headwind, and the
speed-only mountain-wind grade.

### (a) Terminal convective folded into Airport Weather, no coverage dilution

The en-route `ConvectiveEvaluator` grades by %-of-route — right for "can I
deviate around it", wrong at the airports where a deviation is not an option:
one MODERATE cell over the destination is ~5% of a 20-point route → GREEN.
`FlightCategoryEvaluator` now grades the worst convective risk within
`conv_radius_nm` (default 25 nm) of each end with **no percentage
threshold**: MODERATE → AMBER, HIGH/EXTREME → RED, no altitude filter (climb
and approach traverse every level). Folded into the existing Airport Weather
advisory (per product decision) rather than a separate card, so the airport
line reads e.g. "Arr LSGS: VFR, convective MODERATE nearby". MARGINAL/LOW
are ignored at the terminal — they amber half of summer otherwise.

### (b) En-route precipitation as the visibility proxy (snow ≫ rain)

No source provides visibility at altitude (parameterized vis is surface-only,
3/7 models), so precipitation phase+intensity — available for **all** models
via the existing per-sounding `PrecipitationAssessment` — is the honest
en-route visibility signal. Grading reflects GA reality: any snow over ≥5%
of the route → AMBER (vis collapses even in light snow showers; surface
phase is column-representative below the melting layer), moderate+ snow over
≥25% → RED, moderate+ rain over ≥30% → AMBER (rain capped at AMBER — it
degrades but rarely prohibits). FZRA/PL count toward extent only; their
severity stays owned by `freezing_precip` (§9) — no double-grading. The
classifier is shared into the VFR feasibility composite **capped at AMBER**:
a pilot VMC-on-top is not directly affected by surface rain, but widespread
snow degrades every descent/divert option. UNAVAILABLE (never green) without
precipitation data.

### (c) Winds aloft / trip impact: informational, TAS as a parameter

`RoutePointAnalysis.wind_components` (cruise headwind per point) fed only the
route graph. New `HeadwindEvaluator` averages it route-wide and estimates the
trip-time delta vs still air. Two deliberate choices:

- **TAS is an advisory parameter** (default 110 kt), not plumbed from the
  aircraft: keeps the advisory recalculable from a saved pack and tunable per
  profile; the headwind numbers are model truth regardless of TAS.
- **GREEN/AMBER-oriented** (AMBER at ≥20 kt mean, RED only ≥40 kt): wind is a
  planning factor, not a hazard — the value is the number, not the colour.
  Altitude-dependent (winds read from the cross-section at the evaluated
  altitude), so the altitude table now shows the wind trade per level.

### (d) Mountain wind: wave-signature corroboration, no fake cross-ridge term

Speed-only grading cannot separate "windy ridge" from "rotor day". The
evaluator now corroborates strong-wind mountain points with two signatures
already computed per sounding: an **inversion overlapping ridge top**
(−1000/+2000 ft band — the stable layer of the classical wave criteria) or an
**OSCILLATING vertical-motion classification** (model resolving the wave).
With a signature present, the RED bar drops from `wind_red_kt` (40) to
`corroborated_red_kt` (default 30). Cross-ridge wind *direction* was
considered and rejected: the elevation profile is 1-D along the route, ridge
orientation is unknown, and inferring it from the along-track terrain
gradient assumes perpendicular crossings — false precision. OSCILLATING
finally feeds an advisory (was computed and unused).

The upper band was tightened from +4000 ft to **+2000 ft** (post-merge review
of #242): classical wave theory places the critical stable layer at or just
above ridge level, and a +4000 ft window false-positively counts mid-level
frontal inversions (e.g. a layer at terrain + 3500 ft) as wave-supporting,
dropping the RED bar to 30 kt with no wave mechanism present. +2000 ft keeps
true summit inversions while excluding elevated frontal features; the Alpine
föhn validation in (d) below will confirm the tightened band still REDs real
wave days at 30–39 kt.

### Real-world validation needed

- (a) A summer afternoon flight with an isolated MODERATE cell at the
  destination ETA — confirm Airport Weather ambers while en-route convective
  stays green; check 25 nm radius against typical cell spacing.
- (b) A winter cold-sector day with scattered snow showers — confirm AMBER
  and that the 5% threshold doesn't flicker on a single mixed-phase point; a
  warm-sector stratiform rain day — confirm rain stays AMBER-bounded.
- (c) A strong jet day — sanity-check the minutes-delta against a flight
  planner for the same route/TAS.
- (d) A documented Alpine föhn/wave day (e.g. strong S flow over the main
  ridge) — confirm RED at 30-39 kt with the inversion signature, and that
  ordinary windy-but-neutral days stay AMBER.

---

## 12. Alternate-requirement TAF interpretation: conservative TEMPO/PROB handling

**Date:** 2026-06-13
**Status:** Implemented (deliberately stricter than the legal minimum)
**Context:** The regulatory alternate-requirement feature (#249, see
[alternate-requirement.md](../alternate-requirement.md)) reads the destination TAF
over the ETA−1h..ETA+1h window. TAFs carry conditional groups (TEMPO, PROB30,
PROB40, PROB.. TEMPO) and the rules for how a *private* pilot may treat them
differ between FAA Part 91 and EASA Part-NCO.

### The legal letter (per FAA Chief Counsel interpretations + EASA AMC)

- **FAA Part 91:** a **TEMPO** deterioration in the arrival window is legally
  binding (disqualifies the alternate); **PROB30/PROB40** lines do *not* legally
  disqualify — legality is read off the main body (steady-state + FM/BECMG).
- **EASA Part-NCO:** a **TEMPO** must be *considered* (assessed by expected
  duration and holding fuel, not an automatic bar); **PROB** lines (probability
  < 50%) can be disregarded as a hard legal barrier provided the main body is
  above minima. No buffer margins beyond the published planning minima.

### Our decision (conservative)

We intentionally do **not** implement the permissive legal minimum. For the
verdict we treat:

- **TEMPO → governing** (a dip below minima makes the field fail) for **both**
  regimes — we do not soften EASA TEMPO to "consider".
- **PROB40 → governing** (counts) — stricter than both regulators, who let a
  Part 91/NCO pilot legally disregard it.
- **PROB30 → advisory only** (surfaced, not counted in the verdict).

**Why.** The page is an attention-director, not a legal go/no-go machine. A
PROB40 TEMPO 0400 FG below minima is a real 40% chance of an un-landable backup;
flagging the field as failing is the safe default, and "legally valid" is not the
same as "operationally wise". The pilot is **not** kept in the dark: the
destination popup shows the steady-state (main body) conditions and lists every
TEMPO/PROB group in the window with how each was treated (`counted` vs advisory),
plus a note that the regulations may legally permit disregarding PROB lines and
assessing a TEMPO by duration/fuel. So the tool is conservative *and* transparent.

This deviation is the user's explicit choice (keep the conservative behaviour
rather than match the legal minimum). PROB30 disregard is the one place we are not
maximally conservative — it matches both the regulators and standard planning
convention, and PROB30 is still surfaced as advisory.

### Minima themselves (not a deviation — these follow the rules)

The minima values *do* follow the regulations: EASA destination trigger is
**NCO.OP.140** (ceiling ≥ DH/MDH + 1000 ft and vis ≥ 5000 m); EASA alternate
selection is **NCO.OP.143** (tiered DH+200/1500 m, DH+400/3000 m, or no-IAP
2000 ft/5000 m); FAA is 14 CFR 91.169 (2000/3 trigger, 600-2 / 800-2 alternate).
The conservatism above is only in the *conditional-group* handling and in
bracketing the unknown plate DH with a high-side proxy range.

---

## 13. Vertical linking of Hewson front lines across pressure levels

**Date:** 2026-06-19
**Status:** Implemented (experimental, gated by `auto_front_detection`); link-gate
calibration pending.
**Context:** Fronts are detected independently at 925/850/700 hPa
(`tasks/fronts.py`, see [hewson-fields-aviation-advisories.md](../future/hewson-fields-aviation-advisories.md)
§7.9.1). A front is a sloping surface, so the same boundary appears at all three
levels, displaced toward the cold air with height. We associate those per-level
crossings into one **chain** to (a) draw a single slanted front line on the
cross-section and (b) know the front's depth (shallow single-level vs. deep).

### Decision

`_link_front_chains` grows chains bottom→top, attaching a crossing to a chain one
level below it only when **all** hold: kind-compatible (cold↔cold / warm↔warm,
quasi wildcards), **same Δθe sign** (same air-mass-contrast direction), and within
a **frontal-slope budget** (925→850 ≈ 100 km, 850→700 ≈ 170 km, ×1.4 for warm
fronts). A **soft coldward prior** breaks ties (prefer the physically-normal slope
back over the cold air) but does not reject anti-slope links.

### Rejected alternatives

- **Distance-only clustering at `merge_km` (the prior `_stamp_vertical_coherence`).**
  Ignored front kind and Δθe sign (could link a cold front to a nearby warm one),
  and 60 km is too tight for warm fronts (shallow slope → 100–200 km between
  levels) so it under-linked them. Kept only its `vertical_levels` output, now
  derived from chain depth.
- **Hard directional (coldward) gate.** Rejected: with only 3 levels and ±50–100 km
  per-level positional uncertainty (§8), plus genuine occlusions that tilt the
  other way, a hard gate would drop real links. Used as a soft tie-break instead.
- **Per-metric θe bands as the cross-section front visual.** The original §7.9 plan;
  never built and not the right primitive for *front lines* (it shades a field, it
  doesn't draw the boundary). The slanted-line layer is what shipped.

### Honesty / open item

The slope budgets and the upright threshold are **physically-motivated defaults,
not validated numbers** — calibration against a known frontal case (Storm Ciarán,
the May-4 fronts) is still pending. With 3 levels the slant is a 2-segment sketch;
the clean version is the Phase D.2 GRIB stencil (detect in the along-route ×
pressure plane, continuity intrinsic, no association heuristic).

---

## 14. NWP convective track made model-native (tower-top driven, not CAPE)

**Date:** 2026-06-23
**Status:** Implemented Phase 1 + Phase 2 (#283). Phase 2 adds the
realized-convection firing gate, native-corroboration modifiers, the inline
cross-check re-key, the dd_nwp_agreement reconciliation, and decoding of the
ECMWF a1 native fields + ICON mixed-layer CAPE/CIN. Remaining decode gaps
(ICON `rain_con`, GFS `CPRAT`) are noted at the end — the analysis already
consumes them when present and the firing gate is missing-data-safe without them.
(ICON `rain_con` is now decoded — it lands under cfgrib shortName `crr`, not
`rain_con`; commit `60f7036b`.)
**Superseded in part by §18 (2026-07-16, #442):** the advisory-level "grade
floors at the DD (thermo) tier" behaviour introduced with this model-native track
is being replaced by an NWP-native grade + DD-trigger AMBER cap. The firing gate,
native corroboration, and inline cross-check described here are unchanged.
**Context:** §5 documented, and §4d's "two independent tracks" framing assumed,
that the NWP convective track is the model's *own* convective scheme. But
`assess_convective_nwp` set its **risk level from CAPE** on every path (GFS
cover / ICON hybrid / ECMWF hcct), identical to the DD thermo tier. The
model-native fields (GFS `convective_cover_pct`, ICON/ECMWF `convective_top_ft`)
were only *attached* as geometry/context — they never drove the risk. So
`convective_nwp.risk_level ≈ convective_thermo.risk_level` almost everywhere,
`dd_nwp_agreement`'s convective category (`_risk_distance >= 2`) was effectively
dead, and the "two independent assessments" were near-circular.

### The decision

`assess_convective_nwp` now derives its risk **from the model's own convective
scheme**, not CAPE, for every GRIB model that exposes native fields:

- **Primary scale — convective tower top → severity.** `convective_top_ft`
  (the one native field common to GFS, ECMWF and ICON; resolution-robust, and it
  separates shallow Cu from a mature Cb) maps to a tier via
  `_CONV_TOP_FL_THRESHOLDS` (FL380 EXTREME / FL280 HIGH / FL200 MODERATE /
  FL120 LOW / present-but-shallow MARGINAL).
- **Cover modifier (GFS).** When `convective_cover_pct` is present, numerous
  cover (≥35%) bumps the top-derived tier up one level, **capped at HIGH** —
  areal cover alone never implies EXTREME (that needs a ≥FL380 tower). When a
  model reports cover but *no* top, cover sets a depth-unknown tier capped at
  MODERATE.
- **Quiet scheme → NONE.** A native model with no convective top and no
  meaningful cover (e.g. ECMWF at a capped morning point — hcct sentinel, no
  convective cloud) reads **NONE**. It is returned as a real assessment (not
  `None`) so `dd_nwp_agreement` can compare it against a HIGH DD track.
- **CAPE fallback (`method="nwp_cape_fallback"`)** only when the diagnostics
  carry *no* native cloud content at all (a defensive/synthetic case — the
  GRIB builders return `None`, not an empty diag, in production; Open-Meteo-only
  AROME/UKMO/MF have no diag → `None` → no NWP track). The distinct method lets
  `dd_nwp_agreement` skip the now-circular DD-vs-NWP comparison, and
  `convection_realized` treats it like `thermo` (CAPE under another name, so it
  goes through the realized-vs-potential gate, not "native → realized").
- **Existing strong-CIN suppression kept** (CIN < −200 → one level down). Phase
  1 partial handling of a capped tower; the precip-based firing gate is Phase 2.
- The `method` strings consumed downstream (`"nwp"` / `"nwp_hybrid"` /
  `"nwp_lcl_top"`, plus front co-location's `method != "thermo"`) are preserved,
  and `base_ft` / `top_ft` / `cover_pct` are populated exactly as before.

### Guardrail — NWP-quiet must never downgrade DD (safety asymmetry)

`convective_method` defaults to `"nwp"`, so the aggregate convective advisory
(`analysis/advisories/convective.py`) grades on the now-native NWP track. A quiet
NWP track at a capped loaded-gun point (where models under-fire — §4 reasoning 2)
must **not** suppress a DD HIGH. The aggregate therefore floors the graded risk
at the DD (thermo) tier: `graded_risk = max(active, convective_thermo)`. The two
tracks stay independent — the divergence is **surfaced** (cross-check note +
`dd_nwp_agreement`), never blended into the DD tier (§4d). When the active track
is DD this is a no-op. The per-model thermo tier is untouched (DD stays pure).

### Reasoning

1. **Tower-top is the honest, resolution-robust native scale.** Precip *rate*
   thresholds are resolution-dependent (0.8 mm/h at ECMWF ~9 km ≈ 3–5 mm/h at
   AROME 1.3 km); tower top is instantaneous (no accumulation differencing) and
   comparable across models, so it is the primary scale and precip is reserved
   as a yes/no firing gate (Phase 2).
2. **Independence restores the diagnostic.** With NWP native, the Reims cases
   verify: GFS Sun (cover 46.8%, top FL332) → HIGH while ECMWF morning is capped
   → NONE, so the convective cross-check fires on the real divergence DD can't
   see (the inline `convective_cross_check`, not `dd_nwp_agreement` — see Phase 2).
3. **Safety asymmetry over purity for the *grade*.** Under-warning a capped
   loaded gun is worse than over-warning, so the aggregate floors at DD; the
   native view still drives the cross-section and the cross-check.

### Caveats / calibration (v1, not final)

- Thresholds reproduce every Reims case checked but are **a defensible v1** —
  tune against a labelled set via the eval-digest corpus replay.
- ICON-EU native fields vanish beyond 120 h (ECMWF 168 h, GFS 384 h); a model in
  fallback purely due to horizon has `nwp_diagnostics = None` → no NWP track,
  same as a non-native model.

### Phase 2 — firing gate, modifiers, and the inline cross-check re-key

**Firing gate (`_apply_firing_gate`).** A MODERATE+ tower is only kept there
when the model's own scheme *realized* convection — `convective_precip_mm_h >
0.1` OR `convective_cover_pct > 15`. A deep-but-dry tower (the capped / elevated
case) is held down one level. This is the native-side mirror of §6's parcel-EL
over-read fix. Crucially it is **missing-data-safe**: a not-realized tower is
held down only on *positive* dry evidence (precip ~0 or cover ≤ threshold), never
on absent data — so a model that simply doesn't emit precip (ECMWF before `cp`
lands, or the first ICON window hour with no predecessor step to de-accumulate
against) keeps its tower-top tier rather than being wrongly suppressed (safety
asymmetry). (ICON gained a `convective_precip_mm_h` signal from `rain_con` in
#421 — see "Remaining decode gaps" below.)

**Native corroboration.** A *realized* MODERATE+ cell whose own model-native
indices are strong (`k_index > 35`, `total_totals > 50`, or conv precip >
0.5 mm/h) is bumped up one level, capped at HIGH (only a ≥FL380 tower yields
EXTREME). These are the model's NATIVE kx/totalx/precip on
`NWPCloudDiagnostics`, not the DD-derived indices — the NWP track stays
independent. CIN suppression now prefers the model's own `ml_cin` when present.

**Inline cross-check re-key (the follow-up's primary ask).**
`convective_cross_check` (consumed by the convective advisory's per-point
`cross_check` note — *details-only, never grades*) previously keyed
`model_active` on bare convective-geometry presence, which would over-fire on
shallow Cu now that any tower is decoded. It is re-keyed to the native **firing**
signal: precip > the gate, cover ≥ 25%, or a tower ≥ FL200 ("active"); no precip
AND low/no cover AND no deep tower ("quiet"); the gap is intentionally neither.
This makes the two directions fire on the real Reims cases — Sat ECMWF (capped,
dry) → `dd_not_corroborated`; Sun GFS (cover 46.8%, FL332, DD marginal) →
`model_active_dd_quiet`.

**dd_nwp_agreement reconciliation (avoid double-reporting).** With the NWP
convective risk now native, the `dd_nwp_agreement` convective category
(`_risk_distance ≥ 2`) would report the *same* divergence as the inline
cross-check. Per the follow-up's preferred option, the **convective category is
removed from `dd_nwp_agreement`** (it stays focused on freezing-level + cloud
overlap); the richer, convective-specific inline cross-check is the single source
of truth. Documented in `designs/advisories.md`.

**Decoding.** ECMWF a1 delivers `cp`/`kx`/`totalx`/`mlcape100`/`mlcin100`
already (no extra download): `kx`/`totalx`/`mlcape100`/`mlcin100` are surfaced
instantaneously in `build_ecmwf_cloud_diagnostics`; `cp` is accumulated since
init, so its mm/h rate is computed by step-difference in the ECMWF merge loop
(mirroring `tp`/`sf`) and injected onto the diagnostics. ICON adds the
instantaneous `cape_ml`/`cin_ml` single-level products. New `NWPCloudDiagnostics`
fields are forward-filled automatically (fill.py `model_copy`) and added to the
spatial-interp `_lerp_diagnostics`.

### Remaining decode gaps (small, low-risk)

- **ICON `rain_con`** (convective rain) — ✅ RESOLVED (#421). Accumulated since
  init (kg/m² ≡ mm, already mm so **no** ×1000, unlike ECMWF `cp`); the mm/h rate
  is de-accumulated in the ICON cloud-diag merge loop, mirroring the ECMWF `cp`
  path. ICON has no ±margin (fetched on-demand exactly on window hours), so the
  merge prepends one leading single-level step (`icon_eu_previous_step`) to give
  the first window hour a predecessor to difference against. The firing gate and
  native corroboration now evaluate ICON towers. `SNOW_CON` (convective snow)
  stays deferred — omitting it is safe by construction (positive-dry-evidence gate).
  Validation caveat: the DWD product/URL was verified live against the opendata
  directory listing (per the issue), and the de-accumulation logic is covered by
  unit + mocked-decode integration tests. The cfgrib **decoded shortName** (the
  `rain_con` key the field map relies on) has not yet been confirmed against a
  real DWD GRIB pull — worth a one-time live-decode check when convenient, though
  it follows the same lowercased-shortName convention as the sibling single-level
  fields (`ceiling`, `clcl`, …) that already decode correctly in production.
- **GFS `CPRAT`/`ACPCP`** (convective precip): GFS always emits convective
  *cover*, which already drives the firing gate, so GFS precip is redundant for
  the gate. Deferred (the `.idx` byte-range + shortName needs validation).

### Caveat

The firing-gate / corroboration thresholds and the cross-check bands are a
**defensible v1**, not calibrated numbers — wire into the eval-digest corpus
replay. The convective-precip rate is resolution-dependent (per the issue's
gotcha), which is exactly why tower top is the primary scale and precip is only
a yes/no firing gate.

### Files changed (Phase 1 + Phase 2)

- `src/weatherbrief/analysis/sounding/convective.py` — native risk
  (`_CONV_TOP_FL_THRESHOLDS`, `_CONV_COVER_PCT_THRESHOLDS`, `_up_one`,
  `_native_convective_risk`, `_nwp_cape_fallback_risk`,
  `_has_native_cloud_content`), rewritten `assess_convective_nwp`,
  `convection_realized` fallback handling.
- `src/weatherbrief/analysis/advisories/convective.py` — DD-floor guardrail.
- `src/weatherbrief/analysis/advisories/dd_nwp_agreement.py` — skip the
  CAPE-fallback path in the convective comparison.
- `src/weatherbrief/models/analysis.py` — `method` doc (new values).
- `tests/test_convective.py` — native-top tiering, cover modifier + cap,
  cover-only scale, CIN suppression, quiet-native NONE, CAPE-fallback path, and
  the Reims regression anchors.

### Phase 3 — `cp` fires the NWP track without a tower; character prefers native `cp`

**Date:** 2026-06-26
**Status:** Implemented.
**Context:** EGTF→BIG→LFAT→LFQA 2026-06-27 (D-1). Over the Channel, ECMWF's own
scheme is precipitating convectively — `cp` peaks **4.26 mm/h at ~52 nm**, with
0.4–1.2 mm/h either side — matching what Windy shows. But the NWP track read
**NONE** the whole way across, and the convective-character advisory read ECMWF
**GREEN**. Two Phase-1/2 assumptions broke here:

1. **"No tower top ⇒ quiet scheme ⇒ NONE."** Phase 1 made `convective_top_ft`
   (`hcct`) the primary native scale on the premise that a firing scheme emits a
   tower top. ECMWF violates it: `hcct` is sentinel/absent across the entire
   Channel *even where `cp` = 4 mm/h*, and ECMWF has no convective-cover field.
   So `assess_convective_nwp` fell through to the quiet branch → NONE, with the
   `cp` we already decode sitting unused on the same diagnostics object. The
   Phase-2 firing gate only ever *holds a tower down*; there was no symmetric
   path to *lift NONE up* when `cp` fires without geometry. This is the marine /
   **elevated** convection case — the surface parcel has zero CAPE (DD quiet),
   so neither track saw it.
2. **Character "realized" read Open-Meteo `showers`, which is structurally 0.0
   for ECMWF IFS.** `showers_at_point()` returns Open-Meteo's convective-only
   precip, which Open-Meteo does not populate for ECMWF (verified: 0.00 at every
   point while total precip was 4.38 mm/h). So no ECMWF point could ever be
   "realized" by precip → GREEN.

**The decisions:**

- **`cp` is a first-class native firing signal, not just a binary gate.** When a
  native model has no tower top and no cover fraction but `convective_precip_mm_h
  > 0.1`, derive the NWP risk from a **convective-precip-rate ladder**
  (`_CONV_PRECIP_MM_H_THRESHOLDS`: ≥2.0 → MODERATE, ≥0.5 → LOW, ≥0.1 →
  MARGINAL), method `"nwp_precip"`. **Tower top stays primary whenever present** —
  this is the geometry-absent fallback only. Depth is unknown from rate alone, so
  the ladder is **capped at MODERATE** (same rationale as the cover-only scale),
  and a precip-derived tier skips the firing-gate hold-down and the precip
  corroboration (which would double-count `cp`).
  - *Why a ladder and not a binary floor:* the user explicitly chose to revisit
    the Phase-1 "precip is yes/no only" stance. Rate still carries real intensity
    information; the MODERATE cap and the resolution caveat below keep it honest.
  - *Resolution caveat (unchanged from Phase-1 reasoning 1):* convective-precip
    rate is resolution-dependent. These thresholds are calibrated for
    synoptic-scale GRIB (ECMWF ~9–25 km); a convection-permitting model whose
    `cp` gets wired later needs its own ladder. Defensible v1 — tune against the
    eval-digest corpus.
- **Convective-character "realized" prefers GRIB-native `cp` over Open-Meteo
  `showers`** for any model carrying `nwp_cloud_diagnostics`. A native value of
  `0.0` is a real "not firing" reading and is used as-is; only absent native
  diagnostics (non-GRIB models — AROME/UKMO/MF) fall back to the Open-Meteo
  `showers` cross-section field. This is the "ECMWF should use the GRIB variable,
  not Open-Meteo" principle (the documented intended direction for ECMWF surface
  fields, weather-engine-specs §Future-1).

**Effect on the EGTF→LFQA case:** ECMWF convective character GREEN → **AMBER
"Scattered cells" (20% of route)** under the shipped default; the NWP track now
reads MODERATE over the Channel `cp` cores, so the inline cross-check and the
per-model NWP cross-section reflect the firing the model actually forecasts. The
**graded severity colour is unchanged** over the Channel — §14's DD-floor
(`max(native, thermo)`) already graded it MODERATE off the elevated MU-CAPE — so
this is a narrative / character / track-independence fix, not a colour change
there. Safety asymmetry preserved: `cp` can only *add* a firing signal, never
downgrade a DD red.

**Files changed (Phase 3):**
- `src/weatherbrief/analysis/sounding/convective.py` —
  `_CONV_PRECIP_MM_H_THRESHOLDS`, `_risk_from_conv_precip`, `"nwp_precip"` branch
  in `assess_convective_nwp`.
- `src/weatherbrief/analysis/advisories/convective_character.py` — realized
  signal prefers native `convective_precip_mm_h` over Open-Meteo `showers`.
- `tests/test_convective.py` — precip-rate tiering, the ECMWF Channel regression
  (`cp` fires when `hcct` absent), and tower-top-stays-primary guard.

---

## 15. Convective character: a VFR-avoidability axis separate from severity

**Date:** 2026-06-24
**Status:** Implemented (issue #294). Thresholds are physically-motivated
defaults — PIREP/radar calibration pending.
**Context:** A RED convective advisory was narrating as "VFR impractical" even on
days of *isolated* cells in otherwise-clear air. Two real cases anchor it:
EDQT→EDDS 2026-06-16 (graded RED on 82–100% route coverage; reality was "few but
nasty" cells the pilot circumnavigated VFR), and `lsgs_…_dikol_lfqa-2026-05-31`
(anticyclone, no fronts, VFR observed, RED convective). The over-warning's root
cause: the convective advisory's "% of route affected" measures *environment
favorability* (CAPE ≥ MODERATE per point), not realized cell coverage — on a
loaded-gun day that is ~the whole route while realized cells are few.

### The decision

Add a **second, orthogonal axis** — convective *character* (VFR avoidability) —
computed per model and surfaced as its own graded advisory (`convective_character`).
**Severity still owns the colour**: the existing `convective` advisory is
unchanged, and a big cell still grades RED there regardless of character. The two
axes are deliberately kept separate (mirrors §4d DD/NWP separation): severity =
how bad a cell is (CAPE + shear + modifiers); character = whether you can operate
around it.

`ConvectiveCharacter`: NONE / ISOLATED / SCATTERED / WIDESPREAD / EMBEDDED /
ORGANIZED. Advisory colour: NONE→GREEN, ISOLATED/SCATTERED→AMBER,
WIDESPREAD/ORGANIZED/EMBEDDED→RED.

### Classifier — coverage-first (the key ordering)

Per `classify_convective_character` (`analysis/sounding/convective.py`):

1. **EMBEDDED** if a majority of convective points sit under a BKN/OVC deck
   (can't see the cells to avoid them).
2. **Realized-coverage band** from the % of route points with *realized*
   convection — `showers_mm` (uniform across all models), GFS `convective_cover_pct`,
   or ICON/ECMWF convective geometry. ≤15% isolated, ≤40% scattered, else widespread.
3. **K-index / Total Totals** (numerous-storm potential) nudge the band up one
   step, never down.
4. **Forcing** (front co-located / synoptic ascent / strong shear) only relabels a
   *widespread* band as ORGANIZED.

**Why coverage-first, not forcing-first:** EDQT had a trough axis and 28–38 kt
shear (forcing present) yet was avoidable because a cap held it to a few realized
cells. Forcing-first would have mislabelled it ORGANIZED→RED. Coverage-first keeps
it ISOLATED→AMBER, matching ground truth; a genuine squall line still goes RED
because it has *widespread realized showers*. Shear stays a *severity* signal
(it makes cells nasty, not numerous).

### Below-base clearance — an altitude *modifier*, not a band driver (#298)

The classifier above is altitude-agnostic — coverage sets the band. #298 adds a
below-base avoidability note **after** the band is decided, in the *evaluator*
(`_below_base_geometry`/`_format_below_base`), leaving `classify_convective_character`
untouched. It is **annotate-only**: it never changes the colour, and fires **only
on ISOLATED/SCATTERED** (the bands that are already "avoidable"). This mirrors the
severity-side overfly filter (`top_clearance_ft`, default 2000 ft) but from below,
reusing the same 2000 ft default as a tunable `base_clearance_ft`.

**The asymmetry (deliberate):** an above-tops buffer is a genuine vertical out —
you *overfly* in clear air. A below-base buffer is only "*more circumnavigable*"
(see-and-avoid under the cells), **never** a vertical out: precip shafts, gust
fronts/downbursts, and lowering bases/vis all live below cloud base. So below-base
relieves downward pressure on the note's wording but is not symmetric to overflying.

**The VMC gate (the load-bearing correctness check):** "below the bases" only buys
see-and-avoid if the layer you'd actually fly — cruise up to the cell base — is
genuinely VMC. `_vmc_below_base` returns False when a **BKN/OVC** cloud layer
overlaps that band (you'd be descending *into* cloud — the embedded case from
below). Only BKN/OVC breaks VMC (FEW/SCT is see-and-avoid-compatible); bulk
low/mid cover is **not** used here because at cumuliform bases it reflects the
cells' own cu and would over-suppress a genuinely clear sub-base layer.

**Tower-not-resolved → no softening.** When a realized cell's model-native base is
`None` — the `nwp_precip` ghost column (firing `cp`, no diagnosed tower), the
`nwp_lcl_top` path without an LCL, the CAPE fallback, or non-GRIB models — the
geometry is unmeasurable, so the note degrades to an honest *"cell depth
unresolved — below-base clearance not assessable"* rather than claiming a
clearance. **Precedence is safety-first**: within-layer (cruise inside a cell) >
deck-below-cells (IMC) > unresolved > the positive clear/marginal notes, so a
softer phrase can never mask a worse geometry, and a single unresolved or
non-VMC cell on the route suppresses the "more avoidable lower" hint.

### Signals, and the per-model asymmetry

- **`showers_mm`** is the uniform realized-convection signal (fetched for every
  model — corrected a stale doc note in §4 claiming it wasn't).
- **K-index / Total Totals** are coverage/numerosity indices, MetPy-derived for
  all models. ECMWF additionally delivers **native `kx`/`totalx`** (a1 GRIB, full
  IFS resolution); these are decoded into `nwp_k_index`/`nwp_total_totals` and
  **preferred over the MetPy values for ECMWF** (kept as a separate NWP signal,
  not folded into the severity tier). `kx` is delivered in Kelvin, so it is
  normalized to °C via `_k_index_to_c` (§14 / #283 established the unit) before
  the K≥40 nudge — feeding it raw would fire the nudge unconditionally; Total
  Totals is offset-immune. ICON publishes no native K/TT (its 28-level
  full-sounding replacement makes MetPy K/TT trustworthy anyway).

### Digest wiring + guardrail

The advisory flows into the digest context automatically; `briefer_v1.md` instructs
the LLM to let character drive *how it describes* convection (circumnavigable VFR
for isolated/scattered; impractical for widespread/organized/embedded) without
changing the colour. A conservative deterministic backstop
(`check_convective_vfr_consistency`) flags only a same-sentence convective-term +
absolute-VFR-impractical-term co-occurrence when the character advisory is AMBER —
narrow on purpose so it doesn't fire when VFR is impractical for cloud/airport
reasons.

### Real-world validation needed

- EDQT→EDDS 2026-06-16 should read ISOLATED/SCATTERED (AMBER); a documented
  squall-line/MCS day should read WIDESPREAD/ORGANIZED (RED); an embedded-CB-in-
  stratiform day EMBEDDED (RED). Tune `isolated_max_pct` / `scattered_max_pct` /
  `embed_min_nm` (`embed_pct` until #568 / §26b) / `organized_shear_kt` and the
  `showers` point threshold against
  radar/lightning/PIREPs.
- ECMWF native `kx` is delivered in Kelvin (per §14 / #283) and is normalized to
  °C via `_k_index_to_c` before use; `totalx` is offset-immune and used as-is.
  (The earlier "pass-through, no conversion" assumption was corrected when #283
  and #294 merged.)

### Files changed

`models/analysis.py` (`ConvectiveCharacter`, `HourlyForecast.nwp_k_index/`
`nwp_total_totals`, `ThermodynamicIndices.nwp_k_index/nwp_total_totals`),
`analysis/sounding/convective.py` (`classify_convective_character`, `ConvCharPoint`),
`analysis/sounding/__init__.py` (copy native K/TT onto indices),
`analysis/advisories/convective_character.py` (new evaluator), `_helpers.py`
(`showers_at_point`), `advisories/strings.py`, `digest/guardrails.py`,
`configs/weather_digest/prompts/briefer_v1.md`, `fetch/grib/decode.py` +
`__init__.py` + `fill.py` (ECMWF kx/totalx decode + plumb). Tests:
`tests/test_convective.py`, `tests/test_digest_assertions.py`,
`tests/test_ecmwf_sample.py`.

**#298 below-base clearance (this iteration):** `ConvCharPoint` gains
`convective_base_ft`/`convective_top_ft`/`vmc_below_base`;
`analysis/advisories/convective_character.py` gains `_vmc_below_base`,
`_below_base_geometry`, `_format_below_base`, the `base_clearance_ft` param, and
the annotate-only wiring; `advisories/strings.py` adds 5 keys (en/fr/de/es).
Tests in `tests/test_convective.py` (`_below_base_geometry` / `_vmc_below_base`).
`classify_convective_character` is deliberately **untouched** (annotate-only).

---

## 16. Digest colour may step down for ISOLATED/SCATTERED convection

**Date:** 2026-06-26
**Status:** Implemented (digest prompt `briefer_v2.md`). LLM-briefer behaviour
change only — the deterministic `convective` and `convective_character`
advisories are unchanged. This is the *consumption* decision §15 deferred.
**Context:** §15 added the avoidability axis but deliberately left **severity
owning the overall colour** — `briefer_v1.md` said the character advisory "never
changes the overall GREEN/AMBER/RED". Pilot debriefs kept reporting the residual
over-warn on isolated-cell days, e.g. `edds_norfe…edkl` 2026-06-21: *"The
redflagging for VFR flights is strange. There have been some thunderstorms, also
heavy ones, but isolated and easily to circumnavigate. Nice VFR flight."* Two
compounding causes: (a) packs generated before §15 carried no character advisory
at all; (b) even with it present, the prompt forbade it from moving the colour,
and the `conservative` guidance preset independently reads "a single RED aggregate
advisory is a strong signal toward RED".

### The decision

In the digest prompt the two convective axes are **weighed together for the
overall colour**:

- Activity RED + Character **ISOLATED / SCATTERED** → overall **AMBER** on
  convection alone (a highly-localised, avoidable hazard), **unless another
  advisory is independently RED** (VFR Feasibility, Cloud Tops, Icing) — then the
  RED is attributed to that actual cause, not to convection.
- Character **WIDESPREAD / ORGANIZED / EMBEDDED** → overall **RED** on convection
  stands.
- **Fallback when no character advisory is present** (older packs, or a model
  without one): if CAPE-derived risk is RED/HIGH but the models' own convective
  cover is ~0% / flagged "not corroborated" in the per-model cross-check, treat
  as isolated and uncertain-to-trigger → AMBER.

The deterministic advisories are untouched; only the LLM's colour synthesis
changes.

### Validation (A/B on real prod packs, sonnet-4-6 @ T=0)

Regenerated each pack's context with current code (so the character advisory is
present), held it constant, and replayed through v1 vs v2:

- **16-pack "TS=better" debrief cohort** (pilots reported convection milder than
  forecast): v1→v2 flipped **7 RED→AMBER with zero spurious moves** (no upgrades,
  no non-convective downgrades). A further ~6 were already corrected by the mere
  presence of the character advisory (they pre-dated §15).
- **Safety — big systems held RED:** every sampled EMBEDDED pack (`klit_klnk`
  2026-04-24 d3/d4, `lfqa_djl_lsgl_lipv` 2026-06-02 d1) stayed **RED** under v2;
  the one WIDESPREAD pack was already AMBER and stayed AMBER. The
  WIDESPREAD/ORGANIZED/EMBEDDED→RED branch is intact.
- Sample skew: of 16 sampled convective-RED packs, ~11 grade isolated/scattered,
  ~4 widespread/embedded — the change only relaxes the isolated/scattered
  majority.

### Known weakness / follow-up

A `ifr_feasibility` (or other feasibility advisory) that is *itself*
convection-derived can still anchor the colour at RED — observed once
(`edds_norfe…edkl` d2 held RED while its five sibling leads flipped). The guard
should clarify that a feasibility advisory whose own driver is the convection
does not count as the "independent" RED. Deferred (needs its own re-validation).

### Rejected options

- **Make character lower the deterministic `convective` colour** (in the advisory
  layer): rejected — the advisory chip RED ("dangerous convection on route") is
  correct as a hazard signal; the over-conservatism is in the *narrative
  synthesis*, so the fix belongs in the digest, preserving §15's
  severity/character separation.
- **Relax the `conservative` guidance preset instead:** rejected — would broaden
  far beyond convection; the convective exception is specific and lives better as
  a base-prompt rule.

### Files

`configs/weather_digest/prompts/briefer_v2.md` (active prompt at the time;
`briefer_v1.md` kept for rollback/diff), `configs/weather_digest/{default,openai}.json`
(repointed `briefer` → v2). Builds on §15 (`analysis/sounding/convective.py`
`classify_convective_character`).

> **Prompt pointer moved 2026-08-04 (commit `09d02f02`).** `default.json` now
> points at `briefer_v3.md`, which is v2 with the `{guidance}` block relocated
> from the head to a trailing "Assessment calibration" section so every guidance
> preset shares one prompt-cache prefix. The convective colour rules decided here
> are carried through verbatim — this was a caching change, not a meteorological
> one. `openai.json` is still on v2, so check which prompt a given provider run
> used before attributing a colour to this decision.
>
> **Superseded in part 2026-10-09 (§44, #717).** `briefer_v4` keeps this colour rule but
> requires the text to name any waypoint where a model scheme fires before calling the
> convection uncorroborated.

---

## 17. Wet-bulb precipitation phase boundaries realigned to the melting-physics convention

**Date:** 2026-07-01
**Status:** Implemented.
**Context:** The full validation review (testing-accuracy-review.md session 2) found
the per-level wet-bulb phase classifier (`precipitation.py
_level_phase_from_wet_bulb`) used bands shifted several degrees cold of the
literature: `Tw < −5 °C → SNOW`, `−5 ≤ Tw < 0 → MIXED`, `Tw ≥ 0 → RAIN`. Both
edges were physically wrong: falling snow does not melt at sub-zero wet-bulb
(evaporative cooling holds the hydrometeor at Tw, so there is no "partial
melting" at Tw −3 °C), and snow routinely survives to Tw ≈ +1 °C, so labelling
Tw +0.5 as pure RAIN dropped real wet-snow situations out of the snow band.

### The decision

One convention for both the per-level classifier and the surface fallback
(which already used it): **melting begins at Tw > 0 °C and completes near
Tw ≈ +1.3 °C** (Matsuo & Sasyo 1981; the same wet-bulb convention used in
common NWP precipitation-type post-processing).

- `Tw < 0.0 °C → SNOW`
- `0.0 ≤ Tw ≤ 1.3 °C → MIXED` (melting band / wet snow / sleet)
- `Tw > 1.3 °C → RAIN`

Constants `_TW_SNOW_MAX_C = 0.0` / `_TW_RAIN_MIN_C = 1.3`; the surface-phase
fallback in `_determine_surface_phase` now calls the shared classifier (its
values were already 0/1.3 — the aloft classifier was the outlier).

### Exposure honestly stated

The en-route precipitation advisory (§11b) was **mostly shielded**: it grades on
`surface_phase`, whose primary path is the model's own rain/snow split, and
whose Tw fallback already used 0/1.3. Also `enroute_precip._SNOW_PHASES`
includes MIXED, so the mislabelled −5..0 band still counted toward snow extent.
The real leaks were:
1. **Wet snow (Tw 0..+1.3) read RAIN** in the per-level classification — under-
   warn in the one band where snow is stickiest (airframe adhesion), affecting
   any consumer of `precipitation_zones` / `DerivedLevel.precip_phase`.
2. **The digest narrative** — zones flow into the LLM prompt
   (`digest/prompt_builder.py`, `digest/text.py`), so a pure-snow column at
   Tw −3 was narrated as "mixed" (which suggests freezing-rain-adjacent
   concerns the profile does not support).

### Direction of change

Strictly conservative for the snow/mixed hazard band: everything previously
SNOW or MIXED stays in `_SNOW_PHASES`; the 0..+1.3 band moves RAIN → MIXED
(more warning); −5..0 relabels MIXED → SNOW (more honest, same grading).

### Real-world validation needed

- A marginal wet-snow day (surface Tw +0.5..+1) — confirm the snow/mixed extent
  now ambers where METARs report SN/RASN while the old code read plain rain.
- The ice-fraction path (GRIB CLWMR/ICMR) takes precedence where available and
  is unchanged; spot-check a mixed-phase GRIB case for zone-boundary agreement
  between the two paths.

### Files changed

`src/weatherbrief/analysis/sounding/precipitation.py`
(`_level_phase_from_wet_bulb`, `_determine_surface_phase`),
`tests/test_precipitation.py` (exact-boundary pins at 0.0 and 1.3, fallback
consistency test).

---

## 18. Convective advisory colour: NWP-native grade with a DD-trigger AMBER cap (removing the full DD floor)

**Date:** 2026-07-16
**Status:** Implemented (#442). Supersedes the §4/§14 advisory-level DD-floor
behaviour. **Extended by §26a (#568):** the cap keys on the DD-vs-NWP
cross-check, which needs an NWP assessment to compare against — so it did not
fire for a model with *no* native track at all, and that model's DD tier went
uncapped to RED. §26a closes that hole.
**Context:** Follow-up to the ICON `rain_con` firing-gate fix (decoded under
cfgrib shortName `crr`, not `rain_con`, commit `60f7036b`). That fix is what
finally makes ICON's model-native convective tier trustworthy enough to grade on
directly — the NWP scheme can now be *held down* by realized-dry evidence
(`convective_precip_mm_h ≤ 0.1`) instead of every deep ICON tower riding at full
tier forever. With all three models now carrying a realization signal, the
advisory-level DD floor became the dominant remaining false-alarm source.

### The problem with the DD floor

The convective advisory grades each model at
`graded_risk = max(NWP-scheme tier, DD-thermo tier)` (`convective.py`,
`floored_by_thermo`). The DD/CAPE thermo track is conservative in practice (§4
documents the realizable-CAPE work that already tempers it, but it still
over-reads on loaded-but-unforced air masses). Because the floor takes the
`max`, a point where the model's own convective scheme is **quiet** can still be
floored to **RED** on DD alone — the exact loaded-gun false alarm §4 reasoning-2
deliberately accepted as the safe direction. In the field that asymmetry fires
too often: a capped Continental summer sounding reads red on CAPE the models
never realize.

Dropping DD entirely is not acceptable either: a genuine "DD loaded, NWP green"
divergence must not vanish silently.

### The decision

Grade the colour from the **NWP-native tier only** (no full floor), with two
rules layered on top:

> **(1) DD-trigger amber.** If the NWP tier is **green** (below `min_risk`) **and**
> the DD-vs-NWP cross-check returns `dd_not_corroborated` (DD MODERATE+ while the
> model's own scheme is quiet — no convective precip above the firing gate,
> low/no cover, no deep tower), **upgrade that point to AMBER only** — never RED —
> with `reason_code = "dd_trigger"`, tier capped at MODERATE (so a DD HIGH never
> renders "peak HIGH" under an amber colour).
>
> **(2) MODERATE+ amber floor.** Any MODERATE+ point that reaches cruise (real NWP
> MODERATE or a dd_trigger) forces the advisory to **at least AMBER**. The
> per-model colour otherwise runs through the existing coverage thresholds
> (`affected_pct_amber` 20 %, `affected_pct_red` 50 %) on the LOW-floor extent —
> but those were calibrated **with** the old DD floor inflating that extent.
> Without the floor, an isolated-but-real MODERATE tower (8 % of route) or a
> dd_trigger amber would fall below 20 % and read GREEN despite a "MODERATE+ peak
> MODERATE" headline — colour contradicting text, and the divergence note
> unsurfaced. The floor keeps MODERATE convection a *watch*.

Colour provenance after this change:

- **RED** — only from the model's own NWP track: a **HIGH** tower anywhere, or its
  own **MODERATE+ coverage crossing the red threshold** (≥ 50 %). A `dd_trigger`
  point is explicitly excluded from the red-coverage count, so **DD alone can
  never produce a red** — it can only raise green→amber.
- **AMBER** — any MODERATE+ reaching cruise (real or dd_trigger), or LOW-floor
  coverage over the amber threshold.
- **GREEN** — everything else (including convection topping out below cruise).

The dd_trigger amber is bound to the *exact* condition that emits the
`convective_cross_check` note (`convective.py::convective_cross_check`,
`dd_not_corroborated`). Colour, note, and reason are therefore one condition and
cannot diverge — "why amber?" is answered verbatim by the surfaced note.

### Known limitation (calibration item)

A **shallow NWP MODERATE + deep DD HIGH** point falls in a gap: the NWP is not
green (so `dd_trigger` does not fire) yet its own tower tops below cruise (so the
below-cruise filter greens it), and the cross-check's "neither active nor quiet"
band (tower FL120–200, cover 10–25 %) stays silent — so the DD's deeper reach is
not surfaced even as amber. Rare configuration; flagged for the calibration pass
rather than special-cased now (test:
`test_shallow_nwp_moderate_below_cruise_greens_despite_deep_dd`).

### Truth table (motivating flight: EGTF→LFAT→LFQA 2026-07-17)

| Model | NWP tier | DD tier | Floor (today) | NWP-native + DD-cap (#442) |
|-------|----------|---------|---------------|----------------------------|
| ECMWF | HIGH (`cp` 0.37 mm/h — wet) | LOW | RED | **RED** — own scheme fires a realized tower |
| ICON  | MODERATE (`crr` realized) | MODERATE | AMBER | **AMBER** — NWP tier |
| GFS   | quiet (cover ~3%, no tower) | MODERATE (CAPE 348) | AMBER (DD floor) | **AMBER** — reason = "DD MODERATE not corroborated" |

The colours match the old floor here (verified reproducing this pack), but the
*provenance* changes: GFS is now amber via a named `dd_trigger` + the surfaced
DD-vs-NWP note rather than an anonymous floor, and the loaded-gun path can no
longer escalate to red on DD alone. Note the **MODERATE+ amber floor** is what
keeps ICON and GFS at AMBER — without it, dropping the DD floor shrank the
LOW-floor coverage below the 20 % amber threshold and both fell to GREEN despite
their "MODERATE+ peak" headline (the wrinkle that rule fixes).

### Reasoning

1. **Colour should mean what it says.** The app directs attention, it is not a
   go/no-go verdict. RED = "expect it" belongs to a corroborated storm (the
   model's own scheme firing HIGH); AMBER = "watch for it" fits a loaded-but-
   uncorroborated environment. Mapping DD-only concern to amber aligns the colour
   with its meaning and with the progressive-depth philosophy.
2. **Two false-alarm cuts at once.** No DD-driven reds, and — because the trigger
   is MODERATE+ via the cross-check — DD LOW stops flooring anything at all.
3. **DD is demoted, not silenced.** Its voice survives as the amber + the
   cross-check note in both the advisory and the digest (the digest already emits
   `convective_cross_check` unconditionally, `prompt_builder.py`), so the "model
   not realizing it" signal still reaches the pilot and the LLM.
4. **Single source of truth preserved.** The DD-vs-NWP convective comparison
   already lives only on the convective advisory's inline `cross_check` (the
   `dd_nwp_agreement` advisory dropped convective at #283 — see advisories.md).
   Binding the amber to that same check keeps one code path.

### What this reverses / supersedes

- **§4 reasoning 2 ("loaded gun on potential, safety asymmetry")** — that
  asymmetry stays *inside the per-model DD thermo tier* (a capped gun is still
  scored on potential CAPE, never softened by ML). What changes is the
  **advisory-level** consequence: a loaded DD tier no longer floors the *colour*
  to red when the model scheme is quiet — it caps at amber. The DD tier itself is
  unchanged.
- **§14 / advisories.md "grade floors at the DD (thermo) tier"** — replaced by the
  NWP-native grade + DD-trigger amber cap described here.

### Consequences (accepted)

- **NWP-amber + DD-HIGH stays amber.** The upgrade rule only lifts *green* NWP, so
  the sole route to red is NWP HIGH itself. Consistent with the invariant.
- **A genuinely dangerous all-models-under-firing sounding grades amber, not
  red.** This is the real trade: we bet amber gives sufficient attention, backed
  by the named cross-check note. Revisit if verification shows missed corroborated
  events under an all-quiet-NWP regime.
- **Green-with-divergence must still surface the note.** Today the inline note is
  built only for *affected* points; the DD-trigger amber makes the point affected,
  so the note surfaces. Guard this in tests.

### Implementation (#442)

- `analysis/advisories/convective.py`:
  - Replaced the `floored_by_thermo` block (`graded_risk = max(NWP, DD)`) with
    `graded_risk = conv.risk_level` (NWP-native).
  - Added the DD-trigger branch inside the below-`min_risk` (green NWP) path:
    `xc.direction == "dd_not_corroborated"` → `graded_risk = MODERATE`,
    `reason_code = "dd_trigger"`, and a `dd_trigger_count` tally.
  - In the status computation: exclude `dd_trigger_count` from the RED-coverage
    test (DD never reds), then floor a MODERATE+ point (`affected_mod > 0`) at
    AMBER (the coverage-recalibration wrinkle above).
- `reason_code` token `thermo_floor` → `dd_trigger` (`models/advisories.py`;
  no TS switch depends on the value).
- `convective_character` — unchanged (already NWP-cells-only, orthogonal to
  severity, §15).
- Downstream surfaces (cross-section RED/AMBER cutouts §373, digest assessment,
  iOS, MCP) inherit from the single grade — no per-surface change.
- Tests: `test_reason_codes.py` (dd_trigger amber, LOW-NWP-not-floored),
  `test_evaluators.py` (below-cruise via thermo EL; shallow-NWP limitation),
  `test_method_provenance.py` (method stays `nwp`). Full suite green.
- Deferred: optional `dd_amber_min_risk` param (default MODERATE) for eval-corpus
  tuning; the shallow-NWP+deep-DD gap above.

### Cross-check surfacing (follow-up, same PR family)

The per-model `cross_check` note (advisory + digest) was reworked twice as a
follow-up:

1. **Plain, layer-named copy.** Dropped "corroborated"/"DD"/"NWP scheme" for the
   cross-section toggle names — *"Thermo Convective shows MODERATE instability,
   but the model's own NWP Convective forecast is quiet"* — so a pilot can pull up
   exactly those two overlays. Web header → "Convective signals disagree" + a
   muted tappable `ℹ` summary-card tag when a note is present.
2. **Driver-anchored, ≥2-tier gate.** The old route-wide "dominant divergence"
   scan surfaced a note about *any* stretch where the signals differed — which
   read as contradicting the grade (e.g. "ICON red" next to "ICON's NWP quiet",
   where the quiet stretch was a *different* 9 nm than the red-driving towers).
   Now the note compares `convective_nwp` vs `convective_thermo` **at the
   grade-driving (peak) point only**, and fires **only on a ≥2-tier gap**
   (same-or-one-off = normal method spread). It names the driver: NWP-higher →
   "NWP Convective drives this — Thermo Convective shows only {DD}"; DD-higher
   (the `dd_trigger` case) → "Thermo Convective … but the NWP forecast is quiet
   here". This makes the note *explain* the grade instead of contradicting it,
   and reuses the peak/highlight tracking already computed for `peak_dist_nm`.

### Real-world validation needed

- Replay the eval-digest corpus old-vs-new (same config) and confirm the red→amber
  moves are all loaded-gun/quiet-NWP cases, not corroborated events being
  under-graded.
- Watch for any all-quiet-NWP sounding that *did* produce observed convection
  (lightning/METAR-TS) — that is the case the removed floor was protecting, and
  the one that would argue for a narrower cap.

---

## 19. ICON-D2 explicit-convection track: reflectivity-driven firing with corroborated severity

**Date:** 2026-07-21
**Status:** Implemented (#462, building on the #456/#461 D2 slot).
**Context:** ICON-D2 is convection-permitting — it runs **no deep-convection
parameterization**, so the diagnostics the icon slot's NWP convective track
grades on elsewhere (`hbas_con`/`htop_con` geometry, `rain_con` realization)
either 404 on the D2 feed or silently change meaning. #461 deliberately shipped
those fields **unfetched** on D2 (missing-data semantics); until this entry, a
D2-sourced icon slot therefore had *no* model-native convective signal at all.
Deep convection in D2 lives in explicit storm fields — simulated reflectivity,
echo top, lightning potential, updrafts — a different *kind* of signal,
carried end-to-end as its own track (`NWPExplicitConvectiveDiagnostics` payload,
`assess_convective_explicit`, `method="nwp_explicit"`) and never blended into
the parameterized concepts.

### The decision — v1 firing/severity table

**Superseded by the 2026-07-21 amendment at the end of this section (#466/#467):
the corroborator algebra is now LPI-primary, CAPE/UH are narrative-only, the
≥ 50 dBZ row no longer bypasses corroboration, and a bright-band gate was added.
The v1 table is retained below as the historical baseline the amendment argues
against.**

The firing signal is `dbz_ctmax` (column-max simulated reflectivity, max over
the previous hour), reduced to a **corridor maximum** over a ~10 NM route
buffer. The corroborator set C (each channel counts 1 when **complete AND over
threshold**): `lpi_max ≥ 1 J/kg` (≥ 5 counts 2) · `w_ctmax ≥ 10 m/s` ·
`cape_ml ≥ 500 J/kg`. (A fourth corroborator, `grau_gsp ≥ 0.5 mm`, shipped in
#462 but was dropped in #468 — see the update block below.)

| Corridor `dbz_ctmax` | \|C\| = 0 | \|C\| = 1 | \|C\| ≥ 2 |
|---|---|---|---|
| < 35 dBZ | no fire | no fire | no fire |
| 35–44 dBZ | **no fire** — "echo present, likely stratiform/melting-band" note | MARGINAL | MODERATE |
| 45–49 dBZ | MODERATE | MODERATE | HIGH |
| ≥ 50 dBZ | HIGH | HIGH | HIGH |

These are **calibration starting points, not physical constants** — revisit
against the #462 validation cases (2026-06-27 EGTF→LFAT→LFQA, 2026-06-21
LFMD→EGTF hits; stratiform bright-band quiet controls). `|uh_max| ≥ 25 m²/s²`
is a rotation/character **note only** in v1 —
HRRR updraft-helicity thresholds are NOT portable (2–8 km layer here vs
HRRR's 2–5 km).

### Hard rules carried into code (each with a test)

1. **Echo top is not a cloud top.** The 18 dBZ echo top sits *below* the
   physical storm top (anvil ice reflects weakly). The explicit assessment sets
   `top_ft=None` unconditionally, so the overfly-clearance filter
   (`top_ft + clearance ≤ cruise`) structurally cannot consume it — it would
   err in the dangerous direction ("safe to overfly" under a higher anvil).
   The value travels only as the dedicated `echo_top_18dbz_ft` detail field;
   D2 cells render with unresolved vertical geometry (ghost column).
   The Pa→ft conversion stays on **one datum per hour**: log-pressure over the
   hour's own geopotential column, extrapolated along the nearest two levels
   when the echo sits above the aviation slice, rather than switching to ISA
   pressure altitude mid-field (adopted from the parallel PR #465
   implementation of this issue). A metre-datum column and ISA disagree by
   hundreds of feet, so flipping between them across route points would make
   echo tops incomparable. ISA remains the fallback only when the hour carries
   fewer than two levels with heights.
2. **Never linearly interpolate dBZ** (logarithmic). Corridor-max extraction at
   decode replaces per-point bilinear sampling entirely for these fields, and
   they are registered as explicit SKIPs in both the time-axis fill and the
   spatial interpolator.
3. **Interval maxima attach to `(H−1, H]`.** The hourly echo top is
   *constructed*: min pressure across exactly the four 15-min `min_pres`
   windows ending at H−45 … H (three live in file f(H−1) — the sole reason
   D2 sets `needs_predecessor_step` since `grau_gsp` was dropped in #468).
   A missing quarter
   degrades `echo_top_complete` — never a partial min presented as the hourly
   value. No hold-over fill: a 1-hour maximum from a failed hour has no
   covering interval (contrast the ECMWF gust precedent, whose window spans
   the gap), so a missing hour stays honestly unavailable.
4. **Graupel ≠ hail** — wording everywhere is "graupel / strong mixed-phase
   core", including the `_severity_modifiers` freezing-level+CAPE heuristic,
   which is rephrased on the explicit track (its "hail risk" string is a
   parameterized-era proxy; D2's mixed-phase signal does not discriminate
   hail). This wording rule stays even though the `grau_gsp` corroborator
   itself was dropped in #468 (below): the freezing-level+CAPE modifier is
   thermodynamic, not tied to any graupel channel.
5. **None ≠ 0 (#421), per tier.** Completeness means "valid unmasked corridor
   cells decoded", not "file downloaded": an all-masked corridor is
   UNAVAILABLE; a −150 dBZ encoder floor is genuinely QUIET (normalized to
   `None` + `detection_complete=True`). `detection_complete=False` produces
   **no assessment at all** (`convective_nwp=None` +
   `convective_explicit_unavailable=True`) — never an NWP NONE ("scheme
   quiet"), never a "quiet scheme" reading in cross-checks, never a CAPE-only
   fallback presented as D2's explicit verdict. To make that reachable, the
   enrichment **always attaches a payload** for every in-window D2 hour —
   with all channels None and every completeness flag False when nothing
   decoded — because payload *presence* is the mode signal: a payload-less
   hour would silently fall back to the parameterized path, which on D2
   (scheme fields unfetched, #461) structurally reads as a quiet scheme,
   turning a one-hour fetch hiccup into fake-quiet (PR #463 review). Grading then falls back to the
   thermo track, truthfully badged. Incomplete corroborator channels never
   move the tier in either direction — |C| counts only complete channels, and
   a zero on one channel never suppresses positive evidence on another.
6. **No CIN suppression of a simulated echo.** The model already convected;
   penalising the echo on surface/ML CIN would be circular — same reasoning as
   the `nwp_precip` path (§14).

### Rejected alternatives

- **Mapping `hbas_sc`/`htop_sc` (shallow scheme) into convective_base/top** —
  would show a benign fair-weather-cumulus top during a real storm (#461).
- **Feeding D2 `rain_con` into `convective_precip_mm_h`** — near-zero even in
  severe explicit storms; would read "quiet" exactly when D2 sees a storm.
- **Per-point bilinear sampling of the storm fields** — a cell between 10 NM
  route points (or displaced a few km by timing error) vanishes, making the
  2.2 km model *less* likely to fire than coarse models. Corridor extrema
  instead; recorded as such in the payload docstring.
- **Reflectivity alone (no corroborators)** — 35–44 dBZ is reachable by
  stratiform rain and melting-band bright-band; the quiet controls exist
  precisely because "fires at least as early as EU" alone rewards false
  alarms. Hence the corroborated middle rows and the C0 no-fire band.
- **dbz_cmax (instantaneous) as the core field** — a brief core between hourly
  samples would be missed; the hour-max `dbz_ctmax` is the firing signal
  (dbz_cmax left unfetched in v1).
- **`tcond10_mx`** — deferred from v1 (no payload field); the "10" is the
  −10 °C isotherm, not 10 g/kg — revisit with calibration. Now the leading
  candidate to *replace* the dropped `grau_gsp` corroborator (#468 below):
  column condensate above the −10 °C isotherm is the mixed-phase-core column
  property, and unlike surface graupel it co-locates with the reflectivity
  cores.
- **Sharing the cloud-diag cache blob + V2→V3 key bump** (the issue's sketch)
  — the explicit fields live in **per-variable blobs** with their own key
  (`ICON_D2_EXPL_<VAR>_V1`) instead: the decoder must know which physical
  field it is reading without trusting eccodes shortNames, several files are
  multi-message sub-hourly (message-level `stepRange` selection, never a
  cfgrib blob merge), and the cloud-diag blob's content is then unchanged so
  no bump is needed — warm caches stay schema-correct.

### Aggregation — explicitly NOT decided here

A lone D2 explicit cell against quiet coarse models still aggregates GREEN
under majority rules. The proposed "high-confidence D2 explicit convection
floors the aggregate at AMBER" changes aggregation semantics → decide inside
the #442 grade framework with its own entry. The per-model D2 tier is fully
visible in the per-model breakdown regardless, and the explicit DD-vs-model
cross-check (`_explicit_cross_check`) surfaces "ICON-D2 explicitly develops a
cell; thermodynamics quiet" divergences per point.

### Domain-gate hardening (carried from #461 review)

The delivered D2 regular-lat-lon files are `regular_ll` with no rotated-pole
metadata and ~17 % bitmap-masked corner cells. A route can pass the #461 bbox
gate yet clip masked cells. The gate now also requires the route's **entire
corridor buffer** to lie in valid cells, tested against a cached validity mask
built once from a delivered message's bitmap (testing the actual product was
preferred over hardcoding DWD's rotated-pole constants). Mask unavailable →
fail-open to the bbox gate (behaviour then no worse than #461 — masked corners
decode as unavailable, not wrong); corridor clips masked cells → the whole
slot falls back to ICON-EU, same all-or-nothing rule as the bbox.

A corridor can be clipped **two** ways, and both now read UNAVAILABLE: by
bitmap-masked cells inside the buffer, and by the **outer grid boundary**. The
second one was initially missed (external #462 review of PR #463) — the index
window is built with `searchsorted`, which silently truncates at the array
bounds, so a point within one corridor radius of the domain edge reduced over
a partial buffer and still reported `detection_complete=True`. It also
defeated the mask gate outright: the gate compares valid-cell against
all-cell counts inside the buffer, and at the boundary both gathers clip
identically, so they can never disagree. `_d2_corridor_window` now requires
the whole buffer to lie inside the grid extent before either check runs.

### Update (#468): `grau_gsp` dropped from the corroborator set

**Date:** 2026-07-21
**Status:** Implemented (#468, amends the §19 v1 table above).
**Context:** The first live run of the explicit-convection track against real
DWD data (#467) showed `grau_gsp` reads ~always 0 on a warm-season route
corridor.

`grau_gsp` (shortName `tgrp`, paramId 231040) is **surface graupel
precipitation** — snow pellets that reach the ground — a `stepType=accum`
SURFACE field, not the **column** mixed-phase-core property #462 specified it
as. Nearly every deep convective core is graupel-laden aloft, but surface
graupel needs the pellets to survive the fall without melting, which in
warm-season convection they almost never do. Measured over the ESMX→EKRK
corridor (same valid time, three independent runs): hundreds of ≥45 dBZ cells
with LPI to 89 J/kg and updrafts to 23 m/s, and **exactly zero** surface
graupel at those cells. Where the field *is* nonzero it is tiny and orographic
(0.05 % of the domain, median 0.017 mm, clustered at 45.9–47.5°N over the
Alps) — a terrain confound, not a corridor-storm signal.

Consequences of leaving it in:
- The graupel corroborator could never realistically fire on a route corridor,
  so `|C|` effectively topped out at 3 (LPI ≤ 2, updraft, ML-CAPE) not 5, and
  where it *could* fire it was Alpine-biased.
- `strength_complete` was misleading: a valid `0.0` satisfied it, so the
  payload reported a healthy corroborator tier built partly on a channel that
  carries no usable information here.
- The error direction is toward **under-warning**, concentrated in the 35–44
  dBZ band where corroborators decide NONE / MARGINAL / MODERATE. At ≥ 50 dBZ
  nothing changes (dBZ alone gives HIGH), which is why the live ESMX→EKRK case
  still graded correctly and this stayed invisible to the tests (synthetic
  fixtures supplied their own graupel values).

**Decision.** Drop `grau_gsp` from `ICON_D2_EXPLICIT_CONV_VARIABLES` and from
the corroborator set; redefine `strength_complete` as `lpi_max + w_ctmax` both
valid. This removes a provably wrong input rather than recalibrating — but it
does alter `|C|`, so it lands as its own logged decision (related: #466
corroborator recalibration, #467 validation matrix). The whole `grau_gsp`
fetch / per-cell de-accumulation / decode machinery (`grau_gsp_cells`,
`icon_d2_hourly_graupel_mm`, `_d2_corridor_cell_map`, the `graupel_hour_mm`
payload field) is removed with it, so the tidy diff-then-reduce de-accumulation
described in the old rule 4 no longer exists. Bandwidth was **not** the
argument: `grau_gsp` is ~1.3 % of a D2 run's download.

**Follow-up (not done here):** evaluate `tcond10_mx` (column condensate above
the −10 °C isotherm) as the replacement corroborator — it is the column
mixed-phase quantity #462 wanted and will co-locate with the reflectivity
cores. It must clear the same three-run corridor test above before being wired
in, so it is deferred pending calibration.

### Amendment (2026-07-21, #466/#467): LPI-primary corroboration + bright-band gate

**Status:** Implemented. Supersedes the v1 firing/severity table above.
**Composes with #468 (immediately above), which landed first.** The two were
developed in parallel and agree: #468 removed `grau_gsp` outright as a provably
dead input, and this amendment independently demoted it from an independent vote
to LPI-embedded detail. Net result — the vote set is `lpi_max` (primary) with
`w_ctmax` as its **only** substitute, so the substitute path tops out at
|C| = 1 and **|C| ≥ 2 is reachable only via LPI ≥ 5**. The `|C| ≥ 2` column of
the v2 table is therefore an *electrification* column in practice, which is
deliberate: LPI is the one channel that actually integrates the mixed-phase
updraft the tier is trying to name.
**Context:** The v1 table shipped with #462 as calibration *starting points*
requiring validation before it could be trusted (its own "revisit against the
validation cases" caveat). Two independent pressures then landed together:

1. **The corroborator argument from the parallel PR #464 implementation** (the
   #466 issue body). DWD's LPI (Lynn & Yair) is essentially `∫ ε w² dz` with ε
   weighted by mixed-phase (graupel/ice) content in the charging zone — it
   *already integrates* updraft and graupel. Counting `lpi_max`, `w_ctmax` and
   `grau_gsp` as three independent votes triple-counts one mixed-phase updraft,
   so a moderately-electrified (or bright-band) cell can reach |C| ≥ 2 on
   physically one signal. And `cape_ml` is *environment*, not storm process: it
   duplicates the independent thermo track and let a 35–44 dBZ stratiform band
   upgrade to MARGINAL on ML-CAPE alone — the exact false alarm the quiet
   controls exist to catch.
2. **The #467 forward validation.** The #462 retrospective cases proved
   unrecoverable (DWD open-data keeps only the current D2 run; saved packs from
   those dates predate the D2 slot), so validation became *forward*. A live
   stratiform control (**EDDE→EDQD, 2026-07-21**, widespread non-convective
   rain) ran the D2-vs-forced-EU A/B and **the v1 table false-alarmed HIGH at 4
   of 8 route points** — 50–54 dBZ column-max with LPI ≈ 0, updraft ≤ 5.5 m/s
   and ML-CAPE ≤ 242 J/kg, while every other signal (its own LPI/updraft/CAPE,
   the thermo track, ICON-EU, GFS) said no convection. The 35–44 band this issue
   was *originally* about behaved correctly (43 and 36 dBZ, |C| = 0 → none). The
   hole was the **≥ 50 dBZ row bypassing corroborators entirely.**

### The decision — v2 table

| Corridor `dbz_ctmax` | \|C\| = 0 | \|C\| = 1 | \|C\| ≥ 2 |
|---|---|---|---|
| < 35 dBZ | no fire | no fire | no fire |
| 35–44 dBZ | no fire (stratiform note) | MARGINAL | MODERATE |
| 45–49 dBZ | MODERATE | MODERATE | HIGH |
| ≥ 50 dBZ | **MODERATE** | HIGH | HIGH |

Three coupled changes (`analysis/sounding/convective.py`):

**A. LPI-primary corroborator algebra** (`_explicit_corroborators`). |C| now
counts **storm-process** signal only:
- **LPI is the primary channel.** When present (complete), it votes alone:
  `≥ 5` → 2, `≥ 1` → 1. `w_ctmax` is then *narrative detail, not additive* — it
  is an ingredient LPI already integrates.
- **`w_ctmax` substitutes only when LPI does not vote** — LPI missing *or*
  present-but-below-floor. The substitute (`w ≥ 10 m/s` → 1) counts only when
  its own channel is complete-and-over-threshold. It is the only substitute:
  `grau_gsp`, the other v1 candidate, was removed in #468.
- **CAPE and UH are narrative-only, never votes.**

  *Completeness invariant (issue #466 note; rule 5 unchanged).* The substitution
  is **identical** whether LPI is missing or present-and-quiet, so an incomplete
  LPI channel can never *silently promote* w into counting beyond what a
  present-but-quiet LPI would give. A masked substitute channel (None) still
  contributes nothing.

**B. ≥ 50 dBZ no longer self-certifies.** `dbz_ctmax` is a **column max**, and a
strong melting-layer bright band in heavy stratiform rain reaches 50+ dBZ with
no convection in the column. |C| = 0 now caps the row at **MODERATE** (was HIGH);
|C| ≥ 1 restores HIGH.

**C. Bright-band gate** (`assess_convective_explicit`). When the 18 dBZ echo top
sits **< 10,000 ft above the freezing level** *and* |C| = 0 (no storm-process
corroboration), the high reflectivity is treated as melting-layer bright band,
not convection, and the fire is suppressed to **NONE** at any dBZ. Physically a
bright band sits *at* the melting layer, so its echo top is only a few kft above
the 0 °C level, whereas a real convective core carries hydrometeors far higher.
#467 measured the discriminator cleanly: **6.5–7.8 kft** in the stratiform
control vs **24–27 kft** in the ESMX real storms — a wide margin around the
10 kft threshold. This finally gives `echo_top_18dbz_ft` a real job while
preserving rule 1 (it never becomes `top_ft`, so it still cannot reach the
overfly-clearance filter). Freezing level is taken from the sounding's own 0 °C
crossing, falling back to the model-native / NWP-diagnostic freezing level.

Under B+C the EDDE→EDQD ≥ 50 dBZ false-alarm points go HIGH → MODERATE (table) →
NONE (gate); the 35–44 rows are unchanged; and the ESMX real hit (LPI 89, updraft
23, Δ ≈ 25 kft) stays HIGH. Both directions are pinned as regression tests in
`tests/test_convective_explicit.py` (`TestExplicitValidationMatrix`,
`TestExplicitBrightBandGate`, `TestExplicitLpiPrimaryAlgebra`).

### Rejected alternatives

- **Keep the v1 four-way independent |C|** (`lpi + w + graupel + cape`). Rejected:
  triple-counts the mixed-phase updraft LPI already integrates, and lets CAPE
  (environment) upgrade a stratiform band — the mechanism behind the #467 false
  alarm on the corroborated rows.
- **A straight swap to LPI-primary at #462 implementation time** (what PR #464
  proposed inline). Rejected then: the v1 table survived two external review
  rounds, so the firing algebra could not change without running the validation
  matrix under both schemes. That is why this landed as its own issue with a
  both-directions acceptance bar, not as a silent edit — the recalibration is
  now *earned* by the #467 run rather than asserted.
- **An unconditional bright-band gate** (suppress at Δ < 10 kft regardless of
  |C|), as the #467 comment framed it ("independent of the corroborator
  algebra"). Rejected in favour of gating on |C| = 0: a suppressor that can hide
  a *corroborated* cell is a dangerous false negative, against this codebase's
  under-warning-is-worse asymmetry and its "never silently hide a storm" bias.
  A shallow echo top and a firing LPI are physically contradictory (electrification
  needs ice aloft), so the two rarely conflict; when they do, the positive
  electrification evidence wins. On the #467 cases the outcome is identical
  either way (the false-alarm points are all |C| = 0), so no validated behaviour
  is lost by the safer gating.
- **A lower / higher Δ threshold than 10 kft.** 10 kft sits in the wide gap
  between the two observed populations (7.8 vs 24.4 kft). The one residual
  ambiguous case is the ESMX 45–49 dBZ |C| = 0 points already flagged as
  suspicious in #467 (Δ ≈ 9.8 / 12.6 kft): the 9.8 kft point is now suppressed,
  the 12.6 kft one stays MODERATE (the 45–49 |C| = 0 row). That is acceptable —
  MODERATE, not HIGH, for a 47.8 dBZ echo with LPI 0 and a 3.5 m/s updraft — and
  the threshold is a calibration knob to revisit as more forward cases land.

### Known interactions / follow-ups

- **Graupel is gone, not merely dead (#468, resolved).** This bullet originally
  read "`grau_gsp` freezes bitwise from ~f024, so the corroborator is
  effectively always 0" and treated it as a bug to fix. The #468 investigation
  landed a different and firmer diagnosis: `grau_gsp` is *surface* graupel
  precipitation, so it is ~always 0 under warm-season corridor cores by
  construction — nothing to fix, and it was dropped outright (see the #468
  section above). The LPI-primary scheme is unaffected either way: LPI carries
  the storm-process vote when present, and graupel only ever mattered as a
  substitute when LPI is absent/quiet, where its being 0 simply means `w` must
  carry it. No v2 grade on the validated cases changes. The consequence that
  *does* survive is the |C| ≥ 2 ceiling noted at the top of this amendment. If
  `tcond10_mx` is later wired in as the column replacement (#468 follow-up), it
  enters as a second substitute and restores a non-LPI route to |C| = 2 — that
  is a recalibration to validate, not a drop-in.
- **Aggregation is still not decided here** (unchanged from v1): a lone D2
  explicit cell against quiet coarse models still aggregates by majority — the
  "floor the aggregate at AMBER" question belongs in the #442 grade framework.
- **Still-outstanding #467 controls**: a winter graupel-shower day (needs the
  season) and a second/third convective hit before the thresholds are treated as
  fully calibrated rather than validated on one case each way.

---

## 20. Reconstructed geopotential columns anchor on a real height, not ISA

**Date:** 2026-07-26
**Status:** Implemented (issue #486)
**Context:** DWD ships no geopotential on ICON model levels
(`icon_eu_fetch.py: ICON_EU_VARIABLES`), so the entire ICON-EU / ICON-D2
sounding column is reconstructed by `_fill_missing_geopotential_height`
(`fetch/grib/decode.py`) from temperature and pressure alone. It anchored on
`pressure_hpa_to_altitude_m(p_surface_most)` — the ISA altitude of its own
lowest level — and integrated upward hypsometrically with dry-air layer
means. The function's own docstring had carried both simplifications as known
issues since it was written.

### Correcting the framing first

An external audit reported the ISA anchor as a **terrain** error: the whole
sounding shifted by the terrain-versus-ISA difference, "potentially thousands
of feet near high terrain". That mechanism is wrong and was not used to
justify this work. `pressure_hpa_to_altitude_m` maps *pressure* to height, and
the anchor level's pressure already encodes terrain — 795 hPa → 1999.6 m,
which is about the near-surface pressure over 2000 m terrain. The anchor lands
on terrain automatically; no terrain offset is imported.

### The real errors

1. **Anchor datum.** The error is that pressure surface's deviation from ISA,
   driven by MSLP and column mean temperature. Order **100–300 m** (roughly
   300–1000 ft) in a deep low or a cold column. Critically it is a *uniform
   column offset*: thicknesses come from the integration and are untouched.
   Since icing, turbulence and echo-top geometry depend mostly on relative
   thickness rather than absolute datum, the practical impact is smaller
   again — which is why this is a low-priority correctness fix, not a bug
   hunt.
2. **Dry-air layer mean.** Using T instead of virtual temperature
   under-estimates thickness by ~0.5–1 % in warm moist air, ~30–50 m surface
   → 500 hPa. Smaller in magnitude but *not* a pure offset, so arguably the
   more interesting of the two: it distorts the shape, and the shape is what
   the altitude-dependent analyses read.

### The decision

**A. Anchor on a real geopotential height where one exists.**
`build_pressure_levels_from_grib` takes an optional
`reference_heights_m` — `{pressure_hpa: height m}` for the same point and
valid time. `_replace_pressure_levels_from_grib` fills it from the hourly's
**outgoing** pressure levels, read before the GRIB replacement overwrites
them. Those are Open-Meteo's values for the same model, point and hour, and
they carry a real `geopotential_height_m`.

Only the surface-most shared level is used, and only as a datum. Seeding
every matching level would let the reference dictate the column's
thicknesses; it comes from a different run of the same model, so small
disagreements would appear as kinks in the profile. One datum keeps the shape
entirely GRIB-derived and moves the column rigidly. Levels *below* the datum
are now integrated downward rather than left stranded on the old ISA anchor.

The ISA fallback stays for the case where no reference is available (nothing
delivered heights) — it is the only thing left to anchor on.

**B. Virtual temperature in the layer mean.** `_virtual_temperature_k` computes
`Tv = T / (1 − (e/p)(1 − ε))` with vapour pressure from the Magnus formula
already used for dewpoint in `_convert_raw_sounding`. Falls back to T when RH
is absent.

### Why not fetch ICON `ps` + orography

The issue's suggested fix was to anchor on ICON surface pressure and
orography (or half-level height, `HHL`). Both are real options and `HHL` is
the cleanest end-state — it would give exact geometric heights for every
model level with no integration at all. Both need new DWD fetches, new cache
keys and new decode paths, for an error that is mostly a uniform offset. The
Open-Meteo reference gets the datum right today with data the pipeline
already holds. If `HHL` is ever fetched for another reason, prefer it.

### ECMWF is unaffected

Current ECMWF runs deliver `gh` on every pressure level, so the all-present
guard makes this function a no-op for them. The change matters for ICON-EU /
ICON-D2 and for pre-amendment ECMWF archives.

### Files changed

- `src/weatherbrief/fetch/grib/decode.py` — `_virtual_temperature_k` (new);
  `_fill_missing_geopotential_height` takes `reference_heights_m`, picks the
  surface-most known height as the datum, and integrates both directions from
  it; `build_pressure_levels_from_grib` passes the reference through.
- `src/weatherbrief/fetch/grib/__init__.py` — `_geopotential_reference` (new)
  harvests the outgoing levels; both replacement loops pass it.

---

## 21. Freezing level is MSL everywhere; ECMWF `deg0l` is normalized at decode

**Date:** 2026-07-26
**Status:** Implemented (issue #487)
**Context:** ECMWF `ceil` / `cbh` / `hcct` / `deg0l` are all metres **above
ground** (`decode.py: _ECMWF_CLOUD_DIAG_FIELD_MAP`, established in #441
finding #3). `deg0l` was mapped straight onto
`NWPCloudDiagnostics.freezing_level_ft` — a field every *other* writer fills
with MSL:

- GFS fills it from `HGT@0degC`, MSL geopotential.
- Open-Meteo's `freezing_level_height` is MSL.
- The sounding's own `indices.freezing_level_ft` is the MSL 0 °C crossing.
- ICON does not publish one at all (`hzerocl` is not fetched).

So one ECMWF field carried a different datum into a shared slot.

### The leak is wider than the gate that surfaced it

The issue found this in `_explicit_freezing_level_ft` (the bright-band gate
for ICON-D2 explicit convection), which builds a three-candidate fallback
chain and takes the first non-None. Its suggested option — drop the
diagnostics candidate, since two better-referenced ones precede it — would
have fixed nothing, because the AGL value reaches candidate **two** as well:
`HourlyForecast.attach_nwp_diagnostics` mirrors `diag.freezing_level_ft` onto
`freezing_level_m`, and `analysis/sounding` reads that into
`indices.nwp_freezing_level_ft`. Candidates 2 and 3 are the same number for
ECMWF.

Downstream of that same mirror, and unaffected by anything done in the gate:

- `advisories/dd_nwp_agreement.py` compares the MSL sounding freezing level
  against `nwp_freezing_level_ft` — a pure datum comparison.
- `analysis/comparison.py` scores model divergence on `freezing_level_m`
  across models, i.e. ECMWF-AGL against GFS-MSL. *(Since then the comparison
  row itself moved to `nwp_freezing_level_ft` — same quantity, feet, because
  a user read the metres value in the UI's Model Comparison table as feet.
  The datum fix below is what makes that row comparable at all; the unit
  change is presentation only. See `designs/analysis.md`.)*
- `digest/text.py` and `digest/prompt_builder.py` print it as "FzLvl … ft".

Ironically the gate the issue named is where it bites least: the explicit
track is ICON-D2, and ICON publishes no freezing level, so candidate 3 is
None there in practice.

### The decision

Normalize at the decode boundary, not at each consumer.
`build_ecmwf_cloud_diagnostics` takes `terrain_elevation_m` and emits
`deg0l + terrain` in feet. One conversion fixes every consumer at once and
keeps the invariant statable: **`freezing_level_ft` and `freezing_level_m`
are MSL, always.**

**Terrain comes from the model, not from SRTM.** `model_surface_height_m`
reads `z(surface_pressure)` off the ECMWF geopotential column — log-linear
between bracketing levels, hypsometric extension below the lowest level. An
AGL field is referenced to the *model's* orography, which at ~9 km resolution
differs from real terrain by hundreds of metres in mountains; converting with
SRTM would trade one datum error for another. Both inputs are already decoded
(a2 `gh`, a1 `sp`) and the a2 merge runs before a1 at each step, so nothing
new is fetched. Terrain is time-invariant, so it is computed once per point
per run.

**When terrain is unavailable the value is dropped, not passed through.**
`attach_nwp_diagnostics` only mirrors a non-None value, so dropping leaves
Open-Meteo's correctly-referenced MSL number in place. A wrong-datum ECMWF
value is worse than a right-datum Open-Meteo one.

**A negative `deg0l` is kept and converted.** The 0 °C isotherm sits *below*
the model's ground when the near-surface column is sub-freezing — a real
cold-airmass forecast, not a decode artifact, and precisely the case where
the freezing level matters most for icing. With terrain in hand it maps to an
ordinary MSL height (0 °C 300 m below an 800 m ridge is 500 m MSL). This
repo's own real-GRIB sanity bounds already recorded the asymmetry:
`freezing_level_m` is bounded `(-500, 6000)` in `tests/test_ecmwf_sample.py`
where `ceiling_m` / `cloud_base_m` / `convective_cloud_top_m` are all
`(0, 25000)`. The negative floor therefore lives in one place (`_agl_m`,
opt-in per field) rather than being re-checked inline, so the divergence
between "cloud below ground is meaningless" and "freezing level below ground
is real" is explicit rather than accidental.

The first cut of this fix inherited a blanket `val < 0` rejection from the
shared `_m_to_ft` closure and so dropped exactly that cold-airmass case —
not a regression (the pre-#487 code rejected it too) but a gap, since #487 is
what finally put the terrain data in hand to convert it. Caught in review.

### Deliberately out of scope

`ceil` / `cbh` / `hcct` stay AGL. Ceiling and cloud base are conventionally
AGL in aviation, so "which datum should they be?" is a genuine question with
a different answer, not the same bug — that is the #441 finding #3 follow-up.
The freezing level is unambiguous by contrast: every other producer of that
field already says MSL.

### Files changed

- `src/weatherbrief/fetch/grib/decode.py` — `model_surface_height_m` (new);
  `build_ecmwf_cloud_diagnostics` takes `terrain_elevation_m` and converts
  (or drops) `deg0l`; `_agl_m` (new) owns the sentinel + per-field negative
  floor that `_m_to_ft` now builds on.
- `src/weatherbrief/fetch/grib/__init__.py` — `_fill_ecmwf_orography` (new),
  memoized per point across steps; the a1 merge passes it through.
- `src/weatherbrief/analysis/sounding/convective.py` —
  `_explicit_freezing_level_ft` docstring now states the datum invariant
  instead of asserting any datum is usable.

---

## 22. One convective grade, consumed everywhere — `ifr_feasibility` stops re-deriving it

**Date:** 2026-07-30
**Status:** Implemented — convective axis *and* character coupling.
**Context:** Reported from the briefing for
`egtf_…_lfmd-2026-08-01` (D-2, b460): the pilot saw **IFR Feasibility RED** —
"HIGH convective over 95nm/600nm (16%)" — sitting directly beside **Convective
Activity AMBER** — "MODERATE+ over 18–24% across models, peak MODERATE" — on the
same route, the same soundings, the same run.

### The problem

§18 (#442) reworked the *convective advisory* to grade NWP-native with a
DD-trigger AMBER cap. It never touched the other consumers of the convective
track. `ifr_feasibility` kept a second, older derivation of "how bad is the
convection?":

| | `convective` (after §18) | `ifr_feasibility` (before this decision) |
|---|---|---|
| risk floor | `min_risk` 2 (LOW) | `convective_min_risk` 3 (MODERATE) |
| DD-trigger amber (§18) | yes | **no** — read the raw active track |
| tops-below-cruise filter | `top_clearance_ft` 2000 | **none** (despite `altitude_dependent=True`) |
| → RED | NWP HIGH, or MOD+ ≥ 50 % | HIGH anywhere, or ≥ **10 %** |

Two independent formulas over one dataset diverge in **both** directions, and on
this flight they did:

| model | `convective` | `ifr_feasibility` | why |
|---|---|---|---|
| ECMWF | AMBER (MOD+ 17 %) | **GREEN** | dd_trigger amber invisible to IFR |
| GFS | AMBER (MOD+ 24 %) | **GREEN** | ditto |
| ICON | AMBER (MOD+ 19 %) | AMBER (2 %) | IFR saw only the genuinely-NWP-MODERATE point |
| UKMO | RED (peak HIGH) | RED | no NWP scheme → both fall back to thermo |
| MétéoFrance | RED (peak HIGH) | RED | ditto |

Aggregation is MAJORITY with **ties broken to worst**, so the divergence
*inverted the headline*: convective read amber 3 / red 2 → **AMBER**, while IFR
read green 2 / amber 1 / red 2 → a 2–2 tie → **RED**. The briefing's LLM then
faithfully reproduced the contradiction, narrating a "RED IFR Feasibility
advisory driven by HIGH convective exposure" two paragraphs after stating that
the models' "own convective schemes continue to show zero convective
precipitation, consistent with the cap currently suppressing initiation" — i.e.
the loaded-gun false-alarm RED that §18 exists to prevent, re-entering through a
composite that had not been told.

### The decision

> **The convective colour is computed once and consumed, never recomputed.**
> `analysis/advisories/convective_grading.py::grade_convective_model` is the
> single formula. `ConvectiveEvaluator` wraps it with locale wording and the
> cross-model aggregate; `IFRFeasibilityEvaluator` takes its **status verbatim**
> as its convective axis. The composite has no convective floor, no convective
> coverage threshold and no altitude filter of its own — those parameters
> (`convective_min_risk`, `convective_pct_red`) are **retired**.

Tuning follows the same rule: the composite resolves the *convective advisory's*
parameters via `resolve_convective_params(ctx)`, reading
`ctx.advisory_params["convective"]` (published on the frozen `RouteContext` by
`evaluate_all`) over `CONVECTIVE_PARAM_DEFAULTS`. A pilot who raises
`affected_pct_red` moves the colour on both cards with one edit; previously it
moved neither. When the convective advisory is **disabled** there are no
overrides and the catalog defaults apply — a composite that depends on convection
must still grade it, and inheriting "disabled" as "no convection" would be the
#391 false-GREEN.

**`evaluate_all` publishes only the params of advisories actually in play**, and
that filter is what makes the "disabled ⇒ catalog defaults" contract true rather
than aspirational. A profile can carry saved params for a disabled advisory:
`enabled` and `params` are independent maps (`_load_advisory_profile` reads
`adv_config["enabled"]` and `adv_config["params"]` separately, and the #405
sparsify sweep never touches `enabled`). The settings page renders a disabled
advisory's inputs greyed out (`renderParamInput`'s `disabled` attribute), so
every affordance tells the pilot those values are inert — letting them govern a
composite's grade anyway would rebuild the exact divergence this decision
removes, only now between *what the pilot sees* and *what the pilot configured*.
The publish filter and the evaluate loop share one `_is_enabled` helper so they
cannot drift.

**The one permitted deviation is abstention.** The composite's #391 coverage
guard may turn a would-be-GREEN convective axis into UNAVAILABLE on thin
en-route sounding coverage. UNAVAILABLE contributes nothing to `worst`, so the
composite abstains rather than grading convection *differently* — the invariant
("IFR's convective axis never disagrees with the convective advisory") holds.

### Reasoning

1. **Consistency by construction, not by calibration.** Porting §18's rules into
   the composite would have re-synchronised two copies that would drift again on
   the next change — which is precisely what happened between §14 and §18. One
   function has no drift surface.
2. **Colour should mean what it says** (§18 reasoning 1). If RED on the IFR card
   means something different from RED on the convective card, neither means
   anything.
3. **The threshold asymmetry had no defence.** Nobody chose 10 %-vs-50 %; the two
   numbers were written at different times for the same quantity.
4. **The missing altitude filter was a plain bug.** `ifr_feasibility` declares
   `altitude_dependent=True` and applies an altitude buffer to *icing*, then
   graded convection topping out below cruise as a hazard at cruise.

### Character couples in through EMBEDDED only

`convective_character` grades *VFR avoidability*, so most of it does not transfer
to an IFR composite. The coupling is deliberately narrow:

> **Character EMBEDDED escalates the IFR convective axis one step (AMBER → RED),
> and nothing else does.**

- **ISOLATED / SCATTERED do not move an IFR grade.** They mean "circumnavigable
  with see-and-avoid" — a statement about flying VMC between cells. Under IFR you
  are not avoiding visually, so the band says nothing about the IFR mission.
- **WIDESPREAD / ORGANIZED do not either.** Both are *realized-coverage* bands
  (> 40 %, plus forcing for ORGANIZED), and the convective advisory already reds
  on MODERATE+ coverage ≥ 50 %. Escalating on them would price one measurement —
  how much of the route has convection — twice, in two evaluators, with two
  different thresholds. That is the §22 failure mode in miniature.
- **EMBEDDED is the exception because it is orthogonal.** It is not a fact about
  the convection at all; it is a fact about the *stratiform deck hiding it*
  (`_point_embedded`: a BKN/OVC layer based below cruise, corroborated by bulk
  low/mid cover). The convective advisory never measures that. And it is the one
  band genuinely worse under IFR than VFR: cells you cannot see, in cloud,
  without onboard radar, are the classic non-radar GA killer.
- **One step, from AMBER only.** A GREEN convective axis has no cells reaching
  cruise for a deck to hide, so it stays GREEN — the escalation sharpens an
  existing concern, it never invents one. The escalated red names itself in the
  detail (`ifr.conv_embedded`, "embedded in cloud, no visual avoidance") so a red
  the convective card does not show is never unexplained.

Character is *read*, not re-derived: `classify_route_character(ctx, model,
resolve_character_params(ctx))` runs the same builder + classifier the character
card uses, with that advisory's own parameters — the §22 rule applied a second
time.

### Prerequisite fixed: the zero-realized ISOLATED bucket

`classify_convective_character` returned ISOLATED (→ AMBER) whenever *any* point
was `is_convective`, because `realized_pct = 0` falls into the
`<= isolated_max_pct` bucket. A model with zero realized cells therefore rendered
"Isolated cells — circumnavigable VFR with see-and-avoid, expect possible
diversions **(0nm/600nm (0%))**" — a colour and a promise of avoidable cells over
an extent of nothing. Observed on UKMO and MétéoFrance on the b460 pack (neither
has a model-native convective scheme, so no precip / cover / geometry ever
realizes), sitting beside a RED "peak HIGH" from the severity advisory on the
same model.

**Zero realized cells now returns NONE (→ GREEN)**, checked *before* the EMBEDDED
test: "cells hidden under a deck" presupposes cells, so a deck over
loaded-but-quiet air must not assert hidden convection no signal supports.
Severity still owns the colour for that air mass — the convective advisory grades
it `dd_trigger` AMBER (§18); character simply has nothing to add. This was a
prerequisite for the coupling above: character could not be trusted to move a
grade while it graded AMBER on nothing.

**Related open item (independent of character):** a model with no convective
scheme at all (UKMO, MétéoFrance) falls back to thermo and *can* therefore
produce a RED off DD alone — which is what drove both reds on this flight. §18
says RED comes only from the NWP track; the scheme-less fallback is a gap in
that promise, not addressed here.

### Code

- `src/weatherbrief/analysis/advisories/convective_grading.py` — **new**;
  `grade_convective_model`, `resolve_convective_params`,
  `CONVECTIVE_PARAM_DEFAULTS`, `ConvectiveModelGrade`. Holds the §18 grading
  verbatim.
- `src/weatherbrief/analysis/advisories/convective.py` — now a thin wrapper:
  locale wording + cross-model aggregate only.
- `src/weatherbrief/analysis/advisories/ifr_feasibility.py` — convective axis
  reads `conv_grade.status`; `_check_enroute_hazards` assesses icing and merges
  the grade's ribbon/regions; the two convective parameters are gone.
- `src/weatherbrief/analysis/advisories/__init__.py` — `RouteContext
  .advisory_params`.
- `src/weatherbrief/analysis/advisories/registry.py` — `evaluate_all` publishes
  the override map via `dataclasses.replace`, filtered to enabled advisories by
  the shared `_is_enabled` helper.
- `src/weatherbrief/analysis/advisories/convective_character.py` —
  `CHARACTER_PARAM_DEFAULTS`, `resolve_character_params`,
  `build_character_points`, `classify_route_character` (extracted from the
  evaluator's per-model loop so the composite reads the same band).
- `src/weatherbrief/analysis/sounding/convective.py` —
  `classify_convective_character` returns NONE when nothing is realized.
- `src/weatherbrief/analysis/advisories/strings.py` — `ifr.conv_embedded`.
- `tests/analysis/advisories/test_convective_consistency.py` — the invariant,
  parametrized across dd_trigger / NWP-cell / HIGH / tops-below-cruise / quiet,
  plus the EMBEDDED escalation and the bands that must not escalate.
- `tests/test_convective.py` — the three zero-realized classifier cases.

---

## 23. HRRR's native cloud envelope comes from condensate, not from bulk cover

**Date:** 2026-07-28
**Status:** Implemented (PR #508 second review)
**Context:** HRRR (#457) replaces the `gfs` slot's whole sounding on CONUS
routes. Its diagnostic shape is closer to ECMWF's than GFS's: per-band
low/mid/high cover, one overall cloud base, a ceiling — and **no per-band
tops**, **no 3D cloud fraction**. `build_nwp_cloud_layers` recognises a native
envelope only from per-level cloud fraction (ECMWF `cc` / ICON `clc`) or from
diagnostic bands carrying both `base_ft` and `top_ft` (GFS). HRRR satisfied
neither, so it returned `None` — "this model has no native cloud envelope".

That is the strictest possible answer, and it propagated:

- the default `ogimet_nwp` icing method returns `[]` when its cloud gate is
  empty (deliberately — it refuses to invent icing from bulk percentages);
- native SFIP is gated by the same envelope;
- NWP cloud grading fell back to DD.

So the headline reason to fetch HRRR at all — 3 km convection-allowing
microphysics, `CLMR` + `CIMIXR` on every pressure level — could not reach the
advisory that most needs it. Verified before the fix: an 850 hPa level with
3×10⁻⁴ kg/kg liquid and 5×10⁻⁵ kg/kg ice under an 80 % low-cover diagnostic
produced `nwp_cloud_layers = None`, `icing_ogimet_nwp_zones = []`,
`sfip_zones = []`.

### The decision

A third native source, `build_nwp_cloud_layers_from_condensate`, tried after
the 3D-fraction and GRIB-band paths.

**Geometry from the condensate profile; amount from the model's own bands.**
Runs of contiguous levels at or above the threshold become layers, with edges
placed by the same midpoint convention the DD and 3D-fraction builders already
use. The *coverage* is not derived from condensate magnitude — each layer takes
its band's percentage, **preferring the diagnostic band cover**
(`nwp_cloud_diagnostics.low/mid/high.cover_pct` — HRRR's own 3 km value).
The bulk `cloud_cover_low/mid/high_pct` triple is used only when **no
diagnostic band cover exists at all** — never mixed per-band: in
diagnostic mode segments are carved on NCEP's pressure boundaries, and the
bulk numbers are measured over the ICAO altitude slabs, so pairing a
pressure-defined slice with a slab-defined percentage grades one vertical
extent with another's number (PR #508 round 6). A single missing diagnostic
band instead degrades to the unknown-cover BKN default below. The
bulk fields are deliberately-preserved *Open-Meteo* values
(`_apply_cloud_diagnostics` never overwrites them), so without that preference
the amount half was silently sourced from the coarser global blend the HRRR
upgrade exists to move away from — the same preference `_build_grib_layers`
already applies for GFS (PR #508 review rounds 3–4). Both halves then stay
model-native: the microphysics says *where* the deck is, the band cover says
*how much*.

**Known cover maps honestly; only unknown cover defaults.** A published band
percentage below the FEW threshold — including an explicit 0 % — maps to
**FEW**, never to the unknown-cover BKN default and never to a dropped layer:
the condensate at the interpolated route point is direct evidence of cloud
*here*, while the band percentage is areal extent, so a known-small extent
reads as the sparsest reportable category with the honest percentage recorded
alongside. (The first implementation's `x or BKN` routed known sub-FEW values
into the unknown default — PR #508 review round 4.) Only a layer with NO
published band cover takes BKN, with `mean_cloud_cover_pct=None` keeping the
guess out of anything numeric.

**Threshold: total condensate ≥ 1×10⁻⁷ kg/kg — HRRR's own cloud-base
detection threshold, calibrated against the product's measured packing.**
NOAA's Diag-vars Tech Memo defines HRRR's explicit cloud-base/ceiling
detection as combined cloud water + ice > 1e-7 g/g, so the envelope uses the
model's own convention rather than an invented one (an earlier 1e-5 value
was mis-justified twice — first as "SFIP's zero point", which misread the
`membership_clw` ramp (0→0.3 over 0–0.01 g/kg — round 3), then as "the
WRF-family mask convention", which NOAA's documented 1e-7/1e-6 diagnostic
thresholds contradict (round 5)). The decisive evidence is the live
product's packing, measured on hrrr.20260726 t12z f06 across full-CONUS
500+700 hPa fields: **liquid (CLMR) is GRIB-quantized in 1e-5 steps** — the
smallest nonzero value the product can represent is 1e-5, so for liquid
every threshold ≤ 1e-5 behaves identically — while **ice (CIMIXR) packs to
a 1e-9 quantum with 98.9 % of nonzero values below 1e-5** (median 1e-7):
the 1e-5 threshold silently erased genuine thin cirrus, and the actual
numerical-residue cluster sits at 1e-9–5e-9, two decades below 1e-7. So
1e-7 leaves liquid decks bit-identical, recovers real ice decks, and still
excludes the measured residue floor. Liquid and ice are summed, so
ice-only cirrus and mixed-phase decks both register.

**Band membership follows NCEP's product definitions, not ICAO altitudes.**
HRRR's LCDC/MCDC/HCDC are defined by PRESSURE — surface–642 hPa,
642–350 hPa, 350 hPa–top (rapidrefresh.noaa.gov/RAP_var_diagnosis.html) —
so when the amount comes from those diagnostics, a deck's band is selected
by pressure, and a condensate run crossing 642 or 350 hPa is SPLIT so each
segment takes its own band's cover. The first wiring selected by the ICAO
6,500/20,000 ft bands, which read MCDC for an ~8,000 ft column NCEP files
under LCDC — turning a native overcast low deck into FEW (PR #508 round 5).
The bulk Open-Meteo fallback uses the ICAO slabs — an approximation, not
Open-Meteo's definition, which is per model (GFS bulk is NCEP's
LCDC/MCDC/HCDC); see §54.

**The NCEP rule is gated on provenance, not inferred from shape**
(#508 follow-up). Routing into this builder is by data shape — 3D fraction
absent, no GRIB band geometry — and *that* is what makes it HRRR-only today.
But band covers themselves are not HRRR-specific: ECMWF publishes
`lcc`/`mcc`/`hcc` and ICON `clcl`/`clcm`/`clch`, both split far lower
(~800/400 hPa) and neither interchangeable with NCEP's 642/350 hPa. Should
either model's 3D fraction ever fail to decode while its condensate survived,
it would land here and have the NCEP rule applied to amounts computed under a
different one — the same mismatched-slice bug this section already records
being fixed twice. So `NWPCloudDiagnostics.band_definition` (`"ncep"`, set at
decode by GFS and HRRR) is now a precondition for pressure carving; an
unmarked product falls back to the self-consistent ICAO-carving/bulk-amount
pairing. Unreachable on today's data paths — a guard against the routing
premise silently changing, not a live fix.

**Ordered last, deliberately.** GFS carries both band geometry *and*
condensate. Placing the condensate source after the GRIB-band path means GFS
keeps its existing envelope byte-for-byte; only a model with 3D microphysics
and no usable band geometry reaches it, which today means HRRR alone.

### Missing vs zero vs clear

Three distinct answers, and conflating them is how a cloud method silently
becomes a clear-sky method:

| condition | result | meaning |
|---|---|---|
| no level carries either condensate field | `None` | no data — callers must not read "clear" |
| condensate present, all below threshold | `[]` | genuine clear-column forecast |
| condensate present, a run above threshold | layers | a deck |

A level reporting one field and not the other is read as that one plus zero (a
model writing `CLMR` and no ice at a warm level is saying "no ice", not
"unknown"). A level with condensate but **no geopotential height** breaks the
run rather than joining it — there is nowhere to place it, and bridging the
gap would invent a deck through unmeasured air.

### Related: band cover without geometry no longer reads as 0 %

`advisories._nwp_cloud_cover_at` keyed its "use the diagnosed boundaries"
branch on *cover* being present rather than *geometry*. Any model publishing
band covers without base/top entered the branch, matched no layer, and fell
through to `return 0.0` — a confident "no cloud" over an overcast column. The
branch is now gated on geometry, matching what
`icing_common.nwp_cloud_cover_at_altitude` already did via its `any_diag` flag.

**This was never HRRR-specific.** ECMWF publishes `lcc`/`mcc`/`hcc` with no
per-band boundaries and hit the identical path on `main`. The test that
covered it, `test_icon_with_cloud_cover_uses_icao_bands`, asserted `0.0` while
its own name said the opposite — the defect was pinned as if it were the
design.

### Files changed

- `analysis/sounding/clouds.py` — `build_nwp_cloud_layers_from_condensate`,
  `_icao_band_cover`, `_CONDENSATE_CLOUDY_KG_KG`; the ICAO band constants move
  here as the single definition.
- `analysis/sounding/advisories.py` — geometry-gated branch; imports the band
  constants rather than redeclaring them.

---

## 24. Precipitation phase comes from the falling species; supercooled rain is detected but not graded

**Date:** 2026-08-02
**Status:** Implemented (#530). The supercooled-rain **grade effect** is
deliberately dormant pending #411.
**Context:** DWD's ICON-D2 feed publishes three hydrometeor species we had
never fetched — `qr` (rain water), `qs` (snow), `qg` (graupel) — on the same
`regular-lat-lon` model-level layout as the `qc`/`qi` we already read. ICON-EU
publishes none of them. They cost ~21 MB across 50 levels × 12 forecast hours,
about 2.5× a single `qc`, against a D2 sounding that already runs ~494
MB/forecast-hour.

Two things were wrong before we had them, and neither was visible in any test.

### Part A — the phase classifier was reading the wrong condensate

`_compute_ice_fraction` partitioned `clwmr` vs `icmr` and used the result to
classify **precipitation** phase. Those are the *cloud* species: droplets and
ice crystals suspended in the air. What is falling through them is a different
population entirely, and the two routinely disagree — a glaciated cloud layer
raining through from a warmer source aloft reads 90 % ice on the cloud
partition while every drop reaching the aircraft is liquid.

**Decision:** classify from `qr` vs `(qs + qg)` — liquid against frozen, among
the species that are actually precipitating — wherever the model supplies
them. The existing three-tier shape is preserved, with the real partition
inserted at the top:

| tier | source | when |
|---|---|---|
| 1 | `(qs+qg) / (qr+qs+qg)` | model publishes precipitating species (ICON-D2; AROME next, #529) |
| 2 | `icmr / (clwmr+icmr)` | cloud partition — every other model, exactly as before |
| 3 | wet-bulb bands | no condensate at all |

The severity thresholds are unchanged (`>0.8` snow, `0.2–0.8` mixed, `<0.2`
rain): the fix is *which quantity* is thresholded, not where the boundaries
sit. This is a **classification-accuracy** change, not a grade change — no
advisory reads precipitation phase as a graded input.

**Missing vs zero vs nothing-falling**, the same three-way distinction §23
records for the condensate cloud builder:

| condition | result | meaning |
|---|---|---|
| no precipitating species reported at all | `None` | no data → fall through to tier 2 |
| some reported, all zero | `None` | nothing falling here → nothing to classify |
| some reported, total > 0 | fraction | a genuine partition |

A level reporting `qr` and `qs` but no `qg` counts the absent species as zero:
a model writing two of three is saying "no graupel", not "unknown graupel".
Returning `0.0` for the all-zero case instead of `None` would have been the
easy bug — a fraction of zero reads as RAIN, so every dry level in the column
would have been classified as raining.

**One helper, two consumers.** `_level_ice_fraction` picks the tier once, and
both the per-level classification and the zone-mean `ice_fraction` summary
call it. Grading the levels on the precipitation partition while summarising
the zone on the cloud partition would produce a zone labelled RAIN carrying
`ice_fraction: 0.9` — unreadable, and the kind of drift #485 fixed for the
cloud diagnostics.

**Rejected — use `qr/qs/qg` only, drop the cloud fallback.** Cleaner, and
wrong for every model except D2: ICON-EU, GFS, ECMWF and HRRR publish no
precipitating species, so phase classification would regress to wet-bulb for
the overwhelming majority of briefings. The cloud partition is a proxy, but it
is a better-informed proxy than wet-bulb alone.

### Part B — supercooled rain, and why it does not move a grade

`qr > 0` at `T < 0 °C` is **freezing rain**: drops 0.5–5 mm, far outside the
Appendix C envelope, an entirely different airframe hazard from the
supercooled cloud droplets the Ogimet and SFIP methods already grade. Before
#530 nothing in the pipeline could tell the two apart — `clouds.py` and the
icing methods only ever saw cloud liquid and cloud ice.

**Threshold: `qr ≥ 1×10⁻⁶ kg/kg` (0.001 g/kg) at `T < 0 °C`.**

The temperature half has no calibration freedom — a liquid drop below freezing
*is* supercooled. The entire judgement is in how much rain counts as rain.

| alternative | rejected because |
|---|---|
| any `qr > 0` | model microphysics leave numerical residue at 10⁻¹²–10⁻¹⁰ kg/kg and advect traces far from any real precipitation; every winter column would flag |
| `1×10⁻⁷` (the `_CONDENSATE_CLOUDY_KG_KG` value from §23) | that number is HRRR's documented **cloud-base detection** threshold, calibrated against how *cloud* condensate packs. Cloud presence is not falling precipitation, and borrowing a threshold across that boundary is exactly the mismatched-quantity error Part A is about |
| `1×10⁻⁵` | erases light freezing drizzle, which sits around 10⁻⁶–10⁻⁵ kg/kg — and freezing drizzle is the *dominant* SLD exposure for the GA fleet this tool serves. A threshold that only catches heavy freezing rain catches the case a pilot was already going to avoid |

`1×10⁻⁶` sits an order of magnitude above residue and at the bottom of real
drizzle. It is a starting point, not a validated number.

**The flag is reported, not graded.** `DerivedLevel.supercooled_rain` is
computed at enrichment and rolled up to `IcingZone.supercooled_rain` (any
level in the zone flags the zone — freezing rain is not something a zone mean
should dilute). It does **not** enter `risk`, does **not** appear in
`_enhance_severity`, and does **not** make a zone `is_hazardous`.

That restraint is the decision, not an oversight. The detector has never been
run against a real winter freezing-rain case; #411 exists precisely to
validate SLD detection end-to-end. Wiring an unvalidated signal into icing
severity would move grades on every ICON-D2 winter briefing simultaneously,
with no case to check them against and no way to tell a true upgrade from a
threshold artefact. The dormant-contract shape mirrors `IcingZone.sld_risk`
(see `advisories/_helpers.py:387-401`) — a populated field waiting on the
validation that lets it grade.

`False` therefore means **"not detected"**, never "no supercooled rain here":
only a model publishing `qr` can set it, which today means ICON-D2 alone.

### Also landed, no meteorological decision attached

- **ICON-EU `lpi_con_max` + `cape_con`.** Lightning potential across the full
  ICON-EU domain (D2's `lpi_max` covers only 43.18–58.08 N / −3.94–20.34 E),
  and the convection scheme's own CAPE alongside the diagnostic `cape_ml`.
  Decoded onto `NWPCloudDiagnostics`, consumed by no grader. Wiring either
  into convective firing is a separate, calibrated decision — the #462 firing
  table (§19) is not portable to a parameterized-convection product.
- **`tke`, opt-in and off.** Available on both variants, fetched by neither
  unless `WB_ICON_TKE` names the variant. No turbulence consumer exists, and
  ICON-EU's `tke` is ~903 KB per level-hour (~36 MB per forecast hour).

### Files changed

- `fetch/grib/icon_eu_fetch.py` — `IconVariant.model_level_variables`,
  `ICON_D2_VARIABLES`, `icon_tke_enabled`, cloud-diag key → `V3`.
- `fetch/grib/decode.py` — `qr`/`qs`/`qg` mappings, `lpi_con_max`/`cape_con`.
- `models/analysis.py` — three `PressureLevelData` species,
  `CONDENSATE_LEVEL_FIELDS`, `DerivedLevel.supercooled_rain`,
  `IcingZone.supercooled_rain`.
- `analysis/sounding/precipitation.py` — `_compute_precip_ice_fraction`,
  `_level_ice_fraction`.
- `analysis/sounding/icing_common.py` — threshold + `is_supercooled_rain`.

---

## 25. Richardson CAT is calibrated by resolution, and stops at the mixed-layer top

**Date:** 2026-08-04
**Status:** Implemented (#533). **(a) superseded 2026-08-26 by §28** — the
resolution correction is now scaled by each layer's own thickness Δz rather than
by the altitude ramp described below, which was a proxy for it. Everything else
in this section — (b) through (f), and the scope notes — still stands unchanged,
and §28 leans on them.
**Context:** A pilot debrief on `egny_egkb-2026-08-03-0d8b` (dep 15:00Z, cruise
2,500 ft) reported ICON claiming *severe CAT at 2,500 ft* for a week straight
on an anticyclonic CAVOK August afternoon — "CAT is only modelled from 5,000 ft
up, so something has gone wrong". The advisory was RED on all seven packs back
to 07-29 while GFS was green/amber and ECMWF mostly green.

The reporter's premise was wrong — there is no 5,000 ft floor anywhere in the
codebase — but the verdict was right. Three separate things were wrong.

### What ICON was actually seeing

Not instability — **shear**. At the layer containing 2,500 ft, ICON's N² is
normal and comparable to the other models; its S² is 5–40× larger. At route
point 3, 950→925 hPa: ICON 087/20.4 → 106/11.0 kt (speed nearly halves plus a
19° veer over 750 ft, ≈10 kt/1000 ft), GFS 095/13.2 → 102/12.9 kt (≈0.5
kt/1000 ft), ECMWF 082/19.5 → 092/16.1 kt. ICON is resolving a sharp low-level
decoupling in the anticyclonic easterly that GFS smooths away entirely, and it
is most likely *right* about the shear existing — it is the higher-resolution
model. The defect is in what we did with it.

### (a) The resolution correction is a function of altitude, so it is applied as one

> **Superseded by §28 (#539).** The reasoning below is intact and is why §28
> exists; only the *implementation* changed. The correction is a function of
> layer thickness, which this section approximated by altitude because thickness
> grows with altitude **for a fixed level set**. Ours is not fixed — it varies
> per model and with GRIB enrichment — so §28 scales by Δz directly. Read the
> ramp described here as the thickness law evaluated on GFS's geometry: §28
> shows it reproduces both of the knees below.

The original calibration loosened the classical Miles-Howard tiers from
0.25/0.5/1.0 to **0.5/1.0/2.0**, justified by "model vertical resolution
(25–50 hPa between levels) is too coarse to resolve the thin shear layers
(100–300 m) where KH instability develops". That justification is sound —
**and it is altitude-dependent, which the flat constants were not**. 25 hPa
spans ≈230 m at 950 hPa and ≈800 m at 300 hPa. Down low the model levels are
*already* at the shear-layer scale; the correction there simply inflated every
tier by one.

So the tiers are the classical 0.25/0.5/1.0 again, scaled by a multiplier that
is 1.0 at and below 10,000 ft, ramps linearly, and reaches 2.0 at and above
20,000 ft — reproducing the old calibration exactly where the resolution
argument holds. A ramp rather than a step: with a hard switch, two adjacent
levels either side of 10,000 ft would classify the same Ri differently.

Re-running `analyze_sounding` over the pack's own data, all 17 route points at
15Z, shows classical thresholds collapsing the severe count (8/17 → 2/17 for
ICON). An earlier revision of this section reported the full fix reaching "0
severe at cruise" — that figure was real but partly an **artifact of the
layer-geometry bug documented in (d)**: severe layers were emitted as
zero-thickness lines at the shear layer's upper bound, and several missed the
2,500 ft cruise by tens of feet (2,523 ft at point 8). The honest per-model
outcome after the full fix chain (a)–(f) is in the table under (f).

### (b) §8(c)'s boundary-layer guard now catches the case it was written for

§8(c) excluded *negative* Ri at the two lowest levels, on the rationale that a
negative-Ri lowest layer "is the routine daytime superadiabatic surface layer
(thermals) — flagging it as CAT would paint summer-afternoon noise at the
bottom of every cross-section". That rationale describes this flight exactly.
The guard missed it on both counts: the mixed layer was 3,000–4,000 ft deep
(lapse rate 2.99–3.06 °C/1000 ft at points 9–13, i.e. *exactly* dry-adiabatic),
spanning levels 0–5 rather than 0–1, and its Ri was small-**positive** rather
than negative.

`mixed_layer_top_index()` detects the mixed layer with the standard **θv
parcel criterion**: walk up from the surface while each level's virtual
potential temperature stays within 0.5 K of the surface value (Holtslag-style
excess over land), capped at 10,000 ft deep so a deep dry-adiabatic column is
not mistaken for an unbounded boundary layer. Every level inside that layer is
excluded from CAT **regardless of Ri sign**.

The first implementation used a per-layer lapse-rate walk (each layer
≥ 8.8 °C/km). The post-review re-run on the pack showed it is brittle: one
interpolation kink below the threshold truncates the walk, and on this very
pack it read the mixed layer as ~1,000 ft deep at a third of the ICON route
points while adjacent points detected 7,400 ft. θv integrates over the column
instead of gating on every 25 hPa slice, so a mild kink (cumulative excess
< 0.5 K) doesn't truncate it. The lapse walk is retained only as a fallback
for profiles without temperatures (older packs). Caveat, recorded rather than
hidden: on ICON's own profiles for points 3–8 of this route, θv *agrees* with
the shallow ~1,000 ft top — ICON genuinely models a shallow marine-influenced
layer capped by a sheared weakly-stable band there, which is why (d) and (f)
matter as much as the detector.

The §8(c) `idx <= 1` negative-Ri guard is kept as a final fallback for
profiles with no thermal data at all; where temperatures exist it is subsumed
(N² < 0 keeps θv from climbing, which the parcel criterion reads as mixed).

Suppression stops at the mixed-layer top, and the top is published as
`VerticalMotionAssessment.mixed_layer_top_ft` so the exclusion is inspectable
rather than a silent swallow.

**Why not the 5,000 ft floor the reporter expected.** A hard floor would also
blind us to genuine low-level wind shear on a frontal day — a real GA hazard we
want to keep flagging, and the capping/entrainment layer just above a mixed
layer is exactly where such a day puts it. The mixed-layer test suppresses the
*mechanism* that is misdiagnosed, not an altitude band.

### (c) Boundary-layer severe no longer bypasses the route-percentage gate

`TurbulenceEvaluator` graded RED on `has_severe` anywhere at cruise, regardless
of route percentage — which is why a single BL shear layer at 1 of 17 points
reddened the advisory and why it never cleared across the week. That bypass is
written for free-atmosphere severe CAT, a route-wide hazard; a low-level shear
sheet is local and short-lived.

CAT layers lying wholly within the boundary layer are tagged
`CATRiskLayer.boundary_layer`. A severe one at cruise is **floored at AMBER**
(grading it GREEN under the percentage threshold while the detail reads
"SEVERE over …" would be incoherent) and goes RED once it covers enough of the
route. Free-atmosphere severe keeps the bypass unchanged.

**The boundary-layer ceiling is the *higher* of the detected mixed-layer top
and 5,000 ft AGL — not an either/or.** The PR #534 review read the max() as a
bug against this paragraph's earlier wording; the max() is the intended
behaviour and this text was the imprecise half. The reasoning:

- The two readings only diverge when a mixed layer was actually detected, i.e.
  a convective daytime BL. A frontal low-level-wind-shear day has no
  well-mixed surface layer, so no top is detected and the AGL fallback is what
  applies — the case the fallback exists for.
- Where they do diverge, a shear sheet between the mixed-layer top and 5,000 ft
  AGL is most often that layer's own entrainment/capping shear, so tagging it
  boundary-layer is the right reading.
- Using only the detected top would re-open the #533 failure mode from the
  other side: with a shallow mixed layer (say 1,200 ft), a severe sheet at
  2,000 ft would read as free atmosphere and RED the whole route off one point
  of seventeen.

The tag is not a mute, which is what makes the generous ceiling safe: a
BL-tagged severe layer is still floored at AMBER, still REDs past the
route-percentage threshold, and still paints its band in the cross-section.
`test_bl_ceiling_is_the_higher_of_mixed_layer_top_and_agl_fallback` pins it.

The cross-section ribbon is deliberately left alone: it keys on
severe-anywhere-in-column while the grade keys on the cruise band (#393), and a
severe layer is still worth showing where it sits.

### (d) CAT layers span the physical layer their Ri describes

Found by an independent post-review of this PR and verified against the pack.
`richardson_number` on `DerivedLevel` *i* describes the layer **below** it
(*i−1* → *i*), but `_build_single_cat_layer()` built layers from the flagged
levels' own altitudes. Consequences: every CAT band was clipped at the bottom
by one layer, and a *single* qualifying level produced a **zero-thickness
layer at the shear layer's upper bound**. On this pack, ICON point 8 emitted a
severe layer at `2,523–2,523 ft` for a shear layer physically spanning
1,765–2,523 ft — so the 2,500 ft cruise was missed by 23 ft, and 3 of ICON's 4
severe layers along the route were zero-thickness. The bug pre-dates #533;
the old doubled tiers merged neighbouring levels into thick bands often
enough to conceal it, and the recalibration exposed it.

Layers now span from the level below the first flagged level to the last
flagged level. The base is only extended when the level below is within
100 hPa (the same adjacency criterion the grouping uses) so a sparse column
cannot paint a several-thousand-ft band from one Ri of dubious meaning.
Threshold scaling (a) is evaluated at the physical layer's **midpoint**
rather than its upper bound, for the same reason.

### (e) Where the honest numbers land

With (a)–(d) in place and no further changes, the pack's ICON outcome is NOT
green: 11/17 points carry some CAT risk in the 2,500 ft cruise band (5×
moderate, 2× boundary-layer severe, 3× light, plus one light band from the
free atmosphere), because ICON genuinely models a sheared weakly-stable band
over a shallow mixed layer across the middle of the route. Under the
any-risk ≥50% rule that graded RED — reproducing the #533 complaint from a
different direction, with every individual piece now defensible.

### (f) The RED coverage tier requires moderate-or-worse

`pct_above_threshold` counted every affected point identically, so LIGHT chop
over half the route graded RED — indistinguishable from severe-everywhere.
Now: AMBER still keys on any-risk coverage (light over 20%+ of the route is a
legitimate ride-quality note), but RED-via-coverage requires
moderate-or-worse over 50%. Severe handling is unchanged (free-atmosphere
severe bypasses; BL severe is amber-floored and coverage-gated). Strong
updrafts count as moderate-tier, preserving their old ability to RED.

Resulting EGNY→EGKB grades, the honest version of the table in (a):

| variant | icon | gfs | ecmwf |
|---|---|---|---|
| pre-#533 (flat tiers, severe-anywhere bypass) | **RED** ("severe CAT at 2,500 ft") | amber | green |
| #534 as first written (geometry bug hiding 11/17) | green "smooth ride" | amber | green |
| final: (a)–(f) | **AMBER**, worst severe (BL), mod+ 8/17 | AMBER (5/17 light) | GREEN (3/17 light) |

AMBER-with-detail is the defensible read of this day: ICON resolves real
low-level shear the other models smooth away, the briefing should direct
attention to it, and a week of RED was the defect — not the shear.

### Sibling and scope notes (from the #534 review rounds)

- **E-Shear checked, not affected.** The Ri false-positive engine is the
  vanishing denominator: inside a well-mixed layer N² → 0 by definition, so
  any shear reads as severity. E-Shear (`E = (5·HWS + VWS² + 42)/4`, Dutton
  1980) has no stability term — weak shear cannot be amplified. On the #533
  shear sheet it reads LIGHT. It also feeds no advisory grade (rendered
  bands only). Applying mixed-layer suppression to it would be a regression:
  a 25 kt/1000 ft shear inside the BL is real, and E-Shear only fires there
  when shear is genuinely that strong.
- **The waypoint drill-down had to say what it is too** (#534 round 4,
  `22e9320c`). `_cat_turbulence_advisory` (`analysis/sounding/advisories.py`)
  bypasses `TurbulenceEvaluator`, so a BL-tagged severe layer still read as an
  unqualified "CAT turbulence SEVERE …ft" in the per-waypoint detail — the exact
  #533 framing, on a layer that is not CAT. When **every** contributing
  moderate+ layer is BL-tagged the string becomes "Low-level wind shear …
  (boundary layer, low Richardson number)"; one free-atmosphere layer in the mix
  keeps the CAT wording. The layer itself still shows at full depth (same call
  as the cross-section ribbon) — only the wording changed, consistent with (c)'s
  "the tag is not a mute". `digest/text.py` annotates BL layers "(BL)" in the
  plain-text pack dump for the same reason: a debugged SEVERE must not be
  mistaken for the route-level verdict.
- **The altitude ramp is calibrated against ICON/GFS/ECMWF on this route
  only**; UKMO and Météo-France were not spot-checked. For coarser models the
  classical tiers err toward under-detection, so the uniform ramp fails safe
  (misses rather than false alarms). The principled follow-up is scaling by
  each layer's actual thickness Δz — available per level pair since (d) — 
  which subsumes both the altitude ramp and per-model spacing. **Done in §28
  (#539);** the per-model spot-check it calls for is still outstanding, now
  tracked there.

`metrics-catalog.json` documented "Below about 0.25 expect clear-air
turbulence" while the code fired SEVERE at 0.5 — a 2× disagreement between the
help text and the implementation. The published tiers were already the
classical ones, so they are now correct as written; the altitude ramp and the
mixed-layer exclusion are noted in `best_used_for` / `limitations`. Both copies
of the catalog (web and iOS) are updated.

### Files changed

- `analysis/sounding/vertical_motion.py` — altitude-scaled tiers
  (`_ri_threshold_scale`, `_classify_cat_risk` at the layer midpoint),
  θv-parcel `mixed_layer_top_index` (+ `_theta_v_k`, lapse-walk fallback),
  physical-layer geometry and boundary-layer tagging in `_build_cat_layers` /
  `_build_single_cat_layer`.
- `analysis/advisories/turbulence.py` — BL-severe goes through the percentage
  gate with an AMBER floor; RED-via-coverage requires moderate-or-worse.
- `analysis/sounding/advisories.py` — BL-qualified wording in
  `_cat_turbulence_advisory`; `digest/text.py` — "(BL)" annotation.
- `models/analysis.py` — `CATRiskLayer.boundary_layer`,
  `VerticalMotionAssessment.mixed_layer_top_ft`.
- `web/ts/store/types.ts`, `web/ts/data/metrics-catalog.json`,
  `app/…/Resources/metrics-catalog.json`.
- Tests: `tests/test_vertical_motion.py`,
  `tests/analysis/advisories/test_evaluators.py`. The existing CAT-layer tests
  were tuned to the old 2× tiers (Ri values halved) and then to the physical-
  layer geometry (bases extend one level down). Regression tests pin the
  point-8 zero-thickness scenario, the θv-vs-lapse kink behaviour, the sparse-
  column guard, and the light-vs-moderate coverage gate.

### Real-world validation needed

- ~~Re-run the EGNY→EGKB pack~~ Done, honestly this time: ICON AMBER /
  GFS AMBER / ECMWF GREEN, zero zero-thickness layers (see (f)).
- A winter frontal case with genuine low-level wind shear under a stable BL —
  confirm the layer still surfaces (θv climbs off the surface → no mixed
  layer → nothing suppressed) and grades at least AMBER.
- An upper-level jet-flank case at FL300 — confirm the ×2 ramp leaves the
  existing severe-CAT behaviour untouched (note the midpoint change in (d)
  shifts the effective ramp down by half a layer aloft).
- A pilot debrief on a moderate-coverage day — does AMBER-with-detail read
  right where RED used to cry wolf?

---

## 26. An absent NWP convective track is capped like a quiet one; embedded means a deck that reaches cruise, over an extent

**Date:** 2026-08-22
**Status:** Implemented (#568). Extends §18 (DD-trigger AMBER cap) and §15/§22
(convective character).
**Context:** A production briefing (LFMD→EGTF 2026-08-27, pack
`2026-08-22T14-41-23`) rendered a route-level RED *"Embedded convection — cells
hidden in cloud, VFR impractical (236 nm/582 nm, 41 %)"* on ICON while GFS was
green, ECMWF flagged a single point, and both the GRAMET and the cross-section
showed benign layered cloud. Investigation found three independent false-alarm
paths plus one missing capability; the meteorological ones are recorded here.

### 26a. The §18 cap had a hole for an *absent* track, not just a quiet one

§18 grades the convective colour from the model's own NWP tier and raises a
*green* NWP point to AMBER — never RED — when the DD-vs-scheme cross-check reads
`dd_not_corroborated`. That rule keys on a comparison, so it needs an NWP
assessment to compare against. Where there is **none**, nothing fires:

1. `nwp_cloud_diagnostics is None` at every route point (ICON-EU's model-level
   horizon is 120 h behind a 3 h publish delay, so effective reach oscillates
   between 111 h and 117 h; at 14:41Z the newest publishable main cycle covered
   the ~113 h flight to 06:00Z, an hour short of a 07:00Z departure — the pack
   missed the window by 20 minutes).
2. `assess_convective_nwp()` returns `None` on `None` diagnostics, so
   `convective_nwp is None` everywhere.
3. `_resolve_analyses` falls back to thermo (badged, since #408).
4. `grade_convective_model` reads `sounding.convective` — now the **thermo**
   assessment — at MODERATE, i.e. already at/above `min_risk`, so the green-NWP
   branch holding the cap is never entered. The point grades `active_track`,
   uncapped and red-eligible.

Net effect: **ICON was graded on MetPy parcel CAPE while GFS and ECMWF were
graded on their own convective schemes** — and the fallback method is
systematically hotter on this profile (MetPy ML-CAPE ÷ ICON's own ML-CAPE had
median 1.37, p90 3.49, with `cape_raw_vs_calc_divergent=True`; at 152 nm MetPy
read 774 J/kg where ICON's own field said 200).

The fingerprint is unmistakable in `dd_trigger_count`:

| model | status | affected | dd_trigger | cross-check |
|---|---|---|---|---|
| ecmwf | amber | 42/64 | **38** | "the model's own NWP Convective forecast is quiet here" |
| gfs | amber | 15/64 | **15** | "the model's own NWP Convective forecast is quiet here" |
| icon | **red** | 59/64 | **0** | *(none)* |

On GFS *every* flagged point is a DD-only trigger that §18 caps at AMBER. On ICON
the identical thermodynamic signal went uncapped to RED — not because ICON
disagreed, but because there was no NWP assessment for the cap to key on. A
refresh 80 minutes later, once ICON's GRIB run came back into horizon, dropped
its character from RED "Embedded" 41 % to AMBER "Scattered" 17 % with no code
change.

**The decision.** Treat an absent track exactly as §18 treats an uncorroborated
DD tower: cap the graded tier at MODERATE, count the point into
`dd_trigger_count` (so the existing red-coverage exclusion applies), and mark it
`reason_code="dd_fallback"`. A fallback-graded model can reach AMBER; it can
never reach RED on thermodynamics alone. The invariant §18 states — *DD alone
never reds* — now holds whether the scheme is quiet or missing.

**The cap is about severity, not about admission.** Whether the point qualifies
under `min_risk` is decided on the tier the model actually produced, and only
*then* is the cap applied. Ordering it the other way round is a second silent
drop, not a side effect of the first fix: `min_risk` is a catalog parameter with
range 1–4, so a pilot may raise the floor above MODERATE, and a thermo-HIGH
fallback point capped to MODERATE then falls below their own floor. The
`dd_trigger` branch cannot catch what is left, either — it keys on
`dd_not_corroborated`, and the cross-check is `None` when there is no track to
compare — so the point disappears from the ribbon, `dd_trigger_count` *and* the
absence note, and a route that graded RED before this fix grades GREEN after it.
The complement still holds: a fallback point whose own tier does not reach the
pilot's floor is still dropped, because the floor is theirs to set.

**The discriminator matters, and neither obvious candidate works.**

- `convective_nwp is None` is **wrong**: under an explicit `convective_method=
  "thermo"` request `convective_nwp` is still populated (it is always computed
  and stored in `analysis/sounding/__init__.py`, just not swapped in) — so the
  test reads False there, correctly. But it fires for a user who explicitly chose
  thermo *and* is on a model with no NWP track, where capping would silently
  override their choice.
- `convective_method_effective == "thermo"` is **ambiguous by construction** —
  its own docstring says it means "thermo" both on silent fallback and on
  explicit request.

So a dedicated marker, `SoundingAnalysis.convective_nwp_fallback`, is set in
`_resolve_analyses` — the only layer that knows the *requested* method — mirroring
`convective_explicit_unavailable` (#462) and `active_icing_available` (#391).

**The card must say so.** `convective_cross_check` returning `None` for an absent
NWP track is right at its own layer (there is nothing to compare), so the note is
emitted from `_peak_cross_check` instead: *"No NWP Convective forecast from this
model here — graded on Thermo Convective (thermodynamics) alone, which on its own
can never grade red"*. Without it the card was silent about the one fact that
explained the outlier, and its grade read as meteorological disagreement.

**Scope, accepted.** The marker is per point and keys on the requested method, so
this also caps the models that *never* have a native track (UKMO, Météo-France,
GEM — no GRIB convective diagnostics at all). That is the same case, not a wider
one: those models are graded on MetPy CAPE beside siblings graded on their own
schemes, and §18's rule applies for the same reason. It also covers a
detection-incomplete ICON-D2 hour (#462), where "unknown" must not become a red.

**A firing scheme is untouched.** The cap only ever applies where there is no NWP
assessment. The refreshed pack's ICON — a real deep cluster over the Bourbonnais
at 08–09Z with tops to FL389 and 1.3–2.1 mm/h convective rain, which GFS and
ECMWF entirely lack — still grades RED. That is the regression guard.

### 26b. Embedded means a deck that reaches cruise, measured over a contiguous extent

The embedded gate was wrong in three independent ways, and any one of them alone
produced a spurious route RED.

**(i) The deck's top was never tested.** `_point_embedded` accepted any BKN/OVC
layer whose *base* was below cruise:

```python
cl.coverage in (BKN, OVC) and cl.base_ft < cruise_ft
```

so a deck whose top sits far below cruise counted as hiding cells. Measured on
the affected packs at cruise FL180:

| pack | model | `_point_embedded` True | deck **spans** cruise | deck entirely **below** cruise |
|---|---|---|---|---|
| old | icon | 39 | 3 | **36** |
| old | ecmwf | 2 | 0 | **2** |
| new | icon | 10 | 1 | **9** |
| new | ecmwf | 2 | 0 | **2** |

Concrete: a 697–1,942 ft stratocumulus deck near EGTF, and a 6,135–7,041 ft layer
at 132 nm, both scored as "cells hidden in cloud" for an aircraft 11–16,000 ft
above them in clear air with a perfect view of any buildup. **The same file
already got this right eleven lines down**: `_vmc_below_base` tests
`cl.base_ft < base_ft and cl.top_ft > cruise_ft`, i.e. genuine overlap. The two
functions were mutually inconsistent.

**(ii) The corroborating cover band did not match cruise.**
`max(cloud_cover_low_pct, cloud_cover_mid_pct)` was used regardless of altitude,
so at FL180 a 100 %-covered *low* stratocumulus deck corroborated a "deck" the
aircraft was nowhere near.

**(iii) The route-level test was a fraction with no floor.**
`100 * embedded / len(conv) >= 50` has the convective-point count as its
denominator, so `len(conv) == 1` scores 100 %. Live on the refreshed pack: **ECMWF
graded the route RED off exactly one point — 9 nm of 582 nm, 2 %.** Same failure
as the `realized == 0` short-circuit directly above it in the same function
(§22): a colour and a route-wide claim over an extent of nothing.

**The decision — per point.** A point is embedded when all three hold:

1. **It has a realized cell.** The fraction used to count `is_convective` points
   regardless of realization; "cells hidden in a deck" presupposes cells, which
   is the same premise the `realized == 0` guard already encodes.
2. **A BKN/OVC layer contains cruise:**
   `base_ft − embed_cruise_buffer_ft ≤ cruise_ft ≤ top_ft + embed_cruise_buffer_ft`.
   The buffer (1,000 ft default) exists because model vertical resolution near
   FL180 is ~1,000–2,000 ft per level, so exact containment is falsely precise.
3. **The deck is stratiform, not the cell's own cumulus** — bulk cover ≥
   `embed_deck_cover_pct` **in the ICAO band containing cruise** (boundaries
   imported from `sounding/clouds.py`, not re-typed). The existing OVC-only
   fallback is kept for models that publish no bulk cover (ECMWF via Open-Meteo).

**The decision — route level.** EMBEDDED fires iff the longest **contiguous** run
of embedded points spans ≥ `embed_min_nm` (50 nm default), measured with the
midpoint-owned-cell convention (`route_geometry.cell_edges`) so the number agrees
with the `(Xnm/Ynm)` the card itself prints. Contiguous rather than total, because
EMBEDDED is RED for *"you cannot get around it"* — scattered points summing to
50 nm are cells with gaps, which is exactly what the coverage band grades. Points
failing the gate fall through to ISOLATED/SCATTERED/WIDESPREAD as before, and the
`realized == 0 → NONE` guard still runs first.

Simulated outcome:

| pack | model | conv | realized | embedded pts | longest contiguous | EMBEDDED? |
|---|---|---|---|---|---|---|
| old | icon | 53 | 26 | 1 | 10 nm | **no** (was RED, 41 %) |
| old | ecmwf | 1 | 1 | 0 | 0 nm | **no** (was RED) |
| new | icon | 11 | 11 | 1 | 10 nm | no |
| new | ecmwf | 1 | 1 | 0 | 0 nm | **no** (RED today) |

Both spurious REDs go and fall through to the coverage band → AMBER. ICON's
genuine *severity* RED on the refreshed pack is a different advisory and is
untouched.

**Rejected: a minimum cell count.** An earlier attempt (PR #569) read the false
alarm as a small-population artefact and added `CHAR_EMBED_MIN_CELLS = 3`. That
is not the bug — the deck never had to reach cruise — and a count is not portable
across packs anyway (point spacing was ~9 nm here and is something else
elsewhere). The contiguous-extent gate subsumes it; the constant is deleted.

**Rejected: a minimum deck depth.** Once containment is enforced it does almost
no work — of the 3 old-pack ICON points where a deck genuinely spanned cruise,
only 1 was thinner than 5,000 ft. And it cuts the wrong way: inside a 2,500 ft
layer at FL180 you are IMC and the cells *are* hidden, but a 5,000 ft floor would
call that avoidable. A thin layer is *escapable* (climb or descend 1,000 ft) —
which is a mitigation (26d), not evidence the cells are visible. If sliver layers
from the layer-builder turn out to fire in replay, add a ~1,000 ft floor for noise
rejection only.

**Promoted to catalog parameters.** `embed_min_nm` (50 nm, replacing the bare
`CHAR_EMBED_PCT`), `embed_cruise_buffer_ft` (1,000 ft, new) and
`embed_deck_cover_pct` (60 %, replacing the bare `_EMBED_DECK_COVER_PCT`) are all
user-tunable, resolved through `resolve_character_params` like the existing six —
so a consumer reaching the band through `classify_route_character` (§22) cannot
grade it with different thresholds than the card shows.

### 26c. The character card now badges its method (not a meteorological decision)

`ConvectiveCharacterEvaluator` built every `ModelAdvisoryResult` without
`primary_method_id`, so all three models reported `None`. The severity card does
badge it (via `driving_method_id`) and correctly showed "thermo" for ICON — but
**the character card is the one that rendered the RED**, and it gave the pilot no
indication that ICON was graded on a different track from the other two.
`driving_method_id` sources from `AdvisoryHighlights`, which this evaluator does
not produce, so the effective method travels out of `build_character_points`
(which already visits every sounding) instead. A fallback anywhere on the route
wins the badge outright: "some of this model's cells were graded on
thermodynamics" is exactly what the badge exists to carry, and averaging it away
would restore the silence.

### 26d. Embedded convection gains an altitude mitigation

EMBEDDED is RED because a deck hides the cells: no see-and-avoid, nothing to
circumnavigate around. A different cruise level is often exactly what restores it,
and until now the card offered nothing — the "lightbulb" was absent on the one
band where altitude is most likely to be the answer.

**Both directions are valid and read differently.** *Descend below the deck*
restores see-and-avoid underneath the cells, and stays consistent with the
existing `_vmc_below_base` / `base_clearance_ft` geometry (§15/#298) rather than
becoming a competing second answer to the same question. *Climb above the deck* is
VFR on top: buildups penetrating the layer are visible and can be circumnavigated.
Climbing is legitimate **even when tops are far above the candidate altitude** —
seeing them is the point, not out-topping them.

**Mechanics.** `build_character_points` takes a `cruise_ft` override, and the
evaluator re-derives the **full band** at each candidate on the shared
`MITIGATION_BIN_STEP_FT` (500 ft) ladder between the terrain floor
(`mitigation_min_base_agl_ft` above `ctx.elevation.max_elevation_ft`) and
`ctx.flight_ceiling_ft`, taking the level nearest planned cruise that is no longer
EMBEDDED. Recomputing the whole band rather than just `_point_embedded` is what
stops the tip offering an altitude that merely moves you into a different deck,
and it is what supplies an honest `mitigated_status` — the band you would
*actually* get there, typically SCATTERED/ISOLATED → AMBER, rarely GREEN. Per the
`Mitigation` contract that is the status of the addressed sub-issue, never the
advisory overall, and it never changes the grade.

**v1 is level-altitude only, deliberately.** The ≥ `embed_min_nm` contiguous test
is route-level and non-additive, so it **cannot** be expressed as a per-point cost
in `vertical_profile.solve()`'s cost field. A varying profile would have to be
two-step — the solver proposes a profile from a per-point "in-deck" cost, then the
contiguous-extent gate is re-evaluated against that profile — so `Mitigation
.profile` is left `None` rather than forced.

**Scoping.** Offered for EMBEDDED only, never WIDESPREAD/ORGANIZED: altitude
cannot fix horizontal extent. `_below_base_geometry` keeps emitting its clearance
note for ISOLATED/SCATTERED only — EMBEDDED gains the lightbulb *instead*, so one
card never carries two competing phrasings of the same idea. Per model, because
the band is per model; promoted to `aggregate_mitigations` only when the same
altitude clears **every** model currently grading EMBEDDED (reporting the worst
band any of them would still have there), because advice that helps one model and
not another is worse than none. This overrides the default representative-model
aggregation for this advisory alone.

**Its own terrain parameter, not `vfr_feasibility`'s.** `convective_character`
defines its own `mitigation_min_base_agl_ft` (3,000 ft), duplicating that
advisory's default. Reuse was considered and rejected:

- **It does not match the one cross-advisory read this codebase has.** The only
  such reads are `ifr_feasibility.py:344/347`, where a *composite* reads
  `convective` and `convective_character` params because it re-derives those
  advisories' grades via `grade_convective_model()` / `classify_route_character()`.
  §22 exists so one formula cannot be computed two ways with two tunings.
  `convective_character` does not re-derive `vfr_feasibility`'s grade; the two
  merely both need a terrain-clearance number. That is coincidental co-need.
- **The number means different things.** `vfr_feasibility`'s description ends
  "Doubles as the scud-running margin beneath a deck" — a VFR-under-a-deck margin.
  The convective use is "how low may a cruise level be offered", an en-route
  MSA-ish concern. Same default, different reasoning; that description would
  mislead on the convective card.
- **Divergence is legitimate.** A pilot may reasonably accept a different margin
  for scud-running than for picking a cruise level. Coupling forecloses that.
- **Cost.** `vfr_feasibility` has no `*_PARAM_DEFAULTS` dict and no resolver — it
  reads the value as an inline literal at `vfr_feasibility.py:858` — so reuse
  would need an extraction there, buying coupling in exchange for real work. Per
  the sparse-defaults model (#402/#403) a parameter left at its default costs
  nothing in storage.

This duplicates a *policy number*, not a *formula* — precisely what §22 does not
govern. `vfr_feasibility` is left untouched.

### Real-world validation needed

26a, 26b and 26d change advisory colours on real routes. Replay a corpus of packs
old-vs-new under the *same* config before drawing conclusions from any single
flight — dev and prod differ in how often models are missing, so a dev-only sample
overstates the fallback path's frequency.

- Confirm the two spurious REDs above fall to AMBER on the motivating packs, and
  that ICON's genuine severity RED on the refreshed pack survives all four fixes.
- Watch for sliver BKN/OVC layers from the layer-builder firing the containment
  test at cruise — the trigger for the ~1,000 ft noise floor 26b defers.
- Sanity-check the offered altitudes against real cruise levels on a corpus
  replay: an out that a pilot would not fly (oxygen, airspace, icing) is worse
  than no lightbulb.

---

## 27. Route extent is one measurement: distance-based, domain-scoped, per-tier

**Date:** 2026-08-25 · **Issue:** #571

Every route advisory answers *"how much of the flight is affected?"*. Fourteen
evaluators answered it fourteen ways, with **four incompatible geometry
conventions** shipping in the same object, and three of the differences produced
numbers that were simply wrong — numbers that reached the pilot, the LLM prompt
and the MCP/agent API.

The census, the per-model evidence and the staged plan are in
`designs/future/advisory-extent-consolidation.md`. What follows is the
convention that replaced them.

### The four conventions

| # | Convention | Where it lived | What it fed |
|---|---|---|---|
| 1 | `total_nm × affected/total` (proportional) | `format_extent` | **every message** |
| 2 | Σ midpoint-owned cells of affected points | `summarize_evidence.affected_nm` | the JSON `affected_nm` |
| 3 | Midpoint cells over the longest **contiguous** run | `longest_embedded_run_nm` | the character EMBEDDED gate |
| 4 | `max(d) − min(d)` — raw span **including gaps** | `_terminal_deck_extent` | the VFR mitigation tip |

Plus `affected_pct` as a **point** ratio, a fifth answer. Route points are not
evenly spaced — `interpolate_route` fills at a fixed 10 nm and inserts extra
points at waypoints — so 1 and 2 never agree. On the trigger pack:
turbulence/gfs printed 164 nm beside an `affected_nm` of 173.3;
enroute_precip/ecmwf printed 55 nm beside 45.5.

### The decision

One value object per *advisory × model × severity tier*, `RouteExtent`, built
once from the same `cell_edges` geometry the ribbon uses, and formatted directly.

1. **The percentage denominator is distance, not point count.** Uneven spacing
   stops mattering, and the nm and the percentage become consistent by
   construction rather than by discipline.

2. **`domain_nm` travels with the extent.** `mountain_wind` restricts its domain
   to the route's mountain points and then multiplied that point fraction by the
   *whole route length*: ICON printed "543nm/582nm (93%)" for a footprint of
   131.8 nm — a ~4x overstatement, which the digest promoted to a watch item and
   narrated as a day-to-day swing between two fractions whose denominator was
   itself moving. Carrying the denominator on the extent removes the route length
   the code had lying around to multiply by, so the defect is structurally
   unavailable rather than merely fixed. Such an advisory must then **name** its
   denominator in the sentence — "132nm of 190nm of high terrain" — following
   `sun`, the one advisory that already said "of the sunlit route".

3. **One extent per severity tier.** "Severe CAT over 146nm (25%)" meant severe
   at *one* point, moderate at two and light at thirteen. The RED itself was
   correct and deliberate — a single free-atmosphere severe layer at cruise is a
   real hazard, and the bypass stays (`test_free_atmosphere_severe_still_forces_red`)
   — but a bypassed grade must **describe itself honestly** rather than borrow a
   coverage number that describes a different population. `convective` had fixed
   the phrasing half of this in #300 while its structured fields still carried
   the any-risk population (ecmwf printing 45% beside an `affected_pct` of 68.8);
   both now come from the tier's own extent.

4. **Contiguity is a reducer on the same geometry**, not a separate function.
   `longest_run_nm` sits beside `nm` on one object, so a barrier-type hazard
   ("you cannot get around it", #568's EMBEDDED gate) and a union-coverage gate
   measure the same picture.

5. **`format_extent` takes the extent, not counts.** This is the part that makes
   the defect unrepeatable: there is no signature left that can recompute a
   different answer from the same inputs.

### What Stage 1 deliberately did NOT change

No threshold, gate, denominator or status. `affected_pct` stayed a point ratio
and the gates still keyed on point counts — making the *grade* distance-based
moves colours and belongs with the minimum-extent floor, measured together
against a pack replay. Stage 1's visible change is that every printed number is
the number the object ships.

### Stage 2 — the grade follows the geometry, and gets a floor

Stage 1 changed no colour: the gates still keyed on point counts while the
messages had already moved to distance. Stage 2 collapses the two.

- **`grade_extent` is the single gate**, keyed on `ext.pct`. `pct_above_threshold`
  is deleted rather than kept as a trap. `affected_pct` becomes
  `100 x affected_nm / domain_nm`, so the number that decided the colour, the
  number the sentence prints and the number the API publishes are one number.

- **A minimum-extent floor on every coverage-driven promotion**, `EXTENT_MIN_NM
  = 30` — "about three points" at `interpolate_route`'s fixed 10 nm spacing,
  expressed in the unit that survives a change of route length. The point count
  scales with distance, so the *weight of one point* scales inversely: on a
  582 nm route one point is 1.6% and harmless against a 20% gate; on a 120 nm
  route (~13 points) one point is 7.7% and two are 15%, clearing
  `imc_pct_amber`/`no_escape_pct_red` outright — and short flights are exactly
  where a 20 nm band of weather is most likely to be avoidable.

  The floor is capped at **half the domain**. Without that, a route shorter than
  the floor itself would grade GREEN however completely the hazard covered it —
  the #391 false-GREEN failure mode returning through the back door. At the cap
  any coverage of half the domain or more always reaches the percentage gate, so
  the floor only ever bites the partial-coverage case it was written for.

- **`min_run_nm`** folds the two contiguity measures into the same object.
  #568's EMBEDDED gate becomes a read of `longest_run_nm`, and the VFR
  terminal-deck tip stops measuring `max(d) - min(d)`: that span counts the
  *gaps*, so two field clouds 20 nm apart with clear air between them scored a
  20 nm "deck" and earned a corridor tip for something that is not there.

- **Turbulence's `red_pct = 50`** was hardcoded inside the gate and invisible in
  the catalog. It is now `route_pct_red`, a real parameter.

### Stage 3 — one set of keys, and an active rewrite of stored profiles

Twenty-four catalog keys across thirteen advisories expressed one idea, including
a generic pair in either word order (`amber_pct` and `pct_amber`, in *different*
advisories) and one pair of inverted polarity. They are now
`extent_pct_amber` / `extent_pct_red` / `extent_min_nm`. That census counts the
problem; the rename map covers twelve advisories, `convective_character`'s three
keys being deliberately excluded (see below).

**Consolidation is of shape and semantics, not of values.** Each advisory keeps
declaring its own default — `vfr_feasibility` at 15/30, `convective` at 20/50,
`enroute_precip`'s snow axis at 5 — and the per-advisory *label* carries the
domain word ("% of route in IMC", "% of route with poor agreement"). Collapsing
the defaults would have been a calibration change wearing a refactor's clothes.

`fiki_icing`'s pair flips to affected polarity, so every gate now reads the same
direction. A pilot who set "amber below 70% clear" meant "amber at or above 30%
affected", so the migration inverts the stored *value* along with the name.

**The trap this had to avoid.** `profile_sparsify` deliberately keeps any key it
cannot prove is a default — *"we never delete a value we cannot prove is a
default"*. After a rename the old keys are simply unknown keys, so they would
linger in every profile forever, doing nothing, while the pilot believed their
tuning was live. The migration therefore **actively rewrites** old key → new key
(093, with a real `downgrade()`), and the TypeScript sibling does the same on load
so an unmigrated or cached profile still renders the pilot's numbers.

**Two advisories deliberately stay out.** `convective_character`'s
`isolated_max_pct` / `scattered_max_pct` are three-way band boundaries, not an
amber/red pair, and `embed_min_nm` is a *contiguous-run* floor rather than the
union floor `extent_min_nm`; renaming either would assert an equivalence that is
not true. `mountain_wind` grades on wind speed and has no coverage gate to
consolidate.

### Stage 4 — time as a display axis

`RouteExtent.minutes` is `nm` at `ctx.cruise_groundspeed_kt` — cruise TAS
(`resolve_cruise_tas`: aircraft speed — profile fallback removed in #777 → the flight's own planned speed →
a generic light-GA fallback) less the route-average headwind, taken from the
per-point wind components the pack already carries. No new wind lookups, and the
same numbers the headwind advisory reports.

Miles are what the weather covers; minutes are what the pilot spends in it, and
the two diverge sharply on a slow aircraft or into a strong headwind. The figure
is appended to the message ("about 8 min in it") and suppressed below three
minutes, where it is noise rather than information.

**It does not gate.** `grade_extent` accepts `min_minutes`, but nothing passes
it. A large share of flights fall back to a profile-default cruise speed, so a
minutes gate would grade one aircraft differently from another for reasons the
pilot never set — a colour that moves on a number nobody entered. Promoting it
to a gate is a follow-up that starts by measuring real `cruise_speed_ias_kt`
coverage in prod, not a design choice available today.

The groundspeed is deliberately route-average and model-agnostic. Per-model,
per-point precision would be spurious for a figure whose input is often a
default, and it would make the same extent print different minutes on three
cards for the same flight.

### The denominator: assessed, not aspirational

`domain_nm` counts the miles the model could actually grade — in-domain **and**
assessed — not every mile of the route. The alternative (always the full route)
was considered and rejected: it silently reintroduces the dilution #391 exists
to prevent, where two snowing points among eight blanks read as 20% coverage of
a route the model never saw and fall under the amber gate. Thin coverage is
reported by `below_coverage` → UNAVAILABLE, which abstains; it must not be
reported by quietly diluting real evidence into a GREEN. In the common
fully-assessed case `domain_nm` is the route length, so this costs nothing.

### A real extent never publishes 0.0% (#578)

`published_pct` floors a non-zero extent at `0.1`. A sliver of a long route —
one flagged point among tightly-spaced arrival points, 0.15nm of 1000 — is
0.015% by arithmetic and rounds to `0.0` at the published precision. The
arithmetic is right and the publication is a lie: every consumer reads 0% as
"nothing wrong", so a RED verdict shipped with `affected_pct: 0.0` beside a
non-zero `affected_points`. That is the same false-report shape as #571 review
round 9 (the airport-scoped RED on a zero-length route), reachable by rounding
rather than by a missing denominator. The general predicate — flagged implies
non-zero published coverage — is asserted over every advisory × model in
`analysis/advisories/invariants.py`.

### Rejected

- **Fixing the messages without the value object.** #300 had already done that
  for `convective`'s string alone; the structured fields drifted straight back
  out of agreement. A shared primitive that owns both is what closes it.
- **Always using the whole route as the denominator**, regardless of what the
  model resolved. Tempting — it keeps every advisory's percentage comparable —
  but it silently reintroduces the dilution #391 exists to prevent: two snowing
  points among eight blanks would read as 20% of a route the model never saw and
  fall under the amber gate. The denominator is what the model could grade, and
  thin coverage is reported by `below_coverage` → UNAVAILABLE, which abstains
  rather than diluting real evidence into a GREEN. (An earlier draft of this
  section listed the *opposite* choice as rejected, contradicting both the
  paragraph above and the shipped code — #571 review.)

---

## 28. The Richardson CAT tiers scale by the layer's own thickness, not by altitude

**Date:** 2026-08-26 · **Issue:** #539 · **Supersedes:** §25(a)

§25(a) loosened the classical Miles-Howard tiers by a multiplier that was 1.0 at
and below 10,000 ft and ramped to 2.0 at and above 20,000 ft. The justification
was explicitly about **layer thickness** — "25 hPa spans ≈230 m at 950 hPa and
≈800 m at 300 hPa" — and altitude was used as a stand-in for it. §25 said so
itself, in the scope notes: *"The principled follow-up is scaling by each layer's
actual thickness Δz — available per level pair since (d) — which subsumes both
the altitude ramp and per-model spacing."* This is that follow-up.

### Why the proxy leaked

Thickness is a function of altitude only for a **fixed level set**. Ours is not
fixed — it varies per model, and per model it varies with whether GRIB enrichment
fired:

| model / source | levels around 2,500 ft | Δz there | old scale | new scale |
|---|---|---|---|---|
| GFS (extended), ICON-EU via GRIB | 950 → 925 hPa | ~730 ft | 1.00 | 1.00 |
| ICON, UKMO (Open-Meteo) | 950 → 925 hPa | ~730 ft | 1.00 | 1.00 |
| ECMWF (Open-Meteo, 13 levels) | 1000 → 925 hPa | ~2,140 ft | 1.00 | 2.00 |

The bottom row is the defect: an ECMWF layer three times as thick as the GFS one
at the same altitude got the identical multiplier, so ECMWF's Ri kept its full
coarse-resolution positive bias with no correction at all. The review bot raised
this in #534 rounds 2 and 5; UKMO and Météo-France were never spot-checked, and
they are coarse from 900 hPa up, where the ramp also left them classical.

### The law

```
scale = clamp(Δz / 1,000 ft, 1.0, 2.0)
```

`_RI_DZ_REF_FT` = 1,000 ft is the thickness at which the classical tiers stand
unscaled — the top of the 100–300 m shear-sheet band the whole correction exists
for. The floor keeps the tiers from ever going *below* Miles-Howard: the
classical value is the physical criterion, and a finer-than-reference layer is no
reason to claim turbulence at a Ri the theory calls stable. The cap
(`_RI_DZ_SCALE_MAX` = 2.0) is §25's ×2, kept: a Ri differenced across a 150 hPa
gap is a bulk Richardson number of dubious meaning and must not loosen the tiers
without limit. Bulk-Richardson literature supports depth-dependent critical
values, which is the same argument from the other direction.

### Calibration: the ramp *was* this law, read through one model's geometry

The two constants were not fitted. Evaluate the thickness law on the level set
§25 was calibrated against — GFS / ICON-EU-GRIB, 25 hPa below 500 hPa and 50 hPa
above — and it lands on the ramp's own two knees:

| GFS layer | Δz | midpoint | old ramp | new law |
|---|---|---|---|---|
| 950 → 925 hPa | 727 ft | 2,136 ft | 1.00 | 1.00 |
| 700 → 675 hPa | 935 ft | 10,350 ft | 1.03 | 1.00 |
| 500 → 450 hPa | 2,524 ft | 19,550 ft | 1.96 | 2.00 |
| 350 → 300 hPa | 3,434 ft | 28,348 ft | 2.00 | 2.00 |

The ramp's 10,000 ft knee is exactly where that spacing passes 1,000 ft, and its
20,000 ft ceiling is exactly where the spacing steps from 25 to 50 hPa. So the
two calibration anchors the issue required — the EGNY→EGKB low-level case and an
FL300 jet flank — are preserved **by construction** on GFS and on ICON via GRIB,
not by tuning. `test_thickness_law_reproduces_the_altitude_ramps_own_knees` and
`test_ri_thresholds_loosened_in_upper_troposphere` pin both.

### What deliberately changes

- **ECMWF, UKMO, Météo-France, GEM at low and mid levels get looser tiers.**
  Their 50–75 hPa spacing genuinely averages the shear sheet away. This is the
  self-correction the issue asked for, and it needs no per-model configuration.
- **GFS between roughly 12,000 and 18,000 ft gets *tighter* tiers** (1.03–1.19
  where the ramp gave 1.33–1.77). Its 25 hPa layers are ~1,000–1,200 ft thick
  there — near the reference — and the ramp was loosening them on altitude
  alone. Erring toward the classical tiers is the under-detection direction,
  which §25 already recorded as the fail-safe one.
- **The residual half-layer bias is gone by construction.** §25(d) evaluated the
  altitude scale at the physical layer's midpoint to reduce it; there is now no
  altitude to evaluate.

### Why this does not re-open #533

The cry-wolf that motivated #533 was "severe CAT at 2,500 ft for a week", and
tier loosening was only one of six fixes. The guards that actually bound the
low-level false-alarm rate — §25(b) mixed-layer suppression, §25(c) BL tagging
with an AMBER floor and the route-percentage gate, §25(f) moderate-or-worse for
RED-via-coverage — are all **independent of Δz** and untouched here. And the
model that produced the complaint, ICON, is on 25 hPa spacing at that altitude
whether it comes from Open-Meteo or GRIB, so its tiers there are unchanged.

### Δz comes from the Ri's own level pair, not from the painted band

`compute_stability_indicators` differences level *i−1* → *i*, so that pair is the
Ri's physical extent. §25(d)'s base-extension rule declines to extend a band
across a gap wider than 100 hPa — but that answers *where to draw the layer*,
which is a different question from *how much the model smoothed the shear away*.
Across a sparse column the Ri really was taken over the wide gap, so the bias
really is that large; `_layer_thickness_ft` reads the pair and the cap bounds the
result. `test_thickness_comes_from_the_ri_pair_not_the_painted_layer` pins the
two behaviours together. Where the lower level carries no altitude, Δz falls back
to a standard-atmosphere estimate from the pressures rather than to the reference
thickness — a coarse model must not silently borrow a fine model's tiers.

### Files changed

- `analysis/sounding/vertical_motion.py` — `_RI_DZ_REF_FT` / `_RI_DZ_SCALE_MAX`
  replace `_RI_LOOSEN_BASE_FT` / `_RI_LOOSEN_TOP_FT` / `_RI_LOOSEN_MAX`;
  `_ri_threshold_scale` takes Δz; new `_layer_thickness_ft`; `_classify_cat_risk`
  and its `_build_cat_layers` call site take the thickness instead of the
  midpoint altitude.
- `web/ts/data/metrics-catalog.json`, `app/…/Resources/metrics-catalog.json` —
  `richardson_number.best_used_for` reworded from the altitude ramp to the
  thickness law. Also fixes `cat_risk`, which was **missed by #533/#534**: its
  `theory` and `thresholds` still published the pre-#533 flat 0.5/1.0/2.0 tiers
  while `richardson_number` in the same file published the classical ones — the
  same help-text-vs-code disagreement §25 set out to fix, left in the other
  entry. Both entries now read 0.25/0.5/1.0 plus the thickness scaling.
- `designs/analysis-metrics.md` §3.4 — the multiplier table is keyed by Δz.
- Tests: `tests/test_vertical_motion.py`. The two tier tests were keyed to
  altitude bands; they are re-keyed to the geometry they claim to reproduce
  (the low-level one to ICON/GFS's real 25 hPa spacing at the 2,500 ft cruise,
  not a synthetic 50 hPa column), plus new tests for the floor/cap, the
  ramp-knee equivalence, the Ri-pair-vs-painted-band split, the
  standard-atmosphere fallback, and the coarse-model low-level loosening.

### Real-world validation needed

The empirical half of the issue's calibration ask is **not done** — this branch
has no pack store, so the numbers above are the level-set geometry, not a replay.
Before trusting the behaviour changes:

- Re-run the EGNY→EGKB pack and confirm ICON AMBER / GFS AMBER / ECMWF GREEN
  (§25(f)) still holds. ECMWF is the one at risk: its low-level tiers double, so
  its 3/17 light points could move up a tier.
- Spot-check UKMO and Météo-France — the models §25 never checked. They gain the
  most loosening; confirm it surfaces real shear rather than noise.
- Confirm an FL300 jet-flank case grades identically to §25.
- Check a GFS mid-troposphere (12,000–18,000 ft) turbulence case for the
  tightening called out above — that is the one direction this change can lose a
  detection §25 would have made.

---

## 29. The boundary layer is measured from the model's ground, not from the lowest delivered level

**Date:** 2026-08-26 · **Issue:** #541 · **Refines:** §25(c)

§25(c) tags a CAT layer `boundary_layer` when it sits below the higher of the
detected mixed-layer top and **5,000 ft AGL**. The AGL half was computed as
`derived_levels[0].altitude_ft + 5,000 ft`. `derived_levels[0]` is the lowest
*delivered pressure level*, which is not the ground.

### What the fetch actually delivers over terrain

The first scope question of #541 was whether anything clips sub-surface levels.
Nothing does, at any stage:

| stage | behaviour over high terrain |
|---|---|
| Open-Meteo (`fetch/open_meteo.py`) | every level in the model's list is requested and returned; sub-surface levels carry the model's own downward extrapolation. No surface-pressure filter exists in the request or the parse. |
| GRIB enrichment (`fetch/grib/`) | replaces delivered levels one for one. `surface_pressure_hpa` is decoded (`sp`) and used as a *thermodynamic anchor*, never as a level filter. |
| `prepare_profile` | filters on missing temperature and dewpoint only. |
| `compute_derived_levels_core` | `altitude_ft` is geopotential height, i.e. **MSL**, falling back to a standard-atmosphere pressure→height map. Never AGL. |

So an Alpine crossing at 8,000 ft terrain (surface pressure ≈ 755 hPa) still
produces a column starting at 1000 hPa / ~364 ft MSL, with the seven lowest
levels inside the mountain. `derived_levels[0].altitude_ft + 5,000 ft` put the
"AGL" boundary-layer ceiling at 5,364 ft MSL — roughly 2,600 ft *below the
ground it claims to be 5,000 ft above*.

Both failure directions the issue anticipated are real, and they compound:

- **Ridge-level shear reads as free atmosphere.** A shear sheet at 9,000 ft
  MSL is ~1,000 ft AGL over that terrain — squarely the entrainment/capping
  band the fallback exists for — but sat above the mis-placed ceiling, so it
  was tagged free-atmosphere and took §25(c)'s RED bypass. One point of a
  mountain crossing could RED the advisory, which is the #533 cry-wolf shape
  the fallback was introduced to prevent.
- **Sub-surface levels generate layers at all.** A Richardson number
  differenced across two below-ground levels describes the model's
  extrapolation, not air. It painted bands *inside the mountain* into the
  cross-section and fed them to the route-percentage gate.

### The anchor: model surface pressure, read against the column's own heights

`ground_altitude_ft()` locates the ground by log-pressure interpolation of
`surface_pressure_hpa` against the profile's own `altitude_ft` values,
extrapolating from the two lowest levels where the ground sits below them
(the flat-terrain case). Log-pressure is where the hypsometric relation is
linear, so the bracketing pair contributes its own mean layer temperature and
no standard atmosphere is assumed.

**Why not SRTM terrain**, which the issue offered as the alternative and which
`_run_point_analysis` already carries as `terrain_elevation_ft`:

- **Datum.** Every altitude the ground is compared against is the *model's*
  geopotential height. Mixing in a true-terrain number would put "ground"
  above levels the model itself treats as free atmosphere — the same
  wrong-datum class of bug as §21 and §20.
- **Physics.** The shear being tagged was integrated by the model over the
  model's smoothed orography. In an Alpine valley that orography can differ
  from the real ridge by thousands of feet; the boundary layer the model
  produced belongs to the surface the model has.
- **Reach.** `surface_pressure_hpa` rides on `HourlyForecast`, so it is
  available in every `analyze_sounding()` caller — the airport profile and
  the on-the-fly sounding paths included — while SRTM terrain exists only at
  route points.
- It is available on **every model**: `surface_pressure` is in
  `SURFACE_VARIABLES` and appears in no model's `unavailable_surface` list,
  and the GRIB decoders write it from `sp`.

SRTM stays the right input for *terrain clearance* (`_descend_below_icing`),
which is a question about the aircraft and the rock, not about the model's
column.

### What the ground datum is used for

One quantity, three uses, so the column has a single notion of "surface":

1. **The BL fallback ceiling** — `ground + 5,000 ft`, still max()'d with the
   detected mixed-layer top exactly as §25(c) specifies.
2. **The mixed-layer walk's surface parcel** (`mixed_layer_top_index(...,
   start_idx=)`). Below-ground levels are a dry-adiabatic downward
   extrapolation by construction, so θv is near-constant through them: started
   at level 0 over the Alps the detector reads the inside of the mountain as a
   ~6,900 ft deep "mixed layer" and suppresses every real layer beneath its
   top. Fixing the ceiling while leaving the detector reading rock would have
   traded one datum error for another.
3. **A cut for CAT levels.** Levels at or below the ground index are excluded.
   The level *at* the ground goes too: its Ri is differenced against the last
   below-ground level, so it is half-fictitious. The §8(c) negative-Ri
   surface-layer guard moves with it (`idx <= ground_idx + 1`).

### Deliberately unchanged

- **Flat routes.** There the ground is at or just below the lowest delivered
  level, so the ground index is 0 and nothing is suppressed. The only movement
  is the BL ceiling dropping by the ~80 ft between a sea-level field and the
  1000 hPa level — genuinely more correct, and too small to move a tag.
  `test_flat_route_grading_is_unchanged_by_the_ground_anchor` pins the #533
  EGNY→EGKB geometry.
- **The 5,000 ft depth itself.** §25(c)'s constant is not re-litigated here;
  only what it is measured from.
- **The tag is still not a mute.** A BL-tagged severe layer is floored at
  AMBER and still REDs past the route-percentage threshold (§25(c), §27).
- **No surface pressure → pre-#541 behaviour.** `ground_altitude_ft` returns
  None for a missing or out-of-range (≤300 / >1100 hPa) value, and every
  consumer falls back to the lowest delivered level. Old packs replay
  unchanged.

### Files changed

- `analysis/sounding/vertical_motion.py` — `ground_altitude_ft`,
  `ground_level_index`; `mixed_layer_top_index` /
  `_mixed_layer_top_index_lapse` take `start_idx`; `_build_cat_layers` takes
  `ground_idx` / `ground_ft`; `assess_vertical_motion` takes
  `surface_pressure_hpa`.
- `analysis/sounding/__init__.py` — passes `hourly.surface_pressure_hpa`
  through.
- `models/analysis.py` — `VerticalMotionAssessment.model_surface_altitude_ft`,
  published for the same reason as `mixed_layer_top_ft`: so the suppression is
  inspectable rather than a silent swallow. Mirrored in
  `web/ts/store/types.ts` and `RouteAnalysesResponse.swift`.
- Tests: `tests/test_vertical_motion.py` — the mountain-route case the issue
  asked for (sub-surface suppression, ridge-level BL tagging, free atmosphere
  above the raised ceiling, the ground-anchored mixed-layer walk) plus the
  flat-route no-change pin.

### Real-world validation needed

As with §28, this branch has no pack store, so the numbers above are column
geometry rather than a replay. Before trusting the behaviour change:

- Replay an Alps crossing (e.g. LFMD→LSGG or LSZS→LIMC) and confirm the
  cross-section no longer paints CAT bands below terrain, and that ridge-level
  severe now grades through the coverage gate instead of RED-ing outright.
- Confirm a flat UK/North-Sea route grades bit-identically to before.
- Spot-check a model whose `surface_pressure` comes from GRIB rather than
  Open-Meteo (ICON-D2, ECMWF a1) that the anchor lands in the same datum as
  the reconstructed geopotential heights of §20.

---

## 30. The below-base VFR escape is asked per convective cluster, not per route

**Date:** 2026-09-02
**Issue:** #593
**Context:** `below_base_escape` (#298 geometry, swept over altitude and consumed
by `vfr_feasibility` as an advice-only mitigation) was landed, unit-tested, wired
in — and never fired on a real route.

### The failure

`_below_base_geometry` took the whole route at once:

```python
realized = [p for p in points if p.is_convective and p.realized]
...
if any(cruise_ft >= p.convective_base_ft for p in resolved):
    return _BelowBase("within_layer")
```

To be "below the cells" you had to be below **every** resolved cell base on the
entire flight. On a long route crossing more than one system that is essentially
never satisfiable, and the sweep answered `within_layer` at every candidate
altitude for every model.

Pilot-flown ground truth, LFMD→EGTF 2026-08-27 at FL180 (pack
`lfmd_…_egtf_2026-08-27_d0_…` in eval staging):

- **200–300 nm:** a large system that was genuinely circumnavigable and flyable
  underneath — the pilot flew just below the cloud around FL150.
- **Arrival end:** a *different* system hours later, handled by being ready to
  divert, with ECMWF towers based at **1,466 ft and 1,963 ft** (ICON 1,732 ft).

The arrival towers condemned every candidate level for the whole flight. Dumping
the full ladder confirmed it: every altitude, every model, `geom=within_layer`.

### Decision

**A route is not one weather system, so the question is asked per system.**
`convective_clusters` (in `analysis/sounding/convective.py`, beside the other
`ConvCharPoint` reducers) splits the realized cells into maximal contiguous
along-track runs, and `below_base_escapes` runs the below-base geometry over each
cluster's points instead of over the route.

Four sub-decisions, three of them the issue's own open questions:

**(a) Contiguity has no gap tolerance.** A cluster is the index run of
consecutive realized cells — the same convention `route_extent` measures
`longest_run_nm` with, so this module has one definition of "contiguous
along-track run" rather than two. Bridging a gap would claim miles the geometry
was never tested over. Fragmenting a system is the conservative direction (each
fragment must clear on its own), and the fragments are folded back together
*after* testing, which asserts nothing untested: `_merge_same_level` merges
clusters that resolved to the same altitude, taking the tightest base and
margin. The band needs no merging — it is route-wide, so two escapes at one
altitude necessarily share it.

**Merging is keyed on the cluster index, not on list position** (review round 1,
Critical). A cluster that cleared at no altitude is simply absent from the
results, so on an A-B-C route where only A and C clear, they sit next to each
other in the result list with nothing recording that B lies between them.
Folding on list adjacency produced one span running straight through B —
"you would be below the cells there" over cells the sweep explicitly never
confirmed clear, which is this section's own false assurance returning for three
clusters. Only consecutive cluster indices merge, so the only thing between two
folded spans is quiet air.

**(b) The terrain floor is per cluster** (open question 1: yes). The route-wide
`max_elevation_ft` floored the ground-truth flight at 8,000 ft because of the
Alps *at departure* — a bound that says nothing about how low a pilot may fly
under a system over flat northern France 300 nm later. The advice is now scoped
to a stretch of the route, so `mitigation_min_base_agl_ft` is measured above that
stretch's own terrain (`max_terrain_between`, the span-scoped sibling of
`terrain_at_distance`). `_merge_same_level` re-checks the combined span before
folding two clusters together, because a col between them can be higher than
either. `_candidate_altitudes` keeps the route-wide floor as its default — the
EMBEDDED tip (§26d) is one level for the whole flight, where that *is* the right
bound.

**(c) Only `clear` qualifies, never `marginal`** (open question 2: no). The
buffer is what makes see-and-avoid real. The ladder is stepped at 500 ft, so a
`marginal` level normally has a `clear` one a step below and loses nothing; where
it does not, the reason is the terrain floor — and shaving the buffer against the
ground is precisely the wrong direction, especially given (e) below.

**(d) One mitigation per cluster** (open question 3), each naming the miles it
applies to, carrying a single-segment `MitigationProfile` over that span. Not a
whole-route profile: the transitions to and from cruise are the pilot's to plan,
and the below-base test is not a per-point cost `vertical_profile.solve` could
propose one from — the same limit §26d documents.

**(e) The offered level still names the base it came from.** Modelled convective
bases read low — grossly so for ICON on the ground-truth flight, less so for GFS
— which makes the offered level conservative. A pilot needs the number it was
derived from to check it against what they can actually see, so `base_fl` stays
in the rendered string alongside the altitude and the miles.

### What this deliberately does NOT change

**The band half stays route-wide.** An escape still requires both halves: the
cluster's geometry reads `clear` **and** the character band re-derived at that
level is in `AVOIDABLE_BANDS`. The band is a property of the whole flight ("are
there gaps to fly through at all"), it is what the character card publishes, and
re-deriving it over a cluster alone would be meaningless — a cluster is
contiguous cells, so its internal realized coverage is 100 % and every cluster
would read WIDESPREAD. Only `embedded` moves with altitude, which is exactly the
mechanism that must be allowed to veto a descent into a deck.

The consequence is a residual coupling in the same family as the bug fixed here:
a *second* cluster whose cells are hidden in a deck makes the route re-derive
EMBEDDED at the candidate level, and no cluster is offered an escape even though
the first one's geometry is clear. That is a defensible answer ("you cannot see
the cells on part of this route"), and it is pinned by
`test_an_embedded_route_refuses_every_cluster` so a future change to it is a
decision rather than an accident.

**No mitigation changes any grade.** Unchanged from the `Mitigation` contract:
the card grades the filed cruise, and the *altitude table* is what shows the
flight becoming feasible lower down, since `build_character_points` is already
altitude-parameterised and the table sweeps it.

**The annotate-only clearance note is untouched.** `_below_base_geometry` still
renders its route-wide `within_layer` / `deck` / `unresolved` / `clear` /
`marginal` phrase on ISOLATED/SCATTERED cards (§15/#298). It answers a different
question — "where is your *filed* cruise relative to the cells" — and a filed
cruise is one altitude for the whole route.

### Where the code is

- `analysis/sounding/convective.py` — `ConvCluster`, `convective_clusters`.
- `analysis/advisories/convective_character.py` — `below_base_escapes` (replacing
  `below_base_escape`), `_segment_floor_ft`, `_merge_same_level`;
  `BelowBaseEscape` gains `dist_from_nm` / `dist_to_nm`; `_candidate_altitudes`
  gains a `floor_ft` override.
- `analysis/advisories/_helpers.py` — `max_terrain_between`.
- `analysis/advisories/vfr_feasibility.py` — emits one tip per cluster.
- `analysis/advisories/strings.py` — `vfr.mitigation.below_base` now names the
  miles as well as the altitude and the base.
- Tests: `tests/analysis/advisories/test_vfr_convective_axis.py` —
  `TestBelowBaseEscape` (two clusters where only one escapes, the WIDESPREAD and
  EMBEDDED band refusals, the per-cluster terrain floor, the merge's terrain
  re-check, and the three-cluster case where the unresolved middle one must not
  be merged over) and `TestTheEscapeIsAdviceOnly` (grades identical with and without
  the tip).

### Real-world validation — done (2026-09-02)

The unit tests are constructed geometry, so the behaviour was replayed against
the pilot-flown ground-truth pack (`lfmd_…_egtf-2026-08-27`, FL180) before this
was trusted. Result:

| model | tip | span | modelled bases |
|---|---|---|---|
| gfs | cruise 9,500 ft | 187–207 nm | ~FL116 |
| icon | cruise 6,000 ft | 237–247 nm | ~FL84 |
| ecmwf | none | — | — |

All three checks hold. Both tips land on **mid-route** clusters; the arrival-end
cluster — whose cells are based near 1,500 ft and which the pilot handled by
being ready to divert rather than by cruise altitude — is offered nothing, which
is the whole point of scoping to clusters. `vfr_feasibility` stays AMBER with and
without the tips.

The offered levels are **lower than the FL150 the pilot actually flew**, exactly
as predicted: the tip clears the *modelled* base by `base_clearance_ft` (2,000 ft),
and the modelled bases read low. GFS is the useful calibration point — its
~FL116 matches the pilot's own report that GFS "showed the convection above FL110
or FL120", so on the model that got bases roughly right the tip is one buffer
below reality rather than wrong. ICON's ~FL84 reproduces its known low bias on
this flight (the pilot reported ICON's base as "much higher" in reality), and it
is why the tip names the base it reasoned from: a pilot can see FL84 is too low
and discount it. See [[project_lfmd_egtf_20260827_ground_truth]] for the full
per-model account.

## 31. The boundary-layer top is the model's own PBL diagnosis where it publishes one

**Date:** 2026-09-03 · **Issue:** #540 · **Refines:** §25(b), §29

The mixed-layer top behind §25(b)'s CAT suppression and §25(c)'s `boundary_layer`
tagging came from one detector: a θv parcel walk up from the surface level
(`mixed_layer_top_index`). That criterion answers "how deep is the well-mixed
layer", which is the right question on a convective afternoon and the wrong one
at night.

### The parcel walk cannot see a stable boundary layer

θv is near-constant through a mixed layer and climbs through the capping stable
air — that gradient is exactly what the walk keys on. Off a *stable* surface θv
climbs from the very first level, so the walk stops at the surface parcel and
reports "not mixed". `mixed_layer_top_ft` comes back `None`, nothing is
suppressed, and the tagging ceiling falls back to §25(c)'s fixed 5,000 ft AGL
slab.

That is not a rare corner. It is every nocturnal and every stably-stratified
profile — the same profiles that carry low-level jet shear, which is precisely
the shear that most needs classifying as boundary-layer rather than free-air.
§25(b) already recorded the symptom from the other side: the detected top
swinging ~1,000 ↔ 7,400 ft between adjacent points of one ICON route.

### `blh` answers the question the tagging actually asks

ECMWF diagnoses the PBL top natively as `blh`, from a bulk Richardson number —
**one definition that spans stable, neutral and convective regimes**. The tag
does not want "is this air well mixed", it wants "is this layer inside the
boundary layer", and the bulk-Ri diagnosis answers that in all three regimes
where the parcel criterion answers it in one.

It was already in the a1 delivery order and simply never decoded, so no
subscription change was needed. Confirmed against the 2026-09-02 18Z a1 file:
`blh` is present (alongside `capes`, `msl`, `ptype`, `10fg`, `degm10l`, `fzra`,
`lsp`, all still undecoded).

`blh` is **metres AGL** and is normalized to MSL with the model's own orography
at decode — the same treatment `deg0l` gets (§21/#487) and for the same reason:
the consumer compares it against `DerivedLevel.altitude_ft`, which is MSL.
Dropped rather than passed through as AGL when terrain is unknown; a depth with
no ground to add is not a level.

### Two fail-safes on a decoder-sourced value

- **Ignored at or below ground.** A native top under the surface parcel means
  the two datums disagree, not that the boundary layer is thin — fall through
  to the parcel walk. Note this reads against §29's ground index, so on an
  Alpine column "ground" is the model's own surface, not `derived_levels[0]`.
- **Clamped to the parcel walk's own depth cap** (`_MIXED_LAYER_MAX_DEPTH_FT`),
  so a runaway value cannot suppress the whole column.

Both guards live in one predicate, `_native_bl_applies`, which is also what the
published `mixed_layer_top_source` label reads. Deliberate: the guard and the
label describing it cannot drift apart.

### What this buys, and what it changes

On a shallow nocturnal BL what native buys is **suppression** — shear inside the
stable layer stops being reported as free-air CAT. On a deep convective BL it
also raises the tagging ceiling. Worked example, a nocturnal inversion profile
(surface 300 ft, `blh` → 1,800 ft MSL):

| | mixed-layer top | CAT layers reported |
|---|---|---|
| θv walk alone (today) | none | **300–1,750 ft SEVERE**, 1,750–3,300 ft MODERATE, 12,000 ft MODERATE |
| native `blh` | 1,750 ft (`source="model"`) | 1,750–3,300 ft MODERATE, 12,000 ft MODERATE |

A SEVERE layer disappears. That is the intended effect — it was boundary-layer
roughness misread as free-atmosphere shear because the detector could not see
the boundary layer it sat in — but it is a real reduction in what is reported
and is the thing to watch in validation. The free-atmosphere layer above is
untouched: this narrows what is reported, it does not blind the detector.

`mixed_layer_top_source` (`"model"` / `"derived"` / `None`) is published for the
same reason `mixed_layer_top_ft` and `model_surface_altitude_ft` are: the two
detectors disagree by thousands of feet on stable profiles, so which one spoke
is part of reading the number.

### Deliberately unchanged

- **§25(c)'s `max()` with the 5,000 ft AGL fallback.** That reasoning is about
  the tagging *ceiling* and is independent of how the top was obtained. The
  constant is not re-litigated here.
- **§29's ground datum.** Native is read against the same model surface; this
  changes which detector supplies the top, not what it is measured from.
- **The tag is still not a mute.** A BL-tagged severe layer is floored at AMBER
  and still REDs past the route-percentage threshold (§25(c), §27).
- **Every non-ECMWF model.** No PBL height published → `native_bl_top_ft` is
  `None` → the parcel walk runs exactly as before. Old packs replay unchanged.

### Open-Meteo is deferred, not done

Open-Meteo exposes `boundary_layer_height` for *some* models. Adding it to a
model endpoint that does not support it makes Open-Meteo **reject the whole
request**, so that model loses every surface field — a live per-model
availability probe is a prerequisite. Everything downstream of the decode is
model-agnostic, so the remaining work is the probe plus per-model
`unavailable_surface` entries.

### Files changed

- `fetch/grib/decode.py` — `blh` → `boundary_layer_height_m` in
  `_ECMWF_CLOUD_DIAG_FIELD_MAP`; AGL→MSL normalization in
  `build_ecmwf_cloud_diagnostics`.
- `models/analysis.py` — `NWPCloudDiagnostics.boundary_layer_top_ft`,
  `VerticalMotionAssessment.mixed_layer_top_source`.
- `analysis/sounding/vertical_motion.py` — `_native_bl_applies`,
  `_index_at_or_below`; `mixed_layer_top_index` and `assess_vertical_motion`
  take `native_bl_top_ft`.
- `analysis/sounding/__init__.py` — passes
  `hourly.nwp_cloud_diagnostics.boundary_layer_top_ft` through.
- Tests: `tests/test_grib.py` (decode + the no-terrain drop),
  `tests/test_ecmwf_sample.py` (field-presence range),
  `tests/test_vertical_motion.py::TestNativeBoundaryLayerTop`.

### Real-world validation needed

The table above is column geometry, not a replay. Before trusting the behaviour
change, replay a pack store and measure how often `mixed_layer_top_source` comes
back `"model"`, and what happens to the low-level SEVERE count on nocturnal
legs — the change should remove BL-internal severes and leave free-atmosphere
layers alone. A nocturnal LLJ case is the one to look for.

---

## 32. A TAF is read at ETA as prevailing plus the worst temporary group, and only while it is valid

**Date:** 2026-09-14 · **Issue:** #610 · **Refines:** §12 (outside the alternate window)

Pilot feedback on an LFRM→EGSC briefing: watch point 1 said *"The EGSC TAF is
currently VFR at ETA"* on a day Cambridge issued no TAF. The per-airport line the
digest reads (`TAF at ETA [cat] (trend)`) was wrong in three independent ways.

### What the old reading did

1. **Expired TAFs were used.** aviationweather.gov returns an airport's most recent
   TAF however old it is, and nothing checked the TAF's own validity. The EGSC TAF
   was `TAF EGSC 111404Z 1115/1117 29006KT 9999 SCT035` — valid 11 Sep 15–17Z —
   and was read as "VFR at ETA" for 13 Sep. Four of 20 TAFs on that route were
   expired (EGSC, EGUW, EGUL, EGYM), one of 12 on an LFRM→EDDK route (ETNN). Fields
   that issue TAFs only in opening hours make this routine.
2. **The last-listed group won.** A later group with no ceiling or visibility — a
   wind-only `BECMG`, `BECMG SCT020`, a bare `PROB30 TEMPO +SHRA` — beat an IFR
   `TEMPO` at the same time and, having no category itself, blanked the line. Four
   of 20 on the EGSC route, including EGSS 2 nm from the route with a LIFR METAR.
   A `BECMG` stopped applying once its transition period ended.
3. **Significant weather was dropped.** A `TEMPO … BKN008CB` at ETA reached the
   digest as `[IFR] (TEMPO)`.

### The reading now (euro_aip `WeatherAnalyzer.taf_conditions_at`)

- **Validity first.** A TAF whose validity does not contain the ETA gives no reading.
  The line says `TAF: none valid at ETA (latest TAF valid 11/15Z-11/17Z)`, so the
  digest can say there is no current TAF rather than quote an old one.
- **Prevailing** is the main body with change groups applied in time order. `FM`
  replaces the forecast from its start. `BECMG` applies fully once its period has
  ended; *during* the period the field-wise worse of the before and after states is
  used (lower ceiling with its layers, lower visibility, union of weather). An
  improving `BECMG` cannot be counted on before it is due, and a deteriorating one
  must be planned for from its start.
- **Temporary** groups (`TEMPO`, `PROB`, `INTER`) valid at ETA are each laid over
  prevailing, so a group that states only weather inherits the cloud and visibility
  it does not restate — it always has a category. The worst one is reported beside
  prevailing only when it is strictly worse: `TAF at ETA [VFR], TEMPO [IFR]`.
- **Category at ETA** (`taf_flight_category_at_eta`, used by the UI badge, worst-TAF
  summary and refresh delta) is the worse of the two — the same conservative
  direction as §12.
- **PROB30 is included here and labelled** (`PROB30 TEMPO [IFR]`). §12 disregards
  PROB30 because it answers a legal question (is an alternate required); this line
  is situational awareness, and the label lets the reader weigh it.
- **Significant weather:** TS, FG, FZ, SN, GR, GS, PL, SQ, FC (substring match, so
  VCTS, FZFG, SHSN qualify) and CB/TCU cloud types, from prevailing or temporary
  conditions at ETA: `TAF at ETA [MVFR], TEMPO [IFR] (CB)`.
- **Wind** fields take the strongest of prevailing and temporary (gust first), so a
  `TEMPO` gust reaches the runway crosswind advisory.

### Not done: a window around ETA

Listing every group within ETA±1h (±3h at departure/destination) was measured on
three production packs (40 TAFs): one airport had anything worse within ±1h that
was not already at ETA, and only MVFR, while one line per group would add 2–9% to
the digest context on dense routes. The single instant is kept; revisit if pilot
feedback shows a miss the window would have caught.

### Known limitation

The TAF parser does not surface `NSW`, so weather a `BECMG` ends can linger in the
prevailing state and in significant weather — an overstatement, the safe direction.

### Applied beyond the digest line

- **METAR/TAF verification:** a TAF that does not cover the METAR's observation time
  is not attached to it, so an expired forecast is never scored. The applicable-group
  selection used for scoring is unchanged, keeping existing statistics comparable.
- **Alternate requirement (§12):** the TAF is parsed relative to the ETA, and when it
  covers none of the ETA−1h…ETA+1h samples the destination falls back to NWP
  consensus. §12's windowing policy is unchanged.

### Files changed

- euro_aip `briefing/weather/analysis.py` — `TafConditions`, `taf_covers`,
  `taf_conditions_at`, `trend_label`; `WeatherReport.from_taf(reference=)`.
- `models/observations.py` — `taf_valid_from/_to`, `taf_valid_at_eta`,
  `taf_prevailing_category_at_eta`, `taf_temporary_category_at_eta`,
  `taf_temporary_type`, `taf_significant_weather`; `AirportObservation.taf_at_eta_line()`.
- `tasks/route_weather.py` — `_apply_taf_at_eta`; `airports_with_taf` counts TAFs
  valid at ETA.
- (#629) The value-picking half of `_apply_taf_at_eta` (category, governing
  ceiling/visibility, strongest wind) moved to `analysis/taf_reading.read_taf_at`,
  shared with the historical map.
- `digest/prompt_builder.py`, `digest/text.py` — both render `taf_at_eta_line()`.
- `tasks/verification.py`, `tasks/alternate_requirement.py` — validity gate.
- Tests: `tests/test_taf_at_eta.py`; euro_aip `tests/briefing/test_weather/test_taf_conditions.py`.

---

## 33. Observed echo intensity is one VIP ladder, with the rain rate derived from it

**Date:** 2026-09-16
**Status:** Implemented (`observed/intensity.py`).

### Background

The "Observed now" section reported bare numbers: "Radar: peak 44 dBZ", "Rain
rate to 18 mm/h". Precise, and for a pilot scanning a briefing at D-0, close to
unreadable — dBZ is not a unit anyone converts in their head.

Attaching a word exposed that the app already held **three** disagreeing
intensity scales:

| Scale | Breaks | Where |
|---|---|---|
| Reflectivity ramp | 5 / 20 / 35 / 45 / 55 / 65 dBZ | `observed/imagery.py`, mirrored in TS and Swift |
| Rain-rate ramp | 0.2 / 1 / 4 / 10 / 30 mm/h | `observed/imagery.py` |
| Model precipitation | <1 light, 1–4 moderate, >4 heavy | `analysis/sounding/precipitation.py` |

Only the reflectivity ramp carried words, and only in the web legend. A 35 dBZ
echo was "moderate" there while its ~5.6 mm/h Marshall-Palmer equivalent was
`HEAVY` to `_classify_intensity` — one cell, two verdicts. At the top the two
observed ramps diverged by a factor of 2–3: the 45 dBZ orange is ~24 mm/h,
where the rate ramp's orange starts at 10.

### The decision

**(a) The categories are the NWS VIP levels**, with 5 and 6 merged:

| Word | dBZ | VIP |
|---|---|---|
| light | 18–30 | 1 |
| moderate | 30–41 | 2 |
| heavy | 41–46 | 3 |
| very heavy | 46–50 | 4 |
| extreme | ≥50 | 5–6 |

**(b) The rain-rate boundaries are derived from (a)** through Marshall-Palmer
`Z = 200 R^1.6`, then rounded: 0.5 / 2.5 / 10 / 30 / 50 mm/h. Exact values are
0.49 / 2.73 / 13.3 / 27.3 / 48.6, so rounding costs at most ~2 dBZ.

**(c) The ramps are built from the bands**, not written out beside them.
`_DBZ_STOPS` and `_RATE_STOPS` are generated from `DBZ_BANDS`/`RATE_BANDS` with
one colour per class, so a colour means the same class on either layer.

**(d) The word is phase-neutral**: "heavy echo", "heavy precip", never "rain".

**(e) It is not regional**, unlike `weatherbrief.units`.

**(f) It is a class, not a grade.** Phase 1 still computes no verdict; see the
carve-out recorded in `designs/current-conditions.md`.

### Reasoning

**Why VIP.** It is the only published word-scale for reflectivity in aviation
use, AIM references it ("avoid level 3 or greater"), and the ARINC 708 colours
on a pilot's own airborne radar approximate it. The old ramp was measurably
optimistic against that box: a pilot's radar is red from 40 dBZ and magenta
from 50, where ours stayed yellow-orange to 45 and red to 55. A briefing that
reads one notch softer than the panel is the wrong direction to be wrong in.

**Why derive the rate rather than cite a surface-obs table.** Both candidate
tables are real and they disagree by ~2× (WMO/FMH-1 light ≤2.5, moderate to
7.6, heavy above; UK Met Office slight <0.5, moderate 0.5–4, heavy 4–8). Either
would have left the two clauses contradicting each other, which is the bug we
started with. Deriving from the dBZ ladder guarantees agreement, and lands on
the published numbers anyway: 2.5 mm/h is exactly WMO's light/moderate line and
10/30/50 track the UK *shower* table. So the ladder is standards-compatible
without being a copy of any one standard.

**Why no dBZ→mm/h converter in our code.** OPERA ships RATE with its own
conversion already applied. Recomputing a rate from DBZH would second-guess the
product we chose to read, and the Z-R spread is wide enough that our answer
would differ: convective `300 R^1.4` and snow `2000 R^2.0` give very different
rates for one reflectivity. The relation appears in this module only as the
*consistency check* between two boundary sets, pinned by a test.

**Why phase-neutral.** OPERA RATE is liquid-equivalent and the observed payload
carries no phase field at all. The same 30 dBZ is ~2.7 mm/h as rain and roughly
a third of that as snow, while snow is the far bigger visibility problem —
`enroute_precip` weights it accordingly and remains the only surface that knows
the phase.

**Why not regional.** OPERA is pan-European with no US coverage, so a US table
would never be exercised on this data; there is no European dBZ word-scale to
switch to, only per-service colour choices; and an observation should not
change its name based on who is reading it.

### What we decided against

- **Regional ladders keyed off the route, like `units.py`.** Rejected: dead
  code for the only region where the alternative table applies (see above).
- **Aligning `_classify_intensity` (model precip, 1/4 mm/h) to the same
  ladder.** Deferred deliberately. It feeds `_SIGNIFICANT` in `enroute_precip`,
  so moving it changes advisory grades and needs an eval-corpus re-run. Its
  lower bar is defensible on its own terms — an hourly grid-box mean smooths
  the peaks a radar sees — but the divergence is now documented rather than
  accidental. **This is the open item from this decision.**
- **Six words (VIP 5 "intense" separate from VIP 6 "extreme").** A one-line
  summary does not earn six; both mean the same thing operationally.
- **Lowering `ECHO_MENTION_DBZ`/`FAINT_ECHO_DBZ` from 20 to the VIP-1 floor of
  18.** The 20 was measured against real frames and fixed a visible bug (93% of
  detections in a sample box sat below it, and drawing them at full strength
  made a dry France read as wet). The 18–20 sliver draws in the light-echo
  green but faintly, which is honest on both counts.

### Real-world validation needed

- A frontal day with widespread stratiform rain: does "light echo" over most of
  the route read as reassuring when it should? The concern is the opposite of
  the usual one — the ladder is convective-oriented, and 25 dBZ of steady rain
  in IMC is a real ceiling/visibility problem that the word "light" understates.
- A snow event: confirm the phase-neutral wording does not get read as rain by
  a pilot, and decide whether the observed clause should borrow
  `PrecipitationAssessment.surface_phase` from the nearest route point.
- Check the LLM digest does not restate "heavy echo" as a forecast severity
  despite the prompt note in `_format_observed_context`.

### Files changed

- `observed/intensity.py` (new) — `EchoIntensity`, `DBZ_BANDS`, `RATE_BANDS`,
  `classify_dbz`, `classify_rate`, `intensity_label`.
- `observed/summary.py` — clauses return `(text, category)`; the reflectivity
  and rain-rate clauses carry the word; "Rain rate" became "Precip rate".
- `observed/imagery.py` — `_DBZ_STOPS`/`_RATE_STOPS` generated from the bands.
- `models/observed.py` — `ObservedSummaryEntry.category`.
- `digest/prompt_builder.py` — class-not-verdict note in the observed context.
- `web/ts/visualization/cross-section/layers/observed-surface.ts`,
  `web/ts/visualization/layer-legends.ts`,
  `app/.../Views/CrossSection/Layers/ObservedSurfaceLayer.swift` — the ramp.
- `web/ts/data/metrics-catalog.json` + the iOS copy — the `observed_surface`
  card's `thresholds` (previously empty) and its theory text.
- Tests: `tests/observed/test_intensity.py`, plus updates to
  `tests/observed/test_payload.py` and `web/tests/unit/observed-conditions.test.ts`.

### Addendum 2026-10-03 (#652): smoothed map paint keeps the classes

The map's radar is now smoothed (bilinear between detected source pixels) so it
reads like Windy rather than as 2 km blocks. Three rules keep (c) true:

- **Colour is anchored on the class floors.** The ramp is flat inside a class;
  the blend toward a class runs over the 3 dBZ (0.15 decade for mm/h)
  *below* its floor. A value at or above a floor draws exactly that class's
  colour, and the only intermediate colours belong to values just under the
  next class, drawn one notch worse — the safe direction.
- **Smoothing never invents a value.** The interpolation is a weighted mean
  of *detected* neighbours only, so it cannot exceed the measured maximum or
  borrow a low from an empty or unseen pixel; an empty neighbour fades the
  alpha instead.
- **Every quantisation rounds up.** The per-frame tile canvas stores values
  rounded up to 0.5 dBZ / 0.025 decade, the paint bins round up to their upper
  edge (#655 follow-up; they first took the lower edge, a <0.5 dBZ optimistic
  slip), and a value never bins below a floor it reached, so 0.5 mm/h is
  never drawn as the 0.47 below it.

Cloud tops are not smoothed (see `designs/current-conditions.md`). The legend
stops are unchanged. Pinned by `tests/observed/test_imagery.py`
(`test_a_class_floor_draws_exactly_its_class_colour`,
`test_blending_happens_below_a_floor_never_above`,
`test_smoothing_never_exceeds_the_measured_maximum`) and
`tests/observed/test_tiles.py::test_a_class_floor_survives_the_canvas`.

---

## 34. "Significant since the briefing": category crossings with hysteresis, against the briefing, both directions

**Date:** 2026-10-01 · **Issue:** #637 · **Replaces:** the worsening-only refresh delta (#168 follow-on)

On flight day the live layer (`tasks/live_layer.py`) always *displays* the newest
METAR/TAF, SIGMETs and observed radar/lightning, with no thresholds. Separately,
`tasks/live_significance.py::classify_changes` decides which changes are
*significant* — the rows highlighted, the "Since this briefing" panel, and the
alert tier push delivery (#638) will consume. Neither touches a grade.

### Choices

- **Baseline = the briefing's own observations** (the immutable pack), not the
  previous refresh. The old delta diffed refresh-to-refresh, so a deterioration
  showed for one refresh and vanished at the next; with a 10-minute server tick it
  would have flashed for ten minutes. "What moved since the assessment was
  written" is what the pilot can weigh against the digest.
- **Both directions.** Fog lifting at the destination is as decision-relevant as fog
  forming. The old banner was worsening-only by design; the panel shows both, with
  an arrow. `last_refresh_delta` is still written (the worsening half) for clients
  that only know the banner.
- **METAR: flight-category crossing, with hysteresis.** A crossing counts once two
  consecutive reports sit on the same side of the baseline category, or the newest
  report is a SPECI (issued *because* a threshold was crossed). The previous report
  comes from the 3 h METAR window the fetch already returns. When the report before
  the newest *is* the briefing's own report, only a SPECI confirms. A confirmed
  crossing is then held until the return to the baseline category is itself
  confirmed — one odd report neither raises nor clears it. Cost: a routine-METAR
  station shows a real deterioration ~30 min late; that is the price of not
  alerting on a single gusty/showery report.
- **TAF at ETA: category change, no hysteresis.** A TAF is a deliberate issuance
  (AMD or a new TAF), not a noisy sample. Both sides must have a reading valid at
  ETA (§32); a TAF appearing or lapsing is not a crossing.
- **SIGMETs:** new, escalated to SEV, or no longer active (identity: FIR + sequence,
  as before). Highlight tier only — a SIGMET is an area, not an airport.
- **Observed radar/lightning on the route still ahead.** Lightning: any flash in the
  innermost ring (5 NM) of a route point not yet passed (distance flown from
  scheduled departure at planned speed). Radar: a VIP-3 "heavy" echo (≥ 41 dBZ, the
  AIM "avoid level 3 or greater" line, §33's ladder) in the innermost ring, only on
  ≥ 35 % radar coverage (a blind pixel is never read as clear or as an echo). Each
  is reported as appearing/disappearing relative to the briefing's observed block;
  a briefing without one (observed collector off) skips the dimension. Highlight
  tier only.
- **Two tiers.** `alert` = departure, destination and the top 3 ranked divert
  candidates (`ALERT_ALTERNATES`); everything else is `highlight`. An alert carries
  `new_alert` once per value (last-alerted memory on the live layer; a key that
  returns to the baseline is forgotten so a recurrence alerts afresh; a failed
  fetch keeps the memory). *Airport rows superseded by §45: they alert only
  when worse than already alerted, and the memory survives a return.*

### Rejected

- **Personal minima instead of flight categories.** Flight category is crude for an
  IFR pilot (MVFR→IFR at a well-equipped destination is not an event) — but per-user
  minima do not exist yet. The alternate-requirement band (§ alternate-requirement
  doc) was considered as a stand-in and rejected for now: it is a planning-time
  regulatory test, not a "did it move" signal. **Open question in #637.**
- **Raw thresholds (ceiling −500 ft, visibility halved).** Noisy and unit-heavy; the
  category is the operational unit already used everywhere else (comparison,
  alternates).
- **An LLM pass per tick.** Messages are deterministic, language-neutral shorthand;
  the AI digest instead gets a caveat ("written at 07:10, before N changes").
- **Alerting on corridor fields.** A 30 NM corridor routinely holds 20–30 reporting
  fields; alerting on all of them would bury the three that matter.

### Real-world validation needed

- A showery day: does the two-report rule suppress the flip-flopping it targets
  without hiding a real, persistent deterioration?
- Stations that never issue SPECI and report hourly: the confirmation delay doubles
  to ~1 h. Consider a "two reports or 45 min" rule if that bites.
- Lightning in the 5 NM ring at a point the aircraft passed early (a delayed
  departure makes the "ahead" estimate optimistic — it assumes an on-time start).

---

## 35. Live changes: no hysteresis, alert on the destination and every route SIGMET, a starting point when the pack has none

**Date:** 2026-10-02 · **Issue:** #637 follow-up · **Amends:** §34

Reviewed against the first real flight day (2026-10-02, 11 flights in the live
window). Every METAR/TAF change §34 raised was right on the raw reports; three
choices were not.

### Choices

- **No hysteresis.** A METAR flight-category crossing is a change on the first
  report newer than the baseline's that shows it; one report back at the baseline
  category clears it. A tick without a usable category neither raises nor clears a
  change (its alert memory is kept, so the next report does not alert twice). The
  pilot would rather see a deterioration at once than 30 min (an hourly station:
  1 h) late; a later trend view will show the flip-flopping §34 was guarding
  against, rather than hiding it.
- **Alert tier = the destination's METAR/TAF, plus every SIGMET change in the route
  corridor.** Departure and the top alternates keep their role label but are
  highlights for now. A route-airport tier (e.g. TCU en route alerts, a ceiling
  change does not) is a later refinement.
- **SIGMETs alert, and say where.** New, escalated-to-SEV and no-longer-active
  SIGMETs in the corridor are all alert tier. One whose area contains the
  destination or comes within `DESTINATION_SIGMET_RADIUS_NM` (25 NM — the terminal
  area an arrival, hold or go-around flies through) takes the `destination` role
  and its message says "(at destination)". The case: LELL→LEMI, LECB 3 / LECM 3
  EMBD TS TOP FL400, valid 08:35–10:35, ~10 NM from LEMI with a ~10:00 ETA — §34
  showed it as two route highlights.
- **One phenomenon issued by two FIRs is one change.** Different FIRs, same hazard
  and qualifier, validity starting within 30 min, areas within 10 NM of each other
  (padded bbox) → merged ("LECB 3 / LECM 3: EMBD TS"), keyed on both ids.
- **A pack without observations gets a starting point.** Observations and SIGMETs
  are fetched for D-0 briefings only, so a flight briefed the day before (6 of the
  11 on 2026-10-02) could never show a change. The first live fetch of a block the
  pack lacks is kept on the layer and changes are measured from it
  (`baseline_source = "live_start"`, "since live tracking began") — no briefing
  refresh, the pack stays immutable.

### Rejected

- **Keeping the two-report rule for push only.** Push (#638) is not built; decide
  its flicker handling there, on top of the alert-once memory.
- **Fetching observations for a D-1 briefing.** A 12–24 h old snapshot would make
  almost everything a "change" by flight day.

### Real-world validation needed

- Showery or fog-burning-off mornings: how often a destination flips category
  between consecutive reports, now that each flip shows.
- Whether "every route SIGMET alerts" is too loud on long routes crossing several
  FIRs with routine EMBD TS / MOD TURB.

---

## 36. What counts as a change at an airport: weather, wind and timing, by role

**Date:** 2026-10-02 · **Issue:** #637 follow-up · **Amends:** §34–35

Replaying the 2026-10-02 LELL→LEMI morning (now a regression scenario,
`tests/fixtures/live_scenarios/2026-10-02_lell_lemi.json`) showed the category
rule's blind spot: LEVC, under the route, reported TS / VCTS / CB from 05:09 to
07:30 at VFR/MVFR and the live layer never said so. It also alerted after the
change stopped mattering (LELL going IFR 1 h 50 after take-off, LELC after
landing).

### Choices

- **Four airport triggers**, each its own change (`conv:`, `wx:`, `wind:` and
  `metar:` keys), on the first report newer than the baseline's (§35):
  - *Flight category* crossing.
  - *Convective*: ``TS`` or ``VCTS`` in present weather, ``CB`` / ``TCU`` in a cloud
    group (read off the raw report, so packs from before this compare the same).
    Ranked TCU < CB < TS; a step up is a change, a step down an improvement.
    Recent weather (``RE…``) is history and ignored.
  - *Significant weather*: FZRA, FZDZ, GR, SQ, FC at any intensity, heavy
    showers (``+SH…``) and heavy snow (``+SN``, ``+RASN``…) appearing; clearing
    is an improvement. Light/moderate snow is left to the category change. A heavy
    thunderstorm (``+TS…``) is reported once, as convective, not twice.
  - *Wind*: the airport wind advisory crossing green → amber → red — the
    advisory's own thresholds (best-runway crosswind 15 / 25 kt, gust 25 / 35 kt,
    `route_weather._wind_advisory_status`), so the live layer and the briefing's
    wind advisory never disagree about what "too windy" is.
- **Tiers by role** (`AIRPORT_POLICY`):

  | | Destination, departure (until take-off) | Alternate | En-route airport (ahead) |
  |---|---|---|---|
  | Category | alert (worse) | highlight | highlight, only into/out of IFR/LIFR |
  | Convective | alert (worse) | highlight | **alert** (worse) |
  | Significant weather | alert (worse) | highlight | **alert** (worse) |
  | Wind advisory | alert (worse) | highlight | not reported |
  | TAF at ETA | alert (worse) | highlight | highlight |

  **Improvements never alert** (they are highlights), and a SIGMET ending is a
  highlight too. Departure is back in the alert tier — until take-off.
- **Only while it can still matter.** The departure until scheduled take-off;
  an en-route airport until the aircraft has passed it (distance flown at
  planned speed from an on-time departure, as for radar/lightning); the
  destination and alternates until arrival (the live window ends 1 h after).
  A change outside that is not reported at all.

### Rejected

- **Personal crosswind / gust limits.** No per-aircraft limit exists yet; the
  advisory thresholds are the shared definition. Revisit with aircraft profiles.
- **Wind at en-route airports.** Nobody lands there unless diverting, and the
  alternates (which is where a diversion goes) are covered.

### Real-world validation needed

- ~~Convective flicker at a station reporting TS → VCTS → CB every SPECI: each
  step up re-alerts once per value (TS→CB→TS alerts twice). Watch it before push
  (#638) consumes the alert tier.~~ Watched (2026-10-08/09: ~27 % of alert pings
  were repeats); closed by §45.
- A SIGMET merged across FIRs keeps its alert when a partner issues late or one
  lapses (the alert memory follows any shared member SIGMET), so one phenomenon
  alerts once.
- The "passed" estimate assumes an on-time departure at planned speed; a late
  departure drops en-route airports early.


---

## 37. Live changes read what was observed, and a SIGMET reissue is a replacement

**Date:** 2026-10-05 · **Issue:** #682 · **Amends:** §35–36

Reviewed against every `live_history.jsonl` from 2026-10-03 to 2026-10-05 (31
flights, 525 events, 51 alert tier). The real weather was flagged (LEPA→ELLX
embedded TS, LFBZ→LFMD LFMM SIGMETs, ENZV LIFR), but a good share of the alerts
came from two parsing bugs and two kinds of noise.

### Choices

- **Visibility for the category is the prevailing one.** In `9999 1400` (AUTO
  stations, minimum visibility without a direction) the second group is the
  minimum. metar_taf_parser read it as the visibility, so `LFBZ … 9999 1400`
  graded LIFR (an alert at departure) and `LFQQ … 2200 1000` LIFR instead of
  IFR. Fixed in euro_aip 0.19.1 (`visibility_min_meters` keeps the minimum,
  never used for the category). This changes every surface that grades a METAR
  through euro_aip, not only the live layer.
- **CB / TCU are what was observed** (amends §36 "Convective"): the raw METAR
  is cut at its trend (`TEMPO`, `BECMG`, `NOSIG`, `PROB30/40`) and remarks
  before matching, and the AUTO stations' `///CB` / `///TCU` (type detected,
  amount and height unknown) count. A `TEMPO FEW045CB` is a forecast. Cases:
  LFLY `///TCU … NOSIG` (missed), LFLY `CAVOK … TEMPO FEW060TCU` (alerted),
  LFBP `///CB` (missed), LFMT `///TCU … TEMPO SHRA FEW045CB` (reported as CB,
  and flip-flopped as the TEMPO came and went). Present weather was already
  body-only (euro_aip parses trend groups separately).
- **A SIGMET reissue replaces its predecessor** (amends §35 "SIGMETs alert").
  Same FIR, hazard and qualifier; validity starting from 15 min before the
  predecessor's end to 60 min after it; areas within 20 NM (padded bbox; a
  two-point "E OF LINE" area counts by its line); the predecessor in the
  baseline or seen on this flight. Shown as one row, "SIGMET LFMM T02
  replaces T01: EMBD TS", and the predecessor gets no row of its own
  (neither "new" nor "no longer active").
  - **Tier.** Highlight when the chain started from a SIGMET the briefing had.
    When it started from one that was itself new since the briefing, the row
    keeps that alert tier but **does not alert again**: the SIGMET is still
    not in the briefing, so it stays in the alert list, but push (#638) gets
    one alert per phenomenon. "Already alerted" is tracked on the chain
    (`chain_alerted`): when the predecessor never had a row of its own (T01
    and T02 both first seen on one tick), the reissue alerts once. A reissue that now reaches the destination
    (25 NM, §35) when its predecessor did not alerts afresh.
  - **Escalation to SEV is not a reissue** (the qualifier differs): it is a
    "New SEV SIGMET" alert, and the predecessor's "no longer active" shows.
  - **Identity.** The row key is the chain's first SIGMET plus this one
    (`sigmet:LFMM|T01+sigmet:LFMM|T02`): clients split on "+" to mark the listed
    SIGMET, and the trail groups on the first part, so T01's row and every
    reissue are one span, also across the tick where T01 had expired and T02
    was not out yet (LFMM, 12:30 → 12:42 on 2026-10-04).
  - Cases: LFMM T01 → T02 → T03 (2026-10-04) and LECB 2 → 3 → 4 → 5
    (2026-10-05) gave five "New SIGMET" alerts for two storm areas; now two.
    LECB 3 on 2026-10-02 (valid 08:35, next to LECB 2 which ran to 09:00) is a
    second cell, not a reissue: the 15-min early bound keeps them apart, and
    LECB 4 (09:00, over LECB 2's area) is the reissue.
- **Radar / lightning: the condition is the change, not its detail.** The
  value is categorical (`heavy` / `present`), the peak dBZ, flash count and
  span stay in the message. A tick where only those move is no longer a
  clear + appear in the history (16 on LEPA→ELLX in one morning). The
  evidence is recorded again when the peak moves ≥ 5 dBZ or an end of the span
  ≥ 10 NM.

### Rejected

- **Holding a SIGMET's clear for the reissue window.** The 12:32 "T01 no
  longer active" was true at the time; delaying it would show a SIGMET that
  had expired. The reissue then takes over the row and its trail.
- **Matching reissues on the sequence number.** Sequences are per FIR and
  per phenomenon type, wrap, and use letter prefixes (`T01`); the geometry and
  validity are what make two SIGMETs one phenomenon.

### Real-world validation needed

- A reissue whose area grows along the route (not to the destination) stays
  quiet. Watch whether that hides a SIGMET moving onto the route ahead.
- Split areas: two reissues of one predecessor are two rows on the same trail.
- The 15-min early bound: a FIR that reissues 20–30 min before expiry would
  show a "New SIGMET" plus, later, a quiet clear.

---

## 38. A SIGMET issued but not yet valid alerts, with its start time

**Date:** 2026-10-06 · **Issue:** #683 · **Amends:** §35, §37

AWC's isigmet lists only SIGMETs valid at the query time. LEPA→ELLX,
2026-10-05, dep 07:05Z: LECB 3 (EMBD TS, area over LEPA) was issued 06:32 to
start 07:00, and the live layer first saw it at 07:09, after departure. The
fetch now looks 4 h ahead in 30-min steps (`route_weather.SIGMET_LOOKAHEAD`,
euro_aip `fetch_isigmet(lookahead=)`), in every path: briefing build, ↻
refresh and the live tick.

### Choices

- **A pending SIGMET is alert tier, like any new SIGMET** (§35): the early
  warning is the point. Its row says when it starts, "New SIGMET LECB 3:
  EMBD TS from 07:00Z", or for a reissue (§37) "SIGMET LECB 4 replaces 2
  from 09:00Z: EMBD TS", so the handover shows before the predecessor ends.
  The suffix goes once valid; the change identity (key, value, tier) does
  not change, so there is no second alert and no new trail event.
- **4 h horizon**: ICAO allows issue up to 4 h ahead (12 h for volcanic ash
  and tropical cyclone, not covered). A pending SIGMET starting after arrival
  but inside the SIGMET window (end of departure day, or arrival + 3 h) also
  alerts.
- **A SIGMET that never became valid is never "no longer active".** A failed
  lookahead query drops pending SIGMETs for a tick. A briefing SIGMET missing
  before its start gets no row; a pending SIGMET that alerted keeps its alert
  memory while missing before its start, so its return does not alert twice.
  A pending SIGMET cancelled before its start therefore disappeared silently;
  **amended by §46**: when the fetch's queries would have listed it, it is
  reported "cancelled".
- **Clients**: the SIGMET tables tag a pending row "from HH:MMZ"; a change row
  whose time (the SIGMET's start) is in the future shows no age.
- **"SEV SIGMET along the route", not "in effect"** (web banner, PDF, text
  digest, LLM context): a pending SEV SIGMET keeps its banner, since hiding
  it would drop a warning, and the wording no longer claims it is active.
  The per-SIGMET ACTIVE/INACTIVE tag in the LLM context carries the timing.
- **The cross-section "current conditions" layer leaves pending SIGMETs out**
  (web `buildCurrentConditions`, iOS `VizCurrentConditions.build`): it is a
  "now" picture beside current METARs. This is what it showed before the
  lookahead.

### Real-world validation needed

- Alerts in flight for a SIGMET starting after arrival: superseded by §40
  (highlight after arrival + 30 min).
- How often the lookahead queries fail (log: "AvWx isigmet lookahead failed").


## 39. En route, a station's CB / TCU is a highlight; the radar is the signal

**Date:** 2026-10-06 · **Issue:** follow-up to #682 (interim step; the radar-based rule is #688) · **Amends:** §36

After §37 read the observed part of a METAR, AUTO stations' `///CB` / `///TCU`
were caught, and the en-route alert count did not fall: replaying the
2026-10-03..05 prod flights through the fixed classifier gave 27 alert-tier
rows against 28 before, most of them CB/TCU at en-route stations (LFRM→LFMD:
LFMH, LFHP, LFLS, LFOT `///TCU`, 1 → 4 alerts).

Those reports are real. Against OPERA radar sampled around each airport over
the 10 min before the METAR (2,523 METARs, 2026-10-03 15:05 → 10-05):

| METAR said | n | heavy echo (≥41 dBZ) ≤10 NM | ≥30 dBZ ≤5 NM | lightning ≤10 NM |
|---|---|---|---|---|
| AUTO `///CB` | 45 | 62 % | 78 % | 0 % |
| AUTO `///TCU` | 35 | 46 % | 60 % | 0 % |
| CB/TCU in TEMPO only | 67 | 7 % | 28 % | 0 % |
| no CB/TCU | 2,363 | 1 % | 2 % | 0 % |

So where radar covers the route, it already sees the same cells — and says
more about them: position against the route, strength, motion, trend. A
station flag ("CB somewhere in view") adds little as an alert on top.

### Choices

- **En-route `metar_convective` "worse" is highlight** for CB / TCU.
- **A thunderstorm still alerts en route**: a step up to `TS` / `VCTS`
  (level "TS") keeps alert tier (`airport_tier`). LEGE `VCTS FEW022CB` on
  LEPA→ELLX 2026-10-05 is the kind of report that should still interrupt.
- **Terminals and alternates unchanged**: CB/TCU at the departure (until
  take-off) or destination still alerts — that is the approach and the gust
  front, not the route; alternates stay highlight.
- **Interim.** The en-route alert is meant to come from radar cells (the
  observed-cells feed: distance off track at ETA, trend, motion, lightning),
  with the station report as corroboration. Until then, en-route convective
  alerts come from SIGMETs, station TS/VCTS, and the radar/lightning route rows
  (highlight today).

### Rejected

- **Demote TCU only, keep CB alert**: AUTO `///CB` is mostly moderate showers
  (LFBO 32–39 dBZ, LFMT 25–36 dBZ, no lightning on 2026-10-04); the cell
  view, not the cloud type, separates the ones that matter.
- **Drop the en-route row**: it stays as a highlight; it is the only
  convective signal where radar does not cover the route.

### Real-world validation needed

- Where radar does not cover the route (sea beyond range, coverage gaps,
  cells feed dark when the mini is down), a station CB is now only a
  highlight. The cell-based rule must restore the alert there (fallback).
- Sample is 3 days, mostly south-west France AUTO stations, one regime.


## 40. A SIGMET starting after arrival is a highlight; a plain reissue of a briefed SIGMET is "updated"; tops are never "clear" under a convective echo

**Date:** 2026-10-06 · **Issue:** #689 (folds #687) · **Amends:** §37, §38

Found on a test flight, LPPR→LPPT 2026-10-06 14:29Z: "1 worse since
briefing" was LECM 6 replacing the briefed LECM 4; the Observed tab read
"Cloud tops: clear over the whole corridor" next to a 49 dBZ echo.

### Choices

- **Pending SIGMET after arrival → highlight.** The classifier now gets the
  planned arrival (departure + `flight_duration_hours`, `live_layer.planned_arrival`).
  A row whose SIGMETs all start more than `SIGMET_AFTER_ARRIVAL_MARGIN`
  (30 min) after it is highlight tier, keeps its "from HH:MMZ", and does not
  mark its chain as alerted (a later reissue that does matter still alerts).
  Within the margin it alerts as §38. Without an arrival (no duration) it
  alerts as before.
- **Why 30 min:** a hold, a go-around and a short divert. The issue's own
  case (arrival 09:10Z, SIGMET from 10:00Z) needs it under 50 min. Not
  covered: a late departure (the layer only knows the planned one). The
  issue pointed at "the margin near line 81", which is a 25 NM distance, not
  a time; no time margin existed, so this one is new.
- **Reissue direction.** A reissue of a chain the briefing had is direction
  `updated` (not counted in `worsened_count`, not in `last_refresh_delta`)
  unless it reaches the destination (§37, also alerts), its area now crosses
  the route where the predecessor's only came within the corridor
  (`min_distance_nm` > 0 → 0), or its vertical extent now meets the flight's
  band where the predecessor's did not. Decided once, when the reissue is first
  seen (`LiveSigmetTrace.reissue_worse`), so the row never flips. Tier is
  unchanged by the direction: a briefed chain's reissue stays highlight
  unless it reaches the destination.
- **A chain new since the briefing stays "worse"**: relative to the briefing
  it is new weather, whatever its reissues do.
- **A hazard or qualifier upgrade (EMBD → FRQ, MOD → SEV) is not a reissue**:
  §37's match needs the same hazard and qualifier, so it is a "New SIGMET"
  row, already worse and alert. Likewise a predecessor below the flight's band
  is not on the route list (the fetch filters on the band), so the "tops now
  reach the band" case is rare in practice; it is coded for completeness.
- **One NEW rule.** `LiveChanges.new_sigmets`: the listed SIGMETs whose chain
  did not start in the baseline. iOS badges Area Hazards NEW from it (falling
  back to the old change-row reading for an older server); the agent `live`
  block carries `new_since_briefing` per SIGMET. The web table keeps its
  "changed" row highlight (a reissue is a change); it never had a NEW badge.
- **Cloud tops vs radar.** In `observed/summary.py`, a covered point where
  the satellite retrieval found no cloud top but the radar's widest disc has
  ≥ 35 dBZ (`TOPS_CONTRADICTED_DBZ`) is *unavailable*, not clear. All covered
  points contradicted → "Cloud tops unavailable (…)"; some → "none found at
  N of M points, unavailable at K of M points (…)". "Clear over the whole
  corridor" only when no point is contradicted.

### Rejected

- **Hiding a SIGMET starting after arrival**: the pilot may hold, divert or
  return; it stays visible as a highlight.
- **"updated" for every reissue**: a reissue of a SIGMET that was itself new
  since the briefing is still news against the briefing.

### Real-world validation needed

- Whether 30 min is right, and how often departures slip past it.
- Why CTTH detected nothing at 14:11Z on 2026-10-06 (missing frame vs the
  retrieval's mask) was not investigated: it needs the prod frames.

## 41. En route, convective alerts come from radar storms; the station report backs them

**Date:** 2026-10-06 · **Issue:** #688 · **Supersedes:** §39's interim (station CB/TCU stays a highlight only while radar sees it)

§39 made an en-route station's CB/TCU a highlight and said the alert should come
from the radar cells the home node tracks. This is that rule. Decisions recorded
by the owner on the issue (2026-10-06); every number is provisional and to be
tuned on replays (`scripts/replay_live_history.py`, prod-briefings-review skill) before it
is trusted.

### The rule

- **A storm** is a core35 cell with the core41 cells inside it (the node's
  `within`), or a core41 on its own, followed across frames by lineage id.
  "Storm" is the code's name only: **pilot-facing text says "cell"** (owner,
  2026-10-07, on #695). A ≥ 35 dBZ core without lightning is often a heavy
  shower, and "storm" overstates it; lightning is stated as its own detail
  ("3 flashes", "with lightning"), never implied by the noun. Applies to the
  change rows, the Observed nutshell, the iOS labels and the cells chip.
- **One row per cluster** (calibrated 2026-10-06): storms with their own row
  whose along-track positions are within 25 NM of each other
  (`STORM_CLUSTER_GAP_NM`) share one row ("4 cells (peak 56 dBZ, developing,
  7 flashes) 1–9 NM either side of track at 138–212 NM, abeam ~16:56–17:27Z;
  nearest …"); a lone storm keeps the single-storm wording. The row is keyed
  on the cluster's oldest lineage (`storm:<id>`), the member most likely to
  persist; `LiveChange.storm_ids` lists the members.
- **Alert**: core ≥ 41 dBZ (`RADAR_SIGNIFICANT_DBZ`), ≤ 10 NM off the track ahead
  (`STORM_ALERT_NM`), reached within 60 min (`STORM_NEAR_MINUTES`), **and** at
  least one of: lightning (flashes > 0); developing **within 5 NM**
  (`STORM_DEVELOPING_ALERT_NM`, calibrated: at 10 NM nearly every new cell
  qualified); closing on the track, counted only when the flight gets there
  within 30 min (`STORM_MOTION_HORIZON_MINUTES`, "measured horizon only"). A
  cluster row is an alert when any member meets the rule.
  A storm whose abeam time is already past never alerts (§57, #854).
- **Alert once per phenomenon** (calibrated): a storm that has alerted never
  alerts again during the flight (`storm-alerted:<id>` in the alert memory),
  whatever its row does (tier bounce, new key, regrouping), and new cells in a
  stretch that already alerted (`storm-span:lo:hi`, widened by half the cluster
  gap) do not alert either: the same line or cluster for the pilot. Only a
  stretch that actually pinged is stored, so a line creeping along the route
  in suppressed steps cannot chain the suppression further (#694 review). The row
  stays alert tier while the condition holds; only the ping is once.
- **Highlight**: a heavy storm (or one with lightning) ≤ 20 NM off track ahead
  (`STORM_HIGHLIGHT_NM`) within 60 min that does not meet the alert rule. Heavy
  storms reached later than 60 min share **one** row, "Convective activity
  X–Y NM along route, reached ~HH:MM–HH:MMZ: N heavy cells, peak P dBZ"
  (`storms:later`).
- **Clears** when the storm decays below the thresholds, leaves the band, or is
  passed (abeam point behind the distance flown at planned speed).
- **Role**: within 10 NM along of the destination (or past it) the storm is the
  destination's (the approach); within 10 NM of the departure before take-off,
  the departure's. Otherwise route.
- **Identity** is categorical (`to_value` `heavy` / `lightning` / `present`): dBZ,
  distance and motion are in the message, so a moving storm alerts once.

### Station reports

- An en-route CB/TCU within 10 NM of a tracked storm **that has its own row**
  (`STORM_BACKING_NM`, the "≤ 10 NM" of the radar-vs-METAR table in §39)
  **backs that storm's row** ("…; LFMT reports CB") and has no row of its
  own. A TS/VCTS keeps its own alert (§39) and backs the storm too.
- No storm with a row near it (none within 10 NM, or only one under 41 dBZ
  without lightning, passed, beyond 20 NM, or in the shared "later" row):
  highlight, as §39. Absorbing into a storm without a row would make the
  report vanish (found landing #692).
- **Fallback**: the cells feed dark (disabled, stale > 25 min, unreadable) or
  radar not covering the station (the nearest route point's innermost ring
  under `MIN_COVERAGE_FRACTION`) → the station's CB/TCU **alerts**, and the row
  says why ("(radar cells unavailable)" / "(no radar coverage there)"). With the
  feed dark the 5 NM radar/lightning ring rows come back too.
- Terminals unchanged: departure/destination CB/TCU/TS alert from the METAR.
  SIGMETs unchanged.

### Observation vs projection

Position, side, distance off track, trend, lightning and the velocity's
component toward the track ("closing 6 kt", "moving away 11 kt") are
observations of the newest frame. The **estimate** (closest approach to the
planned 4-D track at current motion) is a projection: computed every tick only
when `motion.status == "available"`, logged to `live_history.jsonl` (`estimate`
rows) for `score-estimates`, and kept out of every row and alert. Withheld
motion (split/merge) gives distance-only wording.

### Rejected / not done

- **Keep the ring rows alongside**: two rows for one cell, and the ring rows are
  what flickered (EDAY→ENZV 2026-10-04).
- **Hysteresis on the alert band**: §35 dropped hysteresis. The replay showed
  storms bouncing between alert and highlight and re-alerting; the per-storm
  and per-stretch alert-once memory fixes the repeat without a band.
- **Projection in the alert rule beyond 30 min**: not until `score-estimates`
  shows route-relative skill there.

### Calibration replay (2026-10-06)

41 real flights of 2026-10-03..06 replayed through the rule
(`review.py replay --observed --cells`, cells from the Mini; 22 flights with
radar and cells on every tick, 10-03 without either). As first merged: 40
pings against prod's 31, LFMD→LIRF 6 storm pings in 30 min, LFBZ→LFMD 41 storm
rows (7 on one tick) and 7 storm pings. After the three changes above (and the
#694 review fix that stores only pinged stretches): **28 pings**, storm pings
LEPA→ELLX 3 (three areas along the route, the third an 81-flash cluster 1 NM
off track), LFBZ→LFMD 1 (the
15-cell, 459-flash line), LFMD→LIRF 1, LPPR→LPPT 0 (the storm moving away is a
highlight); storm row events 110 → 35. Estimates scored at the same time
(`score-estimates`, 457 logged, 94 scorable): no better than persistence
beyond 30 min, and 42 % / 79 % / 89 % of storms gone before the 0–30 / 30–60 /
60+ min target time — the estimate stays in the pop-up.

### Real-world validation needed

- Before the replay above, none of the numbers had been replayed: the cloud session that wrote
  this had no Mini archive. First check: the 2026-10-03..05 flights and
  LEPA→ELLX 2026-10-05 (radar 46–58 dBZ, lightning along the route), alerts per
  flight and flicker before vs after; LPPR→LPPT 2026-10-06 for the estimate.
- The ETA is the planned one (on-time departure, constant speed), like every
  other "ahead" in the live layer.

## 42. A radar echo is not a storm until it looks like weather: the isolation test (#696)

**Date:** 2026-10-07. **Issue:** #696. **Status:** measured and recorded on
every core; **acting on it is off by default** (`WB_CELLS_CLUTTER_SUPPRESS`),
and since #768 it acts only on flags at a recurring site (`suppress`, below).

### Context

The cells pipeline detects and tracks *reflectivity objects* and then uses them
as *storms*. Nothing between the two asked whether the echo was weather, so on
2026-10-07 a wind-farm / anomalous-propagation return over the Somme became
`core41-20261007T0020-0097` and the live layer told a pilot **"Extreme cell
(57 dBZ) 9 NM left of track"** on a night with very light rain there. The echo
is in the source files — our decoding is not inventing it — and CIRRUS is a
*maximum* composite over radars and over a 10-minute window, so one radar's
clutter always wins and the open feed offers no QC'd alternative.

### The decision

Each core carries a `clutter` block: every feature measured, an additive score,
the reasons that fired, and a level (`clear` / `suspect` / `confirmed`). The
rule has four parts, and the first is the whole decision:

1. **Isolation is necessary.** A genuine ≥ 41 dBZ core is physically embedded
   in its own ≥ 20 dBZ precipitation; ground clutter is a bare block in air the
   radar looked at and found empty. No cell is suspect unless the rain-margin
   evidence fires, whatever the other features say.
2. **Missing evidence is never support.** An uncomputable feature scores zero
   and is named under `unknown`. A ring that is mostly `nodata` gives no
   isolation evidence at all — "we cannot see there" is not "there is no rain
   there" — so such a cell can never be suspect.
3. **Physical corroboration vetoes.** Observed lightning in the cell, or a
   satellite cloud top, clears it outright. Lightning that is only *pending*
   (#666) is not an observation of zero flashes.
4. **Nothing is deleted.** The evidence rides on the cell; the droplet decides
   whether to speak about it, and by default it does.

### The numbers, and where they came from

Measured on all **11,967 cores** of the 17 frames 2026-10-06 23:35Z →
2026-10-07 00:55Z (a convective night over France, 683 cores corroborated by
lightning or a cloud top — "weather-labelled"):

| feature | fires at | catches | weather-labelled caught |
|---|---|---:|---:|
| `ring_rain` ≤ 0.15 (ring ≥ 20 dBZ, 2 px) | +3 | 0.6–1.1 % | **0** |
| `ring_rain` ≤ 0.30 | +1 | 1.0–1.5 % | **0** |
| `rain_ratio` ≤ 1.5 (enclosing rain20 / core) | +2 | 0.5–0.8 % | **0** |
| `rain_ratio` ≤ 2.0 | +1 | 1.3–1.5 % | 3 |
| `onset_db` ≥ 25 (peak jump at its own pixels) | +2 | 0.9–1.1 % | 1 |
| `onset_db` ≥ 20 | +1 | 1.2–1.6 % | 3 |
| `robust_drop` ≥ 6 (peak − 3×3-median peak) | +1 | 1.8–3.5 % | **0** |
| `continuity` ≤ 0.80 (Gabella 5×5) | +1 | 1.7–2.0 % | ≤ 1 |

`suspect` at 3, `confirmed` at 5. Thresholds sit clear of the genuine
population rather than snugly around the one known case — the issue is explicit
that picking them to make this case disappear is the thing to avoid.

Result on those frames: **0.74 % of `core35` and 1.44 % of `core41` flagged,
and zero weather-labelled cores lost.** The 128 flagged rows fall at 43
distinct 0.1° locations with the top seven accounting for 77 of them — a
Norwegian fjord (median 66 dBZ), Serra da Estrela (61.5), two Polish sites, a
Dutch echo that reached 74 dBZ, and two Nord-Pas-de-Calais wind-farm areas
including the reference case. Fixed sites, which is the signature of clutter.
All three cell ids the issue names come out `confirmed`, on every frame.

### Rejected, after measuring

- **OPERA's quality index as a veto.** `qi_total` is **0 for ~95 % of all
  European echo pixels** because most nodes publish no index; only Poland
  carries values, and the NIMBUS RATE chain gave 0.86 to the clutter pixel.
  "Quality 0" means unmeasured, not clutter. Read and recorded per core
  (zero / median / missing fractions), **weighted at zero**, so a later
  evaluation can weigh it instead of re-deriving this.
- **Gabella's area-to-perimeter geometry.** The published Cartesian threshold
  of 1.3 points the wrong way on our composite: the clutter core sits at 1.42
  while genuine small cores have a median 1.24 and a 10th percentile of
  1.04–1.14, so it would flag real showers in preference to the clutter.
  Recorded, weighted at zero. Gabella *continuity* keeps a light weight.
- **Stationarity as a test.** `motion.status = unsupported` is not evidence of
  anything: the tiles around the reference point were below the 1 % echo gate,
  so no correlation was attempted. Measured directly, 34 of 228 small genuine
  cores had ≥ 50 % self-overlap 10 minutes earlier. Not used.
- **"No lightning under a strong echo"** is recorded with the other reasons and
  **weighted at zero**: plenty of real convection never sparks, and the #696
  review is explicit that no lightning is not grounds to reject a shower.
- **A per-pixel recurrence (HAC) map and a static OpenStreetMap wind-turbine
  prior**, which the issue thread ranked first. Not built: the per-frame
  isolation evidence already catches this class, the flags already cluster at
  fixed sites without any history, and both would add a rolling state file or
  an external download to a loop that is deliberately stateless per frame.
  Revisit if the replay set shows flags the per-frame features miss.
- **A fuzzy-logic fusion** (Berenguer 2006). With one feature carrying the
  separation and the rest corroborating, weights that can be read off the
  catalogue are worth more than a combination rule that cannot.

### Not decided, deliberately

- **Whether to suppress.** The node records from the day this ships; the
  droplet's gate is off. Flipping it changes what counts as a storm in §41, so
  it waits for a replay over more regimes than one convective night —
  `cells clutter --from … --to …` is that measurement.
- **The robust peak.** "Extreme cell (57 dBZ)" came from a single pixel whose
  3×3-median value is 52.5; on the 00:10Z frame 57.5 becomes 47.5, and one
  core in the span has a peak 38 dB above its median peak. `robust_peak_dbz`
  is recorded beside `peak_dbz` everywhere, and **nothing displays or alerts on
  it**: switching would move every intensity word and the §41
  `RADAR_SIGNIFICANT_DBZ` comparison at once. A separate decision.

### Validated on three full days on the node (2026-10-07)

`scripts/clutter_validate.py` over **825 frames / 489,503 assessed cores** —
every frame the Mac mini held, 2026-10-05 03:05Z → 10-07 23:50Z, three
complete diurnal cycles replayed under `cells-3` on the node itself:

| | core35 | core41 |
|---|---:|---:|
| assessed cores | 290,079 | 199,424 |
| flagged | **1.77 %** | **2.43 %** |
| lightning- or top-corroborated | 18,862 | 19,830 |
| **lost** | **0** | **0** |

**Zero of 38,692 corroborated cores flagged.** The flagged set and the
corroborated set are *disjoint*: of 2,205 distinct flagged sites, **not one
ever showed a single flash**. The flag rate is also stable across regimes —
1.77 / 2.43 % here against 1.83 / 2.55 % on the calibration spans.

Recurrence, which is the positive evidence: 76 sites on all three days carry
3,000 flags, 220 sites on two days carry 2,499, so **55 % of all flagging
happens at places that recur across days**. The top site (53.9 N 21.4 E,
Masuria) is flagged in **621 of 825 frames** — a permanent fixture, never a
flash. Then a Norwegian fjord at 62 dBZ, two more Polish sites, Serra da
Estrela at 64 dBZ, a Dutch echo reaching **71.5 dBZ** (impossible in
precipitation), and a ten-bucket cluster across the Dinaric Alps at
44.4–45.0 N 16.5–17.4 E — one extended terrain-clutter region split by the
0.1° grid, every bucket on all three days.

**The honest limit:** 45 % of flags (4,478) are at sites seen on a single day,
where recurrence cannot corroborate. None carried lightning either, and
`weather_lost` bounds the harm at zero, but an uncorroborated core is where
this rule is blind — a genuine isolated shower with no flash and no cloud top
would look the same. That is the gap a longer corpus closes, not a cleverer
threshold.

### The rain tier follows its cores (#702, 2026-10-09)

`rain20` carries no evidence of its own (isolation is vacuous at the rain
threshold), so suppression used to leave a phantom's bare rain skirt on the
ribbon at 20 dBZ, exactly where the storm row was removed. The node now marks
a rain region as the echo's own (`display.suspect_regions`, carried as
`suspect_outlines`) when **all three** hold: it contains at least one core,
**every** core in it is suspect, and it is no bigger than
`rain_ratio_thin` (2.0) × those cores' own pixels. The droplet skips marked
rings when suppression is on.

- **The area test reuses `rain_ratio_thin`**, not a new number: it is the same
  quantity (enclosing rain / core) the per-core score already reads as "barely
  any rain around the core". The reference clutter core reads 1.0. A rain area
  bigger than that is weather in its own right and keeps its band, at the
  intensity of what is left (the per-cell gate already does that part).
- **One genuine core keeps the ring.** Safety-first: hiding a rain area that
  holds real convection is worse than drawing a phantom's skirt.
- **Rejected:** a fixed area floor (`RAIN_MIN_AREA_KM2`) — it would hide a
  genuine small shower whose one core happens to look isolated at its edge,
  and keep a large clutter skirt; carrying the suspect pixel footprint — a
  bigger payload for the same answer; listing small rain areas as cells —
  hundreds of markers per frame for one case.

### Validated on a second, independent span (2026-10-07)

`scripts/clutter_validate.py` over **144 frames / 72,940 assessed cores** on
four dates — the calibration night (10-06 23:35Z → 10-07 00:55Z) pooled with a
full convective *daytime* span the thresholds never saw (10-03 08:15Z →
10-04 11:20Z):

| | core35 | core41 |
|---|---:|---:|
| flagged | **1.83 %** | **2.55 %** |
| lightning- or top-corroborated cores | 1,897 | 2,294 |
| **lost** | **0** | **0** |

**21 sites flagged on two or more days, carrying 495 of 1,551 flags, and not
one of them ever showed a flash.** Four days at a Norwegian fjord (median
63 dBZ, hours 00 and 08–16) and two Polish sites; the reference Somme site on
two days at hours **00 and 23 only** — the nocturnal signature the issue
described — while the terrain sites fire day and night. Three adjacent buckets
at 65.4 N 20.6–20.9 E are one extended Swedish source split by the 0.1° grid.

This is the recurrence evidence the HAC map would have produced, derived from
the flags themselves across spans sharing nothing but geography, and it is why
the map stays unbuilt.

### A flag is evidence; hiding it needs recurrence (#768, 2026-10-11)

The per-frame gate above cannot fail by construction — lightning is a veto, so
a flagged frame never carries it. Reading the four-day live shadow run
(2026-10-08 → 10-11, 1,015 frames, ~750k cores, 1.07 % / 1.94 % flagged) **per
lineage** showed the leak it hides:

| flagged lineages | count | flagged frames |
|---|---:|---:|
| at sites flagged on ≥ 2 days, never lightning | 3,562 | 6,870 (68 %) |
| at single-day sites, never lightning (p50 life 1 frame) | 2,819 | 3,203 |
| **carried lightning on another frame** | **42** | 58 |

35 of the 42 were flagged on their first frames, a median **10 min before
their first lightning**, peaks 62–81 dBZ (many in the Peloponnese); 7 were
flagged on a frame *after* lightning. A newborn isolated storm **is** bare air
around a core on its first frame — that is what isolated convection looks
like — so no per-frame threshold separates it: the `ring_rain ≤ 0.30` gate
floated on 10-09 freed 37/60 then and only 11/42 here. Rejected.

**Decision:** the node keeps a site memory (`cells/clutter_sites.py`) and sets
`suppress` on a flagged cell only when its 0.1° site was flagged on **≥ 2
distinct earlier UTC days within 14 days**; the droplet's single gate reads
`suppress`, not the level. Measured causally on the same run (a site counts
only from days before the frame):

| rule | flags hidden (after day 0) | storm frames hidden |
|---|---:|---:|
| flag alone (the #696 gate) | 100 % | 58 (42 storms) |
| site flagged on ≥ 1 earlier day | 68 % | 11 (6 storms) |
| **site flagged on ≥ 2 earlier days** | **41 %** | **1 (1 storm)** |

- **Why 2, not 1:** diurnal orographic convection also returns to the same
  ground on consecutive afternoons — the six storms ≥ 1 day hid were exactly
  that. Two earlier days had only two eligible days of history in this span,
  so 41 % / 1 is indicative; re-read it from a longer corpus.
- **Why earlier days only:** the frame's own day would let a storm's first
  frames convict its later ones. Causal also means a replay reproduces it.
- **Cost of the choice:** clutter at a site seen for the first time — 45 % of
  flags, single-day sites — is shown as a storm until it recurs. The asymmetry
  is deliberate: a phantom cell for two days is a nuisance; a hidden newborn
  storm is the failure this layer exists to prevent.
- **Window 14 days, exact 0.1° bucket** — the bucket `clutter_eval.sites`
  validated; adjacent-bucket tolerance would catch a wandering centroid but
  widens the area a real storm can be hidden in. Both are policy numbers.
- The `rain20` skirt (#702) follows the same decision: a ring is marked only
  when every core in it is *suppressed*, not merely flagged.

### Real-world validation needed

- Three days in one autumn week is still one season. A **winter stratiform
  day** and a **summer afternoon** remain unseen; `weather_lost` must stay zero
  and the flag rate should not jump. From the first `cells-3` deploy the node's
  90 days of catalogues become the corpus and the check costs no replay.
- `onset_db` is the weakest threshold. Because the earlier field is floored at
  `onset_floor_dbz`, a cell genuinely born over empty ground reads as a large
  onset: p99 is ~20 dB on the quiet night but **43 dB** on the convective day.
  It only ever acts behind the isolation gate, but its 20/25 dB steps are tuned
  to the night and should be re-read from a wider corpus.
- The lightning veto has **still** never had to fire on real data — across
  489,503 cores not one flagged core carried lightning, so what is measured is
  that the two sets are disjoint, not that the veto works. The veto itself has
  unit tests only, as does the cloud-top veto (CTTH is opt-in and the node does
  not collect it).
- A suppressed core still leaves its own bare `rain20` outline, so the ribbon
  can keep a floor-intensity rain band where the storm row went away. Judge it
  on a real replay before adding machinery for it.

## 43. Parcel thermodynamics run on a MetPy port, held to an agreed parity with MetPy (#704)

**Date:** 2026-10-08. **Issue:** #704 (item 2). **Status:** live by default;
`WB_SOUNDING_KERNEL=metpy` restores pure MetPy without a deploy.

### Context

The parcel values every convective and ceiling decision reads (LCL, parcel
path, LFC, EL, surface / MU / ML CAPE and CIN, lifted index, Showalter) came
from MetPy at ~19 ms per profile, and almost none of it was arithmetic: pint,
MetPy's argument decorators and an LSODA ODE solve per ascent on 20-28-level
profiles. At ~320 profiles a briefing, up to 7,680 per time scan and ~56K per
standalone cycle, this was the largest CPU consumer in the system.

### The decision

`analysis/sounding/parcel.py` is a **port** of MetPy 1.7's parcel chain, not a
new method: same LFC/EL selection (`which='top'` for the reported LFC and EL,
`'bottom'` LFC inside CAPE, as MetPy's defaults), LCL inserted for the MU and
ML parcels, zero crossings appended before the trapezoid, virtual-temperature
correction, MU over the lowest 300 hPa by max θe, ML over the lowest 100 hPa,
the same `isclose` tolerances. Two pieces are MetPy's own code: the LCL
(`lcl._nounit`, Romps 2017) and the moist-adiabat integrand. Only the
integrator changes: fixed-step RK4 in ln p (≤ 0.05 per step) instead of
LSODA, the move `wet_bulb.py` already made.

So this changes **how** MU/ML/SB CAPE are computed, not **which** quantities
the convective tier reads — §4's realizable-CAPE and regime choices and §18's grade stand untouched.

**Agreed parity (owner, 2026-10-08):** against MetPy on the same profile,
CAPE/CIN within max(1 %, 5 J/kg); LCL/LFC/EL within 2 hPa; lifted index and
Showalter within 0.2 °C; parcel path within 0.1 °C at every level; presence
agrees (a value MetPy leaves missing is missing here and vice versa). Plus a
pack replay with unchanged advisory grades.

**Measured:** 5,886 real soundings from every local pack (Europe and US,
February to October, ECMWF/ICON/GFS/…): zero tolerance failures, presence
identical. Worst cases: CAPE 0.025 J/kg on 6,054 J/kg, LFC 0.018 hPa, EL
0.012 hPa, LI/Showalter 4e-5 °C, parcel path 1e-4 K. The tolerances are
therefore ~200x wider than the observed error; a breach means the logic
diverged, not the integrator. Speed: 19.0 → 1.2 ms per profile (~15x).

### Safety rails

- **Per-value fallback:** if the kernel raises for one value, that value is
  computed by MetPy, so a kernel gap can never turn a MetPy number into
  `None`.
- **Switch:** `WB_SOUNDING_KERNEL=metpy` is byte-for-byte the pre-#704 path.
- **Pinned:** `tests/test_parcel_kernel.py` checks the tolerances on 160
  seeded random soundings plus named edge cases (no LFC, EL above the top,
  saturated surface, superadiabatic surface, elevated instability, high
  terrain without an 850 hPa parcel, a profile stopping below 500 hPa).

### Rejected

- **numba `@njit`:** closest to the issue's 100x estimate, but adds
  numba/llvmlite to the image and a JIT warm-up per worker process; the
  numpy/float port already removes the dominant cost.
- **Dropping the duplicate LFC/EL calls:** the reported LFC (`'top'`) and the
  CAPE integration's LFC (`'bottom'`) are different quantities, not a
  duplicate; only the EL repeats, and with the kernel it costs microseconds.

### Revisit when

- MetPy is upgraded: rerun `tests/test_parcel_kernel.py`; if MetPy changed an
  algorithm (it is the reference), port the change.

## 44. The briefer runs on Sonnet 5.5, and briefer_v4 tightens how it reads the evidence (#717)

**Date:** 2026-10-09. **Issue:** #717. **Status:** `default.json` → `claude-sonnet-5-5`
(adaptive thinking, `effort: low`) on `briefer_v4.md`; `sonnet46.json` is the previous
production briefer, kept for rollback and A/B. The deterministic advisories are unchanged —
this is the LLM's colour synthesis and prose only.

### Context

Sonnet 4.6 (T=0, `briefer_v3`) took ~32 s and ~$0.05 per digest and, against the SME-labelled
corpus, never said GREEN and gave RED nearly four times as often as the labels. Sonnet 5.5 is
cheaper per token but uses a new tokenizer (~30% more tokens), turns thinking on by default,
and rejects `temperature` and a forced tool call — so the switch is a config/plumbing change
plus a prompt review, not a model-string swap.

### The decision

- **Model:** Sonnet 5.5, adaptive thinking at `effort: low`, native JSON-schema structured
  output, `max_tokens` 16000. Thinking off (`between_tools`) was tested and rejected: lower
  label agreement, rating moves in both directions, more verdict language, invented terrain.
- **`briefer_v4` = v3 plus five rules**, each traced to an observed 5.5 failure:
  1. *Convective fallback (no Character advisory)* — colour rule unchanged from §16 (convection
     alone → AMBER, trigger uncertain), but the text must name every waypoint where a model
     scheme fires, the destination above all, and must never call the convection "not
     corroborated" while one does. (5.5 wrote "GFS 0–2% at most waypoints" over a 57% /
     38,962 ft GFS signal at the destination.)
  2. *One model is not the ensemble, in either direction* — a RED from one outlier model while
     the aggregate is not RED is a caveat; an aggregate RED with one optimistic outlier stays
     the majority view. Lead time and poor agreement never lower a colour on their own.
  3. *Read PILOT CAPABILITY first* — with VFR + IFR, a RED that only concerns VFR flight does
     not make the flight RED; grade on whether IFR works. IFR capability does not help at an
     airport with no published instrument approach.
  4. *Same-day observations worse than the models* can raise the colour on their own; a VFR
     TAF at ETA does not clear it while a TEMPO/BECMG/PROB group sits at or below cruise or VFR
     minima; for a VFR-only pilot an observed MVFR end with bases at or below cruise is at
     least AMBER.
  5. *Voice* — `assessment_reason` names the weather driver, never the grading machinery; no
     first person.
- **Context:** airport-wind components reach the LLM in words ("headwind 18 kt, crosswind
  6 kt from the right") instead of `↓18 ←6` — 5.5 read the `↓` figure as crosswind in 4 of 15
  briefings. The arrows stay in the UI.

### Validation

Three tests, all with exact production contexts unless noted (details and tables in #717):

| setup | SME corpus, 66 calls (exact / rebuilt) | recent prod, 87 packs: same rating as 4.6 | $/digest | time |
|---|---|---|---|---|
| 4.6 + v3 (prod) | 53% (36% / 78%) | — | $0.049 | 32 s |
| 5.5 + v3 | 59% (54% / 67%) | 72/87 (6 stricter, 9 looser) | $0.036 | 9 s |
| 5.5 + v4 first draft | 53% (38% / 74%) | 72/87 (2 stricter, 13 looser) | $0.036 | 9 s |
| **5.5 + v4 final** | **62% (54% / 74%)** | **74/87 (2 stricter, 11 looser); 👍 32/34** | **$0.036** | **9 s** |

- Text review (13 exact-context briefings): 5.5 preferred 10–1, about half the ungrounded
  claims, ~40% shorter (padding, not content).
- The 15 v3 disagreements on recent prod were judged case by case: 5.5 better supported 8,
  4.6 better 3, both 4; the three 4.6 wins are what rules 2–4 fix.
- The first v4 draft regressed the corpus (38% on exact contexts): it made a firing scheme at
  any waypoint "corroborate" the convection and so dropped the §16 AMBER fallback, turning the
  EDDS–EDKL 2026-06-21 isolated-storm day (debrief: "isolated and easily to circumnavigate")
  RED. Rule 1 was narrowed to the text only.

### Known residual

- An aggregate-RED destination (LIFR at D-6, GFS + UKMO against ECMWF) still came out AMBER
  "low confidence at D-6" despite rule 2. Left as is: a six-day AMBER that names the
  destination as the problem is defensible and the flight is re-briefed nearer the day.
- The briefer remains more cautious than the SME labels on isolated-convection days (no
  GREEN on the corpus); this is prompt calibration, independent of the model.

### Rejected options

- **Thinking off** (`between_tools`): see above.
- **Changing the airport-wind display format:** the arrows are compact and fine for pilots;
  only the LLM misread them, so the decoding sits in the prompt builder.

### Files

`configs/weather_digest/{default,sonnet46}.json`, `configs/weather_digest/prompts/briefer_v4.md`,
`digest/llm_config.py` (`temperature` optional, `thinking`, `effort`, `max_tokens`,
`structured_output`, `with_structured`), `digest/prompt_builder.py` +
`analysis/advisories/airport_wind.py` (`spell_out_runway_wind`), eval tooling
`scripts/{run_digest_eval,replay_prod_digests,export_digest_replay}.py`.

---

## 45. An airport re-alerts only when worse than it already alerted (#722)

**Date:** 2026-10-09 · **Issue:** #722 · **Supersedes:** the airport part of §34/§35's
"alert once per value, forget on return"; closes §36's "watch before push" item.

### Context

The 2026-10-08/09 live review (38 flights, 73 alert pings, every alert true on its raw
report) found ~20 pings (27 %) re-announcing something already alerted, each from one
airport hovering around a threshold: EDLN's METAR VFR→MVFR→IFR→MVFR→IFR→MVFR (5 pings),
EGTK's wind green/amber/red (5 per flight), EDDC's TCU→CB→TCU (10 pings). Harmless as
panel rows; as a push (#638) it is five buzzes for one ceiling hovering around 1,000 ft.
Two mechanisms caused it: any new value re-alerted, in either direction (IFR→MVFR is a
new value, so an improving destination pinged), and a single report back at the
baseline wiped the memory, so the next relapse alerted as new.

### The decision

- **Airport rows** (METAR category, TAF-at-ETA category, convective, wind, significant
  weather) **ping only when worse than the worst already alerted for that key on this
  flight.** Severity: `_CATEGORY_RANK` for METAR/TAF category, `_WIND_RANK` for wind,
  the convective label's level (TCU < CB < TS/VCTS) for convective.
- **Significant weather has no order:** it pings once per phenomenon (FZRA, GR, +SHRA…)
  per flight; the memory holds the union alerted.
- **The mark survives the return to baseline** for the rest of the flight (no re-arm).
  It is reset only where the whole alert memory is: a new pack (the layer starts over).
- **Only the ping changes.** Every row still shows, with its current value and tier; a
  relapse or a step down from the worst is an alert-tier row with `new_alert` false.
- **Unchanged:** storms (§41, once per phenomenon / stretch), SIGMETs (#682/#683/#689,
  chain memory and the forget sweep), radar/lightning rings, the tiers, and §35's no
  hysteresis for *showing* a change.
- **Compatibility:** the memory stays `dict[str, str]`. A memory written before holds
  the last alerted value per key, which is a valid "worst" to start from, so a flight in
  the air at deploy does not re-ping (pinned by a test).

### Simulated effect (from the issue, not re-run here)

73 → 58 pings on the 10-08/09 window, only repeats dropped: EDLN 5→2 (MVFR, IFR), EGTK
5→3 per flight, EDDC→EDDS 10→7, EGTE/EGGP 2→1.

### Rejected

- **Re-arm after N min at baseline (e.g. 60).** Would re-ping EDDC's TCU 90 min after the
  last one. Flights are a few hours, the pilot already has the worst value and the row
  stays visible. Revisit with the replay if v1 feels too quiet.
- **Hysteresis on showing the row.** §35 stands: the pilot sees each flip; only the
  buzz is rationed.

### Revisit when

- A long flight (or a long ground hold) sees a destination clear for hours and then
  deteriorate to a value it already alerted: that relapse does not ping. If that case
  shows up in reviews, add the re-arm above.

### Files

`tasks/live_significance.py` (`_airport_alert`, `_AIRPORT_ALERT_RANKS`, the forget sweep
skips airport keys), `models/live.py` (`LiveLayer.alerted`), tests in
`tests/test_live_airport_rules.py` ("Worst-alerted memory") and
`tests/test_live_significance.py`.

---

## 46. A failed SIGMET fetch is not "none listed"; a pending SIGMET missing from a fetch that would have listed it is "cancelled"

**Date:** 2026-10-09 · **Issue:** #686 · **Amends:** §38

euro_aip's `fetch_isigmet` returned `[]` for a failed base query, and the live
layer read it as "no SIGMETs": every briefing SIGMET "no longer active", then a
re-alert on the next good tick. And §38 kept a missing pending SIGMET's memory
(it may be beyond a failed lookahead step), so one cancelled before its start
vanished without a word to a pilot it had alerted. Prod, 2026-10-01..06: one
lookahead timeout, no base failure. Rare, but a silent cancellation is the
kind of miss a push notification makes costly.

### Choices

- **A failed fetch is no fetch.** euro_aip 0.21 `fetch_isigmet_result` reports
  `base_ok` and the time of every successful query (`queried_at`).
  `RouteSigmets.fetch_ok` False → the refresh keeps the stored SIGMETs, the
  live tick's shared source raises `SigmetSourceUnavailable`, and the
  classifier skips the SIGMET dimension (memory kept), as for a raised failure.
- **Cancelled = last seen pending + missing + covered.** Covered: a successful
  query falls inside the SIGMET's validity by ≥ 30 min on each side
  (euro_aip `ISIGMET_COVER_MARGIN`). AWC's handling of `date` (rounding,
  caching) is unverified, and a false "cancelled" is worse than a late one: it
  is good news that is wrong. With the 4 h lookahead the margin costs nothing
  for a SIGMET starting within 3.5 h; one valid < 1 h is never covered.
- **Row**: "SIGMET LFMM T01: EMBD TS from 10:50Z cancelled", kind
  `sigmet_cancelled`, direction better, **highlight** (good news never alerts,
  §35). Keyed on the SIGMET alone, so a lone SIGMET's later "no longer
  active" would be the same change. Its alert memory is dropped.
- **Broader than "was alerted"**: the briefing's pending SIGMETs and those that
  had only a highlight row (after arrival, §40) get the row too; the pilot saw
  them either way.
- **Sticky**: `LiveSigmetTrace.cancelled_at` is set once, so a later tick whose
  lookahead fails short does not take the row back. It lasts while the trace
  is kept (validity end + 60 min). Listed again → flag cleared, and it alerts
  afresh (memory went with the cancellation): the louder reading.
- **Replaced, not cancelled**: a listed reissue of it or of its chain (§37)
  suppresses the row.
- **Missing beyond a failed step, or from a source without query times** (older
  packs, test sources): §38 as before, memory kept, no row.

### Not changed

- **The briefing build** still stores a failed fetch's empty list as the
  baseline (now with `fetch_ok: false`): a briefing then shows no SIGMETs, and
  the live layer alerts them as new. Treating it as "no baseline" would seed
  the baseline from the first live tick and alert nothing. Since #734 the
  baseline is unchanged but every surface (web, iOS, digest prompt, text
  digest, report, agent `live` block) says "SIGMETs unavailable at briefing
  time" instead of showing none (live-observation-layer.md, Pending SIGMETs).
- A SIGMET first seen live, already valid, that disappears early still has no
  row (rows are "since the briefing").

### Real-world validation needed

- How often "Live SIGMET … cancelled before it was seen valid" (info log)
  fires, and whether AWC still lists such a SIGMET later (a feed glitch, which
  would re-alert).


## 47. A pushed alert that clears is pushed as cleared, and re-arms its key for the push path

**Date:** 2026-10-10 · **Issue:** #754 · **Amends:** §45 (push path only)

Live alerts now reach the phone (`notify/live_alerts.py`). The owner wants a
push when an alert we pushed has cleared ("these are important to know"). §45
keeps each airport's worst alerted level for the whole flight and never
re-arms: after "LFAT no longer IFR", a return to IFR would stay quiet and
leave the pilot believing it is clear.

### Choices

- **Cleared** = a key we pushed is no longer an alert-tier row on a tick that
  evaluated its source: `LiveChanges.evaluated` (in memory only) lists the
  airport keys actually read (a relevant airport with a usable report; its TAF
  key only with a reading at ETA on both sides) and `"sigmet:"` when the SIGMET
  fetch counted. A departure after take-off, a passed airport, a failed fetch
  or a SPECI-less gap is "not read", never "clear".
- **Sustain: 2 consecutive evaluated ticks** (~20 min) before the clear is
  pushed (`CLEAR_SUSTAIN_TICKS`). Unevaluated ticks neither count nor reset;
  a return to alert tier resets. Stops VFR↔MVFR flicker ping-ponging.
- **A pushed clear re-arms the key, for the push path only.** The next
  alert-tier row for it pushes even though `new_alert` is False (§45). The
  classifier, `alerted`, `new_alert` and every screen are unchanged; the
  re-arm lives in `LiveLayer.push_state.rearmed`, reset with the layer.
- **SIGMETs follow their chain.** A reissue or a late partner FIR changes the
  row key (`a+b`); any `sigmet_issued` row (any tier, incl. an `updated`
  reissue of a briefed chain) sharing a member SIGMET keeps it active. A
  pending SIGMET missing from a fetch (§38) is not cleared. A cancelled or
  "no longer active" row supplies the clear text.
- **Storms push new alerts, never a clear**: "the storm passed" has no clean
  definition yet, and a storm's alert memory is per lineage/stretch (§41).
- **Text is the deterministic row message**, never the model highlight. An
  airport back to its briefed state has no row, so: "ZZDS METAR no longer IFR".

### Rejected

- **Clearing §45's memory on a pushed clear**: would re-alert on screen too,
  changing the in-app behaviour the owner calibrated in #722.
- **One tick**: a category bouncing across a boundary from one METAR to the
  next would push alert, clear, alert. 2 ticks is the owner's number (#754),
  not measured; shadow mode measures it.

### Real-world validation needed

Shadow mode (`WB_LIVE_PUSH_SEND` unset) logs every decision
(`LIVE_PUSH_WOULD_SEND … cleared=[…] rearmed=[…]`) and advances the memory as
if sent; `push_state` also counts `alerts_pushed` / `clears_pushed` /
`rearms_fired`. Review 2–3 flight days: how often a pushed alert clears, how
often the re-arm fires, and whether 2 ticks is enough.

## 48. Metric visibility of 8000 m or more is VFR; SM reports keep the FAA 5 SM

**Date:** 2026-10-10 · **Issue:** #757 · **Owner decision** (the issue asked for
"§47"; §47 was taken by #754 the same day)

### Context

The 2026-10-10 prod review found "EGJB TAF at ETA: VFR → MVFR" alerted on 8
flights from `9999 SCT020 PROB30 TEMPO … 8000 SHRA`. Reading the TEMPO at ETA
(§32) is right; the MVFR came only from the unit: 8000 m = 4.97 SM, inside the
FAA MVFR band (3–5 SM). The FAA edge, 5 SM, is 8047 m, so the conversion alone
made the most common European "good but not 10 km" figure marginal.

### The decision

- **Observed (euro_aip `WeatherAnalyzer.flight_category`):** a report written in
  metres with visibility ≥ 8000 m (`METRIC_VFR_VISIBILITY_M`) is VFR. A report
  written in SM keeps the FAA edge: `5SM` is MVFR, `6SM` VFR. The parser records
  the unit (`WeatherReport.visibility_unit`); it cannot be inferred from
  `visibility_meters` being present, because the parser fills both distances for
  every report (`5SM` → 8046 m, which would have read VFR).
- **Model side (`classify_flight_category`):** visibility is classified in
  metres, unrounded: VFR ≥ 8000 m, IFR < 3 SM (4828 m), LIFR < 1 SM (1609 m).
  Model visibility is always metric, so a model 8 km and an observed 8000 m land
  in the same category and the `METAR vs model` comparison does not start
  disagreeing at the edge. The argument is keyword-only (`visibility_m=`) so a
  statute-mile call fails instead of reading 5 as 5 m.
- **Forecast map visibility layer** (`map-metrics-catalog.json`): the VFR colour
  starts at 8000 m (stop `4.97098` SM), legend "≥ 8 km".
- **LIFR/IFR edges are unchanged** (1 and 3 SM). Only the VFR/MVFR edge moves.

### Side effects worth knowing

- The model side used to classify a value rounded to 0.1 SM (airport
  conditions, METAR-vs-model, scoring) while consensus/map/alternates used the
  unrounded one. All now read unrounded metres, so a model 4800 m (2.98 SM,
  rounded to 3.0) moves from MVFR to IFR, and 1580 m from IFR to LIFR, matching
  what the same METAR reads. These bands are ±80 m wide.
- METAR categories stored before the change (verification rows, a briefing's
  baseline) keep the old MVFR for 8000–8046 m. A live tick after deploy against
  such a baseline can show a one-off "MVFR → VFR" improvement row (not an
  alert). Scoring history has a small discontinuity at the edge.
- The Flight Category **advisory** is not changed: it compares the 0.1 SM
  rounded visibility against its own `amber_vis_sm` (default 5), so 8000 m
  (rounds to 5.0) was already green; the edge there is ~7967 m.

### Rejected

- **Nudging the SM threshold** (e.g. `< 4.97`): would also make US `5SM`
  reports VFR, breaking FAA semantics for the US regime.
- **"Has `visibility_meters` ⇒ metric"** (as the issue first suggested): every
  parsed report has it, see above.

## 49. A terminal with no METAR/TAF reads a nearby station's, gated on distance and elevation (#767)

**Date:** 2026-10-12 · **Code:** `analysis/obs_proxy.py`, `RouteObservations.terminal`

### Context

EGTF (Fairoaks) and EGLK (Blackbushe) publish no METAR or TAF; pilots there read
EGLL and EGLF. The app showed the terminal blank ("METAR unavailable", no terminal
alerts, NWP-only alternate-required) although the station was already in the
corridor fetch as a route airport.

### Decision (agreed on the issue)

- METAR proxy ≤ **10 NM**, TAF proxy ≤ **15 NM**, automatic pick only when
  |Δ elevation| ≤ **100 ft** (unknown elevation fails). Ceilings are AGL above
  the reporting station, so a station at another height misreads the field's
  cloud base: EGTF→EGLF (Δ 158 ft) is never automatic.
- METAR and TAF chosen **independently**; a METAR proxy whose latest METAR is
  older than **90 min** is skipped (EGLF overnight); a TAF proxy needs a TAF
  valid at ETA.
- **Curated overrides** (`configs/obs_proxy.json`, seed `EGLK → EGLF`) skip the
  distance/elevation gates and **replace** the automatic pick for that field and
  kind: EGVO (6.5 NM, Δ 80 ft) passes both gates for EGLK but reports
  irregularly, so with EGLF closed EGLK reads "unavailable", not Odiham. A
  per-kind entry (`{"metar": [...]}`) leaves the other kind automatic.
- A field that publishes a TAF, even one not valid at ETA, gets **no TAF
  proxy**: "no TAF for ETA" stays the honest answer there.
- **Full terminal alerting** on the proxy, wind included (the station's wind on
  the **field's** runways), labelled "EGTF (via EGLL)", keyed on the field
  (`metar:EGTF`). The station is not reported again as a route airport.
- **Stable for the flight**: the live tick keeps the previous pick while it
  still qualifies. A switch (stale station) is **not a change**: the classifier
  compares the station read now with the same station in the baseline, so both
  sides move together; with no baseline row for it, the METAR keys are unknown.
- **No ceiling correction** by the elevation difference (the issue's open
  point). Within the 100 ft gate the shift is at most one 100 ft step, the
  category edges (500/1000/3000 ft) are rarely that close, and a corrected
  figure would be one no report states. The raw report is never touched.
- Never relabelled: the station's report stays on its own row under its own
  ICAO (raw text, history, verification, highlight grounding).

### Rejected

- **Copying the station's report onto the field's row**: every consumer would
  have been right by accident, and wrong where the ICAO matters (raw text,
  verification, the highlight's grounding check).
- **The 200 NM nearest-watchlist rule** (`api/maps.py::_resolve_airports`): far
  too loose to stand in for a field's own report.
- **Automatic fallback after a curated list**: would bring EGVO back for EGLK
  every night.

## 50. On flight day a TAF is read at the ETA the pilot's take-off gives, not the plan's

**Date:** 2026-10-12 · **Issue:** #760 (PR 2 of 3) · **Agent decision, unattended;
owner to confirm**

### Context

Until #760 every live TAF-at-ETA (§32) was read at `planned departure +
fraction × planned duration`. A pilot who took off 40 min late was told what the
destination TAF said for 40 min before they would get there.

### The decision

- Once the owner records a take-off (`POST /flights/{id}/live/progress`), the
  live layer's ↻ path and tick read every corridor airport's TAF at the ETA
  measured from that take-off (`run_route_weather(target_time=effective
  departure)`). Without an entry nothing changes: the plan, as before.
- The **baseline is not re-read**: the briefing's TAF-at-ETA stays at the
  planned ETA. So a shift can by itself raise a `taf_category` row ("LEMI TAF
  at ETA: VFR → MVFR") when the TAF changes between the planned and the actual
  ETA. That row is true for the flight as flown, so it is kept; it is a
  highlight/alert by the usual §32/§45 rules, nothing new.
- Only the ETA moves. The obs-vs-model comparison (forecast hours from the
  pack), the SIGMET time window and the planned duration stay on the plan; a
  recorded landing ends the window rather than rescaling ETAs.
- No "late means still on the ground" rule: without an entry the flight is
  taken as departed at the planned time (#759's rule waits for an automatic
  source, #761), because a missing button press is not evidence.

## 51. Pipeline-review 2026-08 fixes: datums, absence is not quiet, severe icing anywhere at cruise

**Date:** 2026-10-18 · **Issues:** #807 (with #805/#806) · **Agent decisions,
unattended; owner to confirm.** Source audit: `meteorology-pipeline-review-2026-08.md`.
Rule applied throughout: where a finding is a clear bug, fix it in the direction that
does not reduce warnings; where it is a calibration choice, record it here instead of
re-tuning numbers.

### 51a. ECMWF `hcct` is normalized to MSL at decode

`hcct` (convective cloud top) arrives AGL but is graded against FL thresholds
(FL380/280/200/120). It is now `hcct + model orography`, the §21 `deg0l` rule, dropped
when orography is unknown (not passed through). §21's "ceilings are AGL by convention"
argument does not extend to a tower top on FL tiers; `ceil`/`cbh` stay AGL. For `hcct`
only the literal 9999 is dropped: ECMWF no-cloud is bitmap NaN (#672/#675) and real tops
≥ 9999 m (≳ FL330) exist. Effect: ECMWF convective tier rises over terrain by about the
orography height (1,500 m ≈ +FL49), worst in the Alps. Stored ECMWF `nwp_conv_top_ft`
snapshots change datum from the deploy date.

### 51b. Missing data is not an assessed quiet

- **Convective:** no CAPE from any source → no assessment (`None`), not `NONE`. A computed
  0 is still `NONE`. Unassessed points ribbon UNAVAILABLE, leave the extent domain, and
  `grade_convective_model` gets the shared `below_coverage` guard (demotes only a
  would-be GREEN). §26 fallback points (thermo graded because the NWP track is absent)
  still count as assessed, so "capped" (§26) and "blank" (#807) don't overlap.
- **Terrain:** an elevation void is `None` + `terrain_elevation_incomplete` diagnostic,
  never 0 ft. Terrain guards treat unknown as blocking: the §8a descent escape is
  infeasible, icing-escape-by-descent is unavailable, the altitude table withholds
  `best_below_cruise`.
- **NWP cover for icing:** `nwp_cloud_cover_at_altitude` uses the diagnosed layer's own
  `cover_pct`, then bulk, else `None` (was `bulk or 0.0`). Ogimet-NWP/IENG treat unknown
  cover inside a model cloud layer as the layer mean or an unscaled index, never as clear.
- **E-Shear:** the model set is the union across route points, not point 0's.
- **Horizon:** the skip compares against `departure + ceil(duration)`, not arrival midnight.

### 51c. FIKI: SEVERE or SLD at cruise is RED anywhere on the route

Was corridor-only (50 nm of departure/arrival). Any assessed point with a SEVERE/SLD zone
within `cruise_icing_buffer_ft` of cruise is now RED. No §27 minimum extent: severe icing
is outside FIKI certification however short the stretch. Transit-thickness stays
corridor-scoped (it measures the column climbed/descended through). `severe_is_red` is
no longer user-tunable (it is not a personal-minimum axis); stored values are ignored.

### 51d. Icing calibration items recorded, not re-tuned

- **Stratiform ceiling (2026-06 §3.1):** Ogimet's raw/2 normalisation caps pure
  stratiform icing at index 50 (MODERATE; SEVERE = 80). Deliberate for now. Stratiform
  SEVERE comes only from SFIP, IENG, or the opt-in `icing_severity_enhance`, which is now
  wired (it was threaded and never read): upgrade-only, Ogimet-DD/NWP zones, needs ≥ 3
  levels > 95 % RH with known NWP cover ≥ 50 % (SEVERE also mean T ≤ −5 °C).
- **DD "in cloud" gate (3.0 °C) vs Ogimet-DD attenuation (0 at ≥ 2.0 °C):** levels at
  DD 2–3 °C pass the gate and score zero in Ogimet-DD while SFIP-proxy scores them. Known
  divergence; extending the taper to 3.0 would add warnings and is a later calibration call.
- **SFIP-full CLW ≤ 0 → NONE vs `glaciation_factor`'s 0.8 floor:** with CLW = 0 and
  ICMR > 0 at −5 °C, Ogimet-NWP keeps 80 % while SFIP says NONE. Open: pick one rule.

### 51e. Profiles stop at the model ground

When `surface_pressure_hpa` is plausible (300–1100 hPa), pressure levels more than 5 hPa
below ground are dropped; after a clip, the 2 m observation is inserted as level 0 if
the first kept level is > 10 hPa above ground (height from model orography, as §21/§29).
Flat profiles are bit-identical (no insertion without a clip, so 2 m inversions/fog are
not newly introduced as a side effect). Cloud-fraction NWP layers read the same clipped
list. SB-CAPE/CIN, LCL, DD cloud and icing no longer run on sub-ground extrapolation;
K-index/TT/Showalter become `None` where the ground is above 850 hPa.

### 51f. Smaller choices

- **Regime CIN** pairs with the parcel that supplied the effective CAPE (MU CIN for MU,
  SB otherwise; old packs fall back to SB). Elevated MU-CAPE over a stable surface layer
  no longer reads LOADED_GUN off a cap its parcel never feels.
- **NWP cover → BKN at 50 %** (METAR 5/8 = 62.5 %) is kept deliberately: the NWP
  category is one okta more severe than METAR at each boundary because a grid-box mean
  under-reads broken decks; IFR-leaning is the conservative side.
- **Cruise wind** interpolates u/v linearly between bracketing levels; unbracketed, the
  nearest level is used within 2,000 ft, else `None`. This removes part of the ECMWF vs
  GFS cruise-wind "divergence" that was a level-table artefact, so it can lower a
  model-agreement warning.
- **Altitude table** rows below route max terrain + 1,000 ft (`_TERRAIN_CLEARANCE_FT`)
  are never picked; UNAVAILABLE ranks with AMBER and loses the tie to it.
- **Snow:** ECMWF `sf` uses Open-Meteo's 7:1 (`SNOW_CM_PER_MM_WATER = 0.7`); the rain
  fallback is `max(0, precip − snow_cm / 0.7)`.
- **GFS/ICON hours:** contiguous `floor(dep)..ceil(end)` (HRRR's rule), so :30 departures
  are hourly again.
- **EDR:** Ri < 0 is excluded from `richardson_to_d`. The calibration accumulator holds
  moments contaminated since §8c (2026-06-11); resetting it is an owner call.

## 52. Area outlook grades are presets for an indicative tool, not briefing meteorology (#836)

The agent-only area outlook (`tasks/area_outlook.py`, `area-outlook.md`) grades
monitored airports PROMISING / MARGINAL / UNLIKELY from the forecast map (renamed
from GO / MARGINAL / NO-GO in #851: guidance, not a verdict; lines unchanged). Its lines are
deliberately simple and live in one constants block there:

- **VFR**: PROMISING at ceiling ≥ 1500 ft and visibility ≥ 5 km; UNLIKELY below
  1000 ft or 3 km; night (sun < −6°) labelled NIGHT, ranked like UNLIKELY.
- **IFR**: UNLIKELY below the approach class's worst-case DH/vis from
  `APPROACH_CLASS_PROXY`; MARGINAL when the FAA or EASA destination-alternate
  trigger fires; no approach → VFR lines.
- **Wind**: the Airport Wind advisory's catalog defaults (15/25 kt crosswind,
  25/35 kt gust), read from the catalog, so they move together.
- **Corridor**: a leg is blocked only when ≥ half the corridor airports are UNLIKELY/NIGHT.

These never feed an advisory or a briefing grade. Changing them changes only the
outlook. Real-world validation needed: whether worst-of consensus with these
lines is too pessimistic at D+3..D+6 (pilot feedback on "outlook said UNLIKELY,
briefing said fine").

**Freezing level (#841, owner's choice: option (a)).** IFR output shows the
lowest freezing level per slot, sector and corridor (`min_fzl_ft`, ft MSL) for
information only; it never changes a grade. Freezing level alone isn't icing
(icing needs visible moisture below 0 °C), and an airport-point tool has no
cloud tops or en-route data. Rejected: (b) an `icing_possible` hint from
freezing level below a cruise altitude plus consensus cloud (revisit only if
pilots ask), and (c) grading icing (the briefing's icing advisories do it).
A 2 m temperature ≤ 0 °C reads `SFC`, overriding the snapshot value, because
that value is the sounding's first 0 °C crossing going up: the base of a warm
layer over a sub-zero surface, or missing when the whole column is sub-zero.

## 53. Open-Meteo vertical velocity is w (m/s), converted to omega at ingestion (#833)

**Date:** 2026-10-21

### Context

Open-Meteo's `vertical_velocity_{N}hPa` is geometric **w in m/s, positive up**
for every model that has it (ECMWF, GFS, UKMO — declared in `hourly_units`;
ICON and Météo-France have none). We stored it unconverted in
`PressureLevelData.vertical_velocity_pa_s`, which every consumer reads as
**omega in Pa/s, negative = ascent**. An outside report (#833) showed it with
same-run GRIB: Open-Meteo correlates +0.89…+0.98 with GFS `DZDT` (w) and
−0.86…−0.98 with GFS `VVEL` / ECMWF `w` (omega), at the ρ·g ratio. The GRIB
paths were always right (ECMWF/HRRR omega native; ICON `w` converted).

Affected: GFS and UKMO on every European route (no GRIB sounding
replacement), and ECMWF hours outside direct-GRIB coverage (~¾ of sampled
ECMWF pack hours). Sign flipped, magnitude ~10× too small, so:

- convective `_realizable_risk` / loaded-gun notes swapped ascent and
  subsidence, and mostly read as "no large-scale ascent";
- vertical-motion classification read ~80 % of GFS/UKMO soundings as
  *quiescent* (`|ω| < 0.1`), against ~1–4 % for GRIB ECMWF/ICON;
- the turbulence strong-updraft flag (`|w| > 200 fpm`) was unreachable;
- the SFIP `M_VV` term sat in its ±0.5 Pa/s dead zone (inert, not inverted).

### Decision

Convert once, at ingestion (`fetch/open_meteo.py`): ω = −ρ·g·w with
ρ = p / (Rd·T) at the level, via `fetch/omega.py` — the one helper the ICON GRIB
decode also uses. The unit is read from each response's `hourly_units`:
`m/s` → convert, `Pa/s` → as-is, `undefined` → no data; values with no unit
(warning) or an unrecognised unit (error) are **dropped**, each problem logged
once per process. A misread omega flips the convective gates;
no omega only removes a modifier, so dropping is the safe failure.

Thresholds (`OMEGA_ASCENT` −0.1, `OMEGA_SUBSIDENCE` +0.05, the vertical-motion
classes, SFIP `M_VV`) are **unchanged**: they were written for real omega and
now finally receive it on these models.

### Measured effect (sounding replay, stored packs, as-stored vs converted)

- **Vertical motion** (full analysis; dev packs + eval corpus, 2,716 GFS /
  1,232 UKMO sampled soundings): the class distribution now matches the GRIB
  models — GFS quiescent 79 % → 0.1 %, oscillating 5 % → 71 %, convective
  0.6 % → 10 % (GRIB-hour ECMWF 1 % / 58 % / 6 %, ICON 4 % / 31 % / 22 %).
  Convective contamination 1 % → 22 %. Strong updraft (> 200 fpm) 1 → 14.
- **Convective risk** (lite analysis; dev packs, 7,864 GFS / 3,640 UKMO
  sampled soundings): changed on 1.5 % of GFS and 5 % of UKMO, mostly **up**
  one tier (GFS 107 up / 8 down, UKMO 153 up / 29 down) — real ascent now
  erodes a cap or reinforces lift. Eval corpus: 1 of 160 GFS soundings changed.

These are per-sounding counts, not route advisories (which also pool
ECMWF/ICON); the advisory-level effect was not measured — the pack replay
re-grades stored analyses and cannot see an ingestion fix.

Stored packs keep the old values; no backfill (packs are regenerated on
refresh). Any eval baseline built from GFS/UKMO soundings shifts.

## 54. Cloud cover by the model's own bands; icing never drops a drawn deck (#834, #844)

**Date:** 2026-10-21

### Context

Two reports on the same lookup (`icing_common.nwp_cloud_cover_at_altitude`,
and its siblings in the advisory labels and embedded-convection check):

- **#834** (outside report): Open-Meteo's bulk `cloud_cover_low/mid/high` are
  not ICAO slabs. They follow each model's own definition — GFS is NCEP's
  LCDC/MCDC/HCDC (surface–642 / 642–350 / 350 hPa–top), so an ~8,000 ft deck is
  *low* cloud; ECMWF on Open-Meteo is derived from RH on fixed levels (low =
  1000–850 hPa). We split everything at 6,500 / 20,000 ft. The earlier note in
  §23 calling the ICAO split the bulk fallback's "own product semantics" was
  wrong.
- **#844** (found triaging #834): with no band *geometry*, the lookup ignored
  the GRIB band *cover* entirely and read the Open-Meteo bulk triple. Only the
  GFS decoder writes band base and top; ECMWF, ICON and HRRR write cover only.
  So ECMWF/ICON/HRRR icing was scaled by Open-Meteo's proxy, and a known 0 %
  from it skipped the level — even inside a cloud deck the model's own 3D
  fraction drew.

### Decision

1. **The model's own band cover first** (`clouds.nwp_band_cover_pct`): when the
   GRIB diagnostics carry any band cover, answer from them alone, banded by
   their `band_definition` (`clouds.cloud_band_index`: NCEP pressure bands for
   GFS/HRRR when the level pressure is known, ICAO 6,500 / 20,000 ft otherwise —
   close to ECMWF σ 0.8/0.45 and ICON 800/400 hPa). A band they leave empty is
   unknown (`None`), never filled from bulk — the condensate builder's rule
   (§23). The bulk triple answers only when the diagnostics carry no band cover.
2. **Icing scales by `max(band cover, gating deck's mean cover)`**
   (`icing._level_nwp_cover_pct`, Ogimet-NWP and IENG, and the opt-in
   severity-enhance corroboration). A 0 % band answer can no longer drop a level
   inside a deck the model drew. SFIP-proxy reads the band cover alone; an
   unknown band (one the GRIB diagnostics leave empty) is "no NWP boost" there —
   its `max(sounding_score, nwp_score)` falls back to the sounding's own
   evidence, never to clear (#807).
3. **The bulk fallback keeps the ICAO slabs.** After (1), the models that still
   reach it are UKMO, Météo-France and ECMWF outside GRIB coverage, whose bands
   sit near the ICAO split; GFS always carries NCEP-marked diagnostics. GFS
   without GRIB (an enrichment failure) is the accepted approximation.
4. **Not done:** per-level `cloud_cover_{N}hPa` from Open-Meteo — native only
   for GFS and ICON (both already covered by GRIB); for ECMWF/UKMO Open-Meteo
   derives it from the RH we already fetch (Sundqvist), so it adds nothing.

### Rejected: deck cover first

Scaling by the gating deck's mean 3D fraction *instead of* the band cover was
measured and rejected. A deck's mean fraction is usually below the band cover,
so it lowered icing on the main models: on GRIB-hour ECMWF soundings
Ogimet-NWP went 13 up / 84 down and IENG 32 up / 98 down (ICON similar). The
max keeps the "never erase a drawn deck" fix without that drift. Revisit with
verification data if the band cover over-states icing.

**Revisited 2026-11-19 (§88, #1013).** A pilot report showed the band cover
over-stating icing (ECMWF `lcc` 92 % from a 60 ft deck scored a 15 % level
MODERATE), and US PIREPs showed the level's own fraction under-stating it
(Ogimet-NWP POD 34 % → 24 %). Both are cover *multipliers*; the finding is
that cover should gate, not scale. **Scored 2026-12-26 (§108, #1017):** the gate
gains nothing over 41 days of PIREPs, so the max stays.

### Measured effect (sounding replay, old vs new code, identical inputs)

Dev packs + eval corpus, 21,025 sampled soundings, worst icing risk per
sounding, (up / down):

- ECMWF GRIB hours (1,708): Ogimet-NWP 47 / 21, IENG 69 / 31.
- ECMWF non-GRIB hours (4,152): Ogimet-NWP 65 / 0, IENG 122 / 0.
- ICON GRIB hours (566): Ogimet-NWP 10 / 3, IENG 19 / 3.
- GFS (6,028): Ogimet-NWP 56 / 5, IENG 91 / 10, SFIP 2 changed (no tier change).
- UKMO, Météo-France: no change (no NWP envelope, so these icing methods don't
  run; the SFIP proxy's bulk read is unchanged).

The remaining downs are where Open-Meteo's bulk was higher than both the
model's own band cover and the deck cover. Advisory-label and
embedded-convection consumers were switched to the same lookup but not
replayed (they act at advisory level).

### Upstream note

Open-Meteo's `MeteoFranceVariableDownloadable.swift` maps `cloud_cover_mid` to
`HIGH_CLOUD_COVER` and `cloud_cover_high` to `MEDIUM_CLOUD_COVER` for the AROME
domains. Not corrected here: the seamless endpoint can't tell AROME hours from
ARPEGE hours, so a local swap would be wrong half the time.

## 55. "No ceiling" is one cut-off for every model: ceiling ≥ 9,999 m → None (#847)

ICON reports "no ceiling" in `CEILING` as a ~16 km fill (not one constant) and
GFS / HRRR as 20,000 gpm in HGT `cloudCeiling`. The decoders passed these
through as heights, so a cloud-free slot read ~52,500 ft (ICON) or ~65,500 ft
(GFS) where ECMWF, which already dropped its 9,999 m sentinel, read None.

**Decision.** `_drop_no_ceiling_fill` in `fetch/grib/decode.py` maps any ceiling
at or above `_NO_CEILING_FLOOR_M = 9999.0` to None in the GFS, ICON and HRRR
builders, same rule and rationale as ECMWF: a ceiling above ~FL330 is
operationally no ceiling. A single cut-off, not per-model exact sentinels,
because ICON's fill varies. The same cut-off applies to the cloud-base heights
those builders own (ICON convective base, HRRR overall base). Convective
**tops** are not cut: real towers exceed 9,999 m (#807).

**Effect.**
- Display: worst-of consensus took the min, so with ECMWF at None the ICON fill
  surfaced on `area_outlook` (`52490ft` instead of `nocig`), the forecast map
  and `get_airport_weather`.
- Confidence (the larger one): ceiling agreement uses absolute tolerances, so a
  fill against a real ceiling was `divergent` and dragged outlook confidence to
  low. A slot where one model sees a ceiling and the others see none no longer
  counts as ceiling divergence, so some labels rise from low to medium/high.
  Whether that disagreement should itself lower confidence is a separate,
  open question.
- Grades and flight category: none (the fill and None both grade VFR on
  ceiling; `reconcile_ceiling = min(sounding, nwp)` only let the fill win when
  there was no real ceiling).

**Gotchas.**
- Fixes new decodes only. Stored snapshots and the map response cache keep old
  values until the next cycle; the verification Parquet archive keeps the
  fills, so offline ceiling-agreement analyses need the same ≥ 9,999 m filter.
- The GFS / ICON / HRRR per-point decoders sample bilinearly, so a point whose
  stencil mixes the fill with a real ceiling still gets a blended height that
  can fall below the cut-off (ECMWF's seam path has a sentinel-aware blend for
  this; the main per-point path relies on cfgrib NaN). Not addressed here.

## 56. One icing card, graded for the aircraft flown (FIKI or not)

**Date:** 2026-10-19 · **Issue:** #827 · **Design agreed with the owner; the numbers
marked *agent choice* were made unattended and are the owner's to confirm.** Code:
`analysis/advisories/aircraft_icing.py`.

**Context.** Three advisories graded the same icing three ways. `ifr_feasibility`
counted hazardous icing within ±2,000 ft of cruise by % of route; `icing_escape` graded
non-FIKI escape on the freezing level alone (its solver cost read 0 below the freezing
level even under a warm nose); `fiki_icing` graded transit thickness and clear-cruise %.
On 2026-10-19 prod, 12 of 13 packs with IFR Feasibility RED for icing also showed Icing
Escape AMBER "warm escape available". `aircraft.is_fiki` never reached the engine; 26 of
84 packs ran both icing cards.

**Decision.** `aircraft_icing` replaces `icing_escape` and `fiki_icing` (retired, kept
for old packs) and is the icing axis of `ifr_feasibility` (the §22 pattern). The
aircraft picks the column: `RouteContext.equipage` from `resolve_flight_aircraft`; none
or the placeholder is unknown and grades **non-FIKI**, labelled "mark your aircraft as FIKI
if it is". The aircraft wins over the profile (#777).

| Stretch | FIKI | non-FIKI |
|---|---|---|
| no icing | GREEN | GREEN |
| short, escape | AMBER | AMBER |
| short, no escape | AMBER | RED |
| long, escape | AMBER | RED |
| long, no escape | RED | RED |
| SEVERE or SLD | RED | RED |

- **Exposure is time.** Minutes in icing, reset only by an above-freezing cruise point
  (ice does not shed in cold clear air); unassessed points neither add nor reset. A point
  with no freezing level cannot prove warm air, so it never resets either: stretches
  either side of it merge (conservative, rare). The climb/descent column runs from the
  ground at that point (sea level if terrain is unknown) to cruise. Short:
  light rime ≤ 15 min, anything else ≤ 5 min (tunable). SEVERE/SLD not tunable (§51c).
- **Escape** must exist at every iced point of a stretch. Down (both): §8a level
  `max(fz, lowest icing cloud base) - 500`, ≥ terrain + 1,000; unknown terrain blocks
  (§51b); none under freezing rain or a warm nose. Up (FIKI only): highest icing top +
  500 ≤ aircraft ceiling - 1,000. Non-FIKI never escapes up; on-top stays a planning
  mitigation (`icing_cruise`).
- **Freezing rain** stays `freezing_precip`'s grade; here it only removes the down escape.
- **Mitigations** (advice only): `icing_escape` (the escape level) and `icing_cruise`
  (solver profile at cost 0). The escape reaches the digest as a contingency line.

**Agent choices (owner to confirm).**
- *Cruise band 1,000 ft* (tunable `cruise_band_ft`): icing "at cruise" is a zone within
  1,000 ft. *Owner confirmed 2026-11-19 (§88): kept at 1,000 ft, but a cruise above
  0 °C is warm whatever sits in the band.* The old cards used 2,000 ft; 1,000 still absorbs the models' vertical
  spacing without flagging a layer well above or below the flown level.
- *Climb/descent at 500 fpm, at the first/last assessed point*: the column from the
  ground to cruise there, converted to minutes. A climb stretch carries into cruise if
  no warm air intervenes; the descent joins any open stretch. The first and last cells
  are flown climbing/descending, so an iced cruise cell there counts only its excess
  over the column minutes (max, not sum: the same time is not counted twice).
  Overlapping zones in the column count once (their union), as on the flight
  path (owner decision 2026-11-22; before, flat mode summed them).
  A warm nose blocks the descent escape even without a freezing-rain flag (block code
  `warm_nose`, distinct from `freezing_rain`).
- *Escape level clamped below the iced zone*, so a freezing level above an iced cruise
  never reads "escape below a level higher than you are".
- *One quoted escape level per stretch only if it clears every point's terrain floor*;
  otherwise the card says the level varies with terrain and emits no single-level
  mitigation. The grade still counts the escape (it exists at every point).
- *No aircraft ceiling* → the flight ceiling caps the FIKI up-escape.
- *Ribbon*: every point of a stretch takes the stretch's grade.
- *Retired cards are not rewritten*: old packs keep their stored cards; a recalculate
  on an old pack produces the new card.

**Expected direction.** More warnings for non-FIKI (any icing at cruise is at least
AMBER; no 20 % route floor), fewer for FIKI in light icing (escape-available exposure
stays AMBER however long). Validation on the last ~5 days of prod packs is the owner's
step before landing (#827 "Validation").

**Rejected.** Keeping the profile enable map as the FIKI switch (it contradicted itself:
the interview made the two cards exclusive, the "IFR FIKI" template enabled both).
Counting % of route (a 5-minute pass and a 40-minute loiter graded the same).

## 57. Wind-best runway end, storms already passed, and the TAF group in the live row (#854)

**Date:** 2026-10-21 · **Issue:** #854 · **Amends:** §32 (live row wording), §41 (alert rule).
Three pilot-facing bugs from the 2026-10-21 prod briefings review. Made unattended;
the margins are agent choices for the owner to confirm.

### Wind-best runway end

- `best_runway_of` (`analysis/airport_conditions.py`) used to rank by
  `(crosswind, -headwind)` with no tolerance. nav.db ends are often a few degrees
  off reciprocal (EHRD 56°/235°T; 222 of 8,462 open runways ≥ 0.5°), so the
  tailwind end won whenever its crosswind came out a few tenths lower
  (EHRD 249@12: RW06, 11 kt tailwind).
- **Now:** ends whose crosswind is within `max(1 kt, 10 % of the wind)` of the
  lowest count as equal, and the most headwind wins among them. The 10 % term
  covers ends up to ~5° off reciprocal at any wind speed (the split is about
  wind × misalignment, so a fixed 1 kt stops covering 3° at ~20 kt). A tailwind
  end still wins when its crosswind is materially lower than every headwind
  end's (e.g. a single-direction end) or every end has a tailwind.
- Exact reciprocals and crossing runways pick as before (among headwind ends,
  lower crosswind and higher headwind are the same order).
- One picker: the per-model consensus (`airport_consensus.enrich_wind`) and the
  observed wind advisory (`route_weather.compute_wind_advisory`, which feeds the
  runway-wind picture's best end) had their own copy of the old key; both now
  call `best_runway_of`.

### A storm already passed does not alert

- `storm_alerts` let a negative `minutes_to_abeam` through both gates, and a
  storm past the destination is clamped to the route's end and stays "ahead",
  so destination storms pinged 7–57 min after the planned arrival.
- **Now** `storm_passed` blocks the alert (the row stays, as a highlight):
  - with **observed progress** (`FlightProgress.time_base` is not `planned`:
    a take-off or landing entered or detected, or GPS fixes) the abeam time
    already follows the progress, so `minutes_to_abeam < 0` is past;
  - on the **plan alone**, past is more than `STORM_PASSED_PLAN_MARGIN_MINUTES`
    (30 min) after the planned abeam time: the §40 SIGMET allowance (hold,
    go-around, short divert). Pilots leave late (#811) and the plan cannot see
    it; a shorter margin would drop the destination storm for a late pilot
    still inbound, which is the alert that matters most.
- `classify_changes(progress_observed=...)` carries the distinction; the live
  layer sets it from the tick's progress.
- **Consequence:** on plan-only flights, pings 7–30 min after the planned
  arrival still fire. Of the 10-21 cases (+51, +57, +7, +8, +14 min), the first
  two drop either way; the last three drop only if those flights had progress.
- Not changed: the wording of a storm clamped past the destination ("near LFAT"
  for cells past the field).

### The TAF group in the live row

- The "TAF at ETA" change row now names the temporary group when it sets the
  category, in the digest's order (§32, "[VFR], PROB30 TEMPO [IFR]"):
  `EGJB TAF at ETA: MVFR → PROB30 TEMPO IFR` (either side). A prevailing change
  (main forecast, BECMG, FM) reads as before. `live_significance.taf_eta_words`.
- Key, `from_value` / `to_value` and tier are unchanged (scope agreed on the
  issue: name the group, don't change the tier rule). Clients, push text and the
  highlight facts all show the row's `message` verbatim.

## 58. Icing zones merge on native-table adjacency, not a fixed hPa gap (#835)

`group_icing_levels` merged two icing levels only when they were consecutive in
the sounding **and** ≤ 100 hPa apart. Open-Meteo's 13-level ECMWF table has
nothing between 850 and 700 hPa (150 hPa), so a saturated sub-zero layer across
both became two ±500 ft zones (~4,600–5,600 ft and ~9,600–10,600 ft) with FL080
clear between them: 0 minutes of icing in the per-altitude rows. GRIB ECMWF
(800 hPa present), ICON and GFS were unaffected.

**Decision.** On the `all_levels` path (every caller), two icing levels merge iff
they are consecutive in the sounding: only a *measured* level judged non-icing
between them splits a zone. Model level spacing is not a reason to split. A
sanity cap `ZONE_MAX_NATIVE_GAP_HPA = 200` remains for degraded soundings (it
must stay ≥ 150 or the bug returns). The legacy pressure-only path keeps 100 hPa.

**Missing levels bridge.** `prepare_profile` drops a level with no temperature or
no dewpoint/RH before the sounding exists, so its neighbours become consecutive
and an icing layer continues across it (within the cap). Chosen over splitting
because a level with no data is unknown, and unknown must not read as a clear gap
inside an icing layer (#391/#393).

**Effect.** Coarse-table soundings (mostly Open-Meteo ECMWF beyond the GRIB
horizon, or when GRIB is skipped) get one thicker zone where they had two thin
ones, so more icing minutes at levels between table entries. Dense tables are
unchanged. Zone edges are still level altitudes (±500 ft for a single level); no
interpolation at the 0 / −15 °C or threshold crossings.

## 59. CAT layers (E-Shear + Ri) merge on native-table adjacency too (#861)

§58 fixed icing; the two CAT layer builders kept the fixed 100 hPa gap and had
the same two failures. On Open-Meteo's 13-level ECMWF table 850 → 700 hPa is
150 hPa, so shear at both became two layers with FL080 smooth between them. On a
dense table E-Shear, which only saw the risk levels, merged 400 and 350 hPa
(Δp 50) across a *measured* calm 375.

**E-Shear decision.** `compute_e_shear_per_sounding` keeps each risk level's
index and the indices where E was computed and came out NONE. Two risk levels
merge iff no such calm level lies between them, within the shared
`ZONE_MAX_NATIVE_GAP_HPA = 200` cap. Fine tables now split at a calm level they
used to bridge; coarse tables join neighbours they used to split.

**E-Shear missing levels bridge.** Unlike icing, E-Shear sees the gap inside its
own loop: a level with no wind or no altitude gets no E, and nor does the level
above it (its VWS needs the missing one). Both are unknown, not calm, so a layer
continues across them up to the cap, for the §58 reason (#391/#393: unknown
must not read as a smooth gap). Not chosen: computing VWS across the hole
(changes the shear itself, larger change than this issue).

**Ri decision.** `_build_cat_layers` merges neighbours in `derived_levels`
(index gap 1) up to the 200 hPa cap. Across one skipped level (index gap 2) it
keeps the old 100 hPa limit (`_CAT_MAX_SKIP_GAP_HPA`). Not chosen: raising the
hPa term to 200 for every index gap, which would let a 13-level table bridge a
stable 600 hPa level between low Ri at 700 and 500 (a new 10,000 ft band over a
level the model judged stable). A level with no Ri (missing wind or
temperature) counts as a skipped level here, so it is bridged only under the
100 hPa skip rule — stricter than E-Shear's 200 hPa bridge over unknown levels.
Left as is: the skip rule already covered missing Ri before #861.

**Ri base extension unchanged.** A layer's base still extends to the level
below only within 100 hPa (§25(d), #539: one bulk Ri across a wide slab should
not paint a multi-thousand-ft band on its own). Consequence, deliberate: a
*lone* low Ri at 700 over 850 paints only the 700 level, but low Ri at *both*
850 and 700 paints the whole 850–700 slab, because two independent measurements
bracket it. Revisit only if a replay shows the lone-level case hides real
layers.

**Effect.** Mostly Open-Meteo ECMWF beyond the GRIB horizon: thicker CAT
layers across 850–700 hPa (the table's only gap over 100 hPa), so more
turbulence exposure around FL060–FL090. Dense
tables: E-Shear layers can split where a calm level sits inside; Ri unchanged.
Replay before landing: `scripts/replay_cat_layers.py` on `main` vs the branch
(see its docstring).


## 60. Hewson fields from each model's own GRIB, on the ECMWF Europe grid (#911)

**Date:** 2026-10-24. **Part of** #910 (cut Open-Meteo usage).

The Hewson precompute (θe, |∇θe|, TFP, −∇²θe, advection, tendency at
925/850/700 hPa) read T, Td and wind from Open-Meteo: ~70k billed calls per run,
~4.2M per 30 days, the largest single source. It now reads T, RH, u, v from the
models' GRIB: ECMWF a2 (ECPDS, local disk), GFS pgrb2.0p25 (NOAA S3) and
ICON-EU pressure levels (DWD). Mechanics: `designs/frontal-detection.md`,
"Hewson snapshots from GRIB".

**Decisions.**

- **Domain trimmed to 35–59.5°N, 17.5°W–28°E** (99 × 183, was 35–60°N /
  20°W, 101 × 193). That is the ECMWF Europe delivery sub-grid, so ECMWF is a
  slice. Lost: the 60°N row (no single ECMWF grid holds 59.5–60°N) and the
  20–17.5°W Atlantic strip. A front entering from the west shows up one 2.5°
  strip later; no route endpoint we serve sits in either strip. Not chosen:
  bridging the 59.5/60°N seam like the route decoder (§ grid seam, #672) — a
  whole-row interpolation for one row of a synoptic field is not worth it.
- **No interpolation anywhere.** Every model's grid holds the 0.25° lattice
  exactly (ICON-EU 0.0625° subsampled every 4th point). A grid that misses a
  point is not used. Not chosen: bilinear onto the lattice — it would smooth
  ICON-EU's finer gradients differently from the others.
- **ICON is ICON-EU everywhere.** Open-Meteo's `dwd-icon` endpoint blends
  ICON-D2 / ICON-EU / ICON global (probably serving ICON-D2 over central Europe
  in the first 48 h; not checked). ICON-EU at 0.0625° subsampled to 0.25° is a
  single, consistent model over the whole grid and horizon.
- **ECMWF is our ECPDS IFS (`ifs-ens-cf`), not Open-Meteo's IFS 0.25° open
  data.** The same feed already replaces the ECMWF sounding in ~99 % of
  briefings (#910), so the Hewson field and the briefing's ECMWF profile now
  come from the same run.
- **Td from T + RH by the sounding path's Magnus** (17.67, 243.5 °C, RH ≥
  0.1 %). The GRIB RH is the models' own (mixed-phase below 0 °C for ECMWF and
  GFS); Magnus over water is applied as in the briefing soundings, so a
  briefing and a Hewson θe at the same point use one definition. Known bias:
  below about −23 °C the models' RH is with respect to ice, so Magnus over
  water gives a Td (and θe) slightly too moist there, mostly at 700 hPa in the
  cold season. Accepted for now on the same grounds as the soundings; the
  side-by-side diff checks its size at 700 hPa before the fronts advisory
  leans on it.
- **Native u/v** instead of Open-Meteo's rounded speed (kn) + direction (°).
- **Time axis anchored at init:** 0–117 h every 3 h (40 steps, as before). The
  Open-Meteo series started at 00 Z of its day, so a 12Z snapshot also carried
  00–09Z values from earlier runs; those hours are gone (never read: the
  front stage picks a snapshot whose init precedes the flight window).
- **A model is all or nothing per cycle.** A step that cannot be read after one
  retry drops the model for the cycle; the front stage then falls back to that
  model's previous snapshot (or reports it missing), exactly as for a failed
  Open-Meteo fetch. No Open-Meteo fallback (it would restore the cost). The
  same holds for a level with ≥ 5 % missing cells (`prepare_field`'s limit):
  a NaN slice would read as "no front", so the model is dropped and the error
  log gives each input's missing share. Open risk, unmeasured: if a model's
  pressure-level GRIB masks below-ground cells instead of extrapolating them,
  925 hPa over the Alps / Pyrenees / Iberian plateau / Scandes could cross
  that limit every cycle. ECMWF and GFS extrapolate; ICON-EU is unconfirmed.
  The first real ICON-EU and ECMWF runs on the compute node show it.

**Expected effect.** Small value changes, not new behaviour: same models
(ECMWF, GFS) or a sibling configuration (ICON-EU vs the blended ICON), same
lattice, same derivation. Where Open-Meteo interpolated from a native grid to
our points (ICON-D2/EU, ECMWF 9 km), gradients may now be slightly sharper.
The fronts advisory is off by default (`auto_front_detection`), so the
pilot-visible surface is the Hewson map overlay and, for users who enabled it,
front crossings in briefings.

**Measured.** Side-by-side diff per model and level (`scripts/compare_hewson_sources.py`,
θe and |∇θe| max/mean |Δ|, share of cells where only one source reaches
4 K/100 km, plus route crossings with `--route`). **Run on the mini 2026-10-24**
for init 00Z, GRIB vs the Open-Meteo snapshot of the same init (ECMWF vs
Open-Meteo's 2026-10-23 18Z via `--b-init`, since no init is in both trees).
Signed mean θe Δ (GRIB − Open-Meteo), 700 / 850 / 925 hPa:

| model | mean Δ (K) | mean \|Δ\| (K) | ≥ 4 K/100 km disagree |
|---|---|---|---|
| GFS | +0.00 / −0.01 / −0.01 | 0.11–0.12 | 9–10 % |
| ICON-EU | +0.01 / +0.05 / +0.06 | 0.35–0.41 | 18–22 % |
| ECMWF (6 h lead apart) | +0.04 / +0.15 / +0.11 | 1.4–2.0 | 47–63 % |

No systematic offset, so the Open-Meteo-calibrated thresholds carry over.
GFS is the same field both ways. ICON's larger band disagreement is native
ICON-EU vs Open-Meteo's D2/EU/global blend; ECMWF's |Δ| is the 6 h lead
difference, not the source. Missing cells: 0.00 % for every input at every
level in ICON-EU and ECMWF (probed f000/f039/f078/f117): the GRIB fills
below-ground cells, so the 5 % limit does not trip at 925 hPa. Route check
EGTF→LFMD (850 hPa): GFS crossing identical; ICON's cold front 23 km earlier,
|∇θe| 17.6 vs 13.2 (the sharper native gradient expected above). The 700 hPa
Magnus-over-ice bias is not visible in an October cycle; recheck in winter. The cloud session that wrote this could reach only
GFS on S3 (one real run, 2026-10-24 06Z: θe 283–333 K, no NaN, a cold front
picked up near Paris by the route detector), not Open-Meteo, DWD or ECMWF.

## 61. ECMWF and ICON briefing slots built from GRIB, Open-Meteo only as fallback (#912)

**Date:** 2026-10-24. **Part of** #910 (cut Open-Meteo usage).

ECMWF and ICON were fetched from Open-Meteo with the full variable set and
then had their soundings replaced by GRIB in 99 % / 89 % of packs. Now a slot
that passes the GRIB gate makes no Open-Meteo request; Open-Meteo is fetched
afterwards only for the points GRIB left short in the flight window, and its
values go into gaps only. Mechanics: `fetch.md` "GRIB-primary slots".

**Decisions.**

- **Fallback is per point, full variable set, gaps only.** A point is covered
  when every flight-window hour inside the slot's day span (since §67 the span
  reaches the window's last hour, so the clip is only a guard) has a sounding plus T 2 m, wind 10 m,
  precipitation and total cover. Not chosen: a surface-only top-up call for the
  fields GRIB lacks (precipitation probability, lifted index), since nothing
  grades on them (below).
- **The Open-Meteo path is unchanged.** Every new GRIB surface write (ECMWF
  msl/RH/CIN/covers/rain/showers, every ICON surface field) and their time
  interpolation fill empty fields only. A slot the gate refuses, or a point
  that fell back, carries today's values. The pre-#912 ECMWF overwrites (T, Td,
  wind, gust, vis, CAPE, sp, precip, snow, deg0l) are kept as they were.
- **Rain / showers.** ECMWF: `showers_mm` = Δcp, `rain_mm` = the
  large-scale liquid part, (Δtp − Δcp) × (1 − Δsf/Δtp) since #958 (was
  Δ(tp − cp − sf), which took convective snow off twice; §74), per hour over
  the step window. ICON: `showers_mm` = Δ(rain_con + snow_con) (the
  convection scheme's precipitation in both phases, as ECMWF `cp` and GFS
  `ACPCP`), `rain_mm` = Δrain_gsp, `snowfall_cm` = Δ(snow_gsp + snow_con) ×
  0.7. This is **not** Open-Meteo's ICON split (corrected 2026-10-30, §74):
  there showers = rain_con only and all ICON snow becomes rain above 1.5 °C
  T2m. A missing component makes the field None, never a smaller number.
- **Covers on a GRIB-primary slot come from GRIB.** ECMWF tcc/lcc/mcc/hcc, ICON
  clct/clcl/clcm/clch, at native steps, linearly interpolated between them. The
  "Cloud cover field separation" rule (Open-Meteo keeps the bulk fields) still
  holds wherever Open-Meteo is underneath.
- **ICON height datum from its own MSLP.** ICON has no geopotential; the column
  used to borrow its datum from the Open-Meteo levels (§20, #486). With none
  underneath it now anchors on `pmsl` at that point and step: hypsometric
  height of each level above MSL with the level's virtual temperature warmed
  towards sea level at 6.5 K/km (`_height_above_msl_m`), the integration
  running out from there as before. The Open-Meteo reference still wins when it
  exists; ISA stays the last resort.
- **ICON freezing level** is `hzerocl` (MSL by DWD definition, negative = none)
  on `freezing_level_m` only; `NWPCloudDiagnostics.freezing_level_ft` stays
  None for ICON (§ #487 unchanged).
- **None on a GRIB-primary slot:** `precipitation_probability_pct` (no
  deterministic GRIB field; no code reads it), `lifted_index_raw` (only a
  fallback behind the sounding's own LI in the fronts gate; UKMO, Météo-France
  and GEM already lack it), ICON `convective_inhibition_jkg` (Open-Meteo never
  gave it for ICON either), and ICON `visibility_m` if DWD does not publish
  `vis` for the variant (logged as a missing surface variable).
- **Out-of-window hours are empty** on a GRIB-primary slot (ECMWF keeps ±3 h,
  ICON the window). Time-scan coverage already refuses them; the confirm path
  gap-fills (timing-scenarios gotchas).

**What changes in values.** Only on GRIB-primary slots: RH, MSLP, CIN (ECMWF),
covers, rain/showers split, and all ICON surface fields now come from the
model's own GRIB instead of Open-Meteo's processing of the same model
(Open-Meteo's ICON is a D2/EU/global blend, ours one variant). ICON soundings
anchor on the model MSLP instead of Open-Meteo's level heights: measured
within a few tens of metres (below). Not touched: #849 (fake ceiling at cloud
edges) is a diagnostics sampling issue and unchanged here.

**Measured** (2026-10-24, MacBook, `scripts/compare_grib_primary.py`: same
flight, `WB_GRIB_PRIMARY=0` vs on, back to back; ECMWF 12Z synced from prod).
Five dev flights: F1 EDDM→LIPZ (Alps, ICON-D2), F2 EGTF→LEMG (Iberia, 5 h,
leaves D2 so ICON-EU), F3 LFPN→LEBL at +88 h (3-hourly steps), F4 EGTF→EHRD
(night), F5 LPPT→LPPD (Azores: outside ICON-EU and the ECPDS Europe area).

- **No Open-Meteo leak.** F1–F4: both slots `all N points covered from GRIB`,
  `fetch_facts.grib_primary` 0 fallback points, `grib_primary_dropped` empty;
  the one remaining Open-Meteo request is GFS. F5: ICON `not eligible
  (out_of_domain)`, ECMWF fallback for the 40/80 points west of 17.5°W, none
  still short. No DWD surface variable missing on D2 or EU; first window hour
  precipitation present at every point of every flight.
- **Cost.** Open-Meteo requests per briefing 3 → 1 (ECMWF, ICON, GFS → GFS);
  billed weight 878 → 414 (F1), 4,204 → 1,984 (F2).
- **Advisories.** 0 status changes on F1 and F2 (ICON on the same run both
  sides: D2 15Z, EU 12Z).
- **ICON surface vs Open-Meteo** (same run): T 2 m mean |Δ| 0.2–0.6 °C, wind
  0.4–0.6 kt, MSLP 0.1 hPa. Best match at lag 0 for every field (no time
  shift). GRIB ICON-EU precipitation matches Open-Meteo `icon_eu` hour by hour
  at the wettest points (6.61 vs 6.70 mm), so the de-accumulation is right.
  Three expected differences:
  - *Model on routes that leave D2.* F2 precipitation ×1.52, all inside the D2
    domain: Open-Meteo's `icon_seamless` serves D2 there, our slot is ICON-EU
    for the whole route (`_prepare_icon_eu`). The sounding was already ICON-EU,
    so surface and column now agree; D2's finer surface is lost on such routes.
  - *Cell selection.* Open-Meteo's default `cell_selection=land` picks the
    neighbouring land cell whose terrain matches the real elevation; we blend the
    4 surrounding cells bilinearly, as for the soundings. F1 pt7: visibility
    1,560 m (Open-Meteo `land`, a fogged valley cell) vs 32,340 m (Open-Meteo
    `nearest`) vs 32,642 m (ours).
  - *Model terrain.* Surface pressure up to −34 hPa (F1 pt4, Alps edge: 897 vs
    922 hPa) with 2 m T 1.5 °C lower: the blend sits on ≈ 200 m higher model
    terrain, the terrain the GRIB column and the #807 clip use. ECMWF has done
    this since before #912 (its `sp` diff is 0).
  Bilinear is kept en route for that consistency. For departure / arrival a
  terrain-matched cell may be better (valley fog, coastal fields): #924.
- **ICON level heights** (pmsl anchor vs Open-Meteo's levels, same run): mean
  −0.3 to +4.4 m, mean |Δ| ≤ 5.1 m, max 35.6 m at 500–850 hPa (F2).
- **Failure drill** (F4): `DRILL=icon` → fallback 20/20, `ecmwf:half` →
  10/20, empty `ECMWF_GRIB_DIR` → `not eligible (no_run)`, Open-Meteo first.
  Packs complete, nothing dropped, fallback calls counted in usage and
  `fetch_facts`.
- **ECMWF surface vs Open-Meteo, same run.** Open-Meteo `ecmwf_ifs025` (what
  briefings use) was still on 06Z hours after our 12Z, so the reference is
  Open-Meteo's 9 km `ecmwf_ifs` 12Z, via `compare_grib_primary.py
  --om-ecmwf-model ecmwf_ifs` (this process only). All five flights: **0
  advisory status changes**. T, Td, wind, gust, visibility, CAPE, sp,
  precipitation, freezing level identical (GRIB in both runs since before
  #912). The new GRIB fields: RH mean |Δ| 0.3–2.7 %, MSLP 0.01–0.21 hPa, total
  cover 2.6–9.0 %, low cover 2.6–6.5 %. Precipitation total ratio 1.00 on every
  flight; the rain / showers split 1.00 / 0.93 on F2, the only flight with real
  rain (×3.57 and ×1.22 elsewhere are on totals under 0.1 mm). The ratio of
  0.70 seen earlier on F2 was the 06Z-vs-12Z run mismatch, not the split.
  The 0.25° GRIB vs the 9 km reference adds some spread at the cloud maxima
  (84 % on one F2 point at a front), which is resolution, not error.
  Reading prod later: `ecmwf_ifs025` is 3-hourly (interpolated hourly by
  Open-Meteo) where our GRIB is hourly to 90 h, and on the 06Z / 18Z cycles
  prod's Open-Meteo ECMWF is a newer run than our 00/12Z ECPDS one; GRIB-primary
  now takes RH, MSLP, covers and the rain split from the same run as the
  sounding.

## 62. GFS briefing slot built from NOAA GRIB, Open-Meteo only as fallback (#913)

**Date:** 2026-10-24. **Part of** #910 (cut Open-Meteo usage). Same shape as
§61: a gated GFS slot makes no Open-Meteo request; `fill_grib_primary_gaps`
fetches Open-Meteo only for points GRIB left short and splices gaps only.
Mechanics: `fetch.md` "GRIB-primary slots" and "GFS enrichment".

**Decisions.**

- **Gate.** GFS is global, so no domain test: refused only when historical
  (replay rule still open for every GRIB-primary model), when the route takes
  the HRRR upgrade (`hrrr_route`: `WB_HRRR_ENABLED`, whole route in CONUS, a
  publishable HRRR run reaching the window end; that path stays exactly as
  #457 built it), and past the newest cycle's 384 h horizon (`out_of_range`).
- **Whole column from NOAA, all 28 Open-Meteo levels.** TMP, RH, UGRD, VGRD,
  HGT, VVEL, CLMR, ICMR. pgrb2.0p25 carries 20 of the 28 levels; 875, 825 …
  525 hPa are only in pgrb2b, so both are read into one cached blob per hour
  (~163 MB, measured on gfs.20261024/00z). Not chosen: the 20 pgrb2 levels
  only (≈ 30 % fewer bytes) because the 50 hPa spacing below 500 hPa would
  coarsen icing and cloud layers against what the slot carried until now.
  The plan is checked before downloading (every level, every mandatory
  variable) and the blob is all-or-nothing, so a column is never half GRIB.
- **Fill-only, per hour.** The sounding is written only on hours that have
  none (`only_empty`), the surface only into empty fields. On an Open-Meteo
  slot (gate refused) the old CLWMR/ICMR patch runs unchanged and nothing
  else moves.
- **Surface** from the same pgrb2 file (~14.5 MB per hour): 2 m TMP/DPT/RH,
  10 m wind, GUST, PRMSL, PRES, VIS, HGT of the 0 °C isotherm (MSL, as
  Open-Meteo's `freezing_level_height`), surface-based CAPE/CIN (what
  Open-Meteo served for GFS, `NWP_CAPE_TYPE["gfs"] = "sb"`), LFTX as
  `lifted_index_raw`, and the **instantaneous** LCDC/MCDC/HCDC/TCDC for the
  bulk covers. The cloud-diagnostics band machinery (§3, averaged windows,
  RH/condensate gate) is untouched.
- **Precipitation.** APCP and ACPCP are running totals since init (the .idx
  lists both the bucket and the 0-N total; the 0-N total is read). Per hour
  over the step window: `precipitation_mm` = ΔAPCP, `showers_mm` = ΔACPCP,
  `snowfall_cm` = ΔAPCP × CPOFP/100 × 0.7, `rain_mm` = (ΔAPCP − ΔACPCP) ×
  (1 − CPOFP/100), floored at 0. GFS has one frozen share for the column,
  so it is applied to the large-scale part rather than subtracting the whole
  snow amount, which would remove convective snow twice. ECMWF uses the same
  rule with its own Δsf/Δtp share since #958 (§74). The share is the step's
  instantaneous CPOFP applied to the whole window ending there, so past f120
  (3-hourly) a rain/snow transition inside the window is split by its end
  state. CPOFP's −50 fill (nothing falling *at the step*) falls back to the
  previous step's CPOFP, the window's start, then to the step's CSNOW
  category: a snow shower that ended before the step still fell in the
  window, and the step's dry CSNOW = 0 classed it as all rain (2026-10-28,
  GRIB-primary audit §1.4). No precipitation means 0 snow and 0 rain. The step
  before the first window hour is read too, so that hour has its amount.
- **None on a GRIB-primary GFS slot:** `precipitation_probability_pct` (as
  §61). `lifted_index_raw` is set (LFTX), unlike ECMWF / ICON.
- **Cache.** GFS TTL 24 h → 12 h and a 20 GiB default cap
  (`WB_GRIB_CACHE_CAP_GB_GFS`), the run pinned while it is read: ~177 MB per
  forecast hour where the CLWMR patch was ~2 MB. Precache still fetches only
  the cloud-diagnostic messages, not soundings. Owner choices (2026-10-25):
  keep all 28 levels, 12 h TTL, 20 GiB cap.
- **Download volume.** Per briefing on a cold cache: (window hours + 1) ×
  ~177 MB, e.g. ~1.2 GB for a 6 h window. Hours are shared across briefings
  on the same run (route-independent blobs), so a cycle's volume is bounded
  by the distinct forecast hours requested: ~0.18 GB per hour asked for by
  any briefing (all 121 hourly steps to f120 would be ~21 GB, more than the
  cap, which then evicts older unpinned runs first). NOAA S3 egress is free; the
  cost is wall time and disk writes, measured on the Mac before landing.

**What changes in values.** On GRIB-primary GFS slots: the whole sounding and
every surface field now come from NOAA's GFS 0.25° instead of Open-Meteo's
`gfs_seamless` (GFS 0.25° blended with GFS 0.11° / HRRR where available);
bilinear from the four surrounding cells instead of Open-Meteo's
terrain-matched land cell (the §61 cell-selection difference applies). Hours
between native 3-hourly steps past f120 are linearly interpolated, as for
ECMWF / ICON.

**Measured.** In the sandbox, live NOAA f011/f012 decoded at 7 points:
sounding 3.6 s, surface 0.5 s; values sane (CIN negative, CPOFP zero packed
as −6e-6). The advisory replay diff (`scripts/compare_grib_primary.py --off
ecmwf,icon --on 1`, so only GFS differs) and the daily pack compare with
sounding levels (`scripts/compare_pack_surface_openmeteo.py --levels
850,700,500`, Open-Meteo `ncep_gfs025` same run) are **pending on the Mac**
(Open-Meteo is not reachable from the sandbox).

## 63. ICON map and alternates snapshots from DWD pressure-level GRIB (#914)

**Date:** 2026-10-24. **Part of** #910 (cut Open-Meteo usage). Mechanics:
`metar-taf-accuracy.md` "GRIB-primary ICON and GFS snapshots".

The ICON forecast-map rows (619 watchlist airports, twice a day) and the ICON
alternates rows were Open-Meteo requests with the full variable set, ~1.3M +
~0.55M billed calls per 30 days across GFS and ICON. ICON now builds them from
ICON-EU GRIB; Open-Meteo only for airports GRIB left short.

**Decisions (owner, 2026-10-24).**

- **Isobaric files, not the model-level column.** The map's ICON sounding was
  Open-Meteo's isobaric ICON, so DWD's own isobaric product is the closest
  replacement, at ~1 MB a file instead of the ~189 MB/h column the briefing
  interpolates (§61). Briefing and map ICON soundings therefore keep coming
  from different products, as they did before.
- **1000-200 hPa, t / relhum / u / v / fi, no omega.** The lite sounding's DD
  cloud layers need the low levels, CAPE/EL needs ~200 hPa, nothing it computes
  reads above or uses vertical motion. Open-Meteo gave 19 levels to 30 hPa.
  Heights come from `fi` (delivered geopotential), with `pmsl` as the
  reconstruction datum only where a level lacks it.
- **Surface from the #912 ICON decoders, bilinear.** Same cell rule as the
  GRIB-primary briefing slot (§61), so the map's ICON surface and the
  briefing's ICON-EU surface now agree; Open-Meteo's land-cell selection
  (#924) and its D2 blend are gone from the map's ICON column too.
- **Precipitation as an hourly rate.** Past +78 h ICON-EU is 3-hourly; the
  row records the step's mean hourly rate with `precip_period_h = 1`, as
  Open-Meteo's ICON did, not the 3 h total the ECMWF rows store: scoring and
  the airport profile read the column as hourly (#415), so a total would read
  as three times the rain.
- **Per-airport fallback** (owner call 6), same coverage rule as §61 plus a
  minimum of 8 levels. Not chosen: a whole-model fallback. Step 0 (a sample
  hour equal to the init hour, every 06/12/18Z run on the map grid) is
  covered without precipitation: accumulation is 0 at init, so the row
  records None rather than a made-up 0. Requiring it would send every airport
  to Open-Meteo at full price. The gust is None there too: `vmax_10m` is the
  maximum since the previous output step, which step 0 doesn't have, and
  ICON-D2 publishes 0 (mini test 2026-10-25: 0 kt against Open-Meteo's
  39–45 kt).
- **No interim Open-Meteo trims.** A one-day alternates window saves nothing
  (Open-Meteo bills up to 14 days as one); a reduced GFS level set would change
  GFS soundings twice in a few weeks.

**What changes in values.** ICON map and alternates rows only: soundings from
DWD isobaric ICON-EU instead of Open-Meteo's blend (fewer, coarser upper
levels; 875/825/775 hPa added), surface from ICON-EU bilinear. GFS and ECMWF
rows untouched.

**Measured** (2026-10-25, MacBook, ICON 00Z, `scripts/compare_grib_snapshots.py
--limit 100`: 4 days, 2,500 point-hours, same init both sides).

- **Cost.** Billed weight 1,340 → 13; 99/100 airports from GRIB, the one
  fallback outside the grid. Build 96 s (GRIB) vs 12 s (Open-Meteo).
- **DWD names.** 2,370/2,370 files for 25 steps, 0 failures: the level list
  and variable names are right.
- **Flight category: 85.6 % identical** (2,139/2,500). GRIB minus Open-Meteo,
  in categories: −2: 4, −1: 124, +1: 213, +2: 19, +3: 1, so the GRIB column
  reads one or more categories *more VFR* about 1.9× as often as less.
  Visibility bias +349 m (mean |Δ| 1.5 km; worst LFST 10.4 → 38.6 km, LFPN
  9.8 → 35.5 km, one reverse LFBA 39.6 → 13.5 km): the bilinear ICON-EU cell
  against Open-Meteo's land cell and D2 blend, the same visibility effect §61
  measured (#924). Ceiling bias −221 ft (mean |Δ| 1,027 ft, n = 1,595, 113
  one-sided), the worst GRIB lower (LFMY 38,667 → 4,548 ft).
- **Other fields** mean |Δ|: wind 0.62 kt, gust 1.03 kt (max 12.8), T 2 m
  0.30 °C, freezing level 177 ft (max 4,435 ft), precipitation 0.04 mm/h.
- **Full map cycle** (619 airports, 2 decode workers): 608 from GRIB in
  288 s, 11 to the fallback in 1 Open-Meteo call. The 11 are outside ICON-EU
  (Azores, Saint-Pierre, Svalbard, north of 70.5°N), so one call per cycle is
  the floor. Cycle 452 s, peak RSS 1.7 GB, icon-eu cache +2.46 GB.
- **Drill** `icon` → 0/9 from GRIB, `icon:half` → 4/9, `WB_GRIB_SNAPSHOTS=0`
  → Open-Meteo first; no alternates rows lost.
- **Alternates** cold 12–96 s (96 s on a contended link), warm 6–7 s, against
  one Open-Meteo request before.

**Open owner call:** ~14 % of map point-hours change colour, leaning VFR.
Whether that is the more accurate column is answerable from this pipeline's
own METAR scoring (ICON category hit rate and optimistic bias, before vs
after the switch), not from the side-by-side.

## 64. ICON-D2 for the short-range ICON map and alternates rows (#928)

**Date:** 2026-10-25. **Part of** #910. Follow-up to §63, deploys with it.
Mechanics: `metar-taf-accuracy.md` "GRIB-primary ICON and GFS snapshots".

Before #914 the ICON rows came from Open-Meteo `/v1/dwd-icon` with no
`models=`, i.e. `icon_seamless`, which serves ICON-D2 (2.2 km) inside the D2
domain for about 48 h. §63 built every row from ICON-EU (7 km), so on its own
it silently moved ~88 % of short-range map rows from D2 to EU: category
agreement 73.9 % inside D2 within 48 h against 92.6 % beyond (owner analysis,
2026-10-25 00Z, 100 airports). This puts D2 back where Open-Meteo had it.

**Decisions.**

- **Per airport, per hour: D2, then EU, then Open-Meteo.** An airport inside
  the D2 domain (bbox plus the product's validity mask, every cell within
  5 NM carrying data) takes D2 for the hours of the D2 run's 48 h; a D2 hour
  short of the coverage rule (§63) takes ICON-EU, then Open-Meteo. Not the
  briefing's all-or-nothing route gate (§61): a map row is one point.
- ~~**The D2 run of the ICON-EU init.**~~ Reversed by §68 (#936): D2 rows
  now come from the newest published D2 run, under its own init.
- **D2's isobaric product: 1000, 975, 950, 850, 700, 600, 500, 400, 300,
  250, 200 hPa,** `t / relhum / u / v / fi`. Coarser than §63's EU set
  between 950 and 700 hPa (no 925/900/875/825/800/775). Model levels would be
  ~10× the bytes; revisit only if the comparison shows the lite sounding's
  low cloud suffering.
- **D2's own cloud diagnostics** (`ceiling`, `clcl/m/h/t`, `cape_ml`,
  `cin_ml`) give a D2 row its cover, ceiling and CAPE, as on the briefing's
  D2 slot. D2 has no parameterized convection, so `nwp_conv_*` stay empty on
  D2 rows, as on the briefing.
- **Switch:** `WB_GRIB_SNAPSHOTS_D2=0` builds every ICON row from EU (§63
  behaviour), for comparison or to roll back the D2 part alone.

**To measure** (mini): `compare_grib_snapshots.py` against `icon_seamless`,
category agreement inside D2 ≤ 48 h back to ~90 %+; disk, downloads and wall
time of the cycle; DWD 404 count; a spot-check that the coarser D2 profile
does not shift the Richardson CAT tiers (thickness-scaled, §28) against EU;
and the same for icing and the boundary-layer / mixed-layer outputs, which see
one ~150 hPa layer (850 only between 950 and 700) on D2 rows against 25–50 hPa
layers on EU rows, so one airport could read differently by source.

## 65. GFS map and alternates snapshots from NOAA GRIB (#914)

**Date:** 2026-10-25. **Part of** #910; the GFS half of §63. Mechanics:
`metar-taf-accuracy.md` "GRIB-primary ICON and GFS snapshots" (GFS section).

GFS map rows (619 airports, 6 days) and GFS alternates rows were Open-Meteo
requests with 28 pressure levels. They now come from #913's NOAA reader
(`read_gfs_grib_points`), Open-Meteo only for airports GRIB left short, under
the same coverage rule, switch and drill as ICON (§63).

**Decisions.**

- **The same 28 levels as Open-Meteo's GFS (1000-150 hPa, pgrb2 + pgrb2b),
  `TMP / RH / UGRD / VGRD / HGT` only, no `VVEL`, no condensates**
  (`gfs_sounding_levels()`, `GFS_SNAPSHOT_VARIABLES`). No omega or
  condensates for the same reason as ICON (the lite sounding reads no vertical
  motion). ~102 MB per hour against ~144 MB for the briefing's 8-variable
  column (gfs.20261025/00z f024).
  **Owner (2026-10-25):** keep all 28 levels, pgrb2b included, for the 25 hPa
  spacing between 875 and 525 hPa the flying cross-sections need. Rejected:
  the 19 pgrb2 levels to 200 hPa (~70 MB per hour, ~30 % fewer bytes, 50 hPa
  spacing through the cruise band).
- **Cached apart from the briefing's column** (`GFS_SOUNDING_V1_V…`), so the
  5-variable blob can never stand in for the briefing's 8-variable one. The
  surface blob is the briefing's own.
- **Predecessor of every hour** (`every_previous_step`): map hours are 3 h
  apart, so each needs its own f−1 (f−3 past f120) surface for the hourly
  precipitation rate, stored with `precip_period_h = 1` as for ICON.
- **Surface from #913's decoders**, bilinear; cover and CAPE from GFS's own
  TCDC/CAPE, as Open-Meteo's GFS gave them; cloud diagnostics attach for the
  ceiling and convective columns only.
- `WB_GRIB_SNAPSHOTS=icon` rolls GFS back alone.

**To measure** (mini): the side-by-side for GFS (category agreement,
sounding-derived fields, and how far CAT / icing layer counts and tiers move
from the Open-Meteo rows on the same levels), bytes per cycle (~28 sounding
hours × 102 MB + ~56 surface steps × 13 MB ≈ 3.6 GB cold), wall time.



## 66. No ICON past ICON-EU's horizon or domain: no ICON global from Open-Meteo

**Date:** 2026-10-25. **Part of** #910.

A briefing whose flight window ends past the newest publishable ICON-EU run's
horizon (120 h from a main cycle) has no ICON slot. Before, the GRIB-primary
gate refused it (`out_of_range`) and the slot came from Open-Meteo's
`/v1/dwd-icon`, which past ICON-EU serves ICON global (~13 km, 19 levels, out
to ~7.5 days), unenriched.

**Decisions.**

- **ICON means ICON-EU (or D2) in briefings**, as in the map rows (§60, §63).
  ICON global is a different, coarser model; at day 5+ ECMWF and GFS from GRIB
  carry the briefing. **Owner (2026-10-25):** don't go beyond 5 days on
  Open-Meteo, focus on ICON-EU.
- **One gate, the live-horizon one** (`run_fetch`): ICON's horizon is the
  earlier of Open-Meteo's `data_end` and `icon_eu_horizon_end(as_of_time)`, so
  the skip is the ordinary `MODEL_SKIPPED_HORIZON` notice, with or without GRIB
  enrichment. `max_days` stays 7 (the coarse days-out gate).
- **Same for the domain:** a route with any point outside ICON-EU's box
  (29.5-70.5°N, 23.5°W-62.5°E; `route_in_icon_eu_domain`, all-or-nothing) has
  no ICON slot (`MODEL_SKIPPED_REGION`), where it used to get Open-Meteo's
  blend, ICON global outside the box (e.g. EGLL-GCLP, the Gulf, Svalbard).
  **Owner (2026-10-25):** skip ICON outside the ICON-EU domain too. Not
  chosen: an ICON-EU slot for the in-domain points only (models are
  all-or-nothing per route). North-American routes were already skipped by
  region.
- **Historical briefings unchanged:** DWD keeps no old runs, so replays stay on
  Open-Meteo as before.
- Inside the horizon nothing changes: the GRIB-primary fallback still fills
  short points from Open-Meteo, which serves ICON-EU / D2 there.

## 67. The fetch span reaches the hour after the arrival (#925)

**Date:** 2026-10-25. **Part of** #910 (follow-up to §61).

A briefing's fetch covers whole UTC days, `start_date` (departure date) to
`end_date`. `end_date` was the date of `departure + ceil(duration)`, so an
arrival in the last hour before midnight (21:40Z + 2 h = 23:40Z) got a span
ending at 23Z: the hour after the arrival, 00Z next day, was fetched by no
model, and `at_time(23:40Z)` read 23Z (40 min away) instead of 00Z (20 min).
This predates GRIB-primary; §61 made it visible as a needless Open-Meteo
fallback, which 78eb7832 clipped.

**Decisions.**

- **`end_date` = the date of the window's last hour**, `ceil(departure +
  ceil(duration))` (`primary.fetch_end_date`, the upper bound of
  `required_hours`). The same span feeds every model: Open-Meteo slots, the
  GRIB-primary skeleton and its fallback. Only an arrival in (23:00Z,
  24:00Z) gains a day; every other flight fetches the same span as before.
- **The time-scan confirm window uses the same end** (`window_end_hour`), so a
  candidate arriving 23:40Z pulls next-day Open-Meteo hours too.
- **Cost:** none on Open-Meteo (a 2-day span bills the same as 1 day up to
  14 days; checked with `request_weight` on every model's real parameter
  set). GRIB already decoded the 00Z step (contiguous window / ECMWF ±3 h).
- **Kept:** the §61 clip in `fill_grib_primary_gaps`, as a guard; the
  live-horizon skip still compares against `departure + ceil(duration)`.
- **Grades:** only arrivals in that last hour change, and only at the
  arrival-end points, which now read the nearer 00Z hour.

**Measured.** Unit tests only (span at 23:00 / 23:40 / 00:20 arrivals; a
`run_fetch` whose skeleton holds 00Z for a 23:40Z arrival). The advisory
replay diff is **pending on the Mac**: brief one flight arriving 23:xxZ on
main and on this change (`scripts/compare_grib_primary.py <id> --side on`
from each checkout) and compare; a daytime flight should diff empty.

## 68. ICON-D2 map and alternates rows from the newest D2 run, under its own init (#936)

**Date:** 2026-10-25. **Part of** #910. Reverses §64's "D2 run of the ICON-EU
init". Mechanics: `metar-taf-accuracy.md` "GRIB-primary ICON and GFS
snapshots"; cycle selection: `src/weatherbrief/tasks/snapshot_runs.py`.

§64 shipped with map category agreement against Open-Meteo `icon_seamless`
inside D2 ≤ 48 h of 74.6 % (550/737; elsewhere 92.1 %), mini, ICON init 06Z,
2026-10-25. `icon_seamless` serves the newest D2 run, up to 3 h newer than the
EU init (D2 runs every 3 h and publishes ~1 h sooner), and at short range a
3 h newer run moves low cloud and visibility a lot, which is where the
disagreements were (visibility mean |Δ| 1.23 km, ceiling sentinel flips). The
run is the likely main cause; the coarser D2 isobaric profile a smaller one.

**Decisions.**

- **The newest published D2 run** (`icon_d2_run`): from the EU init up to
  strictly less than 12 h after it, past D2's 2 h publication delay and on DWD
  (the run-finder's probe, `probe_icon_run`: f000 and the run's last hour
  towards the planned valid times, so a map cycle needs the run through
  its 48 h and an alternates search through the ETA hour). Nothing newer → the D2 run of the EU
  init, as §64. A step the chosen run still lacks falls to ICON-EU (§64's
  chain). In the 07Z/19Z map cycle this is the EU init + 3 h; an alternates
  search later in the day can read a D2 run 6 or 9 h past the Open-Meteo EU
  init, which is also the run the flight warm's D2 pass downloaded. A
  published run is memoised per process; a run (and last hour) not yet on
  DWD is not asked again for 10 min, so a DWD outage costs each flight's
  search no HEADs past the first.
- **D2 rows carry the D2 run's init** (option (a) of the issue), over keeping
  the EU init label (b): `model_init_time` stays true for every row, so
  scoring and `days_out` are by the run that made the forecast. Cost: one
  ICON cycle now holds two inits. Readers that took "the newest init" per
  model (forecast map, snapshot artifact export, historical map) now take the
  newest **cycle**: per model, runs within `CYCLE_RUN_SPREAD` (ICON 12 h; other
  models exact) of the newest, and per airport-hour the freshest of those. The
  12 h spread is below the 12 h between map cycles, so a previous cycle's row
  only shows where the newest cycle has none for that airport-hour.
  `model_init_times` on the map is the newest run (D2's inside 48 h). Airport
  profile, scoring, gust verification and the ingest dedupe already work per
  row and needed no change.
- **The 12 h bound** keeps the newest-cycle rule and the artifact freshness
  check (`find_ingestable_artifact`, 07Z expects 00Z) unambiguous: a D2 run
  from the previous cycle is always older than the next cycle's EU init.
- **Switch:** `WB_GRIB_SNAPSHOTS_D2_RUN=eu` reads the D2 run of the EU init
  (§64), for comparison or rollback; `WB_GRIB_SNAPSHOTS_D2=0` still turns D2
  off.
- **Not changed:** the D2 isobaric profile (11 levels). If agreement stays
  well short of ~90 % with the newest run, split the disagreements by input
  (ceiling, visibility, cover) before adding levels.

**To measure** (mini, Mac test plan): `scripts/compare_grib_snapshots.py
--model icon --limit 100` builds GRIB with the newest D2 run and with the D2
run of the EU init on the same cycle and prints both category lines against
`icon_seamless`, the D2 run each used and the GRIB bytes downloaded. Target
~90 % inside D2 ≤ 48 h; elsewhere (92.1 %) and GFS (91.9 %) unchanged; no new
Open-Meteo calls; D2 bytes per cycle (cold §64 cycle: ~1.9 GB of ~9.4 GB).

## 69. Frost at departure: a v1 heuristic, informational, never in the grade (#949)

**Date:** 2026-10-27. Code: `analysis/frost.py` (collects the night),
`analysis/advisories/frost.py` (grades it). Advisory table row:
`advisories.md` "Frost at Departure".

**Physics.** Hoar frost forms when a surface is at or below 0 °C *and* at or
below the frost point of the air, so vapour deposits as ice. On a clear, calm
night a thin aircraft skin radiates and cools about 2-5 °C below the 2 m air
temperature, which is why frost appears with the screen temperature still at
+2/+3 °C and why de-icing guidance uses about +3 °C. The ingredients are cold,
radiative cooling (little cloud, light wind: wind mixes and keeps the skin near
air temperature) and moisture (small T - Td; very dry air deposits little,
and a dewpoint well above 0 °C gives dew rather than frost). It persists until
the sun has been on the wing for a while.

**Decisions.**

- **Hourly 2 m fields, no minimum-temperature formula.** Craddock & Pritchard
  (Met Office, 1951: Tmin = 0.316·T + 0.548·Td - 1.24 + K) predicts the night
  minimum from evening values; we have each model's hourly T2m, so it is
  rejected as obsolete here.
- **Departure airport only, the night before.** Window: from the previous
  sunset, or departure - 12 h if later, to the departure. Only departures
  between sunset and sunrise + `clear_after_sunrise_min` (90 min) are
  assessed; any other departure is GREEN with no text. Arrival overnight is out
  of scope for v1.
- **Radiative hour** = T2m ≤ `t_max_c` (+3 °C), total cloud < `cloud_max_pct`
  (30 %), 10 m wind < `wind_max_kt` (5 kt), T - Td ≤ `spread_max_c` (5 °C) and
  Td ≤ `td_max_c` (+1 °C). Total cloud, not low/mid separately, in v1: every
  model carries it.
- **Grades per model, standard MAJORITY/WORST aggregation (model-dependent,
  unlike sun's `"all"`).** AMBER "frost likely" with ≥ `min_radiative_hours`
  (2) radiative hours. GREEN "frost possible" with one radiative hour, or T2m
  ≤ 0 °C with T - Td within the spread limit (ground frost without the
  radiative boost). Otherwise GREEN, naming the night minimum and, when it was
  cold enough, the missing ingredient (cloudy / windy / dry air / dew). Never
  RED.
- **Never graded off a clamped hour.** An hour counts only when the model
  carries a T2m for it. A model needs ≥ 3 valued hours in the window, the last
  within 1 h of departure, else UNAVAILABLE. Today ECMWF, ICON and GFS are
  GRIB-primary and decode only the flight window (`compute_flight_window_hours`
  from `floor(departure)`), so they are UNAVAILABLE on frost; UKMO and
  Météo-France come from Open-Meteo from 00Z of the departure date and are
  graded on the part of the night they have (the detail says "night seen from
  00Z only"). The pre-dawn minimum is inside that span; the evening is not.
  Extending the GRIB decode back to the previous sunset at the departure point
  was not done here: it adds per-hour ICON and GFS downloads, and a same-morning
  briefing's previous evening predates the latest run's init.
- **Not in the grade.** The catalog entry carries `affects_grade=False`; the
  assessment, its reason, the per-model reasons and the "anything graded?"
  test skip it, and the digest context labels the line "(informational, not
  part of the grade)" with a briefer rule to keep it out of the assessment.
  Sun's AMBER still counts (it predates the flag); only frost is excluded.
  The flights-list RED/AMBER chips still show it, like sun.

**v2 (not done):** model skin temperature (ECMWF `skt` from the a1 surface
stream, ICON `T_G`) and a proper frost-point test instead of the T2m offset.

## 70. The map cycle's GFS and ICON-EU runs come from their GRIB source, not Open-Meteo's metadata

**Date:** 2026-10-28. **Part of** #910 (away from Open-Meteo). Code:
`select_grib_snapshot_init` / `_snapshot_init_time` in
`src/weatherbrief/tasks/standalone_verification.py`, `probe_gfs_run` in
`fetch/grib/grib_fetch.py`.

Since §63/§65 the GFS and ICON snapshot **values** come from GRIB, but the
**run** was still Open-Meteo's `last_init_time`. Open-Meteo republishes GFS
late: at 18:43Z on 2026-10-28 it still showed 06z, while NOAA had the 12z run
on AWS from ~16:40Z. So the 19Z map carried GFS 06z (already known: "the 19Z
artifact has ecmwf/icon at 12Z but gfs still at 06Z"), and the compute node's
06/18Z prefetch could not know which run the cycle would ask for (it skipped
GFS that evening).

**Decisions.**

- **The newest run published on its GRIB source** through the map's last
  valid time (`_planned_valid_times`): past the model's publication delay (GFS
  5 h, ICON-EU 3 h), a horizon that reaches that time (rules out ICON-EU's
  short 03/09/15/21z runs for the 4-day map), and both f000 and that last step
  answering a HEAD (NOAA and DWD upload a run step by step). GFS gained the
  last-step probe `probe_gfs_run` (ICON's `probe_icon_run` already had it).
  In practice: 07Z cycle → GFS 00z, ICON-EU 00z; 19Z → GFS 12z (was 06z),
  ICON-EU 12z (unchanged).
- **ICON-D2** keeps §68 (newest D2 run within 12 h of the ICON-EU run), now
  anchored on the GRIB-chosen EU run.
- **Fallback:** no qualifying run (source down) → Open-Meteo's init, logged
  as `GRIB run selection <model>: … using Open-Meteo's init`. `WB_GRIB_SNAPSHOTS=0`
  keeps Open-Meteo's init too (the Open-Meteo snapshot path).
- **Known edge:** the airports GRIB cannot cover (ICON-EU's ~11 out-of-domain
  airports) still take Open-Meteo values, stamped with the GRIB run's init;
  when Open-Meteo lags, those rows are its older run under the newer label.
  Accepted: ~2 % of ICON rows, and §66 already treats them as the fringe.
- **Not changed:** ECMWF (`_select_ecmwf_grib_run`, local GRIB but still
  required to be no older than Open-Meteo's init; lifted by §76), the briefing run finders
  (their f000-only GFS check stays: a briefing window rarely reaches f144).

**To measure:** the 19Z artifact's GFS `model_init_time` is 12z; the node's
18:15Z prefetch log shows `Prefetch: warming gfs (init … 12:00…)` and the
19:15Z cycle downloads no GFS.

## 71. ICON-D2 map and alternates rows grade convection on D2's explicit storm fields (#953)

**Date:** 2026-10-28. Applies §19 to the snapshot rows of §64/§68.
Mechanics: `metar-taf-accuracy.md` "GRIB-primary ICON and GFS snapshots".

Since #928 the D2 snapshot rows fetched only D2's cloud diagnostics. With no
explicit payload on the hour, the sounding pass took the parameterized
`assess_convective_nwp`, which reads D2's structurally absent scheme fields as
a quiet scheme: every D2 row stored `nwp_conv_method="nwp"`,
`nwp_conv_risk="none"`, the exact failure §19 rule 5 guards against in
briefings. (The GRIB-primary audit's §1.6 described this as a CAPE fallback;
it was a false NONE.) Effect: ICON's NWP-track convective verification
(`risk_source="nwp"`) scored those rows as forecasting no convection. Map
display, briefings and the thermo track were not affected.

**Decisions.**

- **Same fields, files and payload as a D2 briefing hour.** The D2 cloud-diag
  fetch (`fetch_icon_cloud_diag(variant=ICON_D2)`, its download half and its
  cold-step check, so the flight warm and the node prefetch cover them too)
  also caches the five storm-field blobs under the briefing's keys
  (`icon_d2_explicit_conv_var_paths`) and decodes them as corridor extrema
  with the default 10 NM radius around each airport: "a storm near the
  airport" means what it means along a route. The payload is built by the
  briefing's own builder (`build_icon_d2_explicit_step`), so completeness
  flags and the always-attach rule cannot drift.
- **Always attached on a D2 point**, a failed download or decode included:
  then `detection_complete=False`, the row's native grade is NULL
  (`nwp_conv_method` NULL) and verification's `graded` source falls back to
  thermo, never a false NONE.
- **The echo top is built, from the previous step's echo-top file** (the
  issue's first option, over leaving `echo_top_complete=False`). Three of an
  hour's four quarter-hour windows live in f(H−1), and map sample hours are
  not contiguous, so each sampled step also fetches f(H−1)'s `echotop` file
  alone (not the other four). The issue's premise that the echo top never
  changes the grade is wrong: it feeds the §19 bright-band gate, which drops
  an uncorroborated ≥ 45 dBZ fire to NONE when the echo top sits under 10,000
  ft above the freezing level, and an unevaluable gate never fires. Without
  it, D2 rows would grade melting-layer bright bands MODERATE where the same
  hour in a briefing reads NONE. `top_ft` stays None as in briefings.
- **Cost:** six more D2 files per sampled D2 step (the five storm fields and
  the previous step's echo top), the briefing's own blobs, shared through the
  cache with D2 briefings and the flight warm.
- **Rows written before this** keep their false `nwp_conv_risk="none"`, about
  25,000 rows in nine ICON runs: 10-25 12Z, 10-26 03Z and 15Z, 10-27 03Z and
  18Z, 10-28 03Z and 15Z, 10-29 03Z and 15Z. They are not rewritten; scoring
  excludes them (`ICON_D2_FALSE_NATIVE_RUNS` in `convective_verification.py`):
  their native verdict and method read NULL, so `nwp` drops them, `graded`
  falls back to thermo and `thermo` is unchanged. A run's whole verdict goes,
  because dropping only its `none` rows would keep its hits and false alarms
  and lose its correct negatives. The 10-25 12Z run also holds genuine ICON-EU
  rows: D2 had no init of its own until #936, and they go with it. Later D2
  runs have their own init, and a D2 row with a native grade reads
  `nwp_conv_method="nwp_explicit"`.

## 72. UKMO slot is Met Office UKV 2 km from AWS, skipped outside UKV (#937)

**Date:** 2026-10-25. **Part of** #910. Mechanics: `fetch.md` "UKV slot";
code `fetch/grib/ukv.py` (schedule, sampling, conversions) and
`fetch/grib/nc_range.py` (remote NetCDF chunk reader).

Until now the UKMO slot came from Open-Meteo's `ukmo_seamless`: UKV inside
its box, the 10 km global model outside and past UKV's horizon, with no
marker of the seam. The slot was gated on the route touching GB.

**Decisions.**

- **UKMO means UKV.** Source: the Met Office bucket on AWS Open Data,
  `uk-deterministic-2km/` (NetCDF, one file per run, step and parameter).
  Gate (`_ukmo_skip_reason`): the whole route inside the UKV box with a
  10 km inset (`route_in_ukv_domain`, all-or-nothing, as §66 for ICON-EU),
  a published run reaching the window end, not historical. Outside the box
  the slot is skipped as a region skip (`MODEL_SKIPPED_REGION`, in every
  mode); past the horizon as a horizon skip (`ukv_horizon_end`). The GB
  overflight gate is gone: LFPG-EDDF now gets UKMO, EGLL-LEMD does not.
- **No Open-Meteo fallback** (`NO_FALLBACK_MODELS`). A point UKV leaves
  short drops the whole slot (`GribOnlyIncomplete`, reported as `no_data`)
  rather than splicing in `ukmo_seamless`, which would mix the global model
  back in. The time scan does not extend UKMO by an Open-Meteo adjacent day
  either. Historical briefings stay on Open-Meteo until the replay rule is
  decided for every GRIB-primary model, but the domain skip applies to them
  too: **a replay whose route leaves the UKV box now has no UKMO**, where
  before any route touching GB got `ukmo_seamless`. Kept on purpose, so a
  replay shows the same model set a live briefing of that route would.
- **Run choice.** Runs are hourly: 03/15Z reach +120 h, 00/06/09/12/18/21Z
  +54 h, the others +12 h; hourly steps to +54 h, then 3-hourly. The newest
  published run (6 h 30 min delay, measured 2026-10-24) that starts before
  the first window hour and reaches the last one, so a near flight reads a
  +12 h run and a 3-day flight the 03/15Z one. A run is used only when the
  listing shows every required file for every step; up to three runs are
  tried. All-or-nothing per slot on the required fields (sounding, height
  cloud, orography, screen T, MSLP, 10 m wind, precipitation, total cloud);
  an optional field that fails to read is lost on its own.
- **Sounding**, 20 pressure levels (1000-150 hPa, Open-Meteo's set): T, RH,
  geopotential height, wind from speed and direction. Winds are true-north
  (checked against GFS at 500 hPa: UKV minus GFS +1° at 10-11°E, -1° at
  14°W, where grid-relative winds would show about ±10°). Bilinear from the
  four 2 km cells. Speed and direction are blended as a vector (u, v per
  corner, `_blend_wind`), never as scalars, so corners at 350° and 010° give
  000°, not 180° (PR #943 review).
- **Omega from the Met Office global model.** UKV publishes no vertical
  velocity; `upward_air_velocity` comes from `global-deterministic-10km/`
  (newest global run not newer than the UKV run, time-interpolated) and is
  converted with the shared dry-air `w_to_omega_pa_s` (ρ from T only).
  The owner's comment asked for ρ from T and RH; the moisture term changes
  ρ by at most ~0.7 % (saturated at 1000 hPa, 15 °C), and the shared
  converter keeps UKMO comparable with ICON and Open-Meteo w.
  A missing global step leaves omega empty for that hour, not the slot.
- **Per-level cloud from UKV's own cloud fraction on height levels**
  (33 levels, 5-6000 m **above ground**; AGL checked on real data: height-level
  temperature matches the pressure-level profile to 0.07 K over the Alps read
  as AGL, 15 K read as MSL). Each pressure level gets the fraction at its
  height above the UKV orography. Above 6000 m AGL there is no value, so
  `cloud_area_fraction_pct` is empty there and the layer logic falls back to
  RH as for any level without it.
- **Ceiling** = the lowest height where cloud fraction reaches 50 % (the
  app's BKN threshold), linearly between levels. UKV's own
  "cloud base where cover ≥ 2.5 oktas" is a SCT threshold, so it goes to
  `low.base_ft`, not the ceiling.
- **Surface:** screen T/Td/RH, MSLP, surface pressure, 10 m wind, hourly max
  gust, visibility, total/low/mid/high cover, freezing level (AGL + UKV
  orography → MSL, §21), CAPE = most-unstable below 500 hPa
  (`NWP_CAPE_TYPE["ukmo"] = "mu"`). Precipitation, rain and snowfall are the
  period accumulations (1 h, 3 h past +54 h) as per-hour rates, snow ×0.7
  cm/mm water. `convective_scheme_absent` is set (UKV is convection
  permitting).
- **Not carried:** CIN (UKV publishes none; Open-Meteo served one),
  `lifted_index_raw` and precipitation probability (Open-Meteo had neither
  for UKMO), condensate, cloud above 6 km AGL. UKV's lightning and hail
  files (to +54 h) are left for a follow-up.
- **Transfer.** Files are read by HTTP range: header and tail, the chunk
  index walked directly, then only the 128×128 tiles under the route. A
  3-step EGTK-LFPG read is ~2300 requests and ~33 MB (99 s from the cloud
  sandbox at ~250 ms per request; the droplet is much closer to eu-west-2).
  Tiles are cached under `.cache/grib/ukv/` (12 h TTL, 2 GiB cap, daily
  purge), with each file's level coordinate beside them so the level check
  also runs on a cache hit. All briefings share one pair of pools, so at
  most 32 UKV requests are in flight from a process. AWS Open Data egress
  is free.
- **Freshness:** `ukmo:ukv` replaces `ukmo:openmeteo` (hourly cycles,
  readiness from the bucket listing's LastModified of each run's last
  step). Hourly markers may make more packs eligible for a refresh than the
  old 4-cycle Open-Meteo marker did.
- **Switch.** The single switch is `WB_GRIB_PRIMARY`. A rollback value that
  leaves out `ukmo` (e.g. `=ecmwf,icon,gfs`) sends UKMO back to
  `ukmo_seamless` on Open-Meteo, inside the UKV box and horizon only (the
  new skips apply either way).

**Measured.** Sandbox, live bucket, run 2026-10-25 09Z, EGTK-LFPG at
2026-10-26 09Z: gate passed, every point covered, analysis and advisories run
on the UKV slot alone (LLWS red on a 38-43 kt jet at 600-900 m over a 7 kt
surface wind ahead of moderate rain, ceiling 773 ft at EGTK; values checked
against the raw files). The before/after advisory replay diff needs
Open-Meteo, so it is **pending on the Mac**: `scripts/compare_grib_primary.py
<id> --off ecmwf,icon,gfs --on 1` on a few UK, Channel and N-France flights;
the UKMO slot should differ only where `ukmo_seamless` was not UKV, plus
ceiling/cloud from the new rule.
## 73. Météo-France slot from AROME GRIB only: no slot, and no Open-Meteo, outside AROME (#940)

**Date:** 2026-10-25. **Part of** #910. Mechanics: `weather-engine-specs.md`
§ "Météo-France AROME" and section E.

The `meteofrance` slot came from Open-Meteo's `meteofrance_seamless` (AROME
inside its footprint, ARPEGE outside, an unmarked seam), with AROME condensate
patched on when `WB_AROME_ENABLED` was set (#529). It was the last mainstream
slot still billed on Open-Meteo.

**Display name (2026-11-19).** The slot is shown as **AROME** everywhere (and
the `ukmo` slot as **UKV**); the key `meteofrance` is unchanged. See
`fetch.md` "Slot key vs displayed name".

**Decisions.**

- **The slot is AROME 0.025° from the Météo-France mirror, or nothing.** Whole
  column from IP1 (t, r, z, u, v) + IP2 (condensate, cc) on all 24 levels,
  surface from SP1 (2 m T/RH, 10 m wind, gust, tp, msl, tcc) + SP2 (2 m dew
  point, surface pressure, low/mid/high cover, CAPE). Never ARPEGE, never
  Open-Meteo: `meteofrance` is in `NO_OPEN_METEO_MODELS`, so the GRIB-primary
  fallback never calls Open-Meteo for it.
- **Gates, all-or-nothing per route:** every route point inside the AROME band
  table (`MODEL_SKIPPED_REGION`, "route outside the AROME area"), the window's
  last hour within the newest run's 51 h horizon (`MODEL_SKIPPED_HORIZON`,
  "beyond AROME's ~48 h"), and the kill switch `WB_AROME_ENABLED` (now **on
  by default**; `=0` removes the slot with a `model_disabled` notice).
- **Failure drops the slot** (`no_fallback`): a missing run, a short hour or a
  point outside the decoded grid leaves no `meteofrance` section and a
  `models_failed` line ("AROME GRIB ..."), where other GRIB-primary slots fall
  back to Open-Meteo. A briefing with three models is preferred to an
  ARPEGE-seamed or mixed-run fourth.
- **Not used:** `blh` from SP2 (left for a follow-up; nothing on the
  `meteofrance` slot read it before) and vertical velocity (IP3, deferred by
  the owner).
- **CAPE is `CAPE_INS`, most-unstable CAPE** (max over parcels from the
  lowest 3000 m), written to `cape_jkg` like every model's own CAPE. That
  field is not one parcel definition across models (`NWP_CAPE_TYPE`: GFS
  `sb`, ECMWF `mu`, ICON `ml`). `meteofrance` stays `unknown` there because
  the same key also tags the Open-Meteo Météo-France map snapshots, whose
  parcel isn't documented. Expect AROME's to read at or above a surface-based value on a
  stable-surface day. The convective grade uses the sounding's own parcel
  CAPE (§43, `effective_cape`), the same way for every model; the NWP value
  is only the fallback when the sounding gives none, and the raw-vs-computed
  divergence flag.
- **Fields AROME does not publish on these packages are None** (missing-data
  semantics, never zero): visibility, the surface freezing-level field (the
  sounding's own 0 °C crossing still comes from the column), CIN, lifted
  index, precipitation probability, and the rain/showers/snowfall split (only total precipitation, from `tp`
  differences, the first hour seeded from the previous hour's `tp`). The
  Open-Meteo slot lacked precip probability, freezing level, visibility, CIN
  and LI already.
- **Grades and refresh (issue decision 5):** the slot counts toward grades
  only where the pilot's profile lists it in `advisory_models`. The refresh
  gate now counts only those models too (`refresh_counting_models`, the same
  resolution as `advise._compute_advisory_model_names`, profile looked up by
  `resolve_flight_advisory_models` in `gated_data_status`), so a new AROME,
  UKMO or GEM run alone no longer turns a D-0 press into a full refresh.
  **Weakness:** a profile with no `advisory_models` list (None) counts every
  model, `meteofrance` included, for grades and now for refresh. The issue
  found no prod profile listing `meteofrance`, but a None profile would see
  AROME's 8 runs/day as refresh triggers.
- **Historical / replay:** no refusal in the gate. A historical briefing
  uses the AROME run at its `as_of_time` while the mirror keeps it (about 15
  days on 2026-10-25, retention not confirmed); older ones fail the run
  lookup and have no `meteofrance` slot. No Open-Meteo replay path.
- **Time scan:** `meteofrance` is a GRIB model; the adjacent-day extension
  never calls Open-Meteo for it, and a confirm whose AROME slot dropped
  removes that slot instead of failing the candidate.
- **Flight warm (#929):** an `arome` pass (horizon 51 h, 4 GB per pass) for
  upcoming flights whose profile requests `meteofrance` and whose route
  passes the region rule; cache cap 6 → 12 GiB (~650 MB
  per 6 h group set: IP1 + IP2 + SP1 + SP2, one or two sets per flight).
- **Not changed:** `meteofrance:openmeteo` freshness metadata and the
  `meteofrance` META_URLS stay, because standalone verification and the
  airport profile still read Open-Meteo Météo-France. Follow-up.

**Measured.** Unit tests only: the OVH mirror is not reachable from cloud
sessions, so field names (IP1/SP1/SP2 shortNames and the parameter triples in
`_AROME_SURFACE_PARAM_MAP`) are from the #529 file inventory, not a live
decode. The advisory replay diff is **pending on the Mac**:
`scripts/compare_grib_primary.py <id> --side on` on ~5 in-domain flights
from main and from this branch (main's side has the Open-Meteo slot, this
branch's the AROME one), plus `scripts/compare_pack_surface_openmeteo.py` on
the new packs against `meteofrance_arome_france`. Check the decode log for
"unmapped AROME surface param" lines.

## 74. Precipitation split and step-0 gust on GRIB slots: audit leftovers (#958)

**Date:** 2026-10-30. GRIB-primary audit §1.2, §1.3, §1.4a, §1.4b. Totals
(`precipitation_mm`, `snowfall_cm`) are unchanged; only the split moves.

- **ECMWF rain.** `rain_mm` was Δ(tp − cp − sf). `cp` and `sf` both contain
  convective snow, so large-scale rain under a snow shower read as 0 and the
  surface phase (`_determine_surface_phase`: rain + snow = MIXED, snow alone
  = SNOW) said SNOW. The exact large-scale rain is tp − cp − lsf, but the a1
  feed has no `lsf` (it has `lsp`, which is tp − cp and adds nothing). Now
  (Δtp − Δcp) × (1 − Δsf/Δtp): the window's frozen share applied to the
  large-scale part, the GFS rule (§62). Exact when the window is one phase,
  all large-scale or all convective, or both parts freeze alike; between
  the old value and all the liquid otherwise. Moves toward RAIN / MIXED only
  in mixed-phase windows with convective precipitation. Easy to flip.
  `rain_mm` and `showers_mm` are now independent estimates, so with a
  partial frozen share and a large `cp`, rain + showers + snow need not
  add up to `tp`: read the digest's "Rain x mm" as large-scale rain, not
  as tp minus the rest.
- **ICON showers keep convective snow.** §61 said rain_con + snow_con is
  Open-Meteo's definition; it is not (Open-Meteo ICON showers = rain_con, and
  above 1.5 °C T2m it moves all snow to rain). Open-Meteo's own ECMWF showers
  are `cp`, both phases, so Open-Meteo is not consistent across models. We
  keep both phases on every model (ECMWF cp, GFS ACPCP, ICON rain_con +
  snow_con): `showers_mm` feeds the convective-character showers signal, and
  dropping snow_con would make ICON alone miss winter snow showers there.
  The 1.5 °C snow-to-rain move is not ported: ICON GRIB can say SNOW at 0 to
  1.5 °C where an Open-Meteo slot said RAIN. Only §61's wording changed.
  Owner confirmed 2026-10-31: keep snow, consistent with ECMWF and GFS.
- **ICON gust at step 0.** `vmax_10m` is the maximum since the previous
  output step, so DWD publishes 0 at f000 and a briefing hour on the run's
  init hour showed a 0 kt gust that the Open-Meteo splice never replaced
  (it fills None only). The briefing write now leaves it None, as the
  map and alternates rows already did (`_icon_rows`). Gust is not a
  required field, so the hour still counts as covered. Precipitation at f000 stays None and still sends
  that point to the Open-Meteo fallback for the hour; not changed (reachable
  only when the window starts at the run's init: an airborne refresh or a
  past-departure flight).
- **GFS cloud docs.** NCEP lists LCDC/MCDC/HCDC at every step both
  instantaneous and averaged; the bulk `cloud_cover_*` fields read the
  instantaneous ones (§62), the cloud-diagnostic layers the averages, to
  match their averaged-only band geometry (§3). Docstrings, the
  time-alignment doc and a test fixture said "averaged only". No code
  change.

**Measured.** Unit tests only. The advisory replay diff is **deferred to
the first cold spell** (2026-10-31: too warm, no flights with snow near 0 °C
to replay; the change only moves mixed-phase convective windows):
`scripts/compare_grib_primary.py <id>` on main and on this branch for a few
flights with precipitation near 0 °C. Expect differences only in rain_mm /
surface phase on ECMWF hours with both convective precipitation and snow, and
in the ICON gust on an init hour.

## 75. Radar-DPC fills OPERA's Italy gap: VMI as the DBZH stand-in, thresholds unchanged (#923)

**Date:** 2026-10-30. Mechanics: `current-conditions.md` § "Italy gap fill".

OPERA carries no Italian radars; 14 of the 619 watchlist airports in Italy
have no OPERA data at the field and read `no_coverage` everywhere (cells,
storms, route bands, live alerts, the map). The Italian civil protection
mosaic (Radar-DPC) fills 12 of them on the one frame measured (LICT and LICG
stay dark in DPC too).

**Decisions.**

- **Fill, never overlay.** DPC values go only into OPERA `nodata` pixels.
  Where OPERA has a value or an `undetect`, OPERA stays authoritative. DPC
  `-9999` stays `nodata`, `-9998` becomes `undetect`; a DPC rain rate of 0 is
  `undetect`. "We cannot see there" is never turned into "clear".
- **VMI (column maximum) stands in for DBZH, with the thresholds unchanged.**
  On the measured frame VMI had about 1.8x OPERA's >= 25 dBZ pixels over the
  Adriatic overlap: it reads hot. No offset is applied to VMI and none to
  `RADAR_SIGNIFICANT_DBZ` or the cell / alert gates, because the error is on
  the side of showing more weather in an area that today reads as dry, and
  one frame is not enough to calibrate an offset. `WB_OBSERVED_DPC_DBZH_PRODUCT`
  swaps the product (e.g. `CAPPI2`) without a code change; a low CAPPI is
  closer to OPERA's DBZH but has holes behind the Apennines. Revisit with the
  verification archive once a few weeks of filled frames exist.
- **SRI fills RATE** the same way (nearest neighbour onto the 2 km grid).
- **Pairing in time: the newest DPC slot inside the OPERA product's own
  window**, normally the slot 5 min before the OPERA frame (DPC lands ~7 min
  after nominal time, OPERA ~4). DBZH is already a 10-min rolling maximum, so
  a DPC frame 5 min older describes weather inside the window OPERA's own
  pixels cover. Rejected: waiting for the same slot (holds the radar frame
  back ~3 min) and amending the frame later (tile URLs are immutable, and an
  amended frame breaks replay determinism).
- **Off by default (`WB_OBSERVED_DPC`)** until the owner settles the CC BY-SA
  licence question for the rendered tiles.

**Not settled:** a 2-4 km registration offset against OPERA measured on one
frame. The GeoTIFF's tie point and pixel-is-area convention are read and
checked against the published grid; the residual may be the projection
parameters (assumed `k=1`, WGS84) and is not corrected.

**Measured 2026-10-31 (dev, live API):** the live test passes; on the 08:05Z
frame DBZH coverage within 5 NM went from 0.00-0.58 to 1.00 at LIRA, LIRN,
LIBR, LICA, LIEE and 0.85 at LICJ; RATE (SRI 08:10) the same, max 30 mm/h
against 29 from OPERA alone; LICT and LICG stay dark. OPERA's prod licence
string is CC BY 4.0, so the BY-SA combination holds. DPC GeoTIFFs are
~0.5 MB, not the 1-7 MB estimated. The seam check (Adriatic, Corsica) waits
for a rainy day: Italy was dry.

## 76. Open-Meteo no longer picks or vetoes a GRIB run (#957)

**Date:** 2026-10-31. **Part of** #910; finishes what §70 began. Mechanics:
`freshness-markers.md` "Open-Meteo markers only for Open-Meteo slots", code
`resolve_snapshot_run` / `_select_ecmwf_grib_run` in
`tasks/standalone_verification.py`, `tasks/fetch.py`.

No value or threshold changes. What changes is which run a GRIB-built row
reads, and whether Open-Meteo's `meta.json` can stop it being built.

**Decisions.**

- **Map ECMWF: the newest ready run on disk whose observed horizon reaches
  the map's last planned valid time**, the briefings' rule
  (`find_best_ecmwf_run`), with the target counted per run
  (`_planned_valid_times`). When no ready run reaches it, the one reaching
  furthest. Open-Meteo is read only when no ready run exists. Before, a ready
  run older than Open-Meteo's init was refused, and a model missing from
  `meta.json` was skipped outright. Consequence for the 6-day map: a 06z run
  (144 h) stops 12 h short of day 6's last hour, so it is never chosen while
  the 00z run is on disk; the 18z run (144 h) reaches it exactly. If the 12z
  run is late for the 19:15Z cycle the map keeps 00z (already stored, so no
  new ECMWF rows) instead of taking 06z with a short last day.
- **Alternates use the map's rule** for all three models, over their own
  4-day window, so their run can be newer than the map's (they read
  Open-Meteo's init for GFS/ICON before, though the rows came from GRIB).
- **Map GFS/ICON: §70 unchanged**, but `meta.json` is now asked only for the
  fallback, not first.
- **Briefings:** a slot the GRIB-primary gate passes is no longer skipped on
  Open-Meteo's `data_end`; the gate has checked the GRIB run's horizon. A
  per-point Open-Meteo fallback past that `data_end` can still come back
  short, as any fallback can.
- **Pack init record:** `model_init_times` holds Open-Meteo's init only for a
  slot Open-Meteo served (up front, or for some points as a fallback), read
  in the fetch alongside that request; otherwise the slot's GRIB run. So
  verification scoring reads the run the values came from.

**To measure:** with Open-Meteo's `meta.json` unreachable, the 07/19Z map
still stores ECMWF, GFS and ICON rows, and the cycle log shows no
`No metadata for model` line.

## 77. Live push: Start-gated, IFR/LIFR ratchet per airport, no category clears (#968)

**Date:** 2026-11-01 · **Issue:** #968 · **Amends:** §47 (category keys) · **Owner decision** (rule agreed 2026-11-01)

### Context

Shadow replay of prod 2026-10-31..11-01 (44 flights, all treated as eligible)
through the §47 push: ~35 notifications on 12 flights, one of which deserved to
interrupt a pilot (a destination going LIFR). The rest: departure rows after
take-off (fixed by #967), 13 of 39 rows were clears, §47's re-arm turned
boundary bounces into alert → clear → alert, MVFR churn at destinations that
stayed VFR-legal, and one shower 4 NM off track under FL096 tops on a FL250
flight. A push in the air is a distraction.

### Choices

- **Start is the only consent.** Auto-refresh alone no longer is. Start also
  gives the real timing, so "departed" and the arrival mean something.
- **Category pushes: departure (until the take-off) and destination only, to
  IFR or LIFR only, for every pilot** (IFR pilots included: "to get ready").
  MVFR never pushes. Route and alternate airports never push for a category.
- **Known level per airport**: the worst of MVFR, the briefed category and what
  the layer showed at Start (the app is open then). Nothing at or above it
  pushes. A new pack after Start raises it with the new briefing's category
  (not what shows at that tick, a departure from the issue: a scheduled
  rebuild mid-flight would swallow an IFR arriving then; the ratchets carry
  over, so a refresh cannot re-push what was sent). It never goes down within
  a flight.
- **Two ratchets**: a METAR pushes when worse than the worst METAR pushed (an
  observation confirming a forecast push still pushes: it is happening now); a
  TAF when worse than the worst TAF or METAR pushed (a TAF catching up with
  the observed weather is silent). A bounce back to an already-pushed category
  is silent; only worse pushes.
- **No category clears and no category re-arm** (§47 kept for wind, weather,
  convective and SIGMET keys). Improvements show in the app only.
- **Storms**: §41's new-alert rule, plus no push for a route storm when the
  cruise level clears its known echo tops by 5000 ft (`STORM_TOPS_CLEARANCE_FT`;
  the margin is ours, not the issue's: echo tops sit below the cloud tops and
  the turbulence above). Truncated or unknown tops push.

### Rejected

- **Keeping §47's clear for categories with a longer sustain**: still two
  pushes per bounce, and an improvement is never urgent.
- **Gating on `new_alert`**: §45's on-screen memory may hold an IFR alerted
  before Start, which the pilot never got as a push.

### Real-world validation needed

Shadow review (`LIVE_PUSH_WOULD_SEND … rule=…`, `LIVE_PUSH_SUPPRESSED … rows=…`)
over the next started flights: whether IFR/LIFR at the ends are all that is
missed, and whether the 5000 ft tops clearance is enough. Owner's replay in the issue (not re-run here;
Start assumed 30 min before departure, 2026-10-31..11-01): 3 pushes (KGTU METAR
MVFR→LIFR, EGAE METAR VFR→IFR, EDDC storm), 2 with the tops check.

## 78. ICON from DWD's native grid: barycentric EU, nearest D2, no model visibility (#974)

**Date:** 2026-11-07 · **Issue:** #974 · **Owner decisions:** Brice, 2026-11-07.
Mechanics: `weather-engine-specs.md` "C.0 DWD native-grid feed".

DWD ends the regular lat-lon ICON-EU/D2 open data after 2026-11-30. The
native-grid feed (`WB_ICON_FEED=v1`) replaces it; values change only by the
size of one regridding.

**Decisions.**

- **ICON-EU: barycentric** over the three nearest cell centres. The lat-lon
  product was DWD's interpolation of the native field, and our bilinear on top
  of it; barycentric on the native field matched it to 0.02 K on T (parity
  run 2026-11-07 12Z). Rejected: nearest cell (a 6.5 km step in the field
  where today's values are smooth).
- **ICON-D2: nearest cell.** DWD's D2 lat-lon product was itself a nearest
  remap, so nearest on the native grid reproduces today exactly. Rejected:
  barycentric (it would change D2 values with no evidence it is better).
- **D2 domain: the real grid**, not the old rectangle. 109-199 rectangle
  points at the edge that DWD filled from outside the model area are lost;
  those routes go to ICON-EU by the existing all-or-nothing rule. Accepted.
- **No ICON visibility.** VIS is not on the v1 feed. ICON rows carry no model
  visibility (`visibility_m` None) and `classify_flight_category` grades them
  on ceiling alone, as it already does for any slot without visibility; the
  map's alternate flags likewise judge on ceiling (`map_queries._alt_required`).
  Known weakness: fog or haze with no ceiling reads VFR on ICON rows, where
  the other models still see it. A visibility derived from other
  ICON fields (e.g. Stoelinga-Warner from hydrometeors plus RH) is a separate
  piece of work, to be adopted only once it beats DWD's own VIS against
  METARs.
- **Hewson ICON: nearest cell** on the 0.25° lattice (no interpolation, as
  §60), so the ICON front map stays the model's own field to compare with
  DWD's analysis.
- **ICON-EU short runs: +51 h**, as published on v1 (30 h before).

**To measure:** replay diff legacy vs `WB_ICON_FEED=v1` on the same run
before the default flips: ICON slot T/wind/cloud within regridding noise,
category changes only where VIS drove the legacy grade.

## 79. Derived visibility, phase 0: log the inputs before DWD's VIS ends; nothing graded (#979)

**Date:** 2026-11-08 · **Issue:** #979 (phase 0) · **Related:** #974 / §78 (ICON loses VIS after 2026-11-30), §48 (visibility thresholds)

### Context

DWD stops publishing ICON visibility on 2026-11-30. #979 will derive
visibility and a fog tier from fields every model publishes, with several
methods side by side scored against METARs, and a method drives a model's
category only once it beats that model's native visibility. DWD VIS is the
best reference we will ever have for ICON, so the inputs must be logged next
to it before it goes.

### Choices

- **The native visibility is already logged.** Every snapshot row carries the
  model's own `visibility_m` (DWD VIS on ICON GRIB rows, ECMWF `vis`, GFS
  `VIS`), and snapshots are archived as Parquet forever. Phase 0 adds only
  what the methods need beyond the existing surface columns.
- **Inputs as columns on `airport_forecast_snapshots`** (migration 116), not a
  side table: they are a fixed set, ride the existing prune, Parquet archive
  and off-box snapshot artifact unchanged, and need no join. Method *outputs*
  (phase 1) are still one row per (snapshot, method), so a new method needs
  no migration.
- **ICON lowest model level** (EU level 74, D2 level 65, ~10 m AGL): cloud
  water, cloud ice and cover; ICON-D2 also rain and snow mixing ratios
  (ICON-EU publishes none; its rain/snow come from the surface rates already
  on the row). One small file per variable per step, the briefing's own
  per-level URL and cache key, so the native-feed switch (#974) moves them
  with the rest. Optional: a missing file leaves the column NULL and never
  makes an hour uncovered.
- **Surface pressure and the 850 hPa level (T, Td, wind) for every model**,
  read off the sounding each snapshot path already builds (the Fog Stability
  Index's inputs). 850 hPa is dropped where it is not 10 hPa clear of the
  model's ground: below ground it is the producer's extrapolation.
- **No grade, category, map or briefing change.** Recorded only.

### Rejected

- A JSON blob column of inputs: unindexable in the archive queries, and the
  set is small and known.
- Deferring until phase 1's methods exist: the reference disappears on 30 Nov.

## 80. Derived visibility, phase 1: every method scored side by side; a method drives a category only after the promotion bar (#979)

**Date:** 2026-11-08 · **Issue:** #979 (phase 1) · **Builds on:** §79 (inputs) · **Related:** §78 (ICON ceiling-only after 2026-11-30), §48 (bands)

### Context

Owner, 8 Nov: compute several approaches, track in the airport verification
which one tracks METARs best, for every model, and aim to switch ICON's
visibility on around 24 Nov, when the native-grid feed becomes the default.
That leaves about two weeks of data alongside DWD's own VIS, with fewer fog
events than a season would give.

### Choices

- **Methods** (`analysis/visibility/methods.py`, all pure, all on the §79
  snapshot inputs, absent when an input is missing): `native` (passed through
  to be scored in the same table), `sw99` (Kunkel 1984 cloud water; Stoelinga
  and Warner 1999 ice, rain, snow; vis = 3.912/β), `gultepe06` (Nd = 100
  cm⁻³), `rh_haze` (RUC/RAP 60·exp(−2.5(RH−15)/80) km), `rap_blend`
  (min of sw99 and rh_haze). Capped at 20 km. Where a model has no rain/snow
  mixing ratio (ICON-EU, GFS, ECMWF), their contents come from the surface
  rates: rain W = 0.089·R^0.84 (Marshall-Palmer), snow W = 0.25·S^0.86 (a
  first guess, to be fitted).
- **Fog rules**: `fog_model` (lowest-level cover ≥ 90 % or cloud water
  ≥ 0.02 g m⁻³), `fog_radiation` (sun below the horizon, T−Td ≤ 1 °C,
  wind < 6 kt, low cloud ≤ 30 %), `fog_fsi` (Petterssen FSI = 4T − 2(T850 + Td) +
  W850 < 31). **Tier** LIKELY / POSSIBLE / NONE as the issue set it; the
  derived visibility in the tier is the lower of sw99 and gultepe06, never
  `native`, so a tier means the same on every model. The tier is **unknown
  (absent), not NONE, unless `fog_model` or a derived visibility is known**:
  on rows without lowest-level inputs (ECMWF, GFS, runs before #980) NONE
  would only say the radiation / FSI rules did not fire, and the first look
  showed that scoring every fog morning on those rows as a confident miss.
- **Stored on the score** (`verification_scores.visibility_methods`, JSON,
  migration 117), one row per score rather than one per (score, method):
  ~9 methods × every standalone score would be ~10× the scores table. A JSON
  column still needs no migration per method, and goes with the scores'
  prune (90 days) and Parquet archive. Each payload carries
  `METHODS_VERSION`; the report reads one version only.
- **Scored where the pairing already happens** (the standalone scoring
  cycle), plus `verify visibility-backfill` for scores whose snapshot is
  still in the database. Snapshots prune at 10 days and this month's
  observations are only archived next month, so this must deploy within ~10
  days of migration 116 to cover every logged day.
- **Observed**: METAR prevailing visibility, 9999 = 10 km; both sides capped
  at 10 km for the log error. Fog = < 1 km, or FG / FZFG reported (BCFG,
  MIFG, PRFG, VCFG do not count).
- **Promotion bar** (`verify visibility-report --promotion icon`), candidate
  vs the model's native visibility on the *same* hours, leads D0-D2:
  1. at least 40 observed < 5 km and 15 observed < 1.5 km events, on at
     least 5 and 3 distinct UTC days, else "not enough data" (the days
     minimum because one widespread fog morning, 2026-11-09, gave 103
     observed hours < 1.5 km on its own and passed `rap_blend` on a single
     weather situation). An event is a distinct METAR hour: every run that
     scored the same METAR counts once. One fog morning at one airport is
     still several hours, so the gate is "enough observed hours", not
     "enough independent episodes"; the CSI/FAR/bias figures pool every run
     (each run is a separate forecast the pilot could have used);
  2. CSI within 0.03 (< 5 km) and 0.05 (< 1.5 km) of native, or better;
  3. FAR < 1.5 km at most 0.10 above native (false IFR is the costly error);
  4. frequency bias 0.5-2 at both bands.
  Sized for ~2 weeks: tight enough that a method no better than "never low"
  fails (its CSI is 0), loose enough that two weeks' noise does not fail an
  equivalent one.
- **Fallback**: nothing passes → ICON stays ceiling-only (§78), scoring
  continues; after 30 Nov there is no DWD VIS to compare against, so the
  reference becomes ECMWF's native visibility at the same airports
  (`--reference` on another model's rows is the follow-up).
- **Reading the bands**: `rh_haze` is about 4.2 km at 100 % RH, so any
  saturated hour is a "< 5 km" forecast for it and for `rap_blend`.
- **What the native fields are.** DWD's ICON VIS is per-hydrometeor
  extinction + Koschmieder plus an RH term (a cubic since Feb 2026: 5 km at
  100 %, 20 km at 90 %, 40 km at 60 %), i.e. built like `rap_blend` with
  DWD's coefficients. ECMWF `vis` is lowest-layer extinction from cloud
  droplets, large-scale precipitation and a CAMS aerosol climatology
  ("experimental", per ECMWF). GFS `VIS` comes from NCEP UPP's
  Stoelinga-Warner routine.
- **First look, 2026-11-09** (one widespread fog morning, D0 ICON with
  inputs, before the two fixes above): `rap_blend` tied native < 5 km (CSI
  0.30 vs 0.30), was lower < 1.5 km (0.25 vs 0.29, fewer false alarms) and
  worse on log error (0.18 vs 0.13); sw99/gultepe06 too few forecasts
  < 5 km (bias ~0.3); `fog_fsi` fired on about half of all rows (FAR 93 %),
  so POSSIBLE was no better than the base rate; GFS native VIS had no skill
  (never correctly < 1.5 km). ICON native and derived both caught only ~4 %
  of the 06Z fog hours.
- **METHODS_VERSION 2 (2026-11-11): `rh_dwd`, `rh_icon`, `icon_blend`.**
  On 3 days (ICON D0-D2, 24k rows), ICON's VIS goes below 1 km at 2 m RH
  98-99 % with zero lowest-level cloud water and ~30 % lowest-level cover:
  its edge over `rap_blend` < 1.5 km is an RH term, not hydrometeors. That
  term is far steeper near saturation than RAP's (5.8 km already at 90 %,
  hence `rap_blend` putting ~98 % of hours < 8 km) and than the documented
  DWD cubic (never below 5 km, so `rh_dwd` scores CSI 0 < 5 km; ICON's
  operational term must use something other than our 2 m RH, or the
  documented form is incomplete). `rh_icon` is ICON's own dry-air curve,
  fitted to ICON's VIS (35th percentile per RH bin, cloud water 0, no
  precipitation), never to METARs, so the three days of observations
  are not what it is tuned on. `icon_blend` = min(sw99, rh_icon) matched native
  offline on the same rows: CSI < 1.5 km 24 vs 23, < 5 km 32 vs 32, < 8 km
  37 vs 36, fog 22 vs 22, log MAE 0.17 both, frequency bias < 1.5 km 1.31
  vs 1.41; the same holds without 11-09 and on 11-11 alone. ECMWF native
  plus `rh_icon` raised its < 5 km CSI (23 → 29) at the cost of a < 1.5 km
  frequency bias of 1.66: ECMWF's 2 m RH needs its own fit before that is
  a candidate. `verify visibility-backfill --refill` rescores rows of an
  older version while their snapshots last (10 days).
- **No grade change in this phase.** Selection (one setting per model) and
  the briefing wiring are the next PR.

### Rejected

- One row per (score, method): 10× the scores table for the same
  information.
- Archive-only offline scoring (as `convective-score`): this month's
  observations are not archived until December, past the decision date.
- A fixed 3-week minimum (the issue's first proposal): incompatible with
  the 24 Nov target; replaced by the event-count gate.

## 81. Freezing precipitation across models: one RED floors the card at AMBER, two make it RED (#411, step 1)

**Date:** 2026-11-15 · **Issue:** #411 (step 1 of the agreed plan) · **Related:** `designs/advisories.md` "Aggregation" (#578 pinned MAJORITY's GREEN-over-RED as a choice)

### Context

`freezing_precip` grades each model, then aggregates under the user's mode,
MAJORITY by default. So one model RED among two GREEN read GREEN: the catalog's
"red when any model" only held across route points within one model. Last
winter's hindcast (2.6M European METARs vs GFS and ECMWF) showed each model sees
a different slice of freezing precipitation, and from step 2 on only ECMWF
`ptype` will see freezing drizzle at all. A lone model's freezing rain is not
noise to vote away: one transit exceeds every icing certification.

### Choices

- **A floor on top of MAJORITY, not a new mode.** One valid model RED → at
  least AMBER; two or more → RED. It only raises: two valid models with one RED
  is already RED by MAJORITY's tie-to-worst and stays RED. WORST is untouched.
  UNAVAILABLE models do not count.
- **Scoped to `freezing_precip`** through an opt-in (`escalate_on_red` on
  `RouteAdvisoryResult.from_per_model`). Every other advisory keeps plain
  MAJORITY and the #578 pinned behaviour.
- **The aggregate may be an AMBER no model holds.** The
  `aggregate_is_a_model_status` invariant allows it only when `escalated_from`
  is set and a RED model exists; the representative (sentence, highlights) is
  the largest RED model, because it is the reason for the grade, and the card
  names the minority: "(gfs: 1 of 3 models)".
- **Accepted consequence:** freezing drizzle will be seen by ECMWF alone once
  `ptype` is decoded (step 2), so in the default mode drizzle never exceeds
  AMBER. RED needs a second model, or WORST.

### Rejected

- Flooring every advisory at AMBER on any RED: moves grades across the whole
  briefing for hazards where MAJORITY's outlier filtering is wanted (#578).
- One RED → RED (WORST for this card only): the reason MAJORITY became the
  default was single-model noise; AMBER says "one model shows it, look".
- Representative = an AMBER model when one exists: its sentence ("primed
  profile") is not why the card is AMBER.

### Measured

Not yet. The spring/summer replay corpus never produced an AMBER or RED
`freezing_precip` (#411: 265 GREEN, 47 UNAVAILABLE), so `rerun_advisories_diff.py`
is expected to show no change there; it must be re-run on stored winter flights
once there are some.

## 82. ECMWF's own precipitation type grades AMBER on freezing precipitation (#411, step 2)

**Date:** 2026-11-15 · **Issue:** #411 (step 2) · **Related:** §81 (the cross-model floor), `designs/weather-engine-specs.md` (ECMWF a1 decode)

### Context

ECMWF's a1 feed delivered `ptype` and `fzra` all along, undecoded. Last
winter's hindcast: `ptype` gated on a little precipitation caught ~42% of
freezing rain and ~31% of freezing drizzle reports, with 46% of flags verified
nearby, against 33% / 8% for the warm-nose rule. It is the only signal that
sees freezing drizzle, which has no warm nose. Owner decision (2026-11-15):
`ptype` grades AMBER as soon as it is decoded, RED only after the winter
experiment supports it.

### Choices

- **Decode:** `ptype` from the nearest cell, never blended or seam-filled, the
  category at the end of the step held over every hour of that step (the
  hindcast scored it that way). `fzra` de-accumulated like `tp`.
- **Freezing codes:** 3 freezing rain, 12 freezing drizzle, 8 ice pellets (ice
  pellets prove freezing rain above, as on the active tier).
- **Gate:** the hour's precipitation (the step's mean rate, `tp` difference
  over the step) ≥ 0.01 mm/h, as measured in the hindcast.
- **Grade:** a new per-model tier between active (RED) and primed (AMBER):
  AMBER at any point, no coverage threshold, like the active tier (one transit
  is the hazard). Never RED on its own. It never changes `surface_phase`, so
  every other reader of the phase is unchanged.
- **Cross-model:** a model AMBER on its own type floors the card at AMBER
  (`ModelAdvisoryResult.floors_aggregate`), extending §81. Without it ECMWF, the only model with
  a type, would always be outvoted 2 to 1 and the signal would never reach the
  pilot in the default mode. A primed-profile AMBER does not floor.
- **Cutout top:** freezing rain / ice pellets at the warm-nose base; freezing
  drizzle at the top of the lowest cloud layer; when neither resolves, the
  card's existing shallow fallback (terrain + 3,000 ft). The owner listed the
  fallbacks as an open question: this is the conservative reuse of what the
  card already does, display only, never the grade.
- **`fzra`:** recorded on the hourly and the assessment, not graded: whether
  it includes freezing drizzle is unchecked.

### Rejected

- Setting `surface_phase` to freezing rain from `ptype`: that is the RED
  active tier.
- The primed tier's 5% coverage threshold for `ptype`: it is a precipitation
  forecast, not a profile shape.

### Measured

Not on our pipeline. The winter experiment (step 5) was dropped by the owner on
2026-12-29: a decision by 31 January would rest on a few weeks of data, and
the hindcast's 46% verified flags already argue against RED. `ptype` stays
AMBER at most; a later RED needs a scored archive winter first.

## 83. GFS and HRRR rain, snow and graupel water fetched; CFRZR / CICEP recorded, not graded (#411, step 3)

**Date:** 2026-11-15 · **Issue:** #411 (step 3) · **Related:** §24 (supercooled-rain threshold), §62 (GFS GRIB-primary column), §82

### Context

GFS pgrb2 0.25° publishes rain (`RWMR`), snow (`SNMR`) and graupel (`GRLE`)
mixing ratios on 22 pressure levels, and categorical `CFRZR` / `CICEP` at the
surface. We fetched none of them, and `icing-models-analysis.md` wrongly said
GFS had no rain water. The hindcast found `qr ≥ 1e-6 kg/kg at T < 0 °C`
holds on GFS as it does on ICON-D2. HRRR has the same species.

### Choices

- **Fetch all three species**, not rain water alone, on the GFS GRIB-primary
  column and HRRR, optional (never in `GFS_SOUNDING_MANDATORY`, like CLMR /
  ICMR). With only `qr`, the precipitation phase partition
  `(qs + qg) / (qr + qs + qg)` would read pure rain wherever snow falls.
  Cost: about +15 MB per GFS hour on gfs.20261114/00z f012 (RWMR 9.1, SNMR
  3.9, GRLE 1.9 MB over 22 levels), against ~163 MB for the column.
- **What changes now (no grade):** GFS and HRRR take the precipitation
  partition instead of the cloud proxy for per-level phase (the cross-section
  precipitation bands and the digest's phase wording, which no advisory
  grades), and their levels can carry `supercooled_rain` (display only, §24).
  Same treatment ICON-D2 and AROME already get.
- **`CFRZR` / `CICEP`:** read at the step (not the window average), recorded on
  `HourlyForecast` / `PrecipitationAssessment` as `cat_freezing_rain` /
  `cat_ice_pellets`. Not graded. Step 7 (grade the surface signals) depended on
  the winter experiment, which was dropped on 2026-12-29 (§82), so it is parked
  until a scored archive winter supports it.
- **`qr / (qr + qs)`:** no threshold, no gate. The raw species are on every
  level, which is what the experiment needs to score it.
- Cache key `GFS_SOUNDING_V2` so a blob cached without the species never
  stands in for the full set.

### Rejected

- Grading rain water in this step: that is the aloft SLD band of step 4.
- Adding the species to the map / alternates snapshot column: no consumer.

### Measured

Sizes above, from the live `.idx`. Phase-band changes not replayed (display
only).

## 84. Two levels of SLD on the aircraft icing card, in shadow until replayed (#411, step 4)

**Date:** 2026-11-15 · **Issue:** #411 (step 4) · **Related:** §24 (supercooled-rain threshold), §56 (aircraft icing grade table), §83

### Context

`SoundingAnalysis.sld_zones` held the warm-nose freezing-rain zone (surface to
warm-nose base) but nothing graded it, and `IcingZone.sld_risk` was never set.
Owner decisions of 2026-11-15 on #411: SLD has two levels, only confirmed SLD
is RED or a solver wall, a climb or descent through a surface-reaching
freezing-rain zone is RED, and the aloft band is tightened and replayed on
stored winter flights before it goes live. On 12 Nov, a quiet day, GFS rain
water at or below 0 °C aloft covered 8 to 12% of the European grid at every
step, mostly showers just above the freezing level.

### Choices

- **Confirmed** = `SldZone.mechanism == "warm_nose"` (`SldZone.confirmed`):
  the zone reaches the surface, where a METAR can report it. RED when the
  climb (first assessed point), the cruise band or the descent (last point)
  crosses it; a wall in `icing_cell_cost`.
- **Unconfirmed aloft** = `assess_sld_aloft_zones` (`analysis/sounding/sld.py`):
  consecutive levels with rain water ≥ 1e-6 kg/kg (§24) at or below
  **-2 °C**, spanning at least **1,000 ft**, not overlapping or touching a
  confirmed zone (a band sharing the confirmed zone's edge is the same layer
  continuing: dropped, owner decision 2026-11-22).
  AMBER at most, whatever else the stretch has; priced like moderate icing in
  the solver (never a wall, never offered as icing-free). The sentence says
  surface reports cannot confirm it. Only models with rain water see it
  (GFS and HRRR since §83, ICON-D2, AROME); ECMWF and ICON-EU never do, which
  is "not detected", not "no SLD".
- The card reads `SldZone`, not `IcingZone.sld_risk`, which stays dormant: the
  retired `icing_escape` / `fiki_icing` cards and the digest read that flag as
  a wall for every aircraft. `ifr_feasibility` inherits the grade through
  `grade_aircraft_icing_model`.
- Aloft zones are computed on demand by the card and never stored in
  `sld_zones`, so the cross-section SLD layer (drawn red) does not show an
  AMBER-at-most band before it is graded.
- **Shadow by default.** `WB_SLD_ICING` = `shadow` (default) records what the
  SLD grade would be on `ModelAdvisoryResult.shadow`
  (`rule="sld_icing"`, status, `reason_code` `sld` / `sld_aloft`, points)
  without changing the card; `live` grades it; `off` skips it. The -2 °C and
  1,000 ft values are provisional: `WB_SLD_ALOFT_MAX_TEMP_C` and
  `WB_SLD_ALOFT_MIN_DEPTH_FT` let the replay sweep them, and the chosen values
  replace these here before `live`.

### Rejected

- Setting `IcingZone.sld_risk` from the new zones: it is a wall everywhere it
  is read, which contradicts "AMBER at most".
- Excluding convective columns from the aloft band: left for the replay to
  show whether the depth and temperature cut already removes them.
- Gating on `qr / (qr + qs)`: no threshold tested (§83).

### Measured

Not yet. The amber-volume replay needs stored winter flights, which the cloud
sessions cannot reach. Run it on the Mac with
`WB_SLD_ICING=live python scripts/rerun_advisories_diff.py --area corpus`
(sweep the two thresholds through the env variables, **per model**: the
depth is measured between level centres, so 1,000 ft spans a different number
of levels on GFS (25 hPa) than on AROME or ICON-D2, and a single level never
makes a band; a level with no rain water value ends a band, so on sparse-level
models one missing level splits a real band in two and each half can fail the
depth cut: check for that before reading a low hit rate as "no SLD"), and read
`per_model[].shadow` on production briefings once this is deployed. GFS rain
water only exists on briefings made after §83 is deployed, so a replay of
older packs measures ICON-D2, AROME and HRRR only.

## 85. The flight path: climb and descent per aircraft, in shadow until replayed (#1005)

**Date:** 2026-11-17 · **Issue:** #1005 (phase 1) · **Related:** §56 (aircraft icing), §27 (route extent), §84 (shadow pattern)

### Context

Every route point was graded at cruise and timed linearly in distance; the
icing card's only climb and descent were vertical columns over the first and
last point at 500 fpm. On a 150 nm SR22-class leg at 10,000 ft, 82 nm are
flown climbing or descending; on a turboprop at FL260, 147 of 250 nm. Owner
decisions of 2026-11-16 (eight answers on the brainstorm page) and 2026-11-17
("we can tweak rates later": FIKI flies the clean rate).

### Choices

- **One path per briefing**, from the aircraft (class preset from the ICAO
  category + pilot overrides), still air, ISA. Presets and every rate live in
  `analysis/flight_path.PRESETS` (`designs/flight-path.md`); they are
  POH-order figures, not checked type by type.
- **Iced climb / descent rate:** non-FIKI flies the iced part of a climb or
  descent at the clean rate × **0.7** (`ICED_RATE_FACTOR`), so its minutes
  in ice are 1/0.7 longer; FIKI flies the clean rate (decision 5, settled
  2026-11-17). The factor applies to descent too, as the issue states.
- **A cell is graded on the band it flies**, not on the point's altitude:
  icing zones and BKN/OVC layers are clipped to the altitude band the path
  crosses in each point's cell (midpoint to midpoint). Thin layers between
  two points are not lost; the cost is a slightly more conservative grade.
- **Extent:** climb and descent cells stay in the §27 denominator and are
  graded at their own band. A deck near the airports now counts as in cloud
  where the aircraft flies it, not at cruise; a deck at cruise over the
  airports no longer counts there.
- **Exposure minutes** on vertical parts = iced thickness / path rate;
  level parts keep the cruise groundspeed of §56.
- **Duration:** the stored flight duration (the server estimate, or the
  pilot's overwrite) wins; the path's times are scaled to it.
- **Shadow by default** (`WB_FLIGHT_PATH`): the path is stored and each
  phase-1 card records `ShadowGrade(rule="flight_path")`; point times and
  grades are unchanged until `live`.

### Rejected

- A per-model path: the wind would differ per model, but three paths would
  print three different TOC distances for one flight. A consensus wind can be
  added through the `wind_at` hook later.
- Grading a climb cell at the point altitude only: misses layers between two
  points 10 to 20 nm apart.
- Keeping 500 fpm for FIKI aircraft (today's figure): the owner chose the
  clean rate.

### Measured

Not yet. Before `live`: `WB_FLIGHT_PATH=live python scripts/rerun_advisories_diff.py --area corpus`
on the Mac (stored packs get a path built from their analyses; their point
times stay linear, so the replay measures the altitude effect, not the
timing one), then read `per_model[].shadow` (`rule="flight_path"`) on
production briefings for a week.

## 86. A cloud deck flat on a category threshold keeps the thin-layer thickness (#1003)

**Date:** 2026-11-19 · **Related:** §56 (aircraft icing)

### Context

The NWP-3D cloud builder (`clouds.build_nwp_cloud_layers_from_fraction`)
places a deck's base and top where cloud fraction crosses the category
threshold. A single-level peak whose cover sits exactly on its own category's
lower bound (12.5 / 25 / 50 / 87.5 %) has that crossing on the level on both
sides: `base == top`, and the deck was dropped with a "degenerate layer
geometry" warning. ECMWF `cc` is packed in 1/128 steps, so exact hits are
common in the raw GRIB: about 4 % of single-level peaks per field. On the
US PIREP collector's nearest-cell columns (#1003), 4.3 % of columns lost a
deck. In production, where values are interpolated between grid points, the
droplet logged none in 7 days and the mini 6 in 31 cycles.

### Choice

- **The deck is kept, 1,000 ft thick, centred on its level** (an icing zone
  widened this way is now capped at 0 °C, §88), with pressures
  interpolated in log-pressure along the column. This is the thin-layer
  convention every icing zone already used (single-level Ogimet, SFIP and SLD
  zones are widened to ±500 ft).
- **One place for that convention**: `analysis/sounding/thin_layers.py`
  (`widen_thin_layer`, `MIN_LAYER_HALF_THICKNESS_FT`). The four copies in
  `icing.py`, `sfip.py` and `sld.py` now call it, so changing the thickness,
  or capping it at halfway to the neighbouring levels, is one edit.
- **Only flat decks change.** Thin decks that survived before keep their
  crossing geometry, so ceilings and the cross-section do not move. Flooring
  every single-level deck would lower some bases by up to 500 ft and needs a
  replay first.
- **Halfway to the next level was not used**: with 100 hPa between upper
  levels it makes a deck that barely reaches the threshold ~4,300 ft thick.
- **The DD builder is unchanged.** A DD deck cannot collapse as a peak (a
  level is in its category only while DD is strictly below the bound); it
  collapses only between two wetter decks that already meet at that level, so
  dropping it loses nothing.

### Effect

On the #1003 columns (3 days, 625 icing / NEG reports) at most 2 reports
change for any method, skill by at most +0.005. The value is that the decks
exist: the cross-section draws them and icing gating sees them.

## 87. The flight path flies the models' median headwind (#1007)

**Date:** 2026-11-18 · **Issue:** #1007 · **Related:** §85 (flight path), §56 (exposure minutes), `cruise_groundspeed_kt` (#571)

### Context

The §85 path was still air: in a 30 kt headwind a piston climb to 8,000 ft
covers ~4 nm less ground than the still-air path says, so the card ranges
("climb, nm 3 to 14"), the icing exposure minutes per stretch and the
"in cloud … about N min" figures were off by tens of percent in strong
winds. One path per briefing (§85), so one wind.

### Choices

- **Pooled wind = median across models, per cell**, of each model's wind
  (`pick_wind_at_pressure`: u/v interpolated between levels, none beyond the
  2,000 ft snap) projected on the route track. Median over mean because one
  model with a misplaced jet should not drag the shared path; with two models
  it is their mean. `cruise_groundspeed_kt` (a display figure at cruise only)
  stays a mean.
- **Every cross-section model** pools, not only the advisory models: the path
  is built in the analysis stage, before the advisory-model preference is
  applied, and one path serves every recompute.
- **Grid**: route points × every 1,000 ft from sea level to the higher of the
  cruise and the aircraft ceiling, stored on the path (`FlightPath.wind_grid`)
  so the altitude table and cruise overrides fly the same wind. A cell no
  model reaches reads still air; a pack with no winds keeps the still-air path
  exactly. Known bias: next to such a cell (above a model's top level plus the
  2,000 ft snap) the bilinear read blends the real wind toward 0 over one
  1,000 ft step. Holding the nearest valid level instead was raised in review
  and left as an option.
- **When:** the wind is read at the still-air path's planned times (the
  analyses' own times on a recalculation of an older pack). One pass, no
  iteration: the total stays the planned duration (`time_scale`), so the
  wind only moves where along the route the time goes, and the hourly
  forecasts snap to the hour anyway.
- **Not in the new-flight duration estimate** (`/flights/duration-estimate`):
  no forecast there, it stays still air.

### Measured

Not yet. Replay before and after with
`WB_FLIGHT_PATH=live python scripts/rerun_advisories_diff.py --area corpus`
on the Mac (stored packs now get the wind from their cross-sections).

## 88. Icing below a thin deck: one source, 0 °C cap, warm cruise, trimmed edges (#1013)

**Date:** 2026-11-19 · **Amends:** §56 (warm cruise) · **Revisits:** §54 (icing cover, kept) · **Related:** §58, §86

### Context

Evidence came from three places, and each one changed the decision:

- **A pilot's own flight and rating.** Feedback #204 (thumbs-down, comment: "flagged
  red with multiple serious warnings… the actual flight was successful in unlimited
  visibility"), flight `ekrk_ekkl_ekrs_ekrk-2026-11-19-3557`, its one pack, and the
  live layer's METARs.
- **Replays of that pack** on main, on each candidate rule, and with each knob
  turned (`cruise_band_ft` 0/500/1,000, terrain margin, cover rule).
- **US pilot reports** from the #1003 collector, used before landing to check the
  cover change, which reversed it.

Pilot thumbs-down on a local VFR flight (non-FIKI motorglider, cruise 1,500 ft,
pack built at D-2): aircraft icing RED, "moderate icing for about 48 min; no
escape". The pilot flew in clear air (EKRK FEW/SCT 1,800–2,400 ft, 2–4 °C). No
model had icing *at* 1,500 ft; five things together made it RED:

1. ECMWF's `lcc` (surface to ~6,500 ft) was 92 %, almost all from a 60 ft OVC
   deck at ~2,450 ft, and the §54 `max(band cover, deck cover)` scored every
   level of the slab as 92 % cloud: 850 hPa at −4.1 °C, RH 65 %, its own 3D
   fraction 15 %, came out MODERATE.
2. The digest read the stored Ogimet-DD zones; the card graded Ogimet-NWP.
3. A single-level zone widened ±500 ft (§86) reached below the freezing level.
4. ECMWF's cruise sat 30–100 ft below its freezing level, but a zone within the
   ±1,000 ft band kept the exposure clock running over the whole route.
5. Zone edges were set by levels the method itself rates "no icing" (index < 10).

### Decision (agreed with the owner, 2026-11-19)

1. **Cover: §54 kept.** Icing still scales by `max(band cover, deck cover)`.
   Scaling by the level's own fraction was built, scored and dropped before
   landing; see "Rejected" below.
2. **One icing source.** The advisory manifest records the engine methods it
   graded on (`RouteAdvisoriesManifest.engine_methods`); the digest prompt
   resolves its waypoint soundings with them (`advise.resolve_waypoint_analyses`,
   the same per-sounding rule as `_resolve_analyses`). Icing, cloud and
   convective lines all follow the graded method; when the cloud axis graded on
   the NWP envelope (the resolver's `cloud_method_effective` stamp) the duplicate
   "Cloud" lines are dropped. The plain-text digest (`digest/text.format_digest`)
   resolves the same way. A manifest from
   before this has no record and keeps the old prompt.
3. **No icing zone extends into above-freezing air** (`icing_common.
   cap_zone_at_freezing`, on every `group_icing_levels` zone: Ogimet-DD/NWP,
   IENG, SFIP). The cap is the 0 °C crossing between the zone and the nearest
   above-freezing level below it, interpolated in altitude, read from the
   profile rather than one `freezing_level_ft`, so a warm nose is honoured. Levels
   are matched by identity, then by pressure, so a zone built from copied levels
   is still capped. The
   same rule caps the **top** against a warm layer above (agent choice: the
   issue named the floor; a zone widened into a warm nose is the same error).
   SLD zones are not capped (a different hazard, §84).
4. **Warm cruise = the model's temperature at the flown level > 0 °C** (owner's
   choice, no margin): no cruise zones, no exposure minutes, the clock resets.
   At or below 0 °C the ±1,000 ft band applies as before. The temperature is
   interpolated in altitude on the cross-section's geopotential heights
   (`_helpers.temperature_at_altitude`), not the ISA pressure of
   `cruise_temperature_c`, which can be a few hundred feet off right where the
   sign matters; that value is only the fallback. A level up to 1,000 ft below
   the lowest delivered pressure level reads that level's temperature (a low
   cruise over terrain; on the flight path there is no other fallback). Unknown keeps the §56
   freezing-level rule. On the flight path (#1005) the level part decides, and
   the reset falls between the cell's climb and descent. The cruise band for
   SLD (§84) is unchanged.
5. **Zone edges are the outermost levels at LIGHT or above**
   (`icing_common.trim_zone_edges`, `min_edge_index=_INDEX_LIGHT` for the
   Ogimet-DD/NWP and IENG grouping). A "no icing" level between two iced ones
   stays, so the zone is not split. A group with no level at LIGHT is left
   whole (a NONE zone, assessed and clean, as before). SFIP already drops its
   NONE levels.

**Kept:** `cruise_band_ft` 1,000 ft. ICON alone keeps this flight RED (its
freezing level 1,250–1,420 ft is below cruise and one light point sits ~1,000 ft
above it); the owner accepts that, and majority aggregation lets ECMWF and GFS
outvote it.

### Rejected: scaling icing by the level's own cloud fraction

Built in #1014 (the level's 3D fraction, ECMWF `cc` / ICON `clc`, then the
`nwp_3d` deck's cover, then §54) and scored on the US PIREP collector (#1003,
ECMWF, 4 days, 663 reports with a known icing altitude, 71 NEG, nearest column,
±1,000 ft):

| Ogimet-NWP | POD | false | skill | moderate+ on MOD reports |
|---|---|---|---|---|
| §54 cover (main) | 34 % | 18 % | +0.16 | 25 % |
| §54 cover + changes 2–5 (landed) | 32 % | 17 % | +0.15 | 22 % |
| local cover + changes 2–5 | 24 % | 13 % | +0.11 | 10 % |

Not an altitude mismatch: the POD gap stays 8–13 points from ±1,000 to
±8,000 ft, and 34 of the 51 reports lost have no light-or-worse zone anywhere
in the column. At those reports the model's own level has a 20 % median
fraction (2 % below 10 %), RH 91 % and cloud liquid in 96 %: cloud is there,
partial. **A cloud fraction is the share of the grid box that is cloudy, not
how bad the ice is in it**, and the pilot in the cloud part gets the full
icing. Multiplying severity by it removes real icing; the column cover only
looked better because it is a bigger multiplier.

The local fraction is a good *gate*: NEG reports sit at 0 % (70 % below 10 %).
Gate at ≥ 10 % with no scaling scored POD 35 %, false 20 %, skill +0.15,
moderate+ on MOD reports 28 %. That rule was the follow-up, **#1017**: scored on
41 days of PIREPs it gained nothing and was not landed (§108).

### Measured effect

- This flight (deep replay, landed code): aircraft icing GREEN by majority,
  ECMWF and GFS GREEN (warm cruise), ICON RED alone (light, ~6 min).
- Eval corpus (15 packs, all 8,000–10,000 ft): no icing grade change. Says
  little; there is no winter corpus yet.
- PIREP collector: the table above, landed row.

### What we learned

- **A cloud fraction is coverage, not intensity.** It answers "is there cloud at
  this level?" well (NEG reports sit at 0 %), and "how bad is the ice?" badly. Any
  cover multiplier, column or local, mixes the two. This holds wherever a method
  scales a hazard by cloud cover.
- **The logical fix was wrong in the data.** Scaling by the level's own
  fraction fixed the flight and passed every test, then removed a third of
  the icing pilots reported. A meteorology change that lowers a hazard is
  scored against observations (PIREPs, METARs) before it lands, not after.
- **Check that the miss is real before blaming geometry.** An altitude-mismatch
  explanation was tested by widening the hit window from ±1,000 to ±8,000 ft. The
  gap did not close, so the icing had been removed, not misplaced.
- **One over-call usually has several small causes.** None of the five here
  was RED alone: band, column cover, "no icing" edge levels, widening across
  0 °C, and one moderate point naming the stretch. Each knob was replayed
  separately on the pilot's pack to find its share.
- **The digest and the card must read the same zones.** Two pictures of the same
  icing on one briefing is a defect, not a nuance.

---

## 89. ICON visibility on the native-grid feed: `rh_icon`, briefings and snapshots (#979 phase 3)

**Date:** 2026-11-23 · **Issue:** #979 · **Builds on:** §78 (no VIS on v1), §80 (methods and promotion bar)

### Context

The briefing switches to DWD's native-grid feed (`WB_ICON_FEED=v1`) before the
lat-lon files end on 2026-11-30. v1 has no VIS, so under §78 alone ICON would
grade on ceiling only and read ceiling-free fog or haze as VFR. Owner, 23 Nov:
ship the feed switch and the derived visibility together, so pilots never see
a ceiling-only ICON; the method can change later if the experiment says so.

### Choices

- **`rh_icon`** (2 m RH curve fitted to ICON's own VIS, §80) fills
  `visibility_m` on every ICON hour of a v1 briefing slot. Scores on
  2026-11-09..23 (14 days, 361,902 scored hours, D0-D2 promotion bar vs DWD
  VIS on the same hours): PASS. CSI at D0 / D1 / D2 / D3+, rh_icon vs native:
  < 1.5 km 16/18/15/11 vs 16/16/13/9; < 5 km 24/25/22/18 vs 27/26/22/18;
  fog 16/17/14/10 vs 15/15/12/8. FAR < 5 km 63 vs 64. Covers every hour (only
  T2m/Td2m needed).
- **Rejected for now:** `icon_blend` (min of sw99 and rh_icon) is a near tie,
  ahead at D0-D1 on < 5 km, behind at D2+ and on FAR, and it needs
  lowest-model-level cloud water the briefing path does not fetch. It is the
  one that sees visibility lost to rain or snow in unsaturated air; rh_icon
  does not, and November had few snow events to score that. Revisit with
  winter data. `rap_blend` passes the bar only because the bar tests < 5 km
  and < 1.5 km: it forecasts < 8 km almost everywhere (POD 93, FAR 82).
- **One table, one method per model**
  (`analysis/visibility/selection.py::DERIVED_VISIBILITY_METHOD`), applied
  only when the slot reads the v1 feed: on legacy, DWD's VIS is used and
  nothing is derived, so the two never mix in a slot. Open-Meteo fallback
  points keep Open-Meteo's own visibility (GRIB fills empty fields only).
- **Snapshots too, with provenance (2026-11-26, #974).** The forecast-map /
  area-outlook / alternates snapshots fill `visibility_m` the same way when
  they read the v1 feed (`_icon_rows`, same table, same rule: only where DWD's
  VIS is missing), so map and briefing agree on ICON. Each such row records
  the method in `airport_forecast_snapshots.visibility_method` (migration
  122; NULL = the model's own). The experiment scores `native` only on NULL
  rows, so a derived value is never scored as DWD's. The standard
  verification scores (`tasks/scoring.py`: flight category and visibility
  error vs METAR) deliberately do include the derived value on v1 rows, since
  that is what pilots see. The mini stays on the
  legacy feed until 2026-11-30; the droplet's in-process alternates search
  was already on v1 since the briefing switch and had no ICON visibility
  until this. Snapshots carry the lowest-level inputs, so `icon_blend` would
  work there, but one method per model holds across both paths.

### To measure

The experiment (`experiments.toml`, `icon-derived-visibility`) keeps scoring
every method against METARs. After 2026-11-30 there is no native baseline:
the check becomes rh_icon (and the others) against METARs, with ECMWF's
native visibility as the outside reference.

## 90. Layer edges stay at level altitudes; the merge/split flip is accepted (#869)

**Date:** 2026-11-26 · **Issue:** #869 · **Related:** #866, #861, #539

### Context

CAT layers (Ri, E-Shear) and icing zones take their edges from the altitude
of their first and last pressure level. Only a zone thinner than 1,000 ft is
centred to ±500 ft (`e_shear._MIN_ZONE_HALF_FT`,
`thin_layers.MIN_LAYER_HALF_THICKNESS_FT`). So whether a cruise altitude
near an edge counts as "inside" can depend on whether the layer was merged
or split, not on the atmosphere. Example: LSGS→EGTF at 10,000 ft on coarse
ECMWF, where 700 hPa alone is `[9462, 10462]` (cruise inside) but merged with
925–850 it is `[2523, 9962]` (cruise outside).

### Choice

**Keep today's rule** (owner decision, 2026-11-04). No uniform margin on
every edge, and no extension halfway to the neighbouring level. A uniform
±500 ft margin (decided 2026-10-22, then withdrawn) would add exposure
everywhere to fix a flip that only matters within a few hundred feet of an
edge; the halfway extension adds about 1,700 ft per edge on coarse tables.

### Accepted consequence

A cruise altitude within a few hundred feet of a layer edge can flip between
inside and outside when the grouper merges or splits layers. The turbulence
advisory reads Ri layers only (`base_ft <= cruise <= top_ft`), and the icing
advisory reads `icing_zones` only; E-Shear and SFIP bands are display-only.
Revisit if a pilot report or replay shows a grade moving on such a flip.

## 91. Airport values stay on the bilinear GRIB blend; no terrain-matched cell (#924)

**Date:** 2026-11-26 · **Issue:** #924 · **Related:** #912, #914, §61

### Context

Since #912 (briefings) and #914 (airport snapshots and verification, live
2026-10-24/25), ICON's airport surface values come from our GRIB decode as a
bilinear blend of the 4 surrounding cells, with no elevation correction. They
used to come from Open-Meteo's `cell_selection=land`, which picks the land
cell whose model terrain best matches the spot. The worry was that valley and
coastal fields would lose their valley fog or sea-breeze side.

### Measured

Airport verification (`verification_daily_stats`, `source='standalone'`, D0
and D1, 608 airports), ICON against ECMWF as the control (its source did not
change), 2026-09-24 to 10-23 vs 2026-11-01 to 11-23. Full analysis and
tables:
[#924 comment](https://github.com/roznet/flyfun-weather/issues/924#issuecomment-7190698681).

- **Flight category hit rate:** ICON gained on ECMWF in every terrain class:
  median −2.9 pp excess drop on flat airports, −3.3 pp coastal, −4.3 pp
  mountain/valley. The class differences are not significant.
- **Temperature:** no net change in the mountains (Norwegian fjord and valley
  fields worse by about 1 °C, Sion and Samedan better by about 2 °C). The one
  weak sign is coastal: 26% of coastal airports worse by more than 0.2 °C
  against ECMWF, vs 10% of flat ones (median +0.05 °C). That fits a sea cell
  sometimes landing in the blend.

### Choice

**Keep bilinear at the airports**, the same as en route, so the surface and
the column stay on one model, run and terrain. No Open-Meteo request for the
two airports, and no terrain-matched cell.

### If it is ever revisited

The worst airports are islands and fjord-side fields (Greek islands, Madeira,
the Azores, the Channel Islands, northern Norway), not high ones. The fix to
try would be a land-preferring blend (drop sea cells from the 4-point
weights), not an elevation correction.

## 92. Compare view: models agree on CAT and inversions within ±1,000 ft (#1043)

**Date:** 2026-11-29 · **Issue:** #1043 · **Related:** #1044
**Status:** Web compare view; phones follow in #1044

### Context

The compare view now shows how many models agree at each point and altitude
(texture tiers: all / most / one or a few), counted on the server
(`analysis/compare_agreement.py`). For icing and clouds, agreement is exact
overlap. CAT and inversion layers are thin (often a few hundred feet), and two
models that put the same shear layer 500 ft apart would never overlap, so the
view would call every CAT layer a one-model opinion.

### Choice

- A model **agrees** with a CAT or inversion interval when it has that layer
  within **±1,000 ft** of it (`TURBULENCE_TOLERANCE_FT`). The tolerance widens
  who agrees, not what is drawn: only altitudes where some model really has
  the layer are painted.
- The denominator is the models **with data at that point** (out of domain,
  past the horizon, or no native field for an NWP-only method), so a missing
  model never reads as disagreement.
- Tiers: `all` = every model with data, `most` = more than half, `some` = at
  least one and half or fewer.
- Colour = the **majority severity**: per-model values sorted descending
  (absent = 0) at index `floor(N/2)`, the value more than half reach. In a
  `some` interval that is zero, so the colour is the value every model that
  has it reaches (one model: its own).
- Icing adds a dashed outline where the worst model is moderate or above and
  worse than the colour drawn.
- Convection counts a model as firing from `low` up; `marginal` does not count
  (the single-model view does not draw it either).

### Accepted consequence

±1,000 ft is a display judgement, not a verified vertical error of the CAT
diagnostic. Two genuinely distinct layers whose edges are less than 1,000 ft
apart count as agreeing. Nothing is graded from this view; advisories are
unchanged.

## 93. SFIP realigned with Belo-Pereira (2015), behind `WB_SFIP` (#1049)

**Date:** 2026-11-29 · **Issue:** #1049 · **Status:** `paper` is the code default and SFIP the default icing method since #1154 (§109); `WB_SFIP=legacy` still selects the old form

### Context

SFIP called nearly every saturated supercooled level SEVERE. A review against
the source (Belo-Pereira 2015, Meteorol. Appl. 22:705, eq. 3, Fig. 4, Tables 3
and 7) found two departures doing most of it: temperature was added as a
weighted term (0.35·M_T) instead of multiplying the rest, and the CLW curve
reached 0.3 at 0.01 g/kg where the paper's linear curve gives 0.025. A
saturated level at -5..-14 °C started at 0.49 before any liquid; about
0.006 g/kg of CLW then made it SEVERE. The thresholds alone were not the cause
(severe 0.55 in both). On a synthetic set of in-cloud supercooled levels:
57 % SEVERE legacy, 13 % faithful SFIPO.

### Decision

`WB_SFIP=paper` (`analysis/sounding/sfip.py`):

- SFIPO `M_T × (0.35·M_RH + 0.20·M_ω + 0.45·M_CLW)`; no omega → M_ω = 0.
- M_CLW linear to 1 at 0.4 g/kg; M_ω the paper's curve (1 at ≤ -0.5 Pa/s,
  -0.4 at +1 Pa/s).
- Thresholds from Table 7: LIGHT at trace-or-greater 0.25, MODERATE 0.35,
  SEVERE 0.55.
- No cloud water: SFIP2 `M_T × M_RH`, LIGHT 0.45, MODERATE 0.80, capped at
  MODERATE, because the paper finds T and RH alone cannot separate
  moderate-or-greater icing.
- M_T and M_RH: the paper's Fig. 4 curves (since 2026-11-29, see "Paper
  curves" below; the first version kept ours). M_T 0 at +0.8 °C, 0.2 at 0,
  1 from -4.5 to -12, linear to 0 at -28; at or below FL50 (5,000 ft MSL
  here) the plateau runs up to 0 °C. M_RH 0 at 60 %, 0.75 at 90, 1 at 95 %
  (97 % at or below FL50). Paper mode scores +0.8 to -28 °C.
- Kept ours (stricter than the paper): the in-cloud gate, CLW ≤ 0 → NONE,
  the glaciation factor on CLW, dry-bulb icing type.

Rejected: the paper's SFIP4 for no-omega models (0.55·RH + 0.45·CLW, severe at
0.50), because saturated air alone scores 0.55 = SEVERE. Rejected: changing
only the thresholds (moves almost nothing).

### What still holds

SFIP is a likelihood score. The paper's severity skill is weak (moderate-or-
greater ROC area 0.64) and its thresholds maximise TSS, so even the paper
version calls saturated supercooled cloud MODERATE readily. SFIP grades the
icing card only for `icing_method = sfip_nwp` profiles; elsewhere it is the
cross-section band, Skew-T panel and compare layer.

### Going live

Replay on the Mac with both values: `scripts/sfip_replay_compare.py` (corpus
and staging) and `scripts/icing_pirep_collector.py score` (US PIREPs, #1003).
Flip to `paper` on the droplet if SEVERE drops sharply without SFIP's TSS
falling, then record the numbers here.

### Replay 2026-11-29 (not flipped yet)

`sfip_replay_compare.py`, in-cloud supercooled levels SEVERE, legacy → paper:

| set | ECMWF | GFS | ICON | Météo-France | UKMO | GEM |
|---|---|---|---|---|---|---|
| corpus (15 packs) | 61 → 0 % | 23 → 3 % | 26 → 15 % | 76 → 0 % | — | — |
| staging (271 packs) | 37 → 3 % | 13 → 1 % | 14 → 3 % | 63 → 0 % | 67 → 0 % | 55 → 0 % |

Staging cruise band (±1000 ft): 119 of 868 pack × model worst grades fall
(36 SEVERE → NONE, 34 SEVERE → MODERATE, 24 SEVERE → LIGHT); none rise.

US PIREPs (#1003, 14 days, 2,901 icing / 821 NEG, nearest column), legacy → paper:
skill +0.21 → +0.19 (POD 53 → 42 %, false 32 → 23 %; 95 % ranges overlap);
moderate-or-worse on NEG 31 → 18 %, on LGT 52 → 37 %, on MOD 55 → 40 %;
skill inside model-liquid cloud +0.08 → +0.11. Mixed against the flip rule:
SEVERE drops sharply and skill holds within noise, but fewer MOD reports get a
moderate call. Owner's decision.

Windy cross-check (17Z 11-29, ~800 points over France; Windy on the ECMWF 06Z
run, ours the 00Z control forecast, so positions differ by a run). Windy's
altitude stops (2000/3000/4200/5500 m) are our 800/700/600/500 hPa levels, so
the comparison is level for level. SEVERE share at 700 hPa: legacy 18 %, paper
8 %, Windy 1 % (600 hPa: 20 / 7 / 0 %); MOD+ at 700: legacy 21 %, paper 18 %,
Windy 16 %. Windy's grade rises with RH and the presence of cloud water but
not with its amount, and it almost never says SEVERE. Where Windy has icing
and every one of our methods says none, our 00Z column mostly has no cloud
water (81 of 96 points): a run difference, not a formula one. One method
difference: supercooled cloud at -0.5..-1 °C (800 hPa, RH 95 %, CLW 0.02 g/kg)
is MODERATE on Windy and NONE for us, because M_T is 0.2–0.4 there and the
paper form multiplies by it.

### Paper curves (2026-11-29)

The first paper mode kept our M_T and M_RH, and the PIREP score showed what
that cost once M_T multiplies: below -14 °C our M_T (0.30 at -17, 0.09 at -20)
cut SFIP to 11 % POD (legacy 36 %), and 150 of the 333 icing reports paper
stopped flagging were there. Decision (owner, 2026-11-29): `WB_SFIP=paper`
follows the paper in full on the curves too — Fig. 4 M_T and M_RH with the
FL50 split, scored from +0.8 to -28 °C (`membership_temperature_paper`,
`membership_rh_paper`; `compute_sfip_level` takes `altitude_ft`).

US PIREPs, same 14 days, known altitude, nearest column:

| | POD | false | skill (95 %) | mod+ on NEG / LGT / MOD | SEVERE share of flags |
|---|---|---|---|---|---|
| legacy | 53 % | 32 % | +0.21 (+0.17..+0.25) | 31 / 52 / 55 % | 86 % |
| paper, our curves | 42 % | 23 % | +0.19 (+0.15..+0.22) | 18 / 37 / 40 % | 46 % |
| paper, paper curves | 46 % | 25 % | +0.20 (+0.16..+0.24) | 22 / 40 / 46 % | 50 % |

By model temperature (skill; MOD reports called mod+), legacy → paper curves:
0..-2 °C +0.16 → +0.09 (50 → 32 %, n = 172 icing / 133 NEG); -2..-5 +0.25 →
+0.24; -5..-14 +0.25 → +0.25; -14..-20 +0.14 → +0.13 (34 → 22 %; with our
curves it was +0.07 and 5 %).

Replay with the paper curves, in-cloud supercooled levels SEVERE legacy →
paper: corpus ECMWF 61 → 0 %, GFS 23 → 3 %, ICON 26 → 18 %, Météo-France
76 → 0 %; staging ECMWF 37 → 4 %, GFS 13 → 1 %, ICON 14 → 3 %, Météo-France,
UKMO and GEM → 0 %. Staging cruise band: 127 of 868 pack × model worst grades
change, 4 of them upward. Windy level check (above): SEVERE at 700 / 600 hPa
9 / 8 % (Windy 1 / 0 %, legacy 18 / 20 %).

Known limit: just below freezing above FL50 the paper's own M_T is small
(0.2 at 0 °C, 0.38 at -1 °C), so supercooled cloud at 0..-2 °C scores low
(skill +0.09 against legacy's +0.16 on a small sample). That is the method,
not our implementation. The gates stay stricter than the paper: in-cloud
gate, CLW ≤ 0 → NONE, glaciation factor on CLW.

### Where `paper` still differs from the paper

Everything else in `WB_SFIP=paper` is the paper's (eq. 3 weights, Fig. 4
curves, Table 7 thresholds). These are the remaining departures, each a
decision, not an oversight:

| Departure | Paper | Ours | Why | PIREP-tested |
|---|---|---|---|---|
| In-cloud gate | none: the M_T multiplier and the curves do the gating | a level scores only inside an NWP cloud layer (full/interp) or a DD cloud layer (proxy) | keeps SFIP bands on the same cloud as the cross-section; clear-air levels never carry icing | no |
| No cloud water | SFIPO still scores RH and ω when CLW = 0 (up to 0.55 = SEVERE with saturated ascent) | CLW ≤ 0 → NONE (#807) | a model that resolves no liquid is not forecasting icing; stricter than Ogimet-NWP's glaciation floor | no |
| Glaciation factor | not in the paper | M_CLW × glaciation factor when ice is present | thin liquid in an ice-dominant mix is not a full liquid load | no |
| No ω (ICON) | SFIP4 = M_T × (0.55·M_RH + 0.45·M_CLW), SEVERE at 0.50 | SFIPO with M_ω = 0, SFIPO thresholds | with SFIP4, saturated air alone scores 0.55 = SEVERE | indirectly (ICON is not in the US PIREP set) |
| No cloud water at all (AROME, UKV, GEM; ECMWF off-GRIB) | SFIP2 = M_T × M_RH, SEVERE at 0.85 | SFIP2, capped at MODERATE | the paper finds T and RH alone cannot separate moderate-or-greater icing | no (US set is ECMWF with CLW) |
| Trace category | trace-or-greater at 0.25 | trace shown as LIGHT (no TRACE grade in `IcingRisk`) | never hide icing the paper would flag | n/a (label only) |
| Humidity reference | ECMWF native RH (over water above 0 °C, over ice below -23 °C, mixed between) | RH recomputed from T and Td over water (MetPy, `thermodynamics.py`) | one RH for every model; reads slightly drier in the mixed-phase range, so it errs low | no |
| FL50 split | pressure altitude | level altitude, ft MSL | the column has no pressure altitude per level; within a few hundred ft of FL50 | n/a |

The first three are where a future PIREP variant (about 4 min each on the
collector snapshot) would say whether going fully paper adds skill.

## 94. IAR: icing severity from the ice accretion rate, shadow only (#1051)

**Decision.** Add a fifth icing method, **IAR** (Ice Accretion Rate), that
grades severity from how fast ice would build up on a leading edge rather than
from a likelihood score. It is computed on every sounding
(`analysis/sounding/iar.py`, `SoundingAnalysis.iar_zones`,
`DerivedLevel.iar_mm_h`) and scored on the US PIREPs next to the other methods
(`scripts/icing_pirep_score.py`). **No advisory reads it**: live grades do not
change. Plan: `designs/plans/icing-accretion-severity.md`.

**Why.** The likelihood indices separate "icing / no icing" far better than
"how bad" (Belo-Pereira 2015: SFIP ROC 0.82 for any icing, 0.64 for moderate or
worse), yet the card reads their MODERATE / SEVERE as severity. The FAA / NWS
intensity scale is an accretion rate, and we already have the main input, the
model's supercooled liquid water.

**Formula.** Makkonen (2000) / ISO 12494 for a cylinder, thickness rate
`α1 · LWC · V / ρ_ice`, with `α1` from the Finstad et al. (1988) fit (inertia
parameter K, Langmuir parameter φ). Sticking and freezing efficiencies are 1:
dry rime growth, an upper bound near 0 °C.

| Choice | Value | Why |
|---|---|---|
| Reference airspeed | 140 kt TAS | a typical GA cruise; the card would recompute at the flight's speed |
| Droplet MVD | 20 µm | classic stratiform value (FAA Appendix C); models do not publish it |
| Leading edge | 3-inch (7.62 cm) cylinder | the standard reference body |
| Ice density | 880 kg/m³ | hard rime (Politovich 2003 uses 820 rime / 917 glaze) |
| Temperature range | -25 < T < 0 °C | same span as SFIP |
| Gate | in cloud (NWP layers when the model has an envelope, DD layers otherwise), LWC > 0 | a level without the model's liquid water says nothing about accretion |
| Light / moderate / severe | 6.35 / 25.4 / 76.2 mm/h (¼, 1, 3 in/h) | Jeck 2001, Politovich 2003 |
| Trace | 1 mm/h up to light, shown as LIGHT | no TRACE grade in `IcingRisk`; detection is not lost |

At the reference values, 0.2 g/m³ of liquid near -5 °C is about 26 mm/h, just
moderate; severe needs about 0.6 g/m³.

**Known limits.** Model LWC is a grid-box mean and NWP schemes deplete
supercooled liquid, so IAR will under-call where the model is too dry; freezing
efficiency 1 over-calls in the glaze range near 0 °C. The scorer therefore
repeats the severity table above and below -5 °C. The US PIREP set is ECMWF
only: GFS and ICON liquid water is not validated by it. No LWC (AROME, UKV,
GEM, ECMWF outside GRIB): no IAR.

**PIREP-tested.** Not yet: the scorer rows (`IAR`, and `SFIP-paper` next to
`SFIP` legacy) are built and wait for a run on the collector database. An
`IAR-aircraft` row grades each report at its reporter's class speed (SEP 120,
MEP 160, SET 200, MET 220, JET 280 kt TAS; unknown type at 140), to show whether
the aircraft's speed improves the match; it keeps the 3-inch edge and no
kinetic heating, so its jet reports over-call (#1054). The gate
to go further (display, then the card in shadow) is that IAR separates moderate
from light reports better than SFIP without losing detection.

## 95. ECMWF day 8: in briefings, not on the forecast map

**Date:** 2026-12-08 · **Order:** ECMWF 28831, live from the 2026-12-07 18Z run

ECMWF now delivers the 00/12Z runs to 192 h (they stopped at 168 h from the
2026-04-22 amendment). The registry horizon (`_ECMWF_HORIZON` in
`fetch/freshness/registry.py`) is 192 h for 00/12Z, so:

- a D-8 flight gets the full briefing and digest; the trimmed long-range regime
  starts at D-9 (`ecmwf_grib_horizon_days()` = 8);
- the "high-resolution guidance first covers this flight from" date and the
  trip "decidable" boundary move a day earlier;
- a far-out from-scratch pack becomes ECMWF-eligible at about D-8.

Briefing decode already read the horizon from the files on disk, so it used
day 8 as soon as it arrived.

**Not changed: the forecast map stays D+0..D+6** (`ECMWF_MAX_STEP_H = 168` in
`tasks/forecast_grid.py`). D+7 would be a two-model (GFS + ECMWF) day at 06/12/18Z
only, about 1/7 more snapshot rows per cycle, for a lead time where HRES skill is
low. Revisit as its own change if pilots ask for it.


## 96. 3D Synoptic snapshot: heights, H/L, towers, icing proxy, front links (#1071)

**Date:** 2026-12-12 · **Code:** `src/weatherbrief/atmos3d/` · **Design:** [atmos3d.md](../atmos3d.md)

The 3D view (#1070) draws only what the server derives here. It is a picture of
the model, not a grade: nothing in it feeds an advisory, and the route icing and
convective cards stay the authority.

- **Heights.** `deg0l`, `degm10l`, `hcct`, `cbh` are metres above the MODEL's
  ground; MSL = AGL + `z(sp)` from the `gh` column (`model_surface_height_m_grid`,
  the vectorised twin of §21/#487's scalar), never SRTM. Sentinels: `deg0l`,
  `degm10l`, `cbh` ≥ 9999 m are none; `hcct` only the literal 9999 (±0.5),
  since real tops exceed it (#807). A negative `deg0l` is kept.
- **Rates.** `cp`/`tp` are accumulated since init: the rate is the difference
  against the previous available a1 step over the real gap (1 h to +90, 3 h to
  +144, 6 h after). P0 assumed 1 h, which triples the rate past +90 h.
- **H/L.** On the wide `msl` frame (35–72°N × 45°W–40°E): Gaussian σ 1.5 cells
  (NaN-aware), extremum of a ±250 km window that is ≥ 80 % valid, closed when a
  250 km ring rises ≥ 1 hPa everywhere or a 450 km ring ≥ 2 hPa (a ring counts
  only when ≥ 80 % of it is on data). On the frame's outer row or column it is
  "centre outside", kept only if the valid part (≥ 40 %) of its 450 km ring
  rises ≥ 2 hPa, so a plain gradient along the edge is not a low. Same-kind
  centres within 500 km: the deeper wins. The 40 % edge share and the edge
  test itself are this PR's choices, not the plan's.
- **Towers.** The briefing's native firing gate, `cp` rate >
  `_FIRING_PRECIP_MM_H` (0.1 mm/h, imported), with or without `hcct`; CAPE is
  not a firing signal. 8-connected groups; groups over 20,000 km² cut into
  5 × 5-cell tiles. A column only when the group's highest `hcct` top reaches
  **FL180** (`COLUMN_MIN_TOP_FT`, a starting value to tune on a summer run);
  base = median `cbh`. `cp` without `hcct` is precipitation only. Rejected: the
  P0 rule (`hcct` and (`cp` ≥ 0.3 or CAPE ≥ 300)), which drew 75–154 shallow
  shower columns per step, median top FL90–110, at chance distance from cold
  fronts.
- **Cloud phase / icing proxy.** Phase from `clwc`/`ciwc`: none below 1e-6
  kg/kg, liquid or ice above a 90 % share, mixed otherwise. Icing proxy = cloud
  ≥ 30 % with 0 ≥ T ≥ −20 °C **and** liquid or mixed phase. Rejected: the
  temperature band alone, which tinted nearly all December mid-level cloud.
- **Front links and symbols.** Lines are the 2D overlay's (`default` gate,
  200 km minimum, same function). A 925→850 (850→700) segment links when both
  ends are within 300 km of one same-type line of the next level and the
  matched stretch is ≤ 3× longer; gaps stay open. The matched upper line is the
  cold side: cold-front triangles point away from it, warm-front semicircles
  toward it; no match, no symbol; none on quasi-stationary fronts.

- **Tower strength and lightning (#1072 follow-up, 2026-12-12).** Each column
  carries its group's max `mucape` and ECMWF lightning density
  (`max(litoti, litota1)`), and a display `strength`: the briefing's CAPE ladder
  (`_CAPE_THRESHOLDS` via the public `cape_tier`) — HIGH+ (≥ 1000 J/kg) strong,
  MODERATE (≥ 300) or any lightning (stored value ≥ 0.01 km⁻² day⁻¹) moderate,
  else weak. Tuned for ECMWF 0.25° `mucape` and lightning, the only model the
  scene draws, on one case (12 Dec 2026), not a calibration. No CAPE field with
  lightning: CAPE counts as nothing (moderate at most); neither field: no
  strength, a neutral grey. Why not the top-based
  `tower_risk` alone: on 12 Dec 2026 12Z the NW UK/Ireland winter showers
  (MUCAPE 10–70 J/kg, no lightning, `cp` ≤ 1.5 mm/h) came out "high" because one
  grid point of deep `hcct` sets the group's top, while the eastern-Med storms
  of the same step had 270–740 J/kg and lightning. Display only: no briefing
  grade changes. The group-max top itself (vs a percentile) is unchanged and
  open.

## 97. 3D Synoptic snapshot for ICON-EU (#1077)

**Date:** 2026-12-12 · **Code:** `src/weatherbrief/atmos3d/icon.py` · **Design:** [atmos3d.md](../atmos3d.md)

Same scene and rules as §96, from DWD's native-grid ICON-EU (00Z/12Z, 0–117 h
every 3 h). Where ICON differs, the choice:

- **Sampling.** Each lattice point takes its nearest native cell (the model's
  own value), the rule of the ICON Hewson grid (#974), not the barycentric
  sampling route points use. Fronts and the scene then sit on the same values.
- **Heights.** `HZEROCL`, `HTOP_CON`, `HBAS_CON` are already m MSL. A negative
  `HZEROCL` (DWD's "no 0 °C level above ground") is put on the model's ground,
  as ECMWF's 0 m AGL would be. `HTOP_CON`/`HBAS_CON` ≤ 0 are none. Ground is
  `z(sp)` from the `FI`/`T`/`RELHUM` column and `PS`, the §96 rule, not `HSURF`.
- **−10 °C level.** ICON has no `degm10l`: the highest −10 °C crossing of the
  `T`/`FI` column above the ground, linear in height; the ground if the lowest
  level above it is already colder; none if the column never gets that cold.
- **Phase, no icing proxy** (superseded by §101 for steps with model-level
  cloud water; still the rule for a step built without it). No condensate on pressure levels: phase from
  temperature in cells drawn as cloud (`CLC` ≥ 30 %): liquid above 0 °C, ice
  below −20 °C, mixed between. The icing bit is never set for ICON: on
  temperature alone it would mark nearly all mid-level cloud (§96 rejected
  that band for ECMWF), and two models side by side would differ by method,
  not by weather. Model-level `QC`/`QI` is the upgrade path if ICON should
  carry one.
- **Rates.** `TOT_PREC` and `RAIN_CON + SNOW_CON` (mm accumulated) against the
  previous published step: 1 h to +78 h, 3 h after.
- **Precipitation type.** `WW` mapped onto ECMWF's WMO 4.201 codes: drizzle and
  rain (incl. showers and thunderstorms; thunderstorm with hail, 96/99, too:
  hail is not ice pellets and the set has no hail code) 1, freezing rain 3, snow 5, rain and
  snow 7, ice pellets 8, freezing drizzle 12, everything else 0.
- **Towers.** ICON's columns carry no `mucape` or lightning (CAPE and
  lightning fields are not fetched), so they have no `strength` and draw
  neutral grey; the ECMWF-tuned ladder above is not applied to ICON.
- **Wide `msl`.** ICON's own `PMSL` wherever ICON-EU reaches, nodata outside
  (the far north-west of the wide frame). Never ECMWF's field: the scene stays
  one model.

## 98. Cloud Tops: only BKN / OVC decks block getting on top

**Date:** 2026-12-13 · **Code:** `src/weatherbrief/analysis/advisories/cloud_top.py`

Cloud Tops now counts a layer only when its coverage is BKN or OVC, the same
set VMC at Cruise treats as IMC. FEW and SCT layers never flag a point,
whatever their tops.

- **Why.** The advisory asks "could the pilot get on top if needed?". A FEW/SCT
  field is not a deck to climb over: the pilot stays clear of it visually.
  Before this, any layer counted, so a scattered cumulus field with tops above
  a 5,000 ft ceiling graded RED while VMC at Cruise on the same route said
  "mostly clear" (EGJA→EGHO 2026-12-17, GFS tops to 18,873 ft over 80 %).
- **Same rule as VMC at Cruise.** One coverage gate for the cloud axis, so the
  two advisories cannot disagree about which layers matter.
- **Not changed.** Scattered convective cloud building above cruise is still
  graded, by the convective advisories and VFR Feasibility, not by Cloud Tops.
  Margin, extent thresholds and the reachable-layer filter (base ≤ cruise +
  margin and ≤ ceiling) are unchanged.
- **Effect.** Cloud Tops can only move down (fewer flagged points), never up.

## 99. 3D Synoptic icing: SFIP-paper severity volume for ECMWF (#1087)

**Date:** 2026-12-13 · **Code:** `analysis/sounding/sfip.py` (`sfip_paper_grid`), `atmos3d/clouds.py` (`icing_severity`) · **Design:** [atmos3d.md](../atmos3d.md)

The 3D view's yes/no icing proxy (§96) becomes a graded volume, `icing_<p>`
0–3 (none / light / moderate / severe), for ECMWF. Display only: nothing
feeds an advisory, and the route icing card stays the authority.

- **One definition of SFIP.** `sfip_paper_grid` is the NumPy twin of
  `compute_sfip_level(mode="paper")`: same curves (written operation for
  operation, not `np.interp`, so a score that lands on a threshold such as
  24.95 rounds the same way), gates (+0.8 > T > −28 °C, CLW ≤ 0 → none),
  glaciation factor (`glaciation_factor_grid`, same floor) and Table 7
  thresholds 25 / 35 / 55. Tested equal to the scalar on 380k combinations
  spanning every gate and on 20k random cells.
- **`paper` pinned for 3D**, without reading `WB_SFIP`. `legacy` calls nearly
  every saturated supercooled level SEVERE (§93), so the volume would be solid
  red. The route keeps following `WB_SFIP`, so until the droplet flips to
  `paper` a route band and the 3D volume can differ in severity on the same
  level; they share inputs and formulation family, not the switch.
- **In-cloud gate: the cell's own cover ≥ 30 %** (`CLOUD_MIN_PCT`, the proxy's
  and the puffs' threshold). The route gates with `is_in_cloud_layer` (the
  model's cloud layers along a profile), which a grid cell does not have.
  Expect the 3D volume to show icing at a few levels the route skips (thin or
  broken cover the layer builder merges away) and the reverse at layer edges.
- **Inputs per level:** ECMWF `t`, `r` (used as the route uses it: the route's
  RH comes from `r` through a Magnus dewpoint and back), `clwc`/`ciwc` in
  g/kg, `w` as ω, and `gh` in ft for the FL50 branch (the route uses the
  level's altitude MSL too).
- **Levels: 1000–400 hPa** (the issue said 925–400). 1000 hPa added for
  winter freezing stratus and fog over the lowlands, where GA meets
  supercooled cloud right after take-off; an all-zero array costs ~100 bytes
  gzipped. 300 hPa and above are always colder than −28 °C. **900 / 800 hPa
  not added as drawn levels** (issue step 6): they would add cloud puffs
  and heights to every layer, not just icing, and the look and size need a
  real run to judge. Left for after Brice has seen the volume.
- **Kept:** the phase byte's proxy bit is still written, so phones (PR 1091,
  reading the proxy) and older readers keep working; the web draws the proxy
  only for steps without any `icing_<p>`.
- **ICON:** done in §101 (#1100): model-level `QC`/`QI` give ICON the same
  volume, scored without ω.

## 100. Observed radar heights: an echo top is not a cloud top (#1093)

**Date:** 2026-12-13 · **Code:** `src/weatherbrief/observed/radar_profile.py`, `designs/radar-volumes.md`

The cross-section's `observed-radar` layer draws the single-site radar
volumes along the route in height: echo cells, echo top (18 dBZ) and core top
(45 dBZ). It is display only.

- **Echo top, not cloud top.** Radar sees precipitation-sized particles. Cloud
  continues above the echo top, often thousands of feet, and non-precipitating
  cloud has no echo at all. The layer, its legend and its readout say "echo
  top", never "cloud top", and it never replaces `observed-tops` (satellite).
- **Three states.** Each cell is a dBZ, clear (a beam passed and saw nothing)
  or not seen (no beam: below the lowest tilt, above the highest, or out of
  range). Not seen is hatched, never drawn as clear; a top with not-seen air
  above it is "or higher".
- **Nearest radar wins.** Where several radars see a cell, the nearest one's
  value is kept (narrowest beam, least overshoot), not the max over radars;
  within one radar the tilts merge by max.
- **Beam-depth fill, the coarse side.** A sample fills the full 1° beam depth
  at that range, so far from the radar an echo looks taller than it is, by up
  to half a beam width (~4,000 ft at 150 km). Tops therefore err high, which is
  the conservative side for a pilot avoiding rain; the 18 dBZ threshold is the
  usual echo-top convention.
- **Display only.** No advisory, grade, live alert or digest sentence reads
  these heights. A later step that wants to may only after a corpus check.

## 101. 3D Synoptic cloud shade, and ICON cloud water from model levels (#1100)

**Date:** 2026-12-15 · **Code:** `atmos3d/clouds.py` (`cloud_shade`), `atmos3d/icon.py` (`read_condensate`) · **Design:** [atmos3d.md](../atmos3d.md)

Display only, both models: nothing feeds an advisory or the route.

- **Shade = cloud above, not cloud thickness.** Cloud droplets scatter all
  wavelengths alike, so cloud is white; it looks dark where little light gets
  through, i.e. under a large optical depth (∝ condensate path). The scene is
  mostly seen from above, where a thick cloud's top is its brightest part, so
  the cue is how much cloud lies **above** a puff, between it and the sun:
  W = Σ (`clwc` + `ciwc`) Δp / g over the column levels above plus half the
  level's own layer (kg/m²), shade
  = 1 − exp(−W / W0), W0 = 0.3 kg/m². Deep fronts and showers read as grey
  cores and bases, tops and thin layer cloud stay white. Grid-mean condensate
  (what both models give), no droplet size, no sun angle: a picture cue, not
  radiative transfer.
- **First curve, Brice tunes it** (decided 12-15): one saturating curve and
  one grey range (0.97 lit → 0.35 darkest, clients' `SHADE_GREY_*`) for both
  models, so a difference between ECMWF and ICON is weather, not method.
  **Tuned 12-15** on ECMWF 12-15 12Z: with the own layer left out and 0.5 as
  the darkest grey, the 3D view looked all white (the grey sat at 925–700 hPa
  under lit tops). Now half the own layer counts (a thick deck greys at its
  own level, a thin one barely) and the darkest grey is 0.35.
  Precipitation (rain, snow) does not count, only cloud water and ice.
- **ICON cloud water from model levels.** ICON's pressure-level files carry
  no condensate (§97), so the build fetches the briefing's model-level
  `QC`/`QI`/`P` (levels 35–74) and interpolates them in log pressure onto
  the 3D levels with the briefing's own function. Same cache keys as
  briefings, so the two share hours. ICON then goes through ECMWF's code:
  phase from condensate (replacing the temperature phase), the proxy bit,
  SFIP-paper `icing_<p>` and `shade_<p>`.
- **ICON SFIP without ω** (decided 12-15), as briefings score ICON
  (`full_no_vv`): no `OMEGA` per level is fetched. Parity: on the same level
  inputs the grid and the route scalar give the same severity cell by cell
  (`tests/test_atmos3d_shade.py`). Two input differences from the route
  remain: the 3D build reads ICON's pressure-level `RELHUM` where the route
  derives RH from model-level `qv`, and the cloud gate is the cell's
  cover ≥ 30 % (§99), not the route's layers.
- **No cloud above about 300 hPa for ICON** (decided 12-15): the briefing
  slice tops out at model level 35. Cirrus above it does not darken ICON
  puffs, and ICON's 250/200 hPa levels have no condensate (phase there falls
  back to temperature). ECMWF counts its 250/200 hPa `clwc`/`ciwc`, so in
  deep cirrus ICON can look slightly lighter than ECMWF; accepted to keep
  one download slice for both uses.
- **Missing columns are not "no cloud".** A step without them keeps the
  §97 rules and says so in its header (`rules.condensate: "missing"`).

## 102. Stepped cruise levels: each segment graded at its own level (#1106)

**Date:** 2026-12-17 · **Code:** `analysis/flight_path.py` (`_compute_stepped_path`), `analysis/advisories/__init__.py` (`cruise_level_ft`) · **Design:** [flight-path.md](../flight-path.md)

- **The level in force, as flown.** A card evaluating a route point reads the
  level the path actually holds there (`level_ft_at`), not the requested one:
  when the aircraft cannot reach a requested level before the next change or
  the descent to the destination, the advisories grade the altitude it can
  reach, and the plan says so ("only N ft reachable"). Owner decision
  2026-12-17: an impossible profile flies the highest plausible altitude and
  always starts and ends at the fields.
- **Change starts at the waypoint** (ICAO Field-15 meaning), at the
  aircraft's normal climb / descent rate (iced factor as for #1005).
- **Whole-route numbers** take the highest level (vertical cost model top)
  or the distance-weighted mean level (cruise TAS, mitigation search centre).
  A mitigation on a stepped flight says "climb / descend" only when the
  proposed altitude is above / below every planned level.
- **Single-level flights are unchanged** (same path, same hash, same grades).


## 103. A METAR is compared with the model at its own time, and its age bounds the §44 rule (#1105)

**Date:** 2026-12-19 · **Issue:** #1105 · **Amends:** §44 rule 4 (in `briefer_v7`, not yet the default) · **Code:** `tasks/route_weather.run_observation_comparison`, `analysis/taf_reading.read_taf_trend`, `configs/weather_digest/prompts/briefer_v7.md` · **Design:** [metar-taf-route-weather.md](../metar-taf-route-weather.md)

### Context

EDMA→EDMS 2026-12-15, built 06:17Z for an 08:15Z departure: the 05:50Z EDMA
METAR (OVC022, MVFR) was compared with the models at 08Z and reached the
digest as `[SIGNIFICANT] EDMA: METAR MVFR vs model VFR`. The digest led with
"observations are worse than the models at departure"; the models' clearing
by 08Z was right (SCT028 at 08:20Z). The neighbours' TAFs said BECMG to
SCT/FEW from 08 to 11Z, but the LLM only saw their category at the ETA.

### The decision

- **The comparison is made at the METAR's observation time** (the model hour
  nearest it), and carries the observation time, the gap to the ETA and the
  model's category at the ETA. The digest line names them:
  `[SIGNIFICANT] EDMA 0550Z (2.4 h before ETA): METAR MVFR vs model VFR at 06Z; model VFR at ETA 0815Z`.
  With no model hour within 90 min of the METAR (outside the fetched window),
  the ETA hour is used and named as such.
  Wind comparison and visibility difference move to the same hour; the UI's
  Model column and agreement icon follow (they sit beside the METAR).
- **The model category at the METAR hour is graded like the advisories'**:
  a sounding analysed on that hour's levels, cloud axis resolved on the
  profile's `cloud_source`, reconciled with the model's diagnostics. The
  route's own soundings exist only at the ETA.
- **No visibility difference against a capped METAR** (9999 = 10 km or more)
  when the model has as much or more.
- **The TAF line carries a trend**: BECMG/FM groups starting by ETA + 1 h
  (in-progress ones included) with the category once complete, and a
  direction from the prevailing category now to the one after the last
  change. ETA + 1 h, not later: enough to show a change under way at the ETA
  without narrating the afternoon.
- **Prompt (`briefer_v7`)**: §44 rule 4 holds for an observation within about
  **1 h** of the ETA, and at any gap while that airport's own TAF at the ETA
  agrees with it. Earlier, when the airport's TAF at the ETA (or nearby TAF
  trends without one) and the models both show improvement, the digest says
  what was observed, when, and that it is expected to improve; never "worse
  than the models at departure" from a report hours before. 1 h, the low end
  of the issue's 1–2 h: the conservative side, since a later observation
  keeps the colour-raising rule.

### Status and validation

`default.json` stays on `briefer_v6` until an `/eval-digest` run with
`--prompt configs/weather_digest/prompts/briefer_v7.md` shows no loss on
cases where an early observed-worse METAR did persist. The comparison and TAF
trend changes reach every prompt at once (they are context, not rules).

### Rejected options

- **Comparing with the latest METAR at the ETA, flagging only its age:** keeps
  the mixed-time category the LLM reads as "at departure".
- **Reusing the ETA sounding at the METAR hour:** mixes an 08Z deck with 06Z
  diagnostics; the ceiling would be neither hour's.
- **A trend from the hourly TAF strip (`taf_hours`):** a category per hour
  only shows a BECMG once complete, so the 08–11Z clearing was invisible at
  an 08:15Z ETA + 1 h.

---

## 104. Corridor cloud is display only (#1131)

**Date:** 2026-12-22 · **Status:** built; updated by §112 (a profile can opt in to grading on the corridor).

The cross-section can show the most cloud in a 30 km line across the track
(15 km each side), and a graded version faded by how much of the corridor is
cloudy ([cloud-corridor.md](../cloud-corridor.md)). It is a picture of the
worst case nearby, for the pilot to judge.

- **Nothing graded reads it**: advisories, ceiling, icing, the digest and the
  soundings stay on the route. The values sit on
  `RoutePointAnalysis.corridor_cloud_layers`, outside `SoundingAnalysis`.
- **Default view stays Route only**; no profile option.
- **Missing samples are unknown, not clear**: a level needs half its samples.
- **Corridor cover never below the route's** (the route point is a sample, and
  the layer builder takes the max of both), **nor its layers thinner**: a layer
  ends at its own category's bound, so route SCT 47 % drew 3,400 ft where
  corridor BKN 51 % drew 145 ft, and 14 % of the route's ECMWF cloud depth was
  missing from Max on the first real briefing. The corridor layer is extended
  to the route layer's edge. Rejected: ending every corridor layer at the FEW
  bound, which draws a thicker layer than the route even when the cover is
  the same.

**Rejected:** feeding the corridor maximum into the ceiling or the cloud
advisories (would raise grades for cloud the route never meets; out of the
issue's scope); a disc around each point (the issue chose the line, which is
what is flown past); averaging the corridor (hides the worst case the view is
for).

## 105. Debrief: "heavy showers en route" only on a 3 NM track band (#1145)

**Date:** 2026-12-24 · **Status:** built · **Code:** `observed/sampler.sample_track_band`,
`debriefs/report.on_track_class` / `_route_phrase` · **Design:** [debrief-report.md](../debrief-report.md)

The observed lane reads the strongest echo in a 10 NM disc around each route
point (the storm alert band, §41). That answers "what was near", and the
headline used it to say "Heavy showers en route that the forecast did not
have" for a 40 dBZ echo 8 NM off the track while the aircraft saw light rain.

- **On track = within 3 NM of the route line**, over each point's piece of
  route (halfway to each neighbour), so the pieces tile the route. The issue
  asked for 2-3 NM; 3 because the line is the filed route, not a recorded
  track, and a shower the aircraft clipped must not read as "near".
- **Heavy (41 dBZ) on the band → "Heavy showers en route"**, as before,
  including `differs_from_forecast` and the `heavy_precip_observed` reason.
- **Heavy only in the disc → "Heavy showers near your route"**: no
  `differs_from_forecast` (the aircraft need not have been in it, so it is no
  miss and no push of its own), reason `heavy_precip_nearby` (the flight stays
  interesting).
- **No band known** (recorded before it, band without coverage) counts as
  near: the data can't support "en route". A stretch whose band radar saw
  only in part (`partial`) is heavy or rain on track if a seen piece says so,
  and unknown, not clear, if the seen pieces are dry. Lightning stays a
  10 NM signal.
- **Planned times say so**: "… at the planned times". A shower moves several
  miles in half an hour; on `time_base: planned` the place on the track is a guess.

**Rejected:** a 2.5 NM disc around each point (points are up to 10 NM apart:
half the track unseen); the 5 NM disc already sampled (wider than asked, and
zero width midway between points); the peak's position in the 10 NM disc (one
pixel: a secondary heavy echo on the track would be missed).

## 106. Corridor icing is display only, worst per level from each sample's own column (#1137)

**Date:** 2026-12-25 · **Status:** built; updated by §112 (a profile can opt in to grading on the corridor).

In the 30 km corridor views the cross-section's Ogimet-NWP and SFIP bands show
the worst icing on the 15 samples across the track
([cloud-corridor.md](../cloud-corridor.md#corridor-icing-1137)). Same rule as
§104: a picture of the worst case nearby, for the pilot to judge.

- **Nothing graded reads it**: the icing advisory, digest and soundings stay on
  the route (`RoutePointAnalysis.corridor_icing`, outside `SoundingAnalysis`;
  a test pins identical advisories with and without it).
- **Each sample runs the route's own functions on its own column**, then the
  worst per level is kept. Never a column of per-level maxima: max cover from
  one sample with max cloud water from another invents icing nobody meets.
- **Route CAPE** for every sample (convective scaling), since a per-sample
  CAPE was not stored. Off-route samples get no band-cover diagnostics, so
  Ogimet-NWP scales by the sample's own deck cover.
- **Missing is unknown**: a level needs 8 of 15 known samples for a share;
  corridor icing is never below the route's (the route zones are always in).
- **Graded never hides moderate or severe**: opacity floor 0.6 (light 0.25),
  so moderate in 1 of 15 samples stays clearly visible.
- **Only within 2 h of the point's pass** are icing samples kept, to bound the
  sidecar; other hours show route icing.

**Rejected:** Ogimet-DD, IENG and SLD in the corridor (need the full sounding
per sample, not stored; they stay on the route and the app says so); averaging
the corridor (hides the worst case).


## 107. Fronts shown to everyone, not in the overall grade (#196)

**Date:** 2026-12-25 · **Status:** built · **Code:** `advisories/fronts.py`
(`affects_grade=False`), `profile_defaults._SCALAR_DEFAULTS`

`auto_front_detection` is on by default, so every profile that never set it
gets the front advisory and overlays. The advisory is informational, like
frost (§69): its colour is shown, but the overall assessment, its reason and
the digest's grade leave it out.

- **Why show it:** the lines have been scored against the DWD and Met Office
  analyses since 20 Nov 2026 (`/front-review`, 83 chart times).
- **Why not grade on it yet:** owner's call. That scoring measures where the
  lines are, not whether the advisory's AMBER / RED match the flight. The weather
  on a front is already graded by the cloud, icing, convective and wind advisories.
- **Applies to everyone**, including profiles that had fronts on before: their
  front advisory used to count and no longer does.
- **The digest sets the grade when there is one**, so the exclusion there is a
  prompt rule (`briefer_v6` / `v7`), not code.


## 108. Icing cover: gating by the level's own cloud fraction gains nothing, §54 stays (#1017)

**Date:** 2026-12-26 · **Status:** rejected, no code change · **Closes the question left by:** §54, §88

§88 left one candidate: a level ices only if the model's own cloud fraction
there is ≥ 10 %, and cover no longer scales the severity. Four days of US
PIREPs liked it. Scored on 41 (16 Nov to 26 Dec 2026, #1003 collector, ECMWF,
nearest column, 14,081 reports with a known altitude: 10,969 icing, 3,112 NEG;
95 % ranges from resampling whole days):

| Ogimet-NWP | POD | false | skill | change vs §54 | moderate+ on MOD / LGT / NEG |
|---|---|---|---|---|---|
| **§54 `max(band, deck)` scaling (kept)** | 41 % | 23 % | +17.6 | | 33 / 30 / 16 % |
| unscaled, no extra gate | 43 % | 25 % | +17.9 | +0.2 [−0.3, +0.7] | 40 / 37 / 21 % |
| unscaled, fraction ≥ 10 % (#1017) | 43 % | 25 % | +17.9 | +0.2 [−0.4, +0.8] | 40 / 37 / 21 % |
| unscaled, ≥ 15 % | 41 % | 23 % | +17.5 | −0.1 [−0.9, +0.7] | 39 / 34 / 19 % |
| unscaled, ≥ 20 % | 38 % | 22 % | +16.6 | −1.1 [−2.1, −0.1] | 36 / 32 / 17 % |
| unscaled, ≥ 30 % | 34 % | 19 % | +15.1 | −2.5 [−3.8, −1.3] | 32 / 28 / 15 % |
| unscaled, any cloud liquid | 41 % | 24 % | +17.5 | −0.2 [−1.0, +0.6] | 39 / 35 / 20 % |
| scaled by the level's own fraction (§88) | 33 % | 18 % | +15.1 | −2.6 [−3.7, −1.5] | 20 / 18 / 9 % |

**Why not land it**, although skill is no worse and moderate detection is higher:

- **The gate is nearly redundant.** It changes 42 of 14,081 reports, because the
  NWP cloud envelope already needs ≥ 12.5 % cover (`_MIN_COVER_PCT`).
- **Dropping the scaling raises every grade, not the right ones.** Moderate+
  goes up 6.7 points on MOD, 6.3 on LGT and 4.9 on NEG; MOD vs LGT separation
  moves +0.4 [−0.7, +1.8]. More amber and red, no better information.
- **It misses the flight that started it.** The EKRK level (§88) had a 15 %
  fraction and passes. A 20 % gate blocks it, but on such reports (cover ≥ 70 %,
  own fraction < 20 %) POD falls from 20 % to 11 %.

IENG gives the same answer (unscaled + 10 % gate: −0.1 [−0.4, +0.1]).

§88's reading, that cover is coverage and not intensity, still stands. Removing
it from the severity does not help by itself, because what is left (the
temperature curve) does not tell moderate from light either.

**Where the misses are instead:** the cold end. Between −20 and −14 °C
Ogimet-NWP catches 4 % of the reported icing, and that band holds 22 % of all
icing reports. The stratiform index is zero below −14 °C by construction.
The model's cloud there still separates icing from NEG (AUC 0.69 for its cloud
fraction, the same as at −14 to −3 °C; 0.54 for the index). **Addressed by
§109 (#1154):** SFIP-paper, now the default, catches 30 % there (+11.1 skill).

**Limits:** ECMWF over the US only, so nothing here is about ICON; the EKRK and
winter-pack replays were not run. NEG reports are less systematic than icing
reports: compare rows, don't read POD and false as true rates. The scoring
script was not kept.

## 109. SFIP-paper is the default icing method; SFIP SEVERE is shown but does not set the colour (#1154)

**Date:** 2026-12-27 · **Issue:** #1154 · **Status:** implemented · **Updates:** §93 (default now `paper`), §108 (cold-end gap)

### Context

US PIREPs (#1003 collector, ECMWF, 16 Nov to 27 Dec 2026, known altitude,
−20 to 0 °C, 11,078 icing / 3,136 NEG, 95 % ranges resampling whole days):
SFIP-paper POD 47 % / false 27 % / skill 20.6 against Ogimet-NWP 41 / 23 / 17.6,
**+3.0 [+1.7, +4.2]**. By model temperature: 0 to −3 °C −4.6 [−8.0, −1.1]
(worse), −3 to −14 °C a tie, −14 to −20 °C +11.1 [+7.2, +15.2] (POD 30 % vs
4 %: the Ogimet stratiform index is zero there, the gap §108 left open). Below
10,000 ft the two tie. Moderate+ on the 40 SEV reports 62 % vs 38 %.

But SFIP SEVERE is called too often to be RED on the card: 10 % of NEG, 22 %
of LGT, 27 % of MOD, 38 % of SEV reports; 15 hits in 2,813 SEVERE calls.
Saturated air (0.35) plus gentle lift (0.20, full at −0.5 Pa/s) already reach
the 0.55 SEVERE threshold with almost no cloud water. The signal still rises
with reported severity, so it stays visible.

### Decision

1. **Default** `ENGINE_METHOD_DEFAULTS["icing_method"] = "sfip_nwp"`, and
   `WB_SFIP` defaults to `paper` in code (`legacy` still selectable). Profiles
   that stored a method keep it; sparse profiles (§ profile-settings, #1059)
   follow the new default.
2. **Formula and displays unchanged.** SEVERE stays in the SFIP zones,
   cross-section, Skew-T and 3D view.
3. **Card** (`aircraft_icing.grade_stretch`): a stretch whose SEVERE comes only
   from soundings graded on SFIP (`IcingPoint.method_id == "sfip_nwp"`) is
   graded by the moderate rules (duration with `short_other_min`, escape);
   the text says "severe icing possible" and where. One SEVERE point from any
   other method (Ogimet, IENG, DD) makes the stretch RED as before. SLD stays
   RED whatever the method.
4. **Solver** (`icing_cell_cost`): SFIP SEVERE costs 6 for FIKI (moderate 3,
   light 1), so it is crossed only when nothing cheaper exists; never a wall.
   For non-FIKI it stays a wall, like moderate (non-FIKI is only ever priced
   through light rime).
5. **No cloud water → Ogimet-NWP**, in the resolver
   (`tasks/advise._resolve_sounding`), not in the SFIP formula. The analysis
   stores `SoundingAnalysis.model_cloud_water` (any derived level with cloud
   liquid water, interpolated included); with `sfip_nwp` and `False`, the
   sounding grades on `icing_ogimet_nwp_zones`, stamps
   `icing_method_effective = "ogimet_nwp"` and `icing_sfip_fallback = True`.
   Per sounding, never per level. Old packs (`None`) keep SFIP; so does a
   sounding without the model's own cloud envelope (Ogimet-NWP cannot run).
   Applies to profiles that chose SFIP explicitly too. Today only UKV (the
   UKMO slot) has no cloud water. The card appends "graded with Ogimet-NWP"
   to that model's detail; the SFIP layer keeps showing SFIP.
6. **Digest:** the prompt prints SFIP SEVERE zones as `severe-possible`
   (`prompt_builder._icing_risk_label`), and `briefer_v6`/`v7` carry a rule
   that it never turns the briefing RED on its own. The digest resolves the
   same way as the card (`resolve_waypoint_analyses`, #1013).

### Why without cloud water Ogimet

Same PIREPs, ECMWF columns with cloud water and ice removed: SFIP-paper skill
−6.2 [−8.9, −3.5] below 10,000 ft and −9.4 [−16.0, −3.1] at 0 to −3 °C
against Ogimet-NWP. Owner decision 2026-12-27.

### Rejected / out of scope

- Changing the SFIP formula (ω weight, a cloud-water floor for SEVERE: with
  CLW ≥ 0.25 g/kg SEVERE would fall to 2 % of NEG but also 18 % of SEV).
- SEVERE setting the colour again: revisit when the collector holds a few
  hundred severe reports (about one usable a day now).
- IAR as a severity source (#1051).

### Limits

The PIREPs test ECMWF over the US only; ICON and GFS rest on a replay of 152
eval flights (April to October: 25 grades eased, none worsened; the 10 that
turned green were mostly Ogimet cloud where the model has little or no liquid).
GFS and ICON liquid water has not been checked against icing reports. The 0 to
−3 °C band is SFIP's weak spot (M_T 0.2 at 0 °C above FL50, §93).

### Winter replay (2026-12-27, after merge, before deploy)

110 prod briefings, one per flight, 26 Nov to 27 Dec, re-run on main at
`b39fbfe9`: explicit Ogimet-NWP (old default) vs the new default. Icing card:

| Graded as | green / amber / red, old | new | eased | worsened |
|---|---|---|---|---|
| non-FIKI | 74 / 2 / 34 | 76 / 3 / 31 | 4 | 1 (green → amber) |
| FIKI | 74 / 36 / 0 | 76 / 34 / 0 | 3 | 1 (same flight) |

- **Winter does not get redder.** 24 AMBER FIKI cards have a model saying
  "severe icing possible"; none is RED.
- **UKV:** same grade as before on all 13 briefings that have it, all through
  the Ogimet-NWP fallback.
- **ICON sees less than before.** It is green while ECMWF flags icing in 10 of
  100 briefings (5 before; non-FIKI); GFS in 7 of 107 (5 before). Partly ECMWF
  flagging more. Which model is right is not known.
- The three cards that turn green: twice ICON alone dropped out and ECMWF was
  already green, once GFS alone and ECMWF stayed AMBER.

## 110. A radar storm the briefing forecast is not "worse than the briefing" (#792, from #791)

**Date:** 2026-12-29 · **Status:** built · **Code:** `analysis/forecast_compare.py`,
`live_significance.mark_briefing_forecast` / `_storm_row`, `live_glance._headline`,
`live_highlight._vs_briefing` · **Design:** [live-observation-layer.md](../live-observation-layer.md)

Every storm row was `worse` from a "none" baseline, so a flight briefed with
scattered convection read "1 worse since the briefing" for the very cells it
was briefed on (#791, example `edld_ehmz_egtf-2026-10-17-df08`). The pilot's
question is "is this what I was briefed?".

- **Forecast at a storm** = a model's Convective advisory ribbon is AMBER or
  RED within ±10 NM along the route of the storm's current place (#791 option
  B). The ribbon is already the per-point risk at or above `min_risk`, so no
  new lane field. Convection the advisory set aside (tops below the cruise
  clearance) reads green, so a storm there reads "not forecast".
- **Any model counts**, and when the models that had it are not more than half
  of those that graded the place, the words name them: "as briefed by GFS and
  ICON" (owner, 2026-12-29). A cluster row is forecast only when each of its
  storms was.
- **Unknown is not "not forecast"**: no lane, or no model graded the place,
  leaves the row as before.
- **Only against the briefing.** From a live-start baseline (a D-1 pack with
  no observations) a storm is a change since tracking began, forecast or not,
  and the headline is as before. The highlight says nothing about a cell set
  with any unknown cell in it.
- **One point per storm**: the storm's own along-track place (its centroid),
  not the span of a long cell; the ±10 NM tolerance covers most of a cell.
- **A cluster names only the models that had every storm in it**; GFS on one
  storm and ICON on the other reads "not forecast".
- **The row's message carries the words**, so an alert or push for a storm
  row reads "… · as briefed" too: intended, it is what the pilot wants to
  know about that cell. Rows are matched by key and value, never by message,
  so the suffix appearing or going does not make a new row or alert.
- **Rows name the models, a headline over several rows may not.** When every
  forecast row has the same minority wording the headline repeats it; when they
  differ it says "as briefed by some models" (the highlight facts too), and the
  rows below carry the names.
- **Annotation only.** The row stays `worse`, tier and alerts unchanged (§41),
  `worsened_count` unchanged. Only the glance headline, the highlight facts
  and the agent block read it as briefed. No re-grading.
- **The highlight's contradiction check is a review flag**, not a rejection
  ("as briefed" in the text without it in the facts): the owner's 2026-10-10
  rule keeps rejection to the shape of the line.

**Rejected:** a new `as_briefed` change direction (the apps decode the
direction and would break); projecting the storm to the abeam time first (the
±10 NM tolerance already covers the drift of a 20 kt storm in 30 min, and the
projection is a logged estimate, never acted on, §41); dropping forecast storms
from `worsened_count` (the Android pill would read "Stable" above a red storm row).

## 111. The IFR card folds in IFR availability at both ends (#863)

**Date:** 2026-12-29 · **Issue:** #863 · **Status:** implemented · **Updates:** §22 (same pattern, a third axis)

### Context

`ifr_feasibility` graded only the weather at each end. At LSZF (no IFR
procedures, MVFR departure) it said GREEN beside a `departure_feasibility`
AMBER, and the digest followed the GREEN. Same gap at the arrival when
`approach_feasibility` was RED.

### Decision (owner, 2026-11-04 and 2026-12-29)

1. Per end, `worst(weather, availability)`, **no cap**: the departure side can
   only reach AMBER because its card never goes RED; the arrival side can reach
   RED (no IAP at IFR, below best-case minima, out-of-limits tailwind with no
   circling ceiling).
2. Availability is the sibling card's own per-model function, never re-derived:
   `grade_departure_model`, `grade_arrival_model`.
3. The IFR card prints its own short clause on that end, inside its
   `AirportClause` (#823 consensus still works).
4. A data gap (`None`, `lookup_failed`, `coverage_gap`) changes nothing: the end
   keeps its weather grade, no text (#391). Zero procedure rows in a surveyed
   country is not a gap (`AirportApproaches`).
5. GB departure exemption carries over (departure only).
6. A switched-off Departure or Approach Feasibility card still feeds the IFR
   card, with catalog defaults: the profile switch decides which cards show,
   not what the composite knows (same as convection and icing).

### Consequences

A GREEN IFR card now also means "IFR is available at both ends, as far as the
procedure data says". The altitude table passes the lookups so its IFR row
matches the card. `eval_workbench/rerun.py` passes `AIRPORTS_DB` and recomputes
airport conditions from the pack's route, so a corpus replay grades this axis;
where that variable is unset (cloud) the axis is a gap and the replay shows no
change.

Replay before landing (2026-12-29, 286 eval packs, availability off vs on): six
aggregates changed (four GREEN to AMBER, one GREEN to RED, one AMBER to RED),
every one an arrival with no published approach and at least one model below VFR.


## 112. Corridor grading: opt-in per profile, half the corridor counts (#1138)

**Date:** 2026-12-29 · **Status:** live since 30 Dec 2026, opt-in in web Settings, replay done ·
**Code:** `cloud_corridor.build_corridor_graded_cloud`, `corridor_icing.build_corridor_icing_graded`,
`tasks/advise._apply_corridor` · **Design:** [cloud-corridor.md](../cloud-corridor.md#corridor-grading-1138) ·
**Updates:** §104 and §106 for profiles that turn it on

A profile setting `corridor_grading` (off by default, in no starter profile)
grades en-route cloud and icing on the 30 km line across the track. Off, §104
and §106 hold unchanged: nothing graded reads the corridor.

- **Cloud:** per level, OVC counts when at least half the known corridor
  samples are overcast, BKN when at least half are broken or more; the level
  takes that category's lower bound (87.5 % / 50 %), never below the route's
  own cover. Lesser cover in the corridor never counts. Unknown levels keep
  the route. The ceiling is recomputed with the route's derived levels and LCL.
  The "Max" view's single-sample OVC (the 2,000 ft red in the issue's what-if)
  is exactly what this rule does not grade.
- **Icing:** per level, the corridor's risk is the highest one that at least
  half the known samples reach (the route sample included); fewer than 8 of 15
  known counts as the route. Only where that is above the route's own risk is a
  band added to the route's zones. The route's zones are never replaced, so
  SLD flags and SFIP SEVERE handling (§109) are untouched, and the escape reads
  the same zones as the grade. Ogimet-NWP and SFIP only (the corridor carries
  no others).
- **Scope:** points from 5 NM after departure to 5 NM before arrival; the
  airport ends, airport ceilings and the observation comparison stay on the
  route. Cards: cloud top, VMC cruise, VFR feasibility (cloud), aircraft icing,
  FIKI, icing escape, IFR feasibility (icing). Convective character and
  freezing precipitation read the deck as context and stay on the route.
- **Models without corridor data** (UKV, AROME, GFS, an unsampled ICON
  variant) keep their vote, graded on the route. Each model's line says
  "within 15 km of track" or "on route" (Brice, 29 Dec).
- **Time scan:** a candidate time that grades fewer points on the corridor than
  the planned time is refused, so no time looks better only because it was
  graded on the route. Icing samples are kept within 3 h of each pass (was 2 h)
  to cover the scan's ±3 h window.
- **Digest:** the card headline carries the same words for its
  representative model, and the digest reads the headline. No prompt rule
  changed, and nothing changes for a profile with the switch off.

**Gate:** the switch is offered only after `scripts/corridor_grading_replay.py`
on real winter briefings shows changes that look right on the cross-section.

**Replay (1 Jan 2027):** 251 production briefings of 121 flights fetched 26 Dec
to 1 Jan, graded both ways. Of about 2,080 card lines graded on the corridor, 14
got worse, none better. A card's colour changed on 6 briefings (5 flights). The
corridor raised cloud at 6 % (ECMWF) and 14 % (ICON) of the points, SFIP icing at
3 % and 5 %. No sign of over-warning, on one week of weather; changes were read
from the card texts, not on the cross-section. Brice kept the switch visible.

- A card can still improve when one model gets worse: red / green / amber is a
  three-way tie (worst wins), red / amber / amber is a majority amber. Seen once;
  it is the MAJORITY rule, not the corridor.
- Cloud top can quote a lower maximum top (4 of 248 lines): raising part of a deck
  to OVC splits it, and the card skips the upper part when its base is above
  cruise + margin. The route grade does the same without the corridor. Kept as
  is (Brice, 1 Jan 2027): the top of the overcast is the one to quote when only
  broken cloud lies above it.

**Rejected:** a share below half (the what-if's rough rule: overstated the
2,000 ft deck); replacing the route's icing zones with corridor bands (would
drop route-only attributes like SLD); grading convection on the corridor (part
B of the issue, dropped: the corridor is a few cells of ECMWF/ICON-EU, and
ICON-D2 already uses a 10 NM maximum).
