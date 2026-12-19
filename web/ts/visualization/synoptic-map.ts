/** Synoptic map — Leaflet map + HewsonGridLayer + colorbar legend.
 *
 * Sibling of WeatherMap (visualization/weather-map.ts) but slim: no airport
 * markers, no per-metric color matrix — just the gridded canvas overlay.
 * Lives in the "Synoptic Forecast" tab on the forecast page.
 *
 * Three basemap modes:
 *   - 'osm'   — OSM / Esri base tiles (default), Web Mercator.
 *   - 'relief' — the 3D view's ground drawn flat on the 3D projection
 *               (`relief-basemap.ts`, #1080), so the 2D → 3D switch starts
 *               from the same picture.
 *   - 'chart' — a DWD / Met Office surface chart as the basemap, via
 *               `L.CRS.Simple` + an image overlay, with the Hewson grid and
 *               front polylines re-projected into the chart's polar-stereo
 *               pixel space so they line up with the chart's isobars/fronts.
 *
 * CRS.Simple note: with image-overlay bounds `[[0,0],[h,w]]`, a chart pixel
 * `(x, y)` aligns with the image when fed to Leaflet as `L.latLng(h - y, x)`
 * (the Y axis is flipped relative to image pixels). All chart-mode coordinate
 * conversions go through `toLatLng` / the inverse in `handleMouseMove`.
 */

import * as L from 'leaflet';
import { createBaseTileLayer, applyBaseTileTheme } from './map-tiles';
import type { HewsonAllMetricsSlice, HewsonFront, HewsonSlice } from '../adapters/hewson-map-adapter';
import { COLORMAPS, gradientCss, type HewsonMetric } from './hewson-colormaps';
import { HewsonGridLayer } from './hewson-grid-layer';
import { chartTimeLabel, type ChartFront, type ChartFrontTime } from '../adapters/chart-fronts-adapter';
import type { ChartProjection } from './chart-projection';
import { clipLine, frontSymbols } from './front-symbols';
import { bindMapView, DEFAULT_MAP_VIEW, formatMapView, parseMapView, type MapViewBinding } from '../utils/map-view';
import { SYNOPTIC_URL_SCHEMA } from './synoptic-url';
import {
  RELIEF_BG, RELIEF_FRONT_COLOURS, RELIEF_FRONT_HALO, RELIEF_MAX_ZOOM, RELIEF_MIN_ZOOM,
  WIDE_FRAME, frameBounds, graticuleLatLngs, lineLatLngs, makeReliefCrs, reliefPxPerKm, reliefZoomFor,
} from './relief-basemap';
import {
  BORDER_HEX, BORDER_OPACITY, COAST_HEX, COAST_OPACITY, GRATICULE_HEX, GRATICULE_OPACITY, type Basemap,
} from './atmos3d/ground';

// Gate-detected front-axis colours (match the CLI DWD overlay: blue cold,
// red warm, purple quasi-stationary).
const FRONT_COLORS: Record<string, string> = {
  cold: '#0a5adc',
  warm: '#dc0000',
  'quasi-stationary': '#960096',
  occluded: '#9a1fc4',
};

// Fronts traced from a DWD or Met Office chart: symbols as on the chart (half-width and spacing, screen px),
// and how far our own lines step back while they are shown.
const CHART_SYMBOL_PX = 9;
const CHART_SYMBOL_SPACING_PX = 75;
const OWN_FRONTS_WITH_CHART = 0.55;

const HEWSON_METRIC_ORDER: HewsonMetric[] = [
  'theta_e', 'gradient', 'neg_laplacian', 'tfp', 'advection', 'tendency',
];


function isDark(): boolean {
  return document.documentElement.dataset.theme === 'dark';
}

export type BasemapMode = 'osm' | 'chart' | 'relief';

/** Everything SynopticMap needs to render the "Model relief" basemap. */
export interface ReliefBasemapSpec {
  /** The ground image (`reliefGroundUrl`) and its lat/lon bounds. */
  groundUrl: string;
  bounds: [[number, number], [number, number]];
  /** Coast and border lines; null draws the ground only. */
  lines: Basemap | null;
  attributionHtml: string;
}

/** Where the 3D canvas sits relative to the 2D map on the page: its centre
 *  minus the map's centre, and its width, screen px. */
export interface ScreenOffset {
  dx: number;
  dy: number;
  width: number;
}

/** The view handed to / from the 3D scene: centre and visible width. */
export interface GeoView {
  lat: number;
  lon: number;
  widthKm: number;
}

const hexCss = (h: number): string => `#${h.toString(16).padStart(6, '0')}`;

