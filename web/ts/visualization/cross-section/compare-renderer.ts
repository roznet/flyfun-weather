/** Compare cross-section renderer: one layer across N models (#1043).
 *
 * Paints the server's agreement answer (`CompareAgreement`): colour = what the
 * models say, texture = how many agree. Nothing about agreement is counted
 * here; see `compare-paint.ts` for the styles and `analysis/compare_agreement.py`
 * for the rules.
 */

import type { CoordTransform, VizRouteData } from '../types';
import type { CompareAgreement, AgreementBandPoint } from '../../types/compare';
import type { ComparableLayer } from './compare-layers';
import { drawAxes } from './axes';
import { terrainFillLayer } from './layers/terrain-fill';
import { cruiseAltitudeLayer } from './layers/reference-lines';
import { drawSmoothBand, drawSmoothLine, type BandPointData, type PointData } from './layers/base';
import { getActiveTheme } from './theme';
import { createCoordTransform, renderCrosshairOverlay, setupCanvasDpr } from './renderer-utils';
import {
  buildIntervalBands, makePattern, tierStyle,
  WORST_OUTLINE, type TierStyle,
} from './compare-paint';
import { modelLabel } from '../../utils';
import { isDarkTheme } from '../interaction-utils';

export interface CompareModelData {
  model: string;
  data: VizRouteData;
}

const CONVECTION_LAYERS = new Set(['thermo-convective-bg', 'nwp-convective-bg']);
/** Height (px) of each per-model convection strip along the top, and the gap. */
const MODEL_STRIP_H = 6;
const MODEL_STRIP_GAP = 1;

export class CompareSectionRenderer {
  private container: HTMLElement;
  private mainCanvas: HTMLCanvasElement;
  private overlayCanvas: HTMLCanvasElement;
  private resizeObserver: ResizeObserver;
  private datasets: CompareModelData[] = [];
  private compareLayer: ComparableLayer | null = null;
  private agreement: CompareAgreement | null = null;
  private agreementStatus = 'idle';
  private selectedPointIndex = -1;

  constructor(container: HTMLElement) {
    this.container = container;

    this.mainCanvas = document.createElement('canvas');
    this.mainCanvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%';
    container.appendChild(this.mainCanvas);

    this.overlayCanvas = document.createElement('canvas');
    this.overlayCanvas.style.cssText = 'position:absolute;inset:0;width:100%;height:100%;pointer-events:none';
    container.appendChild(this.overlayCanvas);

    this.resizeObserver = new ResizeObserver(() => this.render());
    this.resizeObserver.observe(container);

    window.addEventListener('theme-changed', () => this.render());
  }

  setModelData(datasets: CompareModelData[]): void {
    this.datasets = datasets;
  }

  setCompareLayer(layer: ComparableLayer | null): void {
    this.compareLayer = layer;
  }

  /** Server agreement for the selected models (null while it loads). */
  setAgreement(agreement: CompareAgreement | null, status = 'ready'): void {
    this.agreement = agreement;
    this.agreementStatus = status;
  }

  setSelectedPointIndex(index: number): void {
    this.selectedPointIndex = index;
    this.renderOverlay();
  }

  getCanvas(): HTMLCanvasElement {
    return this.overlayCanvas;
  }

  /** Create a coordinate transform using the first dataset's dimensions. */
  createTransform(): CoordTransform | null {
    if (this.datasets.length === 0) return null;
    return createCoordTransform(this.container, this.datasets[0].data);
  }

  render(): void {
    if (this.datasets.length === 0) return;
    const cssW = this.container.clientWidth;
    const cssH = this.container.clientHeight;
    if (cssW === 0 || cssH === 0) return;

    const dpr = window.devicePixelRatio || 1;
    setupCanvasDpr(this.mainCanvas, cssW, cssH, dpr);
    setupCanvasDpr(this.overlayCanvas, cssW, cssH, dpr);

    const ctx = this.mainCanvas.getContext('2d')!;
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, cssW, cssH);

    const transform = this.createTransform();
    if (!transform) { ctx.restore(); return; }

    // Sky-blue background
    const { plotArea } = transform;
    ctx.fillStyle = getActiveTheme().sky.background;
    ctx.fillRect(plotArea.left, plotArea.top, plotArea.width, plotArea.height);

    // Axes (using first dataset for waypoints/distance)
    drawAxes(ctx, transform, this.datasets[0].data);

    // Clip to plot area for layer rendering
    ctx.save();
    ctx.beginPath();
    ctx.rect(plotArea.left, plotArea.top, plotArea.width, plotArea.height);
    ctx.clip();

