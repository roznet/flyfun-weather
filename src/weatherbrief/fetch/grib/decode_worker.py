"""Process-pool worker entry points for GRIB decode.

Phase B-3 of the refresh-pipeline performance plan: GRIB decode is GIL-bound
in cfgrib + xarray + numpy interp loops, so two concurrent enrich_forecasts()
calls in the uvicorn process bottleneck on the GIL even with multiple cores
idle. Moving decode to a worker pool gives each decode its own interpreter
and removes the contention.

The wrappers here are deliberately thin:

- They accept only serialisable args (path strings, lat/lon lists, ints).
  GRIB bytes are read from disk inside the worker rather than pickled across
  the IPC boundary — the per-fhour ICON dict alone can be ~500 MB, far more
  than the 50–150 ms cfgrib decode they wrap.
- They return only serialisable results (lists of dicts of primitives, plus
  optional coverage masks). Anything cfgrib-internal (Datasets, file handles)
  must stay inside the worker.

Module-level state is constants only. Each worker process is fork-safe in
spawn mode (the only mode we use, for macOS/Linux parity).
"""

from __future__ import annotations

import logging
import os
import time as _time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)


def _worker_init() -> None:
    """Called once per worker process at pool startup.

    Eagerly imports cfgrib + xarray + the decode module so the first decode
    dispatched to a fresh worker doesn't pay the import cost (~1–2 s on
    cold disk). Spawn mode means each worker is a fresh interpreter, so
    these imports happen on every pool boot.
    """
    # Worker logs are interleaved with the parent's stdout under uvicorn,
    # so prefix with the worker PID. Same field set as the parent format
    # otherwise; the prefix is what lets you tell which worker emitted a
    # cfgrib warning during concurrent decodes.
    logging.basicConfig(
        level=logging.INFO,
        format="[grib-worker %(process)d] %(levelname)s:%(name)s:%(message)s",
    )

    # Hang-diag (2026-05-14): SIGUSR1 → Python stack dump for all threads.
    # Parent sends this to each worker on the timeout-recovery path so we can
    # see where cfgrib/eccodes is actually stuck. Delivered only when worker
    # returns to userspace — pair with /proc/<pid>/wchan from the parent for
    # cases where the worker is in uninterruptible kernel wait.
    import faulthandler
    import signal
    faulthandler.enable()
    try:
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    except (AttributeError, RuntimeError, ValueError) as e:
        logger.warning("faulthandler.register(SIGUSR1) failed: %s", e)

    import cfgrib  # noqa: F401
    import numpy  # noqa: F401
    import xarray  # noqa: F401
    import weatherbrief.fetch.grib.decode  # noqa: F401

    # ICON-EU zarr conversion (#705): one blosc compression thread per worker,
    # since the pool size is what bounds GRIB CPU on the box and blosc
    # defaults to every core. Set here, not per call, so an in-process
    # fallback (GRIB_DECODE_WORKERS=0) leaves the app process alone.
    try:
        import numcodecs.blosc

        numcodecs.blosc.set_nthreads(1)
    except ImportError:
        pass

    # One-line baseline so we know which cfgrib / eccodes versions a hang
    # report came from, and whether idx caching is on.
    try:
        eccodes_ver = "?"
        try:
            from eccodes import codes_get_api_version
            eccodes_ver = str(codes_get_api_version())
        except Exception:
            pass
        logger.info(
            "GRIB worker ready: cfgrib=%s eccodes=%s CFGRIB_USE_INDEXPATH=%s",
            getattr(cfgrib, "__version__", "?"),
            eccodes_ver,
            os.environ.get("CFGRIB_USE_INDEXPATH", "<unset>"),
        )
    except Exception as e:  # pragma: no cover — diagnostic must not break init
        logger.warning("worker baseline log failed: %s", e)