/** The chart image to show, with an optional full-resolution swap on zoom. */
export interface ChartImage {
  /** Chart image URL (PNG / GIF) shown first. */
  url: string;
  /** Full-resolution image, loaded once the map is zoomed past `previewWidth`
   * (so a 4.8 MB chart is only downloaded when it's actually needed). */
  zoomUrl?: string;
  /** Pixel width of the `url` image, when it is a downscaled copy. */
  previewWidth?: number;
}

/** Everything SynopticMap needs to render a chart basemap. */
export interface ChartBasemapSpec extends ChartImage {
  /** Forward/inverse projection + native pixel size for this chart type. */
  projection: ChartProjection;
  /** Attribution HTML for the chart source. */
  attributionHtml: string;
}

interface GeoBounds {
  minLat: number;
  maxLat: number;
  minLon: number;
  maxLon: number;
}

export class SynopticMap {
  private container: HTMLElement;
  private map: L.Map | null = null;
  private tileLayer: L.TileLayer | null = null;
  private imageOverlay: L.ImageOverlay | null = null;
  private gridLayer: HewsonGridLayer | null = null;
  private frontsLayer: L.LayerGroup | null = null;
  private chartFrontsLayer: L.LayerGroup | null = null;
  private legendEl: HTMLElement | null = null;

  private mode: BasemapMode = 'osm';
  // Viewport <-> `syn.view` (#796). Tracked on the geographic basemaps (OSM
  // and relief, whose zoom levels match at 47°N): a chart's CRS.Simple zoom
  // isn't a geographic zoom, so while a chart is shown the key keeps the last
  // geographic view.
  private viewChange: (() => void) | null = null;
  private viewBinding: MapViewBinding | null = null;
  private lastGeoView = '';
  private chartSpec: ChartBasemapSpec | null = null;
  private chartAttr: string | null = null;
  private reliefSpec: ReliefBasemapSpec | null = null;
  private reliefGround: L.ImageOverlay | null = null;

  // Re-applied across basemap rebuilds.
  private lastSlice: { slice: HewsonSlice; vmin?: number; vmax?: number } | null = null;
  private lastFronts: HewsonFront[] = [];
  private chartFronts: { fronts: ChartFront[]; time: ChartFrontTime; label: string } | null = null;
  private opacity = SYNOPTIC_URL_SCHEMA['syn.opacity'].default / 100;

  // Hover state — populated via setHoverGrid(); cleared when no grid is loaded.
  private hoverGrid: HewsonAllMetricsSlice | null = null;
  private hoverEl: HTMLElement | null = null;
  private themeWired = false;

  constructor(container: HTMLElement) {
    this.container = container;
  }

  /** `relief`: open straight on the "Model relief" basemap (the default,
   *  #1080), at `view`, on its dark ground while the ground image and lines
   *  load; `setBasemap('relief', …)` then draws them. No tile map is built
   *  first, so the old map never flashes and no tiles are fetched. */
  init(initial?: { relief: true; view: string }): void {
    if (this.map) return;
    if (!this.hoverEl) {
      this.hoverEl = document.createElement('div');
      this.hoverEl.className = 'synoptic-hover-tip';
      this.hoverEl.style.display = 'none';
      this.container.appendChild(this.hoverEl);
    }
    this.wireThemeOnce();
    if (initial) {
      this.mode = 'relief';
      this.reliefSpec = { groundUrl: '', bounds: frameBounds(WIDE_FRAME), lines: null, attributionHtml: '' };
    }
    this.buildMap(null, initial?.view || undefined);
  }

  /** Relief mode with its ground drawn (not the placeholder `init` opens on). */
  get reliefGroundShown(): boolean {
    return this.mode === 'relief' && !!this.reliefSpec?.groundUrl;
  }

  /** The exact current view as a `syn.view` value ('' without a map), to
   *  rebuild the map without moving it. */
  exactView(): string {
    if (!this.map) return '';
    const c = this.map.getCenter();
    return formatMapView({ lat: c.lat, lon: c.lng, zoom: this.map.getZoom() });
  }

  invalidateSize(): void {
    this.map?.invalidateSize();
  }

  /** Apply a URL-hydrated view ('' = none) and report later moves. Call once,
   *  after init(). */
  bindView(initial: string, onChange: () => void): void {
    this.viewChange = onChange;
    this.lastGeoView = initial;
    if (this.isGeographic()) this.attachViewBinding(initial);
  }

  /** The `syn.view` value: '' while at the default view. */
  currentView(): string {
    return this.viewBinding?.current() ?? this.lastGeoView;
  }

  get basemapMode(): BasemapMode {
    return this.mode;
  }

  private isGeographic(): boolean {
    return this.mode === 'osm' || this.mode === 'relief';
  }

