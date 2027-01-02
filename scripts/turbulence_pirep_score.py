"""Score wind-shear turbulence signals against the #1003 collector's US PIREPs.

``icing_pirep_collector.py score-turbulence`` prints this. It asks whether
E-Shear, in the product's units and in Dutton's, points at the places where
pilots reported turbulence, next to its two parts, Richardson and plain wind
speed. A signal that cannot beat plain wind adds nothing.

Choices that change the numbers:

- **Smooth** is a report that says NEG. **Turbulent** is MOD or worse. LGT and
  LGT-MOD are shown, and left out of the ranking numbers.
- **Altitude.** A stated layer up to ``MAX_LAYER_FT`` thick, else the flight
  level. Climb or descent reports without a layer are left out. Flight levels
  are moved onto the model's height, as in ``icing_pirep_score``.
- **The layer between two model levels that holds the report** is scored (the
  worst one for a stated layer), not the 1,000 ft bands the chart draws.
- **Horizontal shear** is the mean over the four neighbouring 0.25° cells. The
  product uses the previous and next route point, about the same distance.
- **Levels below the model's ground** are dropped. Height above ground uses
  the height of the surface pressure.

**Wind steps** (#1179): below 3,000 ft above ground, the share of smooth,
light and moderate-or-worse reports per step of ECMWF wind at the report's
height, for all aircraft and for piston aircraft (SEP and MEP, from the ICAO
type table). This is the table behind the turbulence card's windy line
(§114); rerun it on summer reports before the line changes any colour.

``rank`` is the chance that a turbulent report scores higher than a smooth one
(0.50 = no information). Pilots report bumps more readily than smooth air, so
compare signals with each other; do not read the shares as the atmosphere's.
Ranges resample whole days.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

import numpy as np

import sld_pirep_hindcast as hc
from icing_pirep_score import MODEL, aircraft_class, is_climb_or_descent, model_altitude_ft

MAX_LAYER_FT = 6000
BOOTSTRAP_DRAWS = 200
#: Share of smooth reports flagged when signals are compared at equal cost.
FALSE_RATE = 0.05
#: Reported intensity -> 0 smooth, 1 light, 2 moderate, 3 severe.
INTENSITY = {"NEG": 0, "SMTH-LGT": 1, "LGT": 1, "LGT-MOD": 1, "MOD": 2,
             "MOD-SEV": 3, "SEV": 3, "MOD-EXTM": 3, "SEV-EXTM": 3, "EXTM": 3}
CLASSES = ("smooth", "light", "moderate", "severe")
SIGNALS = ("E-Shear", "E-Shear, Dutton units", "vertical shear", "horizontal shear", "Richardson", "wind speed")
BANDS = (("All heights", -math.inf, math.inf), ("Below 3,000 ft above ground", -math.inf, 3000),
         ("3,000 to 10,000 ft above ground", 3000, 10000), ("Above 10,000 ft above ground", 10000, math.inf))
#: E tiers printed per reported class. 160 is Dutton's severe, not drawn (§113).
E_TIERS = (40, 80, 160)
_DEG_M = 111_195.0
#: Wind steps (kt) of the low-level table (#1179, §114): lower bounds.
WIND_STEPS_KT = (0, 10, 15, 20, 25, 30, 35, 45)
#: The low-level table's height band, above the model's ground.
LOW_BAND_FT = 3000
PISTON = ("SEP", "MEP")


@dataclass
class TurbulenceData:
    days: list[str] = field(default_factory=list)
    intensity: list[int] = field(default_factory=list)
    agl_ft: list[float] = field(default_factory=list)
    signals: list[tuple[float, ...]] = field(default_factory=list)
    #: SEP / MEP / SET / MET / JET from the ICAO type, None when unknown.
    aircraft: list[str | None] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)


def worst_layer(turb_json: str) -> dict | None:
    """The report's most intense turbulence group, None if none is readable."""
    layers = [t for t in json.loads(turb_json) if t.get("int") in INTENSITY]
    return max(layers, key=lambda t: INTENSITY[t["int"]], default=None)


