/** Painting helpers for the compare view's agreement tiers (#1043).
 *
 * The server decides everything about agreement (tier, majority severity,
 * worst, outline flag): see `types/compare.ts`. This module only turns those
 * answers into canvas geometry and styles:
 *
 * - colour = what the models say, from the same scales as the single-model view;
 * - texture = how many agree: solid (`all`), diagonal stripes (`most`),
 *   sparse dots or a thin hatch (`some`);
 * - turbulence (a hue ramp) uses opacity tiers instead of texture.
 */

import type { AgreementBandPoint, AgreementInterval, AgreementTier } from '../../types/compare';
import type { BandPointData } from './layers/base';
import { catRiskColor, convectiveRiskColor, icingRiskColor, nwpCloudFill } from '../scales';
import { getActiveTheme, type CrossSectionTheme } from './theme';

export type TextureKind = 'dots' | 'hatch' | 'opacity';

/** How a layer shows its `some` tier, and whether it uses textures at all. */
export function textureKindFor(layerId: string): TextureKind {
  switch (layerId) {
    case 'square-cloud-bands':
    case 'square-nwp-cloud-bands':
      return 'dots';
    case 'cat-bands':
    case 'inversion-bands':
      return 'opacity';
    default:
      return 'hatch'; // icing, convection
  }
}

/** Fill colour for an interval's majority severity, per layer. */
export function severityColor(
  layerId: string,
  severity: string | number,
  theme: CrossSectionTheme = getActiveTheme(),
): string {
  switch (layerId) {
    case 'square-cloud-bands':
    case 'square-nwp-cloud-bands':
      return nwpCloudFill(typeof severity === 'number' ? severity : 35, theme);
    case 'icing-bands':
    case 'icing-ogimet-nwp-bands':
      return icingRiskColor(String(severity), theme);
    case 'sfip-bands':
      return theme.sfipIcing[String(severity)] ?? 'transparent';
    case 'cat-bands':
      return catRiskColor(String(severity), theme);
    case 'inversion-bands': {
      const [r, g, b] = theme.inversion.baseRgb;
      return `rgba(${r}, ${g}, ${b}, 0.6)`;
    }
    case 'thermo-convective-bg':
    case 'nwp-convective-bg':
      return theme.convective.hatchColor[String(severity)]
        ?? convectiveRiskColor(String(severity), theme);
    default:
      return 'rgba(100, 149, 237, 0.6)';
  }
}

/** Parse `rgb()` / `rgba()` into [r, g, b, a]. */
export function parseRgba(color: string): [number, number, number, number] | null {
  const m = color.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)/);
  if (!m) return null;
  return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
}

export function withAlpha(color: string, alpha: number): string {
  const c = parseRgba(color);
  if (!c) return color;
  return `rgba(${c[0]}, ${c[1]}, ${c[2]}, ${Math.max(0, Math.min(1, alpha)).toFixed(2)})`;
}

/** Ink for textures: stripes and dots cover only part of the area, so they
 *  need a stronger colour than a solid fill to read at the same weight. */
export function textureInk(color: string): string {
  const c = parseRgba(color);
  if (!c) return color;
  return withAlpha(color, Math.min(1, c[3] * 1.5 + 0.2));
}

/** Opacity tiers for turbulence (hue ramp): all ~0.85, most ~0.48, one faint. */
export const TURBULENCE_TIER_ALPHA: Record<AgreementTier, number> = {
  all: 0.85,
  most: 0.48,
  some: 0.18,
};

export interface TierStyle {
  /** What fills the shape: a colour, or a pattern spec to build. */
  fill: { kind: 'solid'; color: string } | { kind: 'pattern'; pattern: 'stripes' | 'dots' | 'hatch'; ink: string };
  /** Edge stroke, or null for none. */
  edge: { color: string; width: number; dash?: number[] } | null;
}

/** The fill + edge for one interval. Pure: unit-tested. */
export function tierStyle(layerId: string, interval: AgreementInterval, theme?: CrossSectionTheme): TierStyle {
  const base = severityColor(layerId, interval.severity, theme);
  const kind = textureKindFor(layerId);
  const solidEdge = withAlpha(base, 0.95);

  if (kind === 'opacity') {
    const alpha = TURBULENCE_TIER_ALPHA[interval.tier];
    const color = withAlpha(base, alpha);
    if (interval.tier === 'all') return { fill: { kind: 'solid', color }, edge: { color: solidEdge, width: 1.2 } };
    if (interval.tier === 'most') return { fill: { kind: 'solid', color }, edge: null };
    return { fill: { kind: 'solid', color }, edge: { color: withAlpha(base, 0.8), width: 1, dash: [4, 3] } };
  }

  if (interval.tier === 'all') {
    return { fill: { kind: 'solid', color: base }, edge: { color: solidEdge, width: 1.2 } };
  }
  if (interval.tier === 'most') {
    return { fill: { kind: 'pattern', pattern: 'stripes', ink: textureInk(base) }, edge: null };
  }
  return {
    fill: { kind: 'pattern', pattern: kind === 'dots' ? 'dots' : 'hatch', ink: textureInk(base) },
    edge: { color: withAlpha(base, 0.8), width: 0.8, dash: [1.5, 2.5] },
  };
}

