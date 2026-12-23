# Observed radar heights: single-site volumes on the cross-section

> Issue #1093. On flight day the cross-section can show where the radars see
> rain along the route *in height*: echo, echo top and core top per mile of
> route, from the open single-site radar volumes. Observations only: display,
> no advisory, no grade, no alert (meteorology-decisions §100). Research and
> sizing: <https://claude.ai/artifact/KMheXi2jZnjGnS6sidrHJ1>.

## Data

EUMETNET Open Radar Data (ORD) publishes single-site volumes in the same
24-hour bucket as the OPERA composites (`current-conditions.md` § Collection):

```
https://s3.r1.cloud.eumetsat.int/openradar-24h/
  YYYY/MM/DD/<CC>/<node>/SCAN|PVOL/<node>@<YYYYMMDDTHHMM>@<elevs>@<quantities>.h5
```

- `<CC>` is `node[:2].upper()`. `SCAN` holds one tilt per file (DE, FR, CH,
  SE ...), `PVOL` a whole volume (NL, DK, BE, ES ...).
- The ECMWF backup of the bucket is used when the primary errors or lists no
  sweep younger than 20 minutes for a radar (`ord_stores.py`, shared with OPERA).
- The elevation list and quantity list in the key vary by country and by
  cycle: FR spreads its tilts over a 15-minute cycle, NL bundles nine moments
  per file, BE writes two DBZH volumes per time (two scan strategies). So the
  key cannot be computed: the collector **lists** each radar's prefix.
- 151 radars in 21 countries, CC BY 4.0 (France: Licence Ouverte). Missing:
  UK, IT, AT, PT, SI, LV, the Balkans south of HR, GR. CH publishes only its 5
  lowest tilts (to 2.5°), ES 2 to 3 low tilts: those radars rarely see an echo
  top and the profile says "not seen" above their highest beam.
- Radar positions come from the MeteoGate API
  (`/collections/observations/locations`), cached daily in
  `$DATA_DIR/observed/volumes/sites.json`, with a seed list in code
  (`observed/radar_sites_seed.py`) when the API is down.

## Shape

```
live tick (5-10 min)          observed collect loop (60 s)          route refresh (live layer)
  routes of live flights  →     VolumeCollector.run(demand)     →     build_route_profile(route)
  radars within 150 km          LIST each demanded radar             read sweeps <= 20 min old
  → demand.json (TTL 25 min)    (<= every 2 min, start-after)        → ObservedRadarProfile
                                GET keys with DBZH, elev <= 45°      on ObservedConditions.radar_profile
                                → volumes/<node>/*.h5 (30 min)
```

- **Demand-driven.** Nothing is fetched for radars no live flight needs. The
  live tick writes the radars within 150 km of every live route
  (`note_demand`), merged, each entry expiring after 25 minutes. The first tick
  of a flight has no volumes yet; the next refresh (5 to 10 min later) does.
- **Collector** (`observed/volumes.py`): one `ListObjectsV2` per demanded radar
  at most every 2 minutes, `start-after` the retention cutoff so a list is a
  few keys; downloads only keys whose quantities include DBZH and whose
  elevations include one ≤ 45° (birdbath 90° scans are skipped). Keys are
  walked newest first and fetched only when they add a tilt no newer key
  covers, so a newly demanded PVOL radar costs one volume, not every cycle in
  the 20-minute window. A radar with no SCAN/PVOL folder is not probed again
  for 15 minutes. Keeps 30 minutes on disk. Measured sizes: EDFE-EKRK 11 radars 10.8 MB / 5 min,
  LSGG-LOWI 10 radars 5.7 MB, LFPN-LFMD 9 radars 3.6 MB.
- **Reader** (`read_sweeps`): plain h5py over ODIM_H5 polar (`datasetN/where`
  elangle, rstart, rscale, nbins, nrays; `dataM/what` gain, offset, nodata,
  undetect; optional `how/startazA`). No xradar / wradlib dependency.
