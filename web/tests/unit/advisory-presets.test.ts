/** Tests for advisory-aware cross-section presets (#219): config integrity,
 *  method resolution, clean-slate behaviour, and the FIKI per-advisory override.
 */

import { describe, it, expect } from 'vitest';
import {
  ADVISORY_PRESETS, ADVISORY_TO_PRESET, ADVISORY_OVERRIDES,
  getAdvisoryPreset, getAdvisoryPresets, isAdvisoryPreset,
  getPresetForAdvisory, resolveAdvisoryPreset, advisoryPresetInterpretation,
  RESET_GROUPS, hasObservedData, getListedAdvisoryPresets,
} from '../../ts/visualization/cross-section/advisory-presets';
import {
  getAllLayers, getCompactLayerOverrides, METHOD_GROUPS,
} from '../../ts/visualization/cross-section/layer-registry';
import { ROUTE_GRAPH_METRICS, METRIC_NONE } from '../../ts/visualization/route-graph/metrics';
import { MAP_METRICS } from '../../ts/visualization/route-map/metrics';
import { SKEWT_OVERLAYS } from '../../ts/visualization/skewt/overlay-bands';
import { VARIABLE_REGISTRY } from '../../ts/visualization/skewt/variable-panel';

const ALL_IDS = new Set(getAllLayers().map((l) => l.id));
const SKEWT_OVERLAY_IDS = new Set(SKEWT_OVERLAYS.map((o) => o.id));
const SKEWT_VAR_IDS = new Set(VARIABLE_REGISTRY.map((v) => v.id));
const ROUTE_GRAPH_IDS = new Set<string>([METRIC_NONE, ...ROUTE_GRAPH_METRICS.map((m) => m.id)]);
const MAP_METRIC_IDS = new Set<string>(MAP_METRICS.map((m) => m.id));

describe('config integrity', () => {
  it('has the Phase-1 presets, Overview (#308) and Observed (#1139), in picker order', () => {
    expect(getAdvisoryPresets().map((p) => p.id))
      .toEqual(['basic', 'icing', 'clouds', 'convective', 'turbulence', 'vfr', 'ifr', 'observed']);
    expect(Object.keys(ADVISORY_PRESETS).length).toBe(8);
  });

  it("Basic is shown as Overview, keeping the 'basic' id (#1139)", () => {
    expect(ADVISORY_PRESETS.basic.label).toBe('Overview');
    expect(isAdvisoryPreset('basic')).toBe(true);
  });

  it('each preset id matches its key, and has label + caption', () => {
    for (const [key, p] of Object.entries(ADVISORY_PRESETS)) {
      expect(p.id).toBe(key);
      expect(p.label.length).toBeGreaterThan(0);
      expect(p.caption.length).toBeGreaterThan(0);
    }
  });

  it('every preset.lines id is a real layer', () => {
    for (const p of getAdvisoryPresets()) {
      for (const id of p.lines ?? []) {
        expect(ALL_IDS.has(id), `preset ${p.id} references unknown layer ${id}`).toBe(true);
      }
    }
  });

  it('every ADVISORY_OVERRIDES line id is a real layer', () => {
    // getAdvisoryPresets() only covers the base presets — the per-advisory
    // overrides (e.g. FIKI's extra warm-nose layers) need their own check, or a
    // typo would silently no-op at render time.
    for (const [advId, ovr] of Object.entries(ADVISORY_OVERRIDES)) {
      for (const id of ovr.lines ?? []) {
        expect(ALL_IDS.has(id), `ADVISORY_OVERRIDES[${advId}] references unknown layer ${id}`).toBe(true);
      }
      for (const g of ovr.groups ?? []) {
        expect(getAllLayers().some((l) => l.group === g),
          `ADVISORY_OVERRIDES[${advId}] references empty group ${g}`).toBe(true);
      }
    }
  });

  it('every preset routeGraph metric id is a real route-graph metric', () => {
    for (const p of getAdvisoryPresets()) {
      for (const id of [p.routeGraph?.left, p.routeGraph?.right]) {
        if (id === undefined) continue;
        expect(ROUTE_GRAPH_IDS.has(id), `preset ${p.id} references unknown route-graph metric ${id}`).toBe(true);
      }
    }
  });

  it('every preset map metric id is a real route-map metric', () => {
    for (const p of getAdvisoryPresets()) {
      const id = p.map?.metric;
      if (id === undefined) continue;
      expect(MAP_METRIC_IDS.has(id), `preset ${p.id} references unknown route-map metric ${id}`).toBe(true);
    }
  });

  it('every ADVISORY_TO_PRESET target is a real preset', () => {
    for (const [advId, presetId] of Object.entries(ADVISORY_TO_PRESET)) {
      expect(ADVISORY_PRESETS[presetId], `advisory ${advId} → unknown preset ${presetId}`).toBeDefined();
    }
  });

  it('isAdvisoryPreset distinguishes advisory presets from gramet/null', () => {
    expect(isAdvisoryPreset('icing')).toBe(true);
    expect(isAdvisoryPreset('gramet')).toBe(false);
    expect(isAdvisoryPreset(null)).toBe(false);
    expect(isAdvisoryPreset(undefined)).toBe(false);
  });
});

