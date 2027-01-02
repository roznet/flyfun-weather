"""Write the web 3D view's `.a3d` fixture (#1072).

``web/tests/fixtures/atmos3d/step.a3d`` is a tiny step file written by the
server's own ``encode_step`` (every dtype, a NaN in each array, centres,
towers and fronts with links and symbols), and ``step.expected.json`` is what
``decode_step`` reads back from it. The web decoder's unit test
(``web/tests/unit/atmos3d.test.ts``) must read the same values, so the two
readers cannot drift apart. ``tests/test_atmos3d_web_fixture.py`` fails when
the files drift from the encoder: rerun this script then.

Usage:
    python scripts/export_atmos3d_fixture.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from weatherbrief.atmos3d.build import (
    Q_CLOUD, Q_CODE, Q_HEIGHT, Q_MSL, Q_OMEGA, Q_RATE, Q_SHADE, Q_WIND, SHADE_RULE,
)
from weatherbrief.atmos3d.encode import decode_step, encode_step

OUT_DIR = Path(__file__).resolve().parents[1] / "web" / "tests" / "fixtures" / "atmos3d"
STEP = OUT_DIR / "step.a3d"
EXPECTED = OUT_DIR / "step.expected.json"

# A 3 × 4 "Europe" lattice inside a 4 × 6 "wide" one, 1° apart.
EUROPE = {"lat0": 45.0, "lon0": 0.0, "dlat": 1.0, "dlon": 1.0, "n_lat": 3, "n_lon": 4}
WIDE = {"lat0": 44.0, "lon0": -1.0, "dlat": 1.0, "dlon": 1.0, "n_lat": 4, "n_lon": 6}
LEVELS = [925, 850, 700]


def _grid(shape: tuple[int, int], f) -> np.ndarray:
    i, j = np.indices(shape, dtype=np.float64)
    return f(i, j)


def build() -> tuple[bytes, str]:
    eu = (EUROPE["n_lat"], EUROPE["n_lon"])
    wide = (WIDE["n_lat"], WIDE["n_lon"])
    msl = _grid(eu, lambda i, j: 1000.0 + 2.5 * i - 1.3 * j)
    msl[0, 0] = np.nan
    wmsl = _grid(wide, lambda i, j: 995.0 + 2.0 * i + 0.7 * j)
    wmsl[3, 5] = np.nan
    zs = _grid(eu, lambda i, j: 120.0 + 310.0 * i + 55.0 * j)
    deg0l = _grid(eu, lambda i, j: 900.0 + 100.0 * j)
    degm10l = deg0l + 1800.0
    degm10l[2, 3] = np.nan
    tp = _grid(eu, lambda i, j: 0.3 * (i + j))
    tp[1, 1] = np.nan
    arrays = [
        ("msl", msl, Q_MSL), ("wide_msl", wmsl, Q_MSL), ("zs", zs, Q_HEIGHT),
        ("deg0l", deg0l, Q_HEIGHT), ("degm10l", degm10l, Q_HEIGHT),
        ("tp", tp, Q_RATE), ("cp", tp / 2, Q_RATE),
        ("ptype", _grid(eu, lambda i, j: np.where(j > 1, 5.0, 1.0)), Q_CODE),
    ]
    for k, L in enumerate(LEVELS):
        gh = _grid(eu, lambda i, j, k=k: 760.0 + 900.0 * k + 12.0 * i + 7.0 * j)
        cc = _grid(eu, lambda i, j, k=k: np.where((i + j + k) % 2 == 0, 35.0 + 10 * (i + j), 0.0))
        phase = _grid(eu, lambda i, j, k=k: np.where(cc > 0, (1 + (i + k) % 3) + 4 * ((j + k) % 2), 0))
        arrays += [(f"gh_{L}", gh, Q_HEIGHT), (f"cc_{L}", cc, Q_CLOUD), (f"phase_{L}", phase, Q_CODE)]
        u = _grid(eu, lambda i, j, k=k: 5.0 + 10.0 * k - 0.5 * j)
        u[0, 1] = 80.0  # clamps to +63.5
        arrays += [(f"u_{L}", u, Q_WIND), (f"v_{L}", -u / 2, Q_WIND)]
    arrays.append(("w_700", _grid(eu, lambda i, j: 0.05 * (i - j)), Q_OMEGA))
    # SFIP severity (#1087) on the first two levels only: the other levels
    # read as "above the icing band" (no array). Nodata in one cell.
    for k, L in enumerate(LEVELS[:2]):
        sev = _grid(eu, lambda i, j, k=k: (i + j + k) % 4)
        if k == 0:
            sev[0, 0] = np.nan
        arrays.append((f"icing_{L}", sev, Q_CODE))
    # Cloud shade (#1100) on 925 and 850 hPa: 700 hPa has none, so a reader
    # keeps the height grey there. Nodata in one cell.
    for k, L in enumerate(LEVELS[:2]):
        shade = _grid(eu, lambda i, j, k=k: ((i * 4 + j) / 11.0) * (1.0 - 0.4 * k))
        if k == 1:
            shade[2, 3] = np.nan
        arrays.append((f"shade_{L}", shade, Q_SHADE))
    # An extra cloud level (#1162) between 850 and 700 hPa, listed under
    # ``cloud_levels``: a reader that draws it sorts it in by pressure.
    gh800 = _grid(eu, lambda i, j: 2110.0 + 12.0 * i + 7.0 * j)
    cc800 = _grid(eu, lambda i, j: np.where((i + j) % 3 == 0, 50.0 + 10.0 * i, 0.0))
    arrays += [
        ("gh_800", gh800, Q_HEIGHT), ("cc_800", cc800, Q_CLOUD),
        ("phase_800", np.where(cc800 > 0, 1.0 + 4.0, 0.0), Q_CODE),
        ("icing_800", np.where(cc800 > 0, 1.0, 0.0), Q_CODE),
        ("shade_800", np.where(cc800 > 0, 0.2, 0.0), Q_SHADE),
    ]
    header = {
        "model": "ecmwf",
        "init": "2026-12-12T00:00:00Z",
        "valid": "2026-12-12T12:00:00Z",
        "step": 12,
        "frame": {"europe": EUROPE, "wide": WIDE},
        "levels": LEVELS,
        "cloud_levels": [800],
        "wind_levels": LEVELS,
        "front_levels": LEVELS,
        "centres": [
            {"kind": "L", "lat": 45.0, "lon": 1.0, "msl_hpa": 998.6, "closed_by": "250km", "outside": False},
            {"kind": "L", "lat": 47.0, "lon": -1.0, "msl_hpa": 989.0, "closed_by": None, "outside": True},
        ],
        "towers": [{"lat": 46.0, "lon": 2.0, "base_m": 900, "top_m": 9800, "n_cells": 3,
                    "area_km2": 2100, "cp_max_mm_h": 2.4, "risk": "high",
                    "mucape_max_jkg": 640, "lightning_max": 0.31, "lightning": True, "strength": "moderate"}],
        "fronts": {
            "levels": {
                "925": [{"kind": "cold", "length_km": 230.0,
                         "points": [[0.5, 45.5, 780], [1.5, 46.0, 790], [2.5, 46.5, None]],
                         "links": [[0, 0, 0, 1]], "symbols": [[0, 1], [1, 1]]}],
                "850": [{"kind": "cold", "length_km": 210.0,
                         "points": [[0.8, 45.7, 1480], [1.8, 46.2, 1490]], "links": [], "symbols": []}],
                "700": [],
            },
            "status": "ok", "gate": "default", "experimental": True,
        },
        "rules": {"cloud_min_pct": 30.0, "column_min_top_ft": 18000.0,
                  "heights": "m MSL on the model's own ground (z at sp)", "rate_gap_h": 3,
                  "icing": "sfip-paper", "shade": SHADE_RULE},
        "provenance": {"a1": "fixture", "a2": "fixture", "prev_a1": "fixture",
                       "hewson": None, "wide_msl": "ecmwf-open-data"},
    }
    data = encode_step(header, arrays)
    dec_header, dec = decode_step(data)

    def clean(a: np.ndarray) -> list:
        return [None if math.isnan(float(v)) else round(float(v), 4) for v in a.ravel()]

    expected = {
        "header": {k: v for k, v in dec_header.items() if k != "arrays"},
        "arrays": {name: clean(a) for name, a in dec.items()},
    }
    return data, json.dumps(expected, indent=1, sort_keys=True) + "\n"


def main() -> None:
    data, expected = build()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    STEP.write_bytes(data)
    EXPECTED.write_text(expected)
    print(f"{STEP} ({len(data)} B), {EXPECTED}")


if __name__ == "__main__":
    main()
