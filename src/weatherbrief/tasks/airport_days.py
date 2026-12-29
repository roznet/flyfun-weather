"""Day-by-day view of one airport on the forecast map (#1158).

The forecast map shows every airport at one slot; the airport panel's **Days**
view shows one airport over every slot of the grid, folded into one row per
day. Everything the clients draw is decided here, for every mode (worst,
majority, each model), so web, iOS and Android only render (rule: nothing is
computed on the phone).

Structure::

    GET /api/maps/airport-days ─► build_airport_days            (I/O shell)
                                   ├── forecast_grid.day_hour_pairs / forecast_hour_for
                                   ├── map_queries.load_forecast_slots (bounded, slot LRU)
                                   │      project = project_days_slot (compact tuples)
                                   └── compute_airport_days      (pure: slots, summaries)

Choices (see designs/forecast-page.md § Days view):

* The source is the forecast map's own payload, so a Days cell has the colour
  the map marker has at that slot (same consensus blocks, same best runway).
* The slot projection keeps every airport (the LRU entry is shared by every
  request) but only the fields a Days row reads, as tuples: ~1 MB per slot.
* Day figures per mode: lowest ceiling with its hour (a max ceiling is nearly
  always "none"), lowest visibility, strongest sustained wind with the day's
  highest gust, strongest crosswind, peak convective risk, alternate required
  at any slot, temperature range and lowest freezing level.
* Consensus modes have no gust and no temperature in the baked blocks: gust is
  max (worst) / median (majority) of the models, as area outlook does, and the
  temperature is the per-slot min (worst) / median (majority).
* No grade: the row states what the models say, never whether to fly.
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from weatherbrief.analysis.airport_consensus import _ordinal_consensus

MODELS = ("gfs", "icon", "ecmwf")
CONSENSUS_MODES = ("worst", "majority")
MODES = CONSENSUS_MODES + MODELS

# Bump when ``project_days_slot`` changes shape: it keys the slot LRU.
PROJECTION_VERSION = "v2"
PROJECT_ID = f"airport_days:{PROJECTION_VERSION}"

# Tuple layout of one source (a model or a consensus block) in the projection.
_F = (
    "flight_category", "ceiling_ft", "visibility_m", "wind_dir_deg", "wind_speed_kt",
    "wind_gust_kt", "crosswind_kt", "convective_risk", "temperature_c",
    "freezing_level_ft", "alt_required",
)
_IDX = {k: i for i, k in enumerate(_F)}

_CAT_ORDER = {"VFR": 0, "MVFR": 1, "IFR": 2, "LIFR": 3}
_RISK_ORDER = {"none": 0, "marginal": 1, "low": 2, "moderate": 3, "high": 4, "extreme": 5}
_AGR_ORDER = {"consistent": 0, "mixed": 1, "divergent": 2}


class AirportNotOnMapError(LookupError):
    """The map has slots, but this airport is in none of them."""


def _num(v: Any) -> int | None:
    return None if v is None else int(round(float(v)))


def _alt_flag(v: Any) -> bool | None:
    if isinstance(v, dict):
        return bool(v.get("faa") or v.get("easa"))
    return None if v is None else bool(v)


def _pack(src: dict[str, Any]) -> tuple:
    return (
        src.get("flight_category"), _num(src.get("ceiling_ft")), _num(src.get("visibility_m")),
        _num(src.get("wind_dir_deg")), _num(src.get("wind_speed_kt")),
        _num(src.get("wind_gust_kt")), _num(src.get("crosswind_kt")),
        src.get("convective_risk") or "none", _num(src.get("temperature_c")),
        _num(src.get("freezing_level_ft")), _alt_flag(src.get("alt_required")),
    )


def _reduce(vals: list[int | None], mode: str) -> int | None:
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return int(round(max(vals) if mode == "worst" else statistics.median(vals)))


def _alt_consensus(raw: list[Any], mode: str) -> bool | None:
    """Alternate-required under a consensus mode, the map marker's rule (web
    ``aggAltRequired``): FAA and EASA reduced separately (worst = any model,
    majority = modal with the worse value breaking a tie), required if either is."""
    flags = [f for f in raw if isinstance(f, dict)]
    if not flags:
        return None
    def reg(key: str) -> bool:
        votes = ["yes" if f.get(key) else "no" for f in flags]
        return _ordinal_consensus(votes, ("no", "yes"), mode) == "yes"
    return reg("faa") or reg("easa")


def _consensus_pack(
    block: dict[str, Any] | None, models: dict[str, tuple], mode: str, raw_alt: list[Any] | None = None,
) -> tuple | None:
    """A baked consensus block, plus the fields it lacks, reduced from the models.

    The baked block is only written when the airport has model data, so an
    empty ``models`` means no block either."""
    if not block or not models:
        return None
    packed = list(_pack(block))
    vals = list(models.values())
    packed[_IDX["wind_gust_kt"]] = _reduce([v[_IDX["wind_gust_kt"]] for v in vals], mode)
    temps = [v[_IDX["temperature_c"]] for v in vals if v[_IDX["temperature_c"]] is not None]
    packed[_IDX["temperature_c"]] = (
        None if not temps else min(temps) if mode == "worst" else int(round(statistics.median(temps)))
    )
    packed[_IDX["alt_required"]] = _alt_consensus(raw_alt or [], mode)
    return tuple(packed)


def project_days_slot(data: dict[str, Any]) -> dict[str, Any]:
    """Keep only what a Days row reads from one forecast-map slot.

    ``airports`` maps ICAO → ``(lat, lon, {mode: tuple}, cat_agreement)``.
    """
    airports: dict[str, tuple] = {}
    for a in data.get("airports") or []:
        icao = a.get("icao")
        if not icao:
            continue
        models = {m: _pack(v) for m, v in (a.get("models") or {}).items() if m in MODELS and v}
        sources: dict[str, tuple] = dict(models)
        raw_alt = [v.get("alt_required") for m, v in (a.get("models") or {}).items() if m in MODELS and v]
        for mode, key in (("worst", "consensus"), ("majority", "consensus_majority")):
            p = _consensus_pack(a.get(key), models, mode, raw_alt)
            if p is not None:
                sources[mode] = p
        agr = ((a.get("consensus") or {}).get("agreement") or {}).get("flight_category")
        airports[icao] = (a.get("lat"), a.get("lon"), sources, agr)
    return {"model_init_times": data.get("model_init_times") or {}, "airports": airports}


def _slot_out(t: tuple) -> dict[str, Any]:
    return {k: t[i] for i, k in enumerate(_F) if k not in ("temperature_c", "freezing_level_ft")}


def _summary(slots: list[tuple | None], hours: list[int]) -> dict[str, Any] | None:
    have = [(h, s) for h, s in zip(hours, slots) if s is not None]
    if not have:
        return None
    ceil = [(s[_IDX["ceiling_ft"]], h) for h, s in have if s[_IDX["ceiling_ft"]] is not None]
    low_ceiling = min(ceil) if ceil else None
    vis = [s[_IDX["visibility_m"]] for _, s in have if s[_IDX["visibility_m"]] is not None]
    winds = [(s[_IDX["wind_speed_kt"]], h, s) for h, s in have if s[_IDX["wind_speed_kt"]] is not None]
    # Strongest sustained wind; the earliest slot wins a tie.
    top = max(winds, key=lambda w: (w[0], -w[1])) if winds else None
    gusts = [s[_IDX["wind_gust_kt"]] for _, s in have if s[_IDX["wind_gust_kt"]] is not None]
    xw = [s[_IDX["crosswind_kt"]] for _, s in have if s[_IDX["crosswind_kt"]] is not None]
    risks = [(_RISK_ORDER.get(s[_IDX["convective_risk"]], 0), -h, s[_IDX["convective_risk"]], h) for h, s in have]
    peak = max(risks)
    temps = [s[_IDX["temperature_c"]] for _, s in have if s[_IDX["temperature_c"]] is not None]
    fzl = [s[_IDX["freezing_level_ft"]] for _, s in have if s[_IDX["freezing_level_ft"]] is not None]
    alts = [s[_IDX["alt_required"]] for _, s in have if s[_IDX["alt_required"]] is not None]
    return {
        "lowest_ceiling_ft": low_ceiling[0] if low_ceiling else None,
        "lowest_ceiling_hour": low_ceiling[1] if low_ceiling else None,
        "lowest_visibility_m": min(vis) if vis else None,
        "max_wind": (
            {"dir_deg": top[2][_IDX["wind_dir_deg"]], "speed_kt": top[0], "hour": top[1],
             "gust_kt": max(gusts) if gusts else None}
            if top else None
        ),
        "max_crosswind_kt": max(xw) if xw else None,
        "convective": {"risk": peak[2], "hour": peak[3]} if peak[0] > 0 else None,
        "alt_required": any(alts) if alts else None,
        "temp_min_c": min(temps) if temps else None,
        "temp_max_c": max(temps) if temps else None,
        "lowest_freezing_level_ft": min(fzl) if fzl else None,
        "worst_category": max((s[0] for _, s in have if s[0]), key=lambda c: _CAT_ORDER.get(c, 0), default=None),
    }


def compute_airport_days(
    icao: str,
    grid: list[tuple[int, list[int]]],
    valid_times: dict[tuple[int, int], datetime],
    slot_data: dict[tuple[int, int], dict[str, Any]],
    status: dict[str, list[Any]],
    now: datetime,
    phase_of: Any,
) -> dict[str, Any]:
    """Pure assembly of the Days payload for one airport.

    ``grid`` is ``[(day, [hours])]``; ``slot_data`` maps ``(day, hour)`` to a
    :func:`project_days_slot` projection (absent = missing); ``phase_of(lat,
    lon, when)`` gives ``day`` / ``twilight`` / ``night``.
    """
    stale = set(status.get("stale") or [])
    lat = lon = None
    init_times: dict[str, str] = {}
    for key in sorted(slot_data):
        entry = slot_data[key]["airports"].get(icao)
        if entry:
            lat, lon = entry[0], entry[1]
            init_times = slot_data[key].get("model_init_times") or {}
            break

    days_out = []
    missing = []
    for day, hours in grid:
        slots_meta = []
        by_mode: dict[str, list[tuple | None]] = {m: [] for m in MODES}
        worst_agr = None
        split = 0
        for h in hours:
            t = valid_times[(day, h)]
            data = slot_data.get((day, h))
            entry = data["airports"].get(icao) if data else None
            if entry is None:
                missing.append(f"D+{day} {h:02d}Z")
            sources = entry[2] if entry else {}
            agr = entry[3] if entry else None
            if agr is not None:
                if worst_agr is None or _AGR_ORDER.get(agr, 0) > _AGR_ORDER.get(worst_agr, 0):
                    worst_agr = agr
                if agr != "consistent":
                    split += 1
            slots_meta.append({
                "hour": h,
                "valid_time": t.isoformat(),
                "phase": phase_of(lat, lon, t) if lat is not None else None,
                "past": t + timedelta(hours=1) < now,
                "agreement": agr,
                "stale": (day, h) in stale,
            })
            for m in MODES:
                by_mode[m].append(sources.get(m))
        modes_out = {}
        for m in MODES:
            if all(s is None for s in by_mode[m]):
                continue
            modes_out[m] = {
                "slots": [None if s is None else _slot_out(s) for s in by_mode[m]],
                "summary": _summary(by_mode[m], hours),
            }
        t0 = valid_times[(day, hours[0])]
        days_out.append({
            "day": day,
            "date": t0.date().isoformat(),
            "hours": hours,
            "models": [m for m in MODELS if m in modes_out],
            "agreement": worst_agr,
            "split_hours": split,
            "slots": slots_meta,
            "modes": modes_out,
        })

    out: dict[str, Any] = {
        "icao": icao,
        "lat": lat,
        "lon": lon,
        "generated_at": now.isoformat(),
        "hours": sorted({h for _, hs in grid for h in hs}),
        "modes": list(MODES),
        "model_init_times": init_times,
        "days": days_out,
    }
    if missing:
        out["missing_slots"] = missing
    return out


def day_grid() -> list[tuple[int, list[int]]]:
    """The map grid as ``[(day, [hours])]``, in order."""
    from weatherbrief.tasks.forecast_grid import day_hour_pairs

    grid: dict[int, list[int]] = {}
    for d, h in day_hour_pairs():
        grid.setdefault(d, []).append(h)
    return [(d, sorted(hs)) for d, hs in sorted(grid.items())]


def build_airport_days(db: Any, icao: str, airports_db_path: str, now: datetime | None = None) -> dict[str, Any]:
    """Load every slot of the grid (bounded, cached) and assemble one airport.

    Raises :class:`AirportNotOnMapError` when the map has data but not for this
    airport. With no map data at all, the payload comes back with ``lat`` None.
    """
    from weatherbrief.tasks.area_outlook import sun_phase
    from weatherbrief.tasks.forecast_grid import forecast_hour_for
    from weatherbrief.tasks.map_queries import load_forecast_slots

    now = now or datetime.now(timezone.utc)
    grid = day_grid()
    valid_times = {(d, h): forecast_hour_for(d, h, now=now) for d, hs in grid for h in hs}
    slot_data, status = load_forecast_slots(
        db, valid_times, airports_db_path, project=project_days_slot, project_id=PROJECT_ID,
    )
    slots = [s["airports"] for s in slot_data.values()]
    if any(slots) and not any(icao in airports for airports in slots):
        raise AirportNotOnMapError(icao)
    return compute_airport_days(icao, grid, valid_times, slot_data, status, now, sun_phase)
