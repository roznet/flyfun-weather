# Current Conditions — Observed Radar, Lightning and Cloud Tops

> Phase 1 of #574. **Displays observations only** — it computes no verdict and
> touches no advisory.

Shows what a pilot can actually *see* along the route right now, next to what
the models forecast: OPERA radar reflectivity and rain rate, EUMETSAT MTG
total lightning, and EUMETSAT MTG satellite cloud tops.

The cross-check still happens — `observed-tops` renders directly over the NWP
cloud bands, so "model says FL120, satellite saw FL280" is visible to the eye.
**Computing** that comparison is phase 2 (see [Out of scope](#out-of-scope)).

> **Note on provenance.** This was written before
> `designs/future/current-conditions.md` and
> `designs/future/current-conditions-review.md` were on any branch — issue #574
> cited them, but neither file (nor the commit `af6dafae` it named) existed here
> at the time. The source material was the issue body, which carries the
> measurements and the non-negotiables, plus
> `designs/future/satellite-cloud-top-validation.md`.
>
> Both docs landed on `main` in `8c06ebb2` while this branch was open, and the
> implementation was checked against them after merging. **Decisions D1–D12 all
> hold as built** — including the ones most easily got wrong: the two sibling
> layers and their groups and defaults (D3), inline placement on `briefing.json`
> (D4), the collector on the droplet mirroring `run_metar_ingest_loop` (D5),
> `h5py` with no GDAL or rasterio (D6), per-source retention in hours (D7), CTTH
> at the full 10-minute cadence (D10), three-state absence per source (D11), and
> attribution read from each frame's own `how/license` (D12). D8, D9 and the
> time-alignment fork are phase 2 and untouched here, as that plan intends.
>
> Two display rules from §3 of the review doc are **not** implemented as written,
> and are recorded here rather than quietly skipped:
>
> - **Paired route-graph axis.** The rule asks for observed precipitation to
>   share the *model* `precipitation` metric's axis and scale via a paired
>   render type, on the grounds that independent scales make agreement and
>   disagreement look alike. This ships two ordinary registry entries instead;
>   the paired render type does not exist yet. The two also carry genuinely
>   different units — the model metric is accumulation (mm), the observed one a
>   rate (mm/h) — so a shared scale needs that reconciled first.
> - **Age-fade past ~15 minutes.** The cross-section layers badge the frame's age
>   but do not fade with it. The map's lightning trail does fade; the radar and
>   tops layers do not.
>
> Neither is a correctness gap — the age is always on screen and coverage is
> never implied — but both are real divergences from a rule that was written
> down, and belong in phase 2's display pass.

## Why this shape

Four decisions carry the design. Each exists because the obvious alternative
is actively wrong, not merely worse.

### 1. Data absence is three-state, per source

**49.4% of the OPERA grid is `nodata`** — sea, mountain shadow, and everything
beyond any member radar's range. ODIM distinguishes that from `undetect`,
which means a radar looked at the pixel and found nothing.

Both decode to "no value". Conflating them turns *we cannot see there* into
*it is clear there*, over half of Europe. So the pixel counts travel with
every value, all the way to the client:

```
total_px == valid_px + nodata_px
valid_px == detected_px + undetect_px
```

`insufficient_coverage` (below `MIN_COVERAGE_FRACTION`, 0.35) is the signal
that a sample must not be asserted at all. The route graph renders it as a
distinct hatched state on the baseline, never as a gap — a gap in a rain-rate
line reads as "no rain".

On the satellite side the same discipline applies with different vocabulary:
`quality_method == 0` means *no cloud*, a positive observation, and maps to
`undetect`. Off-disc and failed retrievals are `nodata`.

Lightning is the exception, and deliberately so: it is a point product and the
imager sees the whole disc, so an absence of flashes is a real observation.
`ObservedFlashAnnulus` therefore has no coverage split at all.

This matters *more* in phase 1 than it will in phase 2, because no comparison
exists yet to carry confidence.

### 2. Parallax before corridor membership

The satellite sits over the equator. Its line of sight to a cloud at 50°N
continues past the cloud and strikes the ground *north* of it, so the pixel
containing a cloud-top claims a ground position tens of kilometres away.

**Measured displacement: 52 km median, against a 37 km (20 NM) corridor.** An
uncorrected sample is not slightly wrong — it describes a different place.

The product ships per-pixel `delta_latitude` / `delta_longitude`; the sampler
applies them *before* deciding which pixels belong to a station, and the read
window is padded so the pixels it is about to look for are inside the block
that was read. A pad smaller than the displacement silently truncates the
high-cloud tail — exactly the signal the "can I get on top?" question depends
on.

**The pad scales with the viewing geometry — latitude *and* longitude.** The
75 km figure (`PARALLAX_PAD_KM`) was measured at 50°N near the 0° meridian, and
displacement grows with the satellite zenith angle, which depends on the
great-circle angle from the sub-satellite point: `cos(psi) = cos(lat)·cos(dlon)`.
Latitude alone under-reads it everywhere off the meridian, which is most of
Europe — Warsaw was padded 82 km where it needs 94, Riga 102 against 120,
Helsinki 121 against 144, while western Europe was unaffected only because the
75 km floor absorbed the error. `parallax_pad_km(lats, lons)` takes the
worst-viewed point in the set, scales by the zenith-tangent ratio, and clamps at
a 70° sub-satellite angle, where the geometry degenerates and the retrieval is
unusable anyway. It is the geometry's *ratio* that is used, never its absolute
value — the naive `h × tan(zenith)` formula underestimates real dlat by
roughly a factor of four, which is why the product ships a correction field at
all.

**The map overlay applies it too.** This is not automatic: the overlay
resamples a frame into a Web Mercator raster, and gathering each output pixel
from its nominal source pixel would draw the cloud where the line of sight
hits the ground rather than where the cloud is. The same briefing would then
show a cell ~60 km from the position its own annuli reported. `render_overlay`
therefore *scatters* detections to their corrected positions for a
parallax-carrying frame (a gather for a ground-projected one, which needs no
correction), resolving overlaps into a max-buffer so the highest top wins.
Each detection paints a block sized from the frame's *own* geometry at that
point (neighbour spacing in output pixels), not the nominal 2 km step: a
geostationary pixel is ~1.5–2× taller than that at European latitudes, and
nominal sizing left a one-pixel stipple grid (#652).
`nodata` and `undetect` keep their nominal positions — neither carries a cloud
to displace.

`tests/observed/test_sampler.py::test_parallax_is_load_bearing_for_cloud_tops`
pins this: the fixture's FL350 cirrus vanishes entirely when the correction is
removed. A companion test checks that low cloud survives both ways, so the
first test cannot pass for the trivial reason that the correction moves
everything out of range.

### Colour carries temperature, not height

Cloud tops are coloured by **cloud-top temperature**, following the
enhanced-IR ramp pilots already read on satellite imagery (warm → cold: blue,
cyan, green, yellow, orange, red).

Temperature rather than height because temperature is what the instrument
*measures* — height is derived from it against a model profile, so colouring by
height would put a modelled quantity in the place of the observation.

One deliberate departure from the convention: its warm end is grayscale, and
gray is indistinguishable from the NWP cloud bands this layer exists to be
compared against. Warm tops use a **desaturated blue** instead. The `light`
theme darkens those warm stops further, since a pale blue vanishes on a white
sky; the cold half is identical on every theme, because those hues carry the
meaning and a pilot switching themes must not have to relearn them.

Stops are picked by nearest value, never interpolated — a blended intermediate
colour would imply a precision the 2 km retrieval does not have.
`tests/unit/observed-theme.test.ts` pins both properties across all four
themes: same hue for the same °C, and nothing gray anywhere.

### 3. Never per-station file access, never a full-grid read

The reader pulls **one** window off disk; everything after that is numpy on
that window, with per-station sub-boxes sliced out of memory. The per-airport
research scripts that reopened the granule per waypoint extrapolate to
~100–160 s for a route; this path measures ~42 ms (radar) and ~90–130 ms
(CTTH) on Apple silicon — roughly 1000×.

For CTTH only the *row* range narrows the read: the granule's chunks are
`[23, 5568]` full-width strips, so trimming columns costs a partial-chunk
decompression and saves nothing. `GridWindow.full_width` records that the
caller knows this.

`test_sampler_reads_no_files` monkeypatches `h5py.File` to fail, so a
reintroduced per-station open is caught structurally rather than by a timing
threshold.

### 4. Never a synthetic common timestamp

Each source carries its own frame's `valid_time` and `age_minutes`, badged on
the layer. There is no payload-level *observation* time anywhere — not on
`ObservedConditions`, not on `/api/observed/status`.

The one payload-level timestamp is `ObservedConditions.computed_at`, and it is
deliberately not an observation time: it records when the payload was
assembled. No surface renders it as an age, and a test asserts that, because a
single rendered timestamp over four sources that are minutes apart is exactly
the conflation this rule exists to prevent.

DBZH is a **rolling 10-minute maximum** plus delivery lag, so an on-screen
echo can be ~15 min old: about 30 NM of own-ship at 120 kt. `window_minutes`
carries that separately from the age, and the map badge says "10 min rolling
max" so a maximum is never read as a snapshot.

### 5. `quality_method` as a histogram, not a count

CTTH commits to **one cloud top per pixel**. For a cirrus-over-stratus stack,
adjacent 2 km pixels flip between "high" and "low" as cirrus opacity wobbles
around the retrieval's threshold; a single-pixel sample gets an arbitrary
slice of that. Only the histogram over an annulus recovers the structure.

So `ObservedTopsAnnulus` carries the full per-method breakdown rather than one
confidence number. `qm=9` is the multi-layer-suspect flag — precisely the case
where committing to one number is least trustworthy — and `qm=0` is a positive
observation of clear sky. Collapsing them loses both.

Empirical method table:
`designs/future/satellite-cloud-top-validation.md#quality_method-codes-fci-l2-ctth`.

### 6. Each source declares its domain, and is gated on it before any read

Every source has a fixed geographic domain (`observed/coverage.py`): OPERA is
its Lambert grid's exact footprint (32–67°N, ~40°W–58°E corners — Europe, not
the Canaries or North Africa), CTTH and LI are the MTG disc cut at 75° of arc
from the 0° sub-satellite point (keeps Iceland and Nordkapp, drops the
Americas). `build_observed_conditions` masks the route's stations against it
**before** opening a frame:

- no station inside → the source is `available=False`, reason
  `route is outside coverage: <domain>`, and nothing is read;
- some inside → only those stations are sampled; the rest are absent from the
  field (both clients already skip stations a field does not carry);
- `ObservedSourceStatus.covered_fraction` carries the share either way.

Without it a US route crashed the radar reader (an empty window) and the CTTH
reader (a `full_width` window mismatch) — and, worse, sampled lightning as
"none within 20 NM" over a continent MTG cannot see, which went into the
summary and the digest. The lightning clause now says when part of the route
is outside coverage.

Domain is a level *above* `nodata`, not a replacement: Moscow is inside the
OPERA domain but has no member radar, and that is still per-pixel `nodata`.
`covering_sources(lat, lon)` / `has_radar(lat, lon)` answer "is there radar
here?" from coordinates alone, for any other caller. A new source (e.g. a US
mosaic) needs only a domain entry in `SOURCE_DOMAINS`; a source with none
covers nothing.

## Architecture

```
collect  ──►  frames (disk)  ──►  readers  ──►  sampler  ──►  payload
   ▲                                                             │
   │                                                             ▼
scheduler loop                                     briefing.json (inline)
                                                   /api/observed (imagery)
```

The seam that matters: **`collect` is the only module that touches the
network.** Everything downstream reads the local frame store, which is what
makes "zero network fetches inside a briefing request" structural rather than
a rule someone has to remember. `test_no_network_during_payload_assembly`
monkeypatches `socket.connect` to assert it.

| Module | Responsibility |
|---|---|
| `observed/grid.py` | `GridSpec` (proj4 + affine), `GridWindow`, `compute_window`, haversine. **No GDAL/rasterio** — pyproj + numpy is sufficient and validated. |
| `observed/frames.py` | `SOURCE_SPECS`, `GridFrame`/`FlashFrame`, `FrameStore` (write, list, latest, purge). |
| `observed/opera.py` | ODIM_H5 reader: geolocation from `/where`, three-state decode, attribution from `/how`. |
| `observed/ctth.py` | MTG FCI L2 CTTH reader: geos grid from scan-angle radians, parallax fields, `quality_method`. |
| `observed/lightning.py` | MTG LI L2 flash reader (tolerant of baseline variable renames; raises rather than reporting a quiet zero). |
| `observed/netcdf_io.py` | `open_netcdf(path)`: the only way to open a netCDF4 file (#786). Holds a process-wide `RLock` over the whole `with` block (open, reads, close), because the netCDF4 wheel's vendored libhdf5 is not thread-safe and overlapping threadpool reads segfaulted uvicorn in prod. netCDF4 only: h5py (`opera.py`) has its own HDF5 copy and global lock, and `opera.iter_row_blocks` streams a whole composite, so locking across its yields would stall every read behind a tile render. Never enter from `async def`. `tests/observed/test_netcdf_lock.py` fails if a raw `netCDF4.Dataset(` appears elsewhere in `src/`. |
| `observed/collect.py` | OPERA S3 + eumdac fetchers, retention purge, `due_sources`. |
| `observed/sampler.py` | `sample(frame, window, stations, radii)` — one primitive, two call sites. `sample_track_band` (#1145): radar pixels within `TRACK_BAND_NM` (3 NM) of the route line over each point's piece of route, stored on reflectivity only as `ObservedStationSamples.track_band`; the live ribbon reads it as `radar_track_*`. |
| `observed/coverage.py` | Per-source geographic domain: `covers`, `covering_sources`, `has_radar`, `SOURCE_DOMAINS`. |
| `observed/payload.py` | Builds `ObservedConditions` for a route; gates each source on its domain first. |
| `observed/summary.py` | Deterministic "Observed now" text. No LLM. |
| `observed/imagery.py` | Frame → Web Mercator PNG (corridor overlay); the shared paint (`sample_smooth`, `paint_smooth`, `encode_png`) the tiles use too. |
| `observed/tiles.py` | Radar tiles (#652): per-frame Web Mercator value canvas (`{stamp}.canvas.npz`, built by the collector, purged with the frame), XYZ tiles sliced from it. |
| `observed/satellite_ir.py` | Satellite IR underlay (#652): EUMETView WMS proxy, advertised cycles, tile cache. Display only. |
| `api/observed.py` | `/status`, `/overlay/{source}.png`, `/flashes` (box up to 80°, optional `minutes` trail — the maps page's "Now" tab, #656; a box wider than 25° with no `minutes` gets a 60-min trail, not all 3 h retained), `/frames/{source}`, `/tiles/{source}/{stamp}/{z}/{x}/{y}.png`; `/cells/frames`, `/cells/{stamp}.json` (cell overlay, see `cells-overlay.md`). All authenticate with `current_user_id_short`, never the `get_db`-backed `current_user_id`: a tile waiting on EUMETView must not hold a pooled connection (#719, rule in `multi-user-deployment.md`). |

### Frame store

`$DATA_DIR/observed/<source>/<YYYYMMDDTHHMM>.{h5,nc}` plus a `.json` sidecar
carrying valid time, receipt time, grid descriptor and attribution — so
"which frame is newest and who made it" is a directory listing, not an HDF5
open.

Payload is written **before** the sidecar, and `has()` keys off the sidecar:
a crash mid-write leaves a frame invisible and re-fetched, rather than
advertised-but-truncated.

Retention is per source because the products differ by two orders of
magnitude in size:

| Source | Cadence | Retention | Frames | ~size/frame | ~total |
|---|---|---|---:|---:|---:|
| `opera_dbzh` | 5 min | 3 h | 36 | 2.5 MB | 90 MB |
| `opera_rate` | 15 min | 3 h | 12 | 1.5 MB | 18 MB |
| `eumetsat_li` | 10 min | 3 h | 18 | 0.4 MB | 7 MB |
| `eumetsat_ctth` | 10 min | **1 h** | 6 | 54 MB | 324 MB |
| | | | | | **≈440 MB** |

Sizes are measured, not estimated: a DBZH `.h5` sampled 2.0–2.7 MB and the CTTH
`.nc` 53.7 MB (the 71.5 MB download is a zip whose quicklook JPEGs are
discarded). Two of them vary with the weather rather than being constants —
DBZH grows with echo coverage and the LI granule with flash count, so an
actively convective day runs nearer 500 MB than 440. Budget 0.5 GB.

CTTH keeps one hour only: a cloud-top field older than that answers nothing a
pilot is asking at D-0, and at 74% of the total it is the only source whose
retention is worth arguing about.

An archive store (`FrameStore(root, retain_all=True)`) never purges — the
observed-cells loop (#650, `observed-cells.md`) collects into one with the same
collector, widening `collect_once(lookback=, max_fetch=)` to catch up after a
home node slept.  Grid sizes for anyone working on the full composite: DBZH is
**1 km, 3800 × 4400**; RATE is 2 km, 1900 × 2200.

### Collection

OPERA keys are fully deterministic —
`https://s3.r1.cloud.eumetsat.int/openradar-24h/YYYY/MM/DD/OPERA/COMP/`
`OPERA@YYYYMMDDTHHMM@0@{DBZH,RATE}.h5`, so the collector computes the frame
times it should have and fetches what is missing: no listing, no crawl, and a
404 is simply "not published yet".

ORD keeps a **backup** of the cache at ECMWF with the same keys
(`https://object-store.os-api.cci1.ecmwf.int/openradar-24h-backup`).
`ord_stores.py` tries the primary, then the backup, **per frame**. A 404 falls
through without counting against the store: a stopped store answers 404 to
everything (21 Dec 2026, nothing after 05:30Z), but so does a healthy one for a
frame it has not published. An error or timeout sets the store aside for 10
minutes. The backup also wins on ordinary days (20 Dec 2026, DBZH delay p90 /
max: primary 13 / 145 min, backup 4.4 / 4.5 min), so "served by the backup" is
not an alarm: every 30 minutes the collector asks the primary for a
30-minute-old frame and warns only if that is missing. The sidecar's `url` says
which store a frame came from.

Note the **EUMETSAT** endpoint, the primary since 8 Dec 2026 (the old
CloudFerro host `s3.waw3-1.cloudferro.com` is empty, and the bucket does not
exist on AWS). A wrong host is invisible: its 404s read as "not published yet".
The single-site volumes for the cross-section's radar heights (#1093) come
from the same bucket, listed per radar: `radar-volumes.md`.
EUMETSAT products are discovered through `eumdac` over a time window and
arrive zipped; only the netCDF is kept (quicklook PNGs are a quarter of the
bytes and nothing reads them).

Inbound transfer is free — DigitalOcean bills egress only, and the droplet
already pulls ~2 TB/month of GRIB at no cost, so the ~246 GB/month for
10-minute CTTH is entirely on the free side ([issue comment][bandwidth]).
Inbound peaks at ~34× the mean during the GRIB decode cycle, which is why the
collector ticks on its own minute rather than aligning to `:00`.

[bandwidth]: https://github.com/roznet/flyfun-weather/issues/574#issuecomment-5411510994

### Interval sources in the freshness registry

`SourceConfig` was cycle/horizon-shaped and could not express a 5-minute
stream: `cycles` is hours-of-day. It now carries an optional `interval`
(mutually exclusive with `cycles`), and `_floor_to_cycle`/`_next_cycle_init`
branch on which is set. An interval source's `horizon` is zero by
construction — an observation forecasts nothing — and `catalog.build` emits
`horizon_end: null` for it rather than dressing a measurement as a prediction.

The four observed sources are registered with `env_gate="WB_OBSERVED_ENABLED"`,
so a deployment that has not turned the collector on shows nothing at all
rather than four permanently-red rows on the help page.

Their readiness check (`observed_frames`) reads the **local store**, not a
provider: for observed data the question is "how old is the picture I am being
shown?", and that is the valid time of the frame we hold.

## Payload

`ObservedConditions` sits inline on `briefing.json` beside
`route_observations` — that copy is what the briefing saw. `run_realtime_refresh`
recomputes it into the flight's **live layer** (#637,
[live-observation-layer.md](live-observation-layer.md)), on a ↻ press and every
10 min from departure − 3 h, and the snapshot/bundle overlay the newest copy. That re-sample costs no network I/O — the collector has been
writing frames all along — which is why it can ride on the cheap refresh path.

**Imagery is served, never in JSON.** A 2 km composite clipped to a corridor is
hundreds of kilobytes of PNG; putting it in the payload would make every pack
load pay for a layer most of them never draw.

Stations are the route's own interpolated cross-section points, so an observed
value and the model column above it describe the same place. All three radii
(5 / 10 / 20 NM) ship together, so changing the corridor re-resolves the
**sampled annuli** from data already in memory — the cross-section layers and
the route-graph metrics update with no request.

That is a claim about the annuli, not about the whole screen. The map's
corridor box tracks the same setting (it should: the box is meant to show what
you picked), and the box is part of the overlay and flash query strings — so
in `split` layout, where map and graph are both visible, changing the corridor
does re-request the imagery. Imagery is served rather than bundled precisely
because it is too big to ship every radius of, so that request is the design
working, not a leak in it.

Discs are cumulative, not rings: "within 10 NM" is the question a pilot asks.

## Display

| Surface | What it shows |
|---|---|
| Cross-section `observed-tops` (group `conditions`, **default ON**) | FL-band histogram ticks + a solid highest-top cap per route point, over the NWP cloud bands. Short hatching under the lowest band of each deck (depth unknown). Hatched mark where the retrieval could not answer. Age badge. |
| Cross-section `observed-radar` (group `conditions`, default off, #1093) | Echo cells in height from the single-site radar volumes, echo top and core top lines, hatched where no beam reaches, carets for "or higher", age badge. Live layer only. See `radar-volumes.md`. |
| Cross-section `observed-surface` (group `conditions`, default off) | Echo colour strip along the terrain + lightning ticks. Hatched strip for no coverage. |
| Route map | Radar as Europe-wide tiles of the newest frame, satellite IR underneath (default on), cloud tops as a corridor `imageOverlay`; corridor box, lightning as small bolt glyphs age-faded (#665, one canvas `FlashGlyphLayer`, shared with the maps page's "Now" tab; since #998 a LAYERS › Observed toggle, on by default, no longer a radar-picker option), one age badge line per drawn layer, muted basemap while imagery is on. See [Map imagery](#map-imagery-652). |
| Route graph | `observed-rain-rate` and `observed-flash-rate` metrics, with the corridor selector. Coverage holes render as a distinct baseline state. |
| Briefing section / PDF / digest | The deterministic "Observed now" summary, verbatim in all three. |
| iOS cross-section (group `conditions`) | The same two layers, same defaults, same three-state marks. Corridor picker + per-source ages in the Layers sheet; measured values in the scrub readout, prefixed `Obs` so they never read as forecast. |
| iOS route map (#654) | Radar tiles (reflectivity or rain rate) over the satellite IR underlay, corridor box, muted basemap, legend + one age badge line per layer, lightning bolts (#665, "Lightning" toggle, on by default). No cloud tops. See [iOS route map](#ios-route-map-654). |
| Android route map (#907, #998) | Same as iOS: radar tiles (reflectivity / rain rate) over the satellite IR underlay from `/api/observed/frames/{source}` + `/api/observed/tiles/…` (`ObservedImageryRules`), muted basemap, lightning bolts and the experimental radar cells, one age chip per layer. No cloud tops. See `android-app-overview.md` § Map. |

### The iOS surface needs no endpoint

The payload is inline on `briefing.json`, and `/packs/{ts}/bundle` ships that
file under its `snapshot` key — so the observed samples already reached the
phone, in the offline download too, before anything on iOS could read them.
Adding an `/observed` endpoint would have been a second way to fetch bytes the
client had.

What iOS *did* need was for a **gated realtime refresh to reach the screen**.
`decide_refresh` already routes every D-0 press to `realtime`, and
`run_realtime_refresh` already re-samples the frames and patches
`briefing.json` — but that path reuses the pack's timestamp, and
`CachingBriefingRepository` is read-from-cache-first. On a downloaded pack the
client therefore re-read the snapshot it already had and showed the copy the
press was meant to replace. (The same staleness had been true of METAR/TAF
since offline packs shipped; observed only made it visible.)

So `RefreshAccepted` and the SSE gate's `complete` event now carry `observed`
alongside `observations`/`sigmets` — the server had already computed it and was
discarding it — and the client folds all three into the loaded snapshot *after*
the pack reload, rather than fetching anything again. The web is unaffected: it
has no client cache and reloads the snapshot from the server anyway.

**Superseded by #637: the live layer now updates without a press.** This
section used to say refresh stays a button, because a briefing changing under
the pilot was "a different product decision". #637 made that decision: the
*observations* update on their own on flight day (server tick every 10 min,
clients poll `/live` every ~5 min while the briefing is open), while the
*assessment* still never changes without a full refresh. The age badges remain
the way to answer "how old is this?". The fold-after-reload described above
still applies to a ↻ press; on top of it, iOS keeps a per-flight live cache so
the newest copy survives relaunch.

The ports that have to stay in step are the resolver (`ObservedResolver` ⇄
`buildObserved`), the two layers, and — most easily got wrong, because all three
must agree on one denominator — the band share, the drawing floor and the ramp's
breakpoints. That is the next section.

### What a cloud-top band is a share of, and when it is drawn

A drawn band carries `fraction` — its count over `valid_px`, the pixels the
retrieval could answer for, cloudy *and* clear. So a band reads as coverage
("a tenth of the sky around this point had its top in FL180-190") and the
bands at a point sum to the disc's cloud cover rather than always to 100%.
Dividing by `detected_px` instead answers "of the cloud that was found, how
much topped out here?", which inflates as the sky clears: a measured 10 NM
disc holding two cloudy pixels out of 131 drew both bands mid-ramp, as loud
as a solid deck, because each was 50% of the cloud.

The drawing floor is measured against that same sky: bands at or under **5%**
are not drawn. The fine 10-FL bands split a deck into a dozen slivers, and
under a twentieth of the sky a band is stray retrievals carrying the weight of
something you could fly into. Measured over local packs the cut removes 60% of
the bands at 20 NM while the survivors still account for 87% of the disc's
cloud cover, and 2 route points in 96 lost every band they had — it takes
the noise, not the picture. Those points keep their highest-top cap, which is
drawn from `topsHighestFt` and never passes the filter.

The consequence has to stay visible in the copy: a point with no band is not a
point with no cloud, and the drawn shares sum to most of the cloud cover, not
all of it. The help card and the legend both say so.

Colour stops start at the floor — a stop below it would be spent on bands
that are never drawn — and run to about half the sky, which is where the
surviving bands top out.

The `current-conditions` layer (METAR columns + SIGMET zones; on iOS
since #641, `CurrentConditionsLayer.swift`, Android `drawCurrentConditionsLayer`,
also off by default; shown as "Airport" on Android) is a sibling of these, not a
replacement.

**METAR column drawing (#1139).** The column keeps its size (±2 NM, 5,000 ft
above the airport's ground) but is an outline in the flight-category colour
(2 px) with the label, no fill. Inside, one grey band (fixed 110/118/130 on
every theme) per reported layer from `metar_cloud_layers` (server computed
field on `AirportObservation`, parsed from the raw METAR by
`tasks/metar_clouds.metar_cloud_layers`, TEMPO ignored, so stored packs get it
too): from the layer's base, fading to nothing over 1,500 ft (a METAR gives no
tops), at `COVERAGE_ALPHA` density FEW 0.15 < SCT 0.45 < BKN 0.65 < OVC 0.85.
Nothing is drawn above the column. VV fills solid from the ground to the
vertical visibility at OVC density. No layer data (CAVOK, NSC, old client
field missing) draws the outline and label only. Pure helpers:
web `metarCloudBands`, iOS `CurrentConditionsLayer.cloudBands`, Android
`MetarColumnRules.bands`. Adding a second layer to
the `conditions` group did require fixing `panel.ts`, which used to hide the
whole group when one named layer was unavailable; it now hides a group only
when *every* layer in it is unavailable, so a working radar layer no longer
disappears with the METAR.

Echo is drawn along the terrain rather than with vertical extent: the
composite is a 2-D surface product, and drawing it with height would invent
structure it does not contain. Cloud tops are where vertical information
legitimately comes from.

### Attribution

Read from each frame's own `how`/`license` metadata, per frame — it is
machine-readable, and the producer varies: one sampled composite was built by
Météo-France rather than centrally by EUMETNET. Surfaced on the map overlay,
in the help-page data-sources table (via the registry `description`), and in
the PDF footer.

### Summary text

`observed/summary.py`, deterministic and no LLM: the digest quotes it as fact,
and a sentence that varied run-to-run would make a briefing look like it
changed when only the phrasing did. Written in aviation shorthand so it needs
no per-locale translation, matching `RefreshDelta`.

Three things the wording is careful about: it never asserts a clear sky it did
not see (an insufficient-coverage disc reads "no radar coverage over N of M
points", not "no echo"); every clause carries its own frame time — absolute
(`observed 22:05Z`), never "N min ago", because the text outlives the moment it
was built (live layer, PDF, digest; clients re-age from `valid_time`); and it grades
nothing — there is no "severe" or "significant" anywhere in it, and a test
asserts that.

Two cross-source rules (#689, meteorology-decisions §40): the cloud-tops
clause treats a point with no cloud top under a ≥ 35 dBZ echo as
*unavailable*, never clear (so "clear over the whole corridor" needs every
point to agree with the radar); and the radar clause says where the peak is,
"peak 49 dBZ 8 NM NE of LPPR", from `ObservedAnnulus.max_at_nm` /
`max_bearing_deg` (set by the sampler for radar and rain rate, not tops;
None in payloads built before), falling back to "within 20 NM of …" without
them or for an unnamed route point.

**Places through the route locator (#790).** With a locator
(`build_summary_entries(conditions, locator=)`) every place reads against the
route's anchors instead of a sampled point's name or "N NM along the route":
the radar peak is offset from its point by `max_at_nm` / `max_bearing_deg` and
located itself ("peak 54 dBZ over the sea, 16 NM after coast-out (Middelburg),
5 NM left of track"), lightning "nearest 3 NM from the route, near Uden (EHVK)",
tops "Cloud tops to FL320, 10 NM before Middelburg (EHMZ)". The payload is
built with a route-only locator (waypoints + coast, `payload._route_locator`);
the live tick rewords `summary_entries` with its full one (ribbon stations
too). "clear at 40 of 60 points" became a share: "clear over most of the
route" (≥ 75 %), "about half" (≥ 40 %), else "part of the route". #790 also
asked for "lightning strikes" over "flash detections" and for the VIP word to
lead with the dBZ behind the ⓘ ("heavy shower"); not done: discs overlap, so
the count is detections, not strikes, and §33 keeps the number in the
sentence and the word phase-neutral.

**The intensity word is a deliberate carve-out from "grades nothing"**
(2026-09-16, `observed/intensity.py`, decision §33 in
`designs/meteorology-decisions.md`). The clauses now read "heavy echo, peak
44 dBZ" and "Precip rate to 18.0 mm/h (heavy)", where before they gave the
number alone and left dBZ to be converted in the reader's head.

The line the carve-out draws: **a published class is a restatement of the
measurement; a grade is a claim about this flight.** "Heavy" here is NWS VIP
level 3, the same scale AIM references and the airborne radar in the panel
approximates. It says what the radar saw, not what it means for the route, and
three rules keep it that way:

- The measured number always stays in the sentence, so the word is a gloss and
  never a replacement. A test pins that.
- The word is phase-neutral — "echo" and "precip", never "rain". OPERA carries
  no phase, and the same reflectivity is a third of the water as snow.
- Nothing in the intensity path touches `HighlightSeverity` or any advisory
  status. The category is a machine value on `ObservedSummaryEntry.category`
  for clients to style rows from; it is not a severity and does not aggregate.

"Severe" and "significant" remain barred, and the test that asserts it stands.

The LLM prompt gets the same string plus per-source ages, and is *not* asked
to reconcile it with the forecast: a model invited to do that would invent
exactly the comparison phase 2 exists to compute properly. It is also told
explicitly that the intensity words are reflectivity classes rather than a
hazard assessment — an unqualified "heavy" is exactly the phrase a model will
launder into "heavy precipitation is expected", which would smuggle the verdict
back in through the digest.

## Configuration

| Variable | Meaning |
|---|---|
| `WB_OBSERVED_ENABLED` | Master gate. Off by default — the collector needs EUMETSAT credentials and ~440 MB of disk, so a deployment opts in. Gates the scheduler loop, the API router, the registry rows and the pipeline stage. |
| `WB_OBSERVED_SOURCES` | Comma-separated subset. Radar without EUMETSAT credentials is half the feature working, not a broken one. |
| `WB_OPERA_BASE_URL` | Pins the OPERA cache to one base (endpoint + bucket, no trailing slash) and **turns the fallback off**. Unset = the ORD primary on EUMETSAT's cloud, then its ECMWF backup (`ord_stores.py`). Only for a store serving bad data, or a new address. Like any env var, it takes a container recreate to apply. |
| `EUMETSAT_CONSUMER_KEY` / `_SECRET` | Data Store OAuth credentials. |
| `WB_OBSERVED_ARCHIVE_ENABLED` | Verification collection (#575): archive the watchlist samples on every METAR ingest tick. Needs `WB_OBSERVED_ENABLED` as well. |
| `WB_CELLS_INGEST_ENABLED` | Cell overlay pushed by the home node (#656) — its own gate, independent of this one; see `cells-overlay.md`. |
| `WB_OBSERVED_DPC` | Radar-DPC fill of OPERA's Italy gap (#923). Off by default. Gates the collector fetch **and** the read-time fill, so `=0` unfills every stored frame for the sampler and cells at once; map canvases (and tiles) already built from a filled frame keep the fill until it is purged. |
| `WB_OBSERVED_DPC_DBZH_PRODUCT` | DPC product standing in for DBZH. Default `VMI`; e.g. `CAPPI2` (meteorology-decisions §75). |

### Italy gap fill (#923)

OPERA has no Italian radars, so the gap is filled from the Italian civil
protection mosaic (Radar-DPC, `observed/dpc.py`): VMI for DBZH, SRI for RATE,
values written **only into OPERA `nodata` pixels** (meteorology-decisions §75).

- **Collected with its OPERA frame, before the sidecar.** `collect_opera`
  calls `dpc.collect_fill` between the payload and the sidecar:
  `findLastProductByType` → newest 5-min slot inside the OPERA product's own
  window (normally 5 min earlier) → `downloadProduct` (signed S3 URL, 900 s) →
  GeoTIFF stored as `<stamp>.dpc.tif` in the same source directory. The
  sidecar gets a `fill` block (product, DPC time, offset) and the Radar-DPC
  credit in its attribution text. Any failure logs and publishes the frame
  unfilled; nothing ever amends a published frame. Timeouts are 10 s per
  call; the newest product time is asked once per tick (`DpcTick`) and the
  first outage-like failure skips DPC for the rest of the tick, so a dead
  API costs a tick at most ~30 s whatever the backlog. A failed backlog slot
  (older than the newest DPC by more than the window) logs at info and does
  not trip it. An unreadable stored fill warns once per file version. A
  failed (or tripped) fill leaves `fill_error` in the sidecar instead of a
  `fill` block, so an outage reads apart from "flag off" / "no slot".
- **Filled at read time.** `opera.read_window` and `opera.iter_row_blocks`
  call `dpc.load_fill(path)` + `dpc.fill_block`, so the `.h5` is never
  rewritten and every consumer (sampler, tiles, cells, verification archive)
  sees the same merged field. A window that touched filled pixels carries
  `aux["dpc_filled"]` and the credit in its attribution. The OPERA quality
  layer is **not** filled: filled pixels read as quality-missing. That is
  harmless because the quality index is clutter *evidence* only, weighted at
  zero (meteorology-decisions §42), and nothing gates or paints on it.
- **Reprojection:** a nearest-neighbour index from OPERA pixels to DPC pixels,
  both grids static, built once per process per OPERA grid (`fill_index`,
  lru-cached): ~0.8 s and 7 MB held for the 1 km DBZH grid, ~0.2 s / 2 MB for
  RATE. Decoded GeoTIFFs are cached (6, keyed on mtime) because the sampler
  reads every frame many times.
- **Geometry is checked, not trusted.** The tie point, pixel scale and
  raster-type key (`PixelIsArea` puts the tie point on the corner) are read
  from the file and must match the published grid (TM `lat_0=42 lon_0=12.5`,
  1200 x 1400 at 1 km, corner (-600 000, 650 000)) within 1 m, else the file
  is refused. GeoTIFF is decoded with Pillow (already a dependency), still no
  GDAL.
- **Retention and archive:** `.dpc.tif` is purged with its frame (and swept
  as an orphan like canvases), packed into the cells day tars with the frame
  (same stamp prefix), and counted in `disk_usage`. One DPC frame is ~1-7 MB
  depending on compression; 36 retained DBZH frames + 12 RATE frames add at
  most ~0.35 GB on the droplet (uncompressed worst case, not measured). On
  the cells node (`retain_all`) they are kept with the frames: up to ~2.7 GB a
  day before the day tar's compression, if `WB_OBSERVED_DPC` is set there.
- **Licence:** CC BY-SA 4.0, credit "Radar-DPC". Share-alike reaches the
  rendered tiles; see the PR for the open question.
- **Known gap:** LICT and LICG are dark in DPC too; Greece, the Balkans and
  Austria stay uncovered.

## Testing

`tests/observed/` holds small **synthetic granules with real structure** —
same ODIM group layout, same MTG projection variable, same fill/scale
conventions, a few hundred pixels each (~110 KiB total). The real products are
4–95 MB and none may be redistributed from this repository.
`tests/observed/make_fixtures.py` regenerates them and documents what each
scene is built to exercise.

Two scenes are constructed rather than random:

- the radar composite has a hard-edged no-coverage block over its western
  half, so a station on the boundary exercises the `nodata`/`undetect` split;
- the CTTH granule places its only cirrus **north** of the target station with
  `delta_latitude` set so the corrected position lands on it — which is what
  makes the parallax regression test fail if the correction is dropped.

`tests/observed/test_collect_live.py` reaches the real providers and is
skipped unless `WB_OBSERVED_LIVE_TESTS=1`. It catches the class of bug a
fixture cannot: a renamed variable, a re-cut OPERA domain, a changed LI
baseline, a nodata fraction that has drifted far from the 49.4% the whole
three-state design was calibrated against.

## Verification collection (#575)

The second call site of `sample()`: the same frames, sampled at the ~620
standalone-verification watchlist airports and persisted as Parquet, so a
later phase can score forecasts against them. **Observations only** — no
forecast is read and nothing is scored; that needs its own observation-time
alignment and belongs with the phase-2 verdicts. It ships now because neither
side of the pairing can be backfilled: OPERA's open cache is 24 h deep and the
local store keeps 1–3 h.

The pairing now exists offline (#793): `verify convective-score`
(`tasks/convective_verification.py`) joins these files with the archived
forecast snapshots in DuckDB, frames in `[hour − 30 min, hour + 30 min)` to the
forecast hour, and drops hours with no covered radar or lightning frame rather
than reading them as "no storm". Definitions in `metar-taf-accuracy.md` ("What
counts as observed convection"). Nothing here changed: the writer still reads
no forecast.

`tasks/observed_archive.py`, CLI `verify observed-archive run|verify`. Each
METAR ingest tick (30 min) launches it as a separate task in a child process,
so a slow run cannot delay the next ingest. It is gated on
`WB_OBSERVED_ARCHIVE_ENABLED` (plus `WB_OBSERVED_ENABLED`). A run holds an
exclusive non-blocking `flock` on the archive root, so a scheduler run and a
manual CLI run can't interleave: the second one simply does nothing.

```
DATA_DIR/archive/observed/
  parts/<source>/YYYY-MM-DD/YYYYMMDDTHHMM.parquet   one per frame, transient
  <source>/YYYY-MM-DD.parquet                        compacted day
  <source>/YYYY-MM-DD.json                           rows, sha256, frames, frames_missing
```

Decisions worth keeping:

- **Every frame on disk, at a per-source stride** — not just the newest one
  per tick. Lightning is a 10-minute accumulation; sampling one frame per
  half hour would drop two thirds of the flashes. Only DBZH is thinned, to the
  :00/:10/… frames: it is a rolling 10-minute *maximum*, so those frames tile
  the timeline without overlap and the others add no new maxima. That gives
  144 DBZH + 96 RATE + 144 LI + 144 CTTH frames a day, × in-domain airports ×
  three radii ≈ 1M rows a day. On-disk size is unmeasured.
- **Per-frame parts, then a daily compaction.** "Is this frame done?" is a
  file-existence check, a crash costs at most one frame, and the long-run
  file count stays at four a day. A day is sealed 4 h after midnight, which is
  more than any source's retention plus delivery lag. Compaction merges into
  an existing day file instead of overwriting it, and a part is deleted only
  once the merged file has been written and verified and the part's frames
  are confirmed in it; any other part is kept for the next run. It is idempotent across
  a crash: a leftover part whose frame valid time is already in the day file
  is skipped. The check reads the data, not the manifest, because a crash can
  land between the Parquet rename and the manifest write. `verify` finds days
  from both the Parquet files and the manifests, so a day file without a
  manifest fails verification.
- **Latitude bands of 100 airports, one window read per band.** A single
  Europe-wide CTTH read is ~1,500 full-width rows × seven float64 variables,
  several hundred MB transient. Banding cuts that peak for a few extra file
  opens per frame. It is still never a per-station open, and a test pins that
  banded and single-read samples are identical. The read itself is
  `payload.read_grid_frame`, shared with the briefing, so the parallax pad and
  full-width rules are not duplicated.
- **Out-of-domain airports get no rows; in-domain no-radar airports do.**
  Same rule as the briefing. "No flashes" is never written for an airport the
  imager cannot see, but "radar did not cover this airport" is a real outcome
  and is recorded with its coverage counts.
- **Statistics are kept below the coverage floor.** Every row carries the five
  pixel counts, `coverage_fraction`, `insufficient_coverage` and the
  `coverage_floor` it was judged against. The floor (0.35) is still an open
  calibration item. Nulling values below it would fix today's number into the
  data for good, so the refusal to grade happens at scoring time, on a column
  that cannot be missed.
- **Schema carries the calibration caveats.** CTTH has the full
  `quality_method` histogram as a map column, with `qm_multilayer_px` (code 9)
  broken out. Satellite rows store `satellite_view_angle_deg` (the angle from
  MTG-I1 at 0°), so lightning detection efficiency can be normalised across
  latitude later. Every row carries `product_id`, frame valid time, ingest
  time, retrieval latency, attribution and `ALGORITHM_VERSION`.
- **A missed tick is survivable, two are not, for CTTH.** It keeps one hour
  of frames. A gap shows up as `frames_missing` in the day manifest rather
  than going unnoticed.

## Out of scope

**Phase 2:** model sampling of any kind, `echo_match`/`intensity_match`
verdicts, per-model comparison, advisory wiring, the ETA-vs-observation-time
alignment fork.

The iOS `/observed` endpoint listed here originally is **not needed and not
built**: the payload already rides the snapshot and the bundle (see [The iOS
surface needs no endpoint](#the-ios-surface-needs-no-endpoint)). Still absent on
iOS: the map's cloud-top image (the radar/satellite tiles shipped in #654,
lightning in #665), the route-graph metrics, and the "Observed now" summary panel.

**Out:** nowcasting. A time slider / loop was listed here as "permanently out"
because it needed a tiled product; #652 built that product for the static map,
so the loop is now a planned follow-up (#653) rather than a cost question.

### Map imagery (#652)

Compared side by side with Windy on 2026-10-03, the map's radar was blocky and
washed half of France pale blue, and "satellite" was the CTTH retrieval, which
draws as blocks with holes. Changes:

- **Web Mercator rows.** Leaflet stretches an `imageOverlay` linearly in
  Mercator; the old plate-carrée PNG put its middle rows ~9 km (43–49°N) to
  ~26 km (42–52°N) south of where the basemap draws them.
- **Smoothed radar, class-anchored** (meteorology-decisions §33 addendum):
  bilinear over detected pixels only, colour flat within a VIP class and
  blended only just below a floor, weak returns fading in (alpha 0 at 5 dBZ,
  faint to 20, full by 23) instead of a flat wash. Values are binned so a radar
  image fits a lossless palette PNG (~3–5× smaller than RGBA).
- **Tiles.** The collector projects each radar frame once into a z6 Web
  Mercator byte canvas (~0.4 s warm, ~0.7 MB on disk; the grid lookup is built
  once per process, ~180 MB transient, 63 MB held). Tiles slice it: bilinear
  above z6, max-pooled below so a core survives zooming out; ~10 ms and
  10–20 KB each, cached in process and `immutable` to the browser. A missing
  canvas (old frames, `WB_OBSERVED_TILES=0`) is built on first request, behind
  one lock with a bounded wait (`CanvasBusy` → 503 + `Retry-After`); a failed
  build is remembered for 10 min and answered 410, never a 500 per tile. When
  the collector builds canvases, `/frames` lists only frames whose canvas
  exists, so the listing never runs ahead of it. Below z6 tiles are pooled in
  strips (a z3 tile peaks ~10 MB, not ~50). No canvases in a `retain_all`
  (cells archive, #650) store: nothing serves tiles from it. CTTH stays a
  corridor image: its read peaks ~1.1 GB and the IR underlay replaces it as the
  picture.
- **Satellite IR.** MTG FCI L1c IR 10.5 µm from EUMETView's WMS
  (`mtg_fd:ir105_hrfi`, greyscale style pinned), proxied — the CSP allows only
  basemap hosts, our cache shields EUMETView, and the URL shape matches the
  radar's. Only advertised cycles (last 3 h, the radar's retention) are
  proxied. Display only: no parallax correction, nothing sampled from it.
  `WB_SATELLITE_IR=0` turns it off. Upstream calls are capped (6 concurrent,
  shared threadpool), fail fast for 30 s after an error, and concurrent misses
  of one tile share a fetch; capabilities refresh single-flight, others served
  the cached list meanwhile. A cycle under 30 min old may have been advertised
  before it was complete: its tiles are re-fetched after 5 min and sent with
  the short browser cache, not `immutable`.
- **Client.** Tile layers persist across re-renders (an altitude drag
  re-requests nothing); a new frame's layer replaces the old one only once
  its tiles load. A stale layer is not drawn and gets its own badge line
  ("not shown — newest frame HH:MMZ is N min old"), so it does not read as
  "no echoes".
- **Contract change:** `/overlay/{source}.png` rows are now Web Mercator. A
  client placing it must use Mercator (map-point) placement — on iOS an
  `MKOverlay` in map points, not a lat/lon-linear image (iOS does not draw
  it yet: #654 shipped only the tiles).
- **Loop-ready.** `/frames/{source}` lists every retained frame and tile URLs
  are keyed by stamp, so #653 changes a URL per step. iOS uses the same
  endpoints (#654).

### iOS route map (#654)

`RouteMapKitView` reconciles `ObservedTileOverlay`s (an `MKTileOverlay`
subclass); `ObservedMapImagery` holds every rule as pure, tested functions (the
port of `observed-overlay-geometry.ts`); `RouteObservedImageryModel` owns the
listings. Gotchas and choices:

- **Auth.** `MKTileOverlay`'s own URL loading cannot add headers, so
  `loadTile` fetches through the repository → `APIClient` (rolling bearer).
  Zooms outside the listing's `min_zoom`/`max_zoom` are never requested;
  `minimumZ`/`maximumZ` are set too, so MapKit draws nothing below the range
  and scales the top zoom's tiles beyond it (the web's `maxNativeZoom`).
- **Persistence across renders.** Route rebuilds remove only `ColoredPolyline`s
  — they used to remove *every* overlay, which would refetch all tiles on each
  altitude drag. Tile overlays are keyed `source|stamp`; an unchanged key only
  updates the renderer's alpha.
- **Frame swap.** MapKit has no "tiles loaded" signal, so the old frame stays
  under its successor for a fixed 4 s rather than waiting for `load` (web).
- **Stacking.** Satellite inserted at the bottom of `.aboveRoads`, radar above
  it, corridor box above the tiles, route lines on top.
- **Caching.** A process-wide `NSCache` (16 MB) of tile bytes keyed by path
  (immutable per stamp); a satellite cycle under 30 min old is not cached, the
  same reason the server sends it the short browser cache. Nothing on disk:
  live imagery has no offline meaning.
- **Muted basemap** swaps `preferredConfiguration`, which carries its own POI
  filter — re-set `.excludingAll` or POIs reappear.
- **Polling.** Listings: 60 s TTL, polled every 2 min by a `.task(id:)` that
  only runs while the map tab is on screen; a failed refresh keeps the last
  listing. With no listing at all the badge says "imagery unavailable" —
  there is no corridor-image fallback on iOS (the web falls back to
  `/overlay/{source}.png` for radar).
- **Picks** persist in `@AppStorage` under the web's names (`mapObservedOverlay`,
  `mapObservedOpacity`, `mapObservedSatellite`), same defaults. Opacity is a
  menu of steps (40–100 %) rather than the web's slider. The corridor box
  follows the cross-section's corridor pick
  (`CrossSectionViewModel.observedRadiusDefaultsKey`).
- **Lightning (#665).** `ObservedLightning` (pure rules, SYNC with
  `observed-overlay-geometry.ts`: trail 60 min, linear fade from 0.9, the bolt
  polygon and its 8 x 12 pt size) and `RouteLightningModel` (polls
  `/flashes` for the corridor box every 2 min, `minutes=60` so a phone only
  downloads what is drawn; the web route map asks for every retained frame).
  One `LightningOverlay` (world bounds, since a bolt is sized in screen points)
  painted by `LightningRenderer`, replaced per refresh; never an annotation
  per flash. Top of `.aboveLabels`; cell outlines rebuilt later are inserted
  below it. Badge: "Lightning 14:05Z · 6 min old · N flashes in the last
  60 min" from the newest LI frame's own time; "unavailable" on a failed
  request, "no current frame" when none is held, and past 25 min (two missed
  LI cycles) it still draws but says "feed late, newer flashes may be
  missing". "Flashes", not "strikes": LI counts in-cloud lightning too. On by
  default (`mapObservedLightning`), unlike the experimental cells: it is a
  measurement, and the web route map draws it unconditionally.
- **Bolts, not dots (#665), on both clients.** A dot read as an airport or a
  radar speck; a small white bolt with a purple rim reads as lightning with no
  legend. Web paints all of them on one canvas (`FlashGlyphLayer`), half a
  viewport larger on each side so a drag reveals bolts already drawn, redrawn
  on `moveend`/`zoomend` and hidden during the zoom animation; a
  `divIcon` per flash would not survive the "Now" tab's whole-Europe view.

## Known limitations

- **Cloud-top heights are geometric, not pressure altitude.** The product also
  ships `cloud_top_aviation_height`, which is what an altimeter would agree
  with, but its documented units (`FL/10`) have not been verified against a
  real granule. Adopting it is a phase-2 change once that is checked;
  `metres_to_fl` is the single place it would change.
- **Overlapping discs double-count lightning.** A flash near two adjacent
  route points is counted in both, which is why the summary says "flash
  detections" rather than implying a flash census.
- **CTTH cannot see thin cloud.** The 2026-05-04 reference flight had a mid
  layer at −5 to −10 °C that L2 CTTH declared "no cloud" because its optical
  depth was below threshold. L1 IR brightness temperature is the right product
  for that, and is gated behind a separate EUMETSAT licence — see
  `designs/future/satellite-cloud-top-validation.md`.
- **Coverage-hatch rendering is implemented three times** with different
  geometry (`observed-tops.ts`, `observed-surface.ts`,
  `route-graph/renderer.ts::drawNoCoverageMarks`), and the codebase has shared
  hatch helpers elsewhere. Consolidating them would stop the three renderings
  drifting apart visually; deferred rather than done here because the three
  geometries genuinely differ (a band, a terrain-hugging strip, a baseline
  tick) and the refactor is wider than this change.
- **`opera.py` and `ctth.py` duplicate** grid-loading, time-parsing and
  attribution structure between `read_metadata` and `read_window`. A shared
  helper is possible; the two products' metadata layouts have little actually
  in common, so it was left alone.
- **The OPERA delivery lag (4 min) is an estimate**, not a measurement across
  many days. Too short and every tick spends a 404; too long and the briefing
  shows an older frame than the provider has. `test_collect_live.py` has a
  loose guard on it.
