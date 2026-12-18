/** Triangles and semicircles along a front line, as polygons in a flat space
 *  whose second axis points down or south (screen pixels, the 3D scene's x / z).
 *  Shared by the 2D map and the 3D ground line. Pure. */

export interface FrontSymbol {
  shape: 'triangle' | 'semicircle';
  polygon: [number, number][];
}

/** Symbols every `spacing` along `line`, each `2 × size` wide, on `side` (+1
 *  left of the line's direction, −1 right; 0 draws none). Cold: triangles,
 *  warm: semicircles, occluded: the two in turn. */
export function frontSymbols(
  line: readonly (readonly [number, number])[], kind: string, side: number, size: number, spacing: number,
): FrontSymbol[] {
  if (!side || line.length < 2) return [];
  const s = [0];
  for (let i = 1; i < line.length; i++) {
    s.push(s[i - 1] + Math.hypot(line[i][0] - line[i - 1][0], line[i][1] - line[i - 1][1]));
  }
  const total = s[s.length - 1];
  if (total < 2 * size) return [];
  const at = (d: number): [number, number] => {
    const c = Math.min(Math.max(d, 0), total);
    let i = 1;
    while (i < s.length - 1 && s[i] < c) i++;
    const t = (c - s[i - 1]) / (s[i] - s[i - 1] || 1);
    return [line[i - 1][0] + (line[i][0] - line[i - 1][0]) * t, line[i - 1][1] + (line[i][1] - line[i - 1][1]) * t];
  };
  // Evenly spread, at least one, centred on the line.
  const n = Math.max(1, Math.floor(total / spacing));
  const out: FrontSymbol[] = [];
  for (let k = 0; k < n; k++) {
    const c = (total * (k + 0.5)) / n;
    const a = at(c - size);
    const b = at(c + size);
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (!len) continue;
    const tx = (b[0] - a[0]) / len;
    const ty = (b[1] - a[1]) / len;
    // Second axis down: left of (tx, ty) is (ty, −tx).
    const nx = ty * side;
    const ny = -tx * side;
    const mid: [number, number] = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    const triangle = kind === 'cold' || (kind === 'occluded' && k % 2 === 0);
    if (triangle) {
      out.push({ shape: 'triangle', polygon: [a, b, [mid[0] + nx * size * 1.5, mid[1] + ny * size * 1.5]] });
    } else {
      const polygon: [number, number][] = [];
      for (let q = 0; q <= 12; q++) {
        const th = (Math.PI * q) / 12;
        polygon.push([
          mid[0] + (Math.cos(th) * tx + Math.sin(th) * nx) * size,
          mid[1] + (Math.cos(th) * ty + Math.sin(th) * ny) * size,
        ]);
      }
      out.push({ shape: 'semicircle', polygon });
    }
  }
  return out;
}

/** Runs of a [lon, lat] line inside a box, so nothing is drawn off the map's
 *  ground. Cut at the vertices (~10–20 km apart). */
export function clipLine(
  line: readonly [number, number][], [[s, w], [n, e]]: readonly [readonly [number, number], readonly [number, number]],
): [number, number][][] {
  const out: [number, number][][] = [];
  let run: [number, number][] = [];
  for (const p of line) {
    if (p[0] >= w && p[0] <= e && p[1] >= s && p[1] <= n) run.push(p);
    else { if (run.length > 1) out.push(run); run = []; }
  }
  if (run.length > 1) out.push(run);
  return out;
}
