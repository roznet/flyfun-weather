"""Observed-frame collector — the only component that touches the network.

Everything downstream reads the local frame store, which is what makes "zero
network fetches inside a briefing request" true rather than aspirational.

Two very different acquisition shapes:

* **OPERA** keys are fully deterministic — ``s3://openradar-24h/YYYY/MM/DD/
  OPERA/COMP/OPERA@YYYYMMDDTHHMM@0@{DBZH,RATE}.h5`` — so the collector
  computes the frame times it should have and fetches the ones it is missing.
  No listing, no crawl, and a 404 is simply "not published yet".
* **EUMETSAT** products are discovered through ``eumdac`` over a time window
  and arrive zipped, so the collector searches, downloads and unwraps.

Both paths share the same discipline: fetch newest-first, never re-fetch a
frame the store already has, write the payload before the sidecar, and purge
on every tick so a stalled consumer cannot fill the disk.

The droplet's inbound transfer is free (DigitalOcean bills egress only), which
is what makes the ~246 GB/month of 10-minute CTTH affordable.  It is still
worth keeping the CTTH pull off the GRIB decode cycle, where inbound peaks at
~34× the mean.
"""

from __future__ import annotations

import io
import logging
import os
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

from .ctth import CTTH_COLLECTION, LI_COLLECTION
from .frames import (
    ALL_SOURCES,
    SOURCE_EUMETSAT_CTTH,
    SOURCE_OPERA_DBZH,
    SOURCE_OPERA_RATE,
    SOURCE_SPECS,
    FrameStore,
)
from .opera import OPERA_S3_BUCKET, opera_key

logger = logging.getLogger(__name__)

# The ORD open cache is hosted by EUMETSAT's European Weather Cloud, NOT AWS.
# The bucket name alone does not locate it: `https://openradar-24h.s3.amazonaws.com`
# answers `NoSuchBucket`, and since a 404 is treated below as "not published
# yet", a wrong host makes the radar half of this feature collect nothing at
# all, forever, without logging a single error.  Keep the host explicit.
#
# The primary moved on 8 Dec 2026 (ORD documentation, "Access"): it was
# ``https://s3.waw3-1.cloudferro.com/openradar-24h``, which stopped receiving
# frames on 11 Nov 2026 20:10Z and is empty now.  Same bucket name, same keys.
OPERA_S3_ENDPOINT = "https://s3.r1.cloud.eumetsat.int"
OPERA_BASE_URL = f"{OPERA_S3_ENDPOINT}/{OPERA_S3_BUCKET}"

# Override for the whole base (endpoint + bucket), for when MeteoGate moves
# the cache to its backup, as it did between 11 Nov and 8 Dec 2026:
# ``https://object-store.os-api.cci1.ecmwf.int/openradar-24h-backup``, same keys.
# Unset returns to the primary, so switching back is removing the variable.
OPERA_BASE_URL_ENV = "WB_OPERA_BASE_URL"


def opera_base_url() -> str:
    """Base URL the collector fetches OPERA keys from (no trailing slash)."""
    override = os.environ.get(OPERA_BASE_URL_ENV, "").strip().rstrip("/")
    return override or OPERA_BASE_URL


# Observed delivery lag from a frame's nominal time to its appearance in the
# cache.  Fetching before this has elapsed just spends a 404.
OPERA_DELIVERY_LAG = timedelta(minutes=4)
EUMETSAT_DELIVERY_LAG = timedelta(minutes=5)

# How far back a single tick will reach to backfill.  Deliberately short: an
# hour-old radar frame answers nothing a pilot is asking, and a long backfill
# after an outage would hammer the provider to fill a store that immediately
# purges most of it.
DEFAULT_LOOKBACK = timedelta(minutes=30)

_REQUEST_TIMEOUT = 60


@dataclass
class CollectResult:
    """Outcome of one source's collection tick."""

    source: str
    fetched: int = 0
    skipped: int = 0
    missing: int = 0
    failed: int = 0
    purged: int = 0
    bytes_in: int = 0
    latest_valid_time: datetime | None = None
    errors: list[str] = field(default_factory=list)


