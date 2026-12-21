"""Rebuild ``a1_step12.grib2``: real IFS 50r2 full-GRIB2 messages, cropped (#1126).

Source: ECMWF's static sample https://data.ecmwf.int/mtg2_sample/ (MARS
expver=2250, date 20261119 00 UTC, od/oper/fc/sfc, 1x1 degree). Download the
per-parameter files listed in ``PARAMS`` into one folder, then run

    python tests/fixtures/ecmwf_50r2/build_fixture.py <folder>

Each message keeps ECMWF's own header (paramId, units, stepRange, level type);
only the grid is cut to 46-52N, 1W-9E and the packing set to grid_simple so
the file stays small and decodes without CCSDS support. Step 12 only, plus
every ``max_i10fg`` window ending at 12 (11-12, 9-12, 6-12).
"""

from __future__ import annotations

import sys
from pathlib import Path

import eccodes
import numpy as np

PARAMS = (
    "228228_od_oper_fc_sfc_tp", "228143_od_oper_fc_sfc_cp", "228144_od_oper_fc_sfc_sf",
    "231001_od_oper_fc_sfc_fzrawe", "228164_od_oper_fc_sfc_tcc", "3073_od_oper_fc_sfc_lcc",
    "3074_od_oper_fc_sfc_mcc", "3075_od_oper_fc_sfc_hcc", "237318_od_oper_fc_sfc_max_i10fg",
    "167_od_oper_fc_sfc_2t", "151_od_oper_fc_sfc_msl",
)
LAT_N, LAT_S, LON_W, LON_E = 52, 46, -1, 9
OUT = Path(__file__).with_name("a1_step12.grib2")


def crop(gid) -> bytes:
    vals = eccodes.codes_get_values(gid).reshape(
        eccodes.codes_get(gid, "Nj"), eccodes.codes_get(gid, "Ni"))
    # Sample grid: 90N..90S, 0..359E, 1 degree.
    rows = range(90 - LAT_N, 90 - LAT_S + 1)
    cols = [c % 360 for c in range(LON_W, LON_E + 1)]
    sub = vals[np.ix_(list(rows), cols)]
    h = eccodes.codes_clone(gid)
    eccodes.codes_set(h, "packingType", "grid_simple")
    eccodes.codes_set(h, "Ni", sub.shape[1])
    eccodes.codes_set(h, "Nj", sub.shape[0])
    eccodes.codes_set(h, "latitudeOfFirstGridPointInDegrees", float(LAT_N))
    eccodes.codes_set(h, "latitudeOfLastGridPointInDegrees", float(LAT_S))
    eccodes.codes_set(h, "longitudeOfFirstGridPointInDegrees", float(LON_W % 360))
    eccodes.codes_set(h, "longitudeOfLastGridPointInDegrees", float(LON_E))
    eccodes.codes_set_values(h, sub.ravel())
    msg = eccodes.codes_get_message(h)
    eccodes.codes_release(h)
    return msg


def main(folder: str) -> None:
    out = bytearray()
    for stem in PARAMS:
        path = next(Path(folder).glob(f"{stem}_*.grib2"))
        with open(path, "rb") as f:
            while (gid := eccodes.codes_grib_new_from_file(f)) is not None:
                if eccodes.codes_get(gid, "stepRange", str).split("-")[-1] == "12":
                    out += crop(gid)
                eccodes.codes_release(gid)
    OUT.write_bytes(bytes(out))
    print(f"{OUT}: {len(out)} bytes")


if __name__ == "__main__":
    main(sys.argv[1])