    // Render the selected compare layer
    if (this.compareLayer && this.agreement) {
      if (this.compareLayer.type === 'band') {
        const points = this.agreement.bands[this.compareLayer.id] ?? [];
        if (CONVECTION_LAYERS.has(this.compareLayer.id)) {
          this.renderConvection(ctx, transform, this.compareLayer.id, points);
        } else {
          this.renderTierBands(ctx, transform, this.compareLayer.id, points);
        }
      } else {
        this.renderLineEnvelope(ctx, transform);
      }
    } else if (this.compareLayer) {
      // Say why the layer is empty instead of a blank sky.
      const msg = this.agreementStatus === 'unavailable' ? 'Model agreement not available for this briefing'
        : this.agreementStatus === 'error' ? 'Model agreement could not be loaded'
        : 'Loading model agreement\u2026';
      ctx.save();
      ctx.font = '12px -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillStyle = isDarkTheme() ? '#d1d5db' : '#495057';
      ctx.fillText(msg, plotArea.left + plotArea.width / 2, plotArea.top + plotArea.height / 2);
      ctx.restore();
    }

    // Terrain and reference lines (from first dataset)
    terrainFillLayer.render(ctx, transform, this.datasets[0].data);
    ctx.restore(); // unclip

    // Cruise altitude on top (unclipped so labels can extend)
    ctx.save();
    ctx.beginPath();
    ctx.rect(plotArea.left, plotArea.top, plotArea.width, plotArea.height);
    ctx.clip();
    cruiseAltitudeLayer.render(ctx, transform, this.datasets[0].data);
    ctx.restore();

