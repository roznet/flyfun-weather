# Forecast Page

> Pan-European weather overview map with per-airport forecast visualization, powered by standalone verification snapshots, plus a Historical tab replaying METAR / TAF / model runs at any past instant.

## Intent

Provide a spatial overview of current weather conditions across ~690 European airports (watchlist in `configs/airport_watchlist.json`). The page reuses data already collected by the standalone verification pipeline — no additional data fetching required.

**Removed in #154**: the Model Accuracy Map tab and its underlying `get_verification_map_data` query / `verif_map:*` cache keys / `GET /maps/verification` endpoint are gone. Per-airport accuracy is now surfaced via the optimistic-bias leaderboard (see ``metar-taf-accuracy.md``).

## Architecture

```
Backend                                    Frontend
────────                                   ────────
api/maps.py                                maps.html (template)
├── GET /maps/forecast (day,hour only)     maps-main.ts (controller)
│   → cache or map_queries.get_forecast_   ├── state mgmt (day/hour/model/metric)
│     map_data() — per-model + BOTH        ├── 4 tabs: forecast/synoptic/
│     consensus blocks baked in            │           climatology/stats
│                                          │   (+ historical, see below)
├── GET /maps/forecast/days                └── data loading + client rerender
│   → per day: which hours + which         adapters/maps-adapter.ts (API client)
│     models have data (D+0..D+6)          ├── fetchForecastMap(day,hour)
├── GET /maps/airport-weather             └── fetchAvailableDays()
│   → forecast+obs for specific ICAOs      visualization/weather-map.ts (Leaflet map)
│     (map_queries.load_forecast_slot,
│      cache-first; D+0..D+6)
├── GET /maps/area-outlook (#836, agents;
│   map_queries.load_forecast_slots: many
│   slots, fixed query budget; see
│   area-outlook.md)
├── GET /flights/frequent-airports        ├── setForecastData()
│   → top-5 dep/dest from history (#419;   └── weather-map-format.ts
│     consumed by the iOS map only)
api/help.py  GET /help/catalog                  (reads baked consensus + served
└── serves map-metrics-catalog.json              map-metrics-catalog.json colours)
    (colours/thresholds) for iOS          visualization/airport-profile-panel.ts
                                           visualization/synoptic-map.ts (Hewson)
Cache layer:                               visualization/climatology-tab.ts
  verification_cache table (JSON blobs)    (airport-profile SSE panel:
  ├── forecast_map:{ver}:{day}:{hour}       api/airport_profile.py, see below)
  │     (versioned; one entry per day/hour)
  └── staleness: source_max_time vs live MAX

Data source:
  airport_forecast_snapshots table
  (from standalone verification pipeline)
```

## Tabs

The page (titled **Maps** in the nav; was "Forecast") hosts six tabs, in display order `forecast`, `now`, `synoptic`, `historical`, `climatology`, `stats`. `stats` (Accuracy Stats) is admin-only — the tab and panel are removed client-side for non-admins (its `/admin/verification` data is admin-gated server-side anyway), and a `?tab=stats` link clamps to `forecast`, like `synoptic` when a user has hidden it. The forecast and historical tabs are owned by this doc; the others are surfaced here but the analysis behind them lives in their own docs.