  /** Centre and visible width (km) in relief mode, for the 3D scene to open
   *  on; null in any other mode or before the map has a size.
   *
   *  `target`: where the 3D canvas sits on the page relative to this map
   *  (centre offset and width, screen px). The 3D box need not sit where the
   *  map did (the 2D-only controls above it wrap onto more rows), so the view
   *  is the area under the 3D canvas: each place stays where it was on screen
   *  and only the frame edges move. */
  reliefView(target?: ScreenOffset): GeoView | null {
    if (this.mode !== 'relief' || !this.map) return null;
    const size = this.map.getSize();
    if (!(size.x > 0)) return null;
    const t = target ?? { dx: 0, dy: 0, width: size.x };
    const c = this.map.containerPointToLatLng([size.x / 2 + t.dx, size.y / 2 + t.dy]);
    return { lat: c.lat, lon: c.lng, widthKm: t.width / reliefPxPerKm(this.map.getZoom()) };
  }

  /** Show about the area the 3D camera showed (relief mode only). `target`:
   *  where the 3D canvas sat relative to this map, as for `reliefView`, so the
   *  3D centre lands on the same screen spot. */
  setReliefView(v: GeoView, target?: ScreenOffset): void {
    if (this.mode !== 'relief' || !this.map) return;
    const w = this.map.getSize().x;
    if (!(w > 0) || !(v.widthKm > 0)) return;
    const z = reliefZoomFor(target?.width ?? w, v.widthKm);
    // The map centre is the point (dx, dy) away from the 3D centre on screen.
    const p = this.map.project([v.lat, v.lon], z).subtract([target?.dx ?? 0, target?.dy ?? 0]);
    this.map.setView(this.map.unproject(p, z), z, { animate: false });
  }

  private attachViewBinding(initial: string): void {
    this.viewBinding?.dispose();
    this.viewBinding = null;
    if (!this.map || !this.viewChange || !this.isGeographic()) return;
    this.viewBinding = bindMapView(this.map, {
      initial, onChange: this.viewChange, defaultView: DEFAULT_MAP_VIEW,
    });
  }

  // -------------------------------------------------------------------------
  // Basemap mode
  // -------------------------------------------------------------------------

  /** Switch basemap. Preserves the geographic area in view across the swap
   * (Leaflet can't change CRS after init, so the map is rebuilt). For 'chart'
   * mode a spec is required; switching the chart *image* within the same
   * source should use {@link updateChartImage} (cheaper, no rebuild). */
  setBasemap(mode: 'osm'): void;
  setBasemap(mode: 'chart', spec: ChartBasemapSpec): void;
  /** `view`: a `syn.view` value to open on instead of the current area (a
   *  link that names the relief basemap). */
  setBasemap(mode: 'relief', spec: ReliefBasemapSpec, view?: string): void;
  setBasemap(mode: BasemapMode, spec?: ChartBasemapSpec | ReliefBasemapSpec, view?: string): void {
    if (mode !== 'osm' && !spec) return;
    const geo = this.getGeoBounds();
    this.mode = mode;
    this.chartSpec = mode === 'chart' ? spec as ChartBasemapSpec : null;
    this.reliefSpec = mode === 'relief' ? spec as ReliefBasemapSpec : null;
    this.rebuild(geo, view);
  }

  /** Swap the relief ground image (another model's terrain, another vertical
   *  factor) without rebuilding the map. No-op outside relief mode. */
  updateReliefGround(url: string, attributionHtml: string): void {
    if (this.mode !== 'relief' || !this.reliefSpec || !this.map) return;
    if (attributionHtml !== this.reliefSpec.attributionHtml) {
      this.map.attributionControl.removeAttribution(this.reliefSpec.attributionHtml);
      this.map.attributionControl.addAttribution(attributionHtml);
    }
    this.reliefSpec = { ...this.reliefSpec, groundUrl: url, attributionHtml };
    this.reliefGround?.setUrl(url);
  }

  /** Swap the chart image without rebuilding the map (e.g. on hour change
   * within the same source). No-op outside chart mode. */
  updateChartImage(image: ChartImage): void {
    if (this.mode !== 'chart' || !this.chartSpec || !this.imageOverlay) return;
    this.chartSpec = {
      ...this.chartSpec, url: image.url, zoomUrl: image.zoomUrl, previewWidth: image.previewWidth,
    };
    this.imageOverlay.setUrl(this.chartImageUrl());
  }

  /** The chart image URL for the current zoom: the full-resolution one once
   * the preview would be drawn wider than its own pixels. Under CRS.Simple a
   * native chart pixel is 2^zoom screen pixels. */
  private chartImageUrl(): string {
    const spec = this.chartSpec!;
    if (!spec.zoomUrl || !spec.previewWidth || !this.map) return spec.url;
    const drawnWidth = spec.projection.nativeSize[0] * Math.pow(2, this.map.getZoom());
    return drawnWidth > spec.previewWidth ? spec.zoomUrl : spec.url;
  }