def report_range(layer: dict, alt_ft: float | None, flt_lvl_type: str | None,
                 report: str | None) -> tuple[float, float] | None:
    """(low, high) ft as reported; None when the altitude is not known."""
    base, top = layer.get("base_ft"), layer.get("top_ft")
    if base is not None and top is not None:
        low, high = sorted((base, top))
        return (low, high) if high - low <= MAX_LAYER_FT else None
    if base is not None or top is not None or not alt_ft or is_climb_or_descent(flt_lvl_type, report):
        return None
    return alt_ft, alt_ft


def ground_ft(levels: list[tuple[int, dict]], surface_hpa: float) -> float:
    """Height of the surface pressure, from levels sorted ground up."""
    for (p1, a), (p2, b) in zip(levels, levels[1:]):
        if p1 >= surface_hpa >= p2:
            f = math.log(p1 / surface_hpa) / math.log(p1 / p2)
            return (a["gh"] + (b["gh"] - a["gh"]) * f) * hc.FT_PER_M
    return (levels[0][1]["gh"] - 8000.0 * math.log(surface_hpa / levels[0][0])) * hc.FT_PER_M


def signals_at(cols: dict, cell: tuple[int, int], lat: float, low_ft: float, high_ft: float,
               levels: list[tuple[int, dict]]) -> tuple[float, ...] | None:
    """SIGNALS for the model layers holding low..high (nearest one if outside)."""
    from weatherbrief.analysis.sounding.e_shear import _HWS_SCALE, _MS_TO_KT, _VWS_SCALE, _e_parameter

    layers = []
    for (p1, a), (p2, b) in zip(levels, levels[1:]):
        dz = b["gh"] - a["gh"]
        if dz <= 0:
            continue
        vertical = math.hypot(b["u"] - a["u"], b["v"] - a["v"]) / dz
        theta1, theta2 = a["t"] * (1000 / p1) ** 0.2857, b["t"] * (1000 / p2) ** 0.2857
        n2 = 9.80665 * (theta2 - theta1) / dz / ((theta1 + theta2) / 2)
        sides = []
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            near = cols.get((cell[0] + dy, (cell[1] + dx) % 1440), {}).get("levels", {}).get(str(p2), {})
            if near.get("u") is not None and near.get("v") is not None:
                metres = 0.25 * _DEG_M * (math.cos(math.radians(lat)) if dx else 1.0)
                sides.append(math.hypot(near["u"] - b["u"], near["v"] - b["v"]) / metres)
        horizontal = sum(sides) / len(sides) if sides else 0.0
        layers.append((a["gh"] * hc.FT_PER_M, b["gh"] * hc.FT_PER_M, (
            _e_parameter(horizontal * _HWS_SCALE, vertical * _VWS_SCALE),
            _e_parameter(horizontal * 1e5, vertical * 1e3),
            vertical * 1e3, horizontal * 1e5,
            -n2 / max(vertical ** 2, 1e-8),  # negated: higher is rougher, like the others
            math.hypot(b["u"], b["v"]) * _MS_TO_KT)))
    if not layers:
        return None
    hit = [s for bottom, top, s in layers if bottom <= high_ft and top >= low_ft]
    if not hit:
        mid = (low_ft + high_ft) / 2
        hit = [min(layers, key=lambda q: min(abs(q[0] - mid), abs(q[1] - mid)))[2]]
    return tuple(max(v) for v in zip(*hit))


def collect(conn: sqlite3.Connection, start: date | None = None, end: date | None = None) -> TurbulenceData:
    data = TurbulenceData()
    for (valid,) in conn.execute(
            "SELECT valid FROM fetches WHERE model=? AND status='ok' ORDER BY valid", (MODEL,)).fetchall():
        day = hc._parse_iso(valid).date()
        if start and day < start or end and day > end:
            continue
        grid, cols = hc._load_columns(conn, MODEL, valid)
        if grid is not None:
            _collect_hour(conn, data, valid, grid, cols)
    return data


