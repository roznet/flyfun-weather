"""Synthetic ODIM_H5 polar files (SCAN and PVOL) for the radar volume tests (#1093).

Written at test time, not committed: the structure follows the ODIM_H5 2.x
spec as the Open Radar Data files carry it (root ``what/where/how``, one
``datasetN`` per sweep with ``where`` elangle/nbins/nrays/rstart/rscale,
``what`` start time, ``dataM/what`` quantity/gain/offset/nodata/undetect).
Real files are checked on a Mac (see the PR's test step).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import h5py
import numpy as np

GAIN = 0.5
OFFSET = -32.0
NODATA = 255
UNDETECT = 0


def encode(dbz: np.ndarray) -> np.ndarray:
    return np.clip(np.rint((dbz - OFFSET) / GAIN), 1, 254).astype(np.uint8)


def sweep_array(nrays: int, nbins: int, rscale_m: float, echoes=(), nodata_bins=None) -> np.ndarray:
    """``echoes``: (dbz, r0_km, r1_km, az0, az1) boxes; everything else undetect."""
    raw = np.full((nrays, nbins), UNDETECT, dtype=np.uint8)
    r_km = (np.arange(nbins) + 0.5) * rscale_m / 1000.0
    az = (np.arange(nrays) + 0.5) * 360.0 / nrays
    for dbz, r0, r1, az0, az1 in echoes:
        rows = (az >= az0) & (az < az1)
        cols = (r_km >= r0) & (r_km < r1)
        raw[np.ix_(rows, cols)] = encode(np.array(dbz, dtype=float))
    if nodata_bins is not None:
        raw[:, nodata_bins[0]:nodata_bins[1]] = NODATA
    return raw


def write_odim(
    path: Path,
    *,
    node: str,
    lat: float,
    lon: float,
    height_m: float,
    sweeps: list[dict],
    obj: str = "PVOL",
    quantity: str = "DBZH",
    extra_quantity: str | None = "TH",
) -> Path:
    """``sweeps``: dicts with elangle, time (datetime), data (uint8 array),
    rscale (m), optional rstart (km), startazA_first (deg)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as f:
        f.attrs["Conventions"] = np.bytes_("ODIM_H5/V2_3")
        what = f.create_group("what")
        first: datetime = sweeps[0]["time"]
        what.attrs["object"] = np.bytes_(obj)
        what.attrs["date"] = np.bytes_(first.strftime("%Y%m%d"))
        what.attrs["time"] = np.bytes_(first.strftime("%H%M%S"))
        what.attrs["source"] = np.bytes_(f"WMO:00000,NOD:{node}")
        where = f.create_group("where")
        where.attrs["lat"] = lat
        where.attrs["lon"] = lon
        where.attrs["height"] = height_m
        how = f.create_group("how")
        how.attrs["beamwH"] = 1.0
        for i, sw in enumerate(sweeps, start=1):
            ds = f.create_group(f"dataset{i}")
            dsw = ds.create_group("where")
            data = sw["data"]
            dsw.attrs["elangle"] = float(sw["elangle"])
            dsw.attrs["nbins"] = int(data.shape[1])
            dsw.attrs["nrays"] = int(data.shape[0])
            dsw.attrs["rstart"] = float(sw.get("rstart", 0.0))
            dsw.attrs["rscale"] = float(sw["rscale"])
            dsw.attrs["a1gate"] = 0
            dswhat = ds.create_group("what")
            dswhat.attrs["product"] = np.bytes_("SCAN")
            dswhat.attrs["startdate"] = np.bytes_(sw["time"].strftime("%Y%m%d"))
            dswhat.attrs["starttime"] = np.bytes_(sw["time"].strftime("%H%M%S"))
            if "startazA_first" in sw:
                dshow = ds.create_group("how")
                nrays = data.shape[0]
                dshow.attrs["startazA"] = (np.arange(nrays) * 360.0 / nrays + sw["startazA_first"]) % 360.0
            index = 1
            if extra_quantity:
                # A second moment first, so the reader must pick by quantity.
                other = ds.create_group(f"data{index}")
                other.create_dataset("data", data=np.zeros_like(data))
                ow = other.create_group("what")
                ow.attrs["quantity"] = np.bytes_(extra_quantity)
                ow.attrs["gain"] = 1.0
                ow.attrs["offset"] = 0.0
                ow.attrs["nodata"] = 255.0
                ow.attrs["undetect"] = 0.0
                index += 1
            grp = ds.create_group(f"data{index}")
            grp.create_dataset("data", data=data, compression="gzip")
            gw = grp.create_group("what")
            gw.attrs["quantity"] = np.bytes_(quantity)
            gw.attrs["gain"] = GAIN
            gw.attrs["offset"] = OFFSET
            gw.attrs["nodata"] = float(NODATA)
            gw.attrs["undetect"] = float(UNDETECT)
    return path


def key_name(node: str, when: datetime, elevs: list[float], quantities: str = "DBZH") -> str:
    return f"{node}@{when:%Y%m%dT%H%M}@{'_'.join(str(e) for e in elevs)}@{quantities}.h5"