  private handleChartZoom = (): void => {
    if (!this.imageOverlay || !this.chartSpec?.zoomUrl) return;
    // Both images are browser-cached once loaded, so crossing the threshold
    // again is cheap.
    const url = this.chartImageUrl();
    if (this.imageOverlay.getElement()?.getAttribute('src') !== url) this.imageOverlay.setUrl(url);
  };

  /** Tear down and rebuild the Leaflet map for the current mode, re-applying
   * the slice / fronts / opacity and fitting to `geo` (if given). */
  private rebuild(geo: GeoBounds | null, view?: string): void {
    if (this.viewBinding) {
      this.lastGeoView = this.viewBinding.current();
      this.viewBinding.dispose();
      this.viewBinding = null;
    }
    if (this.map) {
      this.map.remove();
      this.map = null;
      this.tileLayer = null;
      this.imageOverlay = null;
      this.reliefGround = null;
      this.gridLayer = null;
      this.frontsLayer = null;
      this.chartFrontsLayer = null;
    }
    this.removeLegend();
    this.buildMap(geo, view);

    // Re-apply rendered state onto the fresh layers.
    if (this.lastSlice) {
      this.gridLayer?.setSlice(this.lastSlice.slice, this.lastSlice.vmin, this.lastSlice.vmax);
      this.renderLegend(this.lastSlice.slice.metric as HewsonMetric, this.lastSlice.vmin, this.lastSlice.vmax);
    }
    this.gridLayer?.setOpacity(this.opacity);
    if (this.lastFronts.length) this.drawFronts(this.lastFronts);
    this.drawChartFronts();

    // On a geographic basemap (fitted to the previous area, or the linked
    // view): track, and report the move.
    if (this.isGeographic() && this.viewChange) {
      this.attachViewBinding(view ?? '');
      if (this.currentView() !== this.lastGeoView) this.viewChange();
    }
  }

  private buildMap(geo: GeoBounds | null, view?: string): void {
    this.container.style.background = this.mode === 'relief' ? RELIEF_BG : '';
    if (this.mode === 'chart' && this.chartSpec) {
      this.buildChartMap(this.chartSpec, geo);
    } else if (this.mode === 'relief' && this.reliefSpec) {
      this.buildReliefMap(this.reliefSpec, geo, view);
    } else {
      this.buildOsmMap(geo);
    }

    this.gridLayer = new HewsonGridLayer();
    if (this.mode === 'chart' && this.chartSpec) {
      const h = this.chartSpec.projection.nativeSize[1];
      const proj = this.chartSpec.projection;
      // Grid layer feeds L.latLng(p.y, p.x); flip Y here so it lands on the
      // image (see CRS.Simple note at the top of the file).
      this.gridLayer.setProjector((lat, lon) => {
        const p = proj.forward(lat, lon);
        return { x: p.x, y: h - p.y };
      });
    }
    this.gridLayer.addTo(this.map!);

    this.frontsLayer = L.layerGroup().addTo(this.map!);
    this.chartFrontsLayer = L.layerGroup().addTo(this.map!);
    // The symbols keep their size on screen, so they move along the line.
    this.map!.on('zoomend', this.drawChartFronts);

    this.map!.on('mousemove', this.handleMouseMove);
    this.map!.on('mouseout', this.hideHover);
    // Mobile: tap to show the values at that point.
    this.map!.on('click', this.handleMouseMove);
  }

  private buildOsmMap(geo: GeoBounds | null): void {
    this.map = L.map(this.container, {
      center: [DEFAULT_MAP_VIEW.lat, DEFAULT_MAP_VIEW.lon], zoom: DEFAULT_MAP_VIEW.zoom, zoomControl: true,
    });
    this.tileLayer = createBaseTileLayer(isDark()).addTo(this.map);
    if (geo) this.fitGeoBounds(geo);
  }

  private buildChartMap(spec: ChartBasemapSpec, geo: GeoBounds | null): void {
    const [w, h] = spec.projection.nativeSize;
    this.map = L.map(this.container, {
      crs: L.CRS.Simple,
      minZoom: -5,
      maxZoom: 4,
      zoomControl: true,
    });
    const bounds = L.latLngBounds([[0, 0], [h, w]]);
    // The chart image must sit *below* the Hewson grid pane (z 350) and the
    // front polylines (overlayPane, z 400). Leaflet's default overlayPane (400)
    // would paint the chart over the grid, so give it a dedicated low pane.
    if (!this.map.getPane('chartBasemapPane')) {
      const p = this.map.createPane('chartBasemapPane');
      p.style.zIndex = '250';
    }
    this.map.setMaxBounds(bounds.pad(0.5));

    this.chartAttr = spec.attributionHtml;
    this.map.attributionControl.addAttribution(this.chartAttr);

    if (geo) this.fitGeoBounds(geo);
    else this.map.fitBounds(bounds);
    // Created after the fit so the first image is the right one for that zoom.
    this.imageOverlay = L.imageOverlay(this.chartImageUrl(), bounds, { pane: 'chartBasemapPane' }).addTo(this.map);
    this.map.on('zoomend', this.handleChartZoom);
  }

