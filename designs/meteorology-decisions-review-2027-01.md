# Meteorology decision log: review, January 2027

> Review of `meteorology-decisions.md` (112 sections, 9,622 lines) against the code on `main` (89d2ff5e), plus a
> look at recent model changes and research. Outcome: the code bugs are issue #1175, and the log was shortened with
> its full text kept in `archive/meteorology-decisions-history.md`. Section 3 is for discussion, nothing there is decided.
> Evidence marks: **[R]** reproduced on a synthetic
> case, **[C]** read in code, **[A]** reported by one audit pass and not re-checked, **[O]** opinion.
> Not checked: production settings, production data, the apps, and how often each bug changed a real briefing.

## 1. Code bugs found on the way

| # | What happens | Evidence | Direction |
|---|---|---|---|
| B1 | **The alternate check forgets a finished `BECMG`.** TAF `9999 SCT030 BECMG 2006/2008 3000 BR BKN005`, ETA 12Z: the alternate window reads no ceiling / 10 km; the §32 reading of the same TAF gives 500 ft / 3,000 m. `tasks/alternate_requirement.py` `_taf_instant_trends` uses `applicable_trends`, which drops a group once its period ends. `FM` is read correctly. §32 fixed this fault for the digest and wrongly calls the alternate windowing equally conservative. Fix: use `taf_conditions_at` in both. | [R] | **Unsafe** |
| B2 | **The "confirmed SLD" zone almost never exists.** `detect_warm_nose` decides ice pellets by counting cold levels (≥ 3), so on 25 hPa levels a −2/−3 °C cold layer is always "ice pellets", and no SLD zone is built for those. Same profile on coarse levels: freezing rain. Known from #1000 (0 zones in 57k reports), noted for #411, absent from §84. The freezing precipitation card still goes RED. | [R] | **Unsafe** once §84 leaves shadow |
| B3 | **UKV and HRRR can grade convective RED on CAPE alone.** §18/§26 cap a model without its own convective evidence at AMBER. Both declare `convective_scheme_absent`, so `assess_convective_nwp` returns a CAPE grade instead of `None`, `convective_nwp_fallback` stays False and the cap is skipped. One point at CAPE ≥ 1,000 is enough. | [C], [A] ran it | Over-warns |
| B4 | **UKV ceilings have field elevation subtracted twice.** UKV stores AGL (§72); `_nwp_ceiling_is_agl` knows only `ecmwf`. 1,200 ft AGL at a 600 ft field reads 600 ft: IFR instead of MVFR. Also affects verification scores. | [R] | Over-warns |
| B5 | **UKV and AROME convective character always reads "none".** Neither supplies showers, native precipitation, cover or geometry, so unknown reads as quiet, against §51. | [A] | Unsafe |
| B6 | **UKV cloud above 6 km AGL reads as clear.** §72 says the layer logic falls back to RH there; missing fraction is treated as a clear gap. | [C] | Unsafe (high cloud only) |
| B7 | **LOW cover counts toward convective RED.** §18 says MODERATE+ over 50 %. The code gates on LOW-and-up cover, and only an all-LOW route is capped: 1 MODERATE + 5 LOW points of 10 is RED. | [C], [A] ran it | Over-warns |
| B8 | **E-Shear units were probably "fixed" the wrong way (§8b).** (5·HWS+VWS²+42)/4 is exactly Dutton (1980), 1.25·S_H+0.25·S_V²+10.5. KNMI TR-244 eq. 4.34 gives its units as m/s per 100 km and m/s per km, which the code used before §8(b). 10 kt/1,000 ft should give 82 (MODERATE); we give 35 (none). Display bands only, no grade. | [C] + source read | Under-draws bands **Update 2027-01-02:** pilot reports favour the kt units, see §113. |

## 2. Cleanup proposal (done, except as noted)

Done in January 2027, except: no section moved to another doc (step 3; §41 is now the lead section for live alerts), and
open validations stay in each section under **Open** instead of one register (step 4).

Section numbers must not change: 109 files cite them (368 citations outside the log), 98 from Python.

1. **Add "Current rules" at the top**, by theme, one line per rule with live numbers and a § pointer.
2. **Keep each § in place, shortened** to decision, why, rejected options, and a status line. "Files changed", replay
   tables and superseded bodies move verbatim to `archive/meteorology-decisions-history.md`, under the same numbers.
3. **Move what is not meteorology:** notification rules (34-41, 45-47, 77, 110) into one section in
   `live-observation-layer.md`; 52 to `area-outlook.md`; 101 to `atmos3d.md`; 44's evaluations to `digest.md`.
4. **One register of open validations** with a date or "dropped".
5. **House rule:** a section that changes an older one edits that section's status line in the same commit.

### Section by section

