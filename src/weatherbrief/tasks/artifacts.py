"""Shared pack_dir I/O for pipeline task artifacts.

Each save function writes artifacts to a flat pack directory.
Each load function reads and validates artifacts back into Pydantic models.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import orjson

from weatherbrief.models import (
    Diagnostic,
    ElevationProfile,
    RouteAdvisoriesManifest,
    RouteAnalysesManifest,
    RouteCrossSection,
    RouteFrontsManifest,
    RoutePoint,
)

logger = logging.getLogger(__name__)


def _loads(raw: bytes) -> dict | list:
    """Parse a (possibly large) JSON artifact, orjson first (#704).

    ``cross_section.json`` runs to ~80 MB on long routes and is re-read for
    the sounding sidecar and by every from-disk recompute; orjson parses it
    ~3x faster than the stdlib. orjson rejects the non-standard ``NaN`` /
    ``Infinity`` tokens that ``json.dumps`` writes for non-finite floats, so
    such a file falls back to ``json.loads`` and reads back exactly as before.

    Only the read side moved: ``orjson.dumps`` would write ``null`` for a NaN
    the stdlib writes as ``NaN``, which reloads as ``None`` rather than a
    float — a silent change to what downstream code sees.
    """
    try:
        return orjson.loads(raw)
    except orjson.JSONDecodeError:
        return json.loads(raw)


# ---------------------------------------------------------------------------
# Save helpers
# ---------------------------------------------------------------------------

def save_fetch_artifacts(
    pack_dir: Path,
    cross_sections: list[RouteCrossSection],
    elevation_profile: ElevationProfile | None,
    route_points: list[RoutePoint],
    *,
    models_fetched: list[str] | None = None,
    models_failed: dict[str, str] | None = None,
    diagnostics: list[Diagnostic] | None = None,
    fetch_facts: dict | None = None,
) -> None:
    """Persist fetch-stage artifacts to *pack_dir*.

    Writes ``fetch_meta.json`` with the fetch-stage diagnostics. The pipeline
    rewrites this file at the end of execute_briefing with the full merged
    set (digest/gramet/skewt diagnostics included) via :func:`write_pack_meta`.
    """
    pack_dir.mkdir(parents=True, exist_ok=True)

    if cross_sections:
        cs_path = pack_dir / "cross_section.json"
        # Compact JSON — this file is large (multi-MB) and machine-read only
        cs_data = [cs.model_dump(mode="json") for cs in cross_sections]
        cs_path.write_text(json.dumps({"cross_sections": cs_data}))

    if elevation_profile:
        ep_path = pack_dir / "elevation_profile.json"
        ep_path.write_text(elevation_profile.model_dump_json(indent=2))

    if route_points:
        rp_path = pack_dir / "route_points.json"
        rp_data = [rp.model_dump(mode="json") for rp in route_points]
        rp_path.write_text(json.dumps(rp_data, indent=2))

    write_pack_meta(
        pack_dir,
        models_fetched=models_fetched or [],
        models_failed=models_failed or {},
        diagnostics=diagnostics or [],
        fetch_facts=fetch_facts,
    )


def write_pack_meta(
    pack_dir: Path,
    *,
    models_fetched: list[str],
    diagnostics: list[Diagnostic],
    models_failed: dict[str, str] | None = None,
    fetched_at: datetime | None = None,
    fetch_facts: dict | None = None,
) -> None:
    """Write or rewrite ``fetch_meta.json`` with the given diagnostics.

    Called once by ``save_fetch_artifacts`` after fetch completes, then again
    by the pipeline at end-of-run with diagnostics merged across all stages.
    Keeping the file name stable avoids consumer churn — its contents are
    additive, not breaking.

    ``fetch_facts`` (#912) records what the fetch stage did with GRIB and
    Open-Meteo, for the GRIB-primary checks (``scripts/compare_pack_surface_openmeteo.py``,
    the leak check). Only the fetch stage knows it: a rewrite that passes None
    keeps the value already on disk.
    """
    meta_path = pack_dir / "fetch_meta.json"
    if fetch_facts is None and meta_path.exists():
        try:
            fetch_facts = json.loads(meta_path.read_text()).get("fetch_facts")
        except (ValueError, OSError):
            fetch_facts = None
    meta = {
        "fetched_at": (fetched_at or datetime.now(timezone.utc)).isoformat(),
        "models_fetched": models_fetched,
        # model → reason for requested models whose fetch failed (#835).
        # Absent in packs written before it; readers default to {}.
        "models_failed": models_failed or {},
        "diagnostics": [d.model_dump(mode="json") for d in diagnostics],
    }
    if fetch_facts is not None:
        meta["fetch_facts"] = fetch_facts
    meta_path.write_text(json.dumps(meta, indent=2))


def save_analysis_artifacts(
    pack_dir: Path,
    snapshot,  # ForecastSnapshot
    route_analyses_manifest: RouteAnalysesManifest | None,
) -> None:
    """Persist analysis-stage artifacts to *pack_dir*.

    Writes two files:
    - **briefing.json** — route, analyses, observations, metadata (no forecasts)
    - **forecasts.json** — route, metadata, raw forecasts (no analyses)
    """
    pack_dir.mkdir(parents=True, exist_ok=True)

    # briefing.json: everything except cross_sections and forecasts
    briefing_path = pack_dir / "briefing.json"
    briefing_path.write_text(
        snapshot.model_dump_json(
            indent=2, exclude={"cross_sections", "forecasts"},
        )
    )

    # forecasts.json: route + metadata + forecasts only (compact — large file)
    forecasts_path = pack_dir / "forecasts.json"
    forecasts_path.write_text(
        snapshot.model_dump_json(
            include={"route", "target_date", "fetch_date", "days_out", "forecasts"},
        )
    )

    if route_analyses_manifest:
        save_route_analyses(pack_dir, route_analyses_manifest)


def save_route_analyses(
    pack_dir: Path,
    manifest: RouteAnalysesManifest,
    *,
    sidecar: bool = True,
) -> Path:
    """Write ``route_analyses.json`` (+ its sounding sidecar) to *pack_dir*.

    Split out of :func:`save_analysis_artifacts` so a caller that recomputed the
    analyses on their own — the eval workbench's deep re-run — can persist them
    the same way the pipeline does, instead of holding a manifest in memory
    while the next stage re-reads the OLD file off disk (#578).

    ``sidecar=False`` skips ``sounding_profiles.json.gz``. It is a viewer
    convenience (issue #188), not an input to analysis or advisories, so a
    throwaway pack that will only be re-graded need not pay for it.

    Returns the path written.
    """
    pack_dir.mkdir(parents=True, exist_ok=True)
    ra_path = pack_dir / "route_analyses.json"
    # Compact JSON — large file with per-point sounding data
    ra_path.write_text(
        manifest.model_dump_json(
            exclude={"analyses": {"__all__": {"sounding": {"__all__": {
                "derived_levels",
            }}}}},
        )
    )

    # Sounding-profile sidecar: shaped profiles for every (point, model),
    # built from the FULL in-memory manifest (derived_levels intact, before
    # the strip above) plus cross_section.json (already on disk from
    # save_fetch_artifacts). No added MetPy recompute. Endpoints read this
    # instead of recomputing, killing the multi-second offline-pack
    # "Preparing…" stall (issue #188). The online viewer never loads it.
    if sidecar:
        _write_sounding_sidecar(pack_dir, manifest)
        _write_inspector_sidecar(pack_dir, manifest)
    else:
        # The inspector rows are read before route_analyses.json and cached on
        # first build: a sidecar from the previous analyses would be served
        # as-is, so drop it and let the next read rebuild from the new file.
        from weatherbrief.storage.inspector_rows import SIDECAR_FILENAME

        (pack_dir / SIDECAR_FILENAME).unlink(missing_ok=True)
    return ra_path


def _write_inspector_sidecar(pack_dir: Path, manifest: RouteAnalysesManifest) -> None:
    """Write ``inspector_rows.json.gz`` (#963). Best-effort, like the sounding sidecar.

    Readers rebuild it from ``route_analyses.json`` when it is absent.
    """
    try:
        from weatherbrief.storage.inspector_rows import write_inspector_sidecar

        el_path = pack_dir / "elevation_profile.json"
        elevation = _loads(el_path.read_bytes()) if el_path.exists() else None
        write_inspector_sidecar(pack_dir, manifest.model_dump(mode="json"), elevation)
    except Exception:
        logger.warning("Failed to write inspector sidecar to %s", pack_dir, exc_info=True)


def _write_sounding_sidecar(pack_dir: Path, manifest: RouteAnalysesManifest) -> None:
    """Build and write ``sounding_profiles.json.gz`` from the in-memory manifest.

    Best-effort: a failure here must never fail the refresh — the endpoints
    transparently fall back to on-the-fly recompute when the sidecar is absent.
    """
    cs_path = pack_dir / "cross_section.json"
    if not cs_path.exists():
        return
    try:
        from weatherbrief.storage.sounding_profiles import write_sounding_sidecar

        # Dump WITHOUT the derived_levels exclude so _build_sounding_profile
        # finds them present and does not recompute. mode="json" yields a dict
        # with JSON-compatible types (datetime → ISO string) and skips the lossy
        # serialise-then-parse float round-trip.
        ra_full = manifest.model_dump(mode="json")
        cs_data = _loads(cs_path.read_bytes())
        count = write_sounding_sidecar(pack_dir, ra_full, cs_data)
        logger.debug("Wrote sounding sidecar with %d profiles to %s", count, pack_dir)
    except Exception:
        logger.warning("Failed to write sounding sidecar to %s", pack_dir, exc_info=True)


def save_advisory_artifacts(
    pack_dir: Path,
    manifest: RouteAdvisoriesManifest,
) -> None:
    """Persist advisory-stage artifacts to *pack_dir*."""
    pack_dir.mkdir(parents=True, exist_ok=True)
    adv_path = pack_dir / "route_advisories.json"
    adv_path.write_text(manifest.model_dump_json(indent=2))
    # The debrief recap's forecast row (#711): a few KB, read on each click
    # of the pack picker instead of the full manifest.
    from weatherbrief.tasks.live_recap import write_forecast_lane

    write_forecast_lane(pack_dir, manifest)


def save_altitude_table_artifacts(
    pack_dir: Path,
    table: "AltitudeTableResult",
) -> None:
    """Persist the precomputed altitude advisory table to *pack_dir*.

    Written at refresh from the in-memory advisory inputs (see
    ``run_advisories``) so the lever + digest can index into it without a
    re-fetch. Old packs simply lack the file — loaders return ``None``.

    ``save_advisory_artifacts`` always runs first in ``run_advisories`` and
    creates *pack_dir*, so no ``mkdir`` is needed here.
    """
    (pack_dir / "altitude_table.json").write_text(table.model_dump_json(indent=2))


def load_altitude_table(pack_dir: Path) -> "AltitudeTableResult | None":
    """Load the precomputed altitude table, returning *None* if missing."""
    from weatherbrief.models import AltitudeTableResult

    at_path = pack_dir / "altitude_table.json"
    if not at_path.exists():
        return None
    try:
        return AltitudeTableResult.model_validate_json(at_path.read_text())
    except Exception:
        logger.warning("Failed to load altitude_table.json from %s", pack_dir, exc_info=True)
        return None


def save_front_artifacts(
    pack_dir: Path,
    manifest: "RouteFrontsManifest",
    *,
    filename: str = "route_fronts.json",
) -> None:
    """Persist the front-detection artifact to *pack_dir*.

    ``filename`` defaults to the primary ``route_fronts.json``; the alt-departure
    re-run writes ``route_fronts_alt.json`` (fronts re-sampled at the alt ETAs).
    """
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / filename).write_text(manifest.model_dump_json(indent=2))


def load_route_fronts(
    pack_dir: Path, *, filename: str = "route_fronts.json",
) -> "RouteFrontsManifest | None":
    """Load a front-detection manifest, returning *None* if missing or unreadable.

    An unloadable artifact degrades to "no fronts" (same as the pref being off)
    rather than raising. The caller in ``run_advisories`` loads this *inside* the
    try block that wraps the whole advisory stage, so a raise here silently cost
    the pack all 16 advisories — a broken experimental overlay must never take
    down icing, convective and the rest with it. Matches ``load_altitude_table``.
    """
    from weatherbrief.models import RouteFrontsManifest

    fr_path = pack_dir / filename
    if not fr_path.exists():
        return None
    try:
        return RouteFrontsManifest.model_validate_json(fr_path.read_text())
    except Exception:
        logger.warning("Failed to load %s from %s", filename, pack_dir, exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Load helpers
# ---------------------------------------------------------------------------

def _read_json_or_gz(base: Path) -> dict | list | None:
    """Read ``base`` (plain JSON) or its gzipped sibling ``base.gz``.

    Lets a stored artifact be transparently gzipped to save space (used by the
    eval corpus to commit ``cross_section.json.gz``) without changing readers.
    Prefers the plain file when both exist. Returns None if neither does.
    """
    if base.exists():
        return _loads(base.read_bytes())
    gz = Path(str(base) + ".gz")
    if gz.exists():
        import gzip

        return _loads(gzip.decompress(gz.read_bytes()))
    return None


def load_cross_sections(pack_dir: Path) -> list[RouteCrossSection]:
    """Load cross-sections from ``cross_section.json`` (or ``.json.gz``)."""
    data = _read_json_or_gz(pack_dir / "cross_section.json")
    if not data:
        return []
    return [
        RouteCrossSection.model_validate(item)
        for item in data.get("cross_sections", [])
    ]


def save_time_options(pack_dir: Path, scan: "TimeWindowScan") -> None:
    """Persist the timing-scenario scan as ``time_options.json`` (decision G:
    this is the only artifact the scan writes — extended enrichment stays
    ephemeral, published pack artifacts are never mutated)."""
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "time_options.json").write_text(scan.model_dump_json(indent=2))


def load_time_options(pack_dir: Path) -> "TimeWindowScan | None":
    """Load the timing-scenario scan, returning *None* if absent/corrupt."""
    from weatherbrief.models import TimeWindowScan

    path = pack_dir / "time_options.json"
    if not path.exists():
        return None
    try:
        return TimeWindowScan.model_validate_json(path.read_text())
    except Exception:
        logger.warning("Failed to load time_options.json from %s", pack_dir, exc_info=True)
        return None


def save_time_scan_status(pack_dir: Path, status: "TimeScanStatus") -> None:
    """Persist the small ``time_scan_status.json`` sidecar the polling
    endpoint reads while the scan is pending/running."""
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "time_scan_status.json").write_text(status.model_dump_json())


def load_time_scan_status(pack_dir: Path) -> "TimeScanStatus | None":
    """Load the scan status sidecar, returning *None* if absent/corrupt."""
    from weatherbrief.models import TimeScanStatus

    path = pack_dir / "time_scan_status.json"
    if not path.exists():
        return None
    try:
        return TimeScanStatus.model_validate_json(path.read_text())
    except Exception:
        logger.warning("Failed to load time_scan_status.json from %s", pack_dir, exc_info=True)
        return None


def load_elevation_profile(pack_dir: Path) -> ElevationProfile | None:
    """Load elevation profile, returning *None* if missing."""
    ep_path = pack_dir / "elevation_profile.json"
    if not ep_path.exists():
        return None
    return ElevationProfile.model_validate_json(ep_path.read_text())


def load_route_points(pack_dir: Path) -> list[RoutePoint] | None:
    """Load route points, returning *None* if missing."""
    rp_path = pack_dir / "route_points.json"
    if not rp_path.exists():
        return None
    data = json.loads(rp_path.read_text())
    return [RoutePoint.model_validate(item) for item in data]


def load_route_analyses(pack_dir: Path) -> RouteAnalysesManifest:
    """Load route analyses manifest.  Raises if file is missing."""
    ra_path = pack_dir / "route_analyses.json"
    return RouteAnalysesManifest.model_validate_json(ra_path.read_text())


def load_fetch_meta(pack_dir: Path) -> dict | None:
    """Load fetch metadata, returning *None* if missing."""
    meta_path = pack_dir / "fetch_meta.json"
    if not meta_path.exists():
        return None
    return json.loads(meta_path.read_text())


def _load_json_with_fallback(
    pack_dir: Path, name: str, fallback: str = "snapshot.json",
) -> dict | None:
    """Load a JSON file, falling back to snapshot.json for old packs."""
    path = pack_dir / name
    if path.exists():
        return json.loads(path.read_text())
    fb_path = pack_dir / fallback
    if fb_path.exists():
        return json.loads(fb_path.read_text())
    return None


def load_briefing(pack_dir: Path) -> dict | None:
    """Load briefing.json (route + analyses + observations), fallback to snapshot.json."""
    return _load_json_with_fallback(pack_dir, "briefing.json")


def load_forecasts(pack_dir: Path) -> dict | None:
    """Load forecasts.json (route + metadata + raw forecasts), fallback to snapshot.json."""
    return _load_json_with_fallback(pack_dir, "forecasts.json")


def parse_target_time(snapshot_data: dict) -> datetime:
    """Extract the flight target datetime from snapshot/briefing JSON.

    Returns a timezone-aware UTC datetime.  Old packs that stored naive
    timestamps are promoted to aware UTC so comparisons against both old
    (naive ``HourlyForecast.time``) and new (aware) data work correctly.
    """
    # Prefer departure_time (new packs)
    dt_str = snapshot_data.get("departure_time")
    if dt_str:
        dt = datetime.fromisoformat(dt_str)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    # Fallback: first analysis target_time
    analyses = snapshot_data.get("analyses", [])
    if analyses and "target_time" in analyses[0]:
        dt = datetime.fromisoformat(analyses[0]["target_time"])
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    target_date = snapshot_data.get("target_date", "")
    year, month, day = (int(x) for x in target_date.split("-"))
    return datetime(year, month, day, 9, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Alt advisory artifacts
# ---------------------------------------------------------------------------

def save_alt_advisory_artifacts(
    pack_dir: Path,
    manifest: RouteAdvisoriesManifest,
) -> None:
    """Persist alt-departure advisory artifacts to *pack_dir*."""
    pack_dir.mkdir(parents=True, exist_ok=True)
    adv_path = pack_dir / "route_advisories_alt.json"
    adv_path.write_text(manifest.model_dump_json(indent=2))


def load_alt_advisory_artifacts(pack_dir: Path) -> RouteAdvisoriesManifest | None:
    """Load alt-departure advisories, returning *None* if missing."""
    adv_path = pack_dir / "route_advisories_alt.json"
    if not adv_path.exists():
        return None
    return RouteAdvisoriesManifest.model_validate_json(adv_path.read_text())