  private buildReliefMap(spec: ReliefBasemapSpec, geo: GeoBounds | null, view?: string): void {
    // A linked view opens the map there directly: set later, Leaflet pans by
    // whole pixels and the linked centre would drift by a fraction of one.
    const linked = view ? parseMapView(view) : null;
    const start = linked ?? DEFAULT_MAP_VIEW;
    this.map = L.map(this.container, {
      crs: makeReliefCrs(L),
      center: [start.lat, start.lon],
      zoom: Math.min(RELIEF_MAX_ZOOM, Math.max(RELIEF_MIN_ZOOM, start.zoom)),
      minZoom: RELIEF_MIN_ZOOM,
      maxZoom: RELIEF_MAX_ZOOM,
      zoomControl: true,
    });
    const bounds = L.latLngBounds(spec.bounds);
    this.map.setMaxBounds(bounds.pad(0.1));
    // Ground under the Hewson grid (z 350), lines between the two.
    const groundPane = this.map.createPane('reliefGroundPane');
    groundPane.style.zIndex = '240';
    const linePane = this.map.createPane('reliefLinePane');
    linePane.style.zIndex = '300';
    linePane.style.pointerEvents = 'none';
    // The placeholder `init` opens on has no ground and no attribution yet.
    if (spec.attributionHtml) this.map.attributionControl.addAttribution(spec.attributionHtml);
    if (spec.groundUrl) {
      this.reliefGround = L.imageOverlay(spec.groundUrl, bounds, { pane: 'reliefGroundPane' }).addTo(this.map);
    }
    const renderer = L.canvas({ pane: 'reliefLinePane', padding: 0.2 });
    const line = (lls: [number, number][][], hex: number, opacity: number, weight: number): void => {
      L.polyline(lls, {
        renderer, pane: 'reliefLinePane', color: hexCss(hex), opacity, weight, interactive: false,
        smoothFactor: 0.5,
      }).addTo(this.map!);
    };
    line(graticuleLatLngs(), GRATICULE_HEX, GRATICULE_OPACITY, 1);
    if (spec.lines) {
      line(lineLatLngs(spec.lines.borders), BORDER_HEX, BORDER_OPACITY, 1.2);
      line(lineLatLngs(spec.lines.coast), COAST_HEX, COAST_OPACITY, 1);
    }
    if (geo && !linked) this.fitGeoBounds(geo);
  }

  // -------------------------------------------------------------------------
  // Coordinate helpers
  // -------------------------------------------------------------------------

  /** Chart pixel (x, y) -> Leaflet LatLng under CRS.Simple (Y flipped so it
   * lands on the image overlay placed at bounds [[0,0],[h,w]]). */
  private chartLatLng(x: number, y: number): L.LatLng {
    const h = this.chartSpec!.projection.nativeSize[1];
    return L.latLng(h - y, x);
  }

  /** WGS84 (lat, lon) -> a Leaflet LatLng for the active CRS. */
  private toLatLng(lat: number, lon: number): L.LatLng {
    if (this.mode === 'chart' && this.chartSpec) {
      const p = this.chartSpec.projection.forward(lat, lon);
      return this.chartLatLng(p.x, p.y);
    }
    return L.latLng(lat, lon);
  }

  /** A Leaflet LatLng (active CRS) -> WGS84 {lat, lon}, or null if it doesn't
   * map to a valid geographic point (chart edges). */
  private fromLatLng(ll: L.LatLng): { lat: number; lon: number } | null {
    if (this.mode === 'chart' && this.chartSpec) {
      const h = this.chartSpec.projection.nativeSize[1];
      const out = this.chartSpec.projection.inverse(ll.lng, h - ll.lat);
      if (!Number.isFinite(out.lat) || !Number.isFinite(out.lon)) return null;
      return out;
    }
    return { lat: ll.lat, lon: ll.lng };
  }