/** Dashed dark outline for "the worst model is worse than what is drawn". */
export const WORST_OUTLINE = { color: 'rgba(40, 20, 60, 0.95)', width: 1.4, dash: [5, 3] };

const patternCache = new Map<string, CanvasPattern | null>();

/** Texture geometry, px. Coverage (share of the area inked) sets how much of
 *  the severity colour shows through: dots ~17%, hatch ~28%, stripes ~78%. */
const TEXTURE_GEOMETRY = {
  dots: { tile: 5, radius: 1.15 },
  hatch: { tile: 6, lineWidth: 1.2 },
  stripes: { tile: 6, lineWidth: 3.3 },
} as const;

/** Build (or reuse) a canvas pattern for a texture in a given ink. */
export function makePattern(
  ctx: CanvasRenderingContext2D,
  pattern: 'stripes' | 'dots' | 'hatch',
  ink: string,
): CanvasPattern | null {
  const key = `${pattern}|${ink}`;
  const hit = patternCache.get(key);
  if (hit !== undefined) return hit;
  const size = TEXTURE_GEOMETRY[pattern].tile;
  const tile = document.createElement('canvas');
  tile.width = size;
  tile.height = size;
  const t = tile.getContext('2d');
  if (!t) { patternCache.set(key, null); return null; }
  t.fillStyle = ink;
  t.strokeStyle = ink;
  if (pattern === 'dots') {
    t.beginPath();
    t.arc(size / 2, size / 2, TEXTURE_GEOMETRY.dots.radius, 0, Math.PI * 2);
    t.fill();
  } else {
    // Diagonal lines (bottom-left to top-right), drawn across the tile edges
    // so the pattern tiles seamlessly.
    t.lineWidth = TEXTURE_GEOMETRY[pattern].lineWidth;
    t.beginPath();
    for (const off of [-size, 0, size]) {
      t.moveTo(off, size);
      t.lineTo(off + size, 0);
    }
    t.stroke();
  }
  const p = ctx.createPattern(tile, 'repeat');
  patternCache.set(key, p);
  return p;
}

// ---------------------------------------------------------------------------
// Geometry: one flat cell per interval per point, out to the midpoints
// ---------------------------------------------------------------------------

export interface IntervalBand {
  interval: AgreementInterval;
  pointIndex: number;
  band: BandPointData[];
}

/** One rectangle per interval: each point owns the column between the
 *  midpoints to its neighbours (the first and last stop at their own
 *  point), so each column shows that point's own tier and colour.
 *
 *  Deliberately not smoothed between points: the server's intervals split
 *  differently at every point (a model joins or leaves), and interpolating
 *  between differently split stacks drew sawtooth tapers that read as
 *  structure in the weather. Flat cells only claim what the data says. */
export function buildIntervalBands(points: AgreementBandPoint[]): IntervalBand[] {
  const out: IntervalBand[] = [];
  for (let i = 0; i < points.length; i++) {
    const p = points[i];
    const left = i > 0 ? (points[i - 1].distance_nm + p.distance_nm) / 2 : p.distance_nm;
    const right = i < points.length - 1 ? (p.distance_nm + points[i + 1].distance_nm) / 2 : p.distance_nm;
    if (right <= left) continue;
    for (const iv of p.intervals) {
      out.push({
        interval: iv,
        pointIndex: i,
        band: [
          { distance: left, base: iv.base_ft, top: iv.top_ft },
          { distance: right, base: iv.base_ft, top: iv.top_ft },
        ],
      });
    }
  }
  return out;
}

/** Interval at an altitude, for the tooltip. */
export function intervalAt(point: AgreementBandPoint | undefined, altFt: number): AgreementInterval | null {
  if (!point) return null;
  for (const iv of point.intervals) {
    if (altFt >= iv.base_ft && altFt <= iv.top_ft) return iv;
  }
  return null;
}