describe('resolveAdvisoryPreset — method resolution', () => {
  it('icing preset enables the method-resolved icing + cloud layer', () => {
    // Clouds fuse a bare source with the cloudStyle arg (#410): nwp × soft.
    const view = resolveAdvisoryPreset(getAdvisoryPreset('icing')!, {
      clouds: 'nwp', icing: 'sfip_nwp', convection: 'nwp',
    }, 'soft');
    const en = view.enabledLayers!;
    // icing method → sfip-bands on, other icing methods off
    expect(en['sfip-bands']).toBe(true);
    expect(en['icing-ogimet-nwp-bands']).toBe(false);
    expect(en['icing-bands']).toBe(false);
    // clouds source+style → soft-nwp on, other cloud styles off
    expect(en['soft-nwp-cloud-bands']).toBe(true);
    expect(en['cloud-bands']).toBe(false);
    // explicit line + always-on context. terrain is NOT in the resolved view
    // (force-rendered at draw time); cruise-altitude IS toggle-controlled.
    expect(en['freezing-level']).toBe(true);
    expect('terrain' in en).toBe(false);
    expect(en['cruise-altitude']).toBe(true);
  });

  it('switching icing_method changes which icing layer the preset enables', () => {
    const icing = getAdvisoryPreset('icing')!;
    const ogimet = resolveAdvisoryPreset(icing, { icing: 'ogimet_nwp' }).enabledLayers!;
    const ieng = resolveAdvisoryPreset(icing, { icing: 'ieng' }).enabledLayers!;
    expect(ogimet['icing-ogimet-nwp-bands']).toBe(true);
    expect(ogimet['ieng-icing-bands']).toBe(false);
    expect(ieng['ieng-icing-bands']).toBe(true);
    expect(ieng['icing-ogimet-nwp-bands']).toBe(false);
  });

  it('turbulence preset falls back to cat-bands (no turbulence method key) and re-enables inversions', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('turbulence')!, {});
    const en = view.enabledLayers!;
    expect(en['cat-bands']).toBe(true);
    expect(en['e-shear-bands']).toBe(false);
    // inversion-bands lives in the 'stability' group, re-enabled via `lines`
    expect(en['inversion-bands']).toBe(true);
  });

  it('clean slate: layers in reset groups not named by the preset are turned OFF', () => {
    // clouds preset names only clouds; icing/convection/turbulence bands must be off.
    const en = resolveAdvisoryPreset(getAdvisoryPreset('clouds')!, { clouds: 'nwp' }, 'soft').enabledLayers!;
    expect(en['icing-ogimet-nwp-bands']).toBe(false);
    expect(en['sfip-bands']).toBe(false);
    expect(en['nwp-convective-bg']).toBe(false);
    expect(en['cat-bands']).toBe(false);
    expect(en['inversion-bands']).toBe(false);
  });

  it('sets companion route-graph and map directives', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('icing')!, {});
    expect(view.routeGraph).toEqual({ left: 'temperature', right: 'ceiling-nwp' });
    expect(view.map).toEqual({ metric: 'icing-risk-at-level', altitudeFt: null });
  });

  it('vfr map has no cruise altitude target (level-independent metric)', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('vfr')!, { clouds: 'nwp' }, 'soft');
    expect(view.map?.metric).toBe('nwp-ceiling');
    // altitude not 'cruise' → altitudeFt left undefined (store leaves slider as-is)
    expect(view.map && 'altitudeFt' in view.map ? view.map.altitudeFt : 'absent').toBe('absent');
  });
});

