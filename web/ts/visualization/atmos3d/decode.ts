/** Reader for the `.a3d` step file (#1071 writes it, `atmos3d/encode.py`).
 *
 *   "A3D1" | u32 header_len | header JSON (utf-8, space-padded to 4 bytes)
 *          | arrays, little-endian, each starting on a 4-byte boundary
 *
 * Physical value = q * scale + add; q == nodata → NaN. Every array spec is
 * checked against the buffer (dtype, length = shape × itemsize, aligned, inside
 * the file) before any value is read, mirroring `decode_header` on the server.
 * No three.js here: the page can import this without the 3D chunk. */

export const A3D_MAGIC = 'A3D1';
export const A3D_FORMAT = 1;

type DType = 'uint8' | 'int8' | 'uint16' | 'int16';
const DTYPES: Record<DType, { size: number; nodata: number }> = {
  uint8: { size: 1, nodata: 255 },
  int8: { size: 1, nodata: -128 },
  uint16: { size: 2, nodata: 65535 },
  int16: { size: 2, nodata: -32768 },
};

export interface A3DArraySpec {
  name: string;
  dtype: DType;
  shape: number[];
  offset: number;
  length: number;
  scale: number;
  add: number;
  nodata: number;
}

export interface Lattice {
  lat0: number;
  lon0: number;
  dlat: number;
  dlon: number;
  n_lat: number;
  n_lon: number;
}

export interface Centre {
  kind: 'L' | 'H';
  lat: number;
  lon: number;
  msl_hpa: number;
  closed_by: string | null;
  /** On the frame's edge: the real centre lies outside the data. */
  outside: boolean;
}

export interface Tower {
  lat: number;
  lon: number;
  base_m: number | null;
  top_m: number;
  n_cells: number;
  area_km2: number;
  cp_max_mm_h: number;
  /** The briefing's native tier (moderate / high / extreme); absent before #1072's follow-up. */
  risk?: string;
  /** Group max of most-unstable CAPE (J/kg) and ECMWF lightning density (km⁻² day⁻¹). */
  mucape_max_jkg?: number | null;
  lightning_max?: number | null;
  /** ECMWF forecasts lightning in the column's area. */
  lightning?: boolean | null;
  /** weak / moderate / strong (server's, from CAPE + lightning); absent on older steps. */
  strength?: string | null;
}

export interface FrontLine {
  kind: string;
  length_km: number;
  /** [lon, lat, height m MSL | null] */
  points: [number, number, number | null][];
  /** [segment, upper line index, upper vertex a, upper vertex b] */
  links: [number, number, number, number][];
  /** [segment, side]: side +1 = symbols on the left of the line's direction. */
  symbols: [number, number][];
}

export interface FrontsBlock {
  levels: Record<string, FrontLine[]>;
  status: string;
  gate: string;
  experimental: boolean;
}

export interface A3DHeader {
  format: number;
  model: string;
  init: string;
  valid: string;
  step: number;
  frame: { europe: Lattice; wide: Lattice };
  levels: number[];
  /** Extra cloud levels (#1162: 950/900/800 hPa), drawn with `levels` as
   *  cloud only. Absent on steps built before them. */
  cloud_levels?: number[];
  wind_levels: number[];
  front_levels: number[];
  centres: Centre[];
  towers: Tower[];
  fronts: FrontsBlock;
  rules: Record<string, unknown>;
  provenance: Record<string, unknown>;
  arrays: A3DArraySpec[];
}

export interface A3DStep {
  header: A3DHeader;
  arrays: Map<string, Float32Array>;
}

export class A3DFormatError extends Error {}

/** Parse one step file. Throws {@link A3DFormatError} on anything malformed. */
export function decodeA3D(buf: ArrayBuffer): A3DStep {
  if (buf.byteLength < 8) throw new A3DFormatError('file too short');
  const bytes = new Uint8Array(buf);
  const magic = String.fromCharCode(bytes[0], bytes[1], bytes[2], bytes[3]);
  if (magic !== A3D_MAGIC) throw new A3DFormatError('bad magic');
  const view = new DataView(buf);
  const hlen = view.getUint32(4, true);
  const start = 8 + hlen;
  if (hlen === 0 || start > buf.byteLength) throw new A3DFormatError('header length past end of file');
  if (start % 4) throw new A3DFormatError('array block not aligned');
  let header: A3DHeader;
  try {
    header = JSON.parse(new TextDecoder().decode(bytes.subarray(8, start)));
  } catch (e) {
    throw new A3DFormatError(`header is not JSON (${e instanceof Error ? e.message : e})`);
  }
  if (!header || typeof header !== 'object' || header.format !== A3D_FORMAT) {
    throw new A3DFormatError('unknown format version');
  }
  if (!Array.isArray(header.arrays)) throw new A3DFormatError('no array list');
  const body = buf.byteLength - start;
  const arrays = new Map<string, Float32Array>();
  for (const spec of header.arrays) {
    const dt = DTYPES[spec.dtype];
    if (!dt) throw new A3DFormatError(`${spec.name}: unknown dtype ${spec.dtype}`);
    if (!Array.isArray(spec.shape) || spec.shape.some((d) => !Number.isInteger(d) || d < 0)) {
      throw new A3DFormatError(`${spec.name}: bad shape`);
    }
    const n = spec.shape.reduce((a, b) => a * b, 1);
    if (spec.length !== n * dt.size) {
      throw new A3DFormatError(`${spec.name}: length does not match shape`);
    }
    if (spec.offset < 0 || spec.offset % 4 || spec.offset + spec.length > body) {
      throw new A3DFormatError(`${spec.name}: outside the file`);
    }
    if (spec.nodata !== dt.nodata) throw new A3DFormatError(`${spec.name}: unexpected nodata`);
    arrays.set(spec.name, readArray(view, start + spec.offset, n, spec));
  }
  return { header, arrays };
}

function readArray(view: DataView, at: number, n: number, spec: A3DArraySpec): Float32Array {
  const out = new Float32Array(n);
  const { scale, add, nodata } = spec;
  const get: (i: number) => number =
    spec.dtype === 'uint8' ? (i) => view.getUint8(at + i)
      : spec.dtype === 'int8' ? (i) => view.getInt8(at + i)
        : spec.dtype === 'uint16' ? (i) => view.getUint16(at + 2 * i, true)
          : (i) => view.getInt16(at + 2 * i, true);
  for (let i = 0; i < n; i++) {
    const q = get(i);
    out[i] = q === nodata ? NaN : q * scale + add;
  }
  return out;
}
