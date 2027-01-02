# Meteorology Design Decisions

Decisions about how weather signals are read, where there is a real meteorological trade-off. Read this before
changing a threshold, a calibration or a choice between two sources.

- **Current rules** (below): the rules in force, by theme. Start here.
- **Decisions** (§1 to §114): for each one the rule, why, what was rejected and what is still to check.
- **Full history**: [archive/meteorology-decisions-history.md](./archive/meteorology-decisions-history.md) keeps the
  complete text of every section as it stood on 2027-01-01, under the same numbers: measurements, replays, worked
  examples. Read it when the short text does not answer your question. It is frozen: do not edit it.

**Keeping this file short and true**

1. Code and docs cite section numbers. Never renumber or remove a section, and never change a heading.
2. A new decision gets the next number: date, status, **Rule**, **Why**, **Rejected**, **Open**. Aim for under 30 lines.
   Long evidence goes on the issue or PR, with a link.
3. A decision that changes an older one updates that section's status line, and the bullet under Current rules, in the
   same commit.
4. When an **Open** check gets its answer, write the answer in the section and remove the item.

---

## Current rules

### Clouds, ceiling, visibility

- Ceiling = the lower of the lowest BKN/OVC base in the model's own cloud layers and the model's ceiling product, in feet AGL. Dewpoint depression layers only when the model has no cloud data. The LCL is never a ceiling. §1
- Map, alternates and verification rows still use the dewpoint depression ceiling in that minimum. §1
- Model cover to category: FEW 12.5, SCT 25, **BKN 50**, OVC 87.5 %. BKN is stricter than METAR on purpose. §51f
- Layers come from 3D cloud fraction, else GFS band heights, else condensate ≥ 1e-7 kg/kg (HRRR). `None` is no data; `[]` is clear. §23
- GFS averaged cover is placed at the middle of its window. Bands that are dry (RH under 60 / 70 / 70 %) with zero condensate are dropped. §3
- Read a band cover with its own model's limits: NCEP 642 / 350 hPa for GFS and HRRR, 6,500 / 20,000 ft for the others. §54, §23
- A ceiling ≥ 9,999 m means no ceiling, for every model. Convective tops are not cut. §55
- Freezing levels and convective tops are MSL, ceilings are graded AGL. AGL model fields are converted with the model's own terrain, or dropped. §21, §51a
- Missing data is never read as quiet, clear or 0 ft. §51b
- Profiles stop at the model's ground. §51e
- Flat or single-level layers are 1,000 ft thick; other layer edges stay at level altitudes. §86, §90 (icing edges: §88)
- ICON visibility on the v1 feed is `rh_icon`, from 2 m temperature and dewpoint. Another method must first pass the promotion bar. §89, §80
- Cloud Tops: only BKN and OVC layers block getting on top. §98

### Model sources

- Briefing slots are built from GRIB. Open-Meteo fills only empty fields at points GRIB left short. §61, §62
- ICON means ICON-EU or D2: no slot past 120 h or outside the ICON-EU box. §66
- UKV and AROME: the whole route inside the domain and horizon, or no slot. No Open-Meteo fallback. §72, §73
- Map and alternates: the GRIB source chooses the run. ICON rows use D2 first (48 h), then ICON-EU, then Open-Meteo. §70 (details §63-65, §68, §71, §76)
- ICON native grid: three-cell blend for EU, nearest cell for D2. Airports are sampled like the route. §78, §91
- Large-scale rain = (total - convective) x (1 - frozen share) for ECMWF and GFS. Showers include convective snow on ECMWF, GFS and ICON. §74, §62
- ECMWF reaches 192 h (00/12Z) and 144 h (06/18Z). The map stops at D+6. §95
- Parcel values come from our port of MetPy, within agreed tolerances. §43
- Italian radar fills only OPERA "no data" pixels. Off by default in code. §75

### Icing

- One icing card, graded for the aircraft flown; an unknown aircraft grades as non-FIKI. The grade comes from minutes in icing and whether an escape exists. §56
- Short is ≤ 15 min in light rime, ≤ 5 min in anything else. The clock resets only in cruise above 0 °C. "At cruise" is ±1,000 ft. §56, §88
- Non-FIKI is RED when the stretch is long or has no escape. FIKI is RED only when it is both. SEVERE is RED, except from SFIP. §56, §109
- Escape down: 500 ft below the freezing level or the icing cloud base, ≥ 1,000 ft above terrain, never under freezing rain or a warm nose. Escape up: FIKI only. §56
- Default method: SFIP, paper form, LIGHT 25 / MODERATE 35 / SEVERE 55. It says how likely icing is, not how bad. §93, §109
- SFIP SEVERE is shown as "severe icing possible" and graded as moderate. §109
- A sounding without cloud water (today UKV) is graded on Ogimet-NWP, whole column. §109
- Ogimet-NWP and IENG scale by the higher of band cover and deck cover, never by the level's own fraction. §54, §88, §108
- Zones join across neighbouring levels up to 200 hPa, are cut at 0 °C, and end at the last level rated LIGHT or above. §58, §88
- Digest and card read the same icing method. §88
- Large drops (SLD): confirmed RED, aloft AMBER at most (rain water ≥ 1e-6 kg/kg, ≤ −2 °C, ≥ 1,000 ft). Shadow by default, so the card does not change. §84
- Accretion rate (IAR) is computed but read by no advisory. Next decision by 2027-03-31. §94
- The 3D icing volume uses the same SFIP paper form, in cells with ≥ 30 % cloud. Display only. §99, §101

### Precipitation type, freezing precipitation, frost

- Phase at a level: falling species first, then cloud water and ice, then wet-bulb (snow < 0 °C, mixed to 1.3 °C, rain above). §24, §17
- Freezing rain or ice pellets at the surface at any point: that model is RED. Same profile without precipitation: AMBER from 5 % of the route. §9
- ECMWF's own freezing type with ≥ 0.01 mm/h: AMBER at any point, never RED alone, and it keeps the card at AMBER or worse. §82
- Across models, one RED gives at least AMBER, two give RED (this card only). §81
- GFS freezing-rain and ice-pellet flags, and rain below 0 °C at a level, are recorded and not graded on their own. §83, §24
- Frost at departure is information only and never changes the overall colour. AMBER from 2 clear, calm, moist hours at ≤ 3 °C. §69

### Corridor

- The 30 km corridor views of cloud and icing are display only by default. §104, §106
- A profile can opt in to grading on the corridor: a category or icing risk counts when at least half of the known samples reach it. It never lowers a level below the route. §112

### Convection

- **Two axes.** Severity says how bad a cell is; character says whether you can fly around it. Character never lowers the severity card. §15
- **The colour comes from the model's own convection**, by tower top: FL120 LOW, FL200 MODERATE, FL280 HIGH, FL380 EXTREME, adjusted for firing, cover and a strong cap. §14, §18
- **RED:** HIGH at any point reaching cruise, or the model's MODERATE+ over ≥ 50 % of the route. **AMBER:** any MODERATE+ reaching cruise, or LOW and up over ≥ 20 %. Tops ≥ 2,000 ft below cruise do not count. §18
- **Sounding CAPE alone never gives RED.** A quiet or missing model scheme caps it at AMBER. §18, §26a; UKV and HRRR differ, #1175 item 3
- **CAPE tiers:** 50 / 300 / 1000 / 2000 J/kg. With a weak cap, mixed-layer CAPE may lower the tier by one level; a capped loaded gun is never scored on it. §4
- **ICON-D2** uses simulated radar (35 / 45 / 50 dBZ) confirmed by lightning potential or updraft. A melting-layer bright band is not a storm. §19, §71
- **Character:** realized cells on ≤ 15 % of the route ISOLATED, ≤ 40 % SCATTERED (AMBER), more WIDESPREAD (RED). §15; UKV and AROME read "none" today, #1175 item 4
- **EMBEDDED (RED):** a BKN/OVC deck at cruise (±1,000 ft) hides real cells over ≥ 50 NM without a break. §26b
- **One grade, used by all cards.** Only EMBEDDED raises the IFR card, AMBER to RED. §22
- **Digest:** RED severity with ISOLATED or SCATTERED cells is AMBER overall, unless something else is RED. §16
- **Tips** (fly below the cells, change level to leave the deck) are advice and never change a colour. §26d, §30
- **Route extent** is in miles of the part the model could grade, with a 30 NM minimum (or half of that part, if less). §27
- **A front is convective only when its convection is realized.** The parcel top is not a storm top otherwise. §6

### Radar storms

- **Words:** light 18, moderate 30, heavy 41, very heavy 46, extreme 50 dBZ. Say "echo" or "precip", not "rain". §33
- **Storm alert:** ≥ 41 dBZ, ≤ 10 NM off track ahead, reached within 60 min, and lightning, or developing within 5 NM, or closing and reached within 30 min. One ping per storm or stretch. §41, §57
- **Call it a "cell".** "Thunderstorm" needs observed lightning. §41
- **All live alert and push rules** are listed in one table. §41
- **Clutter:** an echo standing alone without rain around it is flagged. It is hidden only at a site flagged on ≥ 2 earlier days in 14, and only with the switch on (off by default in code). §42
- **An echo top is not a cloud top.** It is never used to clear a flight over a storm. §19, §100
- **"Heavy showers en route"** in a debrief needs ≥ 41 dBZ within 3 NM of the route. §105
- **"As briefed":** a model's Convective card was AMBER or RED within 10 NM along the route. Wording only, alerts unchanged. §110

### Turbulence and mountain wave

- CAT tiers: Ri below 0.25 / 0.5 / 1.0 is SEVERE / MODERATE / LIGHT, times `clamp(Δz / 1,000 ft, 1, 2)` for the layer's own thickness. Ri below 0 is MODERATE. §28, §8(c)
- No CAT layer inside the boundary layer. Its top is ECMWF's own `blh`, or the θv walk (+0.5 K) for other models, measured from the model's ground. §28, §29, §31
- Severe CAT at cruise is RED at any extent. In the boundary layer (up to at least 5,000 ft AGL) it is at least AMBER and needs coverage for RED. §25(c), §28
- Turbulence coverage: any risk over 20 % of the route is AMBER; only MODERATE or worse over 50 % is RED. §25(f), §28
- CAT layers merge across neighbouring model levels up to 200 hPa apart; a level measured calm is not bridged, except by Ri within 100 hPa. §59
- E-Shear is drawn, never graded. Shear in kt per 1,000 ft and kt per 100 nm, LIGHT from 40 and MODERATE from 80, no SEVERE. §113
- Strong wind low down (30 kt or more at 2,000 ft above the ground at departure or arrival, or at a cruise below 3,000 ft above it) adds a "likely bumpy below …" line to the turbulence card. It never changes a colour. §114
- Ridge wind, 2,000 ft above terrain over 3,000 ft: 20 kt AMBER, 40 kt RED, and 30 kt RED with a ridge-top inversion or oscillating vertical motion. §11(d)
- Compare view: models agree on CAT and inversions within ±1,000 ft. Display only. §92

### Fronts and 3D

- Fronts are shown to everyone and never count in the overall grade. §107
- Front fields come from each model's own GRIB, 35 to 59.5°N, 17.5°W to 28°E, without interpolation. A model with a hole is dropped for the cycle. §60, §78
- Terrain masks a front cell only where it reaches that pressure level (about 762 / 1,457 / 3,012 m at 925 / 850 / 700 hPa). §7
- Route crossings link between levels within 100 km (925 to 850 hPa) and 170 km (850 to 700), × 1.4 for warm fronts, same kind and same θe sign. §13
- The 3D view is a picture of one model and feeds no advisory. Towers need convective precipitation above 0.1 mm/h and a top at FL180 or higher. §96, §97

### Wind, terrain and flight path

- Open-Meteo vertical velocity is w in m/s and is converted to omega (Pa/s, negative up) once, at ingestion. Unknown unit: dropped. §53
- Mean headwind 20 kt is AMBER, 40 kt RED. Worst convection within 25 nm of an airport: MODERATE AMBER, HIGH RED. §11(a), §11(c)
- En route, snow over 5 % of the route is AMBER and moderate snow over 25 % RED; moderate rain over 30 % is AMBER at most. §11(b)
- VFR: an OVC deck below cruise within 5 nm of either airport is RED, BKN is AMBER. §10
- Descend below icing = the higher of freezing level and icing-cloud base, minus 500 ft; not feasible under 1,000 ft above terrain, over unknown terrain, or with freezing rain. §8(a)
- One flight path per briefing, in the models' median headwind. Icing and cloud are graded on the band flown; without FIKI the rate in ice is × 0.7. Switch: `WB_FLIGHT_PATH`, code default `shadow`. §85, §87
- With stepped levels, each point is graded at the level the aircraft really holds there. §102

### METAR and TAF reading

- A TAF counts only while valid at the ETA. Prevailing applies `FM` from its start and `BECMG` in full once finished (worse of before and after while in progress); the worst temporary group is laid on top, PROB30 included and labelled. §32
- Alternate check, ETA ±1 h: `TEMPO` and `PROB40` count, `PROB30` is shown only. EASA needs an alternate below DH + 1,000 ft or 5 km; FAA below 2,000 ft or 3 SM. §12
- 8,000 m or more is VFR for metric reports and for models; reports in SM keep 5 SM as MVFR. §48
- A METAR's category uses the prevailing visibility, and CB / TCU only from its observed part. §37
- A terminal without reports reads a station: METAR ≤ 10 NM and ≤ 90 min old, TAF ≤ 15 NM, elevation within 100 ft. §49
- Once a take-off is known, TAFs are read at the ETA it gives. §50
- Best runway: lowest crosswind within max(1 kt, 10 % of the wind), then most headwind. §57

### Live changes and alerts

- Changes are measured against the briefing (or the first live fetch), on the first report, both directions. Improvements never alert, and nothing live changes a grade. §34, §35
- Departure (until take-off) and destination alert on worse category, TAF at ETA, TCU / CB / TS, significant weather or wind. Alternates are highlights. §36
- En route, TS / VCTS and significant weather alert. CB / TCU is a highlight while the radar cells cover it. §36, §39, §41
- New, pending (4 h ahead) and newly SEV route SIGMETs alert. A start more than 30 min after arrival, or a reissue of a briefed SIGMET, is a highlight; a reissue that newly reaches within 25 NM of the destination alerts. §35, §37, §38, §40
- A failed SIGMET fetch is not "none". "Cancelled" needs a query at least 30 min inside the validity. §46
- An airport pings only when worse than the worst already alerted on this flight. §45
- A cell already passed does not alert: at once with observed progress, after 30 min on the plan alone. §57
- Push needs Start. Categories push only at the two ends, only to IFR / LIFR, only when worse than known, with no clear. §77
- Other pushed alerts, except cells, push a clear after 2 ticks (about 20 min) and re-arm. Route cells ≥ 5,000 ft below cruise do not push. §47, §77

### Digest and feasibility

- A METAR is compared with the model at the METAR's own time (within 90 min). The observation-age limit of about 1 h is only in `briefer_v7`, not the default. §103
- Digest: one model is not the ensemble; read pilot capability first; same-day observations worse than the models can raise the colour. §44
- The IFR card takes worst(weather, IFR availability) at each end, no cap; a data gap changes nothing. §111
- The area outlook uses simple presets (VFR 1,500 ft / 5 km, floor 1,000 ft / 3 km) and never feeds a briefing grade. §52

---

# Decisions

## 1. Ceiling derivation: DD vs NWP-adjusted cloud layers

**Date:** 2026-04-01, revised 2026-08-16 and 2026-09-27 · **Status:** Current as revised. The original 2026-04 choice (ceiling always from dewpoint depression) is replaced.