  private getGeoBounds(): GeoBounds | null {
    if (!this.map) return null;
    const b = this.map.getBounds();
    const corners = [b.getNorthWest(), b.getNorthEast(), b.getSouthEast(), b.getSouthWest()];

    let geos: { lat: number; lon: number }[];
    if (this.mode === 'chart' && this.chartSpec) {
      // Corners are chart-pixel space (lat=h-y, lng=x). Clamp to the chart
      // extent before inverse-projecting — a view panned/zoomed past the chart
      // edge would otherwise inverse-project to nonsense (e.g. lat near 0).
      const [w, h] = this.chartSpec.projection.nativeSize;
      const proj = this.chartSpec.projection;
      geos = corners
        .map((c) => {
          const x = Math.max(0, Math.min(w, c.lng));
          const y = Math.max(0, Math.min(h, h - c.lat));
          return proj.inverse(x, y);
        })
        .filter((g) => Number.isFinite(g.lat) && Number.isFinite(g.lon));
    } else {
      geos = corners.map((c) => ({ lat: c.lat, lon: c.lng }));
    }
    if (!geos.length) return null;
    return {
      minLat: Math.min(...geos.map((g) => g.lat)),
      maxLat: Math.max(...geos.map((g) => g.lat)),
      minLon: Math.min(...geos.map((g) => g.lon)),
      maxLon: Math.max(...geos.map((g) => g.lon)),
    };
  }

  private fitGeoBounds(geo: GeoBounds): void {
    if (!this.map) return;
    const cornersGeo: [number, number][] = [
      [geo.minLat, geo.minLon],
      [geo.minLat, geo.maxLon],
      [geo.maxLat, geo.minLon],
      [geo.maxLat, geo.maxLon],
    ];

    if (this.mode === 'chart' && this.chartSpec) {
      // Project the geo bbox to chart pixels and clamp to the chart extent, so
      // a wide OSM view (Atlantic/Africa) doesn't shrink the chart to a dot —
      // we never zoom out past the chart itself.
      const [w, h] = this.chartSpec.projection.nativeSize;
      const proj = this.chartSpec.projection;
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (const [la, lo] of cornersGeo) {
        const p = proj.forward(la, lo);
        minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
        minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
      }
      minX = Math.max(0, Math.min(w, minX)); maxX = Math.max(0, Math.min(w, maxX));
      minY = Math.max(0, Math.min(h, minY)); maxY = Math.max(0, Math.min(h, maxY));
      if (maxX - minX < 1 || maxY - minY < 1) {
        // Geo bbox doesn't overlap the chart — show the whole chart.
        this.map.fitBounds(L.latLngBounds([[0, 0], [h, w]]), { animate: false });
        return;
      }
      const bb = L.latLngBounds([this.chartLatLng(minX, minY), this.chartLatLng(maxX, maxY)]);
      this.map.fitBounds(bb, { animate: false });
      return;
    }

    this.map.fitBounds(
      L.latLngBounds([[geo.minLat, geo.minLon], [geo.maxLat, geo.maxLon]]),
      { animate: false },
    );
  }

  // -------------------------------------------------------------------------
  // Slice / legend / fronts
  // -------------------------------------------------------------------------

  /** Replace the rendered slice. Builds/refreshes the legend. */
  setSlice(slice: HewsonSlice, vmin?: number, vmax?: number): void {
    this.lastSlice = { slice, vmin, vmax };
    if (!this.gridLayer) return;
    this.gridLayer.setSlice(slice, vmin, vmax);
    this.renderLegend(slice.metric as HewsonMetric, vmin, vmax);
  }

  setOpacity(o: number): void {
    this.opacity = Math.max(0, Math.min(1, o));
    this.gridLayer?.setOpacity(this.opacity);
  }

  /** Update the (vmin, vmax) of the current slice without re-fetching. */
  setVRange(metric: HewsonMetric, vmin: number, vmax: number): void {
    if (this.lastSlice) this.lastSlice = { ...this.lastSlice, vmin, vmax };
    this.gridLayer?.setVRange(vmin, vmax);
    this.renderLegend(metric, vmin, vmax);
  }

  clear(): void {
    this.lastSlice = null;
    this.lastFronts = [];
    this.gridLayer?.clear();
    this.clearFronts();
    this.removeLegend();
    this.hoverGrid = null;
    this.hideHover();
  }

  /** Draw gate-detected front polylines (replacing any already shown). */
  setFronts(fronts: HewsonFront[]): void {
    this.lastFronts = fronts;
    this.drawFronts(fronts);
  }

