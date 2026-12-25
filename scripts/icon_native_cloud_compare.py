#!/usr/bin/env python3
"""ICON low cloud: pressure-level layers vs native-level layers vs METARs (#1132).

A study script, not product code: nothing imports it. It tests one suspicion:
the drawn ICON cloud layers are built after ``CLC`` is interpolated from the
model's native levels to ``EXTENDED_PRESSURE_LEVELS`` (25 hPa apart, about
700 ft near the ground, lowest 1000 hPa). A thin stratus layer can fall
between two of those levels, and with a high QNH nothing below the 1000 hPa
level (about 950 ft up at QNH 1035) can be seen at all.

For the same ICON run and the same airport it builds the cloud layers twice
with the product's own builder (``build_nwp_cloud_layers_from_fraction``, the
same FEW / SCT / BKN / OVC thresholds and edge interpolation):

- ``pressure``: ``CLC`` and height interpolated to the 28 pressure levels with
  the product's own interpolation (``interpolate_columns_to_pressure_levels``),
  which is what briefings draw today;
- ``native``: one level per native model level, no resampling;

and reads ICON's own ``CEILING`` field as a third answer. The model ceiling is
the base of the lowest BKN or OVC layer, in ft above the model surface. Each is
scored against the METAR ceiling (lowest BKN / OVC / VV) for "ceiling below
1,500 ft": hits, misses, false alarms, CSI, and the base error on hits.

DWD keeps a run for about a day, so past mornings cannot be fetched: the data
is collected going forward, one small file per model and run.

Commands::

    probe    check that every file collect needs exists for a run (HEAD only)
    collect  METARs for the watchlist, then ICON-EU and ICON-D2 P, CLC (lowest
             model levels), CEILING and HHL at those airports for the chosen
             morning valid times; one JSON file per model and run
    status   runs collected, steps missed, samples per model, METARs on file
    score    the comparison table, per model, with the day mix and QNH split

Runs on the Mac mini from a LaunchDaemon (``aero.flyfun.icon-low-cloud``, runner
``~/bin/flyfun-icon-low-cloud.sh``, both kept in the owner's scripts repo) at
10:15 and 14:15 UTC: after the 09Z METARs, for the 00Z run. The second pass only
fills steps the first one missed, before DWD drops the run. A pass that leaves a
step missing exits non-zero.

Output lives under ``--out`` (default ``$DATA_DIR/icon_native_cloud``): a few MB
a day, no GRIB kept, nothing pruned. Delete the directory when the study ends.
Heights come from DWD's HHL (geometric height of the half levels) for both
methods, so the only difference between them is the vertical sampling.
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import requests

from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction
from weatherbrief.fetch.grib.icon_eu_levels import (
    bounds_for_field,
    interpolate_columns_to_pressure_levels,
)
from weatherbrief.fetch.variables import EXTENDED_PRESSURE_LEVELS
from weatherbrief.models.analysis import CloudCoverage, PressureLevelData

logger = logging.getLogger("icon_native_cloud")

AWC_METARS = "https://aviationweather.gov/api/data/metar"
#: AWC cuts every answer at this many reports, silently.
AWC_MAX_ROWS = 400
#: Stations per request: one hour of reports is 2-3 each, well under the cap.
AWC_BATCH = 100
AWC_TRIES = 4

M_TO_FT = 3.28084
#: The event scored: a ceiling below this, ft above ground.
LOW_CEILING_FT = 1500
#: A METAR matches a model valid time when it is this close.
METAR_MATCH_MIN = 20
#: ICON's "no ceiling" fill is 20,000 gpm; anything at or above this is none.
NO_CEILING_M = 9999.0
#: High-pressure split of the report (hPa, METAR QNH).
HIGH_QNH_HPA = 1025.0
#: A morning is a "low cloud morning" for a model when at least this share of
#: its matched stations report a ceiling below LOW_CEILING_FT.
STRATUS_DAY_SHARE = 0.10
#: Clear mornings are judged per country (ICAO prefix): somewhere in Europe is
#: always low in winter, so the whole area is never clear. A country is clear
#: when at most this share of its stations is low, and is only judged with
#: CLEAR_MIN_STATIONS or more.
CLEAR_DAY_SHARE = 0.02
CLEAR_MIN_STATIONS = 10
#: The report's terrain split: the METAR base is above the station, the model
#: base above the model's terrain, so a larger gap (m) shifts one against the
#: other by as much as the effect under test.
TERRAIN_GAP_M = 60.0

#: Native full levels fetched per model (numbered top-down, the last is the
#: lowest). Both reach well above the low band: ICON-EU 45 and ICON-D2 30 sit
#: around 5-6 km, so the low and mid decks are whole in both methods.
MODEL_LEVELS: dict[str, range] = {
    "icon-eu": range(45, 75),
    "icon-d2": range(30, 66),
}
DEFAULT_RUN_HOUR = 0
DEFAULT_VALID_HOURS = (6, 9)

_BKN_OR_MORE = (CloudCoverage.BKN, CloudCoverage.OVC)


# --------------------------------------------------------------------------
# Columns and layers (pure, tested)
# --------------------------------------------------------------------------


@dataclass
class Column:
    """One model column at one airport and valid time, native levels top-down."""

    p_pa: list[float]
    clc_pct: list[float]
    z_m: list[float]          # full-level geometric height above MSL
    surface_m: float          # model terrain height (lowest half level)


def full_level_heights(hhl_by_level: dict[int, float], levels: range) -> tuple[list[float], float] | None:
    """Full-level heights (mean of the two half levels) and the surface height.

    Full level ``k`` lies between half levels ``k`` (above) and ``k + 1``
    (below); the last half level is the model terrain. None when any half
    level is missing.
    """
    needed = list(levels) + [levels[-1] + 1]
    if any(hhl_by_level.get(k) is None for k in needed):
        return None
    z = [0.5 * (hhl_by_level[k] + hhl_by_level[k + 1]) for k in levels]
    return z, float(hhl_by_level[levels[-1] + 1])


def native_levels(col: Column) -> list[PressureLevelData]:
    """The column as the layer builder's input, one entry per native level.

    Bottom-up: the builder sorts on whole-hPa pressure with a stable sort, so
    two levels that round to the same hPa keep this order (lower one first).
    """
    out = []
    for p, c, z in reversed(list(zip(col.p_pa, col.clc_pct, col.z_m))):
        if not (math.isfinite(p) and math.isfinite(c) and math.isfinite(z)):
            continue
        out.append(PressureLevelData(
            pressure_hpa=int(round(p / 100.0)),
            cloud_area_fraction_pct=min(max(c, 0.0), 100.0),
            geopotential_height_m=z,
        ))
    return out


def pressure_levels(
    col: Column, targets_hpa: list[int] | None = None,
) -> list[PressureLevelData]:
    """The column resampled to the product's pressure levels.

    ``CLC`` goes through the product's interpolation with its bounds; height
    through the same log-pressure interpolation unclamped. Targets outside the
    column (below ground, or above its top) are left out, as in the product.
    """
    targets = list(targets_hpa or EXTENDED_PRESSURE_LEVELS)
    p = np.array([col.p_pa], dtype=np.float64)
    clc = interpolate_columns_to_pressure_levels(
        p, np.array([col.clc_pct], dtype=np.float64), targets,
        bounds=bounds_for_field("cloud_area_fraction_pct"),
    )[0]
    z = interpolate_columns_to_pressure_levels(
        p, np.array([col.z_m], dtype=np.float64), targets,
    )[0]
    return [
        PressureLevelData(
            pressure_hpa=t, cloud_area_fraction_pct=clc[t], geopotential_height_m=z[t],
        )
        for t in targets if t in clc and t in z
    ]


def ceiling_agl_ft(levels: list[PressureLevelData], surface_m: float) -> float | None:
    """Base of the lowest BKN / OVC layer in ft above the model surface."""
    layers = build_nwp_cloud_layers_from_fraction(levels) or []
    bases = [ly.base_ft for ly in layers if ly.coverage in _BKN_OR_MORE]
    if not bases:
        return None
    return max(0.0, min(bases) - surface_m * M_TO_FT)


def lowest_level_agl_ft(levels: list[PressureLevelData], surface_m: float) -> float | None:
    """Height of the column's lowest level above the model surface (ft)."""
    hs = [lv.geopotential_height_m for lv in levels if lv.geopotential_height_m is not None]
    if not hs:
        return None
    return min(hs) * M_TO_FT - surface_m * M_TO_FT


