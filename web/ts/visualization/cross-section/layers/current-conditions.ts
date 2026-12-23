/** Current conditions overlay (D-0): METAR airport columns + route SIGMET zones.
 *
 * Both data sources are model-independent and already keyed in route-distance
 * terms on the snapshot, so this layer just projects them onto the existing
 * CoordTransform — no per-point transform, no re-fetch.
 *
 *  - METAR airports: a column ±2 nm around the airport's along-route position,
 *    5000 ft tall from the terrain surface, OUTLINED in the flight-category
 *    color (VFR/MVFR/IFR/LIFR) and labelled, with no fill: a fill tints the
 *    radar colours under it (#1139). Inside it, one grey band per reported
 *    cloud layer from its base (above the aerodrome, so + the column base),
 *    fading upwards because a METAR gives no top; density by amount with the
 *    cloud bands' own coverage alpha. A vertical visibility (VV) is not a
 *    base: it fills from the surface up to the VV at OVC density. Nothing is
 *    drawn above the column top (layers based higher are left out; the
 *    ceiling stays in the readout). Where columns overlap, the airport closest
 *    to the route draws on top.
 *  - SIGMETs: a red diagonally-hatched zone spanning the enroute extent on X
 *    and the vertical band on Y, labeled with the hazard, deeper red for
 *    SEV/EMBD.
 *
 * SYNC: iOS ports this in `Views/CrossSection/Layers/CurrentConditionsLayer.swift`
 * (data shapes in `Models/Domain/VizData.swift`). Both paint MVFR blue; the
 * exact shades are each platform's own — mirror geometry, not hexes.
 */

import type { CrossSectionLayer, CoordTransform, VizMetarColumn, VizSigmetZone } from '../../types';
import { flightCategoryColor } from '../../scales';
import { COVERAGE_ALPHA } from './cloud-bands-factory';

const COLUMN_HALF_WIDTH_NM = 2;
export const COLUMN_HEIGHT_FT = 5000;
const SIGMET_MIN_SPAN_NM = 5;
/** How far a reported layer's band fades upwards from its base (ft). A METAR
 *  has no top: the fade says "cloud starts here", not "it ends there". */
export const METAR_CLOUD_FADE_FT = 1500;
/** The grey of the METAR cloud bands (same on every theme: it sits inside a
 *  coloured outline, not on the model cloud palette). */
const METAR_CLOUD_RGB = '110, 118, 130';

/** One band to paint inside a METAR column, in ft MSL, clipped to the column.
 *  `fade`: alpha runs from `alpha` at `loFt` to 0 at `loFt + METAR_CLOUD_FADE_FT`
 *  (an obscuration (VV) is solid instead). */
export interface MetarCloudBand { loFt: number; hiFt: number; alpha: number; fade: boolean }

/** The bands a column draws, bottom-up in report order (#1139). */
export function metarCloudBands(column: Pick<VizMetarColumn, 'baseFt' | 'cloudLayers'>): MetarCloudBand[] {
  const top = column.baseFt + COLUMN_HEIGHT_FT;
  const bands: MetarCloudBand[] = [];
  for (const c of column.cloudLayers ?? []) {
    if (c.baseFt == null || c.baseFt < 0) continue;
    if (c.amount === 'VV') {
      bands.push({
        loFt: column.baseFt, hiFt: Math.min(top, column.baseFt + c.baseFt),
        alpha: COVERAGE_ALPHA.OVC, fade: false,
      });
      continue;
    }
    const alpha = COVERAGE_ALPHA[c.amount];
    if (alpha == null) continue;
    const lo = column.baseFt + c.baseFt;
    if (lo >= top) continue;  // based above the column: not drawn
    bands.push({ loFt: lo, hiFt: Math.min(top, lo + METAR_CLOUD_FADE_FT), alpha, fade: true });
  }
  return bands.filter((b) => b.hiFt > b.loFt);
}

/** ±2 nm column span (nm) around an airport's along-route position. */
export function columnSpanNm(enrouteNm: number): [number, number] {
  return [enrouteNm - COLUMN_HALF_WIDTH_NM, enrouteNm + COLUMN_HALF_WIDTH_NM];
}