@contextmanager
def _log_decode(fn_name: str, file_path: str):
    """Pair entry + exit logs for a decode call (hang-diag, 2026-05-14).

    Entry log captures file path/size/mtime-age + idx sidecar state — on a
    300 s hang, the worker's last log line tells us exactly which file was
    being decoded and what shape the file + its idx were in. Exit log
    confirms the call returned (or completes the pair on a Python-level
    exception); together they make "started but never ended" grep-able.

    Costs <1 ms per call; both branches are try/except'd so the diagnostic
    can never break the hot path.
    """
    pid = os.getpid()
    fname = file_path
    try:
        fname = Path(file_path).name
    except Exception:
        pass
    start = _time.perf_counter()

    # Entry
    try:
        p = Path(file_path)
        try:
            st = p.stat()
            file_info = f"size={st.st_size} age={_time.time() - st.st_mtime:.1f}s"
        except OSError as e:
            file_info = f"stat_failed={e!s}"
        idx_info = "idx=none"
        try:
            # cfgrib idx files: <file>.<hash>.idx (hash is content-derived).
            idx_candidates = list(p.parent.glob(f"{p.name}.*.idx"))
            if idx_candidates:
                idx = idx_candidates[0]
                ist = idx.stat()
                idx_info = (
                    f"idx={idx.name} idx_size={ist.st_size} "
                    f"idx_age={_time.time() - ist.st_mtime:.1f}s"
                )
        except OSError:
            pass
        logger.info(
            "%s start: file=%s %s %s pid=%d",
            fn_name, fname, file_info, idx_info, pid,
        )
    except Exception:
        pass

    try:
        yield
    finally:
        try:
            dur_ms = (_time.perf_counter() - start) * 1000
            logger.info(
                "%s end: file=%s dur=%.1fms pid=%d",
                fn_name, fname, dur_ms, pid,
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def decode_ecmwf_pressure(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[int, dict[str, float]]], list[bool]]:
    with _log_decode("decode_ecmwf_pressure", file_path):
        from weatherbrief.fetch.grib.decode import decode_ecmwf_pressure_per_point
        return decode_ecmwf_pressure_per_point(Path(file_path), latitudes, longitudes)


def decode_ecmwf_pressure_corridor(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
    corridor_latitudes: list[float],
    corridor_longitudes: list[float],
    samples_per_point: int,
):
    """``decode_ecmwf_pressure`` plus the corridor cloud stats (#1131).

    Returns ``(pl_data, covered, stats)``; ``stats`` is a ``CorridorStats``
    reduced here, so only one byte per value crosses back to the parent
    (a few for the icing inputs kept per sample, #1137).
    """
    with _log_decode("decode_ecmwf_pressure_corridor", file_path):
        from weatherbrief.fetch.grib.decode import decode_ecmwf_pressure_per_point_corridor

        pl, cov, corridor = decode_ecmwf_pressure_per_point_corridor(
            Path(file_path), latitudes, longitudes,
            corridor_latitudes, corridor_longitudes,
        )
        return pl, cov, _reduce_corridor(corridor, samples_per_point)


def _reduce_corridor(corridor, samples_per_point: int):
    """``(levels, fields)`` -> ``CorridorStats``; None on no data or a bad shape.

    ``fields`` maps the sample field names to ``(n_samples, n_levels)``
    arrays (a bare cover array is accepted too). The cover is reduced here;
    the icing inputs (#1137) ride along packed to a few bytes per value.
    """
    if corridor is None:
        return None
    from weatherbrief.analysis.cloud_corridor import pack_samples, reduce_corridor

    levels, fields = corridor
    if not isinstance(fields, dict):
        fields = {"cloud_area_fraction_pct": fields}
    try:
        stats = reduce_corridor(fields["cloud_area_fraction_pct"], samples_per_point, levels)
    except (ValueError, KeyError):
        logger.warning("corridor reduce failed", exc_info=True)
        return None
    if len(fields) > 1:
        try:
            stats.samples = pack_samples(levels, fields)
        except Exception:
            logger.warning("corridor icing samples failed", exc_info=True)
    return stats


def decode_ecmwf_surface(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[str, float]], list[bool]]:
    with _log_decode("decode_ecmwf_surface", file_path):
        from weatherbrief.fetch.grib.decode import decode_ecmwf_surface_per_point
        return decode_ecmwf_surface_per_point(Path(file_path), latitudes, longitudes)