  private drawFronts(fronts: HewsonFront[]): void {
    if (!this.frontsLayer) return;
    this.frontsLayer.clearLayers();
    const relief = this.mode === 'relief';
    const colours = relief ? RELIEF_FRONT_COLOURS : FRONT_COLORS;
    const fade = this.chartFronts?.fronts.length ? OWN_FRONTS_WITH_CHART : 1;
    for (const f of fronts) {
      // API gives GeoJSON [lon, lat]; project into the active CRS.
      const latlngs = f.coordinates.map(([lon, lat]) => this.toLatLng(lat, lon));
      if (latlngs.length < 2) continue;
      const color = colours[f.kind] ?? colours['quasi-stationary'];
      // On the dark relief ground a pale halo, as the 3D fronts have.
      if (relief) {
        L.polyline(latlngs, {
          color: RELIEF_FRONT_HALO, weight: 7, opacity: 0.75 * fade, lineJoin: 'round', interactive: false,
        }).addTo(this.frontsLayer);
      }
      const line = L.polyline(latlngs, {
        color, weight: 4, opacity: 0.9 * fade, lineJoin: 'round',
      });
      line.bindTooltip(
        `${f.kind} front · ${Math.round(f.length_km)} km · ` +
        `|∇θe| ${f.mean_gradient.toFixed(1)} · Δθe ${f.mean_delta_theta_e.toFixed(1)} K`,
        { sticky: true },
      );
      line.addTo(this.frontsLayer);
    }
  }

  clearFronts(): void {
    this.lastFronts = [];
    this.frontsLayer?.clearLayers();
  }

  /** Draw the fronts traced from a chart (null: none). Our lines are redrawn
   *  fainter while they are shown: both use red and blue, the symbols mark the
   *  chart's. `label`: whose chart. */
  setChartFronts(shown: { fronts: ChartFront[]; time: ChartFrontTime; label: string } | null): void {
    this.chartFronts = shown;
    this.drawChartFronts();
    if (this.lastFronts.length) this.drawFronts(this.lastFronts);
  }

  private drawChartFronts = (): void => {
    const layer = this.chartFrontsLayer;
    const map = this.map;
    if (!layer || !map) return;
    layer.clearLayers();
    if (!this.chartFronts) return;
    const { fronts, time, label } = this.chartFronts;
    const colours = this.mode === 'relief' ? RELIEF_FRONT_COLOURS : FRONT_COLORS;
    const tip = `${label} ${chartTimeLabel(time)}, valid ${time.valid_time.slice(0, 13).replace('T', ' ')}Z`;
    for (const f of fronts) {
      for (const run of clipLine(f.coordinates, frameBounds(WIDE_FRAME))) {
        const latlngs = run.map(([lon, lat]) => this.toLatLng(lat, lon));
        const color = colours[f.kind];
        L.polyline(latlngs, {
          color: RELIEF_FRONT_HALO, weight: 8, opacity: 0.85, lineJoin: 'round', interactive: false,
        }).addTo(layer);
        const px = latlngs.map((ll) => { const p = map.latLngToLayerPoint(ll); return [p.x, p.y] as [number, number]; });
        for (const s of frontSymbols(px, f.kind, f.side, CHART_SYMBOL_PX, CHART_SYMBOL_SPACING_PX)) {
          L.polygon(s.polygon.map(([x, y]) => map.layerPointToLatLng([x, y])), {
            color: RELIEF_FRONT_HALO, weight: 1, opacity: 0.85, fillColor: color, fillOpacity: 1, interactive: false,
          }).addTo(layer);
        }
        L.polyline(latlngs, { color, weight: 3.5, opacity: 1, lineJoin: 'round' })
          .bindTooltip(`${f.kind} front · ${tip}`, { sticky: true })
          .addTo(layer);
      }
    }
  };

  /** Cache the all-metrics grid for cursor-tooltip lookups. */
  setHoverGrid(grid: HewsonAllMetricsSlice | null): void {
    this.hoverGrid = grid;
    if (!grid) this.hideHover();
  }

  // -------------------------------------------------------------------------
  // Cursor tooltip
  // -------------------------------------------------------------------------