describe('getPresetForAdvisory — chip resolution + FIKI override', () => {
  it('maps both icing advisories to the icing preset', () => {
    expect(getPresetForAdvisory('icing_escape')!.id).toBe('icing');
    expect(getPresetForAdvisory('fiki_icing')!.id).toBe('icing');
  });

  it('FIKI unions extra warm-nose lines onto the shared icing preset', () => {
    const fiki = getPresetForAdvisory('fiki_icing')!;
    // base icing line preserved + FIKI extras added
    expect(fiki.lines).toContain('freezing-level');
    expect(fiki.lines).toContain('minus-10c');
    expect(fiki.lines).toContain('minus-20c');
    expect(fiki.lines).toContain('sld-bands');
    // identity stays the base preset so the dropdown reflects 'icing'
    expect(fiki.id).toBe('icing');

    // plain icing_escape does NOT get the FIKI extras
    const plain = getPresetForAdvisory('icing_escape')!;
    expect(plain.lines).not.toContain('sld-bands');
  });

  it('resolving the FIKI preset enables the warm-nose layers', () => {
    const en = resolveAdvisoryPreset(getPresetForAdvisory('fiki_icing')!, { icing: 'ogimet_nwp' }).enabledLayers!;
    expect(en['minus-10c']).toBe(true);
    expect(en['minus-20c']).toBe(true);
    expect(en['sld-bands']).toBe(true);
    expect(en['icing-ogimet-nwp-bands']).toBe(true);
  });

  it('returns undefined for an advisory with no chip mapping', () => {
    expect(getPresetForAdvisory('flight_category')).toBeUndefined();
    expect(getPresetForAdvisory('airport_wind')).toBeUndefined();
  });
});

describe('Skew-T directives (#308)', () => {
  it('every preset.skewtOverlays id is a real overlay band', () => {
    for (const p of getAdvisoryPresets()) {
      for (const id of p.skewtOverlays ?? []) {
        expect(SKEWT_OVERLAY_IDS.has(id), `preset ${p.id} references unknown overlay ${id}`).toBe(true);
      }
    }
  });

  it('every preset.skewtSidePanel id is a real side-panel variable', () => {
    for (const p of getAdvisoryPresets()) {
      if (p.skewtSidePanel === undefined) continue;
      expect(SKEWT_VAR_IDS.has(p.skewtSidePanel), `preset ${p.id} references unknown variable ${p.skewtSidePanel}`).toBe(true);
    }
  });

  it('resolves a full clean-slate overlay map (lens bands on, all others off)', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('icing')!, {});
    const ov = view.skewtOverlays!;
    // every known overlay id is present in the resolved map
    for (const id of SKEWT_OVERLAY_IDS) expect(id in ov).toBe(true);
    // icing lens turns on its bands, leaves the unrelated ones off
    expect(ov['icing-nwp']).toBe(true);
    expect(ov['clouds-nwp']).toBe(true);
    expect(ov['inversions']).toBe(false);
    expect(ov['convective']).toBe(false);
  });

  it('convective puts omega (w_fpm) on the side panel and shades the convective band', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('convective')!, {});
    expect(view.skewtSidePanel).toBe('vertical_velocity');
    expect(view.skewtOverlays!['convective']).toBe(true);
  });

  it('Basic/Learn turns on exactly what compact mode resolves to', () => {
    // "Basic shows one of each" and "compact shows one of each" have to mean
    // the same thing, or the lens quietly becomes a different view from the
    // one the compact bar shows. Both read METHOD_GROUPS and both resolve
    // through getPreferredLayerForGroup, so this pins the equivalence rather
    // than two lists agreeing by luck.
    //
    // Checked across two different method profiles so it cannot pass just
    // because both happen to land on the defaults.
    for (const [methods, cloudStyle] of [
      [{}, 'square'],
      [{ icing: 'ogimet_dd', turbulence: 'e_shear', convection: 'thermo', clouds: 'dd' }, 'soft'],
    ] as const) {
      const compact = getCompactLayerOverrides(methods, cloudStyle);
      const basic = resolveAdvisoryPreset(getAdvisoryPreset('basic')!, methods, cloudStyle);

      expect(Object.keys(compact).length).toBeGreaterThan(0);
      for (const [id, on] of Object.entries(compact)) {
        expect(basic.enabledLayers![id], `"${id}" differs between Basic and compact`).toBe(on);
      }
    }
  });

  it('Basic/Learn shows one method per family, never two', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('basic')!, {});
    for (const group of METHOD_GROUPS) {
      const on = getAllLayers()
        .filter((l) => l.group === group && view.enabledLayers![l.id])
        .map((l) => l.id);
      expect(on, `family "${group}" should show exactly one layer`).toHaveLength(1);
    }
    // ...and the 0 °C line it is read against.
    expect(view.enabledLayers!['freezing-level']).toBe(true);
  });

  it('Basic/Learn leaves the Skew-T overlay bands off', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('basic')!, {});
    // skewtOverlays is present (empty array → clean slate), every band off
    expect(view.skewtOverlays).toBeDefined();
    for (const id of SKEWT_OVERLAY_IDS) expect(view.skewtOverlays![id]).toBe(false);
    // no side-panel directive — basic leaves the user's choice
    expect(view.skewtSidePanel).toBeUndefined();
  });

  it('interpretation text is non-empty and falls back to caption when absent', () => {
    for (const p of getAdvisoryPresets()) {
      expect(advisoryPresetInterpretation(p).length).toBeGreaterThan(0);
    }
    // a preset with no interpretation literal falls back to its caption
    const stub = { id: 'x', label: 'X', caption: 'fallback caption' };
    expect(advisoryPresetInterpretation(stub)).toBe('fallback caption');
  });
});


