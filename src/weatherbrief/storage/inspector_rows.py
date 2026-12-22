"""Point-inspector rows for the phone full-screen cross-section (#963).

The web cross-section shows a hover tooltip built in the browser from
``LAYER_TOOLTIPS`` (``web/ts/visualization/cross-section/tooltip-formatters.ts``)
plus terrain, the temperature / stability reference lines and a header. The
phones' full-screen Explore view lists the same information for a whole
column, so the rows are built here, once, and every client prints them as
given ("nothing computed on the phone").

Shape (``INSPECTOR_VERSION`` 1)::

    {
      "version": 1,
      "points": [{"point_index", "distance_nm", "time", "waypoint", "terrain_ft"}],
      "models": {"<model>": [[<row>, ...] per point]},
      "observed": [[<row>, ...] per point]     # added at serve time, optional
    }

    row = {
      "layer":  "<cross-section layer id>",   # clients filter on their enabled layers
      "group":  "Icing (Ogimet-DD)" | null,   # section header, as on the web tooltip
      "kind":   "band" | "line" | "column",
      "base_ft", "top_ft": float | null,      # null on "column" rows (whole column)
      "text":   "FL050–FL080 moderate rime (idx 62, T -6°C)",
      "swatch": {"scale": "...", "value": ...} | null
    }

``swatch`` names a colour *scale* and its input, not a colour: the chart is
themeable on every client, so each client resolves it with the same scale it
paints the band with. Scales: ``cloud_dd`` (value = dewpoint depression, plus
``coverage``), ``nwp_cloud`` (cover %), ``icing``, ``sfip``, ``sld``, ``cat``
(risk word), ``convective_tower`` / ``convective_wash`` (risk word),
``inversion`` (strength °C), ``obscuration`` (severity), ``line`` (value = the
reference line's layer id).

Rows of one point are ordered top-down like the chart (highest top first),
column rows last. Clients highlight the rows containing the cursor altitude
(``base_ft <= alt <= top_ft``, a line within ``LINE_TOLERANCE_FT``).

The model part is written at refresh as ``inspector_rows.json.gz`` beside the
pack (it only depends on ``route_analyses.json`` + the elevation profile) and
built on the fly for packs that predate it, exactly like the sounding sidecar.
The observed part depends on the live overlay, so it is built at serve time
from the snapshot the response already carries.

SYNC: the line texts follow ``tooltip-formatters.ts`` and
``surface-obscuration.ts``. A wording change there should land here too.
"""

from __future__ import annotations

import bisect
import gzip
import json
import logging
import math
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

INSPECTOR_VERSION = 1
SIDECAR_FILENAME = "inspector_rows.json.gz"

#: A reference line "contains" the cursor when within this many feet of it,
#: the web tooltip's ``altNearLine`` tolerance.
LINE_TOLERANCE_FT = 1500

_COLUMN = None  # base/top of a whole-column row


# ── formatting helpers (mirror tooltip-formatters.ts) ─────────────────────


def fmt_fl(ft: float) -> str:
    """``fmtFL``: FL with three digits from 5,000 ft, feet below."""
    if ft >= 5000:
        return f"FL{round(ft / 100):03d}"
    return f"{round(ft):,} ft"


def _fmt_t(c: float | None) -> str:
    if c is None:
        return ""
    return f"T {'+' if c >= 0 else ''}{c:.0f}°C"


def _fmt_idx(n: float | None) -> str:
    return f"idx {round(n)}" if n is not None else ""


def _fmt_cc(pct: float | None) -> str:
    return f"CC {pct:.0f}%" if pct is not None else ""


def _fmt_dd(dd: float | None) -> str:
    return f"DD {dd:.1f}°C" if dd is not None else ""


def _fmt_ri(ri: float | None) -> str:
    return f"Ri {ri:.2f}" if ri is not None else ""


def _extras(parts: list[str]) -> str:
    kept = [p for p in parts if p]
    return f" ({', '.join(kept)})" if kept else ""


def _fmt_ft(n: float) -> str:
    return f"{round(n):,}"


