# Debrief recap and single-tick replay (server #711, web #769)

Slices A1 (server) and A2 (web) of the flight debrief (umbrella #710; plan and
later slices in `future/flight-debrief-observed.md`). iOS display is decided
after the web one works.
Answers two questions after (or during) a flight, from the live layer alone:

1. **What did the Observed section show at HH:MM?** (single-tick replay)
2. **What was observed along the route at the time the aircraft was there, and
   what did the forecast say?** (the recap)

## Pieces

| File | Role |
|---|---|
| `tasks/live_snapshots.py` | Writes/reads `live_snapshots.jsonl.gz`; `observations_as_of`, `find_tick`, `tick_view`, `tick_index` |
| `tasks/live_recap.py` | `build_recap` (pure), forecast lane (`forecast_lane.json`), `recap_for_flight`, `summarize_recap` / `recap_summary` (agents) |
| `tasks/live_layer.py` | `commit_live_update` appends the snapshot; `patch_highlight` appends the highlight record |
| `tasks/artifacts.py::save_advisory_artifacts` | Writes `forecast_lane.json` beside `route_advisories.json` |
| `analysis/flight_progress.py` | `time_base` (`planned`/`partial`/`observed`), `planned()` |
| `api/packs.py` (live router) | `GET /flights/{id}/live/ticks`, `/live/at?tick=`, `/recap[?pack=]`, `/recap/summary` |
| `tasks/retention.py` | `_live_retention`, `kept_flight_ids` |
| `models/live.py` | `LiveTicksResponse`, `RecapResponse` (typed #769; passthrough blocks `extra="allow"`; a stored list entry the model can't read is dropped with a warning, an unreadable forecast lane drops the row, never a 500) |
| `web/ts/helpers/debrief-replay.ts` | Pure: time-base caption, route point → tick, forecast-lane merging, replay state, recap → `LiveRibbon`, grid rows |
| `web/ts/visualization/observed/recap-view.ts` | DOM: tick stepper, mode bar, recap lanes, distance × time grid |
| `web/ts/store/briefing-store.ts` | `ticks`, `recap`, `recapForecast`, `replay`; `loadTicks`, `loadRecap`, `loadRecapForecast`, `viewTick`, `backToBase` |

Agents: `get_briefing` carries `recap` next to `live` (ChatGPT in-process via
`recap_summary`; MCP via `/recap/summary`). Null before departure and when
nothing was recorded.

## Snapshots (`live_snapshots.jsonl.gz`)

One line per `commit_live_update` (server tick and ↻ press), in the flight dir.
Blocks: `glance` (highlight without its gate), `ribbon` (with `weather`),
`storms`, `changes` (no trails), `last_refresh_delta`, `route_sigmets`,
`observed_conditions` without per-station samples (each source keeps valid
time, window, attribution; `stations: []`) and with `radar_profile_reason`,
plus `tick_at`, pack, `radar_time` (the ribbon's radar frame), the
`FlightProgress` state (`source`, `flown_nm`, departed/arrival) and
`has_radar_profile`. The radar heights (#1093) ride on a line of their own,
see "Radar heights" below.

Choices:
- **One gzip member per append**, decompressed member by member on read. A
  failed write is truncated back; a write cut short by a crash leaves a partial
  member that the next append lands right after, so the reader resyncs on the
  next gzip header (`_GZIP_HEADER`) and loses only that member. Reading
  `gzip.open` in one go would lose everything after it *and* raise.
- **Highlight as a second record.** The Haiku line is generated after the
  commit (`patch_highlight`); a `{"type": "highlight", "tick_at"}` line is
  merged into that tick's glance on read. Until then the tick carries the
  carried-forward line, which is what the page showed.
- **`route_observations` is not stored** (spec). The METAR/TAF rows are rebuilt
  from the history `report` records seen by the tick (`observations_as_of`),
  parsed with euro_aip, TAF read at each airport's ETA. The report records carry
  no geometry, so each snapshot keeps a small `observations.airports` list
  (ICAO, name, distances, nearest waypoint, lat/lon; ~0.6 KB gzipped). Not
  rebuilt: the runway/wind picture and wind advisories (need the airports DB;
  the dials are hidden, #758).
- **Size**: the LELL→LEMI replay (busy SIGMET morning, no radar) is ~4.3 KB a
  tick, 158 KB for 37 ticks; owner measured ~6 KB a tick with radar and cells.
  `SNAPSHOT_MAX_BYTES` = 1.5 MB stops appends (logged `LIVE_SNAPSHOTS_CAPPED`)
  and the recap carries `capped: true` with a message, so the unrecorded tail is
  not read as "not reached"; a test keeps the replay under 6 KB a tick.
- **Radar heights (#1135)**: `{"type": "radar_profile", "tick_at",
  "radar_profile"}`, written in the same gzip member right after its tick
  (so a crash loses both or neither). A line of its own because it is most of
  the bytes (one column per NM: 22 KB of JSON, ~3.6 KB gzipped on a 207 NM
  route, ~8.5 KB at 650 NM). `load_snapshots` skips these lines by their
  prefix without parsing, so `/live/ticks`, the recap and `get_briefing`'s
  recap stay as fast as before and never return a profile; `tick_view`
  parses only the served tick's line (`load_radar_profile`). On a synthetic
  capped 650 NM file (cloud, 2026-12-23): load + index 90 ms, one profile
  37 ms; parsing every profile instead took ~200 ms.
- **Profile limit**: past `SNAPSHOT_PROFILE_MAX_BYTES` (1 MB) ticks are
  written without the profile line and `radar_profile_reason` =
  `RADAR_PROFILE_NOT_KEPT` (logged once, `LIVE_SNAPSHOTS_PROFILE_DROPPED`), so
  the profile can never push the file to the hard cap and cost later ticks.
  The 0.5 MB left is ~80 profile-less ticks. A synthetic 650 NM route filled the 1 MB
  in ~70 ticks (~6 h at 5-min ticks); a 200 NM one stays far below.
- **A snapshot the models no longer accept** (a later schema change) degrades:
  `tick_view` serves it without its changes rather than a 500. `v` is written
  but not yet read.
- **Not backfilled.** Flights flown before #711 read `not_recorded`.
  `scripts/replay_live_history.py` stays a dev tool.

## Replay (`/live/at`)

`find_tick` serves the tick at `tick`, else the last one before it (a client
maps a route point to a time). Response is `LiveTickResponse` (the `/live`
shape + `tick_at`, `radar_time`, `progress`); change trails are computed as of
the tick (`trails_for_pack(now=tick_at)`), and the TAF rows read at the ETAs
of a `FlightProgress` built with the progress events recorded by `tick_at`
(#812), so `/live/at` TAF-at-ETA matches what the tick showed. Round trip pinned in
`tests/test_live_recap.py` against `live_scenario_replay.live_response` for
every block except `route_observations`, which matches on raw text, time,
category and TAF per airport.

## Recap (`/recap`)

Computed per request from the snapshots, the history and one pack's lane:
nothing stored, no table, no migration, so a corrected take-off (#760) applies
on the next read.

- **Diagonal.** Base grid = the newest snapshot's ribbon segments. For each,
  the aircraft time at the midpoint is `progress.eta(mid)`; the snapshot with
  the nearest **radar frame time** wins (tick time only for a snapshot without
  radar). The radar lags the tick by 6-15 min, more than a segment.
  Each segment carries the 10 NM disc (`radar_max_dbz`) and, from ticks
  recorded since #1145, the on-track band (`radar_track_dbz` /
  `radar_track_status`, half-width `radar_track_nm`); older ticks leave the
  band None, which the report reads as "not known on track".
- **Outside the recording** (aircraft time > newest frame + 20 min, or < oldest
  − 20 min, `MATCH_SLACK`): `not_reached` / `before_recording`, never the
  nearest tick's echo. Mid-flight this is the not-yet-flown part.
- **Coverage words pass through**: `radar_status` `no_coverage` / `no_sample`
  and `lightning: null` are kept as is; the agent summary counts them as
  "radar unavailable", never clear.
- **Time base** only through `FlightProgress` (`eta`, `flown_at`,
  `departed_at`, `time_base`). The recap's progress is built from the newest
  readable pack's route and departure. Cancelled (debrief `cancelled`):
  `progress.planned()`, labelled `planned`.
- **Status**: `ok`, `no_live_window` (no snapshots, no history: never live, or
  purged by retention; the message does not guess which), `not_recorded`
  (history but no snapshots: flown before #711), `untimed`.
- **Alert markers**: every history `event` record (`raised` / `cleared`, tier,
  direction, message), placed with `progress.flown_at(tick_at)`. No push record.
- **Forecast lane**: `forecast_lane.json` per pack = each advisory's aggregate
  and per-model `highlights.ribbon` bands `[from, to, severity]` (a few KB; all
  advisories and models until #769 decides what to show). Packs written before
  #711 fall back to `route_advisories.json`. Default pack: newest fetched before
  `progress.departed_at`; `?pack=<ts>` picks another (404 if unknown). The
  block carries that pack's `planned_departure` so the UI can show the gap.

## Web (#769)

Where: the briefing page's Observed group. Flight page debrief section links
to it (`?section=observed-ribbon`); the form stays on the flight page until the
review pass decides.

- **Before the window**: nothing new. **From departure − 3 h**: the tick stepper
  `|◀ ⚠◀ ◀ [time ▾] ▶ ▶⚠ ▶|` (`/live/ticks`, re-read on each new live layer)
  above the live ribbon: first / previous / next / last tick, a select of every
  tick ("⚠ 08:35Z · 2 alerts"), and jumps to the previous / next tick whose
  alert set changed (`alert_changed` in the tick index, not merely
  `alert_count > 0`); ← / → step while focus is on it. It replaced one chip
  per tick, which wrapped to rows on a normal flight.
  **After the window** (`isLiveWindowPast`, with the live layer's `progress`, so a late take-off's window ends later, #877): "Along the route" opens on the
  recap and the last tick's live ribbon is hidden (it would read "now").
- **Replay**: the stepper, a recap stretch (its `tick_at`), an alert marker (its
  tick), a grid row, or a route point (the "seen at" lane, or the point
  selected on the cross-section / map shown as a dashed chip) → `/live/at`.
  The store's `replay` holds the view; every Observed renderer reads
  `observedLive(replay, live)` / `snapshotAtTick` (glance + highlight,
  ribbon, radar & lightning cards, METAR table, SIGMETs, changes panel),
  so the live poll keeps updating `live` / `snapshot` without replacing the
  view. "N min ago" ages are measured from the tick. Back re-renders from the
  latest. The route map's imagery stays live (no past frames on the droplet),
  said on the bar.
- **Cross-section (#1135)**: while a tick is on screen, `renderVisualization`
  reads `observedSnapshot(state)`, so the METAR columns, SIGMETs (`now` = the
  tick) and observed block all come from the tick; the model layers stay on
  the pack being viewed. It re-renders when the tick on screen changes (not
  on `loading`: the previous view stays). `buildObserved` gets the tick time
  and then always returns a `VizObserved` (stored ticks have no station
  samples, which used to return null and drop the profile), with
  `replay: { tickAt, radarProfileReason }`. The station-sampled layers
  (surface radar, lightning, cloud tops) draw nothing and show as
  unavailable rather than the latest data; the sources keep the tick's
  metadata so the map's live imagery is unchanged. Radar heights badge:
  "Radar volumes 08:29Z · 6 min old at the 08:35Z tick" (ages as stored,
  never re-aged). No profile: "Radar heights not recorded at 08:35Z", or the
  tick's own reason ("… : no open radar within 150 km", the size limit).
- **Route point → tick**: aircraft time at the point (interpolated between
  the recap's waypoint ETAs and segment midpoints; during the window the
  ticks' own `flown_nm`), then the last tick at or before it, as `/live/at`.
  So a point can open a different tick than its stretch (nearest radar
  frame): intended, they answer different questions.
- **Recap drawing**: `recapRibbon` feeds `mountRibbon` (new `onSegment`
  handler: a stretch opens its tick instead of framing the map). Bands only
  when every observed stretch had the cells feed, each clipped to its own
  stretch (a band from one tick must not paint another tick's stretch); else
  the radar strip. Stretches not observed draw as "no sample", never "no
  echo". No stations / SIGMET band (not on `/recap`; the replay has them).
  Under it, on the same x scale: seen-at (radar frame time per stretch, or
  "not recorded" / "before recording"), forecast, alerts.
- **Forecast lane (first version)**: one worst-of row from the route-weather
  advisories (`ROUTE_WEATHER_ADVISORIES`: icing, cloud, precipitation,
  turbulence, convective categories), each advisory's per-model bands
  combined with the pack's own `aggregation` (same rule as
  `AdvisoryStatus.worst/majority`), adjacent equal severities merged. Picking
  a pack in the sidebar list switches the page as before **and** re-fetches
  `/recap?pack=` into `recapForecast`, redrawing only the lanes and caption.
- **Empty**: status other than `ok` → "Not recorded for this flight" (or
  "Cannot place the flight") with the server's message; `capped` → a note
  that the tail was not recorded. A failed `/recap` fetch is its own
  client-side status (`load_failed`, "Recap unavailable"), never read as
  "not recorded"; a failed pack pick shows "No forecast row for this pack"
  rather than keeping the previous pack's row, and only the latest pick
  applies. A `forecast_lane.json` the model cannot read drops the forecast
  row server-side (logged with the pack), not the whole recap; band
  profiles are typed loosely on `RecapResponse` for the same reason. While
  replaying, the METAR table has no ↻ (it would refresh data the view
  ignores).
- **Grid (experiment)**: `/live/ticks?segments=1` (after the window only),
  one row per tick of the radar lane, the stretches the recap took outlined,
  the aircraft dot per row, alert ticks marked; rows open their tick. Behind
  "Show over time", on by default ≥ 900 px wide. Keep or drop is the
  owner's call.

Choices deferred to the review pass: grid keep/drop/layout; lane content
(all advisories vs route-weather, per model vs consensus, one row vs one per
advisory); where the debrief form lives. iOS has no recap DTOs yet: when it
does, `tick_at`, `radar_time` and `progress` are optional there.

## Retention

`LIVE_FILES_T1` at T1; `LIVE_FILES_KEPT` (history, snapshots, meta) at 90 days
unless kept (debriefed; #712 adds "has a report" in `kept_flight_ids`), or
earlier when the flight's packs reach a T2 shorter than 90 days (the pack rows
are the only route back to the flight dir). Pinned flights and flights with a
PIREP-linked pack skip it all. `forecast_lane.json` lives in the pack dir and
follows the pack (T1 keeps it; T2 never touches a debriefed flight's packs).

## Testing on a real flight

`scripts/ops/import_flight.py <flight_id|URL>... [--user U] [--dry-run] [--overwrite]`
copies prod flights (rows + whole flight dir, live files included) into the
local dev DB/`DATA_DIR`, owned by the dev user, so `/live/ticks`, `/live/at`
and `/recap` can be exercised on the devserver. Frozen by default (the local
tick skips it); `--no-freeze` lets the tick append while the window is open.

## Gotchas

- `route_advisories.json` already survives T1 (only heavy files are stripped),
  so the lane file's job is speed (read per pack-picker click), not survival.
- A re-planned route between packs: segments come from the newest snapshot's
  grid, values from whichever snapshot's segment covers the midpoint.
- `tick_view` needs the tick's pack dir for the route (TAF at ETA, trails); a
  pack deleted at T2 still replays, without TAF-at-ETA and trail relevance.