def icon_ceiling_agl_ft(ceiling_m: float | None, surface_m: float) -> float | None:
    """ICON's CEILING (m above MSL) in ft above the model surface, None = none."""
    if ceiling_m is None or not math.isfinite(ceiling_m) or ceiling_m >= NO_CEILING_M:
        return None
    return max(0.0, (ceiling_m - surface_m) * M_TO_FT)


# --------------------------------------------------------------------------
# METARs (pure, tested)
# --------------------------------------------------------------------------

_VV = re.compile(r"\bVV(\d{3})\b")
_NO_CLOUD = re.compile(r"\b(CAVOK|NSC|NCD|SKC|CLR)\b")
_CLOUD_GROUP = re.compile(r"\b(FEW|SCT|BKN|OVC)(\d{3})")


def metar_ceiling_ft(entry: dict) -> tuple[bool, float | None]:
    """``(known, ceiling ft AGL or None)`` from one AWC JSON METAR.

    Ceiling = lowest BKN / OVC / VV base. ``known`` is False when the report
    says nothing usable about cloud (no groups, no CAVOK / NSC / NCD / SKC).
    """
    raw = str(entry.get("rawOb") or "")
    bases: list[float] = []
    groups = 0
    for cl in entry.get("clouds") or []:
        cover = str(cl.get("cover") or "").upper()
        base = cl.get("base")
        if cover in ("FEW", "SCT", "BKN", "OVC", "OVX", "VV"):
            groups += 1
        if cover in ("BKN", "OVC", "OVX", "VV") and isinstance(base, (int, float)):
            bases.append(float(base))
    m = _VV.search(raw)
    if m:
        bases.append(float(int(m.group(1)) * 100))
        groups += 1
    if not groups:
        groups = len(_CLOUD_GROUP.findall(raw))
    if bases:
        return True, min(bases)
    if groups or _NO_CLOUD.search(raw):
        return True, None
    return False, None