def decode_gfs_pressure(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """Read GFS CLWMR/ICMR bytes from cache and decode per-point."""
    with _log_decode("decode_gfs_pressure", file_path):
        from weatherbrief.fetch.grib.decode import decode_grib_per_point
        grib_bytes = Path(file_path).read_bytes()
        return decode_grib_per_point(grib_bytes, latitudes, longitudes)


def decode_gfs_cloud_diag(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    with _log_decode("decode_gfs_cloud_diag", file_path):
        from weatherbrief.fetch.grib.decode import decode_cloud_diag_per_point
        grib_bytes = Path(file_path).read_bytes()
        return decode_cloud_diag_per_point(grib_bytes, latitudes, longitudes)


def decode_gfs_sounding(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """GRIB-primary GFS sounding blob → per-point columns (#913)."""
    with _log_decode("decode_gfs_sounding", file_path):
        from weatherbrief.fetch.grib.decode import decode_gfs_sounding_per_point
        return decode_gfs_sounding_per_point(Path(file_path), latitudes, longitudes)


def decode_gfs_surface(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """GRIB-primary GFS surface blob → per-point raw values (#913)."""
    with _log_decode("decode_gfs_surface", file_path):
        from weatherbrief.fetch.grib.decode import decode_gfs_surface_per_point
        return decode_gfs_surface_per_point(Path(file_path), latitudes, longitudes)


def decode_arome_pressure(
    file_path: str,
    fhours: list[int],
    latitudes: list[float],
    longitudes: list[float],
    levels: list[int] | None = None,
) -> dict:
    """Decode one AROME IP1 or IP2 package group for the given hours (#529, #940)."""
    with _log_decode("decode_arome_pressure", file_path):
        from weatherbrief.fetch.grib.decode import decode_arome_pressure_per_point
        return decode_arome_pressure_per_point(
            Path(file_path), fhours, latitudes, longitudes, levels,
        )


def decode_arome_surface(
    file_path: str,
    fhours: list[int],
    latitudes: list[float],
    longitudes: list[float],
) -> dict:
    """Decode one AROME SP1 or SP2 package group for the given hours (#940)."""
    with _log_decode("decode_arome_surface", file_path):
        from weatherbrief.fetch.grib.decode import decode_arome_surface_per_point
        return decode_arome_surface_per_point(
            Path(file_path), fhours, latitudes, longitudes,
        )


def decode_hrrr_pressure(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """Read HRRR sounding bytes from cache and decode per-point (#457)."""
    with _log_decode("decode_hrrr_pressure", file_path):
        from weatherbrief.fetch.grib.decode import decode_hrrr_pressure_per_point
        return decode_hrrr_pressure_per_point(Path(file_path), latitudes, longitudes)


def decode_hrrr_cloud_diag(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    with _log_decode("decode_hrrr_cloud_diag", file_path):
        from weatherbrief.fetch.grib.decode import decode_hrrr_cloud_diag_per_point
        return decode_hrrr_cloud_diag_per_point(Path(file_path), latitudes, longitudes)


def decode_icon_chunked(
    var_paths: dict[str, list[str]],
    latitudes: list[float],
    longitudes: list[float],
) -> tuple[list[dict[int, dict[str, float]]], list[dict[str, float]]]:
    """Read ICON per-variable bytes from cache and decode chunked.

    Reading the bytes inside the worker keeps the parent process from
    holding ~70 MB × 8 vars = ~560 MB per fhour — that was the dominant
    parent-RSS contributor before this change.

    ``var_paths`` maps each variable to a LIST of cache-file paths, which are
    concatenated into that variable's GRIB2 byte stream. A whole-column blob
    (ICON-EU, or a legacy ICON-D2 hit) is a one-element list; the per-level
    cache (ICON-D2, #469) is one path per model level. cfgrib indexes messages
    by their level coordinate, so concatenation order is irrelevant. An
    ICON-EU variable converted on write (#705) is a one-element list holding
    its ``.zarr`` store, read tile by tile instead of unpacked.
    """
    # ICON takes a dict of var→paths; log the first var's first file as a rep.
    fn_label = "decode_icon_chunked"
    rep_path = ""
    if var_paths:
        first_var = next(iter(var_paths))
        fn_label = f"decode_icon_chunked[{first_var}+{len(var_paths)-1}]"
        first_paths = var_paths[first_var]
        rep_path = first_paths[0] if first_paths else ""
    with _log_decode(fn_label, rep_path):
        from weatherbrief.fetch.grib.decode import decode_icon_eu_per_point_chunked
        var_bytes = {
            var: _icon_var_source(paths) for var, paths in var_paths.items()
        }
        return decode_icon_eu_per_point_chunked(var_bytes, latitudes, longitudes)


def decode_icon_chunked_corridor(
    var_paths: dict[str, list[str]],
    latitudes: list[float],
    longitudes: list[float],
    corridor_latitudes: list[float],
    corridor_longitudes: list[float],
    samples_per_point: int,
):
    """``decode_icon_chunked`` plus the corridor cloud stats (#1131).

    Returns ``(decoded, clc_layers, stats)``.
    """
    fn_label = f"decode_icon_chunked_corridor[{len(var_paths)}]"
    rep_path = ""
    if var_paths:
        first_paths = var_paths[next(iter(var_paths))]
        rep_path = first_paths[0] if first_paths else ""
    with _log_decode(fn_label, rep_path):
        from weatherbrief.fetch.grib.decode import decode_icon_eu_per_point_chunked_corridor

        var_bytes = {
            var: _icon_var_source(paths) for var, paths in var_paths.items()
        }
        decoded, clc_layers, corridor = decode_icon_eu_per_point_chunked_corridor(
            var_bytes, latitudes, longitudes,
            corridor_latitudes, corridor_longitudes,
        )
        return decoded, clc_layers, _reduce_corridor(corridor, samples_per_point)


def _icon_var_source(paths: list[str]) -> bytes | Path:
    """One variable's input: a zarr store path (#705) or the GRIB bytes.

    A one-element GRIB path whose file has gone, with its zarr store now
    beside it, is the convert-on-write race: the parent listed the GRIB just
    before a concurrent writer finished converting it and deleted it. Read
    the store instead of losing the variable (and with it the hour).
    """
    from weatherbrief.fetch.grib.icon_zarr import is_store_path, store_name

    # Only a one-element list can be a converted blob: per-level lists
    # (ICON-D2) are never converted, so they read GRIB bytes as before.
    if len(paths) == 1:
        p = Path(paths[0])
        if is_store_path(p):
            return p
        # Try the read rather than checking exists() first: a queued
        # conversion's done-callback can delete the GRIB at any moment,
        # including between a check and the read.
        try:
            return p.read_bytes()
        except FileNotFoundError:
            store = p.with_name(store_name(p.name))
            if (store / "zarr.json").exists():
                return store
            raise
    return b"".join(Path(p).read_bytes() for p in paths)


def convert_icon_zarr(grib_path: str, store_path: str) -> bool:
    """Convert one cached ICON-EU model-level blob to a zarr store (#705)."""
    with _log_decode("convert_icon_zarr", grib_path):
        from weatherbrief.fetch.grib.icon_zarr import convert_grib_to_store
        return convert_grib_to_store(grib_path, store_path)


def decode_icon_legacy(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    with _log_decode("decode_icon_legacy", file_path):
        from weatherbrief.fetch.grib.decode import decode_icon_eu_per_point
        grib_bytes = Path(file_path).read_bytes()
        return decode_icon_eu_per_point(grib_bytes, latitudes, longitudes)


def decode_icon_cloud_diag(
    file_path: str,
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    with _log_decode("decode_icon_cloud_diag", file_path):
        from weatherbrief.fetch.grib.decode import decode_icon_eu_cloud_diag_per_point
        grib_bytes = Path(file_path).read_bytes()
        return decode_icon_eu_cloud_diag_per_point(grib_bytes, latitudes, longitudes)


def decode_icon_surface(
    var_paths: dict[str, str],
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[str, float]]:
    """ICON per-variable surface files → per-point raw values (#912)."""
    rep_path = next(iter(var_paths.values()), "")
    with _log_decode(f"decode_icon_surface[{len(var_paths)}v]", rep_path):
        from weatherbrief.fetch.grib.decode import decode_icon_surface_per_point
        return decode_icon_surface_per_point(
            {var: Path(p) for var, p in var_paths.items()}, latitudes, longitudes,
        )


def decode_icon_pressure(
    level_paths: dict[int, dict[str, str]],
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict[int, dict[str, float]]]:
    """ICON per-(level, variable) pressure-level files → per-point raw levels (#914)."""
    n_files = sum(len(v) for v in level_paths.values())
    rep_path = next(
        (p for v in level_paths.values() for p in v.values()), "",
    )
    with _log_decode(f"decode_icon_pressure[{n_files}f]", rep_path):
        from weatherbrief.fetch.grib.decode import decode_icon_pressure_per_point
        return decode_icon_pressure_per_point(
            {
                int(level): {var: Path(p) for var, p in var_paths.items()}
                for level, var_paths in level_paths.items()
            },
            latitudes, longitudes,
        )


def decode_icon_d2_explicit_conv(
    var_paths: dict[str, str],
    latitudes: list[float],
    longitudes: list[float],
) -> list[dict]:
    """Read per-variable ICON-D2 explicit-convection bytes and decode corridor extrema (#462)."""
    fn_label = "decode_icon_d2_explicit_conv"
    rep_path = next(iter(var_paths.values()), "")
    if var_paths:
        fn_label = f"decode_icon_d2_explicit_conv[{len(var_paths)}v]"
    with _log_decode(fn_label, rep_path):
        from weatherbrief.fetch.grib.decode import (
            decode_icon_d2_explicit_conv_per_point,
        )
        var_bytes = {var: Path(p).read_bytes() for var, p in var_paths.items()}
        return decode_icon_d2_explicit_conv_per_point(var_bytes, latitudes, longitudes)


def analyze_sounding_batch(items: list[dict]) -> list[dict]:
    """Lite sounding analysis for a batch of serialised profiles (#448 PR B).

    The first non-decode entry point: the standalone forecast cycle ships
    ~50–100 profiles per job (plain dicts — levels + surface fields + model
    key) and gets back the snapshot scalar fields per profile. Pure and
    idempotent, so the dispatcher may retry it freely. MetPy imports lazily
    on the first batch a worker sees (~1–2 s once per worker); not added to
    ``_worker_init`` so the web app's decode pool doesn't pay it.
    """
    pid = os.getpid()
    start = _time.perf_counter()
    from weatherbrief.analysis.sounding.snapshot_fields import (
        analyze_sounding_batch_items,
    )
    results = analyze_sounding_batch_items(items)
    logger.info(
        "analyze_sounding_batch: %d profiles dur=%.1fms pid=%d",
        len(items), (_time.perf_counter() - start) * 1000, pid,
    )
    return results


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------
#
# These are only used by tests/test_grib_pool.py, but they live here (not in
# the test module) because spawn-mode workers re-import the function's home
# module by name — and pytest test modules aren't always importable from a
# fresh interpreter.


def _test_echo(payload, sleep: float = 0.0, raise_exc: str | None = None):
    import time as _t
    if raise_exc is not None:
        raise RuntimeError(raise_exc)
    if sleep > 0:
        _t.sleep(sleep)
    return payload


def _test_busy_loop(seconds: float) -> tuple[float, float, int]:
    """CPU-bound loop — used to verify workers actually run in parallel.

    Returns its wall-clock ``(start, end)`` and the worker's pid, so a test can
    check which workers ran the jobs and that they overlapped — load-independent
    evidence, unlike a total-elapsed bound, which a busy machine (xdist on 4
    vCPUs) blows.
    """
    import os as _os
    import time as _t
    start = _t.time()
    end = _t.perf_counter() + seconds
    while _t.perf_counter() < end:
        pass
    return start, _t.time(), _os.getpid()


def _test_crash() -> None:
    import os
    import signal
    os.kill(os.getpid(), signal.SIGKILL)


def _test_pid() -> int:
    """Return the worker process PID — used to verify worker recycling."""
    import os
    return os.getpid()


def _test_hang(seconds: float = 60.0) -> None:
    """Sleep for *seconds* — used to verify the dispatcher's timeout path.

    A real cfgrib/ECCODES deadlock would be uninterruptible from outside;
    sleep is a close-enough analogue for testing that ``future.result(timeout=)``
    fires and the recovery path runs.
    """
    import time as _t
    _t.sleep(seconds)
