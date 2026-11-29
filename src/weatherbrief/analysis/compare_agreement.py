"""Model agreement for the cross-section compare view (#1043).

The compare view draws one layer (clouds, icing, turbulence, convection, a
level line) for several models at once. Everything it needs to know about
*agreement* is computed here, so every client paints the same picture and no
client counts models itself:

- per route point, per band layer, a list of altitude **intervals**, each with
  how many models have data there (``with_data``), how many have the layer
  (``agree``), the agreement ``tier``, the majority ``severity``, the
  ``worst`` model value and every model's own value (``by_model``);
- per route point, per level line, the min / max / mean across models.

Rules (agreed 2026-11-29, see ``designs/visualization.md`` § Compare Mode and
``designs/meteorology-decisions.md`` for the turbulence tolerance):

- The denominator is the models **with data at that point** (a model out of
  its domain or past its horizon does not count as disagreeing).
- Tier ``all`` = every model with data, ``most`` = more than half, ``some`` =
  at least one but half or fewer.
- Majority severity = the per-model values sorted descending (absent models
  count as zero) at index ``floor(N / 2)``: the value more than half reach.
  In a ``some`` interval that is zero, so the colour is instead the value
  every model that has the layer reaches (one model: its own value).
- Worst = the max model value. ``worse_outline`` marks icing intervals where
  the worst model is moderate or above and worse than the colour drawn.
- CAT and inversions count a model as agreeing when it has the layer within
  ``TURBULENCE_TOLERANCE_FT`` of the interval (thin layers a few hundred feet
  apart would otherwise never agree).

Input is the raw ``route_analyses.json`` dict (not the pydantic model): the
endpoint reads that file, and parsing the full manifest through pydantic per
request would dominate the cost.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

# --- Tunables (server-only by design: clients only paint) -------------------

#: Vertical tolerance for CAT / inversion agreement (ft).
TURBULENCE_TOLERANCE_FT = 1000.0

#: Icing ranks at or above which the worst-case outline is drawn.
WORSE_OUTLINE_MIN_RANK = 2  # moderate

TIER_ALL = "all"
TIER_MOST = "most"
TIER_SOME = "some"

# --- Value scales ------------------------------------------------------------

RISK_ORDER = ["none", "light", "moderate", "severe"]
CONVECTIVE_ORDER = ["none", "marginal", "low", "moderate", "high", "extreme"]

#: Coverage class → cover % when a layer has no numeric cover (DD layers).
#: Same numbers as the web's ``coverageToPct`` so the grey matches.
COVERAGE_PCT = {"ovc": 90.0, "bkn": 65.0, "sct": 35.0, "few": 15.0}

#: Convective risks that count as "the model fires". Marginal is not drawn in
#: the single-model view either, so it does not count as agreement here.
CONVECTIVE_FIRE_MIN_RANK = CONVECTIVE_ORDER.index("low")


@dataclass(frozen=True)
class _Zone:
    base_ft: float
    top_ft: float
    value: float  # rank for risk scales, cover % for clouds, 1 for presence


@dataclass(frozen=True)
class _LayerSpec:
    layer_id: str
    scale: str  # "risk" | "convective" | "cover" | "presence"
    #: Zones of one model at one point, or None when that model has no data
    #: for this layer at that point.
    zones: Callable[[Optional[dict]], Optional[list[_Zone]]]
    tolerance_ft: float = 0.0
    worse_outline: bool = False
    #: Convection: also report each model's own risk and whether most fire.
    per_point_models: bool = False


def _bounds(z: Any) -> Optional[tuple[float, float]]:
    """(base, top) of a raw zone dict, or None when it is malformed.

    Packs are written from pydantic models, so a zone always has both today;
    an odd old pack must cost one zone, not the whole compare view.
    """
    if not isinstance(z, dict):
        return None
    try:
        base, top = float(z["base_ft"]), float(z["top_ft"])
    except (KeyError, TypeError, ValueError):
        return None
    return (base, top) if top > base else None


def _risk_zones(key: str) -> Callable[[Optional[dict]], Optional[list[_Zone]]]:
    def get(s: Optional[dict]) -> Optional[list[_Zone]]:
        if s is None:
            return None
        out = []
        for z in s.get(key) or []:
            b = _bounds(z)
            rank = _rank(RISK_ORDER, z.get("risk")) if b else 0
            if b and rank > 0:
                out.append(_Zone(b[0], b[1], float(rank)))
        return out

    return get


def _ogimet_nwp_zones(s: Optional[dict]) -> Optional[list[_Zone]]:
    # Ogimet-NWP needs the model's native cloud envelope; without it the list
    # is empty for "could not run", not for "no icing" (#391).
    if s is None or s.get("nwp_cloud_layers") is None:
        return None
    return _risk_zones("icing_ogimet_nwp_zones")(s)


def _cat_zones(s: Optional[dict]) -> Optional[list[_Zone]]:
    if s is None:
        return None
    layers = (s.get("vertical_motion") or {}).get("cat_risk_layers") or []
    out = []
    for z in layers:
        b = _bounds(z)
        rank = _rank(RISK_ORDER, z.get("risk")) if b else 0
        if b and rank > 0:
            out.append(_Zone(b[0], b[1], float(rank)))
    return out


def _inversion_zones(s: Optional[dict]) -> Optional[list[_Zone]]:
    if s is None:
        return None
    return [_Zone(*b, 1.0) for z in s.get("inversion_layers") or [] if (b := _bounds(z))]


def _cover_pct(layer: dict) -> float:
    pct = layer.get("mean_cloud_cover_pct")
    if pct is not None:
        return max(float(pct), 1.0)  # a drawn layer always counts as present
    return COVERAGE_PCT.get(str(layer.get("coverage", "sct")).lower(), 35.0)


def _dd_cloud_zones(s: Optional[dict]) -> Optional[list[_Zone]]:
    if s is None:
        return None
    return [_Zone(*b, _cover_pct(z)) for z in s.get("cloud_layers") or [] if (b := _bounds(z))]


def _nwp_cloud_zones(s: Optional[dict]) -> Optional[list[_Zone]]:
    if s is None or s.get("nwp_cloud_layers") is None:
        return None
    return [_Zone(*b, _cover_pct(z)) for z in s["nwp_cloud_layers"] if (b := _bounds(z))]


def _convective_zones(key: str, needs_block: bool) -> Callable[[Optional[dict]], Optional[list[_Zone]]]:
    def get(s: Optional[dict]) -> Optional[list[_Zone]]:
        if s is None:
            return None
        block = s.get(key)
        if block is None:
            # The NWP track is absent on models without a native scheme: no
            # data, not "no convection". The thermo track always ran.
            return None if needs_block else []
        rank = _rank(CONVECTIVE_ORDER, block.get("risk_level"))
        b = _bounds(block)
        if rank < CONVECTIVE_FIRE_MIN_RANK or b is None:
            return []
        return [_Zone(b[0], b[1], float(rank))]

    return get


BAND_LAYERS: list[_LayerSpec] = [
    _LayerSpec("square-cloud-bands", "cover", _dd_cloud_zones),
    _LayerSpec("square-nwp-cloud-bands", "cover", _nwp_cloud_zones),
    _LayerSpec("icing-bands", "risk", _risk_zones("icing_zones"), worse_outline=True),
    _LayerSpec("icing-ogimet-nwp-bands", "risk", _ogimet_nwp_zones, worse_outline=True),
    _LayerSpec("sfip-bands", "risk", _risk_zones("sfip_zones"), worse_outline=True),
    _LayerSpec("cat-bands", "risk", _cat_zones, tolerance_ft=TURBULENCE_TOLERANCE_FT),
    _LayerSpec("inversion-bands", "presence", _inversion_zones, tolerance_ft=TURBULENCE_TOLERANCE_FT),
    _LayerSpec(
        "thermo-convective-bg", "convective",
        _convective_zones("convective", needs_block=False), per_point_models=True,
    ),
    _LayerSpec(
        "nwp-convective-bg", "convective",
        _convective_zones("convective_nwp", needs_block=True), per_point_models=True,
    ),
]

#: Level lines: compare id → key in ``sounding.indices``.
LINE_LAYERS: dict[str, str] = {
    "freezing-level": "freezing_level_ft",
    "minus-10c-level": "minus10c_level_ft",
    "minus-20c-level": "minus20c_level_ft",
    "lcl-line": "lcl_altitude_ft",
    "lfc-line": "lfc_altitude_ft",
    "el-line": "el_altitude_ft",
}


def _rank(order: list[str], value: Any) -> int:
    try:
        return order.index(str(value))
    except ValueError:
        return 0


def _label(scale: str, value: float) -> Any:
    """Turn an internal value back into what the payload carries."""
    if scale == "risk":
        return RISK_ORDER[int(value)]
    if scale == "convective":
        return CONVECTIVE_ORDER[int(value)]
    if scale == "cover":
        return round(value)
    return "present" if value > 0 else "none"


def tier_for(agree: int, with_data: int) -> Optional[str]:
    """Agreement tier for ``agree`` of ``with_data`` models (None if nobody)."""
    if agree <= 0 or with_data <= 0:
        return None
    if agree >= with_data:
        return TIER_ALL
    if agree * 2 > with_data:
        return TIER_MOST
    return TIER_SOME


def majority_value(values: Iterable[float]) -> float:
    """The value more than half the models reach (absent models count as 0).

    ``values`` holds one entry per model with data. Sorted descending, the
    value at index ``floor(N / 2)``; for a ``some`` interval that is 0, and
    the caller falls back to the lowest value among the models that have it.
    """
    ordered = sorted(values, reverse=True)
    if not ordered:
        return 0.0
    return ordered[len(ordered) // 2]


def _model_value(zones: list[_Zone], lo: float, hi: float, tol: float) -> float:
    """A model's value over [lo, hi]: the max of its zones overlapping it.

    With ``tol`` > 0 a zone within ``tol`` of the interval counts too.
    """
    best = 0.0
    for z in zones:
        if tol > 0:
            hit = z.top_ft >= lo - tol and z.base_ft <= hi + tol
        else:
            hit = z.top_ft > lo and z.base_ft < hi
        if hit and z.value > best:
            best = z.value
    return best


def build_point_intervals(
    spec: _LayerSpec, zones_by_model: dict[str, list[_Zone]]
) -> list[dict]:
    """Agreement intervals for one layer at one route point.

    ``zones_by_model`` holds only the models with data here. Intervals cover
    only altitudes where at least one model actually has the layer; the
    tolerance widens who *agrees*, not what is drawn.
    """
    with_data = len(zones_by_model)
    if with_data == 0:
        return []
    edges = sorted({e for zs in zones_by_model.values() for z in zs for e in (z.base_ft, z.top_ft)})
    intervals: list[dict] = []
    for lo, hi in zip(edges, edges[1:]):
        if hi <= lo:
            continue
        # Drawn only where some model really has the layer.
        if not any(_model_value(zs, lo, hi, 0.0) > 0 for zs in zones_by_model.values()):
            continue
        values = {m: _model_value(zs, lo, hi, spec.tolerance_ft) for m, zs in zones_by_model.items()}
        present = [v for v in values.values() if v > 0]
        agree = len(present)
        tier = tier_for(agree, with_data)
        if tier is None:
            continue
        severity = majority_value(values.values())
        if severity <= 0:
            severity = min(present)
        worst = max(present)
        entry = {
            "base_ft": lo,
            "top_ft": hi,
            "with_data": with_data,
            "agree": agree,
            "tier": tier,
            "severity": _label(spec.scale, severity),
            "worst": _label(spec.scale, worst),
            "by_model": {m: _label(spec.scale, v) for m, v in values.items()},
        }
        if spec.worse_outline:
            entry["worse_outline"] = worst > severity and worst >= WORSE_OUTLINE_MIN_RANK
        prev = intervals[-1] if intervals else None
        if prev is not None and prev["top_ft"] == lo and _same_interval(prev, entry):
            prev["top_ft"] = hi
        else:
            intervals.append(entry)
    return intervals


def _same_interval(a: dict, b: dict) -> bool:
    keys = ("agree", "tier", "severity", "worst", "by_model", "worse_outline")
    return all(a.get(k) == b.get(k) for k in keys)


def _point_models(
    spec: _LayerSpec, zones_by_model: dict[str, list[_Zone]]
) -> dict:
    """Convection: each model's own risk at the point and whether most fire."""
    values = {m: max((z.value for z in zs), default=0.0) for m, zs in zones_by_model.items()}
    firing = sum(1 for v in values.values() if v > 0)
    with_data = len(values)
    most_fire = with_data > 0 and firing * 2 > with_data
    return {
        "by_model": {m: _label(spec.scale, v) for m, v in values.items()},
        "firing": firing,
        "most_fire": most_fire,
        # Colour of the full-height wash: the risk more than half reach.
        "majority_risk": _label(spec.scale, majority_value(values.values())) if most_fire else "none",
    }