**Rule**
- A model's ceiling is `min(sounding ceiling, model ceiling product)`, both in feet AGL (`reconcile_ceiling`, `to_agl_ceiling` in `analysis/airport_conditions.py`).
- The sounding ceiling is the lowest BKN or OVC base of the **resolved cloud source**: the model's own cloud layers when it has them (`cloud_source` defaults to `"nwp"`), dewpoint depression (DD) layers otherwise. `_resolve_analyses` (`tasks/advise.py`) re-points `sounding_ceiling_ft` to `nwp_sounding_ceiling_ft` or `dd_sounding_ceiling_ft`. The METAR-against-model comparison resolves the same way.
- The LCL only raises a deck that starts at the lowest level (`compute_sounding_ceiling_ft`). It is never a ceiling by itself.
- **Revision 2026-09-27:** alternates and the forecast map (`airport_consensus.best_ceiling`) use the same min, then the model cloud base, then no ceiling (VFR). The old last step, `lcl_ft`, is removed.
- NWP percentages do not change DD layers (`_APPLY_NWP_COVERAGE_OVERLAY = False`).
- Datum: sounding, GFS, HRRR and ICON ceilings are MSL; ECMWF is AGL. UKV is AGL too (§72; read as such since 2027-01-01, #1175 item 2: stored UKMO ceiling scores before that are biased low at elevated fields).

**Why**
- One moist level near the sea surface is not a deck. EGJB 2026-08-16: DD gave ECMWF 666 ft (IFR) and ICON 344 ft (LIFR) on a CAVOK day; ECMWF's own low cloud was 0 % and ICON's own ceiling 4,577 ft.
- The first choice kept DD so the two estimates stayed independent. That was given up on purpose: a second estimate that contradicts every cloud product of the model is noise.
- LCL step: on 66,327 snapshot rows where it changed the category, the airport was VFR 95.6 % of the time.

**Rejected**
- DD layers adjusted by bulk cover: makes ceilings that neither source supports.
- An LCL step limited to small spread or high low cover: still 82 to 89 % VFR in the best slices.

**Limits**
- Where the model has no native cloud data, DD is still the only source, so the method can change within a day.
- Snapshots (map, alternates, verification) still store and grade a DD `sounding_ceiling_ft`, while briefings use the NWP layers. Changing it breaks comparison with stored scores, so it needs its own decision. `nwp_layer_ceiling_ft` is stored beside it for scoring.
- Low stratus and fog that the model misses stay an open exposure.

**Open**
- Score DD, native-layer and model ceilings against METARs, then decide the snapshot source.
- The EEKE 2026-04-02 METAR check was never recorded.

## 2. Ogimet icing zone width: convective contribution at moderate CAPE

**Date:** 2026-04-26 · **Status:** Current for the Ogimet methods. Ogimet is no longer the default: SFIP is, since §109.

**Rule.** The convective part of the Ogimet index stays as in the published formula, for Ogimet-DD and Ogimet-NWP (`analysis/sounding/icing.py`).
- Stratiform index: parabola with its peak at −7 °C, zero outside −14 to 0 °C. Convective index: zero outside −20 to 0 °C, needs less moisture at the level than at cloud base.
- CAPE sets the stratiform / convective weights (`_cape_to_cloud_split`): below 100 J/kg 1.0 / 0, below 500 0.8 / 0.2, below 1,500 0.5 / 0.5, above that 0.2 / 0.8. The sum is then halved (§51d).

**Why.** Ogimet zones can look too thick next to GRAMET. That is the formula, not a bug. On LFLW-LEHC (ECMWF, CAPE 510 J/kg) the convective part alone added about 4,500 ft of zone at −17 °C. Zone width by method at that point: Ogimet-DD, Ogimet-NWP and SFIP 8,554 ft, IENG 3,986 ft. Each method has its own convective gate, so the spread is real information.

**Rejected** (calibration choices that need pilot reports first): firing only with convective cover ≥ 25 % (that field is often missing); a narrower −15 to −2 °C band; a lower weight at moderate CAPE.

**Open.** No pilot-report check of the convective part on its own. §108 and §109 scored the whole method.

## 3. GFS cloud diagnostics: window-midpoint interp + RH/condensate gate

**Date:** 2026-05-13, corrected 2026-07-22 (#480), extended 2026-07-26 (#481) · **Status:** Current · **Issues:** #148, #441

GFS publishes the height of its low, mid and high cloud bands only as time averages. The cover used with those heights is therefore the averaged one too (`_PREFER_AVERAGED_PAIRS`, `gfs_idx.py`). The averaging window restarts every 6 h and grows from 1 to 6 h (3 or 6 h after f120). The bulk `cloud_cover_*` fields use the instantaneous values instead (§62).

**Rule** (GFS only, `fetch/grib/fill.py`)
- **A. Time.** Averaged covers are first split into separate windows (`_deaveraged_anchor_knots`), for example mean(0-5) and mean(0-6) give the mean of hour 5 to 6. Each value sits at the middle of its window, with linear interpolation between, at every hour. Values are clamped to 0-100 %. Missing inputs fall back to the published value.
- **B. Heights are never interpolated.** Base, top and top temperature come from the neighbour with more cover. Below 5 % (`_GFS_LAYER_DROP_THRESHOLD_PCT`) a gap hour loses the band; a native hour loses the geometry but keeps its cover number, because 0 % (clear) must not become unknown.
- **C. Dry-layer gate** (`apply_gfs_rh_condensate_gate`). A band is dropped when its highest RH is under 60 % (low) or 70 % (mid, high) **and** cloud water plus ice is exactly zero. With no condensate data at all, nothing is dropped.
- Convective and boundary-layer bands are not gated. Boundary-layer cover is averaged, so A applies to it; convective cover is instantaneous.

**Why**
- The trigger was a 100 % deck at FL180-222 at 14Z, where RH was 11-26 % and condensate zero. It was an average of 06-12Z carried forward.
- Interpolating the published nested averages directly invents cloud: three hours of false overcast before a deck that arrives at the window restart.
- ECMWF and ICON publish instantaneous cover. The gate would fight their physics.

**Rejected**
- Forward fill, or interpolation at the step time: puts the average at the wrong time.
- Dropping the averaged cover and computing cover from RH and condensate: cleaner in the end, but a much larger change that needs calibration. Left as a follow-up.

**Known limit:** the gate does not recompute `ceiling_ft`, so the ceiling of a dropped deck can stay.

**Open:** check that the 60 % low gate does not remove real marine stratocumulus (SW England or Brittany, stable day).

## 4. Convective risk: regime discrimination, realizable CAPE, and the DD/NWP boundary

**Date:** 2026-05-20 · **Status:** Current for the thermo (DD) tier, changed by §14 (the comparison with the model's scheme), §18 (advisory colour), §51 (CIN parcel). PR #165.

**Rule** (`assess_convective_thermo`, `analysis/sounding/convective.py`). "DD" = derived from the sounding; "NWP" = the model's own convective scheme.
- Potential CAPE = max(SB, MU, ML). Tiers: LOW ≥ 50, MODERATE ≥ 300, HIGH ≥ 1000, EXTREME ≥ 2000 J/kg. They are low because European storms occur at lower CAPE than US ones.
- **(a) Regime:** THERMAL < 300; WEAK_INSTABILITY 300 to 800; ACTIVE ≥ 800 with CIN > −50; LOADED_GUN ≥ 800 with CIN ≤ −50. LOADED_GUN goes down one level unless ω700 ≤ −0.1 Pa/s (ascent). Unknown ω: no downgrade. CIN is that of the parcel that gave the CAPE (§51).
- **(b) Realizable CAPE, ACTIVE only:** scored on ML-CAPE, never more than one level below the potential tier, and not lowered under ascent. Other regimes stay on potential CAPE. THERMAL and WEAK_INSTABILITY drop one level at CIN < −200.
- **(c) Elevated convection:** a flag, not a tier, when MU − SB ≥ 200 and MU ≥ 300 J/kg.
- **(d) DD stays pure:** the thermo tier never uses the model's own CAPE or convective cloud. ω and RH are allowed (raw model state). The comparison is the `convective_cross_check` note on the convective card, no longer `dd_nwp_agreement` (§14, §18).

**Why:** surface CAPE over-reads dry, poorly mixed or capped air. Po Valley 2026-05-25: HIGH on CAPE, no convective rain in any of three models. ML-CAPE is what a mixed boundary layer can release. A capped loaded gun must never be hidden by low ML-CAPE: missing a real one is worse than over-warning. Two independent tracks keep their disagreement useful.

**Rejected:**
- The model's own CAPE inside the tier: mixes the two tracks and hides the disagreement.
- ML-CAPE for every regime: lowers almost the whole route by one level, and hides loaded guns.

**Open:** whether the Po Valley stayed dry that day; `OMEGA_SUBSIDENCE` 0.05 Pa/s may be too sensitive (0.10 considered); the hard edge at CAPE 800; a mid-level dry-air term; tuning of the 200 J/kg excess.

## 5. GRAMET convective "tower" vs our NWP convective-cover: different GFS fields

**Date:** 2026-05-30 · **Status:** History, no rule (investigation, no code change).

A GRAMET tower and our GFS `convective_cover_pct` can peak tens of NM apart. They are different GFS fields: the tower follows CAPE and deep cloud, ours is the convective scheme's cloud fraction (`TCDC@convectiveCloudLayer`). On LSGS to LFQA, 2026-05-31, our time and place interpolation was checked against the raw GRIB and was exact. NWP cover and CAPE risk are two different questions; showing their disagreement is intended. The NWP risk level was still CAPE-based then; §14 made it model-native.

**Open:** which of the two GFS fields verified that day (radar, lightning) was never recorded.

## 6. Front co-location: realized vs potential convection, and the parcel EL

**Date:** 2026-06-06 · **Status:** Current. Issue #216, PR #217.

**Rule:** a front crossing is "convective" only when its convection is realized (`convection_realized`, `analysis/sounding/convective.py`, used by `tasks/fronts.py::_colocate`). The risk must be MODERATE or more, and one of these holds:
- the grade comes from the model's own scheme (any method except `thermo` and `nwp_cape_fallback`);
- CIN > −50 J/kg, or unknown;
- ML-CAPE ≥ 300 J/kg, or lifted index ≤ −2;
- ML-CAPE and lifted index are both unknown.

Otherwise the crossing is wet, partly or dry from its cloud and precipitation. The parcel equilibrium level (EL) is used as a storm top only on the realized path. Convection seen only on one θe level below cruise needs a second level before it can be RED.

**Why:** a stable high-pressure day went RED with "convective tops FL272". The CAPE was capped (CIN −59.5, ML-CAPE 147) and the EL is high in any deep summer air mass. Unknown counts as realized, so that missing data never hides a front.

This is stricter than the route tier (§4), which keeps a moderate cap at its potential level: using the EL as a cloud top needs more confidence. Here the lifted index may fall back to the model's own value, because it is a yes/no test and not a tier (§4d).

**Open:** thresholds were tuned on one GFS case. Still to check: a strong active front at low level (must still be RED), and points with CIN but no ML-CAPE or lifted index.

## 7. Level-aware terrain masking for front detection

**Date:** 2026-06-06 · **Status:** Current · #216

**Rule.** A grid cell is masked for front detection at pressure level P when the terrain reaches the standard-atmosphere height of P (`terrain_mask_for_level`, `frontal/grid.py`): about 762 m at 925 hPa, 1,457 m at 850, 3,012 m at 700. Ocean or missing elevation is never masked. `buffer_m` can lower the threshold; default 0.

**Why.** One flat limit of 1,500 m was right only at 850 hPa. At 925 hPa it let terrain-made θe gradients through. At 700 hPa it hid real free-air fronts over terrain of 1,500 to 3,000 m, and hiding a real front is the worse error.

**Note.** This did not fix the LSGS case of 2026-06-07, which lies over Lake Geneva (370 m). That was a real shallow boundary, handled by §6 (dry, so green).

**Open.** Confirm a real 700 hPa front over the Alps now shows. Confirm false 925 hPa detections over high terrain are gone.

## 8. Review-driven fixes: descent escape, E-Shear units, negative Ri, IENG moisture

**Date:** 2026-06-11 · **Status:** Current, changed by §25 and §29 (the guard in c). (b) is replaced by §113: kt units, no SEVERE

- **(a) Descend below icing** (`_descend_below_icing`, `analysis/sounding/advisories.py`). Per model: escape = the HIGHER of the freezing level and the lowest icing-cloud base, minus 500 ft. Across models: the lowest escape.
  - Why the higher: warm air or clear air, either one alone ends airframe icing. The old `min()` sent the pilot thousands of feet too low.
  - Terrain guard: less than 1,000 ft above terrain, or terrain unknown at that point, gives `feasible=False`. The altitude is still shown.
  - Freezing-rain guard: a model with `freezing_rain_risk`, or ice pellets at the surface (they prove freezing rain above, §9; since 2027-01-01), has no descent escape, because below the cloud is the worst place. Any such model makes the combined escape `feasible=False`. If every model with icing has it, no altitude is given.
- **(b) E-Shear units** (`analysis/sounding/e_shear.py`). `E = (5·HWS + VWS² + 42)/4`, vertical shear in kt per 1,000 ft, horizontal shear in kt per 100 nm. Tiers: §113.
  - The formula equals Dutton (1980), published for m/s per km and m/s per 100 km (KNMI TR-244 eq. 4.34). This decision had moved it to kt/1,000 ft and kt/100 nm; no source was found for that, so #1175 item 8 restored SI on 2027-01-01. §113 went back to kt the next day, on pilot reports.
  - Measured on 14 packs, 1,828 columns, kt → SI: a LIGHT band in 94 → 76 % of columns, MODERATE 47 → 46 %, SEVERE 10 → 23 %. Horizontal shear weighs less, vertical shear more.
  - E-Shear feeds display bands only, no grade (§25).
- **(c) Negative Richardson number.** Ri below 0 (N² < 0) is stored and graded MODERATE, not treated as missing.
  - Not SEVERE: overturning strength belongs to the convective cards.
  - The layer next to the ground is left out: it is the normal daytime thermal layer. §25(b) widened this to the whole mixed layer; §29 measures it from the model's ground.
  - The EDR calibration skips negative Ri (`richardson_to_d` returns None, #807; the log said it maps to the maximum).
- **(d) IENG convective term** uses the level's own vapour density, `_vapor_density(dewpoint)`, not 0. Zero moisture inflated the term at every level when CAPE > 100 J/kg.

**Open.** (a) a winter stratus case and an Alpine case where the escape is not feasible. (b) whether SEVERE in 23 % of columns is too many; if so, re-tune the thresholds, not the units. (c) elevated unstable layers show above fronts and not at the ground on hot afternoons.

## 9. Freezing-precipitation advisory: binary RED on active FZRA/PL, primed-profile AMBER

**Date:** 2026-06-11 · **Status:** Current, changed by §81 (how models combine) and §82 (new AMBER tier from ECMWF's own precipitation type)

**Rule** (`analysis/advisories/freezing_precip.py`, per model):
- **Active, RED.** Freezing rain or ice pellets at the surface at any route point. No minimum extent.
- **Model type, AMBER.** See §82.
- **Primed, AMBER.** The freezing-rain profile without precipitation: sub-zero wet-bulb at the lowest level, and a warm layer of at least 2 levels above it (`detect_warm_nose`). Needs 5 % of the route (`extent_pct_amber`).
- **UNAVAILABLE**, never GREEN, when a model has neither a precipitation assessment nor a profile.
- `_descend_below_icing` (§8a) offers no descent escape under freezing rain.

**Why.** Freezing rain falls below the cloud, where every in-cloud icing method sees nothing. It is outside all icing certification, FIKI included, and one pass through it can be enough. Ice pellets count the same: they prove freezing rain in the layer above. The primed tier warns when precipitation is only a timing shift away; its 5 % avoids AMBER from one point in a dry warm-front profile.

Freezing rain and ice pellets are told apart by counting cold levels, so the type depends on the level spacing. The colour here is the same for both, and so is the SLD zone of §84 (#1175 item 7). A better test belongs in #411.

**Open.** A verified freezing-rain day on a route, and dry winter inversion days to check that 5 % is not too low.

## 10. VFR feasibility: climb-out / descent corridor check (vertical column vs cruise line)

**Date:** 2026-06-12 · **Status:** Current

**Rule.** Within `terminal_corridor_nm` (default 5 nm) of departure and arrival, look for a BKN or OVC layer whose top is above field elevation and below cruise (`_check_corridor_vfr`, `advisories/vfr_feasibility.py`). OVC is RED. BKN is AMBER. SCT and less do not count. The result joins the other VFR checks; the worst wins. A layer that reaches cruise belongs to the cruise check and is not counted twice (the log said any layer with its base below cruise).

**Why.** VFR must hold from the ground to cruise, not only at cruise. A flight at 8,000 ft read GREEN on all three models while two of them had a BKN/OVC deck at 3,800 to 5,350 ft: cruise was clear and both ceilings were just above 3,000 ft. Only the two ends matter, because mid-route the aircraft is above the deck. Overcast has no holes; broken usually has.

**Rejected.**
- Replacing the check at cruise: it covers another phase, so both stay.
- OVC as AMBER: it would under-warn the case that started this.
- SCT as a partial block: legal to cross; revisit only on real cases.

**Related.** This "corridor" is along the route near the airports. The sideways corridor is §104, and §112 when grading on it is switched on.

**Open.** A low overcast day reads RED and names the airport. A scattered day stays GREEN. Is 5 nm the right distance?

## 11. Four advisory additions: terminal convective, en-route precipitation, winds aloft, wave corroboration

**Date:** 2026-06-12 · **Status:** Current, changed in code for (c) (no TAS parameter); the "oscillating" signature in (d) fires far more often since §53

- **(a) Convection near the airports** (in the Airport Weather card, `flight_category.py`). Worst convective risk within `conv_radius_nm` (25 nm) of each end: MODERATE is AMBER, HIGH or EXTREME is RED. No route percentage, no altitude filter. LOW and MARGINAL are ignored.
  - Why: a share of the route is right when you can go around. At the destination you cannot, and one cell there is only about 5 % of the route.
- **(b) En-route precipitation as a visibility signal** (`enroute_precip.py`). Any snow over at least 5 % of the route is AMBER. Moderate or heavier snow over at least 25 % is RED. Moderate or heavier rain over at least 30 % is AMBER, never RED. The minimum extent `extent_min_nm` also applies (§27). No precipitation data means UNAVAILABLE, never green.
  - Why: no source gives visibility at altitude, and snow cuts it far more than rain.
  - Freezing rain and ice pellets add to the extent only; §9 owns their severity.
  - In the VFR card this signal is capped at AMBER: a pilot on top is not in the rain.
- **(c) Winds aloft** (`headwind.py`). Mean headwind of 20 kt is AMBER, 40 kt is RED. The number matters more than the colour: wind is a planning factor, not a hazard.
  - TAS comes from the aircraft's cruise IAS at the evaluated altitude, else distance over duration, else 110 kt (`resolve_cruise_tas`; the log said an advisory parameter, default 110 kt).
- **(d) Mountain wind** (`mountain_wind.py`). Where terrain is above 3,000 ft, read the wind 2,000 ft above it: 20 kt is AMBER, 40 kt is RED. With a wave signature, RED starts at 30 kt (`corroborated_red_kt`).
  - Signatures: an inversion overlapping −1,000 to +2,000 ft around ridge top, or an `OSCILLATING` vertical-motion class. Either one is enough.
  - Why: speed alone cannot tell a windy ridge from a rotor day. The stable layer that matters is at or just above the ridge. The upper limit was +4,000 ft, which also caught mid-level frontal inversions.
  - Rejected: cross-ridge wind direction. The terrain profile is one line along the route, so ridge direction is unknown.
  - Since §53, `OSCILLATING` is the class of 71 % of GFS soundings (5 % before). The effect on this card was never measured.

**Open.** (a) an isolated cell at the destination. (b) a snow-shower day and a warm-sector rain day. (c) minutes against a flight planner. (d) a known föhn or wave day reads RED at 30 to 39 kt, and a windy neutral day stays AMBER.

## 12. Alternate-requirement TAF interpretation: conservative TEMPO/PROB handling

**Date:** 2026-06-13 · **Status:** Current. Prevailing conditions read as in §32 since 2027-01-01 (#1175 item 1) · **Issue:** #249

**Rule** (`analysis/alternate_requirement.py`, `tasks/alternate_requirement.py`). The TAF is read over ETA-1 h to ETA+1 h (samples every 30 min), worst case. Stricter than the legal minimum on purpose:
- `TEMPO` counts, for both FAA and EASA.
- `PROB40` counts.
- `PROB30` is shown as advisory only and does not count.
- The popup shows the main-body conditions and every `TEMPO` / `PROB` group in the window, each marked counted or advisory, with a note that the rules may allow disregarding PROB and weighing a TEMPO by duration and fuel.
- No TAF covering the window: use the NWP consensus (§32).

**Minima** follow the regulations, they are not a deviation:
- EASA, is an alternate needed (NCO.OP.140): not needed when ceiling ≥ DH/MDH + 1,000 ft and visibility ≥ 5,000 m.
- EASA, does a field qualify as alternate (NCO.OP.143): DH < 250 ft: DH + 200 ft / 1,500 m. DH ≥ 250 ft: DH + 400 ft / 3,000 m. No approach: 2,000 ft / 5,000 m.
- FAA (14 CFR 91.169): needed below 2,000 ft / 3 SM. Alternate 600 ft / 2 SM (ILS) or 800 ft / 2 SM.
- The plate DH is unknown, so it is a range per approach class (`APPROACH_CLASS_PROXY`), on the high side.

**Why.** The page directs attention, it is not a legal check. A 40 % chance of fog below minima at the backup field is real, and legal is not the same as wise. The pilot sees how each group was treated. PROB30 is left out because the log judged that this matches the regulators and planning convention.

**Rejected:** the permissive legal minimum (PROB40 ignored, EASA TEMPO only "considered"). Owner's choice.

**Prevailing conditions** are those of §32 (`taf_conditions_at`): a finished `BECMG` applies in full, one in progress counts as the worse of before and after. Until #1175 item 1 a finished `BECMG` was forgotten.

## 13. Vertical linking of Hewson front lines across pressure levels

**Date:** 2026-06-19 · **Status:** Current, changed by §107 (fronts are on by default; no longer "experimental")

**Rule.** Route crossings at 925, 850 and 700 hPa are linked upward into one chain (`_link_front_chains`, `tasks/fronts.py`) only when all hold:
- same kind (cold with cold, warm with warm; quasi-stationary links with either);
- same sign of Δθe;
- close enough along the route: 100 km from 925 to 850 hPa, 170 km from 850 to 700, × 1.4 for warm fronts.

Between valid candidates, prefer the one displaced toward the cold air. That is a preference, not a condition.

**Why.** A front slopes, so one boundary appears at all three levels, displaced toward the cold air with height. The chain draws one slanted line and tells a shallow front from a deep one. The advisory needs two or more levels for most RED grades.

**Rejected.**
- Distance only, 60 km: it linked cold fronts to warm ones and missed warm fronts, whose slope is shallow.
- A hard "must lean toward the cold air" rule: three levels, 50 to 100 km of position error and real occlusions would break true links.
- θe bands per level as the front picture: they shade a field and do not draw the boundary.

**Related.** The 3D view links whole lines with its own 300 km limit (§96).

**Open.** The distances are textbook slopes, not fitted to cases.

## 14. NWP convective track made model-native (tower-top driven, not CAPE)

**Date:** 2026-06-23, Phase 3 2026-06-26 · **Status:** Current for the model's own tier, changed by §18 (advisory colour: no DD floor), §19 (ICON-D2 has its own track), §26 (no track at all). Issues #283, #421.

**Rule** (`assess_convective_nwp`): the NWP tier comes from the model's own convective scheme, not from CAPE.
1. **Tower top** (`convective_top_ft`) sets it: below FL120 MARGINAL, FL120 LOW, FL200 MODERATE, FL280 HIGH, FL380 EXTREME.
2. **Cover ≥ 35 %** adds one level, max HIGH. Cover without a top: 15 / 35 / 60 % = MARGINAL / LOW / MODERATE.
3. **Firing gate**, MODERATE and above. The scheme fires when convective precipitation > 0.1 mm/h or cover > 15 %. Not firing, with positive dry evidence: down one level. Missing data never lowers.
4. **Corroboration:** a firing MODERATE goes up one level, max HIGH, when the model's own K-index > 35, Total Totals > 50, or convective precipitation > 0.5 mm/h.
5. **Strong cap:** CIN < −200 (the model's ML-CIN first) lowers one level. It adds to the gate. It applies to every tower, also one that is firing; only the rate path (6) is exempt.
6. **Phase 3, rate only** (`nwp_precip`): no top and no cover, but precipitation > 0.1 mm/h: MARGINAL, ≥ 0.5 LOW, ≥ 2.0 MODERATE, never higher because the depth is unknown. No gate and no CIN step.
7. **Quiet scheme = NONE**, a real assessment. No diagnostics at all = no track (§26).
8. **CAPE fallback** (`nwp_cape_fallback`): diagnostics without a convection scheme (UKV, HRRR: `convective_scheme_absent`). Its colour cap is in §26.

The cross-check note reads "active" at precipitation > 0.1 mm/h, cover ≥ 25 % or top ≥ FL200; "quiet" at no precipitation, cover ≤ 10 % and top < FL120; nothing in between. `dd_nwp_agreement` no longer compares convection.

**Why:** before this the NWP tier was CAPE again, so the two tracks were the same answer twice. Tower top is the primary scale because it does not depend on model resolution (reasoning 1). A rain rate does: 0.8 mm/h at 9 km is about 3 to 5 mm/h at 1.3 km, so the Phase 3 ladder is only for coarse models. Phase 3 exists because ECMWF gave 4.26 mm/h of convective rain over the Channel with no tower top, and we read NONE. ECMWF's Open-Meteo `showers` are always 0, so its native `cp` is used (§15).

GFS convective precipitation (CPRAT) is fetched and used (the log said deferred).

**Open:** all thresholds are a first version, never calibrated on a labelled set.

## 15. Convective character: a VFR-avoidability axis separate from severity

**Date:** 2026-06-24 · **Status:** Current, changed by §14 Phase 3 (native precipitation first), §16 (digest colour), §22 (no realized cell = NONE), §26b (embedded test), §27 (share in miles), §30 (escape per cluster). Issues #294, #298.

**Rule:** two separate axes. *Severity* (`convective`) says how bad a cell is. *Character* (`convective_character`) says whether you can fly around it. Character never changes the severity card.

`classify_convective_character`, per model, in this order:
1. No realized cell: NONE (GREEN).
2. EMBEDDED (RED): the deck test of §26b.
3. Share of the route, in miles, with realized MODERATE or higher convection: ISOLATED ≤ 15 %, SCATTERED ≤ 40 % (both AMBER), WIDESPREAD above (RED).
4. K-index ≥ 40 or Total Totals ≥ 55 moves the band up one step, never down. The model's own values come first.
5. A WIDESPREAD band with a front, large-scale ascent or 0 to 6 km shear ≥ 35 kt is called ORGANIZED (RED).

*Realized* = convective precipitation ≥ 0.1 mm/h (the model's own first, otherwise `showers_mm`), or cover ≥ 25 %, or a native base and top, or an ICON-D2 cell at MODERATE or more.
UKV and AROME supply none of these. Unknown is never shown as quiet (§51): with no such channel at any convective point the character is UNKNOWN and the card reads UNAVAILABLE (#1175 item 4).

**Below-base note (#298):** on ISOLATED and SCATTERED only; text, never a colour. It needs 2,000 ft under the bases (`base_clearance_ft`) and no BKN/OVC deck between cruise and the base. An unknown base reads "not assessable". Flying below the bases helps to see and avoid. It is never a vertical way out: shafts, gust fronts and low visibility are there.

**Why:** "% of route" on the severity card measures a favourable environment, not cells. EDQT to EDDS 2026-06-16 was RED on 82 to 100 % of the route, and the pilot flew around a few strong cells in VFR. Coverage comes before forcing, because that day had a trough and 28 to 38 kt of shear and was still avoidable. Shear makes cells nasty, not numerous.

**Open:** the bands and the shear limit are not calibrated on radar, lightning or PIREPs.

## 16. Digest colour may step down for ISOLATED/SCATTERED convection

**Date:** 2026-06-26 · **Status:** Current (digest prompt), changed by §44 (wording when a scheme fires).

**Rule:** the AI digest weighs severity and character together for the overall colour.
- Severity RED with ISOLATED or SCATTERED: AMBER on convection alone, unless another advisory is RED by itself. Then that one is named as the cause.
- WIDESPREAD, ORGANIZED or EMBEDDED: RED stands.
- No character advisory, and RED from CAPE: AMBER, the trigger is uncertain. But name every waypoint where a model's scheme fires, and never call the convection "not corroborated" then (§44).

The advisory cards do not change. `default.json` uses `briefer_v6.md`; `openai.json` is still on v2 and `sonnet46.json` on v3 (the log said v3, then v4). Check the prompt version before linking a colour to this rule.

**Why:** pilots reported RED on days with isolated cells they flew around in VFR. On 16 such production packs the new prompt moved 7 from RED to AMBER with no wrong moves; the sampled EMBEDDED packs stayed RED.

**Rejected:** lowering the severity card itself (RED is right for a dangerous cell); relaxing the "conservative" guidance preset (reaches far beyond convection).

**Open:** a feasibility advisory that is RED only because of convection can still hold the digest at RED. Seen once; the prompt rule for it was deferred.

## 17. Wet-bulb precipitation phase boundaries realigned to the melting-physics convention

**Date:** 2026-07-01 · **Status:** Current. For precipitation phase at a level it is the last choice, after the model's own species (§24).

**Rule.** From the wet-bulb temperature Tw: below 0 °C snow, 0 to 1.3 °C mixed (wet snow), above 1.3 °C rain. Constants `_TW_SNOW_MAX_C` = 0.0 and `_TW_RAIN_MIN_C` = 1.3 in `analysis/sounding/precipitation.py`. The levels and the surface fallback share one classifier. At the surface the model's own rain / snow split comes first.

**Why.** Snow does not melt while Tw is below 0 °C, and is fully melted near +1.3 °C (Matsuo and Sasyo 1981). The old bands (snow below −5, rain from 0) called wet snow "rain", just where snow sticks most, and told the digest "mixed" in pure snow.

**Open.** A wet-snow day (surface Tw +0.5 to +1 °C) compared with METARs. A mixed-phase case compared with the model's own species.

## 18. Convective advisory colour: NWP-native grade with a DD-trigger AMBER cap (removing the full DD floor)

**Date:** 2026-07-16 · **Status:** Current, extended by §26a (no native track), §22 (one formula for all cards) and §27 (extent in miles, parameter names). Issue #442. Replaces the DD floor of §4 and §14.

**Rule** (`grade_convective_model`, `analysis/advisories/convective_grading.py`), per model. The colour comes from the model's own tier (§14, §19).
- **RED:** HIGH or EXTREME at any point that reaches cruise, or the model's own MODERATE+ over ≥ 50 % of the route (`extent_pct_red`). LOW points count for AMBER only (#1175 item 6; replay of 167 packs: 2 headline grades RED to AMBER).
- **AMBER:** any MODERATE+ point that reaches cruise, or LOW and up over ≥ 20 % (`extent_pct_amber`, floor `extent_min_nm` 30 NM).
- **DD trigger:** the model's tier is below `min_risk` (default LOW), the sounding says MODERATE or more, and the cross-check says the scheme is quiet (`dd_not_corroborated`). The point becomes AMBER, tier MODERATE, `reason_code="dd_trigger"`, and does not count toward RED. **DD alone never gives RED.** A CAPE-only grade (UKV, HRRR) is capped as in §26a.
- **Tops below cruise:** a point whose top + 2,000 ft (`top_clearance_ft`) is at or below cruise is GREEN. If the DD trigger or the §26a cap changed the tier, the higher of the model top and the thermo EL is used.

The note on the card compares the two tracks at the point that drives the grade, and only when they are ≥ 2 levels apart.

**Why:** the old grade took the higher of NWP and DD, so capped air that no model released went RED. RED should mean "expect it", AMBER "watch for it". DD keeps its voice through the AMBER and the note. The MODERATE floor at AMBER exists because one real tower on 8 % of the route would otherwise be GREEN under a "peak MODERATE" headline.

**Accepted:** a dangerous sounding on which all schemes stay quiet is AMBER, not RED. A shallow native MODERATE topping below cruise, with a deep DD HIGH above it, is GREEN (rare).

**Open:** the old-against-new replay on the corpus, and a check for storms that occurred while every scheme was quiet. Such storms would argue for a narrower cap.

## 19. ICON-D2 explicit-convection track: reflectivity-driven firing with corroborated severity

**Date:** 2026-07-21 · **Status:** Current (the v2 table; v1 is history). Issues #462, #466, #467, #468. Also used for map rows (§71).

ICON-D2 simulates storms directly and has no deep-convection scheme. It has its own track: `assess_convective_explicit`, `method="nwp_explicit"`, never mixed with the scheme fields of §14.

**Rule (v2, amendment #466/#467):** the signal is the highest `dbz_ctmax` (past hour) within 10 NM of the route. |C| counts storm-process evidence.

| dBZ | C = 0 | C = 1 | C ≥ 2 |
|---|---|---|---|
| < 35 | none | none | none |
| 35 to 44 | none, "likely stratiform" note | MARGINAL | MODERATE |
| 45 to 49 | MODERATE | MODERATE | HIGH |
| ≥ 50 | MODERATE | HIGH | HIGH |

- **C is LPI first:** lightning potential ≥ 1 J/kg counts 1, ≥ 5 counts 2. Updraft ≥ 10 m/s counts 1 only when LPI is missing or below 1. So C ≥ 2 needs LPI ≥ 5. CAPE and updraft helicity (note at 25 m²/s²) are text only.
- **Bright-band gate:** C = 0 and the 18 dBZ echo top less than 10,000 ft above the freezing level: NONE at any dBZ. If it cannot be evaluated, it does not act.

**Hard rules:**
1. An echo top is not a cloud top. `top_ft` is always None, so the overfly filter can never use it. Its height comes from the hour's own geopotential column; ISA only with fewer than two levels.
2. Never interpolate dBZ linearly. Use the corridor maximum, not point samples.
3. Interval maxima belong to (H−1, H]. The hourly echo top needs all four 15-minute windows. Never fill a missing hour.
4. Say "graupel / strong mixed-phase core", never "hail".
5. Missing is not zero. Incomplete detection gives no assessment (`convective_explicit_unavailable`), never "quiet". The payload is always attached, because its presence is what marks the D2 mode. A missing channel never moves the tier.
6. No CIN step: the model has already made the storm.

A route whose 10 NM corridor leaves the valid D2 area, by masked cells or by the grid edge, uses ICON-EU for the whole slot.

**Why v2:** v1 gave HIGH at 4 of 8 points in plain stratiform rain (EDDE to EDQD 2026-07-21: 50 to 54 dBZ, LPI about 0). LPI already contains updraft and graupel, so separate votes counted one updraft three times. The echo top sat 6.5 to 7.8 kft above freezing there, and 24 to 27 kft in real storms.

**Rejected:**
- D2 shallow-scheme tops or `rain_con` as convection: fair-weather cumulus tops, and near zero in severe storms.
- Surface graupel `grau_gsp` (#468): exactly 0 under hundreds of cells ≥ 45 dBZ; non-zero mainly over the Alps.
- A bright-band gate that ignores C: could hide a corroborated storm.

**Open:** winter graupel-shower day (`designs/future/real-condition-tests.md`); more real storms; `tcond10_mx` as a second vote; whether one D2 cell against quiet coarse models should lift the overall card to AMBER (not decided here nor in §18; today the majority rule applies).

## 20. Reconstructed geopotential columns anchor on a real height, not ISA

**Date:** 2026-07-26 · **Issue:** #486 · **Status:** Current, changed by §61 (ICON without Open-Meteo anchors on its own sea-level pressure)

ICON gives no geopotential on model levels, so heights are rebuilt from temperature and pressure (`_fill_missing_geopotential_height`, `fetch/grib/decode.py`).

**Rule**
- **Anchor**, in order: a real height for the same model, point and hour when one exists (`reference_heights_m`, from Open-Meteo levels); then the model's `pmsl` (§61); ISA only when nothing else exists.
- Only the one shared level nearest the surface is used, and only as a datum. Integration runs up and down from it.
- Layer thickness uses **virtual temperature**, or plain temperature when RH is missing.
- ECMWF delivers `gh` on every level, so this does nothing there.

**Why**
- The ISA anchor shifts the whole column by 100-300 m in a deep low or cold air. It is an offset, not a terrain error: the lowest level's pressure already contains the terrain.
- Dry air thickness is 0.5-1 % too small in warm moist air, and that changes the shape of the profile.

**Rejected**
- Using every shared level: the reference is another run, so small differences would make kinks.
- Fetching ICON surface pressure and orography, or `HHL` (half-level heights): new downloads for a small offset. If `HHL` is ever fetched for another reason, prefer it.

## 21. Freezing level is MSL everywhere; ECMWF `deg0l` is normalized at decode

**Date:** 2026-07-26 · **Issue:** #487 · **Status:** Current, changed by §51a (`hcct` is now MSL too) and §61 (ICON `hzerocl` is now read)

**Rule**
- `freezing_level_ft` and `freezing_level_m` are **MSL, always**. ECMWF `deg0l` arrives as metres above ground, and is converted once, at decode: `deg0l` + model terrain (`build_ecmwf_cloud_diagnostics`).
- Terrain is the **model's own** (`model_surface_height_m`, from `gh` and surface pressure), never SRTM. An AGL field refers to the model's ground, which can differ from the real one by hundreds of metres in mountains.
- No terrain: the value is dropped, not passed through. A right-datum value from elsewhere is better.
- A negative `deg0l` is kept and converted. The 0 °C level below the model's ground is a real cold-air forecast, and matters for icing. Negative cloud heights are still rejected.
- ECMWF `ceil` and `cbh` stay AGL, as ceilings are in aviation. `to_agl_ceiling` converts the other models (§1). `hcct` follows §51a.
- UKV's freezing level is converted the same way (§72). ICON's `hzerocl` is already MSL and goes to `freezing_level_m` only (§61).

**Why:** one AGL field in an MSL slot corrupted the bright-band gate, `dd_nwp_agreement`, the model comparison and the digest. Fixing it at decode repairs all of them.

**Rejected:** removing the value from the one gate where it was found. The same number reached it by a second path.

## 22. One convective grade, consumed everywhere — `ifr_feasibility` stops re-deriving it

**Date:** 2026-07-30 · **Status:** Current. The pattern is reused by §56 (icing) and §111 (airport availability).

**Rule:** the convective colour is computed once, in `grade_convective_model`, and every other card takes it unchanged. `ifr_feasibility` and `vfr_feasibility` have no convective thresholds of their own. They use the pilot's settings for the convective card (`resolve_convective_params`). If that card is switched off, the catalog defaults apply: switched off never means "no convection", and the saved settings of a card that is off are not used.

Exceptions in `ifr_feasibility`:
- **Thin data:** a GREEN from too few assessed points becomes UNAVAILABLE.
- **EMBEDDED:** AMBER becomes RED, one step, and the text says why. A GREEN stays GREEN. ISOLATED and SCATTERED do nothing (they describe visual avoidance). WIDESPREAD and ORGANIZED do nothing (coverage is already in the convective grade).

**No realized cell = character NONE (GREEN)**, tested before EMBEDDED. Without it a model with no cells at all showed "isolated cells, circumnavigable (0 NM)".

**Why:** two formulas on the same data drifted apart. One briefing showed IFR Feasibility RED beside Convective AMBER on the same route. Copying the thresholds would drift again; one function cannot. EMBEDDED is the one fact the convective card does not measure, and the one that is worse under IFR: cells hidden in cloud, without radar.

## 23. HRRR's native cloud envelope comes from condensate, not from bulk cover

**Date:** 2026-07-28 · **Issue:** #457 (PR #508) · **Status:** Current

HRRR (used in the `gfs` slot on US routes) gives band covers, one cloud base and a ceiling, but no band tops and no 3D cloud fraction. Without this rule it had no native cloud, so NWP icing was empty.

**Rule** (`build_nwp_cloud_layers_from_condensate`, `analysis/sounding/clouds.py`)
- Cloud sources are tried in this order: 3D cloud fraction (ECMWF, ICON, AROME, UKV), band base and top (GFS), condensate (HRRR). Condensate is last so that GFS keeps its own layers.
- **Where:** consecutive levels with liquid plus ice ≥ **1e-7 kg/kg** (`_CONDENSATE_CLOUDY_KG_KG`).
- **How much:** the model's own band cover, never the amount of condensate. NCEP bands are defined by pressure: surface-642, 642-350, 350 hPa-top. A run that crosses a limit is split. This applies only when `band_definition == "ncep"`. Otherwise the ICAO slabs are paired with the bulk covers. Never mix a slice from one definition with a percentage from another.
- Known cover under the FEW limit, even 0 %, gives **FEW**. Unknown cover gives **BKN**, with no percentage stored.
- **Missing, zero and clear are different:** no condensate field on any level gives `None` (no data); all below the threshold gives `[]` (clear). A level with no height ends the run.
- Band cover without band heights must not read as 0 %: the "use the diagnosed heights" path requires geometry. This affected ECMWF too.

**Why**
- 1e-7 is NOAA's own cloud-base threshold for HRRR. Liquid is packed in steps of 1e-5, so any lower threshold is the same for it. 98.9 % of non-zero ice values are below 1e-5, so the earlier 1e-5 removed real cirrus. Numerical noise sits near 1e-9.
- Condensate at the point is direct evidence of cloud there; the band percentage is about area.

## 24. Precipitation phase comes from the falling species; supercooled rain is detected but not graded

**Date:** 2026-08-02 · **Issue:** #530 · **Status:** Current, changed by §83 (GFS and HRRR also give rain water) and §84 (how rain water below freezing can grade)

**Rule, phase at a level.** Use the first source that exists (`_level_ice_fraction`):
1. Falling species: (snow + graupel) / (rain + snow + graupel). ICON-D2, AROME, GFS, HRRR.
2. Cloud species: ice / (liquid + ice). The other models with cloud water, such as ECMWF and ICON-EU.
3. Wet-bulb bands (§17).

Frozen share above 0.8 is snow, 0.2 to 0.8 mixed, below 0.2 rain. No species reported, or all zero, means "nothing to classify" (`None`), never 0: a zero would read as rain. If some species are reported, a missing one counts as zero. The level and the zone average use the same helper, so they cannot disagree.

**Rule, supercooled rain.** Rain water ≥ 1e-6 kg/kg at T below 0 °C sets `DerivedLevel.supercooled_rain` and `IcingZone.supercooled_rain` (`SUPERCOOLED_RAIN_MIN_QR_KG_KG`). One level flags the whole zone. The flag is shown, not graded: it does not change `risk`, `_enhance_severity` or `is_hazardous`. `False` means "not detected": ECMWF and ICON-EU give no rain water.

**Why.** Cloud droplets and ice are not what is falling: a cloud can be 90 % ice while the drops reaching the aircraft are liquid. Rain below 0 °C is freezing rain (0.5 to 5 mm drops), a different and worse hazard than cloud droplets. The detector had never met a real winter case, so it must not move grades by itself. The two-level grade is in §84.

**Rejected.**
- Falling species only, no cloud fallback: most models would drop to wet-bulb.
- Threshold "any rain water": model residue (1e-12 to 1e-10) would flag every winter column.
- 1e-7: HRRR's cloud-base threshold, for another quantity. 1e-5: loses light freezing drizzle, the main large-drop risk for light aircraft.

**Also fetched, read by no grade:** ICON-EU `lpi_con_max` and `cape_con`. `tke` is off unless `WB_ICON_TKE` names the variant.

**Open.** 1e-6 is a starting value, not validated (#411).

## 25. Richardson CAT is calibrated by resolution, and stops at the mixed-layer top

**Date:** 2026-08-04 · **Status:** Current, changed by §28 (a), §31 (b, ECMWF), §29 and §51e (ground used in b and c), §59 (d, merging) · #533, PR #534

**The rule in force for all of this is in §28.** This section keeps the reasons and the sub-letters.

The case: a week of RED "severe CAT at 2,500 ft" from ICON on calm August afternoons. ICON did resolve real low-level shear that GFS smoothed away. The fault was how we graded it.

- **(a) Resolution correction.** Classical tiers 0.25 / 0.5 / 1.0, loosened where model layers are too thick to see thin shear sheets. First done by altitude; replaced by layer thickness (§28).
- **(b) Mixed-layer cut.** Ri inside the surface mixed layer is not CAT, whatever its sign: there N² is near 0, so any shear looks severe. Top found with the θv parcel test (+0.5 K, at most 10,000 ft deep).
  - Rejected: the 5,000 ft floor the reporter expected. It would hide real low-level shear on a frontal day.
  - Rejected as main test: a lapse-rate walk. One kink stopped it. It stays as fallback without temperatures.
- **(c) Boundary-layer severe does not turn the route RED alone.** It is tagged `boundary_layer`, is at least AMBER, and is RED only through route coverage.
  - The tag ceiling is the HIGHER of the mixed-layer top and ground + 5,000 ft, on purpose. With only a shallow detected top, one severe sheet just above it would again turn the whole route RED.
  - The tag is not a mute: the layer is still graded and drawn.
- **(d) A CAT layer spans the layer its Ri describes**, from the level below up to the level. Before, one flagged level gave a layer of zero thickness, and a 2,500 ft cruise missed it by 23 ft. The base extends down only when the level below is within 100 hPa.
- **(e), (f) RED by coverage needs MODERATE or worse.** Light chop over half a route is AMBER. On the case above this gave ICON AMBER, GFS AMBER, ECMWF GREEN.
- **E-Shear gets no mixed-layer cut.** It has no stability term, so weak shear cannot be amplified. It feeds no grade.
- **Wording.** When every moderate or worse layer is boundary layer, the per-waypoint text says "Low-level wind shear", not "CAT".

**Open.** See §28.

## 26. An absent NWP convective track is capped like a quiet one; embedded means a deck that reaches cruise, over an extent

**Date:** 2026-08-22 · **Status:** Current. Issue #568. Extends §18, §15 and §22. Part (a) covers UKV and HRRR since #1175 item 3.

**(a) No native track is capped like a quiet one.** When the pilot's method is NWP and the model has no native assessment at a point, the thermo tier is used but capped at MODERATE, excluded from RED coverage, and marked `reason_code="dd_fallback"`.
- So that model can reach AMBER, never RED on thermodynamics alone. The card says so: "No NWP Convective forecast from this model here...".
- The flag is `convective_nwp_fallback`, set in `_resolve_analyses` (`tasks/advise.py`). Do not use `convective_nwp is None` or `convective_method_effective`: neither can tell a missing track from a pilot who chose thermo. That choice stays uncapped.
- `min_risk` is tested on the uncapped tier first, then the cap. The other order drops a HIGH point when the pilot sets a high floor.
- It applies to an ICON run out of range, an incomplete ICON-D2 hour, AROME and any other model without diagnostics. UKV and HRRR too: they return a CAPE grade (`method="nwp_cape_fallback"`), which the grader caps the same way (#1175 item 3).
- A scheme that fires is never capped.

**Why:** ICON went RED on parcel CAPE while GFS and ECMWF, with the same thermodynamics, were AMBER. ICON had only missed its forecast range by 20 minutes.

**(b) EMBEDDED = a deck at cruise, over a distance.** A point is embedded when all three hold:
1. it has a realized cell (§15);
2. a BKN/OVC layer contains cruise, ±1,000 ft (`embed_cruise_buffer_ft`);
3. the model's cloud cover in the height band of cruise is ≥ 60 % (`embed_deck_cover_pct`), so the deck is not the cell's own cloud. Without band cover, an OVC layer is enough.

The route is EMBEDDED when one continuous run of such points is ≥ 50 NM (`embed_min_nm`). Otherwise the coverage band of §15 applies.

**Why:** before, any deck with its base below cruise counted: 36 of 39 ICON points were decks far below the aircraft. One point (9 of 582 NM) could turn the route RED. The run must be continuous because RED here means "you cannot get around it".
**Rejected:** a minimum number of cells (depends on point spacing); a minimum deck depth (in a thin layer at cruise the cells are still hidden; a way out is advice, see d).

**(c)** The character card shows which method graded it. One fallback cell is enough to show "thermo".

**(d) Altitude tip for EMBEDDED only.** The whole band is computed again every 500 ft, from 3,000 ft above the highest terrain (its own `mitigation_min_base_agl_ft`, separate from `vfr_feasibility` on purpose) to the flight ceiling. The nearest level that is not EMBEDDED is offered. Below the deck you see the cells from underneath; above it you see the towers. It is advice and never changes a grade. The overall tip appears only when one level works for every model that is EMBEDDED.

**Open:** corpus replay, old against new; thin false layers at cruise (a 1,000 ft floor is the idea); whether the offered levels are realistic to fly.

## 27. Route extent is one measurement: distance-based, domain-scoped, per-tier

**Date:** 2026-08-25 · **Status:** Current. Issues #571, #578.

**Rule:** "how much of the route" is one measurement, `RouteExtent` (`analysis/route_geometry.py`). The sentence, the percentage, the colour and the API all use it.
- **Distance, not point count.** Each point owns the route to halfway to its neighbours. % = `nm / domain_nm`.
- **`domain_nm`** = the miles this model could grade for this advisory, not always the whole route. An advisory with a smaller domain names it ("132nm of 190nm of high terrain"). Thin data is reported as UNAVAILABLE, never diluted into GREEN.
- **One extent per severity tier.** A RED from a single point describes that point, not the wider light area.
- **`longest_run_nm`** on the same object serves hazards you cannot get around (§26b).
- **One gate, `grade_extent`:** nothing is promoted below `EXTENT_MIN_NM` = 30 NM, or half the domain when that is less. Explicit single-point rules (severe CAT at cruise, HIGH convection) are not affected.
- **Settings** have one naming: `extent_pct_amber`, `extent_pct_red`, `extent_min_nm`. Each advisory keeps its own defaults. `convective_character` keeps its own keys (bands and a run, not an amber/red pair) and `mountain_wind` grades on speed.
- **Minutes** in the hazard are shown from 3 minutes up and never set a colour: many flights use a default cruise speed the pilot never chose.
- A real extent never shows as 0.0 %; the minimum is 0.1.

**Why:** there were four conventions in one result. Mountain wind printed 543 of 582 NM for a footprint of 132 NM. The 30 NM floor is about three route points: on a 120 NM flight one point is already 7.7 %. The half-domain limit stops a very short, fully covered route from reading GREEN.

**Rejected:** the whole route as denominator for every model: snow on two points and eight blanks would read as 20 %. Fixing only the texts: the numbers drifted apart again.

## 28. The Richardson CAT tiers scale by the layer's own thickness, not by altitude

**Date:** 2026-08-26 · **Status:** Current. Lead section for Richardson CAT; holds the combined rule of §25, §28, §29, §31 and §59 · #533, #539, #540, #541, #861

**Rule** (`analysis/sounding/vertical_motion.py`, `advisories/turbulence.py`)

1. **Tiers.** Ri below 0.25 / 0.5 / 1.0 is SEVERE / MODERATE / LIGHT, each limit multiplied by `clamp(Δz / 1,000 ft, 1.0, 2.0)` (`_RI_DZ_REF_FT`, `_RI_DZ_SCALE_MAX`). Δz is the thickness of the level pair Ri was computed over, not of the drawn band. Ri below 0 is MODERATE (§8c).
2. **Ground.** From the model's own surface pressure, never SRTM and never the lowest delivered level (§29). Without a usable surface pressure, the lowest delivered level.
3. **Boundary-layer cut.** Levels up to the boundary-layer top give no CAT layer. Top = the model's own PBL height where published (ECMWF `blh` only), else the θv parcel walk (+0.5 K). Both at most 10,000 ft above ground (§25b, §31).
4. **Tag.** A layer wholly below the higher of that top and ground + 5,000 ft is `boundary_layer` (§25c).
5. **Layers.** Each spans the level pair of its Ri; the base extends down only within 100 hPa (§25d). Neighbouring levels merge up to 200 hPa; across one skipped level, only within 100 hPa (§59).
6. **Grade at cruise level.**
   - Severe above the boundary layer: RED, at any extent.
   - Severe inside it: at least AMBER.
   - Any risk over at least 20 % of the route: AMBER. MODERATE or worse over at least 50 %: RED. The minimum extent applies to both (§27).
   - Vertical speed above 200 ft/min within 3,000 ft of cruise counts as MODERATE.
7. **Ribbon.** The cross-section ribbon shows severe anywhere in the column, also away from cruise (#393). That difference from the grade is intended.

**Why scale by thickness.** A thick model layer averages a 100 to 300 m shear sheet away, so its Ri reads too high. That depends on thickness alone. Altitude stood in for it only on one fixed set of levels: a 2,140 ft ECMWF layer got the same factor as a 730 ft GFS layer at the same height.

**Why these numbers.** 1,000 ft is the top of the shear-sheet range. The floor of 1.0 keeps the physical criterion. The cap of 2.0 stops a Ri across a very thick layer from loosening the limits without end. On GFS levels the law gives the same knees as the old altitude ramp (10,000 and 20,000 ft).

**Accepted.** Coarse models get looser limits low down. GFS gets tighter ones at about 12,000 to 18,000 ft, so it can miss some there. A missing lower altitude uses a standard-atmosphere thickness, never the reference thickness.

**Evidence.** Replay of #539 on the eval corpus: 8 grades up, 1 down. Most of those flights are below 10,000 ft, where the change can only loosen, so this does not test the tightening (`eval-digest-workbench.md`).

**Open** (no recorded result)
- The EGNY to EGKB case again with thickness scaling; UKMO and Météo-France; an FL300 jet; GFS at 12,000 to 18,000 ft.
- A winter front with strong low-level shear still shows and is at least AMBER. Since §31 ECMWF has a boundary-layer top on such days too, so the cut may apply.
- An Alpine crossing (§29), nocturnal jets (§31), merging on coarse ECMWF tables (§59).

## 29. The boundary layer is measured from the model's ground, not from the lowest delivered level

**Date:** 2026-08-26 · **Status:** Current, part of the combined rule in §28; changed by §51e (columns now stop at the ground) · #541

**Rule.** `ground_altitude_ft()` finds the ground by log-pressure interpolation of the model's surface pressure in the model's own heights. It is the datum for the 5,000 ft boundary-layer ceiling, the start of the mixed-layer walk, and the cut for levels at or below ground. Surface pressure missing or outside 300 to 1,100 hPa: use the lowest delivered level. Published as `model_surface_altitude_ft`.

**Why.** Over 8,000 ft terrain the column used to start at about 364 ft MSL, inside the mountain. The "5,000 ft AGL" ceiling was then below the ground. Ridge shear read as free air and could turn the route RED alone, and bands were drawn inside the mountain. Since §51e, `prepare_profile` drops those levels first; this anchor still sets the datum.

**Rejected.** SRTM terrain. All heights compared here are the model's, and the model computed its shear over its own smoothed ground. SRTM stays right for terrain clearance (§8a).

**Open.** Replay an Alpine crossing. Check a model whose surface pressure comes from GRIB against §20 heights.

## 30. The below-base VFR escape is asked per convective cluster, not per route

**Date:** 2026-09-02 · **Status:** Current. Issue #593.

**Rule:** the "fly below the cells" tip on `vfr_feasibility` is worked out per group of cells, not for the whole route (`convective_clusters`, `below_base_escapes`).
- **(a)** A cluster is a continuous run of realized cells, with no gap allowed. Clusters that clear at the same level are joined only if they are neighbours in the cluster order, and the terrain is then checked again.
- **(b)** The terrain floor is that of the cluster's own stretch: 3,000 ft above it (`mitigation_min_base_agl_ft`).
- **(c)** Only a full 2,000 ft margin below the base counts, never a marginal one.
- **(d)** One tip per cluster, naming its miles.
- **(e)** The tip also names the modelled base it used, because model bases often read too low.
- The character band at the new level must still be avoidable, and that is tested on the whole route. An embedded deck anywhere on the route therefore refuses every cluster (on purpose, pinned by a test).

The tip never changes a colour.

**Why:** with one test for the whole route it never appeared: low towers at the arrival ruled out every level 300 NM earlier. Replay of the flown LFMD to EGTF flight (2026-08-27, FL180): tips at 9,500 ft (GFS) and 6,000 ft (ICON) in the middle of the route, none for the arrival storms. The pilot flew under the cloud at about FL150, so the tip is on the low side.

## 31. The boundary-layer top is the model's own PBL diagnosis where it publishes one

**Date:** 2026-09-03 · **Status:** Current, part of the combined rule in §28 · #540

**Rule.** When the model publishes its boundary-layer height, that is the top used for the cut and the tag. Today that is ECMWF `blh` only, in m AGL, converted to MSL with the model's orography at decode; dropped if terrain is unknown. Other models keep the θv walk of §25(b). `mixed_layer_top_source` says which one spoke (`model` or `derived`). Two guards: a top at or below ground is ignored, and it is capped at 10,000 ft above ground.

**Why.** The θv walk cannot see a stable boundary layer: at night it stops at the surface and reports no top. `blh` uses a bulk Richardson number, so it works in stable, neutral and convective air.

**Accepted.** This removes layers, not only tags. In the worked nocturnal example a SEVERE layer at 300 to 1,750 ft disappears on ECMWF, while the θv walk keeps it. That was intended, and it is the thing to watch.

**Deferred.** Open-Meteo `boundary_layer_height`. Asking a model that lacks it makes Open-Meteo reject the whole request, so availability must be probed per model first.

**Open.** Replay nights: how often the source is `model`, and what happens to low-level SEVERE. Look for a low-level jet case.

## 32. A TAF is read at ETA as prevailing plus the worst temporary group, and only while it is valid

**Date:** 2026-09-14 · **Status:** Current; live row wording changed by §57 · **Issues:** #610, #629

**Rule** (euro_aip `WeatherAnalyzer.taf_conditions_at`, used through `analysis/taf_reading.read_taf_at`):
- **Validity first.** A TAF that does not cover the ETA gives no reading. The line says `TAF: none valid at ETA (latest TAF valid ...)`.
- **Prevailing** = main body plus change groups in time order. `FM` replaces from its start. `BECMG` applies in full once its period has ended. During the period, take the worse of before and after, field by field.
- **Temporary** groups (`TEMPO`, `PROB`, `INTER`) are laid over prevailing and inherit what they do not state. The worst one is shown only when strictly worse: `TAF at ETA [VFR], TEMPO [IFR]`.
- **Category at ETA** = the worse of the two. It feeds the badge, the summary and the live changes.
- **PROB30 is included and labelled** here. §12 leaves it out because it answers a legal question; this line is for awareness.
- **Significant weather:** TS, FG, FZ, SN, GR, GS, PL, SQ, FC (any variant, so VCTS and FZFG count) and CB / TCU, prevailing or temporary.
- **Wind:** the strongest of prevailing and temporary, gust first, so a TEMPO gust reaches the crosswind advisory.
- **Verification:** a TAF that does not cover the METAR's time is not attached to it. The group choice used for scoring is unchanged, to keep the statistics comparable.
- **Alternate check:** same validity test, NWP fallback. Its own windowing stays in §12.

**Why.** The feed returns a field's latest TAF however old: 4 of 20 TAFs on LFRM-EGSC were expired, and one was quoted as "currently VFR". The last listed group used to win, so a wind-only BECMG hid an IFR TEMPO. An improving BECMG cannot be counted on before it is due; a worsening one must be planned for from its start.

**Rejected:** listing every group within ETA ±1 h. On 40 TAFs it added one MVFR case and 2 to 9 % more digest text.

**Known limit:** `NSW` is not parsed, so weather ended by a BECMG can linger. It overstates, the safe direction.

## 33. Observed echo intensity is one VIP ladder, with the rain rate derived from it

**Date:** 2026-09-16, addendum 2026-10-03 (#652, #655) · **Status:** Current.

**Rule** (`observed/intensity.py`): one word scale for observed radar, the NWS VIP levels with 5 and 6 joined.

| Word | dBZ | mm/h |
|---|---|---|
| light | 18 | 0.5 |
| moderate | 30 | 2.5 |
| heavy | 41 | 10 |
| very heavy | 46 | 30 |
| extreme | 50 | 50 |

- (a) The dBZ floors come from VIP. (b) The mm/h floors are derived from them with Marshall-Palmer (Z = 200 R^1.6) and rounded.
- (c) The map colours are built from the same bands.
- (d) Say "heavy echo" or "heavy precip", never "rain": the data has no phase.
- (e) The same scale everywhere, whatever the region. (f) It is a class, not a grade.
- We never convert dBZ to mm/h ourselves; OPERA's own rate is used.
- Echoes below 20 dBZ are not mentioned and are drawn faint (`ECHO_MENTION_DBZ`, `FAINT_ECHO_DBZ`): 93 % of detections in a sample were below 20, and at full strength they made a dry France look wet.

**Addendum, smoothed map:** a value at or above a class floor always has that class's colour. Blending happens only in the 3 dBZ (0.15 decade for mm/h) below a floor. Smoothing uses detected neighbours only and never exceeds the measured maximum. Rounding always goes up. Every error is on the safe side. Cloud tops are not smoothed.

**Why:** three scales in the app disagreed about the same cell. VIP is the published aviation scale ("avoid level 3 or greater") and is close to the colours on an airborne radar. The old colours were one step softer than the panel, the wrong direction.

**Rejected:** regional scales (OPERA has no US data); six words.

**Open:** model precipitation still uses 1 and 4 mm/h (`_classify_intensity`), because a change moves advisory grades and needs a replay. Also: does "light echo" sound too reassuring in steady frontal rain in IMC; is the phase-neutral wording clear in snow.

## 34. "Significant since the briefing": category crossings with hysteresis, against the briefing, both directions

**Date:** 2026-10-01 · **Status:** Current for the baseline, both directions and two tiers; the rest changed by §35 (no hysteresis, SIGMETs alert), §36 (roles), §41 (radar cells), §45 (alert memory) · **Issue:** #637

The full live rule set is in §41.

**Rule still in force** (`tasks/live_significance.py::classify_changes`):
- Changes are measured against the briefing's own observations, not the previous refresh.
- Both directions are shown. Fog lifting matters as much as fog forming.
- Two tiers: `alert` and `highlight`. Nothing here changes a briefing grade.
- TAF at ETA: a category change counts at once. Both sides need a reading valid at ETA; a TAF appearing or ending is not a change.
- Radar needs ≥ 35 % coverage (`MIN_COVERAGE_FRACTION`). A blind pixel is never read as clear or as an echo.
- The 5 NM radar / lightning ring rows remain only as the fallback of §41.

**Why.** A refresh-to-refresh comparison showed a deterioration once and then lost it.

**Rejected**
- Personal minima instead of flight categories: per-user minima do not exist yet.
- Raw thresholds (ceiling down 500 ft, visibility halved): noisy.
- An LLM on every tick: messages are fixed text.
- Alerts on all corridor fields: 20 to 30 fields would hide the three that matter.

**Replaced:** the two-report hysteresis on METAR categories (§35).

## 35. Live changes: no hysteresis, alert on the destination and every route SIGMET, a starting point when the pack has none

**Date:** 2026-10-02 · **Status:** Current for no hysteresis, the 25 NM destination radius, the two-FIR merge and the live-start baseline; tiers changed by §36, §37, §40 · **Issue:** #637

The full live rule set is in §41.

**Rule**
- **No hysteresis.** A METAR category crossing counts on its first report. One report back at the baseline clears it. A tick without a usable category neither raises nor clears. A flip-flop is shown, never suppressed.
- **New or escalated-to-SEV route SIGMETs alert.** A SIGMET that ends is a highlight (§36; the log first said alert). Exceptions: §37 and §40.
- **At destination:** the area contains the destination or comes within 25 NM (`DESTINATION_SIGMET_RADIUS_NM`). The message says "(at destination)".
- **Two FIRs, one phenomenon:** same hazard and qualifier, start within 30 min, areas within 10 NM → one row.
- **No observations in the pack** (briefed the day before): the first live fetch becomes the baseline (`baseline_source = "live_start"`).

**Why.** The pilot prefers to see a deterioration at once rather than 30 min late, or 1 h at an hourly station. 6 of the 11 flights on 2026-10-02 were briefed the day before and could never show a change.

**Rejected:** the two-report rule for push only (decided later: §47, §77). Fetching observations for a day-before briefing: 12 to 24 h later almost everything would be a "change".

**Open:** is "every route SIGMET alerts" too loud on long routes across several FIRs?

## 36. What counts as a change at an airport: weather, wind and timing, by role

**Date:** 2026-10-02 · **Status:** Current, changed by §37 (observed part only), §39 and §41 (en-route CB / TCU), §45 (alert once) · **Issue:** #637

The full live rule set is in §41.

**Rule: four triggers at an airport**, plus the TAF category:
- **Flight category** crossing.
- **Convective:** TCU < CB < TS (`VCTS` counts as TS). A step up is worse. Recent weather (`RE...`) is ignored.
- **Significant weather:** FZRA, FZDZ, GR, SQ, FC at any intensity, heavy showers (`+SH`), heavy snow (`+SN`, `+RASN`). `+TS` is reported once, as convective.
- **Wind:** the airport wind advisory changes colour: best-runway crosswind 15 / 25 kt, gust 25 / 35 kt.

**Tiers when worse** (`AIRPORT_POLICY`, `airport_tier`). Improvements never alert.

| | Destination, departure | Top 3 alternates | En route, still ahead |
|---|---|---|---|
| Category | alert | highlight | highlight, only into or out of IFR / LIFR |
| Convective | alert | highlight | TS / VCTS alert; CB / TCU highlight (log said alert; see §39, §41) |
| Significant weather | alert | highlight | alert |
| Wind | alert | highlight | not reported |
| TAF at ETA | alert | highlight | highlight |

**Only while it can matter:** departure until take-off, an en-route airport until passed, the others until arrival. The code uses the known take-off and position when there are any, else the plan (`FlightProgress.left_departure_at`, `passed_nm`; log said scheduled take-off and planned speed).

**Why.** With categories alone, LEVC reported TS and CB for over 2 h under the route and nothing was said. The wind thresholds are the advisory's, so the two never disagree.

**Rejected:** personal crosswind limits (no per-aircraft limit yet). Wind at en-route airports (nobody lands there; alternates are covered).

## 37. Live changes read what was observed, and a SIGMET reissue is a replacement

**Date:** 2026-10-05 · **Status:** Current; direction of a reissue changed by §40 · **Issue:** #682

The full live rule set is in §41.

**Rule**
- **Visibility for the category is the prevailing one.** In `9999 1400` the second group is the minimum; it is kept but never used for the category. This holds wherever euro_aip grades a METAR.
- **CB / TCU must be observed.** The METAR is cut at `TEMPO`, `BECMG`, `NOSIG`, `PROB` and remarks before matching. AUTO `///CB` and `///TCU` count.
- **A SIGMET reissue replaces its predecessor.** Same FIR, hazard and qualifier; starts from 15 min before to 60 min after the predecessor's end (`SIGMET_REISSUE_EARLY`, `SIGMET_REISSUE_WINDOW`); areas within 20 NM. One row, "SIGMET LFMM T02 replaces T01".
  - Chain started in the briefing: highlight.
  - Chain new since the briefing: stays alert tier, but pings only once per chain.
  - It now reaches the destination (25 NM) and its predecessor did not: alerts again.
  - Escalation to SEV is not a reissue. It is a new SEV SIGMET and alerts.
- **Radar / lightning:** the condition is the change, not its details. Peak dBZ and counts stay in the message.

**Why.** Over 31 flights, many of the 51 alerts came from two parsing bugs and from reissues: five "New SIGMET" alerts for two storm areas. The 15 min bound keeps a second cell apart from a reissue (LECB 3, 2026-10-02).

**Rejected:** holding back a SIGMET's end for the reissue window (it would show an expired SIGMET). Matching on sequence numbers (they wrap and use letters).

**Open:** a reissue that grows along the route, not to the destination, stays quiet. A FIR that reissues 20 to 30 min early shows a new SIGMET.

## 38. A SIGMET issued but not yet valid alerts, with its start time

**Date:** 2026-10-06 · **Status:** Current, changed by §40 (starting after arrival) and §46 (cancelled) · **Issue:** #683

The full live rule set is in §41.

**Rule**
- The SIGMET fetch looks 4 h ahead in 30 min steps (`route_weather.SIGMET_LOOKAHEAD`), for the briefing, the refresh and the live tick.
- A pending SIGMET alerts like any new one. Its row says "from 07:00Z" until it is valid. Becoming valid is not a second alert.
- A SIGMET that never became valid is never "no longer active". If it goes missing before its start, its alert memory is kept, so its return does not alert twice.
- A pending SEV SIGMET keeps its banner, worded "SEV SIGMET along the route", not "in effect".
- The cross-section "current conditions" layer leaves pending SIGMETs out: it shows now.

**Why.** The source lists only SIGMETs valid at the query time. LECB 3 was issued 06:32 for 07:00 and was first seen at 07:09, after take-off. 4 h is ICAO's normal limit for early issue (12 h for volcanic ash and tropical cyclones, not covered).

**Open:** how often the lookahead queries fail.

## 39. En route, a station's CB / TCU is a highlight; the radar is the signal

**Date:** 2026-10-06 · **Status:** Current for the tiers; completed by §41, which adds the radar cells and the fallback · **Issue:** follow-up to #682

The full live rule set is in §41.

**Rule.** En route, CB / TCU in a station report is a highlight. TS / VCTS still alerts. At the departure and destination CB / TCU alerts; at alternates it is a highlight.

**Why.** Where radar covers the route it sees the same cells and says more. Radar around 2,523 METARs, 2026-10-03 to 10-05:

| METAR said | n | echo ≥ 41 dBZ within 10 NM |
|---|---|---|
| AUTO `///CB` | 45 | 62 % |
| AUTO `///TCU` | 35 | 46 % |
| CB / TCU only in TEMPO | 67 | 7 % |
| none | 2,363 | 1 % |

The sample is 3 days, mostly AUTO stations in south-west France.

**Rejected:** demoting TCU only (AUTO `///CB` is mostly moderate showers). Dropping the row (it is the only convective signal where radar does not cover).

## 40. A SIGMET starting after arrival is a highlight; a plain reissue of a briefed SIGMET is "updated"; tops are never "clear" under a convective echo

**Date:** 2026-10-06 · **Status:** Current · **Issues:** #689, #687

The full live rule set is in §41.

**Rule**
- **Starts after arrival → highlight.** All SIGMETs of the row start more than 30 min after the arrival (`SIGMET_AFTER_ARRIVAL_MARGIN`). Within the margin, or with no known arrival, it alerts. It does not use up the chain's alert. The arrival follows a known take-off, position or landing, else the plan (`FlightProgress.arrival`; log said planned only).
- **A reissue of a briefed SIGMET is `updated`,** not worse, unless it newly reaches the destination, its area now crosses the route, or its height range now meets the flight's band. Decided once, so the row never flips. A chain new since the briefing stays "worse".
- **One NEW rule:** a listed SIGMET is new when its chain did not start in the baseline (`LiveChanges.new_sigmets`).
- **Cloud tops vs radar** (`observed/summary.py`): no cloud top from satellite but radar ≥ 35 dBZ (`TOPS_CONTRADICTED_DBZ`) means tops are unavailable there, not clear.

**Why.** 30 min covers a hold, a go-around and a short divert. On LPPR-LPPT the app said "1 worse" for a plain reissue, and "clear over the whole corridor" beside a 49 dBZ echo.

**Rejected:** hiding a SIGMET that starts after arrival (the pilot may hold, divert or return). "Updated" for every reissue (one that was new since the briefing is still news).

**Open:** is 30 min right? Why the satellite found no tops at 14:11Z on 2026-10-06 was not investigated.

## 41. En route, convective alerts come from radar storms; the station report backs them

**Date:** 2026-10-06 · **Status:** Current, changed by §57 (a passed storm never alerts), §77 (push) and §110 ("as briefed" wording). Issues #688, #694, #695. Replaces the interim step of §39. **Lead section for all live alert rules.**

The live layer shows what changed since the briefing, or since live tracking began when the pack had no observations (§35). It never re-grades an advisory. Two tiers: **alert** and **highlight**. Improvements are never alerts.

### Radar storms (`storm_alerts`, `tasks/live_significance.py`)

- **Storm** = a ≥ 35 dBZ core with the ≥ 41 dBZ cores inside it, or a ≥ 41 dBZ core alone, followed by its lineage. For the pilot it is a **"cell"**. "Thunderstorm" needs observed lightning; lightning is always stated as its own detail.
- **Alert** when all of these hold:
  - core ≥ 41 dBZ (`RADAR_SIGNIFICANT_DBZ`);
  - ≤ 10 NM off the track ahead (`STORM_ALERT_NM`);
  - reached within 60 min (`STORM_NEAR_MINUTES`);
  - not already passed (§57: abeam time past when progress is observed, or more than 30 min past on the plan alone);
  - **and one of:** lightning; developing and ≤ 5 NM off track (`STORM_DEVELOPING_ALERT_NM`); closing on the track and reached within 30 min (`STORM_MOTION_HORIZON_MINUTES`).
- **Highlight:** a core ≥ 41 dBZ, or any storm with lightning, ≤ 20 NM off track ahead (`STORM_HIGHLIGHT_NM`) that does not meet the alert rule. Storms reached after 60 min share one row (`storms:later`).
- **One row per cluster:** storms within 25 NM of each other along the track (`STORM_CLUSTER_GAP_NM`). The row is an alert when any member is.
- **One ping per phenomenon:** a storm that alerted never pings again on this flight (`storm-alerted:`), nor do new cells in a stretch that already pinged, widened by 12.5 NM each side (`storm-span:`). Only stretches that really pinged are kept. The row stays visible.
- **Role:** within 10 NM along track of the destination, or past it, the storm belongs to the destination; the same at the departure before take-off.
- **Clears** when it weakens, leaves the band or is passed.
- **Station reports:** an en-route CB or TCU within 10 NM of a storm that has its own row joins that row ("LFMT reports CB"). With no such storm it is a highlight. TS and VCTS keep their own alert.
- **Fallback:** cells feed off, unreadable or older than 25 min, or no radar cover at the station: the station's CB or TCU alerts, and says why. With the feed dark, the 5 NM radar and lightning rows return.
- **Projection is never used:** the closest-approach estimate is logged, not shown in rows and not used for alerts.

### The other live alert rules

| What | Rule | § |
|---|---|---|
| Airport category, TAF at ETA, convective, weather, wind | Shown on the first report that differs, no waiting | §35, §36 |
| Tier by role | Departure (until take-off) and destination: worse = alert. Alternates: highlight. En route: alert only for TS/VCTS and significant weather; category only into or out of IFR/LIFR; no wind | §36, §39 |
| What is read | Prevailing visibility; the observed part of the METAR, not its trend | §37 |
| Airport ping | Only when worse than the worst already alerted on this flight; weather once per phenomenon | §45 |
| New SIGMET in the corridor | Alert, also when not yet valid (looks 4 h ahead) | §35, §38 |
| SIGMET starting > 30 min after arrival | Highlight | §40 |
| SIGMET reissue | Replaces the old one. Of a briefed SIGMET: "updated", highlight, unless it now reaches the destination (25 NM) | §37, §40 |
| SIGMET ended or cancelled | Highlight. A failed fetch is never "none" | §36, §46 |
| Push to the phone | Only after Start. Category: departure and destination, IFR or LIFR, only when worse. Storms: this rule, silent when cruise is ≥ 5,000 ft above known echo tops | §77 |
| Push of a clear | Wind, weather, convective and SIGMET, after 2 good ticks; never for storms or categories | §47, §77 |
| Storm the briefing forecast | Says "as briefed"; tier and alert unchanged | §110 |

§34 is the origin: compare with the briefing, in both directions.

**Why:** radar already sees what an AUTO station calls CB, and adds place, strength and movement (§39). Replay of 41 real flights (2026-10-03 to 06): the cluster row, the 5 NM limit for "developing" and the one-ping memory cut pings from 40 to 28. At 10 NM nearly every new cell counted as developing. Beyond 30 min the projection was no better than "it stays where it is" (94 scored), and 79 % of storms were gone before a target 30 to 60 min ahead.

**Rejected:** ring rows beside storm rows (two rows for one cell, and they flicker); hysteresis on the alert band (§35); projection beyond 30 min.

**Open:** all numbers are provisional, tuned on four days. ETA is the planned one unless progress is observed.

## 42. A radar echo is not a storm until it looks like weather: the isolation test (#696)

**Date:** 2026-10-07, changed 2026-10-09 (#702) and 2026-10-11 (#768) · **Status:** Current. Every core is measured. Hiding needs the switch `WB_CELLS_CLUTTER_SUPPRESS`, off by default in code. Issue #696.

**Rule, in two steps.** *Flag* (`observed/cells/clutter.py`, numbers in `cells/policy.py`): is this echo weather?
1. **Isolation is necessary.** A real core sits in its own rain; clutter is a bare block. Without this evidence no cell is suspect.
2. **Missing evidence is never support.** A ring the radar cannot see says nothing.
3. **Lightning or a satellite cloud top clears the cell.** Lightning still pending is not "no lightning".
4. **Nothing is deleted.** The evidence stays on the cell.

| Evidence | Points |
|---|---|
| Rain in the ring around the core (`ring_rain`) ≤ 0.15 / ≤ 0.30 | 3 / 1 |
| Rain area / core area (`rain_ratio`) ≤ 1.5 / ≤ 2.0 | 2 / 1 |
| Sudden jump (`onset_db`) ≥ 25 / ≥ 20 dB | 2 / 1 |
| Peak − median peak (`robust_drop`) ≥ 6 dB | 1 |
| Gabella continuity ≤ 0.80 | 1 |

`suspect` at 3, `confirmed` at 5.

*Hide* (#768, `cells/clutter_sites.py`): a flagged cell gets `suppress` only when its 0.1° site was flagged on **≥ 2 earlier UTC days in the last 14**. The droplet reads `suppress`, never the level. With the switch on, hidden cells leave the storm rows, the §41 alerts and the ribbon.

**Rain ring (#702):** a rain area goes with its cores only when every core in it is suppressed and it is ≤ 2.0 × their pixels. One real core keeps the area.

**Why:** on 2026-10-07 a return over the Somme became "Extreme cell (57 dBZ)" on a quiet night. OPERA is a maximum composite, so one radar's clutter always wins. Over three days (489,503 cores) about 2 % were flagged, and none of 38,692 cores with lightning or a cloud top. But per storm, 42 flagged cells had lightning on another frame, most of them about 10 minutes later: a newborn isolated storm looks like clutter. Waiting for a site to repeat hid 1 of those 42 storms; one earlier day hid 6.

**Accepted:** clutter at a new site shows as a cell until it recurs. A phantom for two days is a nuisance; a hidden new storm is the failure to avoid.

**Rejected:**
- OPERA's quality index: 0 for about 95 % of echoes, meaning "not measured". Recorded, weight 0.
- Gabella area/perimeter: would flag real small showers first.
- Stationary, or "strong but no lightning": real cells do both.
- A wind-turbine map or a clutter-recurrence (HAC) map: the per-frame evidence and the flagged sites already show it.
- A looser ring test for newborn storms: frees only 11 of 42.
- Fuzzy-logic weights: harder to explain.

**Not decided:** using `robust_peak_dbz` instead of the peak. It is recorded and shown nowhere; it would move every intensity word and the 41 dBZ alert line.

**Open:** a winter stratiform day and a summer afternoon; the ≥ 2 days rule on a longer period (the first reading had two eligible days); `onset_db` is the weakest threshold; the lightning and cloud-top vetoes have only unit tests.

## 43. Parcel thermodynamics run on a MetPy port, held to an agreed parity with MetPy (#704)

**Date:** 2026-10-08 · **Issue:** #704 · **Status:** Current

**Rule**
- LCL, parcel path, LFC, EL, surface/MU/ML CAPE and CIN, lifted index and Showalter come from `analysis/sounding/parcel.py`, a **port** of MetPy 1.7, not a new method. Only the integrator differs: fixed-step RK4 in ln p, steps ≤ 0.05.
- `WB_SOUNDING_KERNEL=metpy` restores pure MetPy. If the port fails on one value, MetPy computes that value.
- **Agreed parity (owner):** CAPE and CIN within max(1 %, 5 J/kg); LCL, LFC and EL within 2 hPa; lifted index and Showalter within 0.2 °C; parcel path within 0.1 °C; a value missing in one is missing in the other.
- The choice of which CAPE the convective tier reads is not touched (§4, §18).

**Why:** the same numbers about 15 times faster (19.0 to 1.2 ms per profile). 5,886 real soundings gave no tolerance failure, with errors about 200 times smaller than the tolerances. A breach therefore means the logic changed.

**Rejected**
- numba: adds a dependency and a warm-up per process.
- Removing the "duplicate" LFC call: the reported LFC (`'top'`) and the one inside CAPE (`'bottom'`) are different quantities.

**When MetPy is upgraded:** run `tests/test_parcel_kernel.py` again, and port any change in its method.

## 44. The briefer runs on Sonnet 5.5, and briefer_v4 tightens how it reads the evidence (#717)

**Date:** 2026-10-09 · **Status:** Current; the prompt is now `briefer_v6` (log said v4); rule 4 is changed by §103 in `briefer_v7`, which is not the default · **Issue:** #717

**Rule.** `configs/weather_digest/default.json`: `claude-sonnet-5-5`, adaptive thinking, `effort: low`, JSON-schema output, `max_tokens` 16000. `sonnet46.json` is kept for rollback and comparison. This concerns the digest's colour and prose; the calculated advisories do not change.

Five reading rules, added in `briefer_v4`:
1. **Convection with no Character advisory:** colour as in §16 (convection alone → AMBER). Name every waypoint where a model scheme fires, the destination first. Never say "not corroborated" while one fires.
2. **One model is not the ensemble,** in either direction. One RED outlier is a caveat; one optimistic outlier does not cancel an aggregate RED. Lead time and poor agreement never lower a colour on their own.
3. **Read PILOT CAPABILITY first.** With VFR + IFR, a RED that only concerns VFR does not make the flight RED. IFR capability does not help at a field with no published approach.
4. **Same-day observations worse than the models** can raise the colour on their own. A VFR TAF at ETA does not clear it while a TEMPO / BECMG / PROB group is at or below cruise or VFR minima. VFR-only pilot, observed MVFR end with bases at or below cruise: at least AMBER.
5. **Voice:** the reason names the weather, never the grading machinery. No first person.

Runway wind reaches the LLM in words, not arrows: it read `↓18` as crosswind in 4 of 15 briefings.

**Why.** Each rule answers an observed failure. On 66 corpus calls the new setup matched the labels 62 % against 53 % for Sonnet 4.6, for $0.036 instead of $0.049 and 9 s instead of 32 s.

**Rejected:** thinking off (lower agreement, invented terrain). Changing the arrows shown to pilots (only the LLM misread them). A first v4 draft that let any firing scheme "corroborate" convection: it turned an isolated-storm day RED.

**Known limits:** an aggregate-RED destination at D-6 can still come out AMBER with low confidence, accepted. The digest stays more cautious than the labels on isolated-convection days.

## 45. An airport re-alerts only when worse than it already alerted (#722)

**Date:** 2026-10-09 · **Status:** Current for what the screen pings; push differs (§47, §77) · **Issue:** #722

The full live rule set is in §41.

**Rule** (`_airport_alert`, `_AIRPORT_ALERT_RANKS`, memory in `LiveLayer.alerted`)
- An airport row pings (`new_alert`) only when worse than the worst already alerted for that key on this flight. This covers METAR category, TAF category, convective and wind.
- Significant weather has no order: one ping per phenomenon per flight.
- The memory survives a return to the baseline. Only a new pack resets it.
- Only the ping is limited. Every row still shows, with its tier. Cells and SIGMETs keep their own memory (§41, §37).

**Why.** 20 of 73 pings (27 %) on 2026-10-08/09 repeated something already alerted, from airports hovering around a threshold. The issue's simulation gave 73 → 58.

**Rejected:** re-arming after 60 min at the baseline (it would repeat a TCU 90 min later). Hysteresis on showing the row (§35 stands).

**Open:** a destination clear for hours that returns to an already alerted value does not ping. If reviews show it, add the re-arm.

## 46. A failed SIGMET fetch is not "none listed"; a pending SIGMET missing from a fetch that would have listed it is "cancelled"

**Date:** 2026-10-09 · **Status:** Current · **Issues:** #686, #734

The full live rule set is in §41.

**Rule**
- **A failed SIGMET fetch is no fetch** (`RouteSigmets.fetch_ok` False): stored SIGMETs and alert memory are kept, SIGMETs are not compared on that tick.
- **Cancelled** = last seen pending, now missing, and a successful query fell at least 30 min inside its validity (euro_aip `ISIGMET_COVER_MARGIN`).
- The row is a highlight, never an alert, and stays until 60 min after the validity ends. Its alert memory is dropped, so if it is listed again it alerts again.
- A SIGMET replaced by a listed reissue (§37) is not cancelled.
- Missing beyond a failed lookahead step: §38 applies, no row.
- **Not changed:** a briefing whose SIGMET fetch failed keeps an empty baseline, so the live layer shows them as new. Every surface then says "SIGMETs unavailable at briefing time".

**Why.** A failed query read as "no SIGMETs" ended them all, then alerted them again. A wrong "cancelled" is good news that is false, worse than a late one; how the source rounds its query date is unverified.

**Open:** how often "cancelled" fires, and whether the source lists such a SIGMET again later.

## 47. A pushed alert that clears is pushed as cleared, and re-arms its key for the push path

**Date:** 2026-10-10 · **Status:** Current for wind, weather, convective and SIGMET keys; replaced by §77 for flight categories · **Issue:** #754

The full live rule set is in §41. This section is about push only (`notify/live_alerts.py`).

**Rule**
- A pushed alert that clears is pushed as cleared after 2 consecutive ticks that read its source, about 20 min (`CLEAR_SUSTAIN_TICKS`). A tick that did not read it neither counts nor resets. A return to alert tier resets the count.
- A pushed clear re-arms that key for push. The next alert row pushes even if §45 keeps the screen quiet. The screen does not change.
- SIGMETs are followed through reissues and late partner FIRs. A missing pending SIGMET is not cleared.
- Cells push new alerts, never a clear: "the cell passed" has no clean definition.
- The text is the fixed row message, never the model's highlight.

**Why.** After "no longer red", a silent return would leave the pilot believing it is clear.

**Rejected:** clearing §45's memory (it would change the screen). One tick (alert, clear, alert on each bounce).

**Open:** 2 ticks is the owner's number, not measured.

## 48. Metric visibility of 8000 m or more is VFR; SM reports keep the FAA 5 SM

**Date:** 2026-10-10 · **Status:** Current · **Issue:** #757 · Owner decision

**Rule**
- **Reports in metres:** visibility ≥ 8,000 m is VFR (euro_aip `METRIC_VFR_VISIBILITY_M`). **Reports in SM** keep the FAA edge: `5SM` is MVFR, `6SM` is VFR.
- **Model side** (`classify_flight_category(visibility_m=)`), unrounded metres: VFR ≥ 8,000 m, IFR < 3 SM (4,828 m), LIFR < 1 SM (1,609 m).
- **Forecast map:** the VFR colour starts at 8,000 m.
- Only the VFR / MVFR edge moved. Ceiling edges stay 500 / 1,000 / 3,000 ft.
- The unit comes from the report (`visibility_unit`). The parser fills both distances for every report, so a filled metre value proves nothing.

**Why.** 8,000 m is 4.97 SM. The conversion alone made the most common European "good but not 10 km" value marginal, and one TAF alerted 8 flights for it. Model and report must use the same edge, or they disagree on it.

**Side effects.** Categories stored before 2026-10-10 keep MVFR for 8,000 to 8,046 m: a small step in scoring history. The Flight Category advisory is unchanged; it uses its own `amber_vis_sm` on a rounded value (edge about 7,967 m).

**Rejected:** lowering the SM threshold to 4.97 (it would break `5SM` for US reports).

## 49. A terminal with no METAR/TAF reads a nearby station's, gated on distance and elevation (#767)

**Date:** 2026-10-12 · **Status:** Current · **Issue:** #767

**Rule** (`analysis/obs_proxy.py`, `RouteObservations.terminal`). A departure or destination without its own report reads a nearby station:
- METAR from ≤ 10 NM and not older than 90 min. TAF from ≤ 15 NM and valid at ETA. Chosen separately.
- Automatic only when the elevations differ by ≤ 100 ft. Unknown elevation fails.
- `configs/obs_proxy.json` (today `EGLK → EGLF`) replaces the automatic choice and skips the distance and elevation limits. If its station has no fresh report, nothing else is tried.
- A field that publishes a TAF, even one not valid at ETA, gets no TAF proxy.
- Full terminal alerts on the proxy, wind included, on the field's own runways. Label "EGTF (via EGLL)", key on the field. The station is not reported again as a route airport.
- The pick is kept for the flight while it qualifies. A switch is not a change: the station read now is compared with the same station in the baseline.
- No ceiling correction for elevation. The raw report keeps its own ICAO.

**Why.** Ceilings are above the reporting station, so a station at another height misreads the field's cloud base. EGTF to EGLF (158 ft) is therefore never automatic. Within 100 ft the shift is at most one step, and a corrected figure would be one that no report states.

**Rejected:** copying the report onto the field's row (wrong where the ICAO matters). The map's 200 NM nearest station (too loose). Falling back to automatic after a curated list (EGVO would return for EGLK every night).

## 50. On flight day a TAF is read at the ETA the pilot's take-off gives, not the plan's

**Date:** 2026-10-12 · **Status:** Current; taken by an agent, owner confirmation still open · **Issue:** #760

**Rule.** Once a take-off is known, the live layer reads every TAF at the ETA measured from it (`FlightProgress.departed_at`), not from the plan. Without one, the plan is used. The log named only the pilot's entry; the app's own detection and positions now also count.
- The baseline is not read again: the briefing's reading stays at the planned ETA. The shift alone can therefore raise a TAF row. It is true for the flight as flown, so it is kept, with the usual tiers.
- The briefing's forecast hours and the SIGMET fetch window stay on the plan. A landing ends the window; it does not rescale the ETAs.
- With no take-off and no Start, the flight counts as departed at the planned time.

**Why.** A pilot 40 min late was told what the TAF said for 40 min before the arrival.

## 51. Pipeline-review 2026-08 fixes: datums, absence is not quiet, severe icing anywhere at cruise

**Date:** 2026-10-18 · **Issues:** #807, #805, #806 · **Status:** Current, changed by §56 (51c now on the one icing card) and §109 (51c, 51d: SFIP is the default)

Source audit: `meteorology-pipeline-review-2026-08.md`. Principle: fix a clear bug in the direction that does not reduce warnings; record a calibration choice instead of changing it.

**51a. ECMWF `hcct` is MSL.** Convective cloud top = `hcct` + model terrain, dropped when terrain is unknown (the §21 rule), because it is graded against flight levels. Only the exact value 9999 is removed: real tops above 9,999 m exist. Stored `nwp_conv_top_ft` changed datum from the deploy date.

**51b. Missing data is not quiet.**
- Convective: no CAPE from any source is "not assessed" (`None`), not `NONE`. Such points leave the extent count, and a GREEN with too little coverage is withheld (`below_coverage`).
- Terrain: an elevation gap is `None`, never 0 ft. Unknown terrain **blocks** descent escapes and a "best level below cruise".
- Icing cover: the diagnosed layer's own cover, then bulk, else `None`. Unknown cover inside a model deck uses the deck mean or no scaling, never clear.
- E-Shear uses every model on the route, not only those at the first point. The horizon check uses departure + ceil(duration), not midnight.

**51c. FIKI: SEVERE or SLD at cruise is RED anywhere on the route**, with no minimum length and no setting: severe icing is outside FIKI certification. It lives on the aircraft icing card (§56). SEVERE that comes only from SFIP does not set the colour (§109).

**51d. Icing choices recorded, not tuned.**
- Ogimet's stratiform icing stops at MODERATE (index 50; SEVERE is 80). `icing_severity_enhance` can only raise it, is off by default, and needs ≥ 3 levels above 95 % RH with NWP cover ≥ 50 % (for SEVERE also mean T ≤ -5 °C).
- DD 2-3 °C counts as "in cloud" (gate 3.0 °C) but scores zero in Ogimet-DD (taper ends at 2.0 °C). Known difference.
- No liquid but ice present: Ogimet-NWP keeps part of the index, SFIP says none. One rule is still to be chosen.

**51e. Profiles stop at the model's ground.** With surface pressure between 300 and 1100 hPa, levels more than 5 hPa below ground are removed. Then the 2 m values become the first level if the next is more than 10 hPa above ground. No removal, no insertion, so flat sites do not change.

**51f. Smaller choices**
- CIN is paired with the parcel that gave the CAPE.
- **NWP cover ≥ 50 % is BKN** (OVC 87.5, SCT 25, FEW 12.5 %), one okta stricter than METAR, on purpose: a grid-box mean under-reads broken decks.
- Cruise wind: u and v interpolated between levels; outside them the nearest level within 2,000 ft, else `None`.
- Altitude table: rows below highest terrain + 1,000 ft are never proposed. UNAVAILABLE ranks with AMBER and loses the tie.
- Snow depth: 0.7 cm per mm of water. Rain fallback is max(0, total - snow water).
- GFS and ICON hours are contiguous from floor(departure) to ceil(end).
- Negative Ri is excluded from the EDR conversion.

**Open:** owner confirmation of these choices; reset of the EDR calibration data collected before the negative-Ri fix.

## 52. Area outlook grades are presets for an indicative tool, not briefing meteorology (#836)

**Date:** 2026-10-21 (from git) · **Status:** Current · **Issues:** #836, #841, #851

**Rule** (`tasks/area_outlook.py`; details in [area-outlook.md](./area-outlook.md)). Simple presets for the agent-only outlook, graded PROMISING / MARGINAL / UNLIKELY. They never feed an advisory or a briefing grade.
- **VFR:** PROMISING at ≥ 1,500 ft and ≥ 5 km. UNLIKELY below 1,000 ft or 3 km. Night (sun < -6°) is NIGHT, ranked like UNLIKELY.
- **IFR:** UNLIKELY below the approach class's worst-case DH / visibility. MARGINAL when the FAA or EASA alternate trigger fires (§12). No approach: the VFR lines.
- **Wind:** the Airport Wind advisory defaults (crosswind 15 / 25 kt, gust 25 / 35 kt).
- **Convective risk:** low → MARGINAL, moderate or more → UNLIKELY (in the code; the log did not list it).
- **Corridor:** a leg is blocked only when at least half its airports are UNLIKELY or NIGHT.
- **Freezing level** (IFR): shown, never graded. A 2 m temperature ≤ 0 °C reads `SFC`.

**Why.** It is guidance, not a briefing. A freezing level alone is not icing, and an airport point has no cloud tops or en-route data.

**Rejected:** an "icing possible" hint, unless pilots ask. Grading icing here: the briefing does it.

**Open:** is the worst-of consensus too pessimistic at D+3 to D+6?

## 53. Open-Meteo vertical velocity is w (m/s), converted to omega at ingestion (#833)

**Date:** 2026-10-21 · **Status:** Current · #833

**Rule.** Open-Meteo gives vertical velocity as w in m/s, positive up. It is converted once, at ingestion, to omega in Pa/s, negative up: ω = −ρ·g·w (`fetch/omega.py`, also used for ICON GRIB). The unit is read from each response: m/s is converted, Pa/s is kept, and no unit or an unknown unit means the value is dropped. Thresholds were not changed: −0.1 and +0.05 Pa/s (`OMEGA_ASCENT`, `OMEGA_SUBSIDENCE`), the vertical-motion classes, SFIP `M_VV`.

**Why.** We stored w as if it were omega: wrong sign and about ten times too small, on GFS, UKMO and the ECMWF hours without GRIB. Convective rules swapped ascent and subsidence. Dropping an unclear value is the safe failure: a wrong omega flips convective grades, a missing one only removes a modifier.

**Evidence** (2,716 GFS soundings). "Quiescent" went from 79 % to 0.1 % and "oscillating" from 5 % to 71 %, in line with the GRIB models (ECMWF 58 %, ICON 31 % oscillating). Convective risk changed on 1.5 % of GFS and 5 % of UKMO soundings, mostly up one tier.

**Note.** "Oscillating" is also a mountain-wave signature, see §11(d). Old packs keep their old values.

**Open.** The effect on route advisories was not measured.

## 54. Cloud cover by the model's own bands; icing never drops a drawn deck (#834, #844)

**Date:** 2026-10-21 · **Issues:** #834, #844 · **Status:** Current; kept after scoring (§88, §108). Since §109 it matters for Ogimet-NWP and IENG, which are no longer the default.

**Rule**
1. **The model's own band cover first** (`clouds.nwp_band_cover_pct`). If the GRIB diagnostics carry any band cover, only they answer. A band they leave empty is unknown, never filled from Open-Meteo.
2. Bands follow the model's definition (`cloud_band_index`): NCEP pressure limits 642 and 350 hPa for GFS and HRRR, 6,500 and 20,000 ft for the others. At 8,000 ft, GFS cloud is *low* cloud.
3. **Icing scales by `max(band cover, mean cover of the deck)`** (`icing._level_nwp_cover_pct`: Ogimet-NWP, IENG and the severity enhancer). A 0 % band can never remove a level inside a deck the model drew. For SFIP-proxy an unknown band means no boost from NWP, never clear.
4. The Open-Meteo bulk covers, on ICAO slabs, answer only when there is no GRIB band cover. Live UKV and AROME slots carry their own (§72, §73), so this is now a fallback case.

**Why:** ECMWF, ICON and HRRR icing was scaled by Open-Meteo's estimate, and its 0 % could erase icing inside a real deck.

**Rejected**
- Scaling by the deck's or the level's own fraction: lowers icing on the main models and lost about a third of the icing pilots reported (§88).
- Using the fraction as a gate without scaling: no gain on 14,081 PIREPs (§108).
- Per-level cloud cover from Open-Meteo: for ECMWF and UKMO it is derived from RH we already have.

## 55. "No ceiling" is one cut-off for every model: ceiling ≥ 9,999 m → None (#847)

**Date:** 2026-10-21 · **Issue:** #847 · **Status:** Current

**Rule:** a ceiling at or above **9,999 m** (`_NO_CEILING_FLOOR_M`, `_drop_no_ceiling_fill` in `fetch/grib/decode.py`) is `None`, "no ceiling", for GFS, ICON and HRRR, as ECMWF already did. The same limit applies to ICON's convective base and HRRR's cloud base. Convective **tops** are not cut (§51a).

**Why:** ICON fills "no ceiling" with about 16 km and NCEP with 20,000 gpm. These showed as 52,500 or 65,500 ft ceilings, and made models look as if they disagreed. One limit is used because ICON's fill value varies. Grades did not change.

**Keep in mind**
- Old snapshots and the verification archive keep the fills. Apply the same filter offline.
- Where neighbouring cells mix a fill and a real ceiling, interpolation can give a false height below the limit. #849 is closed, but the decoder still has no handling for it.

**Open:** should "one model has a ceiling, the others none" lower confidence?

## 56. One icing card, graded for the aircraft flown (FIKI or not)

**Date:** 2026-10-19 · **Issue:** #827 · **Status:** Current. Lead section for the icing card. Changed by §84 (SLD, in shadow by default), §85 (climb and descent on the flight path), §88 (warm cruise, zone edges), §109 (SFIP SEVERE), §112 (corridor, opt-in)

**Rule.** One card, `aircraft_icing` (`analysis/advisories/aircraft_icing.py`), replaces `icing_escape` and `fiki_icing`, which are kept only for old packs. It is also the icing part of `ifr_feasibility`. The aircraft picks the column (`RouteContext.equipage`), not the profile. No aircraft, or the placeholder, grades as **non-FIKI** and the card says so.

| Stretch | FIKI | non-FIKI |
|---|---|---|
| no icing | GREEN | GREEN |
| short, escape | AMBER | AMBER |
| short, no escape | AMBER | RED |
| long, escape | AMBER | RED |
| long, no escape | RED | RED |
| SEVERE, except from SFIP (§109) | RED | RED |
| confirmed SLD, only with `WB_SLD_ICING=live` (§84) | RED | RED |

- **Exposure is time.** Minutes in icing add up and reset only when cruise is above 0 °C (§88.4), because ice does not come off in cold clear air. Points without data neither add nor reset.
- **Short** is up to 15 min in light rime (`short_light_rime_min`), up to 5 min in anything else (`short_other_min`). Both tunable. SEVERE and SLD are not.
- **At cruise** means a zone within ±1,000 ft (`cruise_band_ft`, confirmed by the owner 2026-11-19).
- **Climb and descent.** With `WB_FLIGHT_PATH=live` (live in prod, see `flight-path.md`) they follow the flight path (§85). Otherwise (code default, shadow): the column from the ground to cruise at the first and last assessed point, at 500 fpm. Overlapping zones count once, and the same minutes are never counted twice.
- **Escape** must exist at every iced point of the stretch.
  - Down, all aircraft: the §8a level, `max(freezing level, lowest icing cloud base) − 500 ft`, always below the iced zone and at least 1,000 ft above terrain. Blocked by unknown terrain (§51b), freezing rain or a warm nose.
  - Up, FIKI only: highest icing top + 500 ft, no higher than the aircraft ceiling − 1,000 ft. No aircraft ceiling: the flight ceiling is used.
- The card quotes one escape level only if it clears the terrain at every point. Otherwise it says the level varies.
- Freezing rain has its own card (§9). Here it only removes the down escape.
- Mitigations `icing_escape` and `icing_cruise` are advice and never change the colour. Every point of a stretch takes the stretch's colour on the ribbon.

In code the warm nose blocks the escape only when precipitation is forecast: on a dry hour the nose is not computed (log said "even without a freezing-rain flag").

**Why.** Three cards graded the same icing three ways. On 2026-10-19, 12 of 13 briefings with IFR feasibility RED for icing also said "warm escape available". FIKI is a fact about the aircraft, and minutes describe the risk better than a share of the route: 5 minutes and 40 minutes of icing could grade the same.

**Rejected.** The profile's list of enabled cards as the FIKI switch (it contradicted itself). Grading by % of route. An up escape for non-FIKI: flying on top stays a planning option.

**Open.** Made by the agent, owner confirmation not recorded: the 500 fpm flat column, the warm-nose block, the escape kept below the iced zone, when one escape level is quoted, the flight ceiling as fallback, one colour per stretch, and old packs keeping their old cards.

## 57. Wind-best runway end, storms already passed, and the TAF group in the live row (#854)

**Date:** 2026-10-21 · **Status:** Current; margins chosen by an agent, owner confirmation still open · **Issue:** #854

**Rule: best runway end** (`best_runway_of`, used by every runway wind display). Ends whose crosswind is within max(1 kt, 10 % of the wind) of the lowest count as equal; among them the most headwind wins. A tailwind end wins only when its crosswind is clearly lower, or when every end has a tailwind.

**Rule: a cell already passed does not alert** (`storm_passed`, changes §41). It stays as a highlight.
- With observed progress (take-off, landing, positions): passed once the abeam time is past.
- On the plan alone: passed 30 min after the planned abeam time (`STORM_PASSED_PLAN_MARGIN_MINUTES`).

**Rule: the TAF row names the group** that sets the category: `EGJB TAF at ETA: MVFR → PROB30 TEMPO IFR`. Key, values and tier are unchanged (changes §32).

**Why.** Runway ends are often a few degrees off reciprocal in the data (222 of 8,462 by ≥ 0.5°), so the tailwind end won by tenths of a knot. Destination cells pinged 7 to 57 min after the planned arrival. The 30 min is §40's allowance: pilots leave late, and a shorter one would drop the destination cell for a late pilot still inbound.

**Accepted:** on plan-only flights, pings up to 30 min after the planned arrival still fire.

## 58. Icing zones merge on native-table adjacency, not a fixed hPa gap (#835)

**Date:** 2026-10-21 (from git) · **Issue:** #835 · **Status:** Current. §88.3 added the cut at 0 °C.

**Rule.** Two icing levels join into one zone if they are neighbours in the sounding (`group_icing_levels`). Only a measured level without icing splits a zone. Spacing does not, up to `ZONE_MAX_NATIVE_GAP_HPA` = 200 hPa. It must stay at 150 or more. A level dropped for missing data does not split a zone. The old pressure-only path keeps 100 hPa.

**Why.** Open-Meteo's 13-level ECMWF table has nothing between 850 and 700 hPa. The old 100 hPa limit cut one icing layer in two and showed FL080 as clear. A level without data is unknown, and unknown must not read as a clear gap.

Zone edges are level altitudes (±500 ft for a single level, §86), except where §88.3 cuts them at 0 °C.

## 59. CAT layers (E-Shear + Ri) merge on native-table adjacency too (#861)

**Date:** 2026-10-22 (from git) · **Status:** Current, part of the combined rule in §28 · #861, follows §58

**Rule.**
- **E-Shear:** two risk levels merge unless a level between them was computed and is calm, up to `ZONE_MAX_NATIVE_GAP_HPA` = 200 hPa. Levels with missing data are unknown, not calm, so the layer continues across them.
- **Ri:** neighbours in the model's table merge up to 200 hPa. Across one skipped level only within 100 hPa (`_CAT_MAX_SKIP_GAP_HPA`). A level with no Ri counts as skipped.
- **Ri base:** extends to the level below only within 100 hPa (§25d).

**Why.** Model level spacing is not a reason to split a layer. In Open-Meteo's ECMWF table 850 and 700 hPa are neighbours, 150 hPa apart, and the old 100 hPa limit left FL080 smooth inside one shear layer.

**Rejected.**
- 200 hPa for every Ri gap: it would bridge a level the model judged stable (600 hPa between 700 and 500).
- E-Shear computed across a hole: that changes the shear itself.

**Accepted.** A single low Ri at 700 over 850 hPa draws only the 700 level. Low Ri at both draws the whole slab, because two measurements bracket it.

**Open.** The planned replay (`scripts/replay_cat_layers.py`) has no recorded result. Revisit the single-level case if it hides real layers.

## 60. Hewson fields from each model's own GRIB, on the ECMWF Europe grid (#911)

**Date:** 2026-10-24 · **Status:** Current, changed by §78 (ICON sampling on the native feed) and §107 (fronts on by default) · #911, part of #910

**Rule.** The θe fields for front detection at 925 / 850 / 700 hPa come from each model's own GRIB: ECMWF a2, GFS 0.25°, ICON-EU. Never Open-Meteo, not even as fallback.
- **Domain:** 35 to 59.5°N, 17.5°W to 28°E at 0.25°. This is the ECMWF delivery grid, so no row has to be invented.
- **No interpolation.** ECMWF and GFS hold the grid points exactly. ICON: every 4th point on the old lat-lon feed, the nearest native cell on the `WB_ICON_FEED=v1` feed (§78).
- **ICON is ICON-EU everywhere**, one model over the whole area.
- **Humidity:** dewpoint from T and RH with the same Magnus formula as the briefing soundings, so both have the same θe.
- **Time:** every 3 h from init to +117 h.
- **All or nothing:** a model with an unreadable step (one retry) or a level with 5 % or more missing cells is dropped for that cycle. A hole would read as "no front".

**Why.** Open-Meteo cost about 4.2M billed calls in 30 days, the largest single use. Bilinear sampling would smooth ICON's gradients differently from the other models.

**Evidence.** Mean θe difference between GRIB and Open-Meteo was at most 0.06 K for GFS and ICON-EU, so the thresholds carried over. No missing cells at 925 hPa over terrain in ICON-EU or ECMWF.

**Rejected.** Bridging the 59.5/60°N seam for one row of a large-scale field.

**Open.** Below about −23 °C the models give RH over ice, so our θe is slightly too moist at 700 hPa in winter. Check in the cold season.

## 61. ECMWF and ICON briefing slots built from GRIB, Open-Meteo only as fallback (#912)

**Date:** 2026-10-24 · **Issues:** #912, #910 · **Status:** Current, changed by §67 (fetch span), §74 (rain split), §78 (ICON sampling), §89 (ICON visibility)

Lead section for briefing slots. Mechanics: `fetch.md` "GRIB-primary slots".

**Rule**
- An ECMWF or ICON slot that passes the GRIB gate makes no Open-Meteo request. Open-Meteo is then asked only for points GRIB left short, and fills **empty fields only**. `WB_GRIB_PRIMARY=0` turns this off.
- A point is covered when every hour of the flight window has a sounding, 2 m temperature, 10 m wind, precipitation and total cover.
- Rain and showers: ECMWF and GFS as in §74 and §62. ICON: showers = convective rain + convective snow; rain = grid-scale rain; snow = both snows x 0.7. A missing part makes the field `None`, never a smaller number.
- Cloud covers come from the model's GRIB, linear between native steps.
- **ICON heights** anchor on `pmsl` with a 6.5 K/km reduction (`_height_above_msl_m`). An Open-Meteo height still wins when present; ISA is last (§20).
- **ICON freezing level** is `hzerocl` (MSL, negative = none) in `freezing_level_m` only.
- Left empty: precipitation probability, `lifted_index_raw`, ICON CIN in `convective_inhibition_jkg`. Nothing grades on them.
- Hours outside the window are empty (ECMWF keeps 3 h each side).
- Surface values blend the surrounding cells, so the surface and the column use the same terrain. Airports too (§91).

**Why:** same model, same run for surface and sounding, and far fewer paid calls. Replay of five flights: no advisory changed. ICON heights differ from Open-Meteo's by ≤ 5.1 m on average, 35.6 m at most.

**Known differences from Open-Meteo:** a route that leaves the D2 area uses ICON-EU for the whole route; a fogged valley cell can be missed by the blend.

**Rejected:** an extra surface-only Open-Meteo call for the empty fields.

## 62. GFS briefing slot built from NOAA GRIB, Open-Meteo only as fallback (#913)

**Date:** 2026-10-24 · **Issues:** #913, #910 · **Status:** Current

The §61 rule, for GFS.

**Rule**
- Refused when historical, when the route takes HRRR, or beyond the 384 h horizon.
- **28 levels**, from pgrb2 and pgrb2b, with T, RH, wind, height, vertical velocity, liquid and ice (owner choice). A column is complete or not used.
- Surface CAPE and CIN are surface-based (`NWP_CAPE_TYPE["gfs"] = "sb"`). Freezing level is MSL.
- Bulk low, mid, high and total covers are the **instantaneous** ones. Cloud layers keep the averages (§3).
- Precipitation from running totals: `showers_mm` = ΔACPCP; snow = ΔAPCP x frozen share x 0.7; **rain = (ΔAPCP - ΔACPCP) x (1 - frozen share)**, at least 0. The share is CPOFP at the step. Its "nothing falling" fill (-50) uses the previous step, then CSNOW. ECMWF follows the same rule (§74).

**Why**
- 50 hPa spacing below 500 hPa would make icing and cloud layers coarser.
- Applying the share to the large-scale part avoids removing convective snow twice.
- A snow shower that ended before the step was read as rain when only the step's own category was used.

**Known limit:** beyond f120 (3-hourly), a change from rain to snow inside the window takes its end state.

**Rejected:** the 20 pgrb2 levels only, about 30 % fewer bytes.

**Open:** the before/after advisory replay and the same-run value comparison with sounding levels were never recorded.

## 63. ICON map and alternates snapshots from DWD pressure-level GRIB (#914)

**Date:** 2026-10-24 · **Issues:** #914, #910 · **Status:** Current, changed by §64 and §68 (D2 rows), §70 (run choice), §71 (D2 convection), §89 (visibility)

**Combined rule for map and alternates sources: §70.** What belongs here, for ICON-EU rows:

**Rule**
- Soundings from DWD's **pressure-level** files, 1000-200 hPa, T, RH, wind and geopotential, no vertical motion. Briefings use model levels (§61), so the two ICON soundings are different products.
- Surface as in briefings (§61).
- Precipitation is stored as an hourly mean rate (`precip_period_h = 1`), also after 78 h. A 3 h total would be scored as three times the rain.
- Fallback is per airport, with the §61 coverage rule and at least 8 levels.
- At step 0 precipitation and gust are `None`: nothing has accumulated, and a 0 would be invented.

**Why:** much smaller downloads than model levels, and Open-Meteo's old rows were pressure-level too.

**Rejected:** falling back for the whole model when one airport is short.

**Measured:** 85.6 % of 2,500 point-hours kept their flight category. Changes leaned VFR, about 1.9 to 1. §91 later found that ICON's category score improved against ECMWF after the switch.

## 64. ICON-D2 for the short-range ICON map and alternates rows (#928)

**Date:** 2026-10-25 · **Issues:** #928, #910 · **Status:** Current, changed by §68 (which D2 run) and §71 (D2 rows now have explicit convection)

**Combined rule: §70.** What belongs here:

**Rule**
- Per airport and per hour: **ICON-D2, then ICON-EU, then Open-Meteo.** D2 needs the airport inside its domain, with valid cells within 5 NM, and the hour inside the run's 48 h. A map row is one point, so there is no whole-route rule as in briefings.
- D2 pressure levels: 1000, 975, 950, 850, 700, 600, 500, 400, 300, 250, 200 hPa.
- Ceiling, cover, CAPE and CIN are D2's own.
- `WB_GRIB_SNAPSHOTS_D2=0` builds all rows from ICON-EU.

**Why:** ICON-EU alone moved about 88 % of short-range rows from a 2.2 km to a 7 km model.

**Rejected:** D2 model levels, about ten times the download. Return to it only if low cloud suffers.

**Open**
- Does the single level between 950 and 700 hPa shift turbulence, icing or low cloud compared with ICON-EU rows?
- Category agreement after §68 (see there).

## 65. GFS map and alternates snapshots from NOAA GRIB (#914)

**Date:** 2026-10-25 · **Issues:** #914, #910 · **Status:** Current

**Combined rule: §70.** What belongs here, for GFS rows:

**Rule**
- The same **28 levels** as the briefing (owner choice), but T, RH, wind and height only: the light sounding reads no vertical motion or condensate. They are cached apart, so they can never stand in for the briefing's column.
- Each map hour also reads the step before it, to give an hourly precipitation rate.
- Ceiling and convective columns come from the cloud diagnostics; cover and CAPE are GFS's own.
- `WB_GRIB_SNAPSHOTS=icon` returns GFS alone to Open-Meteo.

**Rejected:** 19 levels at 50 hPa spacing, about 30 % fewer bytes.

**Open:** how far turbulence and icing layers moved from the Open-Meteo rows was not recorded.

## 66. No ICON past ICON-EU's horizon or domain: no ICON global from Open-Meteo

**Date:** 2026-10-25 · **Issue:** #910 · **Status:** Current (owner decision)

**Rule**
- In briefings ICON means **ICON-EU or ICON-D2**, never ICON global.
- No ICON slot when the window ends after the newest ICON-EU run's horizon (120 h from a main run), shown as the ordinary horizon notice.
- No ICON slot when **any** route point is outside 29.5-70.5°N, 23.5°W-62.5°E (`route_in_icon_eu_domain`).
- Inside both limits, Open-Meteo can still fill short points (§61).
- Historical briefings stay on Open-Meteo, since DWD keeps no old runs. The domain skip still applies.

**Why:** ICON global is a different, coarser model (13 km, 19 levels), and was shown under the same name with no mark. At day 5 and later ECMWF and GFS carry the briefing.

**Rejected:** an ICON slot for only the points inside the domain. Models are all or nothing per route.

## 67. The fetch span reaches the hour after the arrival (#925)

**Date:** 2026-10-25 · **Issues:** #925, #910 · **Status:** Current

**Rule:** the fetch ends on the date of the window's last hour, `ceil(departure + ceil(duration))` (`primary.fetch_end_date`), for every model and for the time scan. Only arrivals between 23:00Z and 24:00Z gain a day.

**Why:** an arrival at 23:40Z read the 23Z hour, 40 minutes away, because 00Z the next day was never fetched. Only the arrival end of such flights changes.

**Open:** the before/after replay of one 23xxZ arrival was not recorded.

## 68. ICON-D2 map and alternates rows from the newest D2 run, under its own init (#936)

**Date:** 2026-10-25 · **Issues:** #936, #910 · **Status:** Current

**Combined rule: §70.** What belongs here, the D2 run:

**Rule**
- D2 rows use the **newest published D2 run**, from the ICON-EU init up to less than 12 h after it. It counts once it is past D2's 2 h delay, with its first and last needed hours on DWD.
- D2 rows carry **their own init time**. One ICON cycle can therefore hold two inits, and readers take the newest *cycle* (`tasks/snapshot_runs.py`, ICON spread 12 h, others exact), then the freshest run per airport and hour.
- `WB_GRIB_SNAPSHOTS_D2_RUN=eu` returns to the D2 run of the ICON-EU init.

**Why:** D2 runs every 3 h. A newer run moves low cloud and visibility a lot at short range. With the older run, D2 rows agreed with Open-Meteo on category only 74.6 % of the time (550 of 737). The 12 h limit keeps a D2 run older than the next cycle's init.

**Rejected:** keeping the ICON-EU init on D2 rows. Scores and lead times would name the wrong run.

**Open:** the same comparison after the change (target about 90 %) is not recorded. If it is still low, split the differences by ceiling, visibility and cover before adding levels.

## 69. Frost at departure: a v1 heuristic, informational, never in the grade (#949)

**Date:** 2026-10-27 · **Issue:** #949 · **Status:** Current, changed by §72 and §73 (which models can be graded)

**Rule** (`analysis/frost.py`, `analysis/advisories/frost.py`). Information only: `affects_grade=False`, never part of the overall colour, and the digest is told so.
- Departure airport only. Assessed for departures between sunset and sunrise + 90 min (`clear_after_sunrise_min`); others are GREEN without text. Window: from the previous sunset, or 12 h before departure if that is later.
- A frost hour has all of: T ≤ 3 °C, total cloud < 30 %, wind < 5 kt, T − Td ≤ 5 °C, Td ≤ 1 °C.
- AMBER "frost likely" from 2 frost hours. GREEN "frost possible" with one, or with T ≤ 0 °C and T − Td ≤ 5 °C. Never RED.
- A model needs 3 hours with real values, the last within 1 h of departure. Otherwise UNAVAILABLE. Nothing is taken from the nearest hour.

**Which models can answer.** The log said UKMO and Météo-France can, and ECMWF, ICON and GFS cannot. The code now does close to the reverse. UKMO and Météo-France read GRIB from the departure hour on (§72, §73), so they have no night. ECMWF keeps 3 h before the flight (`ECMWF_FLIGHT_WINDOW_MARGIN`), so it usually grades those last hours. GFS and ICON are mostly UNAVAILABLE, unless the slot falls back to Open-Meteo. The card says which part of the night was seen.

**Why.** On a clear calm night the aircraft skin is 2 to 5 °C colder than the air, so frost forms with the air still at +2 or +3 °C. Wind and cloud stop that cooling; very dry air leaves little frost.

**Rejected.** The Craddock and Pritchard minimum-temperature formula (the models give hourly values). Fetching GRIB back to sunset (extra ICON and GFS downloads).

**Open.** Version 2: model skin temperature and a real frost-point test.

## 70. The map cycle's GFS and ICON-EU runs come from their GRIB source, not Open-Meteo's metadata

**Date:** 2026-10-28 · **Issue:** #910 · **Status:** Current, extended by §76 (ECMWF and alternates)

**Lead section: where forecast map and alternates rows come from.** Mechanics: `metar-taf-accuracy.md` "GRIB-primary ICON and GFS snapshots".

| Model | Values | Run |
|---|---|---|
| ECMWF | ECPDS GRIB, surface and cloud per airport | Newest ready run on disk that reaches the map's last hour (§76) |
| GFS | NOAA GRIB, 28 levels (§65) | Newest run on NOAA, ≥ 5 h old, reaching the last hour |
| ICON beyond D2 | ICON-EU pressure levels (§63) | Newest run on DWD, ≥ 3 h old, reaching the last hour |
| ICON inside D2, to 48 h | ICON-D2 (§64), explicit storms (§71) | Newest D2 run, less than 12 h after the ICON-EU one (§68) |

**Rule**
- The **GRIB source** decides the run, not Open-Meteo's `last_init_time` (`select_grib_snapshot_init`). Both the first and the last needed step must answer, because runs are uploaded step by step. The needed horizon excludes ICON-EU's short 03/09/15/21Z runs from a 4-day map.
- Alternates use the same rule over their own window (§76).
- Open-Meteo supplies only the airports GRIB leaves short, and its init is used only when no GRIB run qualifies (logged).
- `WB_GRIB_SNAPSHOTS=0` puts GFS and ICON back on Open-Meteo, values and run.
- The map stops at D+6 (§95).

**Why:** Open-Meteo shows GFS late. On 2026-10-28 at 18:43Z it still listed 06Z, while 12Z had been on AWS since about 16:40Z, so the 19Z map carried a 12-hour-old GFS.

**Accepted:** airports outside ICON-EU (about 11, 2 % of ICON rows) get Open-Meteo values under the GRIB run's init.

## 71. ICON-D2 map and alternates rows grade convection on D2's explicit storm fields (#953)

**Date:** 2026-10-28 · **Status:** Current. Issue #953. Applies §19 to the rows of §64 and §68.

**Rule:** ICON-D2 map and alternates rows grade convection with §19, from the same files, the same payload builder and the same 10 NM radius (around the airport) as a briefing.
- The payload is always attached on a D2 point. If the fetch fails, the native grade is empty and scoring falls back to thermo; it is never a false NONE.
- The echo top is built too, which needs the previous step's file. Without it the bright-band gate cannot act, and melting-layer echoes would read MODERATE where a briefing reads NONE.
- **Old rows:** nine runs (10-25 12Z to 10-29 15Z, about 25,000 rows) hold a false `nwp_conv_risk="none"`. They are not rewritten. Scoring ignores the native result of the whole run (`ICON_D2_FALSE_NATIVE_RUNS`, `tasks/convective_verification.py`): removing only the "none" rows would keep the hits and false alarms and lose the correct negatives.

**Why:** the rows read D2's missing scheme fields as a quiet scheme, the error §19 rule 5 forbids.

## 72. UKMO slot is Met Office UKV 2 km from AWS, skipped outside UKV (#937)

**Date:** 2026-10-25 · **Issues:** #937, #910 · **Status:** Current (shown as "UKV"; internal key `ukmo`)

Mechanics: `fetch.md` "UKV slot"; code `fetch/grib/ukv.py`.

**Rule**
- `ukmo` is the Met Office **UKV 2 km** model, or no slot. The whole route must be inside the UKV box less 10 km, and a run must reach the window's end. It is not limited to routes over Great Britain.
- **No Open-Meteo fallback** (`NO_FALLBACK_MODELS`): one short point drops the slot. Historical briefings, and a `WB_GRIB_PRIMARY` value without `ukmo`, use Open-Meteo `ukmo_seamless`, still inside the UKV box.
- Run: the newest complete one that starts before the window and reaches its end. 03/15Z reach 120 h, 00/06/09/12/18/21Z 54 h, others 12 h.
- Wind blends as u and v, never as speed and direction.
- **Vertical velocity** comes from the Met Office 10 km global model (owner choice). A missing step leaves it empty and keeps the slot.
- **Cloud** is UKV's own fraction on height levels to 6,000 m **above ground**, mapped to pressure levels. Above that there is no fraction, and the RH (DD) layers stand in, tagged `dd` (#1175 item 5).
- **Ceiling** is the lowest height where the fraction reaches **50 %** (our BKN limit), AGL. UKV's own base at 2.5 oktas is a SCT limit, so it is stored as the low cloud base only. It is read as AGL (#1175 item 2).
- Freezing level is converted to MSL (§21). CAPE is most-unstable below 500 hPa (`NWP_CAPE_TYPE["ukmo"] = "mu"`).
- UKV runs no convection scheme (`convective_scheme_absent`), so CAPE alone does not grade RED (§18, §26). Its convective character is unknown, not quiet (#1175 items 3 and 4).
- Not available: CIN, condensate (icing uses Ogimet-NWP, §109), cloud above 6 km AGL.

**Why:** `ukmo_seamless` changed from UKV to the 10 km global model with no mark, by place and by time.

**Rejected:** filling short points from `ukmo_seamless`, which brings the global model back.

**Open:** the before/after replay on UK, Channel and northern France flights was not recorded. UKV's lightning and hail fields are not used yet.

## 73. Météo-France slot from AROME GRIB only: no slot, and no Open-Meteo, outside AROME (#940)

**Date:** 2026-10-25 · **Issues:** #940, #910, #529 · **Status:** Current (shown as "AROME"; internal key `meteofrance`)

Mechanics: `weather-engine-specs.md` "Météo-France AROME".

**Rule**
- The slot is **AROME 0.025° GRIB, or nothing**. Never ARPEGE, never Open-Meteo (`NO_OPEN_METEO_MODELS`).
- The whole route must be inside the AROME area and the window within 51 h. `WB_AROME_ENABLED` is on by default; `0` removes the slot.
- Any failure drops the slot and says so. Three models are better than a fourth with a hidden seam.
- CAPE is most-unstable (`CAPE_INS`), but `NWP_CAPE_TYPE` stays unknown for this key, because Open-Meteo map rows share it. The convective grade uses the sounding's own CAPE (§43).
- **Not published, so `None`, never zero:** visibility, surface freezing level (the sounding still gives one), CIN, lifted index, and the rain, showers and snow split. Flight category therefore uses ceiling alone.
- No showers or other sign of realized convection means the convective character is unknown (#1175 item 4).
- The slot counts for grades and for refresh only where the profile lists it in `advisory_models`. A profile with no list counts every model.
- Historical briefings use AROME only while the mirror keeps the run (about 15 days).

**Why:** the Open-Meteo slot joined AROME and ARPEGE with no mark.

**Not done:** boundary layer height and vertical velocity (deferred by the owner). Verification and the airport profile still read Open-Meteo Météo-France.

**Open:** the before/after replay on about five flights was not recorded.

## 74. Precipitation split and step-0 gust on GRIB slots: audit leftovers (#958)

**Date:** 2026-10-30 · **Issue:** #958 · **Status:** Current; the ICON part confirmed by the owner 2026-10-31

**Rule** (totals do not change, only the split)
- **ECMWF rain** = (Δtp - Δcp) x (1 - Δsf/Δtp): the window's frozen share applied to the large-scale part, as for GFS (§62). Showers = Δcp.
- Rain, showers and snow are separate estimates and need not add up to the total. Read "Rain x mm" in the digest as large-scale rain.
- **ICON showers keep convective snow**, as ECMWF and GFS do. Open-Meteo's ICON showers are rain only, and it turns snow to rain above 1.5 °C; neither is copied.
- **ICON gust at step 0 is `None`**: DWD publishes 0 because no period has passed.

**Why**
- `cp` and `sf` both contain convective snow. Subtracting both hid large-scale rain under a snow shower, and the surface phase said SNOW instead of MIXED.
- Without convective snow, ICON alone would miss winter snow showers in the convective character.

**Known limit:** exact when the window has one phase or one precipitation type; otherwise an estimate. The feed has no large-scale snow field.

**Open:** the replay waited for the first cold spell, and is not recorded.

## 75. Radar-DPC fills OPERA's Italy gap: VMI as the DBZH stand-in, thresholds unchanged (#923)

**Date:** 2026-10-30 · **Issue:** #923 · **Status:** Current, off by default in code (`WB_OBSERVED_DPC`)

Mechanics: `current-conditions.md` "Italy gap fill".

**Rule**
- Italian radar (Radar-DPC) fills only pixels where OPERA has **no data**. Where OPERA has a value or "nothing detected", OPERA wins. No data is never turned into clear.
- **VMI** (column maximum) stands in for DBZH and SRI for rain rate, with no correction and the usual thresholds. `WB_OBSERVED_DPC_DBZH_PRODUCT` changes the product.
- The newest DPC frame inside OPERA's own window is used, normally 5 minutes older.

**Why:** 14 of 619 watchlist airports had no radar at all; DPC covers 12 of them. VMI reads high, about 1.8 times as many pixels ≥ 25 dBZ over the Adriatic on one frame. Too much weather is the safer error where the area read as dry, and one frame is not enough to calibrate.

**Rejected:** waiting for the same time slot (delays radar about 3 minutes); correcting a frame later (breaks fixed tile addresses and replays); a low CAPPI by default (holes behind the Apennines).

**Settled:** OPERA's licence is CC BY 4.0, so combining it with DPC's BY-SA is allowed.

**Open:** a 2-4 km position offset seen on one frame; the seam over the Adriatic and Corsica on a rainy day; a VMI correction once several weeks of frames exist.

## 76. Open-Meteo no longer picks or vetoes a GRIB run (#957)

**Date:** 2026-10-31 · **Issues:** #957, #910 · **Status:** Current

Completes §70, which holds the combined rule.

**Rule**
- **Map ECMWF:** the newest ready run on disk that reaches the map's last planned hour, else the one that reaches furthest (`_select_ecmwf_grib_run`). Open-Meteo only when no run is ready.
- If 12Z is late for the evening map, the map keeps 00Z. 06Z (144 h) stops 12 h short of day 6, so it is not chosen.
- **Alternates** follow the map's rule over their 4-day window, so their run can be newer than the map's.
- **Briefings:** a slot that passes the GRIB gate is no longer skipped because of Open-Meteo's `data_end`.
- `model_init_times` records the run the values really came from, so scoring reads the right one.

**Why:** a late or unreachable Open-Meteo `meta.json` could block or remove rows that did not depend on it.

**Open:** a map cycle with `meta.json` unreachable was not recorded.

## 77. Live push: Start-gated, IFR/LIFR ratchet per airport, no category clears (#968)

**Date:** 2026-11-01 · **Status:** Current; replaces §47 for flight categories · **Issue:** #968 · Owner decision

The full live rule set is in §41. This section is about push only (`notify/live_alerts.py`).

**Rule**
- **Only a flight whose pilot pressed Start gets a push.** Auto-refresh is not consent.
- **Categories:** only the departure (until take-off) and the destination, only to IFR or LIFR, for every pilot. MVFR never pushes.
- **Known level per airport:** the worst of MVFR, the briefed category and what showed at Start. Nothing at or above it pushes. A new pack raises it with the new briefing's category only. It never goes down.
- **Two ratchets:** a METAR pushes when worse than the worst METAR pushed. A TAF pushes when worse than the worst TAF or METAR pushed.
- **No category clear and no category re-arm.** Improvements show in the app only.
- **Cells:** §41's new alerts, except a route cell when the cruise level is ≥ 5,000 ft above its known echo top (`STORM_TOPS_CLEARANCE_FT`). Unknown or truncated tops push.
- **Other keys:** alerts, clears and re-arm as in §47.
- Sending needs `WB_LIVE_PUSH_SEND=1`. The code default is off: decisions are only logged.

**Why.** A push in the air is a distraction. On 44 flights the old rule gave about 35 pushes, of which one deserved to interrupt a pilot; this rule gives 3, or 2 with the tops check. A METAR that confirms a forecast still pushes, because it is happening now. The 5,000 ft is our margin: cloud tops and turbulence reach above the echo top.

**Rejected:** a category clear with a longer wait (still two pushes per bounce). Using `new_alert` for categories (it may hold an IFR shown before Start, never pushed).

**Open:** is IFR / LIFR at the two ends all that matters, and is 5,000 ft enough?

## 78. ICON from DWD's native grid: barycentric EU, nearest D2, no model visibility (#974)

**Date:** 2026-11-07 · **Issue:** #974 · **Status:** Current, changed by §89 (ICON visibility is now derived, not missing). Owner decisions.

DWD planned to end the lat-lon ICON files after 2026-11-30. `WB_ICON_FEED=v1` reads the native-grid feed instead. The code default is still `legacy`. Mechanics: `weather-engine-specs.md` "DWD native-grid feed".

**Rule**
- **ICON-EU: barycentric** over the three nearest cells. Matches the old product within 0.02 K.
- **ICON-D2: nearest cell.** DWD's own D2 lat-lon file was a nearest-cell copy, so values stay the same.
- The D2 domain is the real grid. Routes through the lost edge points go to ICON-EU.
- v1 has **no visibility field**. This section first left ICON with ceiling alone; §89 fills it with `rh_icon`.
- Hewson fronts take the nearest cell at 0.25°, with no interpolation (§60).
- ICON-EU short runs reach 51 h (30 h before).

**Rejected:** nearest cell for ICON-EU (a 6.5 km step in a smooth field); barycentric for D2 (changes values with no evidence of gain).

**Open:** the before/after replay on one run was asked for here; no result is recorded in this log.

## 79. Derived visibility, phase 0: log the inputs before DWD's VIS ends; nothing graded (#979)

**Date:** 2026-11-08 · **Issue:** #979 (phase 0) · **Status:** History, no grading rule. The choice made from this data is in §89.

Logged the inputs for a derived visibility next to DWD's own before it ended. Still true: inputs are columns on `airport_forecast_snapshots` (migration 116), that is ICON's lowest-level cloud water, ice and cover (D2 also rain and snow), surface pressure, and 850 hPa T, Td and wind. 850 hPa is dropped unless it is at least 10 hPa clear of the model's ground. A missing file leaves the column NULL and never makes an hour uncovered.

## 80. Derived visibility, phase 1: every method scored side by side; a method drives a category only after the promotion bar (#979)

**Date:** 2026-11-08, methods version 2 on 2026-11-11 · **Issue:** #979 (phase 1) · **Status:** Current for the methods and the promotion bar. The method in use is chosen in §89.

**Rule:** every method is scored against METARs beside the model's own visibility. A method may set a model's category only after it passes the bar. Constants: `analysis/visibility/methods.py`, `METHODS_VERSION = "2"`; raise the version with any change.

**Methods** (cap 20 km; absent when an input is missing)
- `native`: the model's own.
- `sw99`: cloud water (Kunkel 1984), ice, rain and snow (Stoelinga-Warner 1999), vis = 3.912/β. Without mixing ratios, rain content = 0.089·R^0.84 and snow = 0.25·S^0.86. The snow one is a first guess, still to be fitted.
- `gultepe06`: 100 droplets per cm³. `rh_haze`: 60·exp(-2.5(RH-15)/80) km. `rap_blend`: lower of `sw99` and `rh_haze`.
- `rh_dwd`: DWD's documented cubic, 5 km at 100 % RH. It never forecasts below 5 km.
- `rh_icon`: a curve of 2 m RH fitted to **ICON's own visibility**, never to METARs: 35th percentile per RH bin, about 4,600 dry rows, 2026-11-09 to 11. 8 km at 94.5 %, 950 m at 98.25 %, lowest value 400 m.
- `icon_blend`: lower of `sw99` and `rh_icon`.

**Fog rules:** `fog_model` (lowest-level cover ≥ 90 % or water ≥ 0.02 g/m³); `fog_radiation` (night, spread ≤ 1 °C, wind < 6 kt, low cloud ≤ 30 %); `fog_fsi` (< 31). The LIKELY / POSSIBLE / NONE tier is unknown, not NONE, unless `fog_model` or a derived visibility is known. Recorded only, not graded.

**Promotion bar** (`verify visibility-report --promotion`), against the model's own visibility on the same hours, D0 to D2:
1. ≥ 40 observed hours < 5 km on ≥ 5 days, and ≥ 15 hours < 1.5 km on ≥ 3 days.
2. CSI within 0.03 (< 5 km) and 0.05 (< 1.5 km), or better.
3. FAR < 1.5 km at most 0.10 higher.
4. Frequency bias 0.5 to 2 at both.

Observed fog is visibility < 1 km, or FG / FZFG. BCFG, MIFG, PRFG and VCFG do not count.

**Why**
- The day count is there because one foggy morning gave 103 hours < 1.5 km by itself.
- The bar tests only < 5 and < 1.5 km, so `rap_blend` can pass while forecasting < 8 km almost everywhere.
- `fog_fsi` fired on about half of all rows (FAR 93 %).

**Rejected:** one row per score and method (10 times the table); a fixed 3-week minimum.

**Open:** a reference from another model's rows, now that DWD's visibility has ended. `--reference` today compares methods on the same rows.

## 81. Freezing precipitation across models: one RED floors the card at AMBER, two make it RED (#411, step 1)

**Date:** 2026-11-15 · **Issue:** #411 step 1 · **Status:** Current

**Rule.** For `freezing_precip` only, on top of MAJORITY: one model RED makes the card at least AMBER, two or more make it RED (`escalate_on_red` in `RouteAdvisoryResult.from_per_model`). It only raises. With two valid models, one RED is already RED. WORST is unchanged, and UNAVAILABLE models do not count. The card names the minority, "(gfs: 1 of 3 models)", and speaks for the RED model with the largest extent.

So the card can be AMBER when no model is. The `aggregate_is_a_model_status` invariant allows this only when `escalated_from` is set and a RED model exists.

**Why.** One RED among two GREEN used to read GREEN. Each model sees a different part of freezing precipitation (hindcast, 2.6 million European METARs), and one pass through it is outside all certification.

**Accepted.** Only ECMWF can see freezing drizzle (§82), so drizzle alone never exceeds AMBER in the default mode.

**Rejected.** The same floor on every card: elsewhere outliers should be voted out (#578). One RED makes RED: single-model noise is why MAJORITY is the default.

**Open.** Replay on stored winter flights. The summer set had no AMBER or RED case.

## 82. ECMWF's own precipitation type grades AMBER on freezing precipitation (#411, step 2)

**Date:** 2026-11-15 · **Issue:** #411 step 2 · **Status:** Current

**Rule.** ECMWF's own precipitation type (`ptype`) grades **AMBER** on `freezing_precip` at any point, with no minimum extent, and never RED on its own.
- Codes: 3 freezing rain, 8 ice pellets, 12 freezing drizzle (`MODEL_FREEZING_PTYPES`). Needs ≥ 0.01 mm/h, the step's mean rate (`MODEL_PTYPE_MIN_PRECIP_MM_H`).
- `ptype` comes from the nearest cell, never blended. The value at the end of a step holds for every hour of the step.
- It floors the card at AMBER across models (`floors_aggregate`). A primed AMBER (§9) does not.
- It never changes `surface_phase`, because that would trigger the RED tier.
- Top of the drawn column: the warm-nose base for freezing rain and ice pellets, the top of the lowest cloud layer for drizzle, otherwise terrain + 3,000 ft. Display only.
- `fzra` is recorded, not graded: nobody checked whether it includes drizzle.

**Why.** It is the only signal that sees freezing drizzle, which has no warm nose. Last winter's hindcast: it caught about 42 % of freezing-rain and 31 % of drizzle reports, and 46 % of its flags were confirmed nearby. The warm-nose rule caught 33 % and 8 %. Without the floor, ECMWF would always be outvoted.

**Why not RED.** More than half of the flags were not confirmed. The winter experiment was dropped by the owner (2026-12-29): too little data by the end of January. RED later needs a scored archive winter.

**Rejected.** The 5 % extent of the primed tier: `ptype` is a forecast of precipitation, not a profile shape.

## 83. GFS and HRRR rain, snow and graupel water fetched; CFRZR / CICEP recorded, not graded (#411, step 3)

**Date:** 2026-11-15 · **Issue:** #411 step 3 · **Status:** Current

**Rule.** GFS and HRRR rain, snow and graupel water are fetched. They are optional: a missing one never drops the sounding. They feed the phase at each level and the `supercooled_rain` flag (§24), and the rain-aloft band (§84). GFS `CFRZR` and `CICEP` are read at the step, stored as `cat_freezing_rain` and `cat_ice_pellets`, and **not graded**.

**Why.** All three species, because with rain water alone every snowfall would read as rain. Cost: about 15 MB per GFS hour on top of about 163 MB. Grading the two flags (step 7) depended on the winter experiment dropped on 2026-12-29 (§82). It is parked until an archive winter is scored.

**Rejected.** A gate on rain / (rain + snow): no threshold had been tested. Adding the species to the map and alternates snapshots: nothing there reads them.

## 84. Two levels of SLD on the aircraft icing card, in shadow until replayed (#411, step 4)

**Date:** 2026-11-15 · **Issue:** #411 step 4 · **Status:** Current, in shadow by default (`WB_SLD_ICING`), so SLD does not change the icing card unless it is set to `live`

**Rule.** Supercooled large drops (SLD) have two levels, both read from `SldZone` (`analysis/sounding/sld.py`):
- **Confirmed** (`mechanism == "warm_nose"`): a freezing-rain zone that reaches the ground. RED when the climb, the cruise band or the descent crosses it, and a wall for the altitude solver.
- **Unconfirmed aloft** (`assess_sld_aloft_zones`): neighbouring levels with rain water ≥ 1e-6 kg/kg at or below **−2 °C**, at least **1,000 ft** deep. AMBER at most. The solver prices it like moderate icing and never treats it as a wall or as ice-free. A band that overlaps or touches a confirmed zone is dropped (owner, 2026-11-22). One level alone never makes a band, and a level without a value ends it.
- Only GFS, HRRR, ICON-D2 and AROME have rain water. For the others the answer is "not detected", not "no SLD".
- Aloft bands are computed when the card grades and are not stored in `sld_zones`, so the cross-section does not draw them in red.
- `WB_SLD_ICING`: `shadow` (default) records the grade in `ModelAdvisoryResult.shadow` and leaves the card alone; `live` grades; `off` skips. `WB_SLD_ALOFT_MAX_TEMP_C` and `WB_SLD_ALOFT_MIN_DEPTH_FT` change the two limits for a replay.
- `IcingZone.sld_risk` stays unset on purpose. Every reader treats it as a wall for all aircraft, against "AMBER at most".

Ice pellets give the confirmed zone too since #1175 item 7: fine-level profiles are nearly always called ice pellets. Before that, the confirmed zone fired on 0 of about 57,000 reports in the US hindcast (#1000).

**Why.** A surface report can check freezing rain at the ground; nothing can check it aloft. GFS rain water at or below 0 °C covered 8 to 12 % of Europe on a quiet day, mostly showers just above the freezing level, hence the −2 °C and 1,000 ft limits.

**Rejected.** Setting `sld_risk`. Excluding convective columns (left to the replay). A rain / (rain + snow) gate.

**Open.** The two limits are provisional. Before `live`: replay winter flights, sweep the limits per model (1,000 ft is a different number of levels on each), and write the chosen values here. Briefings from before §83 have no GFS rain water. The warm-nose fix belongs to #1175 item 7 and #411.

## 85. The flight path: climb and descent per aircraft, in shadow until replayed (#1005)

**Date:** 2026-11-17 · **Status:** Current, changed by §87 (wind) and §102 (stepped levels). The title is old: `designs/flight-path.md` says it is live in production. The code default is still `shadow` · #1005

**Rule** (`analysis/flight_path.py`, cards in `advisories/_flight_path.py`)
- **One path per briefing**, from the aircraft: class preset plus the pilot's own figures. All models share it.
- **Iced rate:** an aircraft without FIKI climbs and descends through ice at 0.7 × the clean rate (`ICED_RATE_FACTOR`), so its time in ice is longer. FIKI uses the clean rate. Owner decision: rates can be adjusted later.
- **Graded on the band flown:** in climb and descent, icing zones and BKN/OVC layers are cut to the altitudes the path crosses between the midpoints to the next route points.
- **Extent:** climb and descent stay in the route total (§27), graded at their own heights.
- **Exposure:** vertical parts = iced thickness / rate. Level parts use the cruise ground speed (§56).
- **Duration:** the flight's stored duration wins; path times are scaled to it.
- **Scope:** icing and cloud cards only. Turbulence, winds, convection and fronts read the cruise level.
- **Switch:** `WB_FLIGHT_PATH` = `shadow` (stored, grades unchanged, recorded as `ShadowGrade(rule="flight_path")`), `live`, or `off`.

**Why.** On a 150 nm leg at 10,000 ft, a fast piston aircraft spends 82 nm climbing or descending. Grading that at cruise is wrong.

**Rejected.**
- One path per model: three top-of-climb distances for one flight.
- Grading a climb at the point's altitude only: it misses layers between points 10 to 20 nm apart. The band is slightly more conservative, and that is accepted.
- 500 ft/min for FIKI aircraft.

**Evidence.** Shadow against live on 271 stored packs (project notes, 2026-11-18, before §87): 30 of 5,465 grades moved, 25 calmer and 5 stricter. Default aircraft only, no winter packs.

**Open.** Presets are typical handbook figures, not checked per type.

## 86. A cloud deck flat on a category threshold keeps the thin-layer thickness (#1003)

**Date:** 2026-11-19 · **Issue:** #1003 · **Status:** Current, changed by §88 (an icing zone widened this way stops at 0 °C)

**Rule**
- A native cloud deck whose peak sits exactly on a category limit (12.5, 25, 50, 87.5 %) has base = top. It is **kept, 1,000 ft thick**, centred on its level.
- One convention for every thin layer (Ogimet, SFIP, SLD, flat decks): `widen_thin_layer`, ±500 ft (`MIN_LAYER_HALF_THICKNESS_FT`, `analysis/sounding/thin_layers.py`).
- Only flat decks change. Thin decks with real edges keep them, so ceilings do not move.
- DD decks are not widened: one that collapses only marks where two wetter decks meet.

**Why:** ECMWF cloud fraction comes in steps of 1/128, so exact hits are common: 4.3 % of columns lost a deck on the PIREP set.

**Rejected:** extending halfway to the next level (about 4,300 ft thick with 100 hPa spacing); a minimum thickness for every single-level deck (lowers some bases by up to 500 ft; needs a replay first).

## 87. The flight path flies the models' median headwind (#1007)

**Date:** 2026-11-18 · **Status:** Current · #1007

**Rule.** The path uses one wind: the median across models, per cell, of the headwind on the route track (`route_headwind_grid`, `analysis/wind.py`). Cells are route points × every 1,000 ft, up to the higher of cruise and aircraft ceiling. All cross-section models count, not only the chosen advisory models. The wind is read at the still-air path's times, in one pass. The grid is stored on the path, so the altitude table and altitude changes use the same wind. No winds at all: the still-air path. The total stays the planned duration.

**Why.** In a 30 kt headwind a piston climb to 8,000 ft covers about 4 nm less ground. Median, so one model with a misplaced jet does not move the shared path.

**Accepted.** A cell no model reaches reads 0 kt, so the wind fades to zero over one 1,000 ft step next to it. Holding the nearest level was suggested and left as an option. The new-flight duration estimate stays still air, as there is no forecast yet.

**Open.** The before and after replay has no recorded result.

## 88. Icing below a thin deck: one source, 0 °C cap, warm cruise, trimmed edges (#1013)

**Date:** 2026-11-19 · **Issue:** #1013 · **Status:** Current. Amends §56 and §58; item 1 confirmed by §108

**Rule** (agreed with the owner). The numbers are cited as §88.1 to §88.5.
1. **Cover.** §54 stays: Ogimet-NWP and IENG scale by the higher of band cover and deck cover.
2. **One icing source.** The digest reads the same methods as the card, from `RouteAdvisoriesManifest.engine_methods`, for icing, cloud and convection (`advise.resolve_waypoint_analyses`).
3. **No icing zone in air above freezing.** Base and top are cut at the 0 °C crossing of the profile itself, so a warm nose counts too (`cap_zone_at_freezing`, all methods). SLD zones are not cut. SFIP paper mode also scores levels up to +0.8 °C (§93); the cut applies to those zones too.
4. **Warm cruise** means the model's temperature at the flown level is above 0 °C, with no margin. Then there are no cruise zones and no minutes, and the clock resets. At or below 0 °C the ±1,000 ft band of §56 applies. Up to 1,000 ft below the lowest level, that level's temperature is used. If unknown, the freezing level decides. The SLD band is not affected.
5. **Zone edges** are the outermost levels at LIGHT or above (`trim_zone_edges`). A "no icing" level between two iced ones stays inside the zone.

**Why.** A pilot flew in clear air at 1,500 ft on a briefing that said RED, 48 minutes of moderate icing. Five small causes added up, and no single one made it RED: a 92 % band cover from a 60 ft deck, the digest and the card on different methods, a zone widened into warm air, a cruise just below the freezing level, and edges set by "no icing" levels.

**Rejected: scale icing by the level's own cloud fraction.** It fixed this flight and passed every test, then lost a third of the icing pilots reported: detection 34 % to 24 % (US reports, 663 icing, 71 none). Widening the match to ±8,000 ft did not bring it back.

**Lessons to keep.**
- Cloud fraction is the share of the box that is cloudy. It does not say how bad the ice is in the cloudy part.
- A change that lowers a hazard is scored against observations before it lands, not after.
- The digest and the card must show the same icing.

**Accepted.** ICON alone still grades that flight RED; the majority outvotes it.

## 89. ICON visibility on the native-grid feed: `rh_icon`, briefings and snapshots (#979 phase 3)

**Date:** 2026-11-23, snapshots 2026-11-26 · **Issues:** #979 (phase 3), #974 · **Status:** Current (owner decision)

**Rule**
- On the v1 feed, ICON's `visibility_m` is **`rh_icon`** (§80), from 2 m temperature and dewpoint, in briefings **and** in map, outlook and alternates rows.
- One method per model, in one table: `DERIVED_VISIBILITY_METHOD` (`analysis/visibility/selection.py`). It fills only what is missing. DWD's own value and a derived one never mix in a slot. Open-Meteo fallback points keep Open-Meteo's value.
- Snapshot rows record it in `visibility_method` (NULL = the model's own), so it is never scored as DWD's. Normal verification scores include it, because that is what pilots see.

**Why**
- Without it, fog or haze with no ceiling reads VFR on ICON.
- It passed the bar on 14 days and 361,902 scored hours. CSI at D0, `rh_icon` against DWD: 16 and 16 (< 1.5 km), 24 and 27 (< 5 km), 16 and 15 (fog). FAR < 5 km: 63 and 64 %. So it is **as good as** DWD's visibility was, not better.

**Rejected for now**
- `icon_blend`: nearly equal, but needs lowest-level cloud water that briefings do not fetch.
- `rap_blend`: forecasts < 8 km almost everywhere (FAR 82 %).

**Known weakness:** `rh_icon` does not see visibility reduced by rain or snow in unsaturated air.

**Open:** score rain and snow cases with winter data. DWD's reference has ended, so the check is METARs, with ECMWF's visibility for comparison (`experiments.toml`, `icon-derived-visibility`).

## 90. Layer edges stay at level altitudes; the merge/split flip is accepted (#869)

**Date:** 2026-11-26, decided 2026-11-04 · **Issue:** #869 · **Status:** Current for turbulence layers; icing zones changed by §88 and §109 (owner decision)

**Rule**
- Layer edges stay at the altitude of the first and last level. Only a layer thinner than 1,000 ft is widened, to ±500 ft.
- For icing, §88 adds to this: edge levels below LIGHT are trimmed, and a zone stops at 0 °C.
- Accepted: a cruise level within a few hundred feet of an edge can change between inside and outside when layers merge or split. Example: 700 hPa alone covers 9,462-10,462 ft, but merged with lower levels it ends at 9,962 ft, so 10,000 ft is outside.

**What reads the edges:** the turbulence card reads Ri layers, and the icing card reads `icing_zones`, which hold SFIP zones by default (§109). E-Shear layers are display only. (The log said SFIP was display only too; that ended with §109.)

**Rejected:** ±500 ft on every edge (more exposure everywhere, to fix a small flip); extending halfway to the next level (about 1,700 ft per edge on coarse tables).

**Look again** if a pilot report or a replay shows a grade moving because of this.

## 91. Airport values stay on the bilinear GRIB blend; no terrain-matched cell (#924)

**Date:** 2026-11-26 · **Issue:** #924 · **Status:** Current. Since §78, "blend" means three cells for ICON-EU and the nearest cell for ICON-D2.

**Rule:** departure and arrival use the same cell sampling as the route. No search for a cell that matches the terrain, no elevation correction, no extra Open-Meteo request.

**Why**
- The surface and the column stay on one model, run and terrain.
- 608 airports, ICON against ECMWF as control, before and after the change: ICON's category score **gained** in every terrain class (flat 2.9, coast 3.3, mountain and valley 4.3 points). No net temperature change in mountains.

**Weak sign:** 26 % of coastal airports are more than 0.2 °C worse, against 10 % of flat ones. That fits a sea cell entering the blend.

**If revisited:** the worst fields are islands and fjords, not high ones. Try removing sea cells from the blend, not an elevation correction.

## 92. Compare view: models agree on CAT and inversions within ±1,000 ft (#1043)

**Date:** 2026-11-29 · **Status:** Current, display only · #1043, #1044 (phones)

**Rule** (`analysis/compare_agreement.py`)
- A model agrees with a CAT or inversion layer when it has one within ±1,000 ft (`TURBULENCE_TOLERANCE_FT`). Icing and cloud need exact overlap.
- Only altitudes where some model really has the layer are drawn. The tolerance changes who agrees, not what is drawn.
- Count only models with data at that point, so a missing model never reads as disagreement.
- Tiers: `all`; `most` = more than half; `some` = at least one and half or fewer.
- Colour = the severity more than half of the models reach. In `some`, the severity every model that has the layer reaches.
- Icing gets a dashed outline when the worst model is moderate or above and worse than the colour.
- Convection counts from `low`; `marginal` does not count.

**Why.** These layers are often a few hundred feet thick. Two models 500 ft apart would never overlap, and every CAT layer would look like one model's opinion.

**Accepted.** ±1,000 ft is a display choice, not a measured error. Two different layers closer than that count as agreeing. No advisory uses this.

## 93. SFIP realigned with Belo-Pereira (2015), behind `WB_SFIP` (#1049)

**Date:** 2026-11-29 · **Issue:** #1049 · **Status:** Current. `paper` is the code default and SFIP the default method since §109

**Rule.** `WB_SFIP=paper` (default; `legacy` still selectable), `analysis/sounding/sfip.py`, after Belo-Pereira (2015):
- With cloud water: M_T × (0.35·M_RH + 0.20·M_ω + 0.45·M_CLW). LIGHT from 25, MODERATE 35, SEVERE 55 (out of 100).
- Without cloud water: M_T × M_RH. LIGHT from 45, MODERATE 80, never SEVERE. §109 mostly replaces this case with Ogimet-NWP.
- Temperature: 0 at +0.8 °C, 0.2 at 0, 1 from −4.5 to −12, 0 at −28. At or below 5,000 ft MSL it is 1 up to 0 °C.
- Humidity: 0 at 60 %, 0.75 at 90 %, 1 at 95 % (97 % at or below 5,000 ft). Cloud water: linear, 1 at 0.4 g/kg. Vertical motion: 1 at −0.5 Pa/s, −0.4 at +1 Pa/s.

**Where we differ from the paper, on purpose.**

| Point | Ours | Why |
|---|---|---|
| Cloud gate | only inside a cloud layer | same cloud as the cross-section |
| Cloud water = 0 | no icing (#807) | the model forecasts no liquid |
| Ice present | cloud water term × glaciation factor | thin liquid in ice is not a full load |
| No ω (ICON) | M_ω = 0, same limits | in the paper's SFIP4, saturated air alone is SEVERE |
| No cloud water | capped at MODERATE | T and RH cannot separate severity |
| Trace | shown as LIGHT | never hide icing |
| Humidity | over water for every model | one rule; reads slightly low in mixed phase |
| Low-level split | altitude MSL, not pressure altitude | no pressure altitude per level |

Icing type uses dry-bulb temperature. AROME does have cloud water (log said it has none).

**Why.** The old form added temperature instead of multiplying by it, and its cloud-water curve rose too fast, so almost every saturated cold level was SEVERE (57 % against 13 % on a synthetic set). On 14 days of US reports skill stayed level (+0.21 to +0.20), and moderate-or-worse calls on "no icing" reports fell from 31 to 22 %.

**What to remember.** SFIP says how likely icing is, not how bad. The paper itself separates severity poorly (ROC area 0.64, against 0.82 for any icing). It is weak from 0 to −2 °C above 5,000 ft, because M_T is small there.

**Rejected.** The paper's SFIP4 for models without ω. Changing only the limits (almost no effect). Our own temperature and humidity curves in paper mode (11 % detection below −14 °C).

**Open.** The cloud gate, the cloud-water-zero rule and the glaciation factor were never tested one by one on pilot reports.

## 94. IAR: icing severity from the ice accretion rate, shadow only (#1051)

**Date:** 2026-11-30 (from git) · **Issue:** #1051 · **Status:** Current, shadow only. Scored 2026-11-30 and did not pass its gate. Next decision by 2027-03-31

**Rule.** IAR (`analysis/sounding/iar.py`) estimates how fast ice builds up, in mm per hour, from the model's cloud water. It is computed on every sounding (`iar_zones`, `iar_mm_h`) and **no advisory reads it**. Plan: `designs/plans/icing-accretion-severity.md`.
- Formula: collision efficiency × cloud water × speed / ice density (Makkonen 2000, Finstad 1988). Sticking and freezing are taken as complete.
- Reference values: 140 kt TAS, 20 µm drops, 3-inch cylinder, 880 kg/m³. In cloud only, T from −25 to 0 °C.
- Light from 6.35, moderate 25.4, severe 76.2 mm/h (¼, 1 and 3 inches per hour). Trace, 1 to 6.35 mm/h, shows as LIGHT. 0.2 g/m³ near −5 °C is about moderate.

**Why.** The other methods separate "icing or not" much better than "how bad". The official intensity scale is a rate of accretion, and we have its main input.

**Result.** The gate was: separate moderate from light reports better than SFIP, without losing detection. On 15 days of US reports (4,549, ECMWF) the moderate-against-light skill was +0.01 for IAR, +0.03 for SFIP legacy and +0.04 for SFIP paper. None differs clearly from zero.

**Known limits.** Model cloud water is a grid average and often too low, so the rate is too low. Near 0 °C not all water freezes, so it is too high there. Only ECMWF was tested. Models without cloud water (UKV) get no IAR; AROME has cloud water (log said it has none).

**Open.** Decide by 2027-03-31 on the US reports. Grading at the aircraft's own speed (#1054) waits for the same decision.

## 95. ECMWF day 8: in briefings, not on the forecast map

**Date:** 2026-12-08 · **Order:** ECMWF 28831, live from the 2026-12-07 18Z run · **Status:** Current

**Rule**
- ECMWF GRIB reaches **192 h** for 00/12Z and 144 h for 06/18Z (`_ECMWF_HORIZON`, `fetch/freshness/registry.py`).
- A D-8 flight gets the full briefing. The shorter long-range form starts at D-9 (`ecmwf_grib_horizon_days()` = 8). "High-resolution guidance first covers this flight from" follows it.
- The **forecast map stays at D+0 to D+6** (`ECMWF_MAX_STEP_H = 168`, `tasks/forecast_grid.py`).

**Why the map stops earlier:** D+7 would have two models and three hours a day, for about 1/7 more rows, at a range where skill is low. Look again if pilots ask.

## 96. 3D Synoptic snapshot: heights, H/L, towers, icing proxy, front links (#1071)

**Date:** 2026-12-12 · **Status:** Current, changed by §99 (graded icing volume replaces the yes/no proxy on web) and §97 (ICON) · #1070, #1071, #1072

A picture of the model. Nothing here feeds an advisory. Design: `atmos3d.md`.

- **Heights.** `deg0l`, `degm10l`, `hcct`, `cbh` are above the model's ground. Add the model's own surface height, never SRTM. "None" is ≥ 9,999 m, but for `hcct` only 9,999 itself (±0.5), because real tops go higher. A negative `deg0l` is kept.
- **Rates.** Difference from the previous available step over the real gap (1 h to +90, 3 h to +144, then 6 h). Assuming 1 h tripled the rate past +90 h.
- **Highs and lows** (`centres.py`). Smoothed `msl` (σ 1.5 cells), extremum within ±250 km, window at least 80 % valid. Closed when the whole 250 km ring differs by at least 1 hPa, or the 450 km ring by 2 hPa. On the frame edge: kept as "centre outside" only if at least 40 % of the 450 km ring is valid and differs by 2 hPa. Same-kind centres within 500 km: the deeper wins.
- **Towers** (`convection.py`). Convective precipitation above 0.1 mm/h, the briefing's own trigger; CAPE is not a trigger. Groups over 20,000 km² are cut into 5 × 5 cell tiles. A column is drawn only when the group's highest top reaches FL180 (`COLUMN_MIN_TOP_FT`), from the median `cbh`. Rejected: lower triggers, which drew 75 to 154 shallow showers per step.
- **Tower strength.** CAPE ≥ 1,000 J/kg is strong. CAPE ≥ 300 or any lightning (≥ 0.01 km⁻² day⁻¹) is moderate. Else weak; neither field: grey. Display only, tuned for ECMWF on one day. Rejected: strength from the top alone, which called weak winter showers "high".
- **Cloud phase and icing proxy.** No cloud below 1e-6 kg/kg; liquid or ice above a 90 % share, else mixed. Proxy = cloud ≥ 30 %, 0 to −20 °C, and liquid or mixed. Rejected: temperature alone, which marked nearly all December mid-level cloud. §99 now grades the icing; the proxy is still written for older readers.
- **Front links** (`LINK_MAX_KM`). Lines are those of the 2D map (`default` gate, at least 200 km). A segment links to the next level when both ends are within 300 km of one line of the same type and the matched part is at most 3 × longer. The upper line shows the cold side: cold triangles point away from it, warm semicircles toward it. No match, no symbol; none on quasi-stationary fronts.

**Open.** FL180 on a summer run. Group top as maximum or percentile.

## 97. 3D Synoptic snapshot for ICON-EU (#1077)

**Date:** 2026-12-12 · **Status:** Current, changed by §101 (phase and icing where model-level cloud water is present) · #1077

Same scene and rules as §96, from ICON-EU. Differences:

- **Sampling:** nearest native cell, as the ICON front grid (§78), so fronts and scene use the same values. Route points use barycentric sampling.
- **Heights:** `HZEROCL`, `HTOP_CON`, `HBAS_CON` are already MSL. A negative `HZEROCL` goes to the model's ground. Tops and bases ≤ 0 are none. Ground comes from the column and `PS`, not `HSURF`.
- **−10 °C level:** the highest crossing in the column; the ground if it is already colder; none if never that cold.
- **Phase without cloud water:** liquid above 0 °C, ice below −20 °C, mixed between, and no icing. Temperature alone would mark nearly all mid-level cloud. With cloud water, §101 applies.
- **Rates:** against the previous step, 1 h to +78 h, then 3 h.
- **Precipitation type:** `WW` mapped to ECMWF's codes. Thunderstorm with hail is rain: hail is not ice pellets.
- **Towers:** no CAPE or lightning is fetched, so no strength, drawn grey. ECMWF's scale is not applied to ICON.
- **Wide pressure map:** ICON's own, empty where ICON-EU does not reach. Never ECMWF's: the scene stays one model.

## 98. Cloud Tops: only BKN / OVC decks block getting on top

**Date:** 2026-12-13 · **Status:** Current

**Rule:** Cloud Tops counts only **BKN and OVC** layers (`_BLOCKING_COVERAGES`, `analysis/advisories/cloud_top.py`), the same set that VMC at Cruise treats as IMC. FEW and SCT never flag a point, whatever their tops. Only layers the pilot could enter count: base ≤ cruise + margin and ≤ the flight ceiling.

**Why:** the card asks "can I get on top?". Scattered cloud is not a deck to climb over. A scattered cumulus field with tops to 18,873 ft graded RED while VMC at Cruise said "mostly clear" on the same route (EGJA to EGHO, 2026-12-17).

**Not lost:** scattered convective cloud above cruise is still graded by the convective cards and VFR Feasibility.

## 99. 3D Synoptic icing: SFIP-paper severity volume for ECMWF (#1087)

**Date:** 2026-12-13 · **Issue:** #1087 · **Status:** Current, display only. ICON added by §101

**Rule.** The 3D Synoptic view shows icing in four steps, `icing_<p>` 0 to 3 (none, light, moderate, severe), from 1000 to 400 hPa. No advisory reads it; the route icing card stays the reference. Details: [atmos3d.md](./atmos3d.md).
- `sfip_paper_grid` is the array twin of the route's SFIP (§93): same curves, limits, rounding and glaciation factor. Change both together; a test compares them.
- Always the `paper` form, whatever `WB_SFIP` says. Since §109 that is also the route's default, so the two differ only with `WB_SFIP=legacy`.
- Cloud gate: the cell's own cover ≥ 30 % (`CLOUD_MIN_PCT`). The route uses cloud layers along the profile, which a grid cell does not have, so they can differ at thin or broken cloud and at layer edges.

**Why.** One definition of SFIP. The old form would fill the volume with SEVERE. 1000 hPa is included for winter freezing fog and stratus over low ground. Above 400 hPa it is nearly always too cold.

**Open.** 900 and 800 hPa are not drawn: they would add cloud and height to every layer, so they wait for a look at real runs.

## 100. Observed radar heights: an echo top is not a cloud top (#1093)

**Date:** 2026-12-13 · **Status:** Current, display only. Issue #1093. Design: `radar-volumes.md`.

**Rule** (`observed/radar_profile.py`), for the radar heights on the cross-section:
- **An echo top is not a cloud top.** 18 dBZ is the echo top, 45 dBZ the core top. Cloud goes on above, often thousands of feet. The text always says "echo top", and it never replaces the satellite tops.
- **Three states:** a dBZ value, clear (a beam passed and saw nothing), or not seen (no beam). "Not seen" is hatched, never drawn as clear. A top with unseen air above it reads "or higher".
- **The nearest radar wins**, not the highest value; within one radar the tilts take the maximum.
- **A sample fills the full 1° beam**, so far echoes look taller, by up to about 4,000 ft at 150 km. The error is on the high side.
- No advisory, grade, alert or digest sentence reads these heights. Any such use needs a check on a corpus first.

## 101. 3D Synoptic cloud shade, and ICON cloud water from model levels (#1100)

**Date:** 2026-12-15 · **Issue:** #1100 · **Status:** Current, display only. Details: [atmos3d.md](./atmos3d.md)

**Rule, shade.** A puff in the 3D view is darker when more cloud lies **above** it: shade = 1 − exp(−W / 0.3), where W (kg/m²) is the cloud water and ice above plus half of the level's own layer (`atmos3d/clouds.py` `cloud_shade`). The darkest grey is 0.35. One curve for both models. Rain and snow do not count.

**Rule, ICON.** Cloud water and ice come from ICON's model levels 35 to 74 (`read_condensate`), because its pressure-level files have none. ICON then gets the same phase, icing volume (§99) and shade as ECMWF. SFIP is scored without ω, as in the briefings. A step without cloud water keeps the §97 rules and says so (`rules.condensate: "missing"`).

**Why.** Cloud looks dark where little light gets through. Seen from above, a thick cloud's top is its brightest part, so thickness alone is the wrong cue. With one curve, a difference between models is weather, not method.

**Accepted.** ICON has no cloud water above about 300 hPa, so it can look a little lighter than ECMWF under deep cirrus.

## 102. Stepped cruise levels: each segment graded at its own level (#1106)

**Date:** 2026-12-17 · **Status:** Current · #1106

**Rule.**
- **Grade at the level held.** A card reads the level the path really holds at that point (`cruise_level_ft`, `level_ft_at`), not the one asked for. If the aircraft cannot reach a level in time, the reachable altitude is graded and the plan says so ("only N ft reachable"). Owner decision 2026-12-17.
- The path always starts and ends at the fields.
- A change starts at its waypoint (ICAO Field 15), at the normal climb or descent rate, with the iced factor of §85.
- Whole-route numbers use the highest level (vertical cost model) or the distance-weighted mean level (cruise TAS, centre of the mitigation search).
- A mitigation says "climb" or "descend" only when the new altitude is above or below every planned level.
- A flight with one level is unchanged.

## 103. A METAR is compared with the model at its own time, and its age bounds the §44 rule (#1105)

**Date:** 2026-12-19 · **Status:** Current for the comparison and the TAF trend; the prompt rule is only in `briefer_v7`, not the default (`briefer_v6`) · **Issue:** #1105

**Rule**
- **A METAR is compared with the model at the METAR's own time** (`run_observation_comparison`), using the nearest model hour within 90 min (`METAR_MODEL_HOUR_MAX_GAP`), else the ETA hour, named as such. The line gives the observation time, the gap to the ETA and the model at the ETA. Wind and visibility use the same hour.
- The model category at that hour comes from a sounding analysed at that hour, as in the advisories.
- No visibility difference against `9999` when the model has as much or more.
- **The TAF line carries a trend** (`read_taf_trend`): BECMG / FM groups that start by ETA + 1 h, with the category once complete, and improving / steady / deteriorating.
- **Prompt, `briefer_v7` only:** §44 rule 4 holds for an observation within about 1 h of the ETA, or at any gap while the airport's own TAF at ETA agrees with it. An earlier one that the TAF and the models expect to improve is reported as observed then. It is never "worse than the models at departure".

**Why.** At EDMA a 05:50Z METAR (MVFR) was compared with the models at 08Z, and the digest led with "worse than the models". The models were right. 1 h is the cautious end of the 1 to 2 h discussed: a later observation keeps the rule that can raise the colour.

**Rejected:** comparing at the ETA and only showing the age (keeps mixed times). Reusing the ETA sounding for the METAR hour (mixes two hours). A trend from the hourly TAF strip (it shows a BECMG only once complete).

**Open:** `briefer_v7` becomes the default only after an `/eval-digest` run shows no loss on cases where an early bad METAR did persist.

## 104. Corridor cloud is display only (#1131)

**Date:** 2026-12-22 · **Issue:** #1131 · **Status:** Current, changed by §112 (a profile can choose to grade on the corridor)

**Rule.** The cross-section can show the most cloud on a 30 km line across the track (15 km each side), and a version faded by how much of the line is cloudy ([cloud-corridor.md](./cloud-corridor.md)). It is a picture of the worst case nearby, for the pilot to judge.
- Nothing graded reads it unless the profile turns on `corridor_grading` (§112). The values sit in `RoutePointAnalysis.corridor_cloud_layers`, outside `SoundingAnalysis`.
- The default view is Route only.
- Missing samples are unknown, not clear. A level needs half of its samples.
- The corridor never shows less cover than the route, nor a thinner layer.

**Why the last point.** A layer ends at its own category's limit, so a corridor BKN layer could be 145 ft thick where the route's SCT layer was 3,400 ft. The corridor layer is extended to the route layer's edge.

**Rejected.** Feeding the corridor maximum into the ceiling or cloud cards: it would raise grades for cloud the route never meets. A disc around each point: the line is what is flown past. An average: it hides the worst case. Ending every layer at the FEW limit: layers thicker than the route's for the same cover.

## 105. Debrief: "heavy showers en route" only on a 3 NM track band (#1145)

**Date:** 2026-12-24 · **Status:** Current. Issue #1145. Design: `debrief-report.md`.

**Rule** (`observed/sampler.sample_track_band`, `debriefs/report.py`):
- **On track = within 3 NM of the filed route line** (`TRACK_BAND_NM`), in pieces that cover the whole route.
- ≥ 41 dBZ in that band: "Heavy showers en route". It can count as different from the forecast.
- ≥ 41 dBZ only in the 10 NM disc: "Heavy showers near your route". It is not a forecast miss.
- Band unknown: treated as near. A band seen only in part and dry is unknown, not clear.
- Lightning stays a 10 NM signal.
- With planned times the text says "at the planned times".

**Why:** "en route" was said for an echo 8 NM away while the aircraft saw light rain. 3 NM and not 2, because the line is the filed route and not the flown track.

**Rejected:** a 2.5 NM disc per point (misses half of the track between points); the existing 5 NM disc (too wide, and zero width midway between points); the position of the peak only (misses a second heavy echo on the track).

## 106. Corridor icing is display only, worst per level from each sample's own column (#1137)

**Date:** 2026-12-25 · **Issue:** #1137 · **Status:** Current, changed by §112 (opt-in grading; samples kept for 3 h instead of 2 h)

**Rule.** In the corridor views the Ogimet-NWP and SFIP bands show the worst icing of the 15 samples across the track. Display only, as §104 (`RoutePointAnalysis.corridor_icing`).
- Each sample runs the route's own functions on **its own column**; then the worst per level is kept. Never mix the highest cover of one sample with the highest cloud water of another: that invents icing nobody meets.
- Every sample uses the route's CAPE (none is stored per sample). Off the route, Ogimet-NWP scales by the sample's own deck cover.
- A share needs 8 of 15 known samples. Corridor icing is never below the route's.
- The faded view never hides moderate or severe icing: opacity is at least 0.6 (light 0.25).
- Samples are kept within 3 h of the pass at each point. Other hours show the route's icing.

**Rejected.** Ogimet-DD, IENG and SLD in the corridor: they need the full sounding of each sample, which is not stored. An average: it hides the worst case.

## 107. Fronts shown to everyone, not in the overall grade (#196)

**Date:** 2026-12-25 · **Status:** Current · #196

**Rule.** `auto_front_detection` is on by default. The fronts card is for information (`affects_grade=False`, `advisories/fronts.py`): its colour shows, but the overall assessment, its reason and the digest's grade leave it out, like frost (§69). This holds for every profile, also those that had fronts on before.

**Why.** The lines have been scored against the DWD and Met Office charts since 20 Nov 2026 (`/front-review`, 83 chart times). That measures where the lines are, not whether AMBER or RED match the flight. Owner's call. Weather on a front is already graded by the cloud, icing, convective and wind cards.

**Note.** When there is a digest, it sets the grade, so there the exclusion is a prompt rule (`briefer_v6` / `v7`), not code.

## 108. Icing cover: gating by the level's own cloud fraction gains nothing, §54 stays (#1017)

**Date:** 2026-12-26 · **Issue:** #1017 · **Status:** Current. An option was tested and rejected; §54 stays

**Rule.** Ogimet-NWP and IENG keep scaling by max(band cover, deck cover) (§54). The level's own cloud fraction neither gates nor scales icing.

**Tested.** Icing only where the level's own fraction is ≥ 10 %, with no scaling. 41 days of US reports, ECMWF, 14,081 reports (10,969 icing, 3,112 none):

| Ogimet-NWP | detection | false | skill |
|---|---|---|---|
| §54 (kept) | 41 % | 23 % | +17.6 |
| no scaling, fraction ≥ 10 % | 43 % | 25 % | +17.9 |
| no scaling, fraction ≥ 20 % | 38 % | 22 % | +16.6 |
| scaled by own fraction (§88) | 33 % | 18 % | +15.1 |

**Why not.** The gain is noise (+0.2, range −0.4 to +0.8). The 10 % gate changes only 42 reports, because a model cloud layer already needs 12.5 % cover. Without scaling every grade goes up, on light and "no icing" reports too, so there is more AMBER and RED but no better information. It also misses the flight that started it (15 % fraction). IENG gives the same answer.

**Where Ogimet-NWP really misses.** From −20 to −14 °C it caught 4 % of the reported icing, in a band with 22 % of all icing reports: its stratiform index is zero there. §109 answers this.

**Limits.** ECMWF over the US only. Pilots report "no icing" less regularly than icing, so compare the rows and do not read the rates as true rates.

## 109. SFIP-paper is the default icing method; SFIP SEVERE is shown but does not set the colour (#1154)

**Date:** 2026-12-27 · **Issue:** #1154 · **Status:** Current

**Rule.**
1. **Default.** `ENGINE_METHOD_DEFAULTS["icing_method"] = "sfip_nwp"`, with `WB_SFIP` = `paper` (§93). A profile that stored a method keeps it.
2. **SEVERE stays visible** in the SFIP zones, cross-section, Skew-T and 3D view.
3. **SFIP SEVERE does not make the card RED.** A stretch whose SEVERE comes only from SFIP is graded by the moderate rules of §56 (5-minute limit, escape). The text says "severe icing possible". SEVERE from any other method at one point is still RED. SLD is not touched by this rule (§84; in shadow by default).
4. **Altitude solver.** For FIKI, SFIP SEVERE costs 6 (moderate 3, light 1) and is never a wall. For non-FIKI it is a wall, as moderate is.
5. **No cloud water: Ogimet-NWP.** If a sounding has no cloud liquid water at any level (`model_cloud_water` is `False`), the whole sounding is graded on Ogimet-NWP, never level by level (`tasks/advise._resolve_sounding`, `icing_sfip_fallback`). The card says so. This also applies to profiles that chose SFIP. Today it concerns only UKV. Old packs, and soundings without the model's own cloud layers, keep SFIP.
6. **Digest.** SFIP SEVERE is printed as `severe-possible`, and the prompt says it never makes the briefing RED alone.

**Why SFIP.** US reports, 16 Nov to 27 Dec 2026, ECMWF, 11,078 icing and 3,136 none:

| | detection | false | skill |
|---|---|---|---|
| SFIP paper | 47 % | 27 % | 20.6 |
| Ogimet-NWP | 41 % | 23 % | 17.6 |

The gain is +3.0 [+1.7, +4.2]. It comes from −14 to −20 °C (+11.1, detection 30 % against 4 %). From −3 to −14 °C they tie, from 0 to −3 °C SFIP is worse (−4.6), and below 10,000 ft they tie.

**Why not RED on SFIP SEVERE.** It is called on 10 % of "no icing", 22 % of light, 27 % of moderate and 38 % of severe reports: 15 hits in 2,813 calls. Saturated air with gentle lift reaches it with almost no cloud water. It does rise with the reported severity, so it stays visible.

**Why Ogimet without cloud water.** With cloud water removed, SFIP skill is 6.2 points below Ogimet-NWP under 10,000 ft.

**Winter check.** 110 production briefings re-graded, old default against new: non-FIKI 34 RED to 31, FIKI no RED. One flight got worse.

**Rejected.** Changing the formula: a cloud-water floor of 0.25 g/kg cuts SEVERE to 2 % of "no icing" but also to 18 % of severe reports. IAR as the source of severity (§94).

**Open.**
- SEVERE setting the colour again: revisit with a few hundred severe reports (about one usable a day).
- ICON and GFS cloud water was never checked against icing reports. In the winter check ICON was GREEN while ECMWF showed icing in 10 of 100 briefings; which is right is not known.

## 110. A radar storm the briefing forecast is not "worse than the briefing" (#792, from #791)

**Date:** 2026-12-29 · **Status:** Current. Issues #792, #791. Design: `live-observation-layer.md`.

**Rule** (`analysis/forecast_compare.py`): a radar storm is "as briefed" when a model's Convective ribbon was AMBER or RED within ±10 NM along the route of the storm's present place (`ALONG_TOLERANCE_NM`).
- Any one model is enough. When they are not more than half of the models that graded the place, they are named: "as briefed by GFS and ICON".
- A cluster is as briefed only when each of its storms was, and it names only models that had all of them.
- No forecast for that place = unknown, never "not forecast".
- Convection the advisory set aside because its tops are below cruise reads "not forecast".
- Only against a real briefing, not against a start made by live tracking.
- **Wording only:** the row stays `worse`, with the same tier and alerts (§41) and the same count. The headline and the highlight read it as briefed. Alert and push text carry the words too.

**Why:** a flight briefed with scattered cells read "1 worse since the briefing" for those same cells. The pilot asks: "is this what I was briefed?"

**Rejected:** a new change direction (older apps could not read it); projecting the storm to the abeam time (±10 NM already covers the drift, and projections are never acted on, §41); removing these storms from the count (Android would say "Stable" above a red row).

## 111. The IFR card folds in IFR availability at both ends (#863)

**Date:** 2026-12-29 · **Status:** Current; same pattern as §22 · **Issue:** #863 · Owner decision

**Rule** (`ifr_feasibility._availability`). At each end the IFR card takes worst(weather, IFR availability), with no cap.
- Availability comes from the sibling cards' own functions, `grade_departure_model` and `grade_arrival_model`, never worked out again.
- The departure side reaches AMBER at most, because its card never goes RED. The arrival side can reach RED: no approach in IFR weather, below best-case minima, or a tailwind out of limits with no circling ceiling.
- The card prints its own short clause for that end.
- A data gap (no lookup, `lookup_failed`, `coverage_gap`) changes nothing. No procedures in a surveyed country is not a gap.
- The GB exemption carries over, departure only.
- A switched-off Departure or Approach card still feeds the IFR card, with default settings. The switch decides what is shown, not what the IFR card knows.

**Why.** At LSZF (no IFR procedures, MVFR) the IFR card said GREEN beside a departure AMBER, and the digest followed the GREEN.

**Evidence.** Replay of 286 packs: six grades changed, all arrivals with no published approach and at least one model below VFR.

## 112. Corridor grading: opt-in per profile, half the corridor counts (#1138)

**Date:** 2026-12-29 · **Issue:** #1138 · **Status:** Current. Opt-in, live since 30 Dec 2026. Lead section for corridor grading

**Rule.** The profile setting `corridor_grading` (off by default, in no starter profile) grades en-route cloud and icing on the 30 km line across the track. When it is off, §104 and §106 apply and nothing graded reads the corridor. Design: [cloud-corridor.md](./cloud-corridor.md#corridor-grading-1138).
- **Cloud, per level:** OVC if at least half of the known samples are overcast, BKN if at least half are broken or more. The level takes that category's lower limit (87.5 % or 50 %), never below the route's cover. Less cloud than that never counts. Unknown keeps the route. The ceiling is recomputed (`build_corridor_graded_cloud`).
- **Icing, per level:** the highest risk that at least half of the known samples reach. Fewer than 8 of 15 known keeps the route. A band is **added** where this is above the route's risk; route zones are never replaced, so their SLD flags, §109 and the escape still hold. Ogimet-NWP and SFIP only (`build_corridor_icing_graded`).
- **Where:** from 5 NM after departure to 5 NM before arrival. The airport ends, airport ceilings and the comparison with observations stay on the route.
- **Cards:** cloud top, VMC cruise, VFR feasibility (cloud), aircraft icing, IFR feasibility (icing), and the retired FIKI and escape cards. Convective character and freezing precipitation stay on the route.
- **Models without corridor data** (UKV, AROME, GFS, an unsampled ICON variant) keep their vote, graded on the route. Each model's line says "within 15 km of track" or "on route".
- **Time scan:** a candidate time with fewer points graded on the corridor than the planned time is refused, so no time looks better only because it was graded on the route. Icing samples are kept for 3 h either side of the pass for this.

**Why half.** One overcast sample in 15 is what the "Max" view shows, and what this rule must not grade.

**Replay (1 Jan 2027).** 251 production briefings of 121 flights. Of about 2,080 card lines, 14 got worse and none better; 6 briefings changed a card's colour. No sign of over-warning, on one week of weather. Changes were read from the card texts, not on the cross-section. The owner kept the switch visible.

**Accepted (owner).**
- A card can still improve when one model gets worse. That is the MAJORITY rule, not the corridor.
- Cloud top can quote a lower top when OVC splits a deck. The top of the overcast is the one to quote when only broken cloud lies above it.

**Rejected.** A share below half (overstated a 2,000 ft deck). Replacing the route's icing zones. Grading convection on the corridor: it is only a few model cells, and ICON-D2 already uses a 10 NM maximum.

## 113. E-Shear keeps the kt units and has no SEVERE, from US pilot reports

**Date:** 2027-01-02 · **Status:** Current; replaces §8(b) and #1175 item 8 · Owner decision

**Rule** (`analysis/sounding/e_shear.py`). `E = (5·HWS + VWS² + 42)/4` with vertical shear in kt per 1,000 ft and horizontal shear in kt per 100 nm. LIGHT from 40, MODERATE from 80, nothing above. Display only, as before.

**Why.** The #1003 collector also keeps the turbulence groups of US PIREPs, never scored until now. 26,509 reports over 48 days (16 Nov to 2 Jan), against the ECMWF column at the same place and hour. Share of moderate or worse reports caught when 5 % of smooth reports are flagged:

| Height above ground | kt units | Dutton's SI units | Wind speed alone |
|---|---|---|---|
| All | 26 % | 21 % | 22 % |
| Below 3,000 ft | 35 % | 32 % | 45 % |
| 3,000 to 10,000 ft | 32 % | 23 % | 28 % |
| Above 10,000 ft | 29 % | 32 % | 19 % |

- The kt units rank reports better overall and below 10,000 ft (95 % range excludes zero). Above 10,000 ft there is no clear difference. They give horizontal shear 3.6 times the weight, and it is the better half of the formula.
- **No SEVERE:** E ranks a severe report above a moderate one 51 % of the time below 3,000 ft and 63 % above 10,000 ft (50 % is chance). In SI units SEVERE also covered 12 % of the light reports below 3,000 ft.
- E at 80 catches only about 20 % of moderate reports. No band does not mean smooth air.

**Rejected.** Hiding E-Shear below 3,000 ft: METARs near 16 flights showed few gusts under SEVERE bands, but METARs only see the surface, and the PIREPs show skill there.

**Limits.** US, ECMWF, one early winter. Pilots report bumps more readily than smooth air, so the comparison between signals is sound, the absolute shares less so.

**Open.** Rerun with `scripts/icing_pirep_collector.py score-turbulence` on the compute node when the formula changes, and once with summer reports (the collector runs all year). Plain wind beats every shear index below 3,000 ft: a lead for the boundary-layer idea in the January 2027 review (section 3, item 2).

## 114. Strong wind low down: a "likely bumpy" line, no colour (#1179)

**Date:** 2027-01-02 · **Status:** Current. Display only until summer reports are scored · **Issue:** #1179 · Owner decision

**Rule** (`analysis/advisories/_low_wind.py`, data in `VerticalMotionAssessment.low_winds`).
- The wind is the model's at 2,000 ft above its own ground (from its surface pressure, §29), at departure and at arrival, linear between levels, never extrapolated. Where the cruise is below 3,000 ft above ground on those points, also the wind at the cruise level.
- Shown from 30 kt, as printed (rounded). One step only.
- "Below" is the higher of 3,000 ft above ground and the mixed layer top, as an altitude rounded to 500 ft. The wind height is rounded to 100 ft.
- The cruise is "in it" when the cruise wind is 30 kt or more, or when the cruise is under that height and the 2,000 ft wind is 30 kt or more. Then the card says "Likely bumpy at cruise", never "mostly smooth".
- Across models: majority uses the middle model at each end (the lower of the two middle ones when even), worst-case the strongest. Each model's own row keeps its own wind.
- No colour changes, at any wind, for all aircraft types. The AI digest is told the line is informational.
- No line where the model's ground is unknown, on an UNAVAILABLE model, or on briefings before #1179 (the levels are stored at analysis, because `derived_levels` is not saved).

**Why.** US pilot reports below 3,000 ft above ground, ECMWF wind at the report's height, 16 Nov 2026 to 1 Jan 2027: moderate or worse goes from 7 % under 10 kt to 40 % at 35 to 45 kt (piston aircraft, 1,131 reports). Wind ranks a moderate report above a smooth one 83 % of the time, better than E-Shear (§113). On 39 dev flights, 11 had 30 kt or more at an end, and at 35 kt the card was green on 5 of 6.

**Rejected.** Two steps, "some bumps" at 20 kt and "likely bumpy" at 35 kt. The mixed layer top alone as the band: outside ECMWF it is missing on 40 to 70 % of windy points and about 1,300 ft when present. AMBER to make it visible: the grade waits for summer reports.

**Departure from the plan.** The plan reads the cruise case from the cruise wind. A cruise under a deep mixed layer top (above 3,000 ft above ground) with a strong 2,000 ft wind also counts, so the card never says "mostly smooth" about the air the cruise is in.

**Open.** Thermals: a hot, calm afternoon still reads "Smooth ride expected". Rerun `scripts/icing_pirep_collector.py score-turbulence` (wind steps, all and piston) on summer reports (#1003) before the line touches a colour. Hills and lee rotor are not tested.