- **Profile** (`observed/radar_profile.py`): route columns every 1 NM
  (`interpolate_route`), rows every 500 ft to 40,000 ft. Per radar, for each
  tilt (newest sweep per elevation, ≤ 20 min old), the 4/3-earth beam gives
  the height of the beam centre at the column's ground range; the cell takes
  the sampled dBZ over the beam's depth (1° beamwidth). Three states per cell:
  a dBZ, `RADAR_CLEAR` (-127, the beam passed and saw nothing) and
  `RADAR_NOT_SEEN` (-128, no beam). The **nearest radar that sees a cell
  wins**; within one radar the tilts merge by max. Columns are run-length
  encoded bottom-up as `[code, count]` (~17 KB for a 240 NM route).
- **Tops** per column: echo top (highest ≥ 18 dBZ) and core top (≥ 45 dBZ),
  each with a `_capped` flag when the cell above it was not seen, so the client
  draws "or higher". Column age = the oldest sweep that won a cell.

The profile is built only in the real-time refresh (`run_realtime_refresh`
→ `build_observed_conditions(radar_profile=volumes_enabled())`), so it rides on
the live layer and never on the D-1 pack. The raw volumes go after 30 minutes,
so the debrief replay can only show heights that the per-tick snapshot kept
(#1135): `live_snapshots.jsonl.gz` stores each tick's profile on a line of its
own (~3.6 KB gzipped a tick at 207 NM), up to 1 MB of file; past that ticks are
recorded without it and `radar_profile_reason` says so. So the snapshots do
grow with the profile, bounded; details in `debrief-recap.md` § Snapshots.

## Display

Layer `observed-radar` ("Radar heights", group `conditions`, **default off**,
metric `observed_radar`) on web, iOS and Android, from one decoded
`VizRadarProfile`:

- Cells ≥ 10 dBZ in the radar colour ramp; "not seen" as a light hatched wash
  so a gap never reads as clear air; nothing drawn for clear.
- Dashed echo-top line, solid core-top line, one caret per capped run (at its
  highest top) for "or higher".
- Faded when the column is more than 15 minutes old; badge
  "Radar volumes HH:MMZ · N min old".
- The scrub readout / inspector rows (`radar_profile_rows`) give the band at
  the cursor and "echo top 8,000 ft · core top ... · scan N min old".
- When there is no profile the server says why (`radar_profile_reason`: no
  open radar within 150 km, or no recent volumes). On the web it is shown only
  in the debrief replay ("Radar heights at 08:35Z: …" / "not recorded");
  live, the layer just shows as unavailable.
- Replay (#1135, web only): the replayed tick's profile, badge naming the
  tick, ages as stored (`debrief-recap.md` § Web).

## Configuration

| Variable | Meaning |
|---|---|
| `WB_RADAR_VOLUMES` | Turns on demand, collection and the profile. Off by default; also needs `WB_OBSERVED_ENABLED`. |
| `WB_RADAR_VOLUMES_SKIP` | Comma-separated radar nodes never fetched (e.g. `nldhl,nlhrw`: NL files bundle all moments, ~0.6 GB/h each). |
| `WB_OPERA_BASE_URL` | Shared with OPERA: pins one bucket base and turns the backup fallback off. |

## Testing

`tests/observed/test_radar_volumes.py` writes synthetic ODIM files
(`tests/observed/odim_polar.py`) and checks site selection, beam heights,
reader, the three states, tops and caps, nearest-radar-wins, stale sweeps,
the payload gate, demand TTL and a fake-bucket collector. The cloud containers
cannot reach the bucket, so the first real-file read is a Mac check (PR
checklist).

## Out of scope

- Italy (DPC CAPPI 1..10 would fill it), UK, the other missing countries.
- MQTT notifications instead of listing (fewer requests; worth it only if
  many flights are live at once).
- Velocity, dual-pol hydrometeor class, VIL / hail. DBZH only.
- Any grading or alert from these heights (§100).