def _fmt_visibility(meters: float | None) -> str:
    """``formatVisibility`` in the metric region (the server has no units pref)."""
    if meters is None:
        return ""
    if meters >= 10000:
        return ">10 km"
    if meters >= 5000:
        return f"{meters / 1000:.0f} km"
    return f"{round(meters)} m"


def _band(layer: str, base: float, top: float, text: str,
          swatch: dict | None = None, group: str | None = None) -> dict:
    return {"layer": layer, "group": group, "kind": "band",
            "base_ft": float(base), "top_ft": float(top), "text": text, "swatch": swatch}


def _line(layer: str, alt: float, text: str) -> dict:
    return {"layer": layer, "group": None, "kind": "line",
            "base_ft": float(alt), "top_ft": float(alt), "text": text,
            "swatch": {"scale": "line", "value": layer}}


def _column(layer: str, text: str, group: str | None = None,
            swatch: dict | None = None) -> dict:
    return {"layer": layer, "group": group, "kind": "column",
            "base_ft": _COLUMN, "top_ft": _COLUMN, "text": text, "swatch": swatch}


# ── per-layer rows ─────────────────────────────────────────────────────────


def _icing_rows(zones: list[dict], layer: str, group: str | None) -> list[dict]:
    rows = []
    for z in zones or []:
        if z.get("risk") == "none":
            continue
        text = (f"{fmt_fl(z['base_ft'])}–{fmt_fl(z['top_ft'])} {z['risk']} {z.get('icing_type', '')}".rstrip()
                + _extras([_fmt_idx(z.get("mean_icing_index")), _fmt_t(z.get("mean_temperature_c"))])
                + (" +SLD" if z.get("sld_risk") else ""))
        rows.append(_band(layer, z["base_ft"], z["top_ft"], text,
                          {"scale": "icing", "value": z["risk"]}, group))
    return rows


def _cat_rows(layers: list[dict], layer: str, label: str) -> list[dict]:
    rows = []
    for z in layers or []:
        if z.get("risk") == "none":
            continue
        text = (f"{fmt_fl(z['base_ft'])}–{fmt_fl(z['top_ft'])} {label} {z['risk']}"
                + _extras([_fmt_ri(z.get("richardson_number"))]))
        rows.append(_band(layer, z["base_ft"], z["top_ft"], text, {"scale": "cat", "value": z["risk"]}))
    return rows


def surface_obscuration(sounding: dict, cloud_layers: list[dict], terrain_ft: float) -> dict | None:
    """Port of ``computeSurfaceObscurationFromCloudLayers`` (surface-obscuration.ts)."""
    vis = sounding.get("visibility_m")
    t2 = sounding.get("temperature_2m_c")
    td2 = sounding.get("dewpoint_2m_c")
    cc_low = sounding.get("cloud_cover_low_pct")

    severity = reason = None
    if vis is not None and vis < 5000:
        severity = "lifr" if vis < 1000 else "ifr" if vis < 3000 else "mvfr"
        reason = "visibility"
    elif (vis is None and cc_low is not None and cc_low >= 80
          and t2 is not None and td2 is not None and t2 - td2 < 2):
        severity = "lifr" if (t2 - td2) < 0.5 else "ifr"
        reason = "low_cloud_dd"
    if severity is None:
        return None

    levels = sorted(
        ({"alt": cl["base_ft"], "dd": cl.get("mean_dewpoint_depression_c")}
         for cl in cloud_layers if cl["base_ft"] > terrain_ft),
        key=lambda lv: lv["alt"],
    )
    top = terrain_ft + 1500
    dry = next((lv for lv in levels if lv["dd"] is not None and lv["dd"] > 4), None)
    if dry is not None:
        top = min(top, dry["alt"])
    elif levels and all(lv["dd"] is None for lv in levels):
        top = min(top, levels[0]["alt"])
    top = max(top, terrain_ft + 500)

    rh = None
    if t2 is not None and td2 is not None:
        a, b = 17.625, 243.04
        rh = max(0.0, min(100.0, math.exp(a * td2 / (b + td2)) / math.exp(a * t2 / (b + t2)) * 100))
    return {"base_ft": terrain_ft, "top_ft": top, "severity": severity, "vis_m": vis,
            "t_c": t2, "td_c": td2, "rh_pct": rh, "reason": reason}


