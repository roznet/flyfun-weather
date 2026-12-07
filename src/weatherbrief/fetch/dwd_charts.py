"""DWD hobbymet surface chart cache.

Fetches the analysis + ICON forecast Bodenwetter charts from
``https://www.dwd.de/DWD/wetter/wv_spez/hobbymet/wetterkarten/`` and stores
them in a shared cross-briefing on-disk cache.

Cache layout:

    {data_dir}/dwd_charts/
        2026-05-08T06Z/                # one subdir per ICON run cycle
            ana.png
            ana_w1600.png              # downscaled analysis for phones (#799)
            036.png 060.png 084.png 108.png
            meta.json                  # per-chart Last-Modified, ETag, ...
        2026-05-08T12Z/
            ...

Run-cycle key = analysis chart's ``Last-Modified`` rounded DOWN to the
previous synoptic hour (00/06/12/18 UTC). Forecast charts are stored in
the same cycle dir; their individual ``Last-Modified`` is recorded in
``meta.json`` so callers can render an honest "Issued Xh ago" caption.

Each forecast entry also carries ``init_time``, ``lead_h``, ``valid_time`` and
``time_source``: the ICON run the chart was drawn from, read off the image
(:mod:`weatherbrief.fetch.dwd_chart_stamp`). The cycle key is *not* that run —
forecasts come from the 00Z run while the analysis rolls on through 12Z/18Z.

Shared cache/projection/fetch machinery lives in
:mod:`weatherbrief.fetch.chart_cache`; this module configures a
:class:`~weatherbrief.fetch.chart_cache.ChartCache` for the DWD source and
keeps DWD-specific cycle discovery + a back-compat function surface.
"""

from __future__ import annotations

import email.utils
import io
import json
import logging
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from weatherbrief.fetch.chart_cache import (
    ChartCache,
    ChartCalibration,
    ChartFetchResult,  # re-exported for back-compat
    RefreshReport,  # re-exported for back-compat
    atomic_write_bytes,
    parse_http_datetime,
    parse_run_cycle_dt,  # re-exported for back-compat
)
from weatherbrief.fetch.dwd_chart_stamp import ForecastStamp, read_forecast_stamp

logger = logging.getLogger(__name__)

DWD_BASE_URL = "https://www.dwd.de/DWD/wetter/wv_spez/hobbymet/wetterkarten"
DWD_PAGE_URL = "https://www.dwd.de/DE/leistungen/hobbymet_wk_europa/hobbyeuropakarten.html"

# Ordered for UI tab presentation. Forecast offsets in hours.
# No 048: DWD stopped publishing ico_tkboden_na_048.png on 2026-11-21 (404
# since, and gone from the hobbymet Europe page). Keeping it listed made every
# cached cycle look incomplete, so each briefing re-asked DWD for it.
CHART_IDS: tuple[str, ...] = ("ana", "036", "060", "084", "108")
FORECAST_OFFSETS_H: dict[str, int] = {
    "ana": 0,
    "036": 36,
    "060": 60,
    "084": 84,
    "108": 108,
}

_FILENAMES: dict[str, str] = {
    "ana": "bwk_bodendruck_na_ana.png",
    "036": "ico_tkboden_na_036.png",
    "060": "ico_tkboden_na_060.png",
    "084": "ico_tkboden_na_084.png",
    "108": "ico_tkboden_na_108.png",
}

_TIMEOUT_SECONDS = 30
_DEFAULT_KEEP_CYCLES = 8  # ~2 days at 6h cadence
_USER_AGENT = "flyfun-weather/1.0 (+https://weather.flyfun.aero)"

# The analysis chart is 4389 px wide and ~4.8 MB — too heavy for a phone to
# download per briefing. A downscaled copy is written beside it at refresh and
# served instead to clients that ask for it (iOS, #799). Same aspect ratio, so
# an overlay projected in native pixels scales onto it by the width ratio.
ANALYSIS_SMALL_WIDTH = 1600
_ANALYSIS_SMALL_STEM = f"ana_w{ANALYSIS_SMALL_WIDTH}"
_downscale_lock = threading.Lock()

# Native pixel sizes of each chart, used for client-side SVG overlay scaling.
CHART_NATIVE_SIZE: dict[str, tuple[int, int]] = {
    "analysis": (4389, 3114),
    "icon": (800, 653),
}

