# IAR: icing severity from ice accretion rate (plan)

> **Status (2026-11-30): Phase 0 scorer and Phase 1 library built, display
> and card not started.** Issue #1051. The method is called **IAR** (Ice
> Accretion Rate), next to Ogimet, IENG and SFIP. `analysis/sounding/iar.py`
> computes it on every sounding (`SoundingAnalysis.iar_zones`,
> `DerivedLevel.iar_mm_h`) for display and scoring only: no advisory reads it.
> `scripts/icing_pirep_score.py` scores it on the US PIREPs next to the other
> methods (meteorology-decisions §94). Depends on SFIP realigned with the paper
> (#1049, §93) and on the US PIREP collector (#1003) for validation. Read
> `designs/icing-models-analysis.md` first: that is how icing is computed today.

## Why

Every icing method we run (Ogimet-DD, Ogimet-NWP, IENG, SFIP) is a **likelihood**
score with severity labels attached by threshold. The literature is clear that
these indices discriminate "icing / no icing" far better than "how bad": in
Belo-Pereira (2015), SFIP's ROC area falls from 0.82 (any icing) to 0.64
(moderate or worse). Pilots read our MODERATE / SEVERE as severity, and it is
the severity that drives the FIKI card's RED.

Severity is a physical quantity: how fast ice builds up on the airframe. The
NWS/FAA icing-intensity definitions are accretion rates, and modern
operational work computes that rate directly from model liquid water
(ICE-T in HARMONIE-AROME, Engdahl et al. 2022). We already store the main input.

The goal: **keep the existing methods for "where is icing likely", and add an
accretion rate that says "how bad would it be for this aircraft".**

## How it works, in plain terms

Ice rate on a leading edge ≈ **liquid water in the air × share of it that hits
× airspeed**, divided by the density of the ice formed.

- *Liquid water content* (LWC, g/m³): supercooled cloud water, from the model.
- *Collection efficiency* (E, 0 to 1): small droplets follow the airflow around
  a blunt edge, large drops and thin edges catch more. E rises with droplet
  size and airspeed and falls with leading-edge size.
- *Airspeed* (V, true airspeed): faster aircraft sweep more cloud per minute.
- *Freezing fraction*: near 0 °C not all the water freezes on impact (glaze,
  runback). Below about -5 °C nearly all of it does (rime).

Rate is then graded with the standard intensity scale: roughly, a quarter inch
of ice in about an hour is light, in about 15 minutes moderate, in about 5
minutes heavy (Jeck 2001, as used by Politovich 2003).

## The formula

Following Makkonen (2000), the ISO 12494 model for a cylinder:

```
dM/dt = α1 · α2 · α3 · LWC · V · D        (kg per metre of cylinder per second)
thickness rate ≈ (dM/dt) / (ρ_ice · D)    (m/s on the leading edge, small-accretion limit)
```

- `α1` collision efficiency of droplets with the cylinder (our E), from
  droplet median volume diameter (MVD), V, cylinder diameter D and air
  viscosity, using the Finstad et al. (1988) empirical fit to the Langmuir and
  Blodgett (1946) trajectories (inertia parameter K and Langmuir parameter φ).
- `α2` sticking efficiency: 1 for liquid droplets.
- `α3` accretion (freezing) efficiency: 1 for dry rime growth; below 1 for
  wet growth near 0 °C, from the Messinger heat balance. First version: α3 = 1
  (an upper bound), with the glaze case flagged as a refinement.
- `ρ_ice`: ~880 kg/m³ for hard rime; 917 for glaze (Politovich 2003 uses
  820 / 917).

The cylinder diameter cancels in the thickness rate, which is simply
`α1 · LWC · V / ρ_ice`: D only enters through `α1` (a blunter edge catches a
smaller share of the drops).

A coarser fallback, useful as a Phase 0 baseline: grade LWC alone against the
per-aircraft LWC thresholds in Politovich (2003) Table 2 (for a 3-inch
cylinder at 700 hPa, -10 °C, 15 µm: about 0.03 / 0.13 / 0.38 g/m³ for light /
moderate / heavy). Same physics, with E and V folded into the thresholds.

## Inputs we have, and what we would assume

| Input | Source today | Gap |
|---|---|---|
| LWC (g/m³) | `DerivedLevel.cloud_liquid_water_g_m3` (CLWMR × air density, `_enrich_lwc`) for ECMWF (Europe GRIB), ICON, GFS / HRRR | None for AROME, UKV, GEM, or ECMWF outside GRIB coverage: no IAR grade there |
| Temperature, pressure | every sounding | none |
| Airspeed | `RouteContext.cruise_groundspeed_kt` at grade time | groundspeed, not TAS; flight-path presets carry climb / descent rates only. First version: groundspeed, or a TAS from the aircraft type when we have one |
| Droplet MVD | not in any model output | assume 15 to 20 µm (tune in Phase 0). Large drops and SLD stay with the SLD work (#411, §84) |
| Leading-edge size | not stored | one GA default (a 3-inch / 7.6 cm cylinder, the classic reference body), per-class later |
| Ice vs liquid split | `ice_mixing_ratio_g_kg`, `glaciation_factor` | already used by SFIP; LWC is the liquid part only, so no extra factor |

Known weakness: model LWC is a grid-box mean and NWP schemes tend to deplete
supercooled liquid (McDonough et al. 2008, cited by Belo-Pereira). GFS carries
less than ECMWF. The rate will under-call where the model is too dry; this is
the main thing Phase 0 must measure. ICE-T fixes it inside the model's
microphysics, which we cannot do.

## How it combines with what we have

- **Where the rate grades: every in-cloud supercooled level with model
  liquid water**, whether or not a likelihood method flagged it. "In cloud" is
  the same gate the method uses for that model (NWP cloud layers where the
  model has them, DD layers otherwise); "supercooled" is -25 °C < T < 0 °C;
  liquid water is LWC > 0. The rate sets light / moderate / severe there, and a
  rate below the light threshold is NONE.
- **Inside method zones**, the zone's severity becomes the IAR grade (a
  high-likelihood level with a tiny rate is LIGHT, not SEVERE). **Outside
  them**, an in-cloud level with a rate at or above light makes a new zone,
  marked as IAR-only so Phase 0 and the replay can count how often the
  methods miss accretion the model's water implies.
- **Levels with no LWC** (no liquid, or a model without the field) keep the
  method's own severity, unchanged.
- **Aircraft-specific.** The rate depends on airspeed, so it belongs at grade
  time (the icing card has the aircraft), not in the aircraft-agnostic
  sounding. The sounding can store a reference rate at a standard speed for
  the cross-section and Skew-T. Same split SLD aloft uses today (computed from
  `derived_levels` when the card grades).
- **FIKI.** The card already decides what a FIKI aircraft may stay in; the
  IAR grade only changes the severity it reads, not the FIKI rules.
- **Shadow first**, like SLD: computed and recorded, card unchanged, until the
  replay says it is safe.

## Phases

**Phase 0: offline score on US PIREPs (no product change).** In
`scripts/icing_pirep_score.py`, add the accretion rate (and the LWC-threshold
fallback) as candidate severity methods on the stored ECMWF columns, with a
sweep over MVD (12 to 25 µm) and cylinder size. Report, per reported class
(NEG, light, moderate, severe): the share graded moderate or worse, the TSS
for moderate-or-worse, and how it compares to SFIP (legacy and paper) and
Ogimet-NWP. Score levels warmer and colder than -5 °C separately: α3 = 1 over-calls in
the glaze range near 0 °C while depleted model LWC under-calls everywhere, and
one pooled sweep would mix the two biases. Also count IAR-only zones
(rate at light or more where no method flagged icing) and how many verify.
Gate to continue: the rate separates MOD reports from LGT reports better than
SFIP does, without losing detection. Decide MVD and cylinder here.

The collector stores ECMWF columns only, so Phase 0 says nothing about GFS or
ICON, whose LWC differs (GFS is drier). Before IAR reads any non-ECMWF model on
the card, check its LWC on the same reports or on the eval corpus replay.

Built (2026-11-30): the scorer has an `IAR` row (reference 140 kt, 20 µm, 3-inch
cylinder) and an `SFIP-paper` row next to `SFIP` (legacy), both SFIP rows
recomputed whatever `WB_SFIP` says. The severity table adds a "MOD vs LGT
skill" column and is repeated for the model at or above and below -5 °C. The
An `IAR-aircraft` row grades each report at its reporting aircraft's speed
(PIREP type → SEP 120 / MEP 160 / SET 200 / MET 220 / JET 280 kt TAS, a typical
speed where icing is met; unknown types at the 140 kt reference), with the
leading edge kept at 3 inches and no kinetic heating, so jets over-call until
the speed follow-up (#1054) lands. The
MVD and cylinder sweep and the LWC-threshold fallback are not built yet: run the
scorer as is first, and add the sweep if the IAR row looks worth tuning.

**Phase 1: library function (built).** `analysis/sounding/iar.py`: pure
functions `collision_efficiency(mvd_um, tas_ms, diameter_m, temp_c, p_hpa)`,
`accretion_rate_mm_h(lwc_g_m3, temp_c, p_hpa, *, tas_kt, mvd_um, diameter_m)`,
`iar_to_risk(rate)` and `assess_iar_zones(...)`, unit tested in
`tests/test_iar.py` against hand calculations and the Finstad curve.
`DerivedLevel.iar_mm_h` holds the reference rate on each gated level and
`SoundingAnalysis.iar_zones` the graded zones (`IarZone`). Trace (1 mm/h up to
the light threshold) is folded into LIGHT so detection is not lost.

**Phase 2: display.** Cross-section and Skew-T show the IAR grade next
to the likelihood bands (web first, then iOS / Android). Compare-agreement
layer if wanted.

**Phase 3: the icing card, in shadow.** At grade time, recompute the rate at
the flight's speed for the zones the card reads; record the IAR-based
grade on `ModelAdvisoryResult.shadow` (as SLD does). Env switch
`WB_IAR=shadow|live|off`. Corpus replay with
`scripts/rerun_advisories_diff.py` on the Mac, then decide live.

**Phase 4 (optional): refinements.** Freezing fraction near 0 °C (glaze),
per-aircraft-class leading-edge size and TAS, a temperature-dependent MVD.

## Decisions for the owner

1. Reference speed for display: one GA value (e.g. 140 kt TAS), or one per
   aircraft class (piston, turboprop, jet)?
2. On the card, does the IAR grade **replace** the method's severity
   inside flagged zones (recommended, once validated), or only **cap** it?
3. Models without LWC (AROME, UKV, GEM): keep their likelihood severity as is,
   or cap them at MODERATE as SFIP paper mode does?
4. Is Phase 2 (display) worth doing before Phase 3, or straight to the card?

## Rejected or deferred

- **Machine learning on PIREPs.** Needs a large labelled set, which only
  exists for the US; deferred until the #1003 archive is bigger.
- **Running ICE-T ourselves.** It is a change to the model's microphysics; we
  consume model output.
- **Using SFIP's value as severity.** That is the problem this plan exists to
  fix.

## References

- Belo-Pereira, M. (2015). Comparison of in-flight aircraft icing algorithms
  based on ECMWF forecasts. *Meteorol. Appl.* 22, 705-715.
  https://doi.org/10.1002/met.1505
- Engdahl, B. J. K. et al. (2022). The ability of the ICE-T microphysics scheme
  in HARMONIE-AROME to predict aircraft icing. *Weather and Forecasting* 37(2),
  205-. https://doi.org/10.1175/WAF-D-21-0104.1
- Politovich, M. K. (2003). Predicting in-flight aircraft icing intensity.
  *Journal of Aircraft* 40(4). Reproduced in the NWS/FAA guide "How to properly
  use an icing forecast":
  https://aviationweather.gov/outreach/How%20to%20properly%20use%20an%20Icing%20Forecast.pdf
- Jeck, R. K. (2001). A history and interpretation of aircraft icing intensity
  definitions and FAA rules for operating in icing conditions.
  DOT/FAA/AR-01/91.
- Makkonen, L. (2000). Models for the growth of rime, glaze, icicles and wet
  snow on structures. *Phil. Trans. R. Soc. A* 358, 2913-2939.
- Finstad, K. J., Lozowski, E. P. and Gates, E. M. (1988). A computational
  investigation of water droplet trajectories. *J. Atmos. Oceanic Technol.*
  5, 160-170.
- Langmuir, I. and Blodgett, K. B. (1946). A mathematical investigation of
  water droplet trajectories. US Army Air Forces Tech. Rep. 5418.
- ISO 12494 (2017). Atmospheric icing of structures.
- McDonough, F., Bernstein, B. C., Politovich, M. K. and Wolff, C. A. (2004).
  The Forecast Icing Potential (FIP) algorithm. AMS 20th IIPS conference.
- Bernstein, B. C. et al. (2005). Current Icing Potential: algorithm
  description and comparison with aircraft observations. *J. Appl. Meteor.*
  44, 969-986.
- FIP risk (2024 AMS extended abstract, probabilistic FIP):
  https://ams.confex.com/ams/104ANNUAL/webprogram/Manuscript/Paper433108/2024_AMS_extended_abstract_FIPrisk_submit.pdf
- WAFS gridded icing severity (Nov 2020 upgrade, ICAO):
  https://www2023.icao.int/WACAF/Documents/Meetings/2021/WAFS/WAFS%20New%20Gridded%20Data%20-%20Nov%202020%20upgrade.pdf

Page numbers, the Finstad coefficients and the Politovich Table 2 values are
to be checked against the originals when Phase 0 is built; the Table 2 numbers
above were read from a text extraction of the NWS guide.
