"""3D atmosphere snapshot endpoints (#1071).

    GET /api/atmos3d/manifest?model=ecmwf   (or icon, #1077)
        → complete runs on disk, newest first, each with its steps
    GET /api/atmos3d/step?model=ecmwf&init=…&hour=…
        → the ``fHHH.a3d`` bytes of one step (application/octet-stream)
    GET /api/atmos3d/terrain?model=ecmwf
        → the model ground of the newest run on the Europe lattice, for the 2D
          "Model relief" basemap (#1080), ~30 KB of JSON instead of a step

Same auth as the Synoptic tab (``hewson_map._synoptic_auth``). A run is
immutable once its manifest exists (ingest never replaces a run that has one),
so steps are cached ``private, immutable`` and streamed from disk.
"""

from __future__ import annotations

import base64
import threading
import time

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from weatherbrief.api.hewson_map import _synoptic_auth
from weatherbrief.atmos3d import frame
from weatherbrief.atmos3d.build import (
    MANIFEST_NAME,
    parse_iso_z,
    init_to_iso_z,
    list_runs,
    resolve_output_dir,
    run_dir,
    step_name,
)
from weatherbrief.atmos3d.encode import A3DFormatError, decode_step

router = APIRouter(prefix="/atmos3d", tags=["atmos3d"])

MODELS = frame.MODELS


#: A flight is covered when a served run has a step this close to departure
#: (the step the 3D view would open on, #1089).
COVER_WINDOW_S = 1.5 * 3600
#: What the clients show beside a greyed-out 3D button. Retention depends on
#: the disk budget (``WB_ATMOS3D_KEEP_GB``, #1113), so no fixed number of days.
NOT_KEPT_NOTE = "3D weather around this flight's departure is no longer kept."
NOT_YET_NOTE = "3D weather does not reach this flight's departure yet."
#: Only app versions from before #1142 see this one: an older kept run covers
#: the flight, but they open the route view on the newest run only.
UPDATE_APP_NOTE = "Update the app to open 3D weather for past flights."


#: Every served run's (init, [(hour, valid epoch s)]) per model, newest first,
#: re-read at most this often (the check runs on every briefing open; a run
#: lands twice a day).
_COVER_TTL_S = 60.0
_cover_cache: dict[str, tuple[float, list[tuple[str, list[tuple[int, float]]]]]] = {}
_cover_lock = threading.Lock()


def _run_valids(model: str) -> list[tuple[str, list[tuple[int, float]]]]:
    # The lock is held over the read (one small manifest per kept run), so
    # requests arriving on an expired cache wait for one read, not each do it.
    with _cover_lock:
        now = time.monotonic()
        hit = _cover_cache.get(model)
        if hit and now - hit[0] < _COVER_TTL_S:
            return hit[1]
        out: list[tuple[str, list[tuple[int, float]]]] = []
        for run in list_runs(model=model):
            steps: list[tuple[int, float]] = []
            for step in run.get("steps") or []:
                try:
                    steps.append((int(step["hour"]), parse_iso_z(step["valid"]).timestamp()))
                except (KeyError, ValueError, TypeError):
                    continue
            out.append((str(run.get("init")), steps))
        _cover_cache[model] = (now, out)
        return out


def departure_step(runs, departure_epoch_s: float) -> tuple[str, int] | None:
    """The run and step the route view opens on (#1142), as ``(init, hour)``.

    The newest run with a step after +0 h within ``COVER_WINDOW_S`` of
    departure, on its step nearest departure (a tie goes to the earlier
    step). For a past flight that is the last run before it left; for an
    upcoming one, the newest run. +0 h is left out: the 3D view never opens
    on it (no rain rate yet). ``runs``: ``(init, [(hour, valid epoch s)])``
    newest first. Mirrored by web ``departureStep`` (``atmos3d/loader.ts``),
    iOS ``Atmos3DChooser.nearDeparture`` and Android
    ``chooseStepNearDeparture``; the shared fixture's ``departure`` cases
    hold them to this one.
    """
    for init, steps in runs:
        best: tuple[float, float, int] | None = None
        for hour, valid in steps:
            if hour <= 0:
                continue
            gap = abs(valid - departure_epoch_s)
            if gap > COVER_WINDOW_S:
                continue
            key = (gap, valid, hour)
            if best is None or key < best:
                best = key
        if best is not None:
            return init, best[2]
    return None