# Calibrations for converting WGS84 lon/lat to chart-pixel coordinates.
# Each entry holds the polar-stereographic projection parameters (consumed
# by pyproj) and an 8-coefficient 2D homography fit from gridline
# intersections identified manually on the chart. Originally calibrated
# in src/weatherbrief/frontal/cli.py — moved here so the same math can
# drive both the frontal zone overlay and the briefing route overlay.
#
# Kept as a plain dict (not ChartCalibration objects) so it stays the literal
# source of truth that ``scripts/dump_chart_calibrations.py`` reads to generate
# the TypeScript projection constants.
_CHART_CALIBRATIONS: dict[str, dict[str, object]] = {
    # Max calibration error: 1.2px
    "icon": {
        "proj": {"proj": "stere", "lat_0": 90, "lat_ts": 60, "lon_0": 5},
        "homography": (
            0.00010064544583772085, 8.021406574208543e-06, 505.2081110061641,
            8.455010167934436e-06, -0.00010106842893807126, -114.44765418753545,
            -3.747121446686481e-10, -3.0137722186545355e-10,
        ),
    },
    # Max calibration error: 3.0px
    "analysis": {
        "proj": {"proj": "stere", "lat_0": 90, "lat_ts": 90, "lon_0": 10},
        "homography": (
            0.0005145316041850823, 5.082539130306949e-06, 2793.4808547432303,
            1.1777669359815649e-06, -0.0005125590704322343, -606.7192569143913,
            8.930427981271965e-10, 1.7297125807436028e-09,
        ),
    },
}


def _chart_type_for(chart_id: str) -> str:
    """DWD: the analysis tab uses the high-res ``analysis`` chart; every
    forecast offset uses the ICON ``icon`` chart."""
    return "analysis" if chart_id == "ana" else "icon"


_cache = ChartCache(
    slug="dwd",
    display_name="DWD",
    subdir="dwd_charts",
    extension="png",
    chart_ids=CHART_IDS,
    forecast_offsets_h=FORECAST_OFFSETS_H,
    calibrations={
        ct: ChartCalibration(
            proj=cal["proj"],  # type: ignore[arg-type]
            homography=cal["homography"],  # type: ignore[arg-type]
            native_size=CHART_NATIVE_SIZE[ct],
        )
        for ct, cal in _CHART_CALIBRATIONS.items()
    },
    chart_type_for=_chart_type_for,
    keep_cycles=_DEFAULT_KEEP_CYCLES,
    user_agent=_USER_AGENT,
    timeout=_TIMEOUT_SECONDS,
)


# ---------------------------------------------------------------------------
# DWD-specific cycle discovery
# ---------------------------------------------------------------------------


