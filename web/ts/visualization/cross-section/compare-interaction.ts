/** Compare cross-section interaction: hover crosshair, click-to-select, per-model tooltip. */

import type { CompareSectionRenderer, CompareModelData } from './compare-renderer';
import type { ComparableLayer } from './compare-layers';
import type { AgreementInterval, AgreementValue, CompareAgreement } from '../../types/compare';
import {
  getCanvasX, getCanvasY, findNearestPointIndex, ensureTooltip as ensureTooltipEl,
  positionTooltip, hideTooltip as hideTooltipEl, findNearbyWaypoint,
  fmtFL,
} from '../interaction-utils';
import { intervalAt } from './compare-paint';
import { modelLabel } from '../../utils';

export interface CompareInteractionCallbacks {
  onSelectPoint: (index: number) => void;
  onHover?: (x: number | undefined) => void;
}

export interface CompareInteractionHandle {
  update(datasets: CompareModelData[], layer: ComparableLayer | null, agreement: CompareAgreement | null): void;
  destroy(): void;
}

export function attachCompareInteraction(
  renderer: CompareSectionRenderer,
  datasets: CompareModelData[],
  layer: ComparableLayer | null,
  agreement: CompareAgreement | null,
  callbacks: CompareInteractionCallbacks,
): CompareInteractionHandle {
  const canvas = renderer.getCanvas();
  canvas.style.pointerEvents = 'auto';
  canvas.style.cursor = 'crosshair';
  // Suppress browser scroll/zoom gestures so pointermove fires during touch drag.
  canvas.style.touchAction = 'none';

  let currentDatasets = datasets;
  let currentLayer = layer;
  let currentAgreement = agreement;
  let tooltip: HTMLElement | null = null;

  /** Render crosshair + tooltip at the event position (shared by move/down). */
  function renderAt(e: PointerEvent): void {
    const transform = renderer.createTransform();
    if (!transform || currentDatasets.length === 0) return;

    const x = getCanvasX(e, canvas);
    const y = getCanvasY(e, canvas);
    const { plotArea } = transform;

    if (x < plotArea.left || x > plotArea.left + plotArea.width) {
      clearOverlay();
      return;
    }

    renderer.renderOverlay(x, y);
    callbacks.onHover?.(x);

    const distanceNm = transform.xToDistance(x);
    const hoverAltFt = transform.yToAltitude(y);
    const refData = currentDatasets[0].data;
    const idx = findNearestPointIndex(refData.points, distanceNm);
    showTooltip(e, idx, distanceNm, hoverAltFt);
  }

  function clearOverlay(): void {
    renderer.renderOverlay();
    hideTooltipEl(tooltip);
    callbacks.onHover?.(undefined);
  }

  function handlePointerDown(e: PointerEvent): void {
    if (e.button !== 0) return; // ignore right/middle on desktop; touch reports 0
    renderAt(e);
  }

  function handlePointerUp(e: PointerEvent): void {
    if (e.button !== 0) return; // left-click / tap only, matching the old click handler
    const transform = renderer.createTransform();
    if (!transform || currentDatasets.length === 0) return;

    const x = getCanvasX(e, canvas);
    const { plotArea } = transform;

    if (x < plotArea.left || x > plotArea.left + plotArea.width) return;

    const distanceNm = transform.xToDistance(x);
    const refData = currentDatasets[0].data;
    const idx = findNearestPointIndex(refData.points, distanceNm);
    callbacks.onSelectPoint(idx);
  }

  function handlePointerLeave(e: PointerEvent): void {
    // On touch, leave the crosshair/tooltip pinned where the user tapped.
    if (e.pointerType === 'mouse') clearOverlay();
  }

  // OS-cancelled touch (notification shade, home-swipe) fires pointercancel
  // instead of pointerleave — clear here too so the pin doesn't get stuck.
  function handlePointerCancel(): void {
    clearOverlay();
  }

  function showTooltip(
    e: PointerEvent, idx: number, distanceNm: number, hoverAltFt: number,
  ): void {
    tooltip = ensureTooltipEl(canvas.parentElement!, tooltip);
    const sections: string[] = [];
    const refData = currentDatasets[0].data;
    const refPoint = refData.points[idx];

    // Header
    const headerLines: string[] = [];
    const wp = findNearbyWaypoint(refData, refPoint);
    headerLines.push(wp ? `<strong>${wp.icao}</strong>` : `<strong>Point ${idx}</strong>`);
    headerLines.push(`${refPoint.distanceNm.toFixed(0)} nm`);
    try {
      const d = new Date(refPoint.time);
      headerLines.push(d.toISOString().slice(11, 16) + 'Z');
    } catch { /* skip */ }
    headerLines.push(`${fmtFL(hoverAltFt)}`);
    sections.push(headerLines.join('<br>'));

    if (!currentLayer) {
      tooltip.innerHTML = sections.map((s) => `<div class="tt-section">${s}</div>`).join('');
      tooltip.style.display = 'block';
      positionTooltip(tooltip, e, canvas, canvas.parentElement!.clientWidth);
      return;
    }

    // Layer name
    sections.push(`<strong>${currentLayer.name}</strong>`);

    if (!currentAgreement) {
      sections.push('<span style="opacity:0.6">Loading model agreement\u2026</span>');
    } else if (currentLayer.type === 'band') {
      const point = currentAgreement.bands[currentLayer.id]?.[idx];
      const iv = intervalAt(point, hoverAltFt);
      if (iv) {
        sections.push(formatIntervalReadout(iv, currentLayer.id));
      } else if (point?.by_model) {
        // Convection outside a tower: still show each model's risk here.
        sections.push(Object.entries(point.by_model)
          .map(([m, v]) => `${modelLabel(m)} ${fmtValue(v, currentLayer!.id)}`).join(' \u00b7 '));
      }
      if (point && point.no_data.length > 0) {
        sections.push(`<span style="opacity:0.6">No data: ${point.no_data.map(modelLabel).join(', ')}</span>`);
      }
    } else {
      const lp = currentAgreement.lines[currentLayer.id]?.[idx];
      if (lp && lp.with_data > 0 && lp.min_ft !== null && lp.max_ft !== null && lp.mean_ft !== null) {
        sections.push(`${fmtFL(lp.min_ft)}\u2013${fmtFL(lp.max_ft)}, mean ${Math.round(lp.mean_ft).toLocaleString()} ft`
          + ` (${lp.with_data} model${lp.with_data === 1 ? '' : 's'})`);
      }
    }

    tooltip.innerHTML = sections.map((s) => `<div class="tt-section">${s}</div>`).join('');
    tooltip.style.display = 'block';
    positionTooltip(tooltip, e, canvas, canvas.parentElement!.clientWidth);
  }

  canvas.addEventListener('pointermove', renderAt);
  canvas.addEventListener('pointerdown', handlePointerDown);
  canvas.addEventListener('pointerup', handlePointerUp);
  canvas.addEventListener('pointerleave', handlePointerLeave);
  canvas.addEventListener('pointercancel', handlePointerCancel);

  return {
    update(newDatasets, newLayer, newAgreement) {
      currentDatasets = newDatasets;
      currentLayer = newLayer;
      currentAgreement = newAgreement;
    },
    destroy() {
      canvas.removeEventListener('pointermove', renderAt);
      canvas.removeEventListener('pointerdown', handlePointerDown);
      canvas.removeEventListener('pointerup', handlePointerUp);
      canvas.removeEventListener('pointerleave', handlePointerLeave);
      canvas.removeEventListener('pointercancel', handlePointerCancel);
      if (tooltip) { tooltip.remove(); tooltip = null; }
      canvas.style.pointerEvents = '';
      canvas.style.cursor = '';
      canvas.style.touchAction = '';
    },
  };
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const TIER_PHRASE: Record<string, string> = { all: 'all agree', most: 'most agree', some: 'few agree' };

function fmtValue(v: AgreementValue, layerId: string): string {
  if (typeof v === 'number') return `${v}%`;
  if (layerId === 'inversion-bands') return v === 'none' ? '\u2717' : '\u2713';
  return v;
}

/** "ECMWF severe · GFS light · ICON moderate · 3 of 3, most reach moderate,
 *  worst severe": everything read from the server interval. */
export function formatIntervalReadout(iv: AgreementInterval, layerId: string): string {
  const models = Object.entries(iv.by_model)
    .map(([m, v]) => `${modelLabel(m)} ${fmtValue(v, layerId)}`).join(' \u00b7 ');
  let summary = `${iv.agree} of ${iv.with_data}, ${TIER_PHRASE[iv.tier] ?? iv.tier}`;
  if (layerId !== 'inversion-bands') {
    if (iv.tier !== 'some') summary += `, most reach ${fmtValue(iv.severity, layerId)}`;
    summary += `, worst ${fmtValue(iv.worst, layerId)}`;
  }
  return `${models}<br>${summary}<br><span style="opacity:0.6">${fmtFL(iv.base_ft)}\u2013${fmtFL(iv.top_ft)}</span>`;
}
