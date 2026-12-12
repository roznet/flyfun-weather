"""Build ``web/geo/atmos3d-basemap.json``: coastlines, borders and land mask for the 3D Synoptic view.

The 3D scene (#1072) draws coastlines and country borders on its "paper". Natural
Earth is public domain; the 50 m coastline and land-border layers are clipped to
the scene's wide frame (35–72°N × 45°W–40°E, padded half a degree) and rounded to
0.01° (~1 km, far below a pixel at the scene's 20 km per unit). The 50 m land
polygons give a land fraction at each node of the wide frame's 0.25° lattice
(4 × 4 samples per cell, even-odd fill so lakes cut out of the polygons stay
water), which colours the paper land / sea.

Needs numpy (in the project venv):

    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_coastline.geojson
    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_boundary_lines_land.geojson
    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_land.geojson
    python scripts/build_atmos3d_basemap.py ne_50m_coastline.geojson ne_50m_admin_0_boundary_lines_land.geojson ne_50m_land.geojson

Format: ``{"source", "bbox", "scale", "coast": [[lon0, lat0, lon1, lat1, ...], ...],
"borders": [...], "land": {"lat0", "lon0", "dlat", "dlon", "nlat", "nlon", "b64"}}``
with lon/lat as integers in units of 1/``scale`` degree, and ``land.b64`` the
base64 of ``nlat × nlon`` uint8 land fractions (0 sea … 255 land), row-major from
``lat0`` northward. The land grid carries its own geometry, so the client never
assumes it matches a step's frame.
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

import numpy as np

#: lon_min, lat_min, lon_max, lat_max: the atmos3d wide frame plus half a degree.
BBOX = (-45.5, 34.5, 40.5, 72.5)
SCALE = 100

#: The atmos3d wide frame (atmos3d/frame.py): 35–72°N, 45°W–40°E at 0.25°.
LAND_GRID = {"lat0": 35.0, "lon0": -45.0, "dlat": 0.25, "dlon": 0.25, "nlat": 149, "nlon": 341}
SUPERSAMPLE = 4

OUT = Path(__file__).resolve().parents[1] / "web/geo/atmos3d-basemap.json"


def _lines(geojson: dict):
    for feat in geojson["features"]:
        g = feat["geometry"]
        if g is None:
            continue
        if g["type"] == "LineString":
            yield g["coordinates"]
        elif g["type"] == "MultiLineString":
            yield from g["coordinates"]


def clip(geojson: dict) -> list[list[int]]:
    """Runs of consecutive in-frame vertices, quantised, duplicates dropped."""
    lo0, la0, lo1, la1 = BBOX
    out: list[list[int]] = []

    def flush(cur: list[int]) -> None:
        if len(cur) >= 4:
            out.append(cur)

    for line in _lines(geojson):
        cur: list[int] = []
        for lon, lat, *_ in line:
            if lo0 <= lon <= lo1 and la0 <= lat <= la1:
                x, y = round(lon * SCALE), round(lat * SCALE)
                if len(cur) >= 2 and cur[-2] == x and cur[-1] == y:
                    continue
                cur += [x, y]
            else:
                flush(cur)
                cur = []
        flush(cur)
    return out


def _rings(geojson: dict):
    for feat in geojson["features"]:
        g = feat["geometry"]
        if g is None:
            continue
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"] if g["type"] == "MultiPolygon" else []
        for poly in polys:
            yield from poly


def land_fraction(geojson: dict, grid: dict = LAND_GRID, n: int = SUPERSAMPLE) -> np.ndarray:
    """Land fraction in [0, 1] at each lattice node, from n × n samples over the
    node's cell (centred on it), by even-odd scanline fill of every ring."""
    lo0, la0, lo1, la1 = BBOX
    edges = []
    for ring in _rings(geojson):
        a = np.asarray(ring, dtype=float)[:, :2]
        if a[:, 0].max() < lo0 or a[:, 0].min() > lo1 or a[:, 1].max() < la0 or a[:, 1].min() > la1:
            continue
        edges.append(np.hstack([a[:-1], a[1:]]))
    e = np.vstack(edges)
    x0, y0, x1, y1 = e.T
    off = (np.arange(n) + 0.5) / n - 0.5
    lats = grid["lat0"] + (np.arange(grid["nlat"])[:, None] + off[None, :]).ravel() * grid["dlat"]
    lons = grid["lon0"] + (np.arange(grid["nlon"])[:, None] + off[None, :]).ravel() * grid["dlon"]
    fine = np.zeros((lats.size, lons.size), dtype=bool)
    for r, y in enumerate(lats):
        hit = (y0 <= y) != (y1 <= y)
        xs = np.sort(x0[hit] + (y - y0[hit]) * (x1[hit] - x0[hit]) / (y1[hit] - y0[hit]))
        fine[r] = np.searchsorted(xs, lons) % 2 == 1
    return fine.reshape(grid["nlat"], n, grid["nlon"], n).mean(axis=(1, 3))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("coastline")
    ap.add_argument("borders")
    ap.add_argument("land")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    coast = clip(json.loads(Path(args.coastline).read_text()))
    borders = clip(json.loads(Path(args.borders).read_text()))
    land = np.round(land_fraction(json.loads(Path(args.land).read_text())) * 255).astype(np.uint8)
    doc = {
        "source": "Natural Earth 50m coastline, admin-0 land boundaries and land (public domain)",
        "bbox": list(BBOX),
        "scale": SCALE,
        "coast": coast,
        "borders": borders,
        "land": {**LAND_GRID, "b64": base64.b64encode(land.tobytes()).decode("ascii")},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, separators=(",", ":")))
    n = sum(len(c) // 2 for c in coast) + sum(len(b) // 2 for b in borders)
    print(f"{args.out}: {len(coast)} coast + {len(borders)} border lines, {n} points, "
          f"land {land.mean() / 255:.0%} of the frame, {args.out.stat().st_size / 1e3:.0f} KB")


if __name__ == "__main__":
    main()