def _obscuration_row(z: dict) -> dict:
    sev = z["severity"]
    metar = "FG" if sev == "lifr" else "BR/MIFG" if sev == "ifr" else "BR"
    vis = f"vis {_fmt_visibility(z['vis_m'])}" if z["vis_m"] is not None else "vis n/a"
    t = f"{z['t_c']:.0f}°C" if z["t_c"] is not None else "—"
    td = f"{z['td_c']:.0f}°C" if z["td_c"] is not None else "—"
    rh = f"{round(z['rh_pct'])}%" if z["rh_pct"] is not None else "—"
    text = (f"{fmt_fl(z['base_ft'])}–{fmt_fl(z['top_ft'])} {sev.upper()} {metar}"
            + _extras([vis, f"T/Td {t}/{td}", f"RH {rh}"]) + f" [{z['reason']}]")
    return _band("surface-obscuration-bands", z["base_ft"], z["top_ft"], text,
                 {"scale": "obscuration", "value": sev}, "Surface obscuration")


def _corridor_rows(layers: list[dict] | None) -> list[dict]:
    """Corridor cloud (#1131): the worst case in the 30 km line across track."""
    rows: list[dict] = []
    for cl in layers or []:
        cover = cl.get("mean_cloud_cover_pct")
        share = cl.get("cloudy_share_pct")
        bkn = cl.get("bkn_share_pct")
        tail = ""
        if share is not None:
            tail = f" · {round(share)}% of corridor cloudy"
            if bkn:
                tail += f", {round(bkn)}% BKN+"
        text = (f"Corridor: {cl['coverage']} {fmt_fl(cl['base_ft'])}–{fmt_fl(cl['top_ft'])}"
                + _extras([_fmt_cc(cover)]) + tail)
        rows.append(_band("nwp-cloud-bands", cl["base_ft"], cl["top_ft"], text,
                          {"scale": "nwp_cloud", "value": cover, "coverage": cl["coverage"]},
                          "Corridor cloud"))
    return rows