describe('Observed focus and strict focuses (#1139)', () => {
  const OBSERVED_IDS = getAllLayers().filter((l) => l.group === 'conditions').map((l) => l.id);
  // The background a focus leaves alone: terrain, cruise line, night shading
  // (and the advisory scrim, driven by its own state).
  const BACKGROUND_GROUPS = new Set(['terrain', 'reference', 'sun', 'highlight']);

  it('Observed turns on every layer of the conditions group, model clouds and 0 °C', () => {
    expect(OBSERVED_IDS.sort()).toEqual(
      ['current-conditions', 'observed-radar', 'observed-surface', 'observed-tops']);
    const view = resolveAdvisoryPreset(getAdvisoryPreset('observed')!, { clouds: 'nwp' }, 'soft');
    const on = Object.entries(view.enabledLayers!).filter(([, v]) => v).map(([k]) => k).sort();
    expect(on).toEqual([...OBSERVED_IDS, 'cruise-altitude', 'freezing-level', 'soft-nwp-cloud-bands'].sort());
  });

  it('Observed leaves the Skew-T and the route map alone', () => {
    const view = resolveAdvisoryPreset(getAdvisoryPreset('observed')!, {});
    expect(view.skewtOverlays).toBeUndefined();
    expect(view.skewtSidePanel).toBeUndefined();
    expect(view.map).toBeUndefined();
  });

  it('every focus turns off every layer it does not list (background aside)', () => {
    for (const p of getAdvisoryPresets()) {
      const view = resolveAdvisoryPreset(p, {});
      for (const l of getAllLayers()) {
        if (BACKGROUND_GROUPS.has(l.group)) continue;
        expect(l.id in view.enabledLayers!, `focus ${p.id} leaves ${l.id} (${l.group}) as it was`).toBe(true);
      }
    }
    for (const g of RESET_GROUPS) expect(BACKGROUND_GROUPS.has(g)).toBe(false);
  });

  it('Observed then Icing leaves no observed layer on', () => {
    const observed = resolveAdvisoryPreset(getAdvisoryPreset('observed')!, {}).enabledLayers!;
    const icing = resolveAdvisoryPreset(getAdvisoryPreset('icing')!, {}).enabledLayers!;
    const merged = { ...observed, ...icing };  // the store merges over the current map
    for (const id of OBSERVED_IDS) expect(merged[id], id).toBe(false);
  });

  it('the route graph per focus matches the agreed table', () => {
    const table = Object.fromEntries(getAdvisoryPresets().map((p) => [p.id, p.routeGraph]));
    expect(table).toEqual({
      basic: { left: 'headwind', right: 'precipitation' },
      icing: { left: 'temperature', right: 'ceiling-nwp' },
      clouds: { left: 'cloud-cover', right: 'ceiling-nwp' },
      convective: { left: 'cape', right: 'precipitation' },
      turbulence: { left: 'headwind', right: 'crosswind' },
      vfr: { left: 'precipitation', right: 'ceiling-nwp' },
      ifr: { left: 'cape', right: 'ceiling-nwp' },
      observed: { left: 'observed-rain-rate', right: 'observed-flash-rate' },
    });
  });

  it('en-route precip has no graph override any more: it gets VFR as is', () => {
    expect(ADVISORY_OVERRIDES.enroute_precip).toBeUndefined();
    expect(getPresetForAdvisory('enroute_precip')!.routeGraph).toEqual(ADVISORY_PRESETS.vfr.routeGraph);
  });

  it('Observed is listed only when one of its layers has data', () => {
    const none = new Set(OBSERVED_IDS);
    expect(hasObservedData(none)).toBe(false);
    expect(getListedAdvisoryPresets(none).map((p) => p.id)).not.toContain('observed');
    const onlyRadar = new Set(OBSERVED_IDS.filter((id) => id !== 'observed-radar'));
    expect(hasObservedData(onlyRadar)).toBe(true);
    expect(getListedAdvisoryPresets(onlyRadar).map((p) => p.id)).toContain('observed');
    expect(getListedAdvisoryPresets().map((p) => p.id)).toContain('observed');
  });
});