def parse_run_cycle_from_last_modified(last_modified: str | None) -> str | None:
    """Convert an HTTP ``Last-Modified`` header into a run-cycle key.

    Rounds DOWN to the previous synoptic hour (00/06/12/18 UTC). A 09:42 UTC
    publish belongs to the 06Z run, not the (future) 12Z run.

    Returns None if the header is missing or unparseable.
    """
    dt = parse_http_datetime(last_modified)
    if dt is None:
        return None
    synoptic_hour = (dt.hour // 6) * 6
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{synoptic_hour:02d}Z"


# ---------------------------------------------------------------------------
# Back-compat function surface (delegates to the shared ChartCache)
# ---------------------------------------------------------------------------


def select_default_chart_id(
    departure_time: datetime,
    run_cycle: str,
    available_ids: set[str] | None = None,
    valid_times: Mapping[str, datetime] | None = None,
) -> str:
    """Pick the chart whose valid time is nearest the flight ETD.

    The analysis (valid at the cycle time) competes with every forecast offset;
    ties break toward the earlier offset. ``available_ids`` constrains
    the choice to charts that were actually fetched (DWD's server is flaky and
    individual forecast charts can fail independently). ``valid_times`` (from
    :func:`forecast_stamps`) replaces the ``run_cycle + offset`` estimate for
    every chart whose run is known.
    """
    return _cache.select_default_chart_id(departure_time, run_cycle, available_ids, valid_times)


def chart_type_for(chart_id: str) -> str:
    """Which calibration a chart-id renders with (``analysis`` for ``ana``,
    ``icon`` for every forecast offset)."""
    return _cache.chart_type_for(chart_id)


def cache_root(data_dir: Path) -> Path:
    return _cache.cache_root(data_dir)


def cycle_dir(data_dir: Path, run_cycle: str) -> Path:
    return _cache.cycle_dir(data_dir, run_cycle)


def list_cycles(data_dir: Path) -> list[str]:
    """Return all cycle subdirs sorted oldest->newest."""
    return _cache.list_cycles(data_dir)


def lonlat_to_chart_pixel(lon: float, lat: float, chart_type: str) -> tuple[int, int]:
    """Project WGS84 lon/lat to native pixel coordinates on a DWD chart.

    ``chart_type`` is "analysis" (4389×3114) or "icon" (800×653 — used by every
    forecast offset 036/060/084/108).
    """
    return _cache.project(lon, lat, chart_type)


def build_route_overlay(waypoints: list[tuple[str, float, float]]) -> dict:
    """Build the route-overlay JSON consumed by the frontend SVG renderer.

    Returns a structure with both chart-types pre-computed so the frontend can
    switch between analysis and forecast tabs without extra round-trips.
    """
    return _cache.build_route_overlay(waypoints)


def resolve_chart_path(data_dir: Path, run_cycle: str, chart_id: str) -> Path | None:
    """Read-only lookup. Returns None on miss."""
    return _cache.resolve_chart_path(data_dir, run_cycle, chart_id)


def cycle_snapshot(data_dir: Path, run_cycle: str) -> tuple[dict[str, dict], frozenset[str]]:
    """The cycle's meta and the chart ids on disk, in one directory read."""
    return _cache.cycle_snapshot(data_dir, run_cycle)


def chart_meta(data_dir: Path, run_cycle: str, chart_id: str) -> dict | None:
    """Per-chart metadata (last_modified, etag, ...) or None on miss."""
    return _cache.chart_meta(data_dir, run_cycle, chart_id)


def downscale_analysis(src: Path, dst: Path) -> bool:
    """Write a ``ANALYSIS_SMALL_WIDTH``-wide copy of the analysis chart.

    Aspect ratio is kept (height rounded), so native-pixel overlay coordinates
    map onto it by ``ANALYSIS_SMALL_WIDTH / native_width``. Re-quantized to a
    256-colour palette: the chart is line art, and RGB at this size is ~3x the
    bytes for no visible gain. Returns False (and logs) when the source can't
    be read; a missing small copy only costs the client the full-size chart.
    """
    from PIL import Image

    try:
        with Image.open(src) as im:
            rgb = im.convert("RGB")
        w, h = rgb.size
        if w <= ANALYSIS_SMALL_WIDTH:
            small = rgb
        else:
            height = round(h * ANALYSIS_SMALL_WIDTH / w)
            small = rgb.resize((ANALYSIS_SMALL_WIDTH, height), Image.Resampling.LANCZOS)
        paletted = small.convert("P", palette=Image.Palette.ADAPTIVE, colors=256)
        buf = io.BytesIO()
        paletted.save(buf, format="PNG", optimize=True)
        _cache.atomic_write_bytes(dst, buf.getvalue())
        return True
    except Exception:  # noqa: BLE001 — a bad source image must not break refresh/serve
        logger.warning("DWD analysis downscale failed (%s)", src, exc_info=True)
        return False


def resolve_small_analysis_path(data_dir: Path, run_cycle: str) -> Path | None:
    """The downscaled analysis for a cycle, created on first use.

    Refresh writes it eagerly; this also covers cycles cached before the small
    copy existed. None when the full-size analysis itself is gone (evicted).
    """
    full = _cache.resolve_chart_path(data_dir, run_cycle, "ana")
    if full is None:
        return None
    small = full.with_name(f"{_ANALYSIS_SMALL_STEM}.png")
    if _small_is_fresh(small, full):
        return small
    # Several devices opening a new cycle at once would each run the LANCZOS
    # pass on the 4389 px chart; serialise it and re-check under the lock.
    with _downscale_lock:
        if _small_is_fresh(small, full):
            return small
        return small if downscale_analysis(full, small) else None


def _small_is_fresh(small: Path, full: Path) -> bool:
    try:
        return small.stat().st_mtime >= full.stat().st_mtime
    except OSError:
        return False


def forecast_stamps(data_dir: Path, run_cycle: str) -> dict[str, ForecastStamp]:
    """Each forecast chart's ICON run, lead and valid time, as recorded at refresh.

    Charts without a stamp — fetch failed, or cached before stamping existed and
    not refreshed since — are omitted; callers fall back to ``run_cycle + offset``.
    """
    meta = _cache.read_meta(_cache.cycle_dir(data_dir, run_cycle))
    stamps: dict[str, ForecastStamp] = {}
    for cid in CHART_IDS:
        if cid == "ana":
            continue
        stamp = ForecastStamp.from_meta(meta.get(cid))
        if stamp is not None:
            stamps[cid] = stamp
    return stamps


def evict_old_cycles(data_dir: Path, *, keep: int = _DEFAULT_KEEP_CYCLES) -> list[str]:
    """Delete all but the most recent ``keep`` cycle dirs. Returns evicted names."""
    return _cache.evict_old_cycles(data_dir, keep=keep)


def evict_cycles_older_than(data_dir: Path, *, max_age_hours: float) -> list[str]:
    """Age-based safety wipe. Used as a backstop in the retention loop."""
    return _cache.evict_cycles_older_than(data_dir, max_age_hours=max_age_hours)


# ---------------------------------------------------------------------------
# Refresh (DWD-specific orchestration)
# ---------------------------------------------------------------------------


def refresh_charts(
    data_dir: Path,
    *,
    keep_cycles: int = _DEFAULT_KEEP_CYCLES,
    timeout: float = _TIMEOUT_SECONDS,
) -> RefreshReport:
    """Conditional-GET all six charts in parallel.

    Strategy:
      1. Fetch the analysis chart conditionally against the most-recent
         existing cycle's ana entry. If 304: cycle hasn't rolled, reuse that
         cycle name. If 200: derive a new cycle from the response.
      2. Parallel-fetch the 5 forecasts into the resolved cycle dir with
         conditional headers based on that cycle's existing meta.
      3. Stamp each new forecast chart's run + valid time (OCR, with its
         Last-Modified as fallback), update meta.json and run eviction.
    """
    from concurrent.futures import ThreadPoolExecutor

    report = RefreshReport()
    session = _cache.make_session()

    # Step 1: resolve the current cycle by fetching ana conditionally against
    # whatever the most recent on-disk cycle's ana looked like.
    most_recent = _cache.list_cycles(data_dir)
    prev_cycle = most_recent[-1] if most_recent else None
    prev_ana_meta = (
        _cache.read_meta(_cache.cycle_dir(data_dir, prev_cycle)).get("ana") if prev_cycle else None
    )

    ana_url = f"{DWD_BASE_URL}/{_FILENAMES['ana']}"
    ana_headers = _cache.conditional_headers(prev_ana_meta)
    try:
        ana_resp = session.get(
            ana_url, headers=ana_headers, timeout=timeout, allow_redirects=True,
        )
    except requests.RequestException as e:
        report.error = f"analysis chart unreachable: {e}"
        report.charts_failed.append("ana")
        return report

    if ana_resp.status_code == 304:
        # Cycle hasn't rolled — reuse prev_cycle. ana bytes already on disk.
        run_cycle = prev_cycle
        ana_status = "unchanged"
        ana_last_modified = (
            parse_http_datetime(ana_resp.headers.get("Last-Modified"))
            or (
                datetime.fromisoformat(prev_ana_meta["last_modified"])
                if prev_ana_meta and prev_ana_meta.get("last_modified")
                else None
            )
        )
        ana_etag = ana_resp.headers.get("ETag") or (prev_ana_meta or {}).get("etag")
        ana_content_length = 0
    elif ana_resp.status_code == 200:
        ana_last_modified = parse_http_datetime(ana_resp.headers.get("Last-Modified"))
        if ana_last_modified is None:
            report.error = "analysis chart 200 OK but missing/invalid Last-Modified"
            report.charts_failed.append("ana")
            return report
        run_cycle = parse_run_cycle_from_last_modified(
            email.utils.format_datetime(ana_last_modified),
        )
        if run_cycle is None:
            report.error = "could not derive run cycle from Last-Modified"
            report.charts_failed.append("ana")
            return report
        ana_status = "downloaded"
        ana_etag = ana_resp.headers.get("ETag")
        ana_content_length = len(ana_resp.content)
    else:
        report.error = f"analysis chart HTTP {ana_resp.status_code}"
        report.charts_failed.append("ana")
        return report

    if run_cycle is None:
        # Defensive — shouldn't happen given the branches above
        report.error = "no run cycle resolved"
        return report

    report.run_cycle = run_cycle
    cdir = _cache.cycle_dir(data_dir, run_cycle)
    cdir.mkdir(parents=True, exist_ok=True)
    existing_meta = _cache.read_meta(cdir)

    # Persist analysis bytes if we got a 200
    if ana_status == "downloaded":
        try:
            _cache.atomic_write_bytes(cdir / "ana.png", ana_resp.content)
        except OSError as e:
            logger.warning("DWD chart write failed (ana): %s", e)
            report.charts_failed.append("ana")
            return report
        report.charts_refreshed.append("ana")
    else:
        report.charts_unchanged.append("ana")

    new_meta: dict[str, dict] = dict(existing_meta)
    new_meta["ana"] = {
        "last_modified": ana_last_modified.isoformat() if ana_last_modified else None,
        "etag": ana_etag,
        "content_length": ana_content_length or (existing_meta.get("ana", {}) or {}).get("content_length", 0),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "http_status": ana_resp.status_code,
    }

    # The small copy follows the full-size bytes: rebuilt on a new download,
    # backfilled for a cycle cached before it existed.
    small_path = cdir / f"{_ANALYSIS_SMALL_STEM}.png"
    if ana_status == "downloaded" or not small_path.exists():
        downscale_analysis(cdir / "ana.png", small_path)

    # Step 2: parallel fetch 5 forecast charts
    forecast_ids = tuple(cid for cid in CHART_IDS if cid != "ana")
    with ThreadPoolExecutor(max_workers=len(forecast_ids)) as pool:
        futures = {
            cid: pool.submit(
                _cache.fetch_one,
                session=session,
                chart_id=cid,
                url=f"{DWD_BASE_URL}/{_FILENAMES[cid]}",
                existing_meta=existing_meta.get(cid),
                target_path=cdir / f"{cid}.png",
                timeout=timeout,
            )
            for cid in forecast_ids
        }
        results = {cid: fut.result() for cid, fut in futures.items()}

    _cache.apply_results_to_meta(results, report, new_meta)
    _stamp_forecast_times(cdir, new_meta, forecast_ids)
    _cache.write_meta(cdir, new_meta)

    try:
        report.evicted = _cache.evict_old_cycles(data_dir, keep=keep_cycles)
    except Exception:
        logger.warning("DWD chart eviction failed", exc_info=True)

    return report


# ---------------------------------------------------------------------------
# Check throttling + cache fallback
# ---------------------------------------------------------------------------
#
# Every briefing used to run ``refresh_charts`` — six requests to www.dwd.de —
# although the charts change a handful of times a day. Observed on prod
# (2026-10-15..17): the analysis rolls every 6 h, Last-Modified 1h10-2h20
# after its synoptic hour; the five forecast charts come from the 00Z ICON run
# only, published 03:30-06:10 UTC. Concurrent briefings also fetched in
# parallel, and a failed fetch (timeouts, SSL session errors) left the
# briefing with no charts although the cache held a perfectly good cycle.

_CHECK_STATE_FILE = ".check_state.json"
_REFRESH_LOCK_FILE = ".refresh.lock"
_MIN_CHECK_INTERVAL = timedelta(minutes=10)
_MAX_CHECK_AGE = timedelta(hours=3)
_ANALYSIS_EARLIEST_LAG = timedelta(hours=1)
_FORECAST_EARLIEST_UTC_HOUR = 3
_LOCK_WAIT_SECONDS = 120.0

_refresh_thread_lock = threading.Lock()


def _read_check_state(root: Path) -> dict:
    try:
        return json.loads((root / _CHECK_STATE_FILE).read_text())
    except (OSError, ValueError):
        return {}


def _write_check_state(root: Path, *, now: datetime, ok: bool, error: str | None) -> None:
    state = {"checked_at": now.isoformat(), "ok": ok, "error": error}
    try:
        atomic_write_bytes(root / _CHECK_STATE_FILE, json.dumps(state).encode())
    except OSError:
        logger.warning("DWD check state write failed", exc_info=True)


def _cached_report(data_dir: Path) -> RefreshReport | None:
    """A report for the newest cached cycle that has its analysis, or None."""
    for run_cycle in reversed(_cache.list_cycles(data_dir)):
        _meta, present = _cache.cycle_snapshot(data_dir, run_cycle)
        if "ana" in present:
            return RefreshReport(
                run_cycle=run_cycle,
                charts_unchanged=[cid for cid in CHART_IDS if cid in present],
                from_cache=True,
            )
    return None


def check_due_reason(
    data_dir: Path, cached: RefreshReport | None, state: dict, now: datetime,
) -> str | None:
    """Why DWD should be asked now, or None to serve the cache.

    The ten-minute floor applies to every reason — including a failed last
    check — so a briefing burst, or the wait between a run being due and
    DWD actually publishing it, costs one request series per ten minutes.
    """
    if cached is None:
        return "nothing cached"
    try:
        checked_at = datetime.fromisoformat(state["checked_at"])
    except (KeyError, TypeError, ValueError):
        return "no previous check"
    since = now - checked_at
    if since < _MIN_CHECK_INTERVAL:
        return None
    if not state.get("ok", False):
        return "previous check failed"
    if since >= _MAX_CHECK_AGE:
        return "last check over 3 h ago"

    issued = parse_run_cycle_dt(cached.run_cycle or "")
    if issued is None or now >= issued + timedelta(hours=6) + _ANALYSIS_EARLIEST_LAG:
        return "next analysis due"

    if set(CHART_IDS) - set(cached.charts_unchanged):
        return "charts missing from the cached cycle"

    today_00z = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if now >= today_00z + timedelta(hours=_FORECAST_EARLIEST_UTC_HOUR):
        stamps = forecast_stamps(data_dir, cached.run_cycle or "")
        newest_run = max((s.init_time for s in stamps.values()), default=None)
        if newest_run is None or newest_run < today_00z:
            return "today's forecast charts due"
    return None


@contextmanager
def _refresh_lock(root: Path) -> Iterator[bool]:
    """One DWD check at a time across threads and processes.

    Yields False when the lock couldn't be had within ``_LOCK_WAIT_SECONDS``
    (a stuck holder); the caller then serves the cache.
    """
    import fcntl

    with _refresh_thread_lock:
        root.mkdir(parents=True, exist_ok=True)
        with open(root / _REFRESH_LOCK_FILE, "w") as fh:
            deadline = time.monotonic() + _LOCK_WAIT_SECONDS
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        yield False
                        return
                    time.sleep(0.5)
            try:
                yield True
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def refresh_charts_if_due(
    data_dir: Path,
    *,
    now: datetime | None = None,
    timeout: float = _TIMEOUT_SECONDS,
) -> RefreshReport:
    """``refresh_charts`` when DWD may have something new, else the cache.

    Serialised (a briefing that waited on another's check re-reads the state
    and usually finds nothing due), and a failed check falls back to the
    newest cached cycle — the briefing then still records charts, which the
    horizon check in ``run_dwd_charts`` judges as usual.
    """
    now = now or datetime.now(timezone.utc)
    root = _cache.cache_root(data_dir)
    with _refresh_lock(root) as locked:
        cached = _cached_report(data_dir)
        if not locked:
            logger.warning("DWD chart check lock not acquired; serving the cache")
            return cached or RefreshReport(error="refresh lock timeout")

        reason = check_due_reason(data_dir, cached, _read_check_state(root), now)
        if reason is None and cached is not None:
            return cached

        logger.info("DWD chart check (%s)", reason)
        report = refresh_charts(data_dir, timeout=timeout)
        _write_check_state(root, now=now, ok=report.run_cycle is not None, error=report.error)
        if report.run_cycle is None and cached is not None:
            logger.warning(
                "DWD chart check failed (%s); using cached cycle %s", report.error, cached.run_cycle,
            )
            cached.error = report.error
            return cached
        return report


def _stamp_forecast_times(cdir: Path, meta: dict[str, dict], forecast_ids: tuple[str, ...]) -> None:
    """Record each forecast chart's run, lead and valid time on its meta entry.

    A downloaded chart's entry is rebuilt without a stamp, so it is read afresh;
    a 304 keeps the prior stamp. An entry cached before stamping existed has none
    and is stamped on its next refresh. Each OCR is its own tesseract process,
    so the charts are read in parallel.
    """
    from concurrent.futures import ThreadPoolExecutor

    pending = [
        cid for cid in forecast_ids
        if cid in meta and "valid_time" not in meta[cid] and (cdir / f"{cid}.png").exists()
    ]
    if not pending:
        return

    def _read(cid: str) -> ForecastStamp | None:
        lm = meta[cid].get("last_modified")
        return read_forecast_stamp(
            cdir / f"{cid}.png",
            lead_h=FORECAST_OFFSETS_H[cid],
            last_modified=datetime.fromisoformat(lm) if lm else None,
        )

    with ThreadPoolExecutor(max_workers=len(pending)) as pool:
        stamps = dict(zip(pending, pool.map(_read, pending)))
    for cid, stamp in stamps.items():
        if stamp is None:
            logger.warning("DWD chart %s: no run time from OCR or Last-Modified", cid)
            continue
        meta[cid].update(stamp.to_meta())
