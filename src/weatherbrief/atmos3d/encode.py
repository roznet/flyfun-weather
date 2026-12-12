"""The ``.a3d`` step file: a JSON header plus quantised typed arrays.

Layout (little-endian)::

    b"A3D1" | u32 header_len | header JSON (utf-8, space-padded to 4 bytes)
            | arrays, each starting on a 4-byte boundary

The header holds model, init, valid time, step, the lattices, the levels and,
for every array, ``{name, dtype, shape, offset, length, scale, add, nodata}``
where ``offset`` counts from the first byte after the header. The physical
value of a stored integer ``q`` is ``q * scale + add``; ``q == nodata`` means
no value. Vector data (H/L centres, towers, fronts with links and symbols,
provenance) lives in the header JSON.

The client reads it with a ``DataView`` (P2); Caddy gzips it on the wire, so
long runs of zeros (cloud below threshold, no rain) cost little.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass

import numpy as np

MAGIC = b"A3D1"
# The version this code writes, and every version it can still read.
#
# Versioning rule (designs/atmos3d.md "Format versions"): ADDING is not a new
# version: a new array, header key, level or vector feature, another model or
# frame, or a different dtype/scale for one array (each spec carries its own).
# Readers look arrays up by name, ignore what they do not know and treat every
# array as optional. CHANGING the meaning of an existing name (units, the
# phase bit layout, the front link shape) or the container (magic, alignment,
# endianness, compression) bumps FORMAT_VERSION, and the old version stays in
# READ_FORMATS: archived runs (NAS, kept forever) are in the format of the day
# they were built.
FORMAT_VERSION = 1
READ_FORMATS: frozenset[int] = frozenset({1})
_ALIGN = 4

# dtype name → (numpy dtype, nodata value). The nodata value sits at one end
# of the range so quantisation clamps to the other values.
DTYPES: dict[str, tuple[np.dtype, int]] = {
    "uint8": (np.dtype("<u1"), 255),
    "int8": (np.dtype("<i1"), -128),
    "uint16": (np.dtype("<u2"), 65535),
    "int16": (np.dtype("<i2"), -32768),
}


class A3DFormatError(ValueError):
    """A byte string is not a well-formed ``.a3d`` step file."""


@dataclass(frozen=True)
class Quant:
    """How one array is stored: ``dtype``, ``scale`` and ``add``.

    ``relative=True`` sets ``add`` per array to the field's minimum (floored to
    a multiple of ``scale``), for fields such as level heights whose range is
    small next to their value.
    """

    dtype: str
    scale: float = 1.0
    add: float = 0.0
    relative: bool = False


def quantise(values: np.ndarray, q: Quant) -> tuple[np.ndarray, float]:
    """``(stored integers, add)``; NaN → nodata, out-of-range clamped."""
    dt, nodata = DTYPES[q.dtype]
    info = np.iinfo(dt)
    lo, hi = int(info.min), int(info.max)
    # Keep the nodata value out of the data range.
    if nodata == lo:
        lo += 1
    else:
        hi -= 1
    arr = np.asarray(values, dtype=np.float64)
    finite = np.isfinite(arr)
    add = float(q.add)
    if q.relative and finite.any():
        add = float(np.floor(arr[finite].min() / q.scale) * q.scale)
    with np.errstate(invalid="ignore"):
        scaled = np.rint((arr - add) / q.scale)
    out = np.full(arr.shape, nodata, dtype=dt)
    out[finite] = np.clip(scaled[finite], lo, hi).astype(dt)
    return out, add


def dequantise(stored: np.ndarray, scale: float, add: float, nodata: int) -> np.ndarray:
    """Physical float32 values of a stored array, NaN where nodata."""
    out = stored.astype(np.float32) * np.float32(scale) + np.float32(add)
    out[stored == nodata] = np.nan
    return out


def encode_step(header: dict, arrays: list[tuple[str, np.ndarray, Quant]]) -> bytes:
    """Serialise one step. ``header`` must be JSON-able; ``arrays`` in order."""
    blobs: list[bytes] = []
    specs: list[dict] = []
    offset = 0
    for name, values, q in arrays:
        stored, add = quantise(values, q)
        raw = stored.tobytes(order="C")
        specs.append({
            "name": name,
            "dtype": q.dtype,
            "shape": list(stored.shape),
            "offset": offset,
            "length": len(raw),
            "scale": q.scale,
            "add": add,
            "nodata": DTYPES[q.dtype][1],
        })
        pad = (-len(raw)) % _ALIGN
        blobs.append(raw + b"\0" * pad)
        offset += len(raw) + pad
    full_header = dict(header)
    full_header["format"] = FORMAT_VERSION
    full_header["arrays"] = specs
    text = json.dumps(full_header, separators=(",", ":"), allow_nan=False).encode()
    text += b" " * ((-(len(MAGIC) + 4 + len(text))) % _ALIGN)
    return MAGIC + struct.pack("<I", len(text)) + text + b"".join(blobs)


def decode_header(data: bytes) -> tuple[dict, int]:
    """``(header, start of the array block)``; raises :class:`A3DFormatError`.

    Checks every array spec against the file: known dtype, byte length equal to
    shape × itemsize, aligned, inside the file. Reads no array.
    """
    if len(data) < 8 or data[:4] != MAGIC:
        raise A3DFormatError("bad magic")
    (hlen,) = struct.unpack("<I", data[4:8])
    start = 8 + hlen
    if hlen == 0 or start > len(data):
        raise A3DFormatError("header length past end of file")
    try:
        header = json.loads(data[8:start].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise A3DFormatError(f"header is not JSON ({exc})") from exc
    if not isinstance(header, dict):
        raise A3DFormatError("header is not an object")
    fmt = header.get("format")
    if type(fmt) is not int or fmt not in READ_FORMATS:
        raise A3DFormatError(f"unknown format version {fmt!r} (reads {sorted(READ_FORMATS)})")
    if start % _ALIGN:
        raise A3DFormatError("array block not aligned")
    specs = header.get("arrays")
    if not isinstance(specs, list):
        raise A3DFormatError("no array list")
    body = len(data) - start
    for spec in specs:
        try:
            dt, nodata = DTYPES[spec["dtype"]]
            shape = [int(n) for n in spec["shape"]]
            offset, length = int(spec["offset"]), int(spec["length"])
            float(spec["scale"]), float(spec["add"])
        except (KeyError, TypeError, ValueError) as exc:
            raise A3DFormatError(f"bad array spec {spec!r}") from exc
        if any(n < 0 for n in shape) or length != int(np.prod(shape)) * dt.itemsize:
            raise A3DFormatError(f"{spec['name']}: length does not match shape")
        if offset < 0 or offset % _ALIGN or offset + length > body:
            raise A3DFormatError(f"{spec['name']}: outside the file")
        if spec.get("nodata") != nodata:
            raise A3DFormatError(f"{spec['name']}: unexpected nodata")
    return header, start


def decode_step(data: bytes) -> tuple[dict, dict[str, np.ndarray]]:
    """``(header, {name: physical float32 array})`` — tests and tooling."""
    header, start = decode_header(data)
    out: dict[str, np.ndarray] = {}
    for spec in header["arrays"]:
        dt, nodata = DTYPES[spec["dtype"]]
        a = start + spec["offset"]
        stored = np.frombuffer(data, dtype=dt, count=int(np.prod(spec["shape"])), offset=a)
        out[spec["name"]] = dequantise(
            stored.reshape(spec["shape"]), spec["scale"], spec["add"], nodata,
        )
    return header, out


__all__ = [
    "A3DFormatError",
    "DTYPES",
    "FORMAT_VERSION",
    "READ_FORMATS",
    "MAGIC",
    "Quant",
    "decode_header",
    "decode_step",
    "dequantise",
    "encode_step",
    "quantise",
]