def runs_cover(valid_epoch_s: float, models=None) -> bool:
    """Whether the NEWEST served run of some model has a step after +0 h
    within ``COVER_WINDOW_S`` of ``valid_epoch_s``: the rule for app versions
    from before #1142, which open the route view on the newest run only
    (``atmos3d_covered``). +0 h is left out as in ``departure_step``, so this
    is never true where ``kept_runs_cover`` is false (#1143 review)."""
    for model in models or MODELS:
        runs = _run_valids(model)
        if runs and any(h > 0 and abs(v - valid_epoch_s) <= COVER_WINDOW_S for h, v in runs[0][1]):
            return True
    return False


def kept_runs_cover(departure_epoch_s: float, models=None) -> bool:
    """Whether some model's kept runs have a step the route view opens on
    (``departure_step``, any kept run, #1142)."""
    return any(departure_step(_run_valids(m), departure_epoch_s) is not None for m in models or MODELS)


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


# Model ground in 25 m steps (the step file's own `zs` resolution), 255 = none.
TERRAIN_STEP_M = 25
TERRAIN_NODATA = 255
_terrain_lock = threading.Lock()
_terrain_cache: dict[tuple[str, str], dict] = {}


def terrain_payload(model: str, init: str, step_bytes: bytes) -> dict:
    """The ``zs`` field of one step as the 2D relief basemap reads it.

    Model ground is the model's fixed orography, the same in every step and
    run, so any step of the newest run serves. Below sea level counts as 0,
    as the 3D colour ramp does.
    """
    header, arrays = decode_step(step_bytes)
    zs = arrays.get("zs")
    if zs is None:
        raise A3DFormatError("step has no zs")
    europe = header["frame"]["europe"]
    shape = (int(europe["n_lat"]), int(europe["n_lon"]))
    if zs.shape != shape:
        raise A3DFormatError(f"zs shape {zs.shape} is not the Europe lattice {shape}")
    q = np.full(shape, TERRAIN_NODATA, dtype=np.uint8)
    ok = np.isfinite(zs)
    q[ok] = np.clip(np.rint(np.maximum(zs[ok], 0) / TERRAIN_STEP_M), 0, TERRAIN_NODATA - 1).astype(np.uint8)
    return {
        "model": model,
        "init": init,
        "lattice": {k: europe[k] for k in ("lat0", "lon0", "dlat", "dlon", "n_lat", "n_lon")},
        "step_m": TERRAIN_STEP_M,
        "nodata": TERRAIN_NODATA,
        "b64": base64.b64encode(q.tobytes()).decode("ascii"),
    }


@router.get("/terrain")
def get_terrain(
    model: str = Query(frame.MODEL),
    _user_id: str = Depends(_synoptic_auth),
):
    _check_model(model)
    runs = list_runs(model=model)
    if not runs or not runs[0].get("steps"):
        raise HTTPException(status_code=404, detail=f"No 3D run for {model}")
    run = runs[0]
    key = (model, run["init"])
    with _terrain_lock:
        hit = _terrain_cache.get(key)
    if hit is None:
        path = run_dir(parse_iso_z(run["init"]), model=model) / step_name(int(run["steps"][0]["hour"]))
        try:
            hit = terrain_payload(model, run["init"], path.read_bytes())
        except (OSError, A3DFormatError, KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=f"No terrain in the {model} run {run['init']}") from exc
        with _terrain_lock:
            # One entry per model: the newest run replaces the last one.
            for k in [k for k in _terrain_cache if k[0] == model]:
                del _terrain_cache[k]
            _terrain_cache[key] = hit
    # Short: the URL names no run, and the newest run changes twice a day.
    return JSONResponse(hit, headers={"Cache-Control": "private, max-age=3600"})
