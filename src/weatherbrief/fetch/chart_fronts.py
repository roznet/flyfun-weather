"""Trace the fronts drawn on a DWD or Met Office surface chart into lines.

Both draw fronts in their own colours on top of everything else, so each colour is
a mask: the thin line plus the symbols (triangles, semicircles) sitting on one side
of it. A front is traced as the end-to-end path through its ink that keeps one
line half-width from the edge: on the line that is its middle, at a symbol it is
the flat side (going round the symbol is longer). Pieces separated by a chart
label are bridged, and fronts that meet share one junction point.

Used by the Synoptic map's "Chart fronts" layer. Checked on 80 DWD analyses
(Nov-Dec 2026): every front pixel within a symbol's reach of a traced line. The
Met Office chart is 800 px wide with 1-2 px lines, so its lines are rougher.

Met Office lines are saved like DWD's but are a redrawing of its chart: whoever
serves them must apply the same gate as for the chart (``source_allowed``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

from weatherbrief.fetch import dwd_charts, metoffice_charts
from weatherbrief.fetch.chart_cache import atomic_write_bytes, parse_run_cycle_dt

logger = logging.getLogger(__name__)

#: Bump when the tracing changes, so cached lines are rebuilt.
TRACE_VERSION = 1
#: Cycles the index looks at: more than the Hewson runs the map can show (~2 days).
INDEX_CYCLES = 12

_EIGHT = np.ones((3, 3))

#: Chart sources with traceable fronts, by slug: the chart module and the credit
#: written into the saved file.
SOURCES: dict[str, tuple[ModuleType, str]] = {
    "dwd": (dwd_charts, "Traced from a Deutscher Wetterdienst (DWD) surface chart"),
    "metoffice": (metoffice_charts, "Traced from a Met Office surface pressure chart, © Crown copyright"),
}


@dataclass(frozen=True)
class _ChartStyle:
    """Geometry of the front ink, in working pixels (chart pixels × ``upscale``)."""

    upscale: int
    half_width: float      # of the line
    symbol_reach: float    # how far a symbol extends from its line
    junction_tol: float    # ends this close belong to one junction


_STYLES = {
    "analysis": _ChartStyle(upscale=1, half_width=3.3, symbol_reach=42, junction_tol=80),
    "icon": _ChartStyle(upscale=3, half_width=4.6, symbol_reach=24, junction_tol=45),
    "colour": _ChartStyle(upscale=4, half_width=3.2, symbol_reach=26, junction_tol=40),
}
_LABEL_GAP_PX = 130        # longest gap bridged where a label hides the line
_STEP_PX = 6               # vertex spacing


@dataclass
class TracedFront:
    """One front in chart pixels. ``side``: the side its symbols are on, i.e. the
    way it moves; +1 left of the line's direction, -1 right, 0 not readable."""

    kind: str
    points: np.ndarray
    side: int


# -- colour masks -------------------------------------------------------------


def _analysis_masks(rgb: np.ndarray) -> dict[str, np.ndarray]:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    return {
        "warm": (r > 190) & (g < 70) & (b < 70),
        "cold": (b > 190) & (r < 70) & (g < 70),
        "occluded": (r > 190) & (b > 190) & (g > 100) & (g < 160),
    }


def _icon_masks(rgb: np.ndarray) -> dict[str, np.ndarray]:
    """Forecast charts: weather symbols and temperature fills share the hues, so
    small pieces and broad fills are dropped."""
    rgb = rgb.astype(np.int16)                # differences go negative
    masks = {}
    for kind, colour, tol in (
        ("warm", (255, 0, 0), 60), ("cold", (0, 0, 255), 60), ("occluded", (238, 130, 238), 30),
    ):
        mask = np.abs(rgb - np.array(colour)).sum(axis=2) <= tol
        mask[565:] = False                                   # legend
        mask[:2] = mask[:, :2] = mask[:, -2:] = False        # frame
        labels, _ = ndimage.label(mask, _EIGHT)
        depth = ndimage.distance_transform_edt(mask)
        for i, sl in enumerate(ndimage.find_objects(labels), 1):
            h, w = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
            piece = labels[sl] == i
            if np.hypot(h, w) < 18 or depth[sl][piece].max() > 9:
                mask[sl][piece] = False
        masks[kind] = mask
    return masks