def metar_time(entry: dict) -> datetime | None:
    t = entry.get("obsTime")
    if isinstance(t, (int, float)):
        return datetime.fromtimestamp(t, UTC)
    rt = entry.get("reportTime")
    if isinstance(rt, str):
        try:
            return datetime.fromisoformat(rt.replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            return None
    return None


def match_metar(obs: list[dict], valid: datetime) -> dict | None:
    """The METAR closest to ``valid`` within METAR_MATCH_MIN minutes."""
    best, best_dt = None, None
    for e in obs:
        t = metar_time(e)
        if t is None:
            continue
        dt = abs((t - valid).total_seconds())
        if dt <= METAR_MATCH_MIN * 60 and (best_dt is None or dt < best_dt):
            best, best_dt = e, dt
    return best


# --------------------------------------------------------------------------
# Scoring (pure, tested)
# --------------------------------------------------------------------------

METHODS = ("pressure", "native", "icon_ceiling")


@dataclass
class Tally:
    hits: int = 0
    misses: int = 0
    false_alarms: int = 0
    correct_neg: int = 0
    base_err: list[float] = field(default_factory=list)

    def add(self, obs_low: bool, model_low: bool, err: float | None) -> None:
        if obs_low and model_low:
            self.hits += 1
            if err is not None:
                self.base_err.append(err)
        elif obs_low:
            self.misses += 1
        elif model_low:
            self.false_alarms += 1
        else:
            self.correct_neg += 1

    @property
    def n(self) -> int:
        return self.hits + self.misses + self.false_alarms + self.correct_neg

    def pod(self) -> float | None:
        d = self.hits + self.misses
        return self.hits / d if d else None

    def far(self) -> float | None:
        d = self.hits + self.false_alarms
        return self.false_alarms / d if d else None

    def csi(self) -> float | None:
        d = self.hits + self.misses + self.false_alarms
        return self.hits / d if d else None

    def bias_ft(self) -> float | None:
        return float(np.median(self.base_err)) if self.base_err else None

    def mae_ft(self) -> float | None:
        return float(np.mean(np.abs(self.base_err))) if self.base_err else None


def is_low(ceiling_ft: float | None) -> bool:
    return ceiling_ft is not None and ceiling_ft < LOW_CEILING_FT


def score_sample(col: Column, ceiling_m: float | None) -> dict[str, float | None]:
    """Model ceiling (ft AGL, None = none) per method, plus diagnostics."""
    pl = pressure_levels(col)
    nl = native_levels(col)
    return {
        "pressure": ceiling_agl_ft(pl, col.surface_m),
        "native": ceiling_agl_ft(nl, col.surface_m),
        "icon_ceiling": icon_ceiling_agl_ft(ceiling_m, col.surface_m),
        "lowest_pressure_level_ft": lowest_level_agl_ft(pl, col.surface_m),
    }


@dataclass
class Scored:
    model: str
    day: date
    valid: datetime
    icao: str
    obs_ft: float | None
    qnh_hpa: float | None
    model_ft: dict[str, float | None]
    #: |station elevation - model terrain| in m; None when AWC gives no elevation.
    terrain_gap_m: float | None = None


def tally(rows: list[Scored], pred=lambda r: True) -> dict[str, Tally]:
    out = {m: Tally() for m in METHODS}
    for r in rows:
        if not pred(r):
            continue
        obs_low = is_low(r.obs_ft)
        for m in METHODS:
            mf = r.model_ft.get(m)
            err = (mf - r.obs_ft) if (mf is not None and r.obs_ft is not None) else None
            out[m].add(obs_low, is_low(mf), err)
    return out


def region(icao: str) -> str:
    """The station's country, as its ICAO prefix."""
    return icao[:2]


def clear_regions(low_by_station: dict[str, bool]) -> list[str]:
    """Countries with enough stations and (almost) no low ceiling that morning."""
    by: dict[str, list[bool]] = defaultdict(list)
    for icao, low in low_by_station.items():
        by[region(icao)].append(low)
    return sorted(
        reg for reg, lows in by.items()
        if len(lows) >= CLEAR_MIN_STATIONS and sum(lows) / len(lows) <= CLEAR_DAY_SHARE
    )


def classify_days(rows: list[Scored]) -> dict[tuple[str, date], dict]:
    """Per model and day: stations, share low, mean QNH, kind, clear countries."""
    by: dict[tuple[str, date], dict[str, list[Scored]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by[(r.model, r.day)][r.icao].append(r)
    out = {}
    for key, stations in by.items():
        low_st = [s for s, rs in stations.items() if any(is_low(x.obs_ft) for x in rs)]
        qnh = [x.qnh_hpa for s in low_st for x in stations[s] if x.qnh_hpa is not None]
        share = len(low_st) / len(stations) if stations else 0.0
        kind = "low cloud" if share >= STRATUS_DAY_SHARE else "other"
        out[key] = {
            "stations": len(stations), "low": len(low_st), "share": share,
            "qnh_low": float(np.mean(qnh)) if qnh else None, "kind": kind,
            "clear_regions": clear_regions({s: s in low_st for s in stations}),
        }
    return out


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{100 * v:.0f}%"


def _ft(v: float | None) -> str:
    return "-" if v is None else f"{v:+.0f}" if v else "0"


def _table(title: str, t: dict[str, Tally]) -> list[str]:
    lines = [
        f"**{title}**", "",
        "| method | n | hits | misses | false alarms | POD | FAR | CSI | median base error ft | mean abs error ft |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m in METHODS:
        x = t[m]
        mae = "-" if x.mae_ft() is None else f"{x.mae_ft():.0f}"
        lines.append(
            f"| {m} | {x.n} | {x.hits} | {x.misses} | {x.false_alarms} | {_pct(x.pod())} "
            f"| {_pct(x.far())} | {_pct(x.csi())} | {_ft(x.bias_ft())} | {mae} |"
        )
    return lines + [""]


def render_report(rows: list[Scored], brief: bool = False) -> str:
    """Markdown: per model the day mix, the overall table and its splits.

    ``brief`` keeps the day counts, the overall table and the miss count, for
    the experiments check.
    """
    days = classify_days(rows)
    out: list[str] = [
        "# ICON low cloud: pressure vs native levels (#1132)", "",
        f"Event: METAR ceiling (lowest BKN / OVC / VV) below {LOW_CEILING_FT} ft. "
        f"Model ceiling: lowest BKN / OVC layer base above the model surface. "
        f"`icon_ceiling` is DWD's CEILING field.", "",
    ]
    for model in sorted({r.model for r in rows}):
        mrows = [r for r in rows if r.model == model]
        mdays = {d: v for (m, d), v in days.items() if m == model}
        n_low = sum(v["kind"] == "low cloud" for v in mdays.values())
        n_low_hq = sum(
            v["kind"] == "low cloud" and v["qnh_low"] is not None and v["qnh_low"] > HIGH_QNH_HPA
            for v in mdays.values()
        )
        # Counted in days: two countries clear on one morning are one weather case.
        n_clear = sum(bool(v["clear_regions"]) for v in mdays.values())
        clear_n = Counter(reg for v in mdays.values() for reg in v["clear_regions"])
        clear_txt = ", ".join(f"{reg} {n}" for reg, n in clear_n.most_common()) or "none"
        ready = n_low >= 5 and n_clear >= 5 and n_low_hq >= 1
        out += [
            f"## {model}", "",
            f"Mornings: {len(mdays)} ({n_low} low cloud, {n_low_hq} of them with mean QNH > "
            f"{HIGH_QNH_HPA:.0f}; {n_clear} with a clear country: {clear_txt}). Issue minimum (5 low cloud incl. some high "
            f"QNH, 5 clear): {'met' if ready else 'not met yet'}.", "",
        ]
        day_table = [
            "| day | stations | low ceiling | share | mean QNH (low stations) | kind | clear countries |",
            "|---|---|---|---|---|---|---|",
        ]
        for d in sorted(mdays):
            v = mdays[d]
            q = "-" if v["qnh_low"] is None else f"{v['qnh_low']:.0f}"
            day_table.append(
                f"| {d} | {v['stations']} | {v['low']} | {_pct(v['share'])} | {q} | {v['kind']} "
                f"| {', '.join(v['clear_regions']) or '-'} |"
            )
        if not brief:
            out += day_table + [""]
        out += _table("All samples", tally(mrows))
        splits = _table(
            f"QNH above {HIGH_QNH_HPA:.0f} hPa",
            tally(mrows, lambda r: r.qnh_hpa is not None and r.qnh_hpa > HIGH_QNH_HPA),
        )
        splits += _table(
            "Low cloud mornings only",
            tally(mrows, lambda r: mdays.get(r.day, {}).get("kind") == "low cloud"),
        )
        splits += _table(
            "Clear countries only (almost nothing to hit: read the false alarm count, not FAR)",
            tally(mrows, lambda r: region(r.icao) in mdays[r.day]["clear_regions"]),
        )
        splits += _table(
            f"Model terrain within {TERRAIN_GAP_M:.0f} m of the station",
            tally(mrows, lambda r: r.terrain_gap_m is not None and r.terrain_gap_m <= TERRAIN_GAP_M),
        )
        if not brief:
            out += splits
        # Why the pressure method misses: the METAR ceiling under its lowest level.
        miss = [
            r for r in mrows
            if is_low(r.obs_ft) and not is_low(r.model_ft.get("pressure"))
            and is_low(r.model_ft.get("native"))
        ]
        under = [
            r for r in miss
            if r.model_ft.get("lowest_pressure_level_ft") is not None
            and r.obs_ft is not None and r.obs_ft < r.model_ft["lowest_pressure_level_ft"]
        ]
        out += [
            f"Native hits that the pressure method misses: {len(miss)}; of those, "
            f"{len(under)} have the METAR ceiling below the lowest pressure level "
            f"(the 1000 hPa level sits above the ground).", "",
        ]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt") as fh:
        json.dump(obj, fh, separators=(",", ":"))
    tmp.replace(path)


def _read_json(path: Path):
    with gzip.open(path, "rt") as fh:
        return json.load(fh)


def run_path(out: Path, model: str, run: datetime) -> Path:
    return out / model / f"{run:%Y%m%d%H}.json.gz"


def load_metars(out: Path) -> dict[str, list[dict]]:
    """Every METAR on file by station, deduplicated on (station, obs time)."""
    seen: set[tuple[str, object]] = set()
    by: dict[str, list[dict]] = defaultdict(list)
    for path in sorted((out / "metars").glob("*.json.gz")):
        for e in _read_json(path):
            key = (e.get("icaoId"), e.get("obsTime") or e.get("reportTime"))
            if key in seen or not e.get("icaoId"):
                continue
            seen.add(key)
            by[e["icaoId"]].append(e)
    return by


def load_scored(out: Path, start: date | None = None, end: date | None = None) -> list[Scored]:
    metars = load_metars(out)
    rows: list[Scored] = []
    for model in MODEL_LEVELS:
        for path in sorted((out / model).glob("*.json.gz")):
            doc = _read_json(path)
            for vs in doc.get("valid", []):
                valid = datetime.fromisoformat(vs["valid"])
                if start and valid.date() < start or end and valid.date() > end:
                    continue
                for s in vs["samples"]:
                    m = match_metar(metars.get(s["icao"], []), valid)
                    if m is None:
                        continue
                    known, obs_ft = metar_ceiling_ft(m)
                    if not known:
                        continue
                    col = Column(s["p"], s["clc"], s["z"], s["surface_m"])
                    q, elev = m.get("altim"), m.get("elev")
                    rows.append(Scored(
                        model=model, day=valid.date(), valid=valid, icao=s["icao"],
                        obs_ft=obs_ft, qnh_hpa=float(q) if isinstance(q, (int, float)) else None,
                        model_ft=score_sample(col, s.get("ceiling_m")),
                        terrain_gap_m=(abs(elev - s["surface_m"])
                                       if isinstance(elev, (int, float)) else None),
                    ))
    return rows


# --------------------------------------------------------------------------
# Network (collect / probe)
# --------------------------------------------------------------------------


def watchlist_icaos() -> list[str]:
    from weatherbrief.tasks.airport_watchlist import get_configs_dir, load_watchlist

    return sorted({i for v in load_watchlist(get_configs_dir()).values() for i in v})


def valid_times(run: datetime, valid_hours: list[int]) -> list[datetime]:
    """The valid times of a run; an hour before the run's is the next day's."""
    return [
        run.replace(hour=vh) + timedelta(days=0 if vh >= run.hour else 1)
        for vh in valid_hours
    ]


def _get_metars(session: requests.Session, icaos: list[str], end: datetime) -> list[dict]:
    """METARs of the hour up to ``end``; AWC's gateway 502s now and then, so retry."""
    for attempt in range(1, AWC_TRIES + 1):
        try:
            r = session.get(
                AWC_METARS,
                params={"ids": ",".join(icaos), "format": "json", "hours": 1,
                        "date": f"{end:%Y%m%d_%H%M}"},
                timeout=60,
            )
            if r.status_code == 204:
                return []
            r.raise_for_status()
            return [e for e in r.json() if isinstance(e, dict) and e.get("icaoId")]
        except requests.RequestException as e:
            if attempt == AWC_TRIES:
                raise
            logger.warning("METAR request failed (%s), retrying", type(e).__name__)
            time.sleep(2 * attempt)
    return []


def fetch_metars(session: requests.Session, icaos: list[str], valids: list[datetime]) -> list[dict]:
    """METARs around each valid time.

    Asked for by date, not as "the last n hours", so a late run still gets
    them, and in batches small enough to stay under AWC's silent row cap; an
    answer that reaches the cap anyway is split.
    """
    out: list[dict] = []
    for valid in valids:
        end = valid + timedelta(minutes=METAR_MATCH_MIN)
        todo = [icaos[i:i + AWC_BATCH] for i in range(0, len(icaos), AWC_BATCH)]
        while todo:
            chunk = todo.pop()
            got = _get_metars(session, chunk, end)
            if len(got) >= AWC_MAX_ROWS and len(chunk) > 1:
                half = len(chunk) // 2
                todo += [chunk[:half], chunk[half:]]
                continue
            out.extend(got)
    return out


def _variant(model: str):
    from weatherbrief.fetch.grib import icon_eu_fetch as ief

    return {"icon-eu": ief.ICON_EU, "icon-d2": ief.ICON_D2}[model]


def _grib_cache_root() -> Path:
    from weatherbrief.paths import data_dir

    return data_dir() / ".cache" / "grib"


def needed_urls(model: str, run: datetime, valid_hours: list[int]) -> list[tuple[str, str]]:
    """(label, URL) of one file of each kind collect downloads."""
    from weatherbrief.fetch.grib import icon_eu_fetch as ief

    v = _variant(model)
    levels = MODEL_LEVELS[model]
    d, h = f"{run:%Y%m%d}", run.hour
    out = [
        ("HHL top", ief.icon_eu_file_url(d, h, 0, levels[0], "hhl", v)),
        ("HHL surface", ief.icon_eu_file_url(d, h, 0, levels[-1] + 1, "hhl", v)),
    ]
    for valid in valid_times(run, valid_hours):
        fh = int((valid - run).total_seconds() // 3600)
        out += [
            (f"P f{fh:03d} lowest", ief.icon_eu_file_url(d, h, fh, levels[-1], "p", v)),
            (f"CLC f{fh:03d} top", ief.icon_eu_file_url(d, h, fh, levels[0], "clc", v)),
            (f"CEILING f{fh:03d}", ief.icon_eu_single_level_url(d, h, fh, "ceiling", v)),
        ]
    return out


def cmd_probe(models: list[str], run: datetime, valid_hours: list[int]) -> int:
    sess = requests.Session()
    bad = 0
    for model in models:
        for label, url in needed_urls(model, run, valid_hours):
            try:
                st = sess.head(url, timeout=30, allow_redirects=True).status_code
            except requests.RequestException as e:
                st = type(e).__name__
            bad += st != 200
            print(f"{model:8} {label:22} {st}  {url}")
    return 1 if bad else 0


def _hhl_columns(out: Path, model: str, grid_uuid: str, run: datetime, icaos: list[str],
                 lats: list[float], lons: list[float], session) -> dict[str, dict[int, float]]:
    """Half-level heights per station, cached per grid (they never change)."""
    from weatherbrief.fetch.grib import decode as dec
    from weatherbrief.fetch.grib import icon_eu_fetch as ief

    cache = out / f"hhl-{model}-{grid_uuid}.json.gz"
    known: dict[str, dict[str, float]] = _read_json(cache) if cache.exists() else {}
    missing = [i for i in icaos if i not in known]
    if missing:
        idx = [icaos.index(i) for i in missing]
        levels = MODEL_LEVELS[model]
        hhl_levels = list(levels) + [levels[-1] + 1]
        blobs = ief.fetch_icon_eu_per_variable(
            f"{run:%Y%m%d}", run.hour, 0, hhl_levels, ["hhl"], session,
            variant=_variant(model),
        )
        if "hhl" not in blobs:
            raise RuntimeError(f"{model}: HHL download incomplete (run `probe`)")
        cols = dec._decode_icon_eu_single_var(
            blobs["hhl"], [lats[i] for i in idx], [lons[i] for i in idx],
        )
        for j, icao in enumerate(missing):
            known[icao] = {
                str(k): cols[k][j] for k in hhl_levels
                if k in cols and cols[k][j] is not None
            }
        _write_json(cache, known)
    return {i: {int(k): v for k, v in known[i].items()} for i in icaos}


def collect_run(out: Path, model: str, run: datetime, valid_hours: list[int],
                stations: dict[str, tuple[float, float]], session, force: bool = False) -> int:
    """Sample one model run at the stations; returns the samples written.

    Steps already on file are kept, so running again fills only the missing
    ones. Raises when a step is still missing at the end (what was sampled is
    written first): DWD drops the run within a day, so cron must see it.
    """
    from weatherbrief.fetch.grib import decode as dec
    from weatherbrief.fetch.grib import icon_eu_fetch as ief

    path = run_path(out, model, run)
    valids = valid_times(run, valid_hours)
    have = _read_json(path)["valid"] if path.exists() and not force else []
    on_file = {vs["valid"] for vs in have if vs["samples"]}
    todo = [v for v in valids if v.isoformat() not in on_file]
    if not todo:
        logger.info("%s %s: already collected", model, f"{run:%Y%m%d%H}")
        return 0
    variant = _variant(model)
    d, h = f"{run:%Y%m%d}", run.hour
    grid = ief.ensure_icon_native_grid(variant, d, h, session, _grib_cache_root())
    if grid is None:
        raise RuntimeError(f"{model} {d}{h:02d}: native grid unavailable")
    icaos = sorted(stations)
    lats = [stations[i][0] for i in icaos]
    lons = [stations[i][1] for i in icaos]
    levels = MODEL_LEVELS[model]
    hhl = _hhl_columns(out, model, grid.uuid, run, icaos, lats, lons, session)

    doc = {"model": model, "run": run.isoformat(), "levels": [levels[0], levels[-1]],
           "valid": [vs for vs in have if vs["samples"]]}
    total = 0
    missing: list[str] = []
    for valid in todo:
        fh = int((valid - run).total_seconds() // 3600)
        blobs = ief.fetch_icon_eu_per_variable(d, h, fh, list(levels), ["p", "clc"], session,
                                              variant=variant)
        if "p" not in blobs or "clc" not in blobs:
            logger.warning("%s %s f%03d: P/CLC incomplete, step skipped", model, d, fh)
            missing.append(f"f{fh:03d}")
            continue
        p = dec._decode_icon_eu_single_var(blobs.pop("p"), lats, lons)
        c = dec._decode_icon_eu_single_var(blobs.pop("clc"), lats, lons)
        diag = ief.fetch_icon_eu_single_level(d, h, [fh], ["ceiling"], session, variant=variant)
        if fh not in diag:  # a blank CEILING would be scored as "no ceiling"
            logger.warning("%s %s f%03d: CEILING missing, step skipped", model, d, fh)
            missing.append(f"f{fh:03d}")
            continue
        ceil = dec.decode_icon_eu_cloud_diag_per_point(diag[fh], lats, lons)
        samples = []
        for j, icao in enumerate(icaos):
            zz = full_level_heights(hhl.get(icao, {}), levels)
            pj = [p.get(k, [None] * len(icaos))[j] for k in levels]
            cj = [c.get(k, [None] * len(icaos))[j] for k in levels]
            if zz is None or any(x is None for x in pj) or any(x is None for x in cj):
                continue  # outside the domain (ICON-D2) or a hole in the column
            z, surface = zz
            samples.append({
                "icao": icao, "surface_m": round(surface, 1),
                "p": [round(x, 1) for x in pj], "clc": [round(x, 1) for x in cj],
                "z": [round(x, 1) for x in z], "ceiling_m": ceil[j].get("ceiling_m"),
            })
        if not samples:
            logger.warning("%s %s f%03d: no station sampled", model, d, fh)
            missing.append(f"f{fh:03d}")
            continue
        doc["valid"].append({"valid": valid.isoformat(), "fh": fh, "samples": samples})
        total += len(samples)
        logger.info("%s %s f%03d: %d stations sampled", model, d, fh, len(samples))
    if total:
        doc["valid"].sort(key=lambda vs: vs["valid"])
        _write_json(path, doc)
    if missing:
        raise RuntimeError(
            f"{model} {d}{h:02d}: {', '.join(missing)} not collected; run collect again "
            f"(--date {d}) before DWD drops the run")
    return total


def cmd_collect(out: Path, models: list[str], run: datetime, valid_hours: list[int],
                force: bool) -> int:
    sess = requests.Session()
    icaos = watchlist_icaos()
    now = datetime.now(UTC)
    valids = valid_times(run, valid_hours)
    if now < max(valids) + timedelta(minutes=METAR_MATCH_MIN):
        logger.error("Too early: the METARs of %s are not all in yet", f"{max(valids):%d %b %HZ}")
        return 1
    metars = fetch_metars(sess, icaos, valids)
    _write_json(out / "metars" / f"{now:%Y%m%dT%H%M}.json.gz", metars)
    stations = {}
    for e in metars:
        if isinstance(e.get("lat"), (int, float)) and isinstance(e.get("lon"), (int, float)):
            stations[e["icaoId"]] = (float(e["lat"]), float(e["lon"]))
    logger.info("METARs: %d reports from %d stations", len(metars), len(stations))
    rc = 0
    for model in models:
        try:
            n = collect_run(out, model, run, valid_hours, stations, sess, force)
            logger.info("%s: %d samples written", model, n)
        except Exception:
            logger.exception("%s: collect failed", model)
            rc = 1
    return rc


def missing_steps(have: set[datetime], now: datetime) -> list[datetime]:
    """Default valid times not on file, from the first day collected to ``now``.

    A step counts once the day's last pass (14:15Z) has had time to fetch it.
    """
    if not have:
        return []
    out = []
    day = min(have).replace(hour=0)
    while day <= now:
        if now >= day + timedelta(hours=15):
            out += [v for v in valid_times(day, list(DEFAULT_VALID_HOURS)) if v not in have]
        day += timedelta(days=1)
    return out


def cmd_status(out: Path) -> None:
    metars = load_metars(out)
    for model in MODEL_LEVELS:
        files = sorted((out / model).glob("*.json.gz"))
        n = matched = 0
        have: set[datetime] = set()
        for f in files:
            for v in _read_json(f).get("valid", []):
                t = datetime.fromisoformat(v["valid"])
                n += len(v["samples"])
                have.add(t)
                matched += sum(match_metar(metars.get(s["icao"], []), t) is not None
                               for s in v["samples"])
        last = files[-1].name.split(".")[0] if files else "-"
        print(f"{model:8} runs {len(files):3}  samples {n:6}  with METAR {matched:6}  last run {last}")
        lost = missing_steps(have, datetime.now(UTC))
        shown = ", ".join(f"{v:%d %b %HZ}" for v in lost[-8:])
        print(f"{model:8} missing steps {len(lost)}" + (f" (latest: {shown})" if lost else ""))
    print(f"metars   stations {len(metars):4}  reports {sum(len(v) for v in metars.values())}")


# --------------------------------------------------------------------------


def _default_out() -> Path:
    from weatherbrief.paths import data_dir

    return data_dir() / "icon_native_cloud"


def _run_arg(day: str | None, hour: int) -> datetime:
    d = datetime.strptime(day, "%Y%m%d").date() if day else datetime.now(UTC).date()
    return datetime(d.year, d.month, d.day, hour, tzinfo=UTC)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("probe", "collect", "status", "score"))
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--models", default="icon-eu,icon-d2")
    ap.add_argument("--date", help="run date YYYYMMDD (default today UTC)")
    ap.add_argument("--run", type=int, default=DEFAULT_RUN_HOUR, help="run hour UTC")
    ap.add_argument("--valid", default=",".join(str(v) for v in DEFAULT_VALID_HOURS),
                    help="valid hours UTC, comma separated")
    ap.add_argument("--start", help="score from YYYY-MM-DD")
    ap.add_argument("--end", help="score to YYYY-MM-DD")
    ap.add_argument("--brief", action="store_true", help="score: day counts and the overall table only")
    ap.add_argument("--force", action="store_true", help="collect again over an existing run")
    args = ap.parse_args(argv)
    # DWD's legacy lat-lon feed ended 2026-11-30: the native-grid feed is the
    # only one left. Set here, not at import, so loading this module (tests)
    # does not switch the feed for the rest of the process.
    os.environ["WB_ICON_FEED"] = "v1"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    out = args.out or _default_out()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    for m in models:
        if m not in MODEL_LEVELS:
            ap.error(f"unknown model {m}")
    valid_hours = [int(v) for v in args.valid.split(",") if v.strip()]
    run = _run_arg(args.date, args.run)

    if args.command == "probe":
        return cmd_probe(models, run, valid_hours)
    if args.command == "collect":
        return cmd_collect(out, models, run, valid_hours, args.force)
    if args.command == "status":
        cmd_status(out)
        return 0
    start = date.fromisoformat(args.start) if args.start else None
    end = date.fromisoformat(args.end) if args.end else None
    print(render_report([r for r in load_scored(out, start, end) if r.model in models], args.brief))
    return 0


if __name__ == "__main__":
    sys.exit(main())