    ctx.restore();
    this.renderOverlay();
  }

  renderOverlay(hoverX?: number, hoverY?: number): void {
    const points = this.datasets.length > 0 ? this.datasets[0].data.points : null;
    renderCrosshairOverlay(
      this.overlayCanvas, this.container,
      this.createTransform(), points,
      this.selectedPointIndex, hoverX, hoverY,
    );
  }

  destroy(): void {
    this.resizeObserver.disconnect();
    this.mainCanvas.remove();
    this.overlayCanvas.remove();
  }

  /** Clouds, icing, turbulence: one band per server interval, styled by tier. */
  private renderTierBands(
    ctx: CanvasRenderingContext2D,
    transform: CoordTransform,
    layerId: string,
    points: AgreementBandPoint[],
  ): void {
    const bands = buildIntervalBands(points);
    // Fills first, then edges, then the worst-case outlines on top of everything.
    for (const { interval, band } of bands) {
      this.fillBand(ctx, transform, band, tierStyle(layerId, interval));
    }
    for (const { interval, band } of bands) {
      const style = tierStyle(layerId, interval);
      if (style.edge) this.strokeBandEdges(ctx, transform, band, style.edge);
    }
    for (const { interval, band } of bands) {
      if (interval.worse_outline) this.strokeBandEdges(ctx, transform, band, WORST_OUTLINE);
    }
  }

  private fillBand(
    ctx: CanvasRenderingContext2D,
    transform: CoordTransform,
    band: BandPointData[],
    style: TierStyle,
  ): void {
    if (style.fill.kind === 'solid') {
      drawSmoothBand(ctx, band, transform, style.fill.color);
      return;
    }
    const pattern = makePattern(ctx, style.fill.pattern, style.fill.ink);
    drawSmoothBand(ctx, band, transform, pattern ?? style.fill.ink);
  }

  private strokeBandEdges(
    ctx: CanvasRenderingContext2D,
    transform: CoordTransform,
    band: BandPointData[],
    edge: { color: string; width: number; dash?: number[] },
  ): void {
    const top: PointData[] = band.map((p) => ({ distance: p.distance, value: p.top }));
    const base: PointData[] = band.map((p) => ({ distance: p.distance, value: p.base }));
    ctx.save();
    drawSmoothLine(ctx, top, transform, edge);
    drawSmoothLine(ctx, base, transform, edge);
    ctx.restore();
  }

  /** Convection: tier-textured towers per point column, a full-height wash
   *  where most models fire, and one strip per model along the top. */
  private renderConvection(
    ctx: CanvasRenderingContext2D,
    transform: CoordTransform,
    layerId: string,
    points: AgreementBandPoint[],
  ): void {
    const { plotArea } = transform;
    const theme = getActiveTheme().convective;
    const models = this.agreement?.models ?? [];

    for (let i = 0; i < points.length; i++) {
      const p = points[i];
      const x = transform.distanceToX(p.distance_nm);
      const xLeft = i === 0 ? plotArea.left : (transform.distanceToX(points[i - 1].distance_nm) + x) / 2;
      const xRight = i === points.length - 1
        ? plotArea.left + plotArea.width
        : (x + transform.distanceToX(points[i + 1].distance_nm)) / 2;
      const w = xRight - xLeft;

      // 1. Full-height wash only where most models fire.
      if (p.most_fire && p.majority_risk) {
        const wash = theme.bgWash[p.majority_risk];
        if (wash) {
          ctx.fillStyle = wash;
          ctx.fillRect(xLeft, plotArea.top, w, plotArea.height);
        }
      }

      // 2. Towers, textured by tier, coloured by majority risk.
      for (const iv of p.intervals) {
        const yTop = transform.altitudeToY(iv.top_ft);
        const yBase = transform.altitudeToY(iv.base_ft);
        const h = yBase - yTop;
        if (h <= 0) continue;
        const style = tierStyle(layerId, iv);
        if (style.fill.kind === 'solid') {
          ctx.fillStyle = style.fill.color;
        } else {
          ctx.fillStyle = makePattern(ctx, style.fill.pattern, style.fill.ink) ?? style.fill.ink;
        }
        ctx.fillRect(xLeft, yTop, w, h);
        if (style.edge) {
          ctx.save();
          ctx.strokeStyle = style.edge.color;
          ctx.lineWidth = style.edge.width;
          ctx.setLineDash(style.edge.dash ?? []);
          ctx.beginPath();
          ctx.moveTo(xLeft, yTop); ctx.lineTo(xRight, yTop);
          ctx.moveTo(xLeft, yBase); ctx.lineTo(xRight, yBase);
          ctx.stroke();
          ctx.restore();
        }
      }

      // 3. One thin strip per model along the top: that model's own risk.
      models.forEach((m, k) => {
        const y = plotArea.top + k * (MODEL_STRIP_H + MODEL_STRIP_GAP);
        if (p.no_data.includes(m)) {
          ctx.fillStyle = 'rgba(128, 128, 128, 0.12)';
          ctx.fillRect(xLeft, y, w, MODEL_STRIP_H);
          return;
        }
        const risk = p.by_model?.[m];
        const color = risk ? theme.stripColor[risk] : undefined;
        if (color) {
          ctx.fillStyle = color;
          ctx.fillRect(xLeft, y, w, MODEL_STRIP_H);
        }
      });
    }

    // Name the strips once, just under them (the altitude labels own the
    // left margin): "top to bottom: ECMWF · GFS · ICON".
    if (models.length > 0) {
      ctx.save();
      ctx.font = '10px -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillStyle = isDarkTheme() ? '#9ca3af' : '#6c757d';
      const y = plotArea.top + models.length * (MODEL_STRIP_H + MODEL_STRIP_GAP) + 2;
      ctx.fillText(`\u2191 ${models.map(modelLabel).join(' \u00b7 ')}`, plotArea.left + 4, y);
      ctx.restore();
    }
  }

  /** Level lines: the server's min/max band across models, plus the mean. */
  private renderLineEnvelope(
    ctx: CanvasRenderingContext2D,
    transform: CoordTransform,
  ): void {
    if (!this.compareLayer || !this.agreement) return;
    const line = this.agreement.lines[this.compareLayer.id] ?? [];
    const { style, fillColor } = this.resolveLineStyle(this.compareLayer);
    const bandPoints: BandPointData[] = line.map((p) => ({
      distance: p.distance_nm, base: p.min_ft, top: p.max_ft,
    }));
    const meanPoints: PointData[] = line.map((p) => ({ distance: p.distance_nm, value: p.mean_ft }));
    drawSmoothBand(ctx, bandPoints, transform, fillColor);
    drawSmoothLine(ctx, meanPoints, transform, style);
  }

  /** Resolve line style from theme when possible, falling back to static definition. */
  private resolveLineStyle(layer: ComparableLayer): {
    style: { color: string; width: number; dash?: number[] };
    fillColor: string;
  } {
    const theme = getActiveTheme();
    const themeMap: Record<string, { style: { color: string; width: number; dash?: number[] }; fillColor: string }> = {
      'freezing-level': { style: theme.temperature.freezingLevel, fillColor: `${theme.temperature.freezingLevel.color}26` },
      'minus-10c-level': { style: theme.temperature.minus10c, fillColor: `${theme.temperature.minus10c.color}20` },
      'minus-20c-level': { style: theme.temperature.minus20c, fillColor: `${theme.temperature.minus20c.color}20` },
      'lcl-line': { style: theme.stability.lcl, fillColor: `${theme.stability.lcl.color}20` },
      'lfc-line': { style: theme.stability.lfc, fillColor: `${theme.stability.lfc.color}20` },
      'el-line': { style: theme.stability.el, fillColor: `${theme.stability.el.color}20` },
    };
    return themeMap[layer.id] ?? {
      style: layer.lineStyle ?? { color: '#2563eb', width: 2 },
      fillColor: layer.envelopeFill ?? 'rgba(37, 99, 235, 0.15)',
    };
  }
}