def _line_stats(values: list[float]) -> dict:
    if not values:
        return {"with_data": 0, "min_ft": None, "max_ft": None, "mean_ft": None}
    return {
        "with_data": len(values),
        "min_ft": min(values),
        "max_ft": max(values),
        "mean_ft": sum(values) / len(values),
    }


def build_compare_agreement(manifest: dict, models: Optional[list[str]] = None) -> dict:
    """Agreement payload for the compare view over ``models``.

    ``models`` defaults to every model in the manifest; unknown names are
    dropped (all unknown → no models, empty intervals). Points keep the
    manifest's order, the same order the clients walk.
    """
    available = list(manifest.get("models") or [])
    # dict.fromkeys: drop repeats (a repeated model would count twice in
    # with_data) while keeping the requested order, which sets strip order.
    # An empty request means all models; a request naming only unknown models
    # gets an empty answer, never a different model set than it asked for.
    chosen = [m for m in dict.fromkeys(models or available) if m in available]

    analyses = manifest.get("analyses") or []

    bands: dict[str, list[dict]] = {spec.layer_id: [] for spec in BAND_LAYERS}
    lines: dict[str, list[dict]] = {lid: [] for lid in LINE_LAYERS}

    for rpa in analyses:
        soundings = rpa.get("sounding") or {}
        head = {
            "point_index": rpa.get("point_index"),
            "distance_nm": rpa.get("distance_from_origin_nm"),
        }
        for spec in BAND_LAYERS:
            zones_by_model: dict[str, list[_Zone]] = {}
            no_data: list[str] = []
            for m in chosen:
                zs = spec.zones(soundings.get(m))
                if zs is None:
                    no_data.append(m)
                else:
                    zones_by_model[m] = zs
            point = {
                **head,
                "with_data": len(zones_by_model),
                "no_data": no_data,
                "intervals": build_point_intervals(spec, zones_by_model),
            }
            if spec.per_point_models:
                point.update(_point_models(spec, zones_by_model))
            bands[spec.layer_id].append(point)

        for lid, key in LINE_LAYERS.items():
            vals = []
            for m in chosen:
                s = soundings.get(m)
                v = ((s or {}).get("indices") or {}).get(key)
                if v is not None:
                    vals.append(float(v))
            lines[lid].append({**head, **_line_stats(vals)})

    return {
        "models": chosen,
        "tolerance_ft": {
            spec.layer_id: spec.tolerance_ft for spec in BAND_LAYERS if spec.tolerance_ft
        },
        "bands": bands,
        "lines": lines,
    }