def _colour_masks(rgb: np.ndarray) -> dict[str, np.ndarray]:
    """Met Office: the lines are anti-aliased over land and sea, so match the hue,
    then keep the pieces with some of the pure colour. The forecast charts' dashed
    thickness contours and their labels are reds of their own, never that one."""
    rgb = rgb.astype(np.int16)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    masks = {
        "warm": (r - g > 90) & (r - b > 110),
        "cold": (b - g > 70) & (b - r > 110),
        "occluded": (r - g > 70) & (b - g > 70),
    }
    for kind, pure in (("warm", (254, 50, 0)), ("cold", (0, 50, 254)), ("occluded", (229, 50, 229))):
        mask = masks[kind]
        mask[:60, :300] = False                   # title box
        labels, n = ndimage.label(mask, _EIGHT)
        is_pure = np.abs(rgb - np.array(pure, dtype=np.int16)).sum(axis=2) <= 20
        counts = np.bincount(labels[is_pure & mask], minlength=n + 1)
        masks[kind] = mask & (counts >= 3)[labels]
    return masks


_MASKS = {"analysis": _analysis_masks, "icon": _icon_masks, "colour": _colour_masks}


# -- one front ----------------------------------------------------------------


def _length(p: np.ndarray) -> float:
    return float(np.hypot(*np.diff(p, axis=0).T).sum())


def _pixel_graph(pix: np.ndarray, weight: np.ndarray | None):
    pairs = cKDTree(pix).query_pairs(1.5, output_type="ndarray")
    d = np.hypot(*(pix[pairs[:, 0]] - pix[pairs[:, 1]]).T)
    if weight is not None:
        d = d * (weight[pairs[:, 0]] + weight[pairs[:, 1]]) / 2
    return coo_matrix((d, (pairs[:, 0], pairs[:, 1])), shape=(len(pix), len(pix))).tocsr()


def _trace_piece(pix: np.ndarray, depth: np.ndarray, hw: float) -> np.ndarray | None:
    """End-to-end path through one connected piece of ink (x, y pixels)."""
    ok = np.nonzero(depth >= 0.6 * hw)[0]
    if len(ok) < 5:
        return None

    def farthest(dist: np.ndarray) -> int:
        return int(ok[np.argmax(np.where(np.isfinite(dist[ok]), dist[ok], -1))])

    plain = _pixel_graph(pix, None)
    a = farthest(dijkstra(plain, directed=False, indices=ok[0]))
    b = farthest(dijkstra(plain, directed=False, indices=a))
    cost = 1 + 2.0 * (np.abs(depth - hw) / hw) ** 1.5
    _, pred = dijkstra(_pixel_graph(pix, cost), directed=False, indices=a, return_predecessors=True)
    path = [b]
    while path[-1] != a and pred[path[-1]] >= 0:
        path.append(int(pred[path[-1]]))
    q = pix[path].astype(float)
    if len(q) < 2:
        return None
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(q, axis=0).T))]
    q = ndimage.gaussian_filter1d(q, 3, axis=0, mode="nearest")
    at = np.linspace(0, s[-1], max(3, int(s[-1] / _STEP_PX)))
    return np.c_[np.interp(at, s, q[:, 0]), np.interp(at, s, q[:, 1])]