def _collect_hour(conn, data: TurbulenceData, valid: str, grid, cols: dict) -> None:
    for lat, lon, alt_ft, report, flt_lvl_type, turb_json, aircraft in conn.execute(
            "SELECT p.lat, p.lon, p.alt_ft, p.report, d.flt_lvl_type, d.turb_json, p.aircraft FROM pireps p"
            " JOIN samples s ON s.pirep_id = p.id AND s.model = ? AND s.status = 'ok'"
            " JOIN pirep_details d ON d.pirep_id = p.id"
            " WHERE s.valid = ? AND d.turb_json IS NOT NULL", (MODEL, valid)).fetchall():
        layer = worst_layer(turb_json)
        if layer is None or flt_lvl_type == "GRND":
            data.skipped["on the ground or unreadable"] += 1
            continue
        where = report_range(layer, alt_ft, flt_lvl_type, report)
        if where is None:
            data.skipped["altitude unknown"] += 1
            continue
        cell = grid.index(lat, lon)
        column = cols.get(cell)
        surface = column and column["sfc"].get("sp")
        levels = sorted(((int(p), v) for p, v in column["levels"].items()
                         if all(v.get(k) is not None for k in ("u", "v", "t", "gh"))), reverse=True,
                        key=lambda q: q[0]) if column else []
        if not surface or len(levels) < 2:
            data.skipped["no model column"] += 1
            continue
        ground = ground_ft(levels, surface / 100.0)
        low, high = (model_altitude_ft(column["levels"], ft) for ft in where)
        if (low + high) / 2 < ground - 300:
            data.skipped["below the model's ground"] += 1
            continue
        signals = signals_at(cols, cell, lat, low, high, [q for q in levels if q[0] < surface / 100.0])
        if signals is None:
            data.skipped["no model column"] += 1
            continue
        data.days.append(valid[:10])
        data.intensity.append(INTENSITY[layer["int"]])
        data.agl_ft.append((low + high) / 2 - ground)
        data.signals.append(signals)
        data.aircraft.append(aircraft_class(aircraft))


def rank(high: np.ndarray, low: np.ndarray) -> float:
    """Chance that a value of ``high`` exceeds one of ``low`` (ties count half)."""
    if not len(high) or not len(low):
        return math.nan
    ordered = np.sort(low)
    below, upto = np.searchsorted(ordered, high, "left"), np.searchsorted(ordered, high, "right")
    return float((below + upto).mean() / 2 / len(low))


def caught(rough: np.ndarray, smooth: np.ndarray) -> float:
    """Share of ``rough`` above the level that flags FALSE_RATE of ``smooth``."""
    return float((rough > np.quantile(smooth, 1 - FALSE_RATE)).mean()) if len(rough) and len(smooth) else math.nan


def wind_steps(data: TurbulenceData, piston_only: bool = False) -> list[tuple[str, int, float, float, float]]:
    """(step, reports, smooth, light, moderate or worse) below LOW_BAND_FT.

    The wind is ECMWF's at the report's height (the ``wind speed`` signal).
    Shares are of the step's reports; empty steps are left out.
    """
    wind_idx = SIGNALS.index("wind speed")
    rows = []
    for k, low in enumerate(WIND_STEPS_KT):
        high = WIND_STEPS_KT[k + 1] if k + 1 < len(WIND_STEPS_KT) else math.inf
        cls = [c for c, agl, sig, ac in zip(data.intensity, data.agl_ft, data.signals, data.aircraft)
               if agl < LOW_BAND_FT and low <= sig[wind_idx] < high
               and (not piston_only or ac in PISTON)]
        if not cls:
            continue
        n = len(cls)
        label = f"{low} and more" if high == math.inf else (f"under {high}" if low == 0 else f"{low} to {high}")
        rows.append((label, n, cls.count(0) / n, cls.count(1) / n, sum(c >= 2 for c in cls) / n))
    return rows


