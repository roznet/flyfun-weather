/** Observed radar heights from the single-site volume scans (#1093) — group
 * `conditions`, default OFF.
 *
 * The server samples every nearby radar's tilts along the route and ships a
 * distance × altitude grid (`observed_conditions.radar_profile`); this layer
 * only draws it. Three states, never two:
 *
 *  - an echo cell is filled in the VIP colours of `echoColor`, the same ramp
 *    as the surface strip and the map;
 *  - a clear cell (a beam looked and found nothing) is left empty;
 *  - a not-seen cell (no beam there: below the lowest tilt, above the top
 *    one, out of range, the UK) gets a light grey wash with a sparse hatch.
 *    It is never drawn as clear air.
 *
 * The 18 dBZ echo top is a dashed line and the 45 dBZ core top a solid one.
 * A caret marks a top with nothing seen above it (it may reach higher). An
 * echo top is never a cloud top (meteorology-decisions §100).
 *
 * Columns whose oldest sweep is older than `STALE_AFTER_MIN` (French upper
 * tilts run on a 15-min cycle) are drawn fainter.
 */

import type { CrossSectionLayer, CoordTransform, VizObservedReplay, VizRadarProfile } from '../../types';
import { RADAR_NOT_SEEN } from '../../data-extract';
import { echoColor } from './observed-surface';
import { ageBadgeText, drawBadge } from './observed-tops';
import { getActiveTheme } from '../theme';
import { formatHhmmZ } from '../../../helpers/live-layer';

/** Weakest echo drawn. Below this a detection is mostly clutter or drizzle. */
export const RADAR_DRAW_MIN_DBZ = 10;
/** Tooltip match tolerance (nm): the server's columns are 1 NM apart. */
export const RADAR_PROFILE_MATCH_NM = 1.0;
const STALE_AFTER_MIN = 15;
const ECHO_ALPHA = 0.7;
const STALE_ALPHA = 0.35;
const NOT_SEEN_ALPHA = 0.1;
const CARET_PX = 4;

export const observedRadarLayer: CrossSectionLayer = {
  id: 'observed-radar',
  name: 'Observed radar heights',
  group: 'conditions',
  defaultEnabled: false,
  metricId: 'observed_radar',

  render(ctx: CanvasRenderingContext2D, transform: CoordTransform, data) {
    if (data.timeAxisMode) return;
    const observed = data.observed;
    if (!observed) return;
    const profile = observed.radarProfile;
    const replay = observed.replay ?? null;
    if (!profile) {
      // A replayed tick without heights (recorded before #1135, over the
      // size limit, no radar near the route) says so: never clear air.
      if (replay) drawBadge(ctx, transform, radarReplayNote(replay), 0);
      return;
    }

    drawCells(ctx, transform, profile);
    drawTopLine(ctx, transform, profile, profile.echoTopFt, profile.echoTopCapped, '#374151', [5, 3]);
    drawTopLine(ctx, transform, profile, profile.coreTopFt, profile.coreTopCapped, '#9d174d', []);

    // Below the cloud-top and surface badges when those layers have frames
    // (they draw nothing in a replay).
    const row = replay ? 0 : (observed.cloudTops ? 1 : 0) + (observed.reflectivity || observed.lightning ? 1 : 0);
    drawBadge(ctx, transform, radarBadgeText(profile, replay), row);
  },
};

/** The age badge. In a replay the age is the one stored with the tick (it was
 *  measured then, never re-aged against the clock) and the tick is named, so
 *  a past radar picture never reads as current (#1135). */
export function radarBadgeText(profile: VizRadarProfile, replay: VizObservedReplay | null): string {
  const text = ageBadgeText(profile.validTime, profile.ageMinutes, 'Radar volumes');
  return replay ? `${text} at the ${formatHhmmZ(replay.tickAt)} tick` : text;
}

/** What a replayed tick without radar heights shows instead of a profile. */
export function radarReplayNote(replay: VizObservedReplay): string {
  const at = formatHhmmZ(replay.tickAt);
  return replay.radarProfileReason
    ? `Radar heights at ${at}: ${replay.radarProfileReason}`
    : `Radar heights not recorded at ${at}`;
}


function columnEdges(profile: VizRadarProfile, i: number): [number, number] {
  const d = profile.distancesNm;
  const left = i > 0 ? (d[i - 1] + d[i]) / 2 : d[i] - (d.length > 1 ? (d[1] - d[0]) / 2 : 0.5);
  const right = i < d.length - 1 ? (d[i] + d[i + 1]) / 2 : d[i] + (d.length > 1 ? (d[i] - d[i - 1]) / 2 : 0.5);
  return [left, right];
}