def _trace_pieces(mask: np.ndarray, style: _ChartStyle) -> tuple[list[np.ndarray], np.ndarray]:
    """``(lines, symbol centres)`` of one colour's ink.

    Each connected piece is measured in its own box: the analysis is 13.7 Mpx
    with ink on under 1 % of it, and whole-chart distance maps cost over 1 GB.
    A box one pixel larger than the piece gives the same distances.
    """
    labels, _ = ndimage.label(mask, _EIGHT)
    out, centres = [], []
    for i, sl in enumerate(ndimage.find_objects(labels), 1):
        y0, x0 = max(sl[0].start - 1, 0), max(sl[1].start - 1, 0)
        ink = labels[y0:sl[0].stop + 1, x0:sl[1].stop + 1] == i
        depth = ndimage.distance_transform_edt(ink)
        core, n = ndimage.label(depth > max(6.0, style.half_width * 1.5), _EIGHT)
        centres += [(cx + x0, cy + y0) for cy, cx in ndimage.center_of_mass(core > 0, core, range(1, n + 1))]
        y, x = np.nonzero(ink)
        todo = [(np.c_[x + x0, y + y0], 0.8)]
        while todo:       # two fronts of one colour meeting: the main path, then what is left
            pix, min_reach = todo.pop()
            if len(pix) < 40:
                continue
            p = _trace_piece(pix, depth[pix[:, 1] - y0, pix[:, 0] - x0], style.half_width)
            if p is None or _length(p) < min_reach * style.symbol_reach:
                continue
            out.append(p)
            rest = pix[cKDTree(p).query(pix)[0] > 1.15 * style.symbol_reach]
            if len(rest):
                rx, ry = rest.min(axis=0)
                box = np.zeros((np.ptp(rest[:, 1]) + 1, np.ptp(rest[:, 0]) + 1), bool)
                box[rest[:, 1] - ry, rest[:, 0] - rx] = True
                sub, n = ndimage.label(box, _EIGHT)
                for k in range(1, n + 1):
                    yy, xx = np.nonzero(sub == k)
                    todo.append((np.c_[xx + rx, yy + ry], 1.6))
    return out, np.array(centres).reshape(-1, 2)


# -- joining ------------------------------------------------------------------


def _outward(p: np.ndarray, end: int, span: int = 7) -> np.ndarray:
    """Unit direction the line leaves in at its start (0) or end (1)."""
    q = p[:span] if end == 0 else p[::-1][:span]
    v = q[0] - q[-1]
    return v / (np.hypot(*v) or 1)