def model_rows(
    sounding: dict | None,
    terrain_ft: float,
    sun: dict | None = None,
    corridor: list[dict] | None = None,
) -> list[dict]:
    """Every row for one (point, model) column, top-down, column rows last.

    ``corridor`` (#1131) is the point's corridor cloud layers for the model;
    they read as NWP cloud rows saying how much of the corridor is cloudy.
    """
    rows: list[dict] = []
    if terrain_ft > 0:
        rows.append(_band("terrain", 0, terrain_ft, f"Terrain: {_fmt_ft(terrain_ft)} ft"))
    if sun is not None:
        rows.append(_column("night-shading", _sun_text(sun), "Sun"))
    if not sounding:
        return _ordered(rows)

    for cl in sounding.get("cloud_layers") or []:
        text = (f"{fmt_fl(cl['base_ft'])}–{fmt_fl(cl['top_ft'])} {cl['coverage']}"
                + _extras([_fmt_dd(cl.get("mean_dewpoint_depression_c")),
                           _fmt_t(cl.get("mean_temperature_c"))]))
        rows.append(_band("cloud-bands", cl["base_ft"], cl["top_ft"], text,
                          {"scale": "cloud_dd", "value": cl.get("mean_dewpoint_depression_c"),
                           "coverage": cl["coverage"]}))

    nwp_layers = sounding.get("nwp_cloud_layers")
    for cl in nwp_layers or []:
        tag = " [band]" if cl.get("source") == "grib" else ""
        cover = cl.get("mean_cloud_cover_pct")
        text = (f"NWP: {cl['coverage']} {fmt_fl(cl['base_ft'])}–{fmt_fl(cl['top_ft'])}"
                + _extras([_fmt_cc(cover), _fmt_t(cl.get("mean_temperature_c"))]) + tag)
        rows.append(_band("nwp-cloud-bands", cl["base_ft"], cl["top_ft"], text,
                          {"scale": "nwp_cloud", "value": cover, "coverage": cl["coverage"]}))
    rows += _corridor_rows(corridor)

    rows += _icing_rows(sounding.get("icing_zones"), "icing-bands", "Icing (Ogimet-DD)")
    rows += _icing_rows(sounding.get("icing_ogimet_nwp_zones"), "icing-ogimet-nwp-bands",
                        "Icing (Ogimet-NWP)")

    for z in sounding.get("sfip_zones") or []:
        if z.get("risk") == "none":
            continue
        score = f"SFIP {round(z['mean_sfip_100'])}/100" if z.get("mean_sfip_100") is not None else "SFIP"
        proxy = " [proxy]" if z.get("variant", "full") != "full" else ""
        text = (f"{fmt_fl(z['base_ft'])}–{fmt_fl(z['top_ft'])} {score} {z.get('icing_type', '')}".rstrip()
                + _extras([_fmt_t(z.get("mean_temperature_c"))]) + proxy)
        rows.append(_band("sfip-bands", z["base_ft"], z["top_ft"], text,
                          {"scale": "sfip", "value": z["risk"]}))

    rows += _icing_rows(sounding.get("ieng_icing_zones"), "ieng-icing-bands", "IENG")

    for z in sounding.get("sld_zones") or []:
        if z.get("risk") == "none":
            continue
        text = f"{fmt_fl(z['base_ft'])}–{fmt_fl(z['top_ft'])} {z['risk']} {z.get('mechanism') or 'unknown'}"
        rows.append(_band("sld-bands", z["base_ft"], z["top_ft"], text,
                          {"scale": "sld", "value": z["risk"]}, "SLD"))

    vm = sounding.get("vertical_motion") or {}
    rows += _cat_rows(vm.get("cat_risk_layers"), "cat-bands", "CAT")
    rows += _cat_rows(vm.get("e_shear_layers"), "e-shear-bands", "E-Shear")

    indices = sounding.get("indices") or {}
    conv = sounding.get("convective") or {}
    if conv.get("risk_level", "none") != "none" and conv.get("base_ft") is not None \
            and conv.get("top_ft") is not None:
        cape = indices.get("cape_surface_jkg") or 0
        cin = indices.get("cin_surface_jkg")
        if cin is None:
            cin = conv.get("cin_jkg") or 0
        head = f"Thermo Conv: {conv['risk_level']}" + _extras(
            [f"CAPE {round(cape)}" if cape > 0 else "", f"CIN {round(cin)}" if cin < 0 else ""])
        lcl, el = indices.get("lcl_altitude_ft"), indices.get("el_altitude_ft")
        tail = (f"LCL→EL: {fmt_fl(lcl)}–{fmt_fl(el)}" if lcl is not None and el is not None
                else f"Tower: {fmt_fl(conv['base_ft'])}–{fmt_fl(conv['top_ft'])}")
        rows.append(_band("thermo-convective-bg", conv["base_ft"], conv["top_ft"], f"{head}\n{tail}",
                          {"scale": "convective_tower", "value": conv["risk_level"]}))

    nconv = sounding.get("convective_nwp") or {}
    nrisk = nconv.get("risk_level", "none")
    if nrisk not in ("none", "marginal"):
        tag = f" [{nconv['method']}]" if nconv.get("method") else ""
        cover, cp = nconv.get("cover_pct"), nconv.get("convective_precip_mm_h")
        if nconv.get("base_ft") is None or nconv.get("top_ft") is None:
            ev = f"cp {cp:.1f} mm/h" if cp is not None else (f"{round(cover)}% cover" if cover is not None else "")
            text = f"NWP Conv: {nrisk}\nTower: depth unresolved{f' ({ev})' if ev else ''}{tag}"
            rows.append(_column("nwp-convective-bg", text, swatch={"scale": "convective_wash", "value": nrisk}))
        else:
            text = (f"NWP Conv: {nrisk}" + _extras([f"{round(cover)}% cover" if cover is not None else ""])
                    + f"\nTower: {fmt_fl(nconv['base_ft'])}–{fmt_fl(nconv['top_ft'])}{tag}")
            rows.append(_band("nwp-convective-bg", nconv["base_ft"], nconv["top_ft"], text,
                              {"scale": "convective_tower", "value": nrisk}))

    for inv in sounding.get("inversion_layers") or []:
        sfc = " (sfc)" if inv.get("surface_based") else ""
        text = f"{fmt_fl(inv['base_ft'])}–{fmt_fl(inv['top_ft'])} +{inv['strength_c']:.1f}°C{sfc}"
        rows.append(_band("inversion-bands", inv["base_ft"], inv["top_ft"], text,
                          {"scale": "inversion", "value": inv["strength_c"]}, "Inversion"))

    # Surface obscuration reads the NWP cloud layers when the model has them
    # (null = no native envelope; [] = clear sky, still "available").
    obsc = surface_obscuration(
        sounding, nwp_layers if nwp_layers is not None else (sounding.get("cloud_layers") or []),
        terrain_ft)
    if obsc is not None:
        rows.append(_obscuration_row(obsc))

    for layer, key, label in (
        ("freezing-level", "freezing_level_ft", "0°C"),
        ("minus-10c", "minus10c_level_ft", "-10°C"),
        ("minus-20c", "minus20c_level_ft", "-20°C"),
        ("lcl", "lcl_altitude_ft", "LCL"),
        ("lfc", "lfc_altitude_ft", "LFC"),
        ("el", "el_altitude_ft", "EL"),
    ):
        alt = indices.get(key)
        if alt is not None:
            rows.append(_line(layer, alt, f"{label}: {_fmt_ft(alt)} ft"))

    return _ordered(rows)