/** SIGMET enroute span (nm), widened to a 5 nm minimum centered on the midpoint. */
export function sigmetSpanNm(fromNm: number, toNm: number): [number, number] {
  const lo = Math.min(fromNm, toNm);
  const hi = Math.max(fromNm, toNm);
  if (hi - lo >= SIGMET_MIN_SPAN_NM) return [lo, hi];
  const mid = (lo + hi) / 2;
  return [mid - SIGMET_MIN_SPAN_NM / 2, mid + SIGMET_MIN_SPAN_NM / 2];
}

/** Airports ordered for drawing: farthest-from-route first so the airport
 *  closest to the route draws last (on top) where columns overlap. */
export function sortColumnsForDraw(airports: VizMetarColumn[]): VizMetarColumn[] {
  return [...airports].sort((a, b) => b.distanceFromRouteNm - a.distanceFromRouteNm);
}

/** SEV/EMBD qualifiers get the deeper-red severe styling. */
export function isSevereSigmet(qualifier: string | null): boolean {
  if (!qualifier) return false;
  const q = qualifier.toUpperCase();
  return q.includes('SEV') || q.includes('EMBD');
}

export const currentConditionsLayer: CrossSectionLayer = {
  id: 'current-conditions',
  name: 'Current conditions',
  group: 'conditions',
  defaultEnabled: false,
  metricId: 'current_conditions',

  render(ctx: CanvasRenderingContext2D, transform: CoordTransform, data) {
    // The airport-profile drawer renders this same cross-section in
    // time-axis mode (one airport, time on X), where a distance-based
    // overlay is meaningless.
    if (data.timeAxisMode) return;
    const cc = data.currentConditions;
    if (!cc) return;

    // SIGMET zones first (broad hazard context), then METAR columns on top so
    // the airport flight category — the go/no-go readout — stays legible.
    for (const s of cc.sigmets) drawSigmetZone(ctx, transform, s);
    drawMetarColumns(ctx, transform, cc.airports);
  },
};

function drawMetarColumns(
  ctx: CanvasRenderingContext2D,
  transform: CoordTransform,
  airports: VizMetarColumn[],
): void {
  if (airports.length === 0) return;
  const { plotArea } = transform;

  // Cloud bands + outlines: farthest-from-route first → closest on top.
  for (const a of sortColumnsForDraw(airports)) {
    const [d0, d1] = columnSpanNm(a.enrouteDistanceNm);
    const x0 = transform.distanceToX(d0);
    const x1 = transform.distanceToX(d1);
    const yBase = transform.altitudeToY(a.baseFt);
    const yTop = transform.altitudeToY(a.baseFt + COLUMN_HEIGHT_FT);
    const color = flightCategoryColor(a.flightCategory);

    ctx.save();
    for (const b of metarCloudBands(a)) {
      const yLo = transform.altitudeToY(b.loFt);
      const yHi = transform.altitudeToY(b.hiFt);
      if (b.fade) {
        // The gradient spans the full fade even when the column top clips
        // it, so a clipped band keeps the same density at each height.
        const g = ctx.createLinearGradient(0, yLo, 0, transform.altitudeToY(b.loFt + METAR_CLOUD_FADE_FT));
        g.addColorStop(0, `rgba(${METAR_CLOUD_RGB}, ${b.alpha})`);
        g.addColorStop(1, `rgba(${METAR_CLOUD_RGB}, 0)`);
        ctx.fillStyle = g;
      } else {
        ctx.fillStyle = `rgba(${METAR_CLOUD_RGB}, ${b.alpha})`;
      }
      ctx.fillRect(x0, yHi, x1 - x0, yLo - yHi);
    }
    // A little heavier than the old filled column's edge: the outline alone
    // now carries the category.
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.strokeRect(x0, yTop, x1 - x0, yBase - yTop);
    ctx.restore();
  }

  // Labels: closest-to-route first (label priority), with X-collision
  // avoidance so clustered corridor airports (<4 nm apart) don't overprint.
  ctx.save();
  ctx.font = '600 11px system-ui, sans-serif';
  ctx.textBaseline = 'top';
  ctx.textAlign = 'center';
  const placed: Array<[number, number]> = [];
  const byProximity = [...airports].sort((a, b) => a.distanceFromRouteNm - b.distanceFromRouteNm);
  for (const a of byProximity) {
    const cx = transform.distanceToX(a.enrouteDistanceNm);
    const label = `${a.icao} ${a.flightCategory}`;
    const w = ctx.measureText(label).width;
    const lx0 = cx - w / 2;
    const lx1 = cx + w / 2;
    if (placed.some(([p0, p1]) => lx0 < p1 + 2 && lx1 > p0 - 2)) continue;
    placed.push([lx0, lx1]);

    const yTop = transform.altitudeToY(a.baseFt + COLUMN_HEIGHT_FT);
    const ty = Math.max(plotArea.top + 2, yTop + 3);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)';
    ctx.strokeText(label, cx, ty);
    ctx.fillStyle = '#111827';
    ctx.fillText(label, cx, ty);
  }
  ctx.restore();
}