**One time control (#1118).** Forecast, Synoptic and Historical share `components/time-stepper.ts`: `[◀][▶] [date ▾] [time ▾]`, all UTC, labels from `utils/utc-format.ts`. Each tab hands it a `TimeAxis` (chronological dates, and the slots on each); the component renders it and steps. Choices: the arrows sit **together** (stepping back and forth one slot is the common move) and skip unavailable slots, crossing into the adjacent date; dropdowns over buttons or a slider because they fit any width (the Synoptic slider was dropped — scrubbing was not useful, one step at a time is); unavailable dates and slots stay **listed and tagged** ("not forecast"), and picking one explains itself via `onUnavailable` instead of selecting. No separate "valid time" readout: the two dropdowns are it. Historical lists its dates newest first (the range runs back months); the others chronologically. Element ids are `<prefix>-prev/-next/-date/-time` (`fc`, `syn`, `hist`); URL keys are unchanged. Now (live) and Climatology (month) don't use it.

### Forecast Overview
- ~620 airport markers (watchlist) on a Leaflet map, color-coded by selectable metric
- **Metrics** (10): Flight Category, Alternate Required (FAA/EASA, #249), Wind Speed, Crosswind, Headwind, Ceiling, Visibility, CAPE, Convective Risk, Cloud Cover
- **Controls**: the shared time control over the day (D-0 to D-6) × sample-hour grid, then the model selector. Dates and hours come from `/maps/forecast/days`, not markup; every day lists the union of the grid's hours, so D-6's missing 09Z/15Z show as "not forecast" rather than vanishing. A load token drops superseded `/maps/forecast` answers (arrows make quick successive loads common).
- **Model modes**: Worst consensus, Majority consensus, or individual model (GFS/ICON/ECMWF)
- **Agreement indicator**: Border color shows model divergence (good/moderate/poor) in consensus modes
- **All mode/metric switches are client-side rerenders.** `/maps/forecast` returns per-model data for every airport plus **both** server pre-computed consensus blocks (`consensus` = worst, `consensus_majority`); the frontend just re-reads the payload and recolours (`weather-map-format.getConsensus`), so changing model OR metric is a pure rerender with no consensus math. Only day/hour changes trigger an API call (different snapshot set)

### Airport Profile Panel
- **Left-click / tap** a forecast marker opens a side panel (`airport-profile-panel.ts`); right-click is a desktop alias for the same handler (touch devices have neither hover nor right-click, so click is the primary entry point).
- **Four view modes** behind a segmented toggle, persisted to `localStorage` under `wb_apProfileView2`: `card` (default), `days` (#1158, below), `cross`, `skewt`. The **card is free** — `airport-summary-card.ts` renders it synchronously from the forecast-map payload the page already holds, with **no network round-trip**. Cross-section and Skew-T are the expensive views.
- **Temp / Dew row** (#948): below the coloured matrix, one plain (uncoloured, not tappable) row shows `4° / 2°` per model, consensus "—", on web, iOS and Android. One row rather than two keeps the card compact and puts the spread side by side. `dewpoint_c` comes from `snap_to_dict` (`dewpoint_2m_c` snapshot column, also read by the historical map and its parquet archive) and is optional on every client: a response cached before it shows `4° / —`.
- Cross-section / Skew-T data comes from `GET /maps/airport-profile` (SSE, in `api/airport_profile.py`) — an on-demand briefing-style profile generated per request, not from the snapshot cache. The stream is warmed **on intent**: pointer-enter, an explicit view switch, or a dwell timer while the user lingers on the card. The panel has its own model selector (`panelDefaultModel()`: the map's model when an individual one is selected, otherwise ECMWF — a consensus mode is not a real model) and requests `_DEFAULT_WINDOW_H` (3) forward hours.
- Clicking a metric row in the card calls back into `setMetric()`, i.e. it **recolours the whole map** to that metric. The card's consensus column mirrors the map's mode (`panelConsensusMode()`), falling back to `worst`.
- **Days view (#1158)**: every forecast day of the airport, one row per date, agreed design "E, vertical meteogram" (proposal page with mockups linked from the issue). A folded day shows the numbers first (lowest ceiling with its hour, strongest wind with day-max gust), then the category strip right-aligned under **one shared hour header**, so hours line up like a calendar; D+6 (06/12/18Z) leaves gaps at 09/15Z. Every day starts folded; opening one shows hour rows (category, ceiling, visibility, wind, crosswind as bars on the catalog's own band colours, `metricValueColor`) and the per-model strips plus the consensus. Night/twilight cells are hatched (`sun_phase`), past ones faded (an hour is past one hour after its valid time). Its own Worst / Majority / model switch opens on **Majority even when the map is on Worst** (worst-of-models at the worst hour reads gloomier than any one model), or on the map's model when the map shows one; switching it never changes the map. A cell or hour-row click moves the map to that slot and stays in Days. No grade and no "best window" (§ product principle: no verdicts).
  - Data: `GET /maps/airport-days?icao=` (`tasks/airport_days.py`, `api/maps.py`), everything computed server side for all modes, so web and phones only lay it out. It reads the forecast-map cache through area outlook's `load_forecast_slots` with its own projection (`project_days_slot`, bump `PROJECTION_VERSION` on change): about 1.4 MB parsed per airport set and slot becomes ~0.9 MB for 620 airports (~27 MB for the 31 slots). The shared slot LRU is sized to one grid per projection (`_SLOT_PROJECTIONS` = 2, raise it with a third) so they never evict each other. An airport on none of the map's slots gets a 404; no map data at all (cache rebuilding) a 503. Consensus per slot: category/ceiling/vis/wind are the baked `consensus` / `consensus_majority`; gust is max (worst) / median (majority) of the models, temperature min / median, and the alternate flag follows the map marker's rule (web `aggAltRequired`: FAA and EASA each reduced as any model / modal with the worse value breaking a tie, required if either is), so Days and the map can't disagree. Cold start: the first call after a new run parses all 31 blobs in the request thread with no single-flight, so concurrent first opens repeat it (accepted, same as area outlook; a lock in `load_forecast_slots` would fix both). The day summary's wind tie goes to the earliest hour. Shared fixture `app/fixtures/api/airport-days.json` (`scripts/export_airport_days_fixture.py`, drift test in `tests/test_airport_days.py`) feeds web, iOS and Android tests.
  - Phones: an **Hour | Days** switch on top of the forecast-map airport card (iOS `ForecastAirportCard` + `AirportDaysView`, Android `ForecastAirportCard` + `AirportDaysView.kt`; layout rules `AirportDaysFormat` on both). On a phone the strip cells are too small to tap, so the whole folded row opens the day and the hour rows move the map. The Days payload is cached 15 min per airport in the map view model (as the web panel). Crosswind bars are web only (phone width). The card also gained the web panel's **Open in Windy** link (`WindyLink`, same URL as `buildWindyUrl`) and both apps read `fc.apView=days`. The airport cross-section and Skew-T stay web only for now (agreed 12-29: after Days ships, if still wanted).
- Open ICAO (`fc.apt`), panel model (`fc.apModel`) and view mode (`fc.apView`) are all deep-linked, so a shared URL re-opens the panel on the right view. A deep-linked model the selected day has no data for is constrained via `setAvailableModels()` **before** the load, not after.

### Historical (#629)

Replays, for a past instant `T` (30-min grid, UTC), what every watchlist airport's METAR showed, what its TAF said, and what each model predicted — on the same markers and metric catalog as the forecast tab.

- **Backend**: `tasks/historical_map.py` (`get_historical_map_data`, `compute_historical_range`), served by `GET /maps/historical?at=<ISO>&lead=<N>` and `GET /maps/historical/range`. **All selection logic is server-side** so an iOS tab later is rendering only.
- **Selection rules** (constants at the top of the module):
  - METAR: latest report (routine or SPECI) with `observation_time` in `(T - 90 min, T]`. Older → no METAR (never a stale report shown as current).
  - TAF: the `taf_raw` on the latest observation row within 6 h before `T`, **re-read at `T`** with `analysis/taf_reading.read_taf_at` (euro_aip `taf_conditions_at`: prevailing with BECMG/FM, worst TEMPO/PROB, strongest wind incl. TEMPO gusts) — the same reading the route briefing uses. The stored `taf_*` columns (from `find_applicable_taf`, last group wins) are deliberately not used. A TAF whose validity doesn't contain `T` is dropped.
  - Models: valid time = latest sample hour ≤ `T` on the same UTC day and ≤ 3 h old (so nothing 19Z–05Z: the snapshot grid is 06/09/12/15/18Z). Run = latest run **fetched** (`fetched_at`) in `(T - N days - 24 h, T - N days]` — lead `N=0` is "what the models said just before T", `N=1..6` "N days before". Selecting on `fetched_at`, not the latest init, keeps forecasts made after `T` out. A newer slot the run doesn't carry falls back to the previous one (ECMWF past 144 h is 6-hourly).
  - Per-model `reason` when empty: `beyond_horizon` (lead > `MAP_FORECAST_DAYS[model]`), `no_valid_time`, `no_run`.
- **Payload**: airport entries share the forecast map's shape via `map_queries.assemble_map_airports` (runway winds, alternate-required, both consensus blocks), with METAR/TAF under `observed` — same value keys, same enrichment, **never part of the consensus** (consensus is a statement about the models; `null` when an airport has no model data). `sources` gives per-source provenance (run, valid time, lead hours, counts) or the reason.
- **Storage**: observations from MySQL (raw prune off); if `VERIFICATION_RAW_RETENTION_DAYS` is ever set, months past the window are read from the monthly Parquet archive. Snapshots are pruned at 10 days, so fetch days older than `SNAPSHOT_LIVE_DAYS` (9) are read from the daily Parquet archive (`archive.read_archived_rows`, pyarrow with column + row-group filters), falling back to MySQL for a day never archived. Model history therefore starts ~10 days before the archive was switched on; `/historical/range` reports `earliest_observation` and `earliest_model` separately and the date list marks older days "METAR/TAF only".
- **Caching**: a past instant is immutable once `FINAL_AFTER` (2 h) has passed (a late snapshot ingest restamps `fetched_at`, so it can't enter a past cutoff). Final payloads go into a small in-process LRU plus `Cache-Control: immutable`. Deliberately **not** `verification_cache`: every (slot, lead) of every past day is a possible key and that table shouldn't grow with browsing.
- **iOS**: `HistoricalMapView` + `HistoricalMapViewModel` + `HistoricalAirportCard` (`Views/ForecastMap/`), titled **Past** in the apps (#996), reached from the **Forecast | Past** switch at the top of either map, and from `/maps.html?tab=historical&hist.*` links (`PendingNavigation.historicalMap`). It reuses the forecast map's MapKit marker layer: `HistoricalAirport.forecastAirport(for:)` presents one source as a `ForecastAirport` (METAR/TAF as the single "model", read through `.model("metar")`), so colours come from the same catalog code. Consensus sources keep NWP models only, because `aggregatedAltRequired` runs over `models` and an observation must not vote. Date is a UTC compact `DatePicker` (a long history doesn't fit a menu), time a 30-min stepper + menu; final instants (older than 2 h) sit in a small in-memory LRU. A new instant/lead cancels the superseded fetch (historical payloads are heavy server-side, so rapid stepping must not fan out requests). A failed reload blanks the map, closes a card whose airport is gone, and offers Retry in the status line. The card is oriented like the forecast card (metric rows × METAR/TAF/GFS/ICON/ECMWF columns) with per-source provenance and the raw reports; row tap recolours the map.
- **Frontend**: `visualization/historical-tab.ts` (`HistoricalTab`) reuses `WeatherMap`. METAR/TAF are presented to it as the per-airport "model" being shown; airports with nothing for the selected source are left off. Source/metric changes are client rerenders; only date/time/lead fetch. Unavailable sources stay clickable and explain themselves. Clicking a marker opens a side panel comparing all five sources plus the raw METAR/TAF. Deep-linked via `hist.date`, `hist.time`, `hist.lead`, `hist.source`, `hist.metric`, `hist.apt`.

### Now (#656)

Current conditions across Europe — the only tab that is "now", which is why
these layers are a tab and not extra layers on the forecast slider.

- **Airports**: `GET /maps/now` (`historical_map.get_now_map_data`) — the
  historical METAR selection (`select_observed`, ≤ 90 min) at the **current
  instant**, not floored to the 30-min grid (which could hide a report up to
  29 min newer); METAR only (a TAF is a forecast); same airport shape, drawn
  through `WeatherMap` with METAR as the per-airport "model", as the
  historical tab does. Click → panel with the raw METAR and its time, then
  the airport card below.
- **Airport card (no flight)**: `GET /maps/now/airports/{icao}`
  (`tasks/now_airport.build_now_airport_card`) — the briefing's airport card
  row (`AirportObservation`, #880) with no flight, built from the stored
  `verification_observations` rows, so no external fetch (~10 ms). The
  METAR values (category, ceiling, visibility, wind, weather, SPECI) come
  from **the same row the marker is coloured from**, classified with the
  map's own `classify_flight_category`, so the card cannot disagree with the
  dot; the raw text is parsed only for the variable-wind range. Trend: the
  report before it within 3 h (the route fetch's window). Runway picture +
  METAR wind advisory through the briefing's own `apply_runway_winds`. No
  ETA: the at-ETA TAF fields stay empty, the dial carries the METAR wind
  only, and the TAF strip is the next 8 hours from now with no hour marked
  (`taf_reading.read_taf_hours_ahead`). 404 when the airport has no METAR
  the map would show. Owner's call (2026-12-13): the header shows the METAR
  box alone; the TAF appears only in the strip. Clients draw it with the
  briefing card's own code in a `now` / `NOW` role (no role label, ETA,
  near-field rows or map taps): web `nowAirportCardHtml`, iOS
  `AirportCard(block: NowAirportTerminal(a), role: .now)`, Android
  `AirportCard(role = Role.NOW)`. The panel opens at once with the raw
  METAR, swaps in the card when it arrives (held per ICAO with the METAR time
  it was built on and the UTC hour it was built in, refetched when a newer
  METAR lands or the hour changes, since the TAF strip starts at the server's
  "now"; a failed fetch is not cached, only a 404 is), and keeps the
  raw METAR / TAF in a fold under it.
- **Layers, each toggleable** (`#controls-now`, remembered per browser in
  `localStorage` `wb.now.layers`): METAR, radar (`opera_dbzh` tiles), satellite
  IR underlay, lightning (`/api/observed/flashes` for the viewport, clamped to
  80°, `minutes=60`; small age-faded bolts on one canvas, `FlashGlyphLayer`, #665), Cells and Rain areas (the shared overlay,
  `cells-overlay.md`; rain off by default). Cloud tops have no layer: they show
  in a cell's popup when the home node collects CTTH (a Europe-wide CTTH read
  on the droplet is out, #655).
- **Label**: the briefing route map's observed panel (`.map-observed-badge`,
  pinned top-right here since the flight-category legend owns bottom-left).
  Collapsed: one age chip per drawn imagery layer ("Radar 7 min · Cells
  10 min · Sat 27 min · Lightning 7 min"), amber when stale/failed/absent;
  METAR only gets a chip on failure (each marker carries its own time).
  ⓘ opens the full line per layer, each with its own time (radar frame,
  overlay frame, satellite cycle, newest LI frame, METAR read time), plus the
  cells legend. A stale or absent layer draws nothing and says so.
- **Refresh**: every 5 min while the tab and the page are visible
  (`NOW_REFRESH_MS`, a 30 s visibility-aware tick + `visibilitychange`);
  lightning also refetches on pan/zoom. Only the `tab=now` switch is
  deep-linked. Frontend: `visualization/now-tab.ts`.
- **Phones (#1074)**: the map's third mode, Forecast | Past | Now, on iOS
  (`NowMapView` + `NowMapViewModel`, MapKit tiles/cells/lightning drawn by
  `ForecastMapKitView`'s optional observed overlays) and Android
  (`PanEuropeanMapMode.NOW`, `NowMapBody` + `NowMapViewModel`, the shared
  `AirportMarkerMap`). Same six layers and defaults (`DEFAULT_NOW_LAYERS`),
  reusing the route map's observed models (`RouteObservedImageryModel`,
  `RouteCellsModel` with no box, `RouteLightningModel` fed the visible
  area through the web `flashBox` port). Pure rules (`NowMapRules` on both)
  own the `now.layers` codec, share URL and flash box; the tests port
  `now-layers-url.test.ts`. Refresh every 5 min only while the mode is on
  screen and the app is foreground; per-layer age chips; tap an airport
  for a METAR card (category, observed time and age, SPECI, raw). Layer set:
  iOS remembers it (`UserDefaults` `mapNowLayers`, like the web's
  `localStorage`), Android keeps it for the session. `tab=now` links open the
  mode on both, honouring `now.view`, `now.layers` and `now.apt`; a linked set
  wins but is not saved. Share produces the web URL. Online only.

### Synoptic
- Hewson frontal-analysis overlay (`synoptic-map.ts` + hewson adapters/colormaps). Inner controls are deep-linked as `syn.*` (see URL State); the basemap is not. See [frontal-detection.md](./frontal-detection.md).
- **Time**: Init stays its own dropdown (it picks the run, not the time), opening on "Latest" (the model's newest run; unpinned); the shared time control lists the run's valid times, each labelled with its lead (`12Z · +36h`). `syn.hour` stays the lead. **A change of run (init or model) keeps the valid time** (nearest step, clamped), not the lead, so runs compare at the same moment.
- **2D | 3D switch** (#1072): 3D swaps the Leaflet map for the three.js scene of [atmos3d.md](./atmos3d.md) § Web 3D view, loaded as a separate chunk (`dist/atmos3d.js`) on the first switch. It follows the same model / init / hour pickers; the 2D-only controls (`.syn-2d-only`: level, field, scale, opacity, front gate, basemap) hide while 3D is on.

### Climatology
- `climatology-tab.ts`, with its own `Map` / `Top airports` sub-tabs (`#clim-subtabs`); sub-tab, month, dataset and sub-selection are deep-linked as `clim.*`. Opening the tab fires the `CLIMATOLOGY_OPENED` analytics event.

### Accuracy Stats (`stats`)
- Embedded iframe to `/verification.html?embed`; loaded lazily on first switch. No inner filters are deep-linked from this page (the iframe carries its own state).

## URL State & Share Links

Every tab deep-links via the query string, so **Share view** (`web/ts/utils/share-link.ts`, which shares `location.href`) reopens the same view: tab, controls, open panel and map position (PR #117, generalised in #796).

- **Encoder/decoder**: `web/ts/utils/url-state.ts` (`createUrlState`): a schema of `{key: {default, values?, codec?, alwaysWrite?}}` read from / written to `URLSearchParams` via `history.replaceState`. Defaults are elided, so an untouched view is a bare `/maps.html` (and a bare `?tab=X`). `alwaysWrite` opts a key out, for when its absence doesn't mean the default: only `fc.hour`, where absent = the hour nearest now, so an elided 12Z would open on another hour. Unknown or non-whitelisted values fall back to the default.
- **Per-tab contract** (`UrlStateful` in `url-state.ts`): each tab owns a prefixed slice (`fc.`, `hist.`, `now.`, `syn.`, `clim.`) declared in a leaflet-free `web/ts/visualization/<tab>-url.ts` (so the page can compose it before the lazily created tab exists, and vitest can import it). The tab class takes its URL-hydrated slice at construction, implements `urlValues()` (typed `UrlValues<S>`, so a schema key can't be forgotten on the write side) and calls the page's `onStateChange` on every URL-relevant change. `maps-main.ts` composes `tab` + the five schemas with `composeUrlSchemas` (throws on a key claimed twice) and `syncUrl()` spreads each tab's `urlValues()`, falling back to the URL-hydrated slice for tabs not created yet, so switching tabs never drops another tab's keys. Historical, Now and Climatology are classes; Forecast and Synoptic keep their state as `maps-main.ts` module vars, with `forecastUrlValues()` / `synopticUrlValues()` standing in.
- **Rule: any control that changes what a tab renders goes through its tab's schema**, or shared links silently drop it.
- **Keys**: `fc.day/hour/date/model/metric/apt/apModel/apView/view`; `hist.date/time/lead/source/metric/apt/view` (empty date/time = latest slot); `now.layers/view/apt`; `syn.model/init/level/metric/hour/opacity/fronts/view/mode/l3d/wind3d/cloud3d/vex` (`syn.opacity` is a percent; `syn.mode` is `2d`/`3d`, because `syn.view` was already the 2D map position; `syn.l3d` holds 3D layer overrides of the defaults); `clim.sub/month/dataset/cat/view`. Stats (iframe) carries none.
- **Viewport** (`web/ts/utils/map-view.ts`): one `*.view` key per tab (each tab has its own Leaflet map), `lat,lon,zoom` at 2 dp / integer zoom, kept as the canonical string with `''` = the map's initial view (Central Europe, `DEFAULT_MAP_VIEW`). `bindMapView` applies the linked view at map creation and reports `moveend` debounced (300 ms), **only when the formatted view changed**: `invalidateSize()` also emits `moveend`, and a write then would put untouched state (the forecast tab's smart-default `fc.hour`) into a bare URL. `current()` is read live, so Share never waits on the debounce. None of these maps auto-fits to data; one that starts to must apply the linked view after its fit.
- **Absolute date `fc.date` (#840)**: `fc.day` is relative to the opener's UTC today, so on its own a link drifts a day per day unopened. `fc.date=YYYY-MM-DD` (UTC) names the slot's calendar date and **wins over `fc.day`** when present; `fc.day` is still written for old clients and old links. Resolution (`resolveLinkedDate` in `forecast-url.ts`, mirrored by `ForecastMapViewModel.resolveLinkedDate` on iOS and `model/ForecastLinkedDate` on Android, #860) runs once, against the `available` days of `/maps/forecast/days`: in range → that day; past → first offered day (today); beyond the horizon → last offered day; inside the horizon but not fetched → nearest offered (ties earlier). Any fallback is said next to the date readout (`#forecast-date-notice`; iOS `linkedDateNotice` under the pickers; Android `linkedDateNotice` under the day strip) until the pilot picks a day, then the URL is rewritten to the day shown. When `/maps/forecast/days` failed and the grid is the offline D+0…D+3 guess, only the *past* notice is shown: "beyond" or "not forecast yet" would be claims the guess can't support. The notice's shown-date label uses the same clock reading as the resolution. Android: a link that arrives before `/maps/forecast/days` returns is held and applied when it lands (no provisional fetch); `UniversalLinkRouter` drops a malformed `fc.date` so `fc.day` applies; only `available` days are kept in the day strip, and the hour chips follow the selected day's `hours` with the hour snapped to the nearest (as iOS) (`ForecastDayEntry.hours` are plain ints on the wire: until #860 Android decoded them as objects, the decode always failed, and Android always showed the D+0…D+3 guess). A malformed date reads as absent (`fc.day` applies). **Write side**: `fc.date` is written whenever `fc.day` is (day ≠ 0) and, for today, once pinned: the link carried a date, or **Share view** was pressed. A bare URL stays bare and keeps meaning "today, whenever opened". Every link builder emits it: the route-map overlay's full-map link (`forecastMapUrl`, from the grid's `date`) and the agent's `area_outlook.map_url`.
- **Now layers**: `now.layers` = enabled layers in fixed order (`none` = all off). URL beats the viewer's `localStorage` (`wb.now.layers`) on load and is not saved until they toggle something; no key = their saved set, else defaults. The key is elided only when the set equals `DEFAULT_NOW_LAYERS`, so a sender on the defaults sends no key and a viewer with a custom saved set then sees their own (accepted to keep bare URLs bare). The same elision applies when the page rewrites its URL: a link that spelled out the default set wins on first load, but once the Now tab writes the URL the key is dropped, so a later reload of that URL falls back to the viewer's saved set.
- **Data-driven fallbacks**: `syn.init` is written only when pinned (picked, or from a link); empty = newest, and a linked run no longer in the manifest falls back to the newest keeping the other params (same for model, level, hour clamp). `syn.hour` is likewise written only once chosen (stepped, or a link): with none, the tab opens on the run's step nearest the browser's clock when the run covers it (in 3D clamped to the first step), otherwise on the run's start as before; +0 h is the default, so a chosen +0 h reads back as "now". After the manifest lands the URL is rewritten if a fallback changed anything, as `refreshDayAvailability` does for the forecast. `clim.month` empty = current month; a month out of the picker falls back to it; `clim.cat` empty = the dataset's first eligible option.
- **Synoptic basemap is not linked**; chart sources depend on the viewer's access, and a chart's `CRS.Simple` zoom isn't geographic, so `syn.view` tracks the OSM basemap only and keeps the last OSM view while a chart is shown.
- **Do not rename existing keys**: the iOS app opens shared `/maps.html` links natively and reads `fc.day/hour/model/metric/apt/date/apView` and `hist.date/time/lead/source/metric/apt` by name (`AppState.mapDeepLink` / `historicalMapDeepLink`). It also reads `fc.view` / `hist.view` (`MapViewport`, validated like `parseMapView`) into the map's opening region, with Leaflet zoom 5 calibrated to the app's `europeRegion` and each step halving the span (`ForecastMapViewModel.region(for:)`). The app has no Now/Synoptic/Climatology map: those links land on the forecast map at that tab's own `now.view`/`syn.view`/`clim.view` (falling back to `fc.view`); their other `now.*`/`syn.*`/`clim.*` keys are ignored. As on the web, only a linked `fc.hour` turns off the smart cold-open hour; a view- or metric-only link keeps it. It ignores unknown keys, so new ones are safe; the `view` format (`lat,lon,zoom`) is shared, so changing it breaks app links too.
- **Tests**: `web/tests/maps-share-link.spec.ts` (one round trip per tab in a fresh context, bare URLs, stale values, tab switching), `web/tests/unit/map-view.test.ts`, `now-layers-url.test.ts`, `maps-url-schema.test.ts` (no duplicate keys, prefixes, iOS keys kept).

## Consensus Algorithm

Consensus is computed **only on the server** (`analysis/airport_consensus.py::consensus()`, re-exported into `map_queries.py` as `_consensus`/`_shared_consensus`). Both modes are baked into every airport in the API response — `consensus` (worst) **and** `consensus_majority` (majority) — so the clients carry zero consensus math and cannot drift (#419). The web reads whichever block matches the selected mode (`weather-map-format.getConsensus`); the retired `computeConsensus` client recompute is gone. iOS reads the same baked blocks.

The server output covers every field the markers/card read: `flight_category`, `convective_risk` (ordinal over all models), the numeric fields (`wind_speed_kt`, `ceiling_ft`, `cape_jkg`, `visibility_m`, `crosswind_kt`, `headwind_kt`, `cloud_cover_pct`), `wind_dir_deg` (circular mean), and per-field `agreement`. `tests/test_consensus_parity.py` (+ `tests/fixtures/consensus_vectors.json`) pins the server to the reference values the client used to compute, field by field.

Rules:
- **Worst mode**: Pick most restrictive flight category across models (VFR=0 < MVFR < IFR < LIFR=3)
- **Majority mode**: Most common category; ties broken by worst severity
- **Agreement scoring**: Uses `compare_models()` divergence on wind/ceiling/CAPE/visibility/cloud → good/moderate/poor
- **Numeric consensus**: Wind direction uses circular mean; every other numeric field takes the least-favourable value in worst mode (`min` for the fields in `_WORST_IS_MIN`, `max` otherwise) and the median of the winning-category pool in majority mode (`_reduce_numeric`)
- **Crosswind consensus**: max (largest crosswind) across models — the conservative pick
- **Headwind consensus**: `_WORST_IS_MIN` includes `headwind_kt`, so worst mode takes `min` — a positive headwind helps, so the weakest headwind / strongest tailwind is the least-favourable pick (worst ≠ max here). Don't "fix" this to `max`

## Cache Layer

Both map endpoints use a `verification_cache` table (see [metar-taf-accuracy.md](./metar-taf-accuracy.md)) to serve pre-computed JSON responses. Cache is rebuilt after each standalone verification cycle via `cache_builder.rebuild_all()`.

**Forecast map**: One cache entry per `forecast_map:{version}:{day}:{hour}` (no mode dimension — the cached payload holds per-model data + both baked consensus blocks). The key is **version-segmented** (`FORECAST_MAP_CACHE_VERSION` / `forecast_map_cache_key`, currently `v5`): bump it whenever the baked payload shape changes so entries written by the old code never match (`is_stale()` only checks `fetched_at` + the UTC-date rule, not the shape) and the endpoint falls through to the live path instead of serving a stale shape. Staleness checked against `MAX(AirportForecastSnapshotRow.fetched_at)`.

**Fallback**: If cache is stale or missing, the endpoint falls back to a live `get_forecast_map_data()` query transparently.

## Key Queries

### Forecast Map (`get_forecast_map_data`)
1. Find latest `model_init_time` per model that has data for the target forecast_hour
2. Fetch all `AirportForecastSnapshotRow` for those (model, init_time, hour) combos
3. Derive `flight_category` from ceiling + visibility via `classify_flight_category()`
4. Enrich each snapshot with runway crosswind/headwind: load runway headings from airports DB, compute `compute_runway_winds()` per model, select best runway via `best_runway_of` (lowest crosswind within a tolerance, then most headwind; meteorology-decisions §57), attach `crosswind_kt`, `headwind_kt`, `best_runway_id`, and gust equivalents
5. Group by airport → per-model data + computed consensus

## Color Scales

The colour ramps, thresholds, metric labels and legends are **served data**, not hardcoded in the client: `web/ts/data/map-metrics-catalog.json` is the single source of truth, imported directly by `weather-map-format.ts` (the web bundle keeps one copy) and served ETag-cacheable to iOS via `/api/help` (`maps` section, `api/help.py`). A threshold or colour change is a one-line JSON edit both clients pick up — the same weather can't show in two colours on two devices (#419, B2). The table below is the current content of that catalog.

| Metric | Scale |
|--------|-------|
| Flight Category | VFR=green, MVFR=blue, IFR=red, LIFR=purple |
| Alternate Required | No=green, Yes=red (FAA/EASA alternate-required flag; ordinal no<yes for consensus) |
| Wind Speed | Green (<10kt) → dark red (35+kt) |
| Crosswind | Green (<5kt) → dark red (25+kt), best-runway selection |
| Headwind | Green (<10kt) → dark red (30+kt), negative = tailwind, best-runway selection |
| Ceiling | Green (>3000ft) → purple (<500ft) |
| Visibility | Flight-category bands (VFR/MVFR/IFR/LIFR); region-aware breakpoints (SM in US, km in EU) |
| CAPE | Green (<100 J/kg) → dark red (2000+) |
| Convective Risk | 5-level: none → extreme (green → dark red) |
| Cloud Cover | Grayscale 0-100% |
| Accuracy % | Green (>=80%) → red (<40%) |
| MAE | Per-metric thresholds (ceiling 1500ft, wind 10kt, temp 5C) |

## Gotchas

- **The grid is not rectangular, and the UI is drawn from the data**: the horizon runs D+0..D+6 and is set by ECMWF (168h, the map's wall: ECMWF delivers to 192h since 2026-12-07, but D+7 is left off the map, meteorology decision 95), not by the model that reaches furthest — a day only GFS can reach has nothing to cross-check it. ICON-EU's cloud-diag GRIB stops at 120h, which falls exactly on the D+4/D+5 boundary, so **D+5 and D+6 carry two models**; and ECMWF delivers only 6-hourly steps past 144h, where 09Z/15Z never land, so **D+6 carries three sample hours, not five**. `tasks/forecast_grid.py` is the single source of truth (`MAX_FORECAST_DAY`, `MAP_FORECAST_DAYS`, `sample_hours_for_day`) — the cycle, cache builder and API all read it. `fetchAvailableDays()` reports what each day actually holds, and the day/hour pickers are **rendered from that response**, not from markup; a model that can't reach the selected day is disabled with an explanation, so its absence never reads as agreement. Don't restate the horizon rules in the client. (#415)
- **Consensus is baked, switching is a pure client rerender**: both `consensus` (worst) and `consensus_majority` are baked into the one payload; switching worst/majority/individual-model just re-reads the payload and recolours — only day/hour hits the API. Don't reintroduce a client-side recompute, a per-mode server query, or a per-mode cache key
- **Per-metric worst rules** (all server-side in `airport_consensus.py`; the client only picks a baked block): `convective_risk` worst = ordinal max across models; `cloud_cover_pct` worst = max; `crosswind_kt` worst = max; `headwind_kt` worst = **min** (weakest headwind is least favourable — see Consensus Algorithm). The client's old `computeConsensus` / `NUMERIC_CONSENSUS` tables no longer exist; `weather-map-consensus.ts` keeps only shared helpers (`isConsensusMode`, `CAT_ORDER`, `RISK_ORDER`, `median`, `circularMean`)
- **Runway wind data**: Crosswind/headwind require runway headings from the airports database; airports without runway data show no crosswind/headwind values. Best runway is selected by minimizing crosswind then maximizing headwind
- **Marker sizing**: Radius scales with zoom level (5px at z<=4 up to 11px at z>7) for readability at all zoom levels
- **All map endpoints require authentication**: forecast data is available to any authenticated user

## References

- Data source pipeline: [metar-taf-accuracy.md](./metar-taf-accuracy.md)
- Flight category logic: `src/weatherbrief/analysis/airport_conditions.py`
- Model comparison: `src/weatherbrief/analysis/comparison.py`
- Consensus (server, single source): `src/weatherbrief/analysis/airport_consensus.py` (`consensus`, `enrich_wind`; re-exported into `map_queries.py` as `_consensus`/`_enrich_wind`). Both modes baked in `get_forecast_map_data`. Client reads the baked blocks via `weather-map-format.getConsensus` — the old `computeConsensus` recompute was retired in #419.
- Consensus parity guardrail: `tests/test_consensus_parity.py` + `tests/fixtures/consensus_vectors.json`.
- **Exception — the briefing's departure/arrival card** still recomputes client-side (the `/advisories` payload carries per-model rows only): web `helpers/airport-summary.ts::computeSummaryCondition`, iOS `Utilities/AirportConditionSummary.swift`, Android `model/rules/AirportConditionRules.kt` (#1068). All three follow the response's `aggregation` and are pinned to the same `consensus_vectors.json` (`web/tests/unit/consensus-parity.test.ts`, `AirportConditionSummaryTests`, `AirportConditionRulesTest`). Moving this server-side would let them go.
- Map-metrics catalog (colours/thresholds/labels/legends): `web/ts/data/map-metrics-catalog.json`, served via `src/weatherbrief/api/help.py` (`maps` section).
- Frequent airports (#419): `src/weatherbrief/api/flights.py` (`compute_frequent_airports`, `GET /flights/frequent-airports`). Only the iOS forecast map consumes it (`ForecastMapViewModel`) — the web page has no caller.
- Historical tab (#629): `src/weatherbrief/tasks/historical_map.py`, `src/weatherbrief/analysis/taf_reading.py`, `archive.read_archived_rows`, `web/ts/visualization/historical-tab.ts`; tests `tests/test_historical_map.py`. iOS: `Models/API/HistoricalMapResponse.swift`, `ViewModels/HistoricalMapViewModel.swift`, `Views/ForecastMap/HistoricalMapView.swift` + `HistoricalAirportCard.swift` (shared chrome in `MapChrome.swift`); tests `flyfun-weatherTests/HistoricalMapTests.swift`.
- API: `src/weatherbrief/api/maps.py`, `src/weatherbrief/api/airport_profile.py` (airport-profile SSE)
- Queries: `src/weatherbrief/tasks/map_queries.py`; cache key: `src/weatherbrief/tasks/cache_builder.py` (`forecast_map_cache_key`, `FORECAST_MAP_CACHE_VERSION`)
- Frontend: `web/ts/maps-main.ts`, `web/ts/visualization/weather-map.ts`, `web/ts/visualization/weather-map-format.ts` (catalog interpreter + `getConsensus`), `web/ts/visualization/weather-map-consensus.ts` (shared helpers/orderings), `web/ts/visualization/airport-profile-panel.ts` + `web/ts/visualization/airport-summary-card.ts`, `web/ts/visualization/synoptic-map.ts`, `web/ts/visualization/climatology-tab.ts`
- Panel renderers: `web/ts/visualization/cross-section/renderer.ts`, `web/ts/visualization/skewt/renderer.ts` (shared with `/briefing.html`; the panel keeps its own layer-toggle state under `wb_apProfileLayers` so it doesn't bleed into the briefing view)
- Synoptic / frontal overlay: [frontal-detection.md](./frontal-detection.md)