def format_wind_steps(data: TurbulenceData) -> list[str]:
    out = [f"\nWind at the report's height, below {LOW_BAND_FT:,} ft above ground (#1179)"]
    for title, piston in (("All aircraft", False), ("Piston (SEP, MEP)", True)):
        rows = wind_steps(data, piston_only=piston)
        out.append(f"  {title}")
        if not rows:
            out.append("    too few reports")
            continue
        out.append(f"    {'wind kt':<14}{'reports':>8}{'smooth':>8}{'light':>8}{'moderate+':>11}")
        for label, n, s, lt, m in rows:
            out.append(f"    {label:<14}{n:>8}{s:>8.0%}{lt:>8.0%}{m:>11.0%}")
    return out


def format_score(data: TurbulenceData) -> str:
    day, cls, agl = np.array(data.days), np.array(data.intensity), np.array(data.agl_ft)
    x = np.array(data.signals, float).reshape(-1, len(SIGNALS))
    out = [f"ECMWF vs US PIREPs: {len(cls)} turbulence reports scored over {len(set(data.days))} days."]
    if data.skipped:
        out.append("Not scored: " + ", ".join(f"{k} {v}" for k, v in data.skipped.most_common()))
    for title, low, high in BANDS:
        m = (agl >= low) & (agl < high)
        smooth, rough = m & (cls == 0), m & (cls >= 2)
        counts = ", ".join(f"{c} {int((m & (cls == i)).sum())}" for i, c in enumerate(CLASSES))
        out.append(f"\n{title} ({counts})")
        if not smooth.any() or not rough.any():
            out.append("  too few reports")
            continue
        rows = {d: np.flatnonzero(m & (day == d)) for d in np.unique(day[m])}
        keys, rng = list(rows), np.random.default_rng(1003)
        draws = []
        for _ in range(BOOTSTRAP_DRAWS):
            pick = np.concatenate([rows[keys[i]] for i in rng.integers(len(keys), size=len(keys))])
            s, r = pick[cls[pick] == 0], pick[cls[pick] >= 2]
            draws.append([rank(x[r, k], x[s, k]) for k in range(len(SIGNALS))])
        d = np.array(draws)
        out.append(f"  {'':<24}{'rank':>5}  {'minus E-Shear, 95%':<20}{'caught at 5% false':>19}{'severe over moderate':>22}")
        for k, name in enumerate(SIGNALS):
            lo, hi = np.nanpercentile(d[:, k] - d[:, 0], [2.5, 97.5])
            diff = "" if k == 0 else f"[{lo:+.2f}, {hi:+.2f}]"
            sev = rank(x[m & (cls == 3), k], x[m & (cls == 2), k])
            out.append(f"  {name:<24}{rank(x[rough, k], x[smooth, k]):>5.2f}  {diff:<20}"
                       f"{caught(x[rough, k], x[smooth, k]):>19.0%}{sev:>22.2f}")
        out.append(f"  Share of reports with E at or above {' / '.join(map(str, E_TIERS))}:")
        for k in (0, 1):
            shares = []
            for i, c in enumerate(CLASSES):
                e = x[m & (cls == i), k]
                shares.append(f"{c} " + (" / ".join(f"{(e >= t).mean():.0%}" for t in E_TIERS) if len(e) else "-"))
            out.append(f"    {SIGNALS[k]:<24}" + ", ".join(shares))
    out.extend(format_wind_steps(data))
    out.append("\nrank: chance that a moderate or worse report scores higher than a smooth one (0.50 = no information)."
               "\nsevere over moderate: the same, between severe and moderate reports.")
    return "\n".join(out)