Current, keep as is: 16 (fix prompt pointer), 28, 31, 33, 37, 41, 43, 48, 49, 55, 66, 73, 74, 81, 82, 86, 87, 89, 91,
92, 95, 97, 98, 100, 102, 103, 104, 105, 107, 108, 109, 111, 112.
Current, shorten: 3, 6, 7, 10, 17, 22, 23, 27, 29, 30, 32, 42, 50, 53, 59, 61, 62, 67, 71, 83, 88, 99.

| § | Problem | Action |
|---|---|---|
| 1 | Body replaced by its own revisions | Archive the body, keep the final rule |
| 2 | Ogimet is no longer the default (§109) | Marker, shorten |
| 4 | §18 colour, §14 Ph2 agreement, §51 CIN | Marker, shorten |
| 5 | History, no rule | Archive, keep 2 lines |
| 8 | (b) disputed, see B8; (c) "negative Ri → max EDR" now returns None (#807) | Fix, marker |
| 9 | §81 cross-model floor, §82 ptype tier | Marker |
| 11 | (c) no TAS parameter any more; (d) weakened by §53 | Marker |
| 12 | Window defect, see B1 | Fix code, keep |
| 13, 60 | "Experimental / off" contradicts §107; 60's ICON sampling replaced by §78 | Marker |
| 14 | §18, §19, §26; GFS CPRAT "deferred" is done | Rewrite as one rule |
| 15 | §16, §22, §26, §27 | Marker, shorten |
| 18 | Coverage rule differs from code, see B7 | Decide, correct |
| 19 | v1 table superseded inside the section | Lead with v2, archive v1 |
| 20, 21 | §61 (ICON datum); §51a (`hcct`) | Marker |
| 24 | §83 more models, §84 grade path | Marker |
| 25 | (a) by §28; (b) by §31 and (c) by §29, unmarked | Merge 25/28/29/31/59 into "CAT, current rules" |
| 26 | Scope wrong for UKV since §72, see B3 | Fix, marker |
| 34-36, 38-40, 45-47, 77, 110 | Chain of overrides | One live-alert section elsewhere |
| 44 | Says briefer_v4; default is v6 | Marker |
| 51 | (c) by §56 and §109 | Marker |
| 52 | Outlook presets, not briefing meteorology; convective axis not listed | Move to `area-outlook.md` |
| 54 | UKMO / Météo-France notes stale | Shorten |
| 56 | §84, §85, §88, §109; "SLD RED" is shadow | Base for one merged icing section |
| 57 | Two subjects | Split runway / live |
| 58 | "No interpolation at 0 °C" replaced by §88 | Marker |
| 63, 64, 65, 68, 70, 76 | Six steps of one rule | Merge: map and alternates sources |
| 69 | Model coverage reversed since §72/§73 | Correct |
| 72 | B3, B4, B6 | Fix |
| 75 | Code default off | Update status |
| 78 | "ICON has no visibility" replaced by §89 | Marker |
| 79, 80 | Phase log; selection made in §89 | Archive 79, keep 80's bar |
| 84 | Still shadow by default; B2 missing | Record B2 |
| 85 | Says shadow; docs say live; still air replaced by §87 | Update |
| 90 | §88, §109 | Marker |
| 93, 94 | "Not flipped yet", "not scored yet" both done (94 failed its gate 2026-11-30); AROME does have cloud water | Update, shorten |
| 96 | Icing proxy replaced by §99 | Marker |
| 101 | 3D detail | Move |
| 106 | 2 h window is 3 h since §112 | Correct |

### Validations promised, no outcome in the log [A]

- **Weather can answer now (winter):** §9/§17 phase cases, §74 first cold spell, §81 winter replay, §89 visibility in
  rain and snow, §25 winter shear, §19 graupel, §60 700 hPa humidity over ice.
- **A replay or stored data can answer now:** §1 DD vs NWP ceiling on the map (`nwp_layer_ceiling_ft` is stored),
  §11(d) föhn day, §29 Alps, §31 nocturnal jet, §59, §72 before/after, §64/§68 D2 agreement, §103 briefer_v7.
- **Needs summer:** §4, §14, §15 thresholds ("v1, pending calibration"), §18 missed storms, §96 towers.
- **Owner confirmation still open:** §50, §51, §56, §57 margins.

## 3. Meteorology worth discussing

1. **A strong steady storm on track does not alert (§41).** ≥ 41 dBZ also needs lightning, closing or developing
   nearby. A mature 55 dBZ core straight ahead with none of these is only a highlight [C]. Lightning is a weak gate:
   MTG-LI detected 67 % and 56 % of GOES lightning flashes in two 2024-25 comparisons [1]. Suggest intensity alone
   alerts from about 50 dBZ. [O]
2. **No en-route boundary-layer turbulence.** The mixed layer is rightly removed from CAT, but a windy or thermal day
   at 2,500 ft can then read smooth. Low-level GTG work treats the daytime and night-time boundary layer separately
   [2][3]. §31 also deletes nocturnal jet shear on ECMWF only, so models disagree because of method. Suggest a
   "bumpy below X ft" line from boundary-layer depth, wind and gust. [O]
3. **Mountain wave RED is easy to trigger (§11d).** "Oscillating" vertical motion alone lowers RED from 40 to 30 kt, and since
   §53 71 % of GFS soundings are oscillating (was 5 %) [C]. Suggest requiring the ridge-top stable layer. [O]
4. **Low stratus and fog.** `rh_icon` rests on three November days and cannot see snow or rain visibility in
   unsaturated air. AROME has no visibility, and missing visibility grades as VFR [C]. Suggest "visibility unknown".
5. **Icing likelihood used as severity.** SFIP gives likelihood; trace liquid can score its top band [A]. IAR failed
   its gate. Belo-Pereira (2015) also found occurrence far better forecast than severity [4]. A 2026 study (one
   drone, 9 flights) found untuned fuzzy indices near chance (AUC 0.50-0.61), tuned ones 0.76-0.81, and vertical velocity the
   biggest single help in one of them [5]. We score ICON without vertical velocity on thresholds tuned with it. Calibrate
   on the PIREP set in March.
6. **Freezing rain or ice pellets** should depend on cold-layer depth and temperature (Bourgouin-type energy), not level
   count; a freezing surface under a warm first level is missed except by ECMWF ptype [A].
7. **TAF PROB30** is ignored for alternates (§12) but can drive the category and alerts (§32). Secondary summaries
   of the EASA table apply PROB30/40 for persistent conditions such as fog. Check the official table.
8. **Turbulence scale.** We quote moderate from EDR 0.20; US AWC now lists 0.16 for light aircraft (light 0.13, severe
   0.36) [6]. Our EDR is unused in grades, so this costs nothing to adopt.

## 4. Model changes and new data

| Change | Why it matters here |
|---|---|
| **ECMWF 50r1, live 12 May 2026** [7][8] | Part of convective precipitation now goes to the cloud scheme. The log never mentions 50r1. §14's convective-precipitation ladder (0.1/0.5/2.0 mm/h), written June 2026, and §74's split should be checked on data after that date. |
| **Met Office OS48, late Feb / early March 2027** [9] | Value limits plus science changes. UKMO has no fallback (§72): re-check UKV after it. |
| **MOGREPS-UK to replace UKV** (secondary sources only) [10] | No notice found, but UKV is our only UKMO source. Watch. |
| **ICON-D2-RUC**: hourly, 27 h since June 2026, two-moment microphysics with hail [11] | On DWD open data today (`v1/m/icon-d2-ruc`, folder checked; contents not). Best candidate for same-day convection, ahead of any new algorithm. |
| **ICON-D2-EPS / D2-RUC-EPS** on the same server | We have no ensemble. A 20-member spread would say "how likely", which model agreement only hints at. |
| **ECMWF 50r2, Q2 2027** | Format only, meteorologically neutral. Already #1126. |
| **Front detection by machine learning** [12] | National analyses agree with each other at only CSI 0.28-0.50 within 150 km. Useful ceiling for `/front-review`: chasing more than that is noise. |

AI global models (AIFS, AICON) were considered: coarse, and no evidence found of icing, ceiling or convection skill for
this use. Not recommended now. [O]

## Sources

1. AMT 2026, MTG-LI performance: https://amt.copernicus.org/articles/19/6625/2026/amt-19-6625-2026.html (search summary)
2. npj Clim. Atmos. Sci. 2025, global low-level turbulence: https://www.nature.com/articles/s41612-025-01260-0 (abstract level only)
3. Muñoz-Esparza & Sharman 2018: https://journals.ametsoc.org/view/journals/apme/57/6/jamc-d-17-0337.1.xml (abstract level only)
4. Belo-Pereira 2015: https://rmets.onlinelibrary.wiley.com/doi/10.1002/met.1505 (search summary)
5. Atmosphere 2026, 17(12), 1227: https://www.mdpi.com/2073-4433/17/12/1227
6. AWC GFA help: https://aviationweather.gov/gfa/help/
7. ECMWF Newsletter 185: https://www.ecmwf.int/en/newsletter/185/earth-system-science/upgrade-ifs-cycle-50r1
8. ECMWF UEF 2026 slides: https://events.ecmwf.int/event/524/contributions/6111/attachments/3689/6234/UEF2026_ECMWF%20updates.pdf
9. Met Office DataHub: https://datahub.metoffice.gov.uk/support/changes-and-updates
10. https://github.com/openclimatefix/nged-substation-forecast/issues/801 and https://rmets.onlinelibrary.wiley.com/doi/10.1002/wea.70015
11. DWD ICON database reference: https://www.dwd.de/SharedDocs/downloads/DE/modelldokumentationen/nwv/icon/icon_dbbeschr_aktuell.pdf
12. SATFRONT: https://arxiv.org/abs/2610.42111 (search summary)
13. KNMI TR-244 (Dutton index units): https://cdn.knmi.nl/knmi/pdf/bibliotheek/knmipubTR/TR244.pdf
