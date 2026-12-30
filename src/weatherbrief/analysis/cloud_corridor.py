"""Cloud in a corridor across the route (#1131).

The cross-section draws cloud at the route itself, so a band a few km to the
side can be missing. Like DWD's pilot cross-section, we also look along a line
across the track at every route point (15 km each side by default) and keep,
per pressure level and forecast hour:

- the maximum cover among the samples,
- the share of samples at FEW or more (cover >= 12.5 %),
- the share of samples at BKN or more (cover >= 50 %),
- the share of samples at OVC (cover >= 87.5 %, #1137).

Those values are stored per briefing (``cloud_corridor.npz`` in the pack, one
byte per value) so the views and shading rules can change later without the
model files. The analysis stage turns them into layers per route point
(:func:`build_corridor_layers`), so web, iOS and Android draw the same thing.

Corridor icing (#1137, format version 3): where icing is possible (cloudy,
T >= -40 C) the raw sample values (cover, T, RH, cloud water, ice, omega) are
also kept, only for hours within 3 h of the point's pass (2 h before #1138),
so the analysis can run Ogimet-NWP and SFIP per sample
(``analysis/corridor_icing.py``). Version 4 (#1138) records which hours and
points were sampled, so a clear corridor reads as clear, not as unsampled.

Display only, except for profiles that grade on the corridor (#1138,
:func:`build_corridor_graded_cloud`, ``tasks/advise._apply_corridor``).

Sampling happens inside the GRIB decode workers, on fields they have already
unpacked (ICON ``P``, ``CLC``, ``T``, ``QV``, ``QC``, ``QI``, ``W``; ECMWF
pressure levels). It is opt-in: a caller turns it on with :func:`collecting`,
and only the briefing fetch does.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from weatherbrief.models.analysis import (
        CloudCorridorInfo,
        CorridorCloudLayer,
        CorridorGradedCloud,
        EnhancedCloudLayer,
        PressureLevelData,
        RoutePoint,
    )

logger = logging.getLogger(__name__)

# Corridor width (km, total). A parameter saved with the data: another width
# applies to new briefings only.
CORRIDOR_WIDTH_KM = 30.0
# Largest gap between two samples on the line across the track. About one
# ICON-D2 cell (2.2 km), so the finest model's cells are not skipped.
CORRIDOR_MAX_SPACING_KM = 2.2

# Cover thresholds, the same breakpoints the layer builder uses (FEW / BKN).
FEW_PCT = 12.5
BKN_PCT = 50.0
OVC_PCT = 87.5

# A level's value is unknown unless at least this share of its samples was
# decoded. Missing samples are unknown, never clear.
MIN_VALID_SHARE = 0.5

# One byte per value; 255 is "unknown".
MISSING = 255

# Opacity factor of the Graded view: a corridor cloudy in one sample in
# fifteen still shows, faintly; a fully cloudy corridor at full strength.
GRADED_SHADE_FLOOR = 0.25

# A stored hour is used for a route sounding at most this far from its time.
MAX_HOUR_GAP_S = 90 * 60

SIDECAR_FILENAME = "cloud_corridor.npz"
# 2 (#1137): adds the OVC share. Version 1 files are still read, with the OVC
# share unknown (they cannot be backfilled: the model files are gone).
# 3 (#1137): adds the icing inputs per sample (``<slot>__s_*``). Version 1
# and 2 files have none: their briefings show route icing only.
# 4 (#1138): adds ``<slot>__s_sampled`` (hour x point, 1 = within the icing
# window), so a point whose corridor had no icing-possible level reads as
# clear rather than unsampled. Version 3 files infer it from the samples.
FORMAT_VERSION = 4
READABLE_VERSIONS = (1, 2, 3, 4)

# Icing inputs per sample (#1137) are kept only where icing is possible:
# a cloudy level (cover >= CLOUDY_COVER_PCT, or any cloud water or ice) not
# colder than ICING_MIN_TEMP_C. Neither Ogimet-NWP nor SFIP can find icing at
# a level without cloud water or ice, nor below -40 C; such a level is read
# back as clear (cover kept, no condensate).
CLOUDY_COVER_PCT = 1.0
ICING_MIN_TEMP_C = -40.0
# Icing inputs are kept only for the forecast hours within this much of the
# time the flight passes each point (the analysis reads the nearest hour).
# Cloud stats keep every hour. Without it a long flight stores ten hours per
# point where one is read, and the sidecar passes the issue's 1 MB budget.
# 3 h since #1138 (was 2 h): the time scan grades departures up to the ECMWF
# fetch margin (3 h) either side, and a profile graded on the corridor needs
# its icing samples there too. Size: an 816 NM briefing with ECMWF and ICON was
# 598 KB at 2 h (26 Dec 2026), so about 880 KB estimated at 3 h, near the budget;
# to be measured on the first version 4 sidecars.
SAMPLE_HOUR_WINDOW_S = 3 * 3600

_EARTH_RADIUS_KM = 6371.0088


def corridor_offsets_km(
    width_km: float = CORRIDOR_WIDTH_KM,
    max_spacing_km: float = CORRIDOR_MAX_SPACING_KM,
) -> list[float]:
    """Cross-track offsets (km, left negative), evenly spaced, route included.

    An odd count, so the route point itself (offset 0) is one of the samples:
    the corridor maximum can never be less than the cover on the route.
    """
    half = width_km / 2.0
    if half <= 0:
        return [0.0]
    steps_per_side = max(1, math.ceil(half / max_spacing_km))
    step = half / steps_per_side
    return [round(k * step, 6) for k in range(-steps_per_side, steps_per_side + 1)]


def _destination(lat: float, lon: float, bearing_deg: float, dist_km: float) -> tuple[float, float]:
    """Great-circle destination from (lat, lon) along a bearing."""
    if dist_km == 0:
        return lat, lon
    d = dist_km / _EARTH_RADIUS_KM
    b = math.radians(bearing_deg)
    p1 = math.radians(lat)
    l1 = math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(
        math.sin(b) * math.sin(d) * math.cos(p1),
        math.cos(d) - math.sin(p1) * math.sin(p2),
    )
    lon2 = (math.degrees(l2) + 540.0) % 360.0 - 180.0
    return math.degrees(p2), lon2


@dataclass(frozen=True)
class CorridorGeometry:
    """Sample positions of a route's corridor, point-major.

    Samples ``i * n + k`` for ``k`` in ``range(n)`` belong to route point ``i``,
    ordered left to right of track.
    """

    width_km: float
    offsets_km: tuple[float, ...]
    latitudes: tuple[float, ...]
    longitudes: tuple[float, ...]
    n_points: int

    @property
    def samples_per_point(self) -> int:
        return len(self.offsets_km)

    @property
    def sample_spacing_km(self) -> float:
        if len(self.offsets_km) < 2:
            return 0.0
        return round(self.offsets_km[1] - self.offsets_km[0], 3)


def corridor_geometry(
    route_points: Sequence[RoutePoint],
    width_km: float = CORRIDOR_WIDTH_KM,
    max_spacing_km: float = CORRIDOR_MAX_SPACING_KM,
) -> CorridorGeometry:
    """The line across the track at every route point."""
    from weatherbrief.analysis.wind import compute_route_tracks

    offsets = corridor_offsets_km(width_km, max_spacing_km)
    tracks = compute_route_tracks(list(route_points)) if route_points else []
    lats: list[float] = []
    lons: list[float] = []
    for rp, track in zip(route_points, tracks):
        across = (track + 90.0) % 360.0  # right of track; negative offsets go left
        for off in offsets:
            if off >= 0:
                la, lo = _destination(rp.lat, rp.lon, across, off)
            else:
                la, lo = _destination(rp.lat, rp.lon, (across + 180.0) % 360.0, -off)
            lats.append(la)
            lons.append(lo)
    return CorridorGeometry(
        width_km=width_km,
        offsets_km=tuple(offsets),
        latitudes=tuple(lats),
        longitudes=tuple(lons),
        n_points=len(route_points),
    )


@dataclass
class CorridorSamples:
    """Icing inputs at every sample of one forecast hour (#1137).

    ``(n_samples, n_levels)`` each, samples point-major as in
    :class:`CorridorGeometry`. ``cover_pct`` is known (not ``MISSING``) at
    every decoded sample level; the other fields only where icing is
    possible (see ``CLOUDY_COVER_PCT``), NaN / ``MISSING`` elsewhere.
    Condensate in g/kg, omega in Pa/s.
    """

    levels_hpa: list[int]
    cover_pct: np.ndarray  # uint8
    temperature_c: np.ndarray  # float16
    rh_pct: np.ndarray  # uint8
    clw_g_kg: np.ndarray  # float16
    ice_g_kg: np.ndarray  # float16
    omega_pa_s: np.ndarray  # float16


# Per-sample fields as decoded (PressureLevelData names), in the order the
# decoders hand them over. Cover first: it decides which samples are known.
SAMPLE_FIELDS = (
    "cloud_area_fraction_pct",
    "temperature_c",
    "relative_humidity_pct",
    "cloud_liquid_water_kg_kg",
    "ice_mixing_ratio_kg_kg",
    "vertical_velocity_pa_s",
)


def pack_samples(levels_hpa: Sequence[int], fields: dict[str, np.ndarray]) -> CorridorSamples | None:
    """Keep the icing inputs where icing is possible, in compact dtypes.

    ``fields`` maps the ``SAMPLE_FIELDS`` names to ``(n_samples, n_levels)``
    float arrays, NaN = no value. None when there is no cover at all.
    """
    cover = fields.get("cloud_area_fraction_pct")
    if cover is None:
        return None
    cover = np.asarray(cover, dtype=np.float64)
    shape = cover.shape

    def _f(name: str) -> np.ndarray:
        a = fields.get(name)
        if a is None:
            return np.full(shape, np.nan)
        return np.asarray(a, dtype=np.float64)

    t = _f("temperature_c")
    rh = _f("relative_humidity_pct")
    clw = _f("cloud_liquid_water_kg_kg") * 1000.0
    ice = _f("ice_mixing_ratio_kg_kg") * 1000.0
    omega = _f("vertical_velocity_pa_s")
    known = np.isfinite(cover)
    if not known.any():
        return None
    with np.errstate(invalid="ignore"):
        cloudy = (cover >= CLOUDY_COVER_PCT) | (clw > 0) | (ice > 0)
        keep = known & cloudy & np.isfinite(t) & (t >= ICING_MIN_TEMP_C) & np.isfinite(rh)

    def _u8(a: np.ndarray, mask: np.ndarray) -> np.ndarray:
        out = np.full(shape, MISSING, dtype=np.uint8)
        out[mask] = np.rint(np.clip(a[mask], 0.0, 254.0)).astype(np.uint8)
        return out

    def _f16(a: np.ndarray) -> np.ndarray:
        out = np.full(shape, np.nan, dtype=np.float16)
        ok = keep & np.isfinite(a)
        out[ok] = a[ok].astype(np.float16)
        return out

    return CorridorSamples(
        levels_hpa=[int(p) for p in levels_hpa],
        cover_pct=_u8(np.clip(cover, 0.0, 100.0), known),
        temperature_c=_f16(t),
        rh_pct=_u8(rh, keep),
        clw_g_kg=_f16(clw),
        ice_g_kg=_f16(ice),
        omega_pa_s=_f16(omega),
    )


@dataclass
class CorridorStats:
    """One forecast hour of one model: ``(n_points, n_levels)`` uint8 each."""

    levels_hpa: list[int]
    max_pct: np.ndarray
    few_share_pct: np.ndarray
    bkn_share_pct: np.ndarray
    # None only for stats built without it (all MISSING when saved).
    ovc_share_pct: np.ndarray | None = None
    # Icing inputs per sample (#1137); None when the decoder gave none.
    samples: CorridorSamples | None = None


def reduce_corridor(
    cover_pct: np.ndarray,
    samples_per_point: int,
    levels_hpa: Sequence[int],
) -> CorridorStats:
    """Reduce ``(n_points * samples_per_point, n_levels)`` cover (NaN = unknown).

    Values are rounded to whole percent and stored as uint8 with ``MISSING``
    where fewer than ``MIN_VALID_SHARE`` of a point's samples have a value.
    """
    cover = np.asarray(cover_pct, dtype=np.float64)
    n_levels = len(levels_hpa)
    if cover.ndim != 2 or cover.shape[1] != n_levels or samples_per_point <= 0:
        raise ValueError(f"cover shape {cover.shape} does not match {n_levels} levels")
    if cover.shape[0] % samples_per_point:
        raise ValueError(f"{cover.shape[0]} samples not a multiple of {samples_per_point}")
    n_points = cover.shape[0] // samples_per_point
    cube = cover.reshape(n_points, samples_per_point, n_levels)
    valid = np.isfinite(cube)
    n_valid = valid.sum(axis=1)
    known = n_valid >= max(1, math.ceil(samples_per_point * MIN_VALID_SHARE))
    safe = np.where(valid, np.clip(cube, 0.0, 100.0), -1.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        mx = safe.max(axis=1)
        few = (safe >= FEW_PCT).sum(axis=1) / np.maximum(n_valid, 1) * 100.0
        bkn = (safe >= BKN_PCT).sum(axis=1) / np.maximum(n_valid, 1) * 100.0
        ovc = (safe >= OVC_PCT).sum(axis=1) / np.maximum(n_valid, 1) * 100.0

    def _pack(a: np.ndarray) -> np.ndarray:
        out = np.full(a.shape, MISSING, dtype=np.uint8)
        out[known] = np.rint(np.clip(a[known], 0.0, 100.0)).astype(np.uint8)
        return out

    return CorridorStats(
        levels_hpa=[int(p) for p in levels_hpa],
        max_pct=_pack(mx),
        few_share_pct=_pack(few),
        bkn_share_pct=_pack(bkn),
        ovc_share_pct=_pack(ovc),
    )


def stats_from_level_dicts(
    per_sample: Sequence[dict[int, float]],
    samples_per_point: int,
    field_key: str | None = None,
) -> CorridorStats | None:
    """Reduce per-sample ``{p_hpa: cover}`` (or ``{p_hpa: {field: cover}}``) dicts."""
    levels: set[int] = set()
    for d in per_sample:
        levels.update(int(k) for k in d)
    if not levels:
        return None
    order = sorted(levels, reverse=True)
    col = {p: j for j, p in enumerate(order)}
    cover = np.full((len(per_sample), len(order)), np.nan, dtype=np.float64)
    for i, d in enumerate(per_sample):
        for p, v in d.items():
            if field_key is not None:
                v = v.get(field_key) if isinstance(v, dict) else None
            if v is None:
                continue
            fv = float(v)
            if math.isfinite(fv):
                cover[i, col[int(p)]] = fv
    if not np.isfinite(cover).any():
        return None
    return reduce_corridor(cover, samples_per_point, order)


# ---------------------------------------------------------------------------
# Collection during GRIB enrichment
# ---------------------------------------------------------------------------


@dataclass
class _SlotData:
    variant: str
    hours: dict[datetime, CorridorStats] = field(default_factory=dict)


class CorridorCollector:
    """Gathers the corridor stats the decode workers return, per model slot."""

    def __init__(
        self,
        geometry: CorridorGeometry,
        point_times: Sequence[datetime] | None = None,
    ) -> None:
        self.geometry = geometry
        # When the flight passes each point (#1137): icing inputs are saved
        # only near it. None keeps every hour.
        self.point_times = (
            [_utc(t) for t in point_times]
            if point_times is not None and len(point_times) == geometry.n_points else None
        )
        self._slots: dict[str, _SlotData] = {}

    def reset(self, slot: str) -> None:
        """Forget a slot (e.g. an ICON-D2 attempt that fell back to ICON-EU)."""
        self._slots.pop(slot, None)

    def add(self, slot: str, variant: str, valid_utc: datetime, stats: CorridorStats | None) -> None:
        if stats is None:
            return
        if stats.max_pct.shape[0] != self.geometry.n_points:
            logger.warning(
                "corridor %s %s: %d points, expected %d; dropped",
                slot, valid_utc, stats.max_pct.shape[0], self.geometry.n_points,
            )
            return
        data = self._slots.get(slot)
        if data is None or data.variant != variant:
            data = self._slots[slot] = _SlotData(variant=variant)
        data.hours[_utc(valid_utc)] = stats

    @property
    def slots(self) -> dict[str, _SlotData]:
        return self._slots

    def save(self, pack_dir: Path) -> Path | None:
        """Write ``cloud_corridor.npz``; ``None`` when nothing was collected."""
        if not self._slots:
            return None
        arrays: dict[str, np.ndarray] = {}
        meta = {
            "version": FORMAT_VERSION,
            "width_km": self.geometry.width_km,
            "offsets_km": list(self.geometry.offsets_km),
            "n_points": self.geometry.n_points,
            "slots": {},
        }
        for slot, data in self._slots.items():
            if not data.hours:
                continue
            times = sorted(data.hours)
            levels = sorted({p for st in data.hours.values() for p in st.levels_hpa}, reverse=True)
            col = {p: j for j, p in enumerate(levels)}
            shape = (len(times), self.geometry.n_points, len(levels))
            mx = np.full(shape, MISSING, dtype=np.uint8)
            few = np.full(shape, MISSING, dtype=np.uint8)
            bkn = np.full(shape, MISSING, dtype=np.uint8)
            ovc = np.full(shape, MISSING, dtype=np.uint8)
            for t_i, t in enumerate(times):
                st = data.hours[t]
                idx = [col[p] for p in st.levels_hpa]
                mx[t_i][:, idx] = st.max_pct
                few[t_i][:, idx] = st.few_share_pct
                bkn[t_i][:, idx] = st.bkn_share_pct
                if st.ovc_share_pct is not None:
                    ovc[t_i][:, idx] = st.ovc_share_pct
            arrays[f"{slot}__max"] = mx
            arrays[f"{slot}__few"] = few
            arrays[f"{slot}__bkn"] = bkn
            arrays[f"{slot}__ovc"] = ovc
            arrays[f"{slot}__levels"] = np.asarray(levels, dtype=np.int16)
            arrays[f"{slot}__valid_unix"] = np.asarray(
                [int(t.timestamp()) for t in times], dtype=np.int64,
            )
            meta["slots"][slot] = {"variant": data.variant}
            sample_arrays = self._sample_arrays(data, times)
            if sample_arrays:
                arrays.update({f"{slot}__s_{k}": v for k, v in sample_arrays.items()})
                meta["slots"][slot]["samples"] = True
        if not meta["slots"]:
            return None
        meta["samples_per_point"] = self.geometry.samples_per_point
        arrays["meta"] = np.frombuffer(json.dumps(meta).encode(), dtype=np.uint8)
        pack_dir.mkdir(parents=True, exist_ok=True)
        path = pack_dir / SIDECAR_FILENAME
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, **arrays)
        tmp.replace(path)
        return path

    def _sample_arrays(self, data: _SlotData, times: list[datetime]) -> dict[str, np.ndarray]:
        """``(n_hours, n_points, n_samples, n_levels)`` icing inputs (#1137)."""
        with_samples = [data.hours[t].samples for t in times]
        if not any(s is not None for s in with_samples):
            return {}
        levels = sorted(
            {p for s in with_samples if s is not None for p in s.levels_hpa}, reverse=True,
        )
        col = {p: j for j, p in enumerate(levels)}
        n_s = self.geometry.samples_per_point
        shape = (len(times), self.geometry.n_points, n_s, len(levels))
        out = {
            "cover": np.full(shape, MISSING, dtype=np.uint8),
            "t": np.full(shape, np.nan, dtype=np.float16),
            "rh": np.full(shape, MISSING, dtype=np.uint8),
            "clw": np.full(shape, np.nan, dtype=np.float16),
            "ice": np.full(shape, np.nan, dtype=np.float16),
            "omega": np.full(shape, np.nan, dtype=np.float16),
            "sampled": np.zeros(shape[:2], dtype=np.uint8),
        }
        for t_i, smp in enumerate(with_samples):
            if smp is None or smp.cover_pct.shape[0] != self.geometry.n_points * n_s:
                continue
            idx = [col[p] for p in smp.levels_hpa]
            near = np.ones(self.geometry.n_points, dtype=bool)
            if self.point_times is not None:
                near = np.array([
                    abs((times[t_i] - pt).total_seconds()) <= SAMPLE_HOUR_WINDOW_S
                    for pt in self.point_times
                ])
            if not near.any():
                continue
            out["sampled"][t_i] = near.astype(np.uint8)
            for key, arr in (
                ("cover", smp.cover_pct), ("t", smp.temperature_c), ("rh", smp.rh_pct),
                ("clw", smp.clw_g_kg), ("ice", smp.ice_g_kg), ("omega", smp.omega_pa_s),
            ):
                block = arr.reshape(self.geometry.n_points, n_s, len(idx))
                dest = out[key][t_i]
                for p_i in np.flatnonzero(near):
                    dest[p_i][:, idx] = block[p_i]
        out["levels"] = np.asarray(levels, dtype=np.int16)
        return out


def _utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


_ACTIVE: contextvars.ContextVar[CorridorCollector | None] = contextvars.ContextVar(
    "cloud_corridor_collector", default=None,
)


def active_collector() -> CorridorCollector | None:
    """The collector of the enrichment in progress, or None (not sampling)."""
    return _ACTIVE.get()


@contextmanager
def collecting(
    geometry: CorridorGeometry,
    point_times: Sequence[datetime] | None = None,
) -> Iterator[CorridorCollector]:
    """Turn corridor sampling on for GRIB enrichment run inside the block."""
    collector = CorridorCollector(geometry, point_times)
    token = _ACTIVE.set(collector)
    try:
        yield collector
    finally:
        _ACTIVE.reset(token)


# ---------------------------------------------------------------------------
# Reading back
# ---------------------------------------------------------------------------


@dataclass
class CorridorSampleStore:
    """Icing inputs read back (#1137): ``(n_hours, n_points, n_samples, n_levels)``."""

    levels_hpa: list[int]
    cover_pct: np.ndarray
    temperature_c: np.ndarray
    rh_pct: np.ndarray
    clw_g_kg: np.ndarray
    ice_g_kg: np.ndarray
    omega_pa_s: np.ndarray
    # ``(n_hours, n_points)``, True where the fetch kept this point's samples
    # at this hour (#1138, version 4). None on version 3: inferred from them.
    sampled: np.ndarray | None = None

    def was_sampled(self, t_i: int, point_index: int) -> bool | None:
        """Whether the fetch sampled this point at this hour; None: not recorded."""
        if self.sampled is None:
            return None
        return bool(self.sampled[t_i, point_index])


@dataclass
class CorridorSlot:
    variant: str
    levels_hpa: list[int]
    valid_utc: list[datetime]
    max_pct: np.ndarray  # (n_hours, n_points, n_levels) uint8
    few_share_pct: np.ndarray
    bkn_share_pct: np.ndarray
    # None for a version 1 file: the OVC share was not recorded.
    ovc_share_pct: np.ndarray | None = None
    # Icing inputs per sample (#1137); None before version 3.
    samples: CorridorSampleStore | None = None

    def hour_index(self, t: datetime, max_gap_s: float = MAX_HOUR_GAP_S) -> int | None:
        """Index of the stored hour nearest ``t`` (ties: the earlier one).

        None when the nearest stored hour is more than ``max_gap_s`` away (the
        route sounding then came from hours the corridor was not sampled for).
        """
        if not self.valid_utc:
            return None
        t = _utc(t)
        i = min(range(len(self.valid_utc)), key=lambda i: abs((self.valid_utc[i] - t).total_seconds()))
        if abs((self.valid_utc[i] - t).total_seconds()) > max_gap_s:
            return None
        return i


@dataclass
class CorridorStore:
    width_km: float
    offsets_km: list[float]
    n_points: int
    slots: dict[str, CorridorSlot]
    # Sidecar format version read (1 = no OVC share).
    version: int = FORMAT_VERSION

    @property
    def sample_spacing_km(self) -> float:
        if len(self.offsets_km) < 2:
            return 0.0
        return round(self.offsets_km[1] - self.offsets_km[0], 3)

    def info(self) -> CloudCorridorInfo:
        from weatherbrief.models.analysis import CloudCorridorInfo

        return CloudCorridorInfo(
            width_km=self.width_km,
            sample_spacing_km=self.sample_spacing_km,
            samples_per_point=len(self.offsets_km),
            models={slot: s.variant for slot, s in self.slots.items()},
            version=self.version,
            icing_models=sorted(slot for slot, s in self.slots.items() if s.samples is not None),
        )


def load_corridor(pack_dir: Path | None) -> CorridorStore | None:
    """Read a pack's ``cloud_corridor.npz``; None when absent or unreadable."""
    if pack_dir is None:
        return None
    path = pack_dir / SIDECAR_FILENAME
    if not path.exists():
        return None
    try:
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(bytes(z["meta"]).decode())
            version = int(meta.get("version", 0))
            if version not in READABLE_VERSIONS:
                logger.warning("cloud corridor %s: unknown version %s", path, meta.get("version"))
                return None
            slots: dict[str, CorridorSlot] = {}
            for slot, sm in meta.get("slots", {}).items():
                slots[slot] = CorridorSlot(
                    variant=str(sm.get("variant", slot)),
                    levels_hpa=[int(p) for p in z[f"{slot}__levels"]],
                    valid_utc=[
                        datetime.fromtimestamp(int(u), tz=timezone.utc)
                        for u in z[f"{slot}__valid_unix"]
                    ],
                    max_pct=z[f"{slot}__max"],
                    few_share_pct=z[f"{slot}__few"],
                    bkn_share_pct=z[f"{slot}__bkn"],
                    ovc_share_pct=z[f"{slot}__ovc"] if version >= 2 else None,
                    samples=_read_samples(z, slot) if version >= 3 and sm.get("samples") else None,
                )
            return CorridorStore(
                width_km=float(meta["width_km"]),
                offsets_km=[float(o) for o in meta.get("offsets_km", [])],
                n_points=int(meta["n_points"]),
                slots=slots,
                version=version,
            )
    except Exception:
        logger.warning("cloud corridor %s unreadable", path, exc_info=True)
        return None


def _read_samples(z, slot: str) -> CorridorSampleStore | None:
    try:
        return CorridorSampleStore(
            levels_hpa=[int(p) for p in z[f"{slot}__s_levels"]],
            cover_pct=z[f"{slot}__s_cover"],
            temperature_c=z[f"{slot}__s_t"],
            rh_pct=z[f"{slot}__s_rh"],
            clw_g_kg=z[f"{slot}__s_clw"],
            ice_g_kg=z[f"{slot}__s_ice"],
            omega_pa_s=z[f"{slot}__s_omega"],
            sampled=(
                z[f"{slot}__s_sampled"].astype(bool)
                if f"{slot}__s_sampled" in z.files else None
            ),
        )
    except KeyError:
        logger.warning("cloud corridor %s: icing samples incomplete; ignored", slot)
        return None


# ---------------------------------------------------------------------------
# Layers
# ---------------------------------------------------------------------------


def graded_shade(cloudy_share_pct: float | None) -> float:
    """Opacity factor of the Graded view for a layer's cloudy share."""
    if cloudy_share_pct is None:
        return 1.0
    share = min(1.0, max(0.0, cloudy_share_pct / 100.0))
    return round(GRADED_SHADE_FLOOR + (1.0 - GRADED_SHADE_FLOOR) * share, 3)


def _cover_route_layers(layers: list, route_layers: Sequence) -> list:
    """Extend corridor layers over any part of a route layer they leave out.

    A layer ends where cover crosses its own category's bound, so raising the
    cover into the next category can draw a *thinner* layer (SCT 47 % spans
    3,400 ft where BKN 51 % spans 145 ft). Each uncovered stretch goes to the
    corridor layer it touches, the denser one when it lies between two.
    Every stretch touches one: a route layer's levels are cloudy in the
    corridor maximum too.
    """
    out = sorted(layers, key=lambda la: la.base_ft)
    for route in route_layers:
        # (edge_ft, edge_hpa) below the next corridor layer still to visit.
        lo = (route.base_ft, route.base_pressure_hpa)
        below: int | None = None
        for i in range(len(out) + 1):
            above = i if i < len(out) else None
            if above is not None and out[above].top_ft < lo[0]:
                continue
            hi = (route.top_ft, route.top_pressure_hpa)
            if above is not None and out[above].base_ft <= hi[0]:
                hi = (out[above].base_ft, out[above].base_pressure_hpa)
            else:
                above = None
            if hi[0] > lo[0]:
                grow_down = above is not None and (
                    below is None
                    or (out[above].mean_cloud_cover_pct or 0) >= (out[below].mean_cloud_cover_pct or 0)
                )
                if grow_down:
                    la = out[above]
                    out[above] = la.model_copy(update={
                        "base_ft": lo[0], "base_pressure_hpa": lo[1],
                        "thickness_ft": la.top_ft - lo[0]})
                elif below is not None:
                    la = out[below]
                    out[below] = la.model_copy(update={
                        "top_ft": hi[0], "top_pressure_hpa": hi[1],
                        "thickness_ft": hi[0] - la.base_ft})
            if above is None:
                break
            below = above
            if out[above].top_ft >= lo[0]:
                lo = (out[above].top_ft, out[above].top_pressure_hpa)
            if lo[0] >= route.top_ft:
                break
    return out


def build_corridor_layers(
    pressure_levels: Sequence[PressureLevelData],
    levels_hpa: Sequence[int],
    max_pct: np.ndarray,
    few_share_pct: np.ndarray,
    bkn_share_pct: np.ndarray,
    ovc_share_pct: np.ndarray | None = None,
) -> list[CorridorCloudLayer] | None:
    """Layers from one point's corridor maximum on the route's own sounding.

    The route column gives the heights (and temperatures); its cover is
    replaced by the corridor maximum, never below the route's own cover, so the
    "Max" view never shows less than "Route only" (nor a thinner layer, see
    ``_cover_route_layers``). Each layer then carries the
    mean shares over the stored levels inside it.

    Returns None when no level has a corridor value (nothing to draw), else the
    layers (an empty list when the corridor is clear).
    """
    from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction
    from weatherbrief.models.analysis import CorridorCloudLayer

    by_p = {int(p): j for j, p in enumerate(levels_hpa)}

    def _val(arr: np.ndarray, j: int) -> float | None:
        v = int(arr[j])
        return None if v == MISSING else float(v)

    merged = []
    any_value = False
    for lv in pressure_levels:
        j = by_p.get(int(lv.pressure_hpa))
        corr = _val(max_pct, j) if j is not None else None
        route = lv.cloud_area_fraction_pct
        if corr is None:
            # Unknown in the corridor (or a level not stored): keep the
            # route's own cover, so Max never drops cloud the route has.
            cover = route
        else:
            any_value = True
            cover = max(corr, route) if route is not None else corr
        merged.append(lv.model_copy(update={"cloud_area_fraction_pct": cover}))
    if not any_value:
        return None

    layers = build_nwp_cloud_layers_from_fraction(merged)
    if layers is None:
        return None
    layers = _cover_route_layers(
        layers, build_nwp_cloud_layers_from_fraction(list(pressure_levels)) or [])

    out: list[CorridorCloudLayer] = []
    for layer in layers:
        bounds = [p for p in (layer.base_pressure_hpa, layer.top_pressure_hpa) if p is not None]
        inside: list[int] = []
        if len(bounds) == 2:
            lo, hi = min(bounds), max(bounds)
            inside = [j for p, j in by_p.items() if lo <= p <= hi]
        if not inside and bounds and by_p:
            mid = sum(bounds) / len(bounds)
            inside = [by_p[min(by_p, key=lambda p: abs(p - mid))]]
        few_vals = [v for j in inside if (v := _val(few_share_pct, j)) is not None]
        bkn_vals = [v for j in inside if (v := _val(bkn_share_pct, j)) is not None]
        ovc_vals = ([v for j in inside if (v := _val(ovc_share_pct, j)) is not None]
                    if ovc_share_pct is not None else [])
        few = round(sum(few_vals) / len(few_vals), 1) if few_vals else None
        bkn = round(sum(bkn_vals) / len(bkn_vals), 1) if bkn_vals else None
        ovc = round(sum(ovc_vals) / len(ovc_vals), 1) if ovc_vals else None
        out.append(CorridorCloudLayer(
            **layer.model_dump(exclude={"source"}),
            source="nwp_3d_corridor",
            cloudy_share_pct=few,
            bkn_share_pct=bkn,
            ovc_share_pct=ovc,
            shade=graded_shade(few),
        ))
    return out


def point_corridor_layers(
    store: CorridorStore,
    point_index: int,
    forecasts_by_model: dict,
) -> dict[str, list[CorridorCloudLayer]]:
    """Corridor layers for one route point, per model that has corridor data.

    ``forecasts_by_model`` maps model -> the ``HourlyForecast`` the analysis
    used at this point; the stored hour nearest its time is read.
    """
    out: dict[str, list[CorridorCloudLayer]] = {}
    if point_index >= store.n_points:
        return out
    for model, hourly in forecasts_by_model.items():
        slot = store.slots.get(model)
        if slot is None or hourly is None or not hourly.pressure_levels:
            continue
        t_i = slot.hour_index(hourly.time)
        if t_i is None:
            continue
        try:
            layers = build_corridor_layers(
                hourly.pressure_levels, slot.levels_hpa,
                slot.max_pct[t_i, point_index],
                slot.few_share_pct[t_i, point_index],
                slot.bkn_share_pct[t_i, point_index],
                slot.ovc_share_pct[t_i, point_index] if slot.ovc_share_pct is not None else None,
            )
        except Exception:
            logger.warning("corridor layers failed at point %d (%s)", point_index, model, exc_info=True)
            continue
        if layers is not None:
            out[model] = layers
    return out


# ---------------------------------------------------------------------------
# Corridor grading (#1138)
# ---------------------------------------------------------------------------

#: Share of the known samples a category needs at a level to count in corridor
#: grading: at least half, fixed for now (#1138).
GRADED_CATEGORY_SHARE_PCT = 50.0


def build_corridor_graded_cloud(
    pressure_levels: Sequence[PressureLevelData],
    levels_hpa: Sequence[int],
    bkn_share_pct: np.ndarray,
    ovc_share_pct: np.ndarray | None,
) -> list[EnhancedCloudLayer] | None:
    """Cloud layers for corridor grading at one point, or None when unchanged.

    Per level, OVC counts when at least half the known corridor samples are
    overcast and BKN when at least half are broken or more; the level's cover
    becomes that category's lower bound, never below the route's own cover.
    Lesser cover in the corridor never counts. A level the corridor does not
    know keeps the route's cover. Returns None when no level is raised, so the
    grade then reads the route's own layers exactly.
    """
    from weatherbrief.analysis.sounding.clouds import build_nwp_cloud_layers_from_fraction

    by_p = {int(p): j for j, p in enumerate(levels_hpa)}

    def _share(arr: np.ndarray | None, j: int | None) -> float | None:
        if arr is None or j is None:
            return None
        v = int(arr[j])
        return None if v == MISSING else float(v)

    merged = []
    raised = False
    for lv in pressure_levels:
        j = by_p.get(int(lv.pressure_hpa))
        route = lv.cloud_area_fraction_pct
        floor = None
        ovc = _share(ovc_share_pct, j)
        bkn = _share(bkn_share_pct, j)
        if ovc is not None and ovc >= GRADED_CATEGORY_SHARE_PCT:
            floor = OVC_PCT
        elif bkn is not None and bkn >= GRADED_CATEGORY_SHARE_PCT:
            floor = BKN_PCT
        cover = route
        if floor is not None and (route is None or route < floor):
            cover = floor
            raised = True
        merged.append(lv.model_copy(update={"cloud_area_fraction_pct": cover}))
    if not raised:
        return None
    layers = build_nwp_cloud_layers_from_fraction(merged)
    if layers is None:
        return None
    return _cover_route_layers(
        layers, build_nwp_cloud_layers_from_fraction(list(pressure_levels)) or [])


def point_corridor_graded_cloud(
    store: CorridorStore,
    point_index: int,
    forecasts_by_model: dict,
    soundings: dict,
) -> dict[str, CorridorGradedCloud]:
    """Graded corridor cloud for one route point, per model it raises (#1138).

    Built on the levels the route's own NWP layers come from (above ground)
    and with the same ceiling rule (derived levels, LCL floor), so a model the
    corridor does not raise is simply absent and grades on the route.
    """
    from weatherbrief.analysis.sounding import compute_sounding_ceiling_ft
    from weatherbrief.analysis.sounding.prepare import levels_above_ground
    from weatherbrief.models.analysis import CorridorGradedCloud

    out: dict[str, CorridorGradedCloud] = {}
    if point_index >= store.n_points:
        return out
    for model, hourly in forecasts_by_model.items():
        slot = store.slots.get(model)
        route = soundings.get(model)
        if slot is None or hourly is None or not hourly.pressure_levels or route is None:
            continue
        # Only where the route grades on the model's own 3D cloud: no envelope,
        # nothing to raise.
        if route.nwp_cloud_layers is None:
            continue
        t_i = slot.hour_index(hourly.time)
        if t_i is None:
            continue
        try:
            layers = build_corridor_graded_cloud(
                levels_above_ground(hourly.pressure_levels, hourly), slot.levels_hpa,
                slot.bkn_share_pct[t_i, point_index],
                slot.ovc_share_pct[t_i, point_index] if slot.ovc_share_pct is not None else None,
            )
            if layers is None:
                continue
            ceiling = compute_sounding_ceiling_ft(
                layers, route.derived_levels or [],
                route.indices.lcl_altitude_ft if route.indices else None,
            )
        except Exception:
            logger.warning("corridor graded cloud failed at point %d (%s)", point_index, model, exc_info=True)
            continue
        out[model] = CorridorGradedCloud(layers=layers, ceiling_ft=ceiling)
    return out


def load_corridor_for(pack_dir: Path | None, n_points: int) -> CorridorStore | None:
    """The pack's corridor when it matches a route of *n_points* points."""
    corridor = load_corridor(pack_dir)
    if corridor is not None and corridor.n_points != n_points:
        logger.warning(
            "Corridor cloud: %d points stored, route has %d; not used",
            corridor.n_points, n_points,
        )
        return None
    return corridor