def _sun_text(sun: dict) -> str:
    az = f"az {round(sun['azimuth_deg']):03d}°T"
    elev = sun["elevation_deg"]
    if elev <= 0:
        return f"{abs(elev):.0f}° below horizon · {az}"
    rel = sun["relative_bearing_deg"]
    mag = abs(rel)
    side = "right" if rel >= 0 else "left"
    aligned = ("dead ahead" if mag <= 5 else "dead astern" if mag >= 175
               else f"{mag:.0f}° {side} of track")
    return f"{elev:.0f}° up · {az} · {aligned}"


def _ordered(rows: list[dict]) -> list[dict]:
    """Top-down like the chart: highest top first; whole-column rows last."""
    banded = [r for r in rows if r["kind"] != "column"]
    column = [r for r in rows if r["kind"] == "column"]
    banded.sort(key=lambda r: (-r["top_ft"], -r["base_ft"]))
    return banded + column


# ── terrain / header ────────────────────────────────────────────────────────


def terrain_at(profile: list[dict], distance_nm: float) -> float:
    """Linear interpolation over the elevation profile (``interpolateTerrainElevation``).

    Voids (``elevation_ft`` None) are skipped, as on the web, unlike the
    advisories' ``terrain_at_distance`` which reports them as unknown.
    """
    return _TerrainProfile(profile).at(distance_nm)


class _TerrainProfile:
    """The profile's known samples, filtered once, for many lookups (bisect)."""

    def __init__(self, profile: list[dict]) -> None:
        pts = [p for p in profile if p.get("elevation_ft") is not None]
        self._dist = [float(p["distance_nm"]) for p in pts]
        self._elev = [float(p["elevation_ft"]) for p in pts]

    def at(self, distance_nm: float) -> float:
        d, e = self._dist, self._elev
        if not d:
            return 0.0
        if distance_nm <= d[0]:
            return e[0]
        if distance_nm >= d[-1]:
            return e[-1]
        i = bisect.bisect_right(d, distance_nm)  # d[i-1] <= distance_nm < d[i]
        span = d[i] - d[i - 1]
        t = (distance_nm - d[i - 1]) / span if span > 0 else 0.0
        return e[i - 1] + t * (e[i] - e[i - 1])