def observed_enabled() -> bool:
    """Master gate.  Off unless explicitly enabled for the deployment."""
    return os.environ.get("WB_OBSERVED_ENABLED", "").strip() in ("1", "true", "yes")


def enabled_sources() -> tuple[str, ...]:
    """Sources this deployment collects.

    ``WB_OBSERVED_SOURCES`` narrows the set — useful when EUMETSAT credentials
    are absent but radar is wanted, which is a perfectly good half of the
    feature rather than a broken one.
    """
    raw = os.environ.get("WB_OBSERVED_SOURCES", "").strip()
    if not raw:
        return ALL_SOURCES
    wanted = tuple(s.strip() for s in raw.split(",") if s.strip())
    unknown = [s for s in wanted if s not in SOURCE_SPECS]
    if unknown:
        raise ValueError(f"Unknown observed sources in WB_OBSERVED_SOURCES: {unknown}")
    return wanted


def expected_frame_times(
    source: str,
    now: datetime,
    *,
    lookback: timedelta = DEFAULT_LOOKBACK,
    delivery_lag: timedelta | None = None,
) -> list[datetime]:
    """Frame times that should exist by ``now``, newest first.

    The cadence is a fixed interval anchored on the hour, not a cycle with a
    forecast horizon — which is exactly why the freshness registry needed an
    interval schedule kind before this could be surfaced (see
    :mod:`weatherbrief.fetch.freshness.registry`).
    """
    spec = SOURCE_SPECS[source]
    lag = delivery_lag if delivery_lag is not None else _default_lag(source)
    interval_minutes = int(spec.interval.total_seconds() // 60)
    if interval_minutes <= 0:
        raise ValueError(f"source {source} has a non-positive interval")

    latest = now - lag
    anchor = latest.replace(second=0, microsecond=0)
    anchor -= timedelta(minutes=anchor.minute % interval_minutes)
    # Measured back from the newest *available* frame, not from wallclock: a
    # lookback shorter than the delivery lag would otherwise return nothing at
    # all, and "backfill the last half hour of frames" is the intent.
    oldest = anchor - lookback

    times: list[datetime] = []
    step = 0
    while True:
        candidate = anchor - timedelta(minutes=interval_minutes * step)
        if candidate < oldest:
            break
        times.append(candidate)
        step += 1
    return times


def _default_lag(source: str) -> timedelta:
    if source in (SOURCE_OPERA_DBZH, SOURCE_OPERA_RATE):
        return OPERA_DELIVERY_LAG
    return EUMETSAT_DELIVERY_LAG


# --- OPERA -----------------------------------------------------------------


def collect_opera(
    source: str,
    store: FrameStore,
    *,
    now: datetime | None = None,
    lookback: timedelta = DEFAULT_LOOKBACK,
    max_fetch: int = 4,
    session: requests.Session | None = None,
    warn_if_empty: bool = True,
) -> CollectResult:
    """Fetch any missing OPERA composites for ``source``.

    ``warn_if_empty=False`` silences the "every expected frame missing"
    warning for a caller that probes one not-yet-published slot on purpose
    (the cells loop's tight radar poll, #666).
    """
    from . import dpc, opera

    spec = SOURCE_SPECS[source]
    now = now or datetime.now(timezone.utc)
    result = CollectResult(source=source)
    sess = session or requests.Session()
    dpc_tick = dpc.DpcTick()
    base_url = opera_base_url()

    for valid_time in expected_frame_times(source, now, lookback=lookback):
        if result.fetched >= max_fetch:
            break
        if store.has(source, valid_time):
            result.skipped += 1
            result.latest_valid_time = result.latest_valid_time or valid_time
            continue
        url = f"{base_url}/{opera_key(valid_time, spec.quantity)}"
        try:
            response = sess.get(url, timeout=_REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            result.failed += 1
            result.errors.append(f"{valid_time:%H:%M} {exc}")
            continue
        if response.status_code == 404:
            # Not published yet, or this cadence slot simply does not exist.
            result.missing += 1
            continue
        if response.status_code != 200:
            result.failed += 1
            result.errors.append(f"{valid_time:%H:%M} HTTP {response.status_code}")
            continue

        payload = response.content
        path = store.write_payload(source, valid_time, payload)
        try:
            meta = opera.read_metadata(path, spec.quantity)
        except Exception as exc:
            logger.warning("Unreadable OPERA frame %s: %s", path, exc)
            path.unlink(missing_ok=True)
            result.failed += 1
            result.errors.append(f"{valid_time:%H:%M} unreadable: {exc}")
            continue
        meta["url"] = url
        _pair_dpc_fill(meta, path, spec, valid_time, sess, dpc_tick)
        store.write_sidecar(source, valid_time, meta)
        _build_map_canvas(store, source, valid_time)
        result.fetched += 1
        result.bytes_in += len(payload)
        if result.latest_valid_time is None or valid_time > result.latest_valid_time:
            result.latest_valid_time = valid_time

    # A 404 on the newest slot is ordinary — the frame is not published yet.
    # Every slot in the whole lookback missing, with nothing already stored, is
    # not: that is a wrong URL, a renamed bucket, or a dead provider, and it is
    # indistinguishable from "quiet" unless we say so. This is exactly how an
    # AWS-shaped base URL hid a totally non-functional radar path.
    if warn_if_empty and result.fetched == 0 and result.skipped == 0 and result.missing > 0:
        logger.warning(
            "OPERA %s: all %d expected frames missing over the last %s — "
            "nothing stored either. Check the endpoint (%s, override with "
            "%s) before assuming the provider is quiet.",
            source,
            result.missing,
            lookback,
            base_url,
            OPERA_BASE_URL_ENV,
        )

    result.purged = store.purge(source, now=now)
    return result


def _pair_dpc_fill(meta: dict, path, spec, valid_time: datetime, session, tick=None) -> None:
    """Store the Radar-DPC frame that fills this OPERA frame's Italy gap (#923).

    Before the sidecar, so a published frame's fill never changes afterwards
    (tile URLs are immutable).  Fails soft inside ``dpc.collect_fill``: the
    OPERA frame is published either way; a failure leaves ``fill_error`` in
    the sidecar instead of a ``fill`` block.
    """
    from . import dpc

    if not dpc.dpc_enabled():
        return
    tick = tick if tick is not None else dpc.DpcTick()
    fill = dpc.collect_fill(path, spec.quantity, valid_time, spec.window_minutes, session, tick)
    if fill is None:
        # A failure is marked so an outage reads apart from "flag off" or "no
        # slot in the window"; the frame itself stays unfilled for good.
        if tick.last_error:
            meta["fill_error"] = tick.last_error
        return
    meta["fill"] = fill
    attribution = dict(meta.get("attribution") or {})
    attribution["text"] = dpc.attribution_text(attribution.get("text") or "")
    meta["attribution"] = attribution


def _build_map_canvas(store: FrameStore, source: str, valid_time: datetime) -> None:
    """Project a new radar frame onto the map tile canvas, once (#652).

    After the sidecar, so the frame is already published if this fails — the
    tile API builds a missing canvas on first request, so a failure here costs
    the first viewer a second, never the frame.
    """
    from . import tiles

    # An archive store (the observed-cells loop, #650) keeps every frame and
    # never purges, and nothing serves map tiles from it: a canvas per frame
    # there would be ~0.7 MB x every frame, forever, for nobody.
    if store.retain_all:
        return
    if source not in tiles.TILE_SOURCES or not tiles.tiles_enabled():
        return
    try:
        tiles.write_canvas(store, source, valid_time)
    except Exception:
        logger.warning(
            "Observed map canvas build failed for %s %s", source, valid_time, exc_info=True
        )


# --- EUMETSAT --------------------------------------------------------------


def eumetsat_credentials() -> tuple[str, str] | None:
    key = os.environ.get("EUMETSAT_CONSUMER_KEY", "").strip()
    secret = os.environ.get("EUMETSAT_CONSUMER_SECRET", "").strip()
    if not key or not secret:
        return None
    return key, secret


def _collection_id(source: str) -> str:
    return CTTH_COLLECTION if source == SOURCE_EUMETSAT_CTTH else LI_COLLECTION


# eumdac (3.1.1) never passes ``timeout`` to requests, so a stalled EUMETSAT
# response blocks forever.  On 2026-11-10 one SSL read on api.eumetsat.int hung
# the single-threaded cells loop for 8.5 h — alive, so KeepAlive never restarted
# it.  Every eumdac call (token, search, download) goes through
# ``eumdac.request._request``, so a default there bounds all of them.  The read
# timeout applies per socket read, so a streamed download that keeps making
# progress is unaffected.
EUMETSAT_TIMEOUT = (15, 60)  # (connect, read) seconds


def _install_eumdac_timeout() -> None:
    import eumdac.request as eumdac_request

    original = eumdac_request._request
    if getattr(original, "_wb_default_timeout", False):
        return

    def _request_with_timeout(method, url, *args, **kwargs):
        kwargs.setdefault("timeout", EUMETSAT_TIMEOUT)
        return original(method, url, *args, **kwargs)

    _request_with_timeout._wb_default_timeout = True
    eumdac_request._request = _request_with_timeout


def _open_datastore():
    import eumdac

    _install_eumdac_timeout()
    credentials = eumetsat_credentials()
    if credentials is None:
        raise RuntimeError(
            "EUMETSAT_CONSUMER_KEY / EUMETSAT_CONSUMER_SECRET are not set"
        )
    return eumdac.DataStore(eumdac.AccessToken(credentials))


# An LI LFL product zip carries *two* netCDFs: `CHK-BODY`, the flash list we
# want, and `CHK-TRAIL`, a statistics/histogram trailer with no flash positions
# at all.  Their order in the archive is not stable, so taking the first `.nc`
# is a coin flip — and drawing the trailer makes the flash reader raise "no
# recognised flash position variables" on a perfectly good product.  CTTH ships
# a single granule and is unaffected either way.
_ZIP_BODY_MARKER = "CHK-BODY"
_ZIP_TRAIL_MARKER = "CHK-TRAIL"


def _unwrap_product(raw: bytes) -> bytes:
    """Return the netCDF payload from a EUMETSAT product download.

    Products arrive as a zip holding the granule alongside quicklook PNGs and
    EOPMetadata.xml.  We keep only the netCDF: the quicklooks are a quarter of
    the bytes and nothing reads them.

    Where a product ships more than one granule, the body is chosen explicitly
    rather than positionally — see :data:`_ZIP_BODY_MARKER`.
    """
    if not raw[:2] == b"PK":
        return raw
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = [n for n in archive.namelist() if n.endswith(".nc")]
        if not names:
            raise ValueError("EUMETSAT product zip contains no .nc granule")

        body = [n for n in names if _ZIP_BODY_MARKER in n]
        if body:
            return archive.read(body[0])

        candidates = [n for n in names if _ZIP_TRAIL_MARKER not in n] or names
        if len(candidates) > 1:
            # Never silently positional: say which was taken and what else was
            # on offer, so an unfamiliar product shape is visible in the log
            # rather than showing up later as an unreadable granule.
            chosen = max(candidates, key=lambda n: archive.getinfo(n).file_size)
            logger.warning(
                "EUMETSAT product zip holds %d granules and none is marked %s; "
                "taking the largest (%s) of %s",
                len(candidates),
                _ZIP_BODY_MARKER,
                chosen,
                candidates,
            )
            return archive.read(chosen)
        return archive.read(candidates[0])


def _product_time(product) -> datetime | None:
    for attr in ("sensing_end", "end", "sensing_start", "start"):
        value = getattr(product, attr, None)
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return None


def collect_eumetsat(
    source: str,
    store: FrameStore,
    *,
    now: datetime | None = None,
    lookback: timedelta = DEFAULT_LOOKBACK,
    max_fetch: int = 2,
    datastore=None,
) -> CollectResult:
    """Search, download and unwrap EUMETSAT granules for ``source``."""
    from . import ctth, lightning

    spec = SOURCE_SPECS[source]
    now = now or datetime.now(timezone.utc)
    result = CollectResult(source=source)

    try:
        datastore = datastore or _open_datastore()
        collection = datastore.get_collection(_collection_id(source))
        products = list(
            collection.search(
                dtstart=now - lookback - spec.interval,
                dtend=now,
            )
        )
    except Exception as exc:
        result.failed += 1
        result.errors.append(str(exc))
        logger.warning("EUMETSAT search failed for %s: %s", source, exc)
        result.purged = store.purge(source, now=now)
        return result

    # Newest first: a briefing wants the freshest frame, and the fetch budget
    # should be spent there rather than on backfill.
    dated = [(t, p) for p, t in ((p, _product_time(p)) for p in products) if t]
    dated.sort(key=lambda item: item[0], reverse=True)

    for product_time, product in dated:
        if result.fetched >= max_fetch:
            break
        valid_time = _snap_to_interval(product_time, spec.interval)
        if store.has(source, valid_time):
            result.skipped += 1
            continue
        try:
            with product.open() as handle:
                raw = handle.read()
            payload = _unwrap_product(raw)
        except Exception as exc:
            result.failed += 1
            result.errors.append(f"{valid_time:%H:%M} {exc}")
            logger.warning("EUMETSAT download failed for %s: %s", source, exc)
            continue

        path = store.write_payload(source, valid_time, payload)
        try:
            reader = ctth if source == SOURCE_EUMETSAT_CTTH else lightning
            meta = reader.read_metadata(path)
        except Exception as exc:
            logger.warning("Unreadable EUMETSAT granule %s: %s", path, exc)
            path.unlink(missing_ok=True)
            result.failed += 1
            result.errors.append(f"{valid_time:%H:%M} unreadable: {exc}")
            continue
        meta["product_id"] = str(product)
        store.write_sidecar(source, valid_time, meta)
        result.fetched += 1
        result.bytes_in += len(payload)
        if result.latest_valid_time is None or valid_time > result.latest_valid_time:
            result.latest_valid_time = valid_time

    result.purged = store.purge(source, now=now)
    return result


def _snap_to_interval(when: datetime, interval: timedelta) -> datetime:
    """Round a product's sensing time down to its cadence slot.

    The store keys frames by slot so ``has()`` is a filename check.  Sensing
    times carry seconds and occasional sub-minute jitter; without snapping,
    the same granule would be re-fetched under a new name every tick.
    """
    minutes = int(interval.total_seconds() // 60) or 1
    snapped = when.astimezone(timezone.utc).replace(second=0, microsecond=0)
    return snapped - timedelta(minutes=snapped.minute % minutes)


# --- Tick ------------------------------------------------------------------


def collect_once(
    store: FrameStore | None = None,
    *,
    now: datetime | None = None,
    sources: tuple[str, ...] | None = None,
    lookback: timedelta = DEFAULT_LOOKBACK,
    max_fetch: int | None = None,
) -> list[CollectResult]:
    """One collection tick across every enabled source.

    A source that fails does not stop the others: half the observed picture is
    worth more than none of it, and the payload says which half is missing.

    ``lookback`` and ``max_fetch`` default to the briefing collector's short
    backfill; the observed-cells archive loop (#650) widens both to catch up
    after the machine slept.  ``max_fetch=None`` keeps each source's default.
    """
    store = store or FrameStore()
    now = now or datetime.now(timezone.utc)
    budget = {} if max_fetch is None else {"max_fetch": max_fetch}
    results: list[CollectResult] = []
    for source in sources if sources is not None else enabled_sources():
        try:
            if source in (SOURCE_OPERA_DBZH, SOURCE_OPERA_RATE):
                results.append(
                    collect_opera(source, store, now=now, lookback=lookback, **budget)
                )
            else:
                results.append(
                    collect_eumetsat(source, store, now=now, lookback=lookback, **budget)
                )
        except Exception as exc:
            logger.warning("Observed collection failed for %s", source, exc_info=True)
            results.append(CollectResult(source=source, failed=1, errors=[str(exc)]))
    return results


def due_sources(
    store: FrameStore,
    *,
    now: datetime | None = None,
    sources: tuple[str, ...] | None = None,
) -> list[str]:
    """Sources whose next frame should already have been published.

    Lets the scheduler tick every minute while only reaching out for a source
    when its cadence says a new frame exists — a 5-minute radar stream and a
    10-minute satellite one share one loop without either polling blind.
    """
    now = now or datetime.now(timezone.utc)
    due: list[str] = []
    for source in sources if sources is not None else enabled_sources():
        expected = expected_frame_times(source, now)
        if not expected:
            continue
        if not store.has(source, expected[0]):
            due.append(source)
    return due