  private handleMouseMove = (e: L.LeafletMouseEvent): void => {
    if (!this.hoverGrid || !this.hoverEl) return;
    const grid = this.hoverGrid;

    // Recover WGS84 lat/lon — in chart mode e.latlng is chart-pixel space.
    const geo = this.fromLatLng(e.latlng);
    if (!geo) {
      this.hideHover();
      return;
    }

    // Snap to the nearest grid cell. lat/lon arrays are uniform (0.25°
    // by default) so a direct linear index calculation is cheap and exact.
    const lat = grid.lat;
    const lon = grid.lon;
    const i = Math.round((geo.lat - lat[0]) / (lat[lat.length - 1] - lat[0]) * (lat.length - 1));
    const j = Math.round((geo.lon - lon[0]) / (lon[lon.length - 1] - lon[0]) * (lon.length - 1));
    if (i < 0 || i >= lat.length || j < 0 || j >= lon.length) {
      this.hideHover();
      return;
    }

    // Check at least one metric has a finite value here — otherwise we're
    // in a terrain-mask hole or off-data, so don't show a tooltip.
    let anyFinite = false;
    for (const m of HEWSON_METRIC_ORDER) {
      const grid2d = grid.metrics[m];
      const v = grid2d?.[i]?.[j];
      if (v !== null && v !== undefined && Number.isFinite(v)) {
        anyFinite = true;
        break;
      }
    }
    if (!anyFinite) {
      this.hideHover();
      return;
    }

    // Build the tooltip rows.
    const cellLat = lat[i];
    const cellLon = lon[j];
    const rows = HEWSON_METRIC_ORDER
      .filter((m) => grid.metrics[m] !== undefined)
      .map((m) => {
        // Defensive: a malformed response with fewer rows than lat.length
        // would otherwise throw a TypeError inside a Leaflet mouse handler.
        const row = grid.metrics[m]?.[i];
        const v = row !== undefined ? row[j] : null;
        const spec = COLORMAPS[m];
        const label = spec?.label.split(' ')[0] ?? m;  // "θe", "|∇θe|", ...
        const unit = spec?.unit ?? '';
        const text = (v === null || v === undefined || !Number.isFinite(v))
          ? '—'
          : `${formatValue(m, v as number)} ${unit}`;
        return `<div class="synoptic-hover-row"><span class="synoptic-hover-label">${escapeHtml(label)}</span><span class="synoptic-hover-value">${escapeHtml(text)}</span></div>`;
      })
      .join('');

    const dms = (v: number, pos: string, neg: string) =>
      `${Math.abs(v).toFixed(2)}°${v >= 0 ? pos : neg}`;
    const header = `${dms(cellLat, 'N', 'S')}, ${dms(cellLon, 'E', 'W')}<br><span class="synoptic-hover-cell">cell @ ${cellLat.toFixed(2)}, ${cellLon.toFixed(2)}</span>`;

    this.hoverEl.innerHTML = `<div class="synoptic-hover-header">${header}</div>${rows}`;
    this.hoverEl.style.display = 'block';

    // Position relative to the container.
    const cp = e.containerPoint;
    const tipW = this.hoverEl.offsetWidth;
    const tipH = this.hoverEl.offsetHeight;
    const containerRect = this.container.getBoundingClientRect();
    let x = cp.x + 12;
    let y = cp.y + 12;
    if (x + tipW > containerRect.width - 6) x = cp.x - 12 - tipW;
    if (y + tipH > containerRect.height - 6) y = cp.y - 12 - tipH;
    this.hoverEl.style.left = `${x}px`;
    this.hoverEl.style.top = `${y}px`;
  };

  private hideHover = (): void => {
    if (this.hoverEl) this.hoverEl.style.display = 'none';
  };

  private renderLegend(
    metric: HewsonMetric,
    vmin?: number,
    vmax?: number,
  ): void {
    const spec = COLORMAPS[metric];
    if (!spec) return;
    const lo = vmin ?? spec.defaultVmin;
    const hi = vmax ?? spec.defaultVmax;
    const mid = (lo + hi) / 2;

    if (!this.legendEl) {
      this.legendEl = document.createElement('div');
      this.legendEl.className = 'synoptic-legend';
      this.container.appendChild(this.legendEl);
    }

    const fmt = (v: number) =>
      Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1);

    this.legendEl.innerHTML = `
      <div class="synoptic-legend-title">${escapeHtml(spec.label)}</div>
      <div class="synoptic-legend-bar" style="background:${gradientCss(metric)}"></div>
      <div class="synoptic-legend-ticks">
        <span>${fmt(lo)}</span>
        <span>${fmt(mid)}</span>
        <span>${fmt(hi)} ${escapeHtml(spec.unit)}</span>
      </div>
    `;
  }

  private removeLegend(): void {
    if (this.legendEl?.parentNode) {
      this.legendEl.parentNode.removeChild(this.legendEl);
    }
    this.legendEl = null;
  }

  private wireThemeOnce(): void {
    if (this.themeWired) return;
    this.themeWired = true;
    document.addEventListener('theme-changed', () => {
      // Charts have no dark variant — only OSM tiles swap on theme change.
      if (this.mode !== 'osm' || !this.tileLayer || !this.map) return;
      applyBaseTileTheme(this.map, this.tileLayer, isDark());
    });
  }
}

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!),
  );
}

/** Round to a metric-appropriate number of decimals for the tooltip. */
function formatValue(metric: HewsonMetric, v: number): string {
  // θe magnitudes ~ 280–340 K; show 1 decimal.
  // Everything else is small (K/h, K/100km, K/(100km)²) — 2 decimals.
  const decimals = metric === 'theta_e' ? 1 : 2;
  return v.toFixed(decimals);
}
