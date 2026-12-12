"""3D atmosphere snapshot endpoints (#1071).

    GET /api/atmos3d/manifest?model=ecmwf   (or icon, #1077)
        → complete runs on disk, newest first, each with its steps
    GET /api/atmos3d/step?model=ecmwf&init=…&hour=…
        → the ``fHHH.a3d`` bytes of one step (application/octet-stream)

Same auth as the Synoptic tab (``hewson_map._synoptic_auth``). A run is
immutable once its manifest exists (ingest never replaces a run that has one),
so steps are cached ``private, immutable`` and streamed from disk.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from weatherbrief.api.hewson_map import _synoptic_auth
from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.build import (
    MANIFEST_NAME,
    init_to_iso_z,
    list_runs,
    resolve_output_dir,
    run_dir,
    step_name,
)

router = APIRouter(prefix="/atmos3d", tags=["atmos3d"])

MODELS = frame.MODELS


def _check_model(model: str) -> None:
    if model not in MODELS:
        raise HTTPException(status_code=400, detail=f"model must be one of {MODELS}")


@router.get("/manifest")
def get_manifest(
    model: str = Query(frame.MODEL),
    _user_id: str = Depends(_synoptic_auth),
):
    _check_model(model)
    return {"model": model, "runs": list_runs(model=model)}


@router.get("/step")
def get_step(
    model: str = Query(frame.MODEL),
    init: str = Query(..., description="ISO 8601 with Z, e.g. 2026-12-12T00:00:00Z"),
    hour: int = Query(..., ge=0, le=384),
    _user_id: str = Depends(_synoptic_auth),
):
    _check_model(model)
    from datetime import datetime, timezone

    try:
        dt = datetime.fromisoformat(init.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="init must be ISO 8601 with Z") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    root = resolve_output_dir().resolve()
    d = run_dir(dt, model=model)
    path = d / step_name(hour)
    # Resolve and check containment: a symlink planted in the tree is refused.
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise HTTPException(status_code=400, detail="invalid path")
    if not (d / MANIFEST_NAME).is_file() or not path.is_file():
        raise HTTPException(
            status_code=404, detail=f"No 3D step for {model} {init_to_iso_z(dt)} +{hour} h",
        )
    return FileResponse(
        path,
        media_type="application/octet-stream",
        headers={"Cache-Control": "private, max-age=86400, immutable"},
    )