function drawCells(ctx: CanvasRenderingContext2D, transform: CoordTransform, profile: VizRadarProfile): void {
  const theme = getActiveTheme();
  const step = profile.altStepFt;
  ctx.save();
  for (let i = 0; i < profile.cells.length; i++) {
    const [d0, d1] = columnEdges(profile, i);
    const x0 = transform.distanceToX(d0);
    const x1 = transform.distanceToX(d1);
    const width = Math.max(1, x1 - x0 + 0.5);
    const age = profile.columnAgeMinutes[i];
    const echoAlpha = age != null && age > STALE_AFTER_MIN ? STALE_ALPHA : ECHO_ALPHA;
    const col = profile.cells[i];
    // Runs of equal codes draw as one rectangle.
    let r = 0;
    while (r < col.length) {
      const code = col[r];
      let end = r + 1;
      while (end < col.length && col[end] === code) end++;
      const yTop = transform.altitudeToY(end * step);
      const yBottom = transform.altitudeToY(r * step);
      if (code === RADAR_NOT_SEEN) {
        ctx.globalAlpha = NOT_SEEN_ALPHA;
        ctx.fillStyle = theme.observed.noCoverageColor;
        ctx.fillRect(x0, yTop, width, yBottom - yTop);
      } else if (code >= RADAR_DRAW_MIN_DBZ) {
        ctx.globalAlpha = echoAlpha;
        ctx.fillStyle = echoColor(code);
        ctx.fillRect(x0, yTop, width, yBottom - yTop);
      }
      r = end;
    }
  }
  ctx.restore();
  drawNotSeenHatch(ctx, transform, profile);
}

/** Sparse diagonal hatch over the not-seen cells, clipped to them, so a
 *  grey wash cannot be mistaken for a light echo or for clear air. */
function drawNotSeenHatch(ctx: CanvasRenderingContext2D, transform: CoordTransform, profile: VizRadarProfile): void {
  const theme = getActiveTheme();
  const step = profile.altStepFt;
  ctx.save();
  ctx.beginPath();
  let any = false;
  for (let i = 0; i < profile.cells.length; i++) {
    const [d0, d1] = columnEdges(profile, i);
    const x0 = transform.distanceToX(d0);
    const x1 = transform.distanceToX(d1);
    const col = profile.cells[i];
    let r = 0;
    while (r < col.length) {
      if (col[r] !== RADAR_NOT_SEEN) { r++; continue; }
      let end = r + 1;
      while (end < col.length && col[end] === RADAR_NOT_SEEN) end++;
      const yTop = transform.altitudeToY(end * step);
      const yBottom = transform.altitudeToY(r * step);
      ctx.rect(x0, yTop, x1 - x0 + 0.5, yBottom - yTop);
      any = true;
      r = end;
    }
  }
  if (!any) { ctx.restore(); return; }
  ctx.clip();
  const { plotArea } = transform;
  ctx.strokeStyle = theme.observed.noCoverageColor;
  ctx.globalAlpha = 0.35;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = plotArea.left - plotArea.height; x < plotArea.left + plotArea.width; x += 14) {
    ctx.moveTo(x, plotArea.top + plotArea.height);
    ctx.lineTo(x + plotArea.height, plotArea.top);
  }
  ctx.stroke();
  ctx.restore();
}

function drawTopLine(
  ctx: CanvasRenderingContext2D,
  transform: CoordTransform,
  profile: VizRadarProfile,
  tops: Array<number | null>,
  capped: boolean[],
  color: string,
  dash: number[],
): void {
  ctx.save();
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 1.6;
  ctx.setLineDash(dash);
  ctx.beginPath();
  let drawing = false;
  for (let i = 0; i < tops.length; i++) {
    const top = tops[i];
    if (top == null) { drawing = false; continue; }
    const [d0, d1] = columnEdges(profile, i);
    const y = transform.altitudeToY(top);
    const x0 = transform.distanceToX(d0);
    const x1 = transform.distanceToX(d1);
    if (drawing) ctx.lineTo(x0, y); else ctx.moveTo(x0, y);
    ctx.lineTo(x1, y);
    drawing = true;
  }
  ctx.stroke();
  ctx.setLineDash([]);
  // Carets on capped tops: nothing seen above, the echo may go higher. One
  // per run of capped columns, at its highest top, so a staircase of beam
  // tops does not become a row of carets.
  for (let i = 0; i < tops.length; i++) {
    if (tops[i] == null || !capped[i]) continue;
    let end = i;
    let peak = i;
    while (end + 1 < tops.length && tops[end + 1] != null && capped[end + 1]) {
      end++;
      if ((tops[end] as number) > (tops[peak] as number)) peak = end;
    }
    const x = transform.distanceToX(profile.distancesNm[peak]);
    const y = transform.altitudeToY(tops[peak] as number) - 2;
    i = end;
    ctx.beginPath();
    ctx.moveTo(x - CARET_PX, y);
    ctx.lineTo(x, y - CARET_PX);
    ctx.lineTo(x + CARET_PX, y);
    ctx.stroke();
  }
  ctx.restore();
}

/** Index of the profile column nearest `distanceNm`, or -1 beyond the match
 *  tolerance. Shared by the tooltip. */
export function radarColumnAt(profile: VizRadarProfile, distanceNm: number): number {
  const d = profile.distancesNm;
  let best = -1;
  let bestGap = Infinity;
  for (let i = 0; i < d.length; i++) {
    const gap = Math.abs(d[i] - distanceNm);
    if (gap < bestGap) { bestGap = gap; best = i; }
  }
  return bestGap <= RADAR_PROFILE_MATCH_NM ? best : -1;
}