def _bridge(p: np.ndarray, u: np.ndarray, q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Smooth curve from p (leaving along u) to q (whose own outward direction is v)."""
    length = np.hypot(*(q - p))
    t = np.linspace(0, 1, max(3, int(length / _STEP_PX)))[1:-1, None]
    return ((2 * t**3 - 3 * t**2 + 1) * p + (t**3 - 2 * t**2 + t) * length * u
            + (-2 * t**3 + 3 * t**2) * q + (t**3 - t**2) * length * -v)


def _join_label_gaps(segs: list[np.ndarray]) -> list[np.ndarray]:
    """Join pieces whose ends face each other across a short gap, best pair first."""
    while True:
        best = None
        for i in range(len(segs)):
            for j in range(i + 1, len(segs)):
                for ei in (0, 1):
                    for ej in (0, 1):
                        v = segs[j][-ej] - segs[i][-ei]
                        gap = np.hypot(*v)
                        if gap > _LABEL_GAP_PX or gap == 0:
                            continue
                        ua, ub = _outward(segs[i], ei), _outward(segs[j], ej)
                        c1, c2 = ua @ v / gap, -(ub @ v) / gap
                        if (gap > 12 and min(c1, c2) < 0.64) or ua @ ub > -0.34:
                            continue
                        score = gap * (3 - c1 - c2)
                        if best is None or score < best[0]:
                            best = (score, i, j, ei, ej, ua, ub)
        if best is None:
            return segs
        _, i, j, ei, ej, ua, ub = best
        a = segs[i] if ei else segs[i][::-1]
        b = segs[j][::-1] if ej else segs[j]
        joined = np.vstack([a, _bridge(a[-1], ua, b[0], ub), b])
        segs = [s for k, s in enumerate(segs) if k not in (i, j)] + [joined]


def _smooth(p: np.ndarray) -> np.ndarray:
    pad = 8
    if len(p) <= pad:
        return p
    ext = np.vstack([2 * p[0] - p[1:pad + 1][::-1], p, 2 * p[-1] - p[-pad - 1:-1][::-1]])
    q = ndimage.gaussian_filter1d(ext, 2.0, axis=0)[pad:pad + len(p)]
    q[0], q[-1] = p[0], p[-1]
    return q


def _symbol_side(p: np.ndarray, symbols: np.ndarray) -> int:
    votes = 0
    for c in symbols:
        d = np.hypot(*(p - c).T)
        k = int(d.argmin())
        if d[k] < 45:
            t = p[min(k + 2, len(p) - 1)] - p[max(k - 2, 0)]
            v = c - p[k]
            votes += int(np.sign(t[1] * v[0] - t[0] * v[1]))      # image y points down
    return int(np.sign(votes))


def _cut_to(front: TracedFront, end: int, junction: np.ndarray, reach: float) -> None:
    """End the line at the junction: drop what runs past it, never turn back."""
    p = front.points if end else front.points[::-1]
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
    tail = s > s[-1] - reach
    tail[:2] = False
    if not tail.any():
        return
    k = int(np.where(tail, np.hypot(*(p - junction).T), np.inf).argmin())
    while k > 1 and (junction - p[k]) @ (p[k] - p[k - 1]) < 0:
        k -= 1
    p = np.vstack([p[:k + 1], junction])
    front.points = p if end else p[::-1]


def _share_junctions(fronts: list[TracedFront], tol: float) -> None:
    """Fronts that meet end at one point; an end against another's side ends on it."""
    ends = [(i, e) for i in range(len(fronts)) for e in (0, 1)]
    if not ends:
        return
    pos = np.array([fronts[i].points[-e] for i, e in ends])
    left = set(range(len(ends)))
    while True:
        pairs = [
            (float(np.hypot(*(pos[a] - pos[b]))), a, b)
            for a in left for b in left if a < b and ends[a][0] != ends[b][0]
        ]
        if not pairs or min(pairs)[0] > tol:
            break
        _, a, b = min(pairs)
        mid = (pos[a] + pos[b]) / 2
        group = [a, b] + [
            k for k in left - {a, b}
            if np.hypot(*(pos[k] - mid)) <= tol and ends[k][0] not in (ends[a][0], ends[b][0])
        ]
        junction = pos[group].mean(axis=0)
        left -= set(group)
        for k in group:
            _cut_to(fronts[ends[k][0]], ends[k][1], junction, 1.5 * tol)
    for k in left:
        i, e = ends[k]
        best = None
        for j, other in enumerate(fronts):
            if j == i:
                continue
            d = np.hypot(*(other.points - pos[k]).T)
            m = int(d.argmin())
            if d[m] <= tol * 0.6 and (best is None or d[m] < best[0]):
                best = (float(d[m]), other.points[m].copy())
        if best:
            _cut_to(fronts[i], e, best[1], tol)


# -- whole chart --------------------------------------------------------------


def trace_chart(rgb: np.ndarray, chart_type: str) -> list[TracedFront]:
    """Every front drawn on a chart (``analysis`` / ``icon``: DWD, ``colour``: Met
    Office), in chart pixels."""
    style = _STYLES[chart_type]
    up = style.upscale
    fronts: list[TracedFront] = []
    for kind, mask in _MASKS[chart_type](rgb).items():
        if up > 1:
            mask = ndimage.zoom(mask.astype(float), up, order=1, grid_mode=True, mode="nearest") > 0.4
            mask = ndimage.binary_closing(mask, _EIGHT, iterations=5)
        pieces, symbols = _trace_pieces(mask, style)
        for p in _join_label_gaps(pieces):
            p = _smooth(p)
            fronts.append(TracedFront(kind, p, _symbol_side(p, symbols)))
    _share_junctions(fronts, style.junction_tol)
    if up > 1:
        for f in fronts:
            f.points = (f.points + 0.5) / up - 0.5
    return fronts


def _over_greenland(lon: np.ndarray, lat: np.ndarray) -> bool:
    """The forecast charts' cold-air fill is the occlusion violet; over the ice cap
    its edges trace as lines, all of them north of 63°N."""
    return bool(((lat > 62) & (lon > -75) & (lon < -12)).all())


def trace_chart_file(path: Path, source: str, chart_type: str) -> list[dict[str, Any]]:
    """The fronts of a chart on disk as GeoJSON features: lon/lat lines with
    ``kind`` (warm / cold / occluded) and ``side`` (see :class:`TracedFront`)."""
    from PIL import Image

    with Image.open(path) as im:
        rgb = np.array(im.convert("RGB"))
    out = []
    for f in trace_chart(rgb, chart_type):
        lon, lat = SOURCES[source][0].chart_pixel_to_lonlat(f.points[:, 0], f.points[:, 1], chart_type)
        if chart_type == "icon" and f.kind == "occluded" and _over_greenland(lon, lat):
            continue
        coords = np.round(np.c_[lon, lat], 3)
        if not np.isfinite(coords).all():
            continue
        out.append({
            "type": "Feature",
            "properties": {"kind": f.kind, "side": f.side},
            "geometry": {"type": "LineString", "coordinates": coords.tolist()},
        })
    return out


# -- saved GeoJSON + index ----------------------------------------------------
#
# ``<chart_id>_fronts.geojson`` sits beside its chart: written by the chart
# collector when the chart arrives (:func:`trace_missing`), or on first use for a
# chart that has none. It is evicted with the cycle and goes into the NAS archive.

_trace_lock = threading.Lock()
#: Charts this process could not trace, with their mtime: not retried every tick.
_failed: dict[Path, int | None] = {}


def fronts_path(chart: Path) -> Path:
    return chart.with_name(f"{chart.stem}_fronts.geojson")


def chart_fronts(data_dir: Path, source: str, run_cycle: str, chart_id: str) -> dict[str, Any] | None:
    """The chart's fronts as a GeoJSON FeatureCollection, or None when the chart
    is not in the cache or cannot be traced (logged once, not retried until the
    chart's file changes)."""
    chart = SOURCES[source][0].resolve_chart_path(data_dir, run_cycle, chart_id)
    if chart is None:
        return None
    saved = _read_saved(chart)
    if saved is not None:
        return saved
    with _trace_lock:          # one at a time: a trace is a second or two of CPU
        saved = _read_saved(chart)
        if saved is not None or _has_failed(chart):
            return saved
        try:
            return _trace_and_save(data_dir, source, run_cycle, chart_id, chart)
        except Exception:  # noqa: BLE001 — an unreadable image is a missing one
            _failed[chart] = _mtime(chart)
            logger.warning(
                "Chart fronts: could not trace %s %s/%s", source, run_cycle, chart_id, exc_info=True)
            return None


def _mtime(path: Path) -> int | None:
    """None when the file is gone: a cycle can be evicted at any moment."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _has_failed(chart: Path) -> bool:
    return chart in _failed and _failed[chart] == _mtime(chart)


def trace_missing(
    data_dir: Path, source: str, *, cycles: int | None = INDEX_CYCLES, limit: int | None = None,
) -> list[str]:
    """Trace every chart of the newest ``cycles`` (None: all) that has no current
    GeoJSON, newest first, at most ``limit``. Returns ``["<cycle>/<chart_id>", …]``.

    A chart that cannot be traced is skipped, so one bad image never stops the rest.
    """
    for gone in [p for p in _failed if not p.exists()]:
        _failed.pop(gone, None)
    module = SOURCES[source][0]
    names = module.list_cycles(data_dir)
    done: list[str] = []
    for cycle in reversed(names if cycles is None else names[-cycles:]):
        for chart_id in module.CHART_IDS:
            if limit is not None and len(done) >= limit:
                return done
            chart = module.resolve_chart_path(data_dir, cycle, chart_id)
            if chart is None or _has_failed(chart) or _read_saved(chart) is not None:
                continue
            if chart_fronts(data_dir, source, cycle, chart_id) is not None:
                done.append(f"{cycle}/{chart_id}")
    return done


def _same_chart_traced(data_dir: Path, run_cycle: str, chart_id: str, digest: str) -> list | None:
    """Features already traced from identical bytes: DWD issues its forecast
    charts once a day and each of the day's cycles holds a copy."""
    cycles = dwd_charts.list_cycles(data_dir)
    if chart_id == "ana" or run_cycle not in cycles:
        return None
    i = cycles.index(run_cycle)
    for other in cycles[max(0, i - 4):i] + cycles[i + 1:i + 5]:
        try:
            path = dwd_charts.cycle_dir(data_dir, other) / f"{chart_id}_fronts.geojson"
            body = json.loads(path.read_text())
            if body["trace_version"] == TRACE_VERSION and body["chart_sha256"] == digest:
                return body["features"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def _trace_and_save(
    data_dir: Path, source: str, run_cycle: str, chart_id: str, chart: Path,
) -> dict[str, Any]:
    module, credit = SOURCES[source]
    digest = _sha256(chart)
    # Only DWD repeats a chart across cycles; each Met Office run draws its own.
    features = _same_chart_traced(data_dir, run_cycle, chart_id, digest) if source == "dwd" else None
    if features is None:
        features = trace_chart_file(chart, source, module.chart_type_for(chart_id))
    when = _chart_times(data_dir, source, run_cycle, [chart_id]).get(chart_id)
    body = {
        "type": "FeatureCollection",
        "source": credit,
        "run_cycle": run_cycle,
        "chart_id": chart_id,
        "valid_time": _iso(when.valid) if when else None,
        "init_time": _iso(when.init) if when else None,
        "trace_version": TRACE_VERSION,
        "chart_sha256": digest,
        "chart_stat": _stat(chart),
        "features": features,
    }
    try:
        atomic_write_bytes(fronts_path(chart), json.dumps(body, separators=(",", ":")).encode())
    except OSError:
        logger.warning("Chart fronts: could not save %s", fronts_path(chart), exc_info=True)
    return body


def _read_saved(chart: Path) -> dict[str, Any] | None:
    """The saved GeoJSON, if this version made it from the chart bytes now on disk
    (DWD can replace a forecast chart within a cycle)."""
    try:
        body = json.loads(fronts_path(chart).read_text())
        if body["trace_version"] == TRACE_VERSION and (
            # The file's size and time first: hashing a 5 MB chart on every look is waste.
            body.get("chart_stat") == _stat(chart) or body["chart_sha256"] == _sha256(chart)
        ):
            return body
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _stat(path: Path) -> list[int]:
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class _When:
    """An analysis has ``init == valid``."""

    valid: datetime
    init: datetime


def _chart_times(data_dir: Path, source: str, run_cycle: str, chart_ids: Iterable[str]) -> dict[str, _When]:
    """When each chart is valid and which run it is from. The analysis is valid at
    the cycle time and a Met Office forecast counts from it; a DWD forecast comes
    from an earlier run, read off the image: one that was never read is left out,
    since its valid time would be a guess."""
    issued = parse_run_cycle_dt(run_cycle)
    if issued is None:
        return {}
    stamps = dwd_charts.forecast_stamps(data_dir, run_cycle) if source == "dwd" else {}
    out = {}
    for chart_id in chart_ids:
        if chart_id == "ana":
            out[chart_id] = _When(issued, issued)
        elif source != "dwd":
            lead = SOURCES[source][0].FORECAST_OFFSETS_H[chart_id]
            out[chart_id] = _When(issued + timedelta(hours=lead), issued)
        elif chart_id in stamps:
            out[chart_id] = _When(stamps[chart_id].valid_time, stamps[chart_id].init_time)
    return out


def front_times(data_dir: Path, source: str) -> list[dict[str, Any]]:
    """Every moment and run the source drew fronts for, one chart each: oldest
    valid time first, and within one the newest run first (an analysis is the
    newest there can be). The map picks the run."""
    module = SOURCES[source][0]
    found: dict[tuple[datetime, datetime], dict[str, Any]] = {}
    for cycle in module.list_cycles(data_dir)[-INDEX_CYCLES:]:
        _meta, present = module.cycle_snapshot(data_dir, cycle)
        for chart_id, when in _chart_times(data_dir, source, cycle, present).items():
            # DWD's forecast charts are copied from cycle to cycle: the newest copy wins.
            found[when.valid, when.init] = {
                "valid_time": _iso(when.valid),
                "run_cycle": cycle,
                "chart_id": chart_id,
                "init_time": _iso(when.init),
                "lead_h": round((when.valid - when.init).total_seconds() / 3600),
            }
    return [found[k] for k in sorted(found, key=lambda k: (k[0], -k[1].timestamp()))]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
