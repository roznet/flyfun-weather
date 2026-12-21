"""Flight-independent surface-chart endpoints for the Synoptic Forecast map.

The maps page is flight-independent, but the existing chart endpoints are
flight-scoped (``/packs/{ts}/dwd-chart/...``). These endpoints serve the same
shared cache keyed by ``(run_cycle, chart_id)`` for the *latest* cycle, so the
Synoptic Forecast tab can use a DWD or Met Office chart as the basemap under
the Hewson gridded overlay + front polylines.

  GET /api/synoptic-charts/manifest
      → the sources the caller may see (DWD always; Met Office gated), each
        with its latest cycle, issuance, attribution, and per-chart metadata
        (offset, chart_type, native size, valid time).

  GET /api/synoptic-charts/{source}/{run_cycle}/{chart_id}[?w=1600]
      → the chart bytes (immutable cache). ``?w=`` serves the downscaled copy
        of a chart whose manifest entry carries ``small_width`` (DWD analysis).

  GET /api/synoptic-charts/{source}/fronts
      → the charts DWD or the Met Office drew fronts on, one per valid time and run
  GET /api/synoptic-charts/{source}/{run_cycle}/{chart_id}/fronts
      → the fronts traced from that chart, as GeoJSON
        (:mod:`weatherbrief.fetch.chart_fronts`)

Auth mirrors the Hewson map endpoints: any authenticated user. The Synoptic
Forecast tab is hidden client-side unless the user enables it; Met Office is
additionally admin-gated until ``METOFFICE_CHARTS_PUBLIC=1``.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from flyfun_common.db import current_user_id, get_db
from weatherbrief.api._chart_serving import (
    RUN_CYCLE_RE,
    SOURCES,
    ChartSourceSpec,
    build_source_manifest,
    get_source_or_404,
    served_chart_fronts,
    serve_chart_bytes,
    serve_small_dwd_analysis,
    source_allowed,
)
from weatherbrief import paths
from weatherbrief.fetch import chart_fronts, metoffice_charts

router = APIRouter(prefix="/synoptic-charts", tags=["synoptic-charts"])


def _data_dir() -> Path:
    return paths.data_dir()


@router.get("/manifest")
def get_manifest(
    request: Request,
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """List the chart sources the caller may use as a synoptic basemap.

    Only sources the caller is allowed to see are included (Met Office is
    omitted for non-admins until the public flag is set), and only sources with
    at least one cached chart in their latest cycle.
    """
    data_dir = _data_dir()
    sources = []
    for spec in SOURCES.values():
        if not source_allowed(spec, request, db):
            continue
        manifest = build_source_manifest(data_dir, spec)
        if manifest is not None:
            sources.append(manifest)
    return {"sources": sources}


def _front_source(source: str, request: Request, db: Session) -> ChartSourceSpec:
    """The source's spec if its fronts are traced and the caller may see its charts.

    Lines traced from a chart are a redrawing of it, so they take the chart's own
    gate: Met Office is admin-only until permission (``METOFFICE_CHARTS_PUBLIC``).
    Always 404, so a non-admin can't tell a gated source from an unknown one.
    """
    spec = SOURCES.get(source)
    if spec is None or source not in chart_fronts.SOURCES or not source_allowed(spec, request, db):
        raise HTTPException(status_code=404, detail="Unknown chart source")
    return spec


@router.get("/{source}/fronts")
def get_front_times(
    source: str,
    request: Request,
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Charts with the source's fronts: valid time oldest first, then newest run first."""
    spec = _front_source(source, request, db)
    return {
        "label": spec.label,
        "attribution_html": spec.attribution_html,
        "admin_only": spec.admin_gated and not metoffice_charts.public_enabled(),
        "times": chart_fronts.front_times(_data_dir(), source),
    }


@router.get("/{source}/{run_cycle}/{chart_id}/fronts")
def get_fronts(
    source: str,
    run_cycle: str,
    chart_id: str,
    request: Request,
    response: Response,
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Fronts traced from one chart, as GeoJSON."""
    spec = _front_source(source, request, db)
    if chart_id not in spec.module.CHART_IDS:
        raise HTTPException(status_code=400, detail="Invalid chart id")
    if not RUN_CYCLE_RE.match(run_cycle):
        raise HTTPException(status_code=400, detail="Invalid run cycle")
    fronts = served_chart_fronts(_data_dir(), source, run_cycle, chart_id)
    if fronts is None:
        raise HTTPException(status_code=410, detail="Chart not available")
    # Private: a gated source must not sit in a shared cache. Not immutable: a
    # forecast chart can be replaced within a cycle.
    response.headers["Cache-Control"] = "private, max-age=600"
    return fronts


@router.get("/{source}/{run_cycle}/{chart_id}")
def get_chart(
    source: str,
    run_cycle: str,
    chart_id: str,
    request: Request,
    w: int | None = Query(None, description="Downscaled width; only the DWD analysis at 1600"),
    _user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Serve chart bytes from the shared cache (immutable)."""
    spec = get_source_or_404(source)
    if not source_allowed(spec, request, db):
        # 404 (not 403) so a non-admin can't probe which sources exist.
        raise HTTPException(status_code=404, detail="Unknown chart source")
    if w is not None:
        if spec.slug != "dwd":
            raise HTTPException(status_code=400, detail="Only the analysis has a downscaled copy")
        return serve_small_dwd_analysis(_data_dir(), run_cycle, chart_id, w)
    return serve_chart_bytes(_data_dir(), spec, run_cycle, chart_id)
