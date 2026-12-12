"""Build ``web/geo/atmos3d-basemap.json``: coastlines and borders for the 3D Synoptic view.

The 3D scene (#1072) draws coastlines and country borders on its "paper". Natural
Earth is public domain; the 50 m coastline and land-border layers are clipped to
the scene's wide frame (35–72°N × 45°W–40°E, padded half a degree) and rounded to
0.01° (~1 km, far below a pixel at the scene's 20 km per unit).

No dependency beyond the standard library:

    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_coastline.geojson
    curl -LO https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_boundary_lines_land.geojson
    python scripts/build_atmos3d_basemap.py ne_50m_coastline.geojson ne_50m_admin_0_boundary_lines_land.geojson

Format: ``{"source", "bbox", "scale", "coast": [[lon0, lat0, lon1, lat1, ...], ...],
"borders": [...]}`` with lon/lat as integers in units of 1/``scale`` degree.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

#: lon_min, lat_min, lon_max, lat_max: the atmos3d wide frame plus half a degree.
BBOX = (-45.5, 34.5, 40.5, 72.5)
SCALE = 100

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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("coastline")
    ap.add_argument("borders")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    coast = clip(json.loads(Path(args.coastline).read_text()))
    borders = clip(json.loads(Path(args.borders).read_text()))
    doc = {
        "source": "Natural Earth 50m coastline + admin-0 land boundaries (public domain)",
        "bbox": list(BBOX),
        "scale": SCALE,
        "coast": coast,
        "borders": borders,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, separators=(",", ":")))
    n = sum(len(c) // 2 for c in coast) + sum(len(b) // 2 for b in borders)
    print(f"{args.out}: {len(coast)} coast + {len(borders)} border lines, {n} points, "
          f"{args.out.stat().st_size / 1e3:.0f} KB")


if __name__ == "__main__":
    main()