def _iso_z(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def build_inspector_rows(ra_data: dict, elevation: dict | None) -> dict:
    """The model part of the inspector payload from a route-analyses dict."""
    terrain_profile = _TerrainProfile((elevation or {}).get("points") or [])
    sun_by_dist = {
        round(sp["distance_nm"] * 10): sp for sp in ((ra_data.get("sun") or {}).get("points") or [])
    }
    models = list(ra_data.get("models") or [])
    points: list[dict] = []
    per_model: dict[str, list[list[dict]]] = {m: [] for m in models}
    for rpa in ra_data.get("analyses") or []:
        dist = rpa["distance_from_origin_nm"]
        terrain = terrain_profile.at(dist)
        points.append({
            "point_index": rpa["point_index"],
            "distance_nm": dist,
            "time": _iso_z(rpa.get("interpolated_time")),
            "waypoint": rpa.get("waypoint_icao"),
            "terrain_ft": round(terrain),
        })
        sun = sun_by_dist.get(round(dist * 10))
        for m in models:
            per_model[m].append(model_rows(
                (rpa.get("sounding") or {}).get(m), terrain, sun,
                corridor=(rpa.get("corridor_cloud_layers") or {}).get(m),
            ))
    return {"version": INSPECTOR_VERSION, "points": points, "models": per_model}


# ── observed (serve time, from the snapshot's live-overlaid payload) ──────

_FINE_FL_STEP = 10
_COARSE_TOP_BANDS = [
    ("FL000-050", 0, 5000), ("FL050-150", 5000, 15000), ("FL150-250", 15000, 25000),
    ("FL250-400", 25000, 40000), ("FL400+", 40000, 60000),
]
#: ``OBSERVED_MATCH_TOLERANCE_NM`` in data-extract.ts.
_OBSERVED_MATCH_TOLERANCE_NM = 6


def _pick_annulus(annuli: list[dict], radius: float) -> dict | None:
    if not annuli:
        return None
    best = annuli[0]
    for a in annuli:
        if a.get("radius_nm") == radius:
            return a
        if abs(a["radius_nm"] - radius) < abs(best["radius_nm"] - radius):
            best = a
    return best


def observed_rows(observed: dict | None, distances_nm: list[float]) -> list[list[dict]] | None:
    """Observed radar / rain / lightning / cloud-top rows per route point.

    Port of ``buildObserved`` + ``mergeObserved`` and the ``observed-surface``
    / ``observed-tops`` tooltip entries, at the widest sampled corridor (the
    web default). A clause is only written for a stream that reported: a
    struct default must never read as "no echo" or "no flashes".
    """
    if not observed:
        return None
    radii = observed.get("radii_nm") or []
    if not radii:
        return None
    radius = max(radii)
    dist_by_id = {s["id"]: s["enroute_distance_nm"] for s in observed.get("stations") or []
                  if s.get("enroute_distance_nm") is not None}
    by_id: dict[str, dict] = {}

    def slot(sid: str) -> dict | None:
        if sid not in dist_by_id:
            return None
        return by_id.setdefault(sid, {"distance_nm": dist_by_id[sid]})

    streams = {k: observed.get(k) for k in ("reflectivity", "rain_rate", "lightning", "cloud_tops")}
    for key, field in streams.items():
        for st in (field or {}).get("stations") or []:
            pt = slot(st.get("station_id"))
            ann = _pick_annulus(st.get("annuli") or [], radius)
            if pt is None or ann is None:
                continue
            pt[key] = ann

    samples = sorted(by_id.values(), key=lambda p: p["distance_nm"])
    profile = observed.get("radar_profile")
    out: list[list[dict]] = []
    for d in distances_nm:
        best = min(samples, key=lambda p: abs(p["distance_nm"] - d), default=None)
        if best is None or abs(best["distance_nm"] - d) > _OBSERVED_MATCH_TOLERANCE_NM:
            rows = []
        else:
            rows = _observed_point_rows(best, streams)
        if profile:
            rows = _ordered(rows + radar_profile_rows(profile, d))
        out.append(rows)
    return out


#: ``RADAR_PROFILE_MATCH_NM`` / ``RADAR_DRAW_MIN_DBZ`` in observed-radar.ts.
_RADAR_MATCH_NM = 1.0
_RADAR_MIN_DBZ = 10
_RADAR_NOT_SEEN = -128
_RADAR_GROUP = "Observed radar heights"


def radar_profile_rows(profile: dict, distance_nm: float) -> list[dict]:
    """Rows for the radar-volume profile (#1093) at one route distance.

    Port of the ``observed-radar`` tooltip entry: three-state bands (echo
    with its peak, no echo, not seen by radar) and one column row with the
    echo and core tops. Empty when no profile column is within 1 NM.
    """
    dists = profile.get("distances_nm") or []
    if not dists:
        return []
    i = min(range(len(dists)), key=lambda k: abs(dists[k] - distance_nm))
    if abs(dists[i] - distance_nm) > _RADAR_MATCH_NM:
        return []
    step = profile.get("alt_step_ft") or 500
    rows: list[dict] = []
    # Merge the column's runs into three states, keeping each echo run's peak.
    state_runs: list[list] = []  # [state, base_row, n_rows, peak]
    row = 0
    for code, count in profile["columns"][i]:
        if code == _RADAR_NOT_SEEN:
            state, peak = "unseen", None
        elif code >= _RADAR_MIN_DBZ:
            state, peak = "echo", code
        else:
            state, peak = "clear", None
        last = state_runs[-1] if state_runs else None
        if last and last[0] == state:
            last[2] += count
            if peak is not None:
                last[3] = max(last[3], peak)
        else:
            state_runs.append([state, row, count, peak])
        row += count
    for state, base, n, peak in state_runs:
        text = {"echo": f"echo, peak {peak} dBZ", "clear": "no echo",
                "unseen": "not seen by radar"}[state]
        rows.append(_band("observed-radar", base * step, (base + n) * step, text, group=_RADAR_GROUP))
    parts: list[str] = []
    for key, label in (("echo_top", "echo top"), ("core_top", "core top")):
        top = (profile.get(f"{key}_ft") or [None] * len(dists))[i]
        if top is None:
            continue
        capped = (profile.get(f"{key}_capped") or [False] * len(dists))[i]
        parts.append(f"{label} {top:,} ft{' or higher' if capped else ''}")
    age = (profile.get("column_age_minutes") or [None] * len(dists))[i]
    if age is not None:
        parts.append(f"scan {round(age)} min old")
    if parts:
        rows.append(_column("observed-radar", " · ".join(parts), _RADAR_GROUP))
    return rows


def _observed_point_rows(pt: dict, streams: dict) -> list[dict]:
    parts: list[str] = []
    refl = pt.get("reflectivity")
    if streams["reflectivity"] is not None and refl is not None:
        if refl.get("insufficient_coverage"):
            parts.append("no radar coverage")
        elif refl.get("max_value") is not None:
            parts.append(f"{refl['max_value']:.0f} dBZ")
        else:
            parts.append("no echo")
    rate = pt.get("rain_rate")
    if streams["rain_rate"] is not None and rate is not None \
            and not rate.get("insufficient_coverage") and rate.get("max_value") is not None:
        parts.append(f"{rate['max_value']:.1f} mm/h")
    if streams["lightning"] is not None:
        lt = pt.get("lightning") or {}
        n = lt.get("flash_count") or 0
        if n > 0:
            r = lt.get("flashes_per_1000km2_per_min")
            rate_s = f" ({r:.1f}/1000km²/min)" if r is not None else ""
            parts.append(f"{n} flash{'' if n == 1 else 'es'}{rate_s}")
        else:
            parts.append("no flashes")
    rows: list[dict] = []
    if parts:
        rows.append(_column("observed-surface", " · ".join(parts), "Observed radar & lightning"))

    tops = pt.get("cloud_tops")
    if streams["cloud_tops"] is not None and tops is not None:
        group = "Observed cloud tops"
        if tops.get("insufficient_coverage"):
            rows.append(_column("observed-tops", "no retrieval here", group))
        else:
            tail = _tops_tail(tops)
            looked = tops.get("valid_px") or 0
            fine = tops.get("fl_fine") or {}
            if fine:
                bins = []
                for k, count in fine.items():
                    try:
                        fl = int(k)
                    except (TypeError, ValueError):
                        continue
                    bins.append((f"FL{fl:03d}-{fl + _FINE_FL_STEP:03d}", fl * 100,
                                 (fl + _FINE_FL_STEP) * 100, count))
                bins.sort(key=lambda b: b[1])
            else:
                bins = [(label, lo, hi, (tops.get("fl_bins") or {}).get(label, 0))
                        for label, lo, hi in _COARSE_TOP_BANDS]
            for label, lo, hi, count in bins:
                if count <= 0:
                    continue
                pct = count / looked * 100 if looked > 0 else 0
                share = f"{round(pct)}%" if pct >= 1 else "<1%"
                rows.append(_band("observed-tops", lo, hi,
                                  " · ".join([f"{label} · {share} of sky ({count} px)"] + tail), group=group))
            if tops.get("highest_fl") is not None:
                rows.append(_column("observed-tops",
                                    " · ".join([f"highest top FL{round(tops['highest_fl'])}"] + tail), group))
    return _ordered(rows)


def _tops_tail(tops: dict) -> list[str]:
    tail: list[str] = []
    if tops.get("coldest_top_k") is not None:
        tail.append(f"coldest {tops['coldest_top_k'] - 273.15:.0f}°C")
    cl = tops.get("highest_cloudiness")
    if cl is not None:
        pct = round(cl * 100)
        how = "solid" if pct >= 90 else "broken" if pct >= 50 else "thin"
        tail.append(f"{pct}% opaque ({how})")
    if tops.get("highest_aviation_fl") is not None:
        tail.append(f"≈FL{round(tops['highest_aviation_fl'])} pressure")
    detected = tops.get("detected_px") or 0
    multi = ((tops.get("quality_method") or {}).get("9") or 0) / detected if detected > 0 else 0
    if multi > 0.1:
        tail.append(f"{round(multi * 100)}% multi-layer suspect")
    return tail


# ── sidecar I/O ────────────────────────────────────────────────────────────


def write_inspector_sidecar(pack_dir: Path, ra_data: dict, elevation: dict | None) -> int:
    """Build and gzip-write ``inspector_rows.json.gz``; returns the point count."""
    payload = build_inspector_rows(ra_data, elevation)
    if not payload["points"]:
        return 0
    _write_sidecar(pack_dir, payload)
    return len(payload["points"])


def _write_sidecar(pack_dir: Path, payload: dict) -> None:
    data = gzip.compress(json.dumps(payload, separators=(",", ":")).encode())
    # Unique temp name: two requests rebuilding the same old pack must not
    # interleave writes into one temp file before the atomic rename.
    tmp = pack_dir / f"{SIDECAR_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_bytes(data)
        tmp.replace(pack_dir / SIDECAR_FILENAME)
    finally:
        # A failed write (disk full) must not leave one more uniquely named file.
        tmp.unlink(missing_ok=True)


def read_inspector_sidecar(pack_dir: Path) -> dict | None:
    path = pack_dir / SIDECAR_FILENAME
    if not path.exists():
        return None
    try:
        payload = json.loads(gzip.decompress(path.read_bytes()))
    except Exception:
        logger.warning("Failed to read inspector sidecar %s, rebuilding", path, exc_info=True)
        return None
    return payload if payload.get("version") == INSPECTOR_VERSION else None


def load_inspector_rows(pack_dir: Path, snapshot: dict | None = None) -> dict | None:
    """Sidecar (or an on-the-fly build for older packs) plus the observed rows.

    ``snapshot`` is the already live-overlaid ``briefing.json`` dict when the
    caller has it; observed rows are added from its ``observed_conditions``.
    Returns None when the pack has no route analyses.
    """
    payload = read_inspector_sidecar(pack_dir)
    if payload is None:
        ra_path = pack_dir / "route_analyses.json"
        if not ra_path.exists():
            return None
        elevation = None
        el_path = pack_dir / "elevation_profile.json"
        if el_path.exists():
            try:
                elevation = json.loads(el_path.read_text())
            except (ValueError, OSError):
                elevation = None
        payload = build_inspector_rows(json.loads(ra_path.read_text()), elevation)
        # Cache the rebuild (older pack, or a sidecar from an older version) so
        # the next request reads it instead of building again. Best effort: a
        # read-only pack dir still serves the rows.
        if payload["points"]:
            try:
                _write_sidecar(pack_dir, payload)
            except OSError:
                logger.warning("Could not cache inspector sidecar in %s", pack_dir, exc_info=True)
    if snapshot:
        rows = observed_rows(snapshot.get("observed_conditions"),
                             [p["distance_nm"] for p in payload["points"]])
        if rows is not None:
            payload["observed"] = rows
    return payload