function drawSigmetZone(
  ctx: CanvasRenderingContext2D,
  transform: CoordTransform,
  s: VizSigmetZone,
): void {
  const { plotArea } = transform;
  const top = plotArea.top;
  const bottom = plotArea.top + plotArea.height;

  const [from, to] = sigmetSpanNm(s.enrouteFromNm, s.enrouteToNm);
  // Clamp to the plot area so a span past the route ends doesn't place its
  // label in the axis margin (the renderer already clips the fills).
  const x0 = Math.max(plotArea.left, transform.distanceToX(from));
  const x1 = Math.min(plotArea.left + plotArea.width, transform.distanceToX(to));
  if (x1 <= x0) return;

  // Vertical band: a null bound spans the full plot height (unknown extent).
  let yTop = s.topFt != null ? transform.altitudeToY(s.topFt) : top;
  let yBase = s.baseFt != null ? transform.altitudeToY(s.baseFt) : bottom;
  yTop = Math.max(top, Math.min(yTop, bottom));
  yBase = Math.max(top, Math.min(yBase, bottom));
  if (yBase < yTop) [yTop, yBase] = [yBase, yTop];

  const severe = isSevereSigmet(s.qualifier);
  const rgb = severe ? '160, 0, 0' : '200, 45, 45';

  ctx.save();
  ctx.fillStyle = `rgba(${rgb}, ${severe ? 0.26 : 0.16})`;
  ctx.fillRect(x0, yTop, x1 - x0, yBase - yTop);
  drawRectDiagonalHatch(
    ctx, x0, yTop, x1, yBase,
    `rgba(${rgb}, ${severe ? 0.7 : 0.5})`, severe ? 2 : 1.5,
  );
  ctx.strokeStyle = `rgba(${rgb}, 0.9)`;
  ctx.lineWidth = severe ? 2 : 1.5;
  ctx.strokeRect(x0, yTop, x1 - x0, yBase - yTop);
  ctx.restore();

  // Hazard label inside the zone (top-left).
  const label = s.qualifier ? `${s.qualifier} ${s.hazard}` : s.hazard;
  ctx.save();
  ctx.font = '700 11px system-ui, sans-serif';
  ctx.textBaseline = 'top';
  ctx.textAlign = 'left';
  const tx = x0 + 4;
  const ty = yTop + 4;
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)';
  ctx.strokeText(label, tx, ty);
  ctx.fillStyle = `rgb(${rgb})`;
  ctx.fillText(label, tx, ty);
  ctx.restore();
}

/** 45° diagonal hatching clipped to a rectangle, snapped to a global grid so
 *  adjacent zones align (mirrors the surface-obscuration hatch). */
function drawRectDiagonalHatch(
  ctx: CanvasRenderingContext2D,
  x0: number, y0: number, x1: number, y1: number,
  color: string, lineWidth: number,
): void {
  if (x1 <= x0 || y1 <= y0) return;
  const spacing = 8;
  ctx.save();
  ctx.beginPath();
  ctx.rect(x0, y0, x1 - x0, y1 - y0);
  ctx.clip();
  ctx.strokeStyle = color;
  ctx.lineWidth = lineWidth;
  ctx.setLineDash([]);

  // Lines y = x + c on a fixed c-grid.
  const cMin = y0 - x1;
  const cMax = y1 - x0;
  const startC = Math.ceil(cMin / spacing) * spacing;
  for (let c = startC; c <= cMax; c += spacing) {
    const ax = Math.max(x0, y0 - c);
    const bx = Math.min(x1, y1 - c);
    if (bx <= ax) continue;
    ctx.beginPath();
    ctx.moveTo(ax, ax + c);
    ctx.lineTo(bx, bx + c);
    ctx.stroke();
  }
  ctx.restore();
}
