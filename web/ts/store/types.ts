/** Shared TypeScript types matching the API response models. */

export interface AircraftInfo {
  id: number;
  icao_type: string;
  type_name: string;
  tail_number: string | null;
  nickname: string | null;
}

/** One named advisory concern for the flights-list summary chips. */
export interface AdvisoryChip {
  status: 'RED' | 'AMBER';
  name: string;
}

/** Compact per-flight advisory breakdown denormalized onto the latest pack. */
export interface AdvisorySummary {
  red: number;
  amber: number;
  top: AdvisoryChip[];
}

/** Summary of a flight's latest briefing pack, inlined in /flights responses.
 *  Carries everything the flights-list card and the debrief form need, so the
 *  page renders without per-flight /packs/latest round-trips. */
export interface BriefingStatusInfo {
  assessment: string | null;
  assessment_reason: string | null;
  // Long-range early outlook (beyond the GRIB horizon): TRENDING_SETTLED /
  // MIXED_SIGNALS / TRENDING_UNSETTLED. Mutually exclusive with assessment —
  // the card shows a soft outlook badge instead of the traffic light.
  outlook?: string | null;
  outlook_reason?: string | null;
  has_digest: boolean;
  days_out: number | null;
  fetch_timestamp: string | null;
  has_advisories: boolean;
  // Compact RED/AMBER breakdown + top named categories for the card chips.
  // null for old packs (pre-#276 or not yet refreshed).
  advisory_summary?: AdvisorySummary | null;
  // True when this flight has a notify-qualifying briefing update the viewer
  // hasn't opened yet (same predicate as the app-icon badge). Drives the
  // flight-card red "unseen" dot. Absent on older servers → treated as false.
  unseen?: boolean;
}

/** Weather-coverage status for a flight saved beyond the forecast horizon.
 *  Present on {@link FlightResponse.coverage} only while no model reaches the
 *  flight date yet. */
export interface CoveragePending {
  available_date: string;            // ISO date — first (early-outlook) briefing appears
  full_briefing_date?: string | null; // ISO date — full GRIB briefing, if resolved
  days_until_available: number;      // whole days from today until available_date
}

export interface FlightResponse {
  id: string;
  user_id: string;
  profile_id: number | null;
  aircraft_id: number | null;
  aircraft: AircraftInfo | null;
  route_name: string;
  // Pilot's free-text description (#587). Owner-only; null when none given
  // and always null on a subscriber's view.
  description?: string | null;
  waypoints: string[];
  departure_time: string;
  alt_departure_time: string | null;
  // Timing-scenario Flexibility mode (what the scenario job grades).
  // 'alternate' uses alt_departure_time; day modes scan a daylight window.
  flexibility: 'none' | 'alternate' | 'same_day' | 'prev_day' | 'next_day';
  target_date: string;        // backward compat (computed from departure_time)
  target_time_utc: number;    // backward compat (computed from departure_time)
  cruise_altitude_ft: number;
  flight_ceiling_ft: number;
  flight_duration_hours: number;
  private: boolean;
  auto_refresh: boolean;
  auto_refresh_hour: number | null;
  // Per-flight briefing-notification override: follow the account setting
  // ('default'), always notify ('notify'), or never ('mute').
  notify_override: 'default' | 'notify' | 'mute';
  created_at: string;
  latest_briefing?: BriefingStatusInfo | null;
  // Present only when the flight is saved beyond the forecast horizon (no
  // model data yet). Drives the pending "available dd/mm" list chip and the
  // pending-coverage summary card. Null/absent once the flight is in range.
  coverage?: CoveragePending | null;
  role: 'owner' | 'subscriber';
  owner_display_name: string | null;
  is_subscribed: boolean;
  debrief?: DebriefResponse | null;
  /** #1023: the debrief report was built at window close (owner only). */
  debrief_ready?: boolean;
  /** #1023: questions the report asks that are still unanswered. */
  questions_open?: number;
  section?: 'future' | 'recent' | 'past';
  // Original Field-15 input the pilot typed, when captured. Null for
  // iOS/MCP-created flights and for flights created before raw_route
  // existed. The detail view shows it under "Original" when present.
  raw_route?: string | null;
  /** #1106: level changes along the route, from WPT/N0120F150 groups in
   *  raw_route. Empty for a single-level flight; an altitude edit clears it. */
  level_changes?: { waypoint: string; level_ft: number }[];
  parser_version?: string | null;
  // Short share token for /s/{code}. May be omitted on legacy rows that
  // didn't get backfilled — the share helpers then fall back to the
  // long ?id= URL.
  share_code?: string | null;
  // Trip membership (#602). Null/absent for an ungrouped flight. Carries the
  // position and total so the list can group and render "leg 2 of 3" without
  // a second request.
  trip?: TripLegRef | null;
}

/** The `trip` block embedded on a member flight's FlightResponse. */
export interface TripLegRef {
  id: string;
  name: string;
  position: number;  // 1-based, in departure-time order
  total: number;
  /** The *trip's* auto-refresh switch — for a member leg it is the trip that
   *  decides whether to refresh at all. The per-leg hour stays the leg's. */
  auto_refresh: boolean;
}

/** One leg as the trip view renders it (server-computed, never persisted). */
export interface TripLeg {
  flight_id: string;
  label: string;              // "EGTF → LSGS"
  origin: string | null;
  destination: string | null;
  departure_time: string;
  duration_hours: number;
  state: 'flown' | 'cancelled' | 'remaining';
  grade_kind: 'assessment' | 'outlook' | 'pending_coverage' | 'needs_briefing' | 'unavailable';
  assessment: string | null;
  assessment_reason: string | null;
  outlook: string | null;
  outlook_reason: string | null;
  days_out: number | null;
  advisory_summary: AdvisorySummary | null;
  fetch_timestamp: string | null;
  gap_hours_before: number | null;
  same_sortie_as_previous: boolean;
}

export interface TripContinuityWarning {
  after_flight_id: string;
  before_flight_id: string;
  arrives: string;
  departs: string;
}

/**
 * The deterministic trip picture. Two aggregations, never one: `chain_status`
 * is the worst traffic light among *gradeable remaining* legs, and
 * `decision_ripeness_days` is how far out the leg that decides the trip is.
 * There is deliberately no colour for the trip as a whole.
 */
export interface TripSummary {
  trip_id: string;
  name: string;
  legs: TripLeg[];
  total_legs: number;
  remaining_legs: number;
  chain_status: string | null;
  binding_leg_id: string | null;
  binding_basis: 'assessment' | 'outlook' | null;
  beyond_horizon_leg_ids: string[];
  pending_coverage_leg_ids: string[];
  needs_briefing_leg_ids: string[];
  /** Briefed, but the pack came back ungradeable. Distinct from "not briefed
   *  yet" — one says wait, the other says the data could not be assessed. */
  unavailable_leg_ids: string[];
  decision_ripeness_days: number | null;
  decidable_from: string | null;
  is_round_trip: boolean;
  chain_label: string;
  continuity_warnings: TripContinuityWarning[];
  headline: string;
}

export interface TripRefreshStatus {
  trip_id: string;
  refresh_id: string | null;
  active: boolean;
  total: number;
  completed: number;
  current_flight_id: string | null;
  results: Record<string, string>;
  message: string;
  /** When the last run closed. The results outlive the run, so this is what
   *  lets the page drop a finished run's readout once a leg is refreshed on
   *  its own (`helpers/trip-leg-refresh.ts::tripRunMessage`). */
  finished_at?: string | null;
}

export interface TripResponse {
  id: string;
  user_id: string;
  /** The pilot's own name; '' until they give it one (#728). Title with
   *  `helpers/trip-heading.ts::tripHeading`, not this field directly. */
  name: string;
  /** `name`, else the derived "chain, date span". Never empty. */
  display_name: string;
  notes: string | null;
  auto_refresh: boolean;
  auto_refresh_hour: number | null;
  notify_override: 'default' | 'notify' | 'mute';
  created_at: string;
  flight_ids: string[];
  summary: TripSummary;
  ai_summary: string | null;
  ai_summary_at: string | null;
  ai_summary_stale: boolean;
  refresh: TripRefreshStatus | null;
  /** Who is asking. `viewer` opened a share link: read-only, and every owner
   *  control (refresh, rename, delete, unlink) must be left off the page.
   *
   *  Narrow the *positive* case when reading this (`=== 'owner'`), never the
   *  negative (`!== 'viewer'`): the union is what today's server sends, not a
   *  runtime guarantee, so a role added later must not be mistaken for owner. */
  role: 'owner' | 'viewer';
  /** Viewer only, and only when the owner has set one. */
  owner_display_name: string | null;
  /** Owner only: the `/t/{code}` token behind the Share button. */
  share_code: string | null;
  /** Viewer only: every leg is already in their own list. */
  is_subscribed: boolean;
  /** Owner only: whether the link resolves today. False when a leg is private. */
  is_shareable: boolean;
}

export type DebriefDecision = 'cancelled' | 'flown' | 'monitoring';
export type ConditionTagId = 'IMC' | 'ICE' | 'WIND' | 'TS' | 'TURB' | 'FRZ' | 'VIS' | 'OPS';
export type OutcomeValue = 'consistent' | 'better' | 'worse';

export interface DebriefResponse {
  flight_id: string;
  decision: DebriefDecision;
  reasons: ConditionTagId[];
  outcomes: Partial<Record<ConditionTagId, OutcomeValue>>;
  note: string | null;
  /** #1023: 'questions' = flown outcomes derived from the report's answers;
   *  'legacy' = the old 8-category form. Absent on older servers. */
  form?: 'questions' | 'legacy' | null;
  created_at: string;
  updated_at: string;
}

// --- Debrief report (#1023 server, #1024 UI) -----------------------------
// Everything below is drawn as served: the wording (headline, lines, question
// text, option labels) is the server's. Shapes: src/weatherbrief/debriefs/report.py.

export type DebriefQuestionKind = 'icing' | 'cloud' | 'turbulence' | 'showers';

export interface DebriefQuestionOption {
  id: string;
  label: string;
}

/** A stored answer (storage/debriefs.py `_answer_dict`). */
export interface DebriefAnswer {
  kind: DebriefQuestionKind | string;
  answer: string;
  avoided: boolean;
  note: string | null;
  answered_at: string;
  rules_version: string;
}

export interface DebriefQuestion {
  id: string;
  kind: DebriefQuestionKind | string;
  text: string;
  options: DebriefQuestionOption[];
  /** Whether "I changed level or route to stay out of it" is offered. */
  avoidable: boolean;
  at?: string | null;
  flown_ft?: number | null;
  flown_source?: string | null;
  answer: DebriefAnswer | null;
}

export interface DebriefSummaryLine {
  kind: string;
  text: string;
}

export interface DebriefReport {
  v: string;
  flight_id: string;
  status: string;
  message?: string | null;
  cancelled: boolean;
  departed_at?: string | null;
  arrival_at?: string | null;
  summary: {
    headline: string;
    differs_from_forecast: boolean;
    text: string;
    lines: DebriefSummaryLine[];
  } | null;
  questions: DebriefQuestion[];
  orphan_answers?: Record<string, DebriefAnswer>;
}

export interface DebriefStatsCategory {
  queried_count: number;
  consistent: number;
  better: number;
  worse: number;
}

export interface DebriefStats {
  window_days: number;
  total_flights_in_window: number;
  flown_count: number;
  cancelled_count: number;
  monitoring_count: number;
  pending_debrief_count: number;
  cancellation_reasons: Partial<Record<ConditionTagId, number>>;
  category_accuracy: Partial<Record<ConditionTagId, DebriefStatsCategory>>;
}

export interface CreateFlightRequest {
  route_name?: string;
  /** Free-text description (#587); blank is stored as null. */
  description?: string;
  waypoints: string[];
  departure_time: string;     // ISO 8601 datetime with timezone
  cruise_altitude_ft?: number;
  flight_ceiling_ft?: number;
  flight_duration_hours?: number;
  profile_id?: number;
  aircraft_id?: number;
  // Timing-scenario Flexibility. 'alternate' is set post-create via PATCH
  // (needs an alt time), so create only offers the scan modes.
  flexibility?: 'none' | 'same_day' | 'prev_day' | 'next_day';
  // Original Field-15 input. Present from web Save flows where the
  // pilot typed something like "EGTK DCT LFPB DCT LSGS" and the
  // interpret popup confirmed the resolved waypoints. Omitted from
  // iOS/MCP clients (which only know the resolved list).
  raw_route?: string;
  /** Trip membership, opt-in (#602). Duplicate deliberately does NOT inherit
   *  the source flight's trip; the edit panel's un-ticked "Keep in trip"
   *  checkbox is what sets this. */
  trip_id?: string;
}

export interface ModelStatus {
  source: string;
  pack_init: number | null;
  latest_available: number;
  next_expected: string;
  published_at?: string | null;
  state: "current" | "stale" | "awaiting" | "delayed";
  // True when this source's latest run reaches the flight horizon.
  covers_horizon?: boolean;
}

export interface ModelSourceDetail {
  model: string;
  source: string;
  provider: string;
  role: "primary" | "base";
  init: number;
  published_at?: string | null;
  next_expected: string;
  state: "current" | "stale" | "awaiting" | "delayed";
}

/** Outcome of the tiered refresh gate — what pressing refresh will do. */
export interface RefreshDecision {
  mode: "full" | "realtime" | "none";
  reason: string;
  needed: number;
  n_eligible: number;
  n_updated: number;
  days_out: number;
  eta_useful?: string | null;
  pending_models?: string[];
}

export interface DataStatus {
  fresh: boolean;
  stale_models: string[];
  model_init_times: Record<string, number>;
  next_expected_update: string | null;
  next_expected_model: string | null;
  marker_health?: "ok" | "suspect";
  models?: Record<string, ModelStatus>;
  sources?: ModelSourceDetail[];
  // What pressing the refresh button will actually do at the current lead
  // time. Present on GET /packs/freshness and the gated refresh complete;
  // absent from contexts without a flight.
  refresh_decision?: RefreshDecision | null;
}

/**
 * One structured event from the briefing pipeline — wire-safe shape
 * that mirrors the backend's `DiagnosticPublic`, NOT the full Python
 * `Diagnostic`.
 *
 * `level` and `message` are user-facing (rendered in the freshness
 * banner). The other fields are structured context. Pydantic serialises
 * absent optional fields as `null`, so consumers should treat
 * `value == null` as "not set" rather than checking `=== undefined`.
 * Legacy DB rows (pre-typed model) only carry `{level, message}`.
 *
 * `detail` (stack traces, file paths) and `request_id` (Anthropic
 * correlation id) are deliberately absent — `PackMetaResponse` strips
 * them at the API boundary via `Diagnostic.to_public()`. If you ever
 * need them client-side, that's a separate authenticated admin
 * endpoint, not this one.
 */
export type DiagnosticLevel = 'info' | 'warn' | 'error';

export interface Diagnostic {
  level: DiagnosticLevel;
  message: string;
  stage?: string | null;
  code?: string | null;
  error_id?: string | null;
  occurred_at?: string | null;
}

export interface PackMeta {
  flight_id: string;
  fetch_timestamp: string;
  days_out: number;
  has_gramet: boolean;
  has_skewt: boolean;
  has_digest: boolean;
  // False when the profile had the AI summary toggled off for this pack — the
  // UI shows "AI summary off" + a Generate button instead of a spinner.
  // Defaults true (legacy packs / older backends omit it).
  llm_digest_requested?: boolean;
  has_advisories?: boolean;
  has_alt_advisories?: boolean;
  assessment: string | null;
  assessment_reason: string | null;
  // Long-range outlook (beyond the GRIB horizon), shown instead of the
  // traffic-light assessment: TRENDING_SETTLED / MIXED_SIGNALS / TRENDING_UNSETTLED.
  // Mutually exclusive with assessment.
  outlook?: string | null;
  outlook_reason?: string | null;
  alt_assessment?: string | null;
  alt_assessment_reason?: string | null;
  model_init_times?: Record<string, number>;
  grib_init_times?: Record<string, number>;
  models_skipped_region?: string[];
  diagnostics?: Diagnostic[];
  data_status?: DataStatus | null;
  dwd_charts_run_cycle?: string | null;
  dwd_charts_default_id?: string | null;
  dwd_charts_in_coverage?: boolean;
  dwd_charts_within_horizon?: boolean;
  // Per forecast chart id: the ICON run it was drawn from and its valid time
  // (ISO 8601 Z), read off the chart. Absent/empty for older cached cycles.
  dwd_charts_times?: Record<
    string,
    { init_time: string; lead_h: number; valid_time: string; time_source: string }
  >;
  metoffice_charts_run_cycle?: string | null;
  metoffice_charts_default_id?: string | null;
  metoffice_charts_in_coverage?: boolean;
  metoffice_charts_within_horizon?: boolean;
  metoffice_charts_public?: boolean;
  // Météo-France TEMSI. A (zone, validity) list rather than a run cycle plus
  // offsets: AEROWEB keys charts by absolute valid time, so the picker offers
  // pairs ("France 15Z", "EUROC 18Z"). Nearest-to-ETD first; ids are
  // `zone|run_cycle`. Empty is the normal case for a briefing built more than
  // a few hours out — TEMSI only runs ~3h ahead.
  meteofrance_charts_options?: Array<{ zone: string; run_cycle: string }>;
  meteofrance_charts_default_id?: string | null;
  meteofrance_charts_in_coverage?: boolean;
  meteofrance_charts_within_horizon?: boolean;
  /** Newest live-layer update (#637). Non-null only on the pack that owns the
   *  live layer (the latest pack). A realtime refresh does not change
   *  fetch_timestamp, so compare this to detect new observations. */
  live_updated_at?: string | null;
  /** #815: moves when a highlight lands after its tick's commit, which leaves
   *  `live_updated_at` alone. Compare it too, or that highlight never shows. */
  highlight_updated_at?: string | null;
}

export interface ModelDivergence {
  variable: string;
  model_values: Record<string, number>;
  mean: number;
  spread: number;
  agreement: 'good' | 'moderate' | 'poor';
}

export type IcingRisk = 'none' | 'light' | 'moderate' | 'severe';
export type IcingType = 'none' | 'rime' | 'mixed' | 'clear';
export type CloudCoverage = 'sct' | 'bkn' | 'ovc';
export type ConvectiveRisk = 'none' | 'marginal' | 'low' | 'moderate' | 'high' | 'extreme';
export type VerticalMotionClass = 'quiescent' | 'synoptic_ascent' | 'synoptic_subsidence' | 'convective' | 'oscillating' | 'unavailable';
export type CATRiskLevel = 'none' | 'light' | 'moderate' | 'severe';

export interface ThermodynamicIndices {
  lcl_altitude_ft: number | null;
  lfc_altitude_ft: number | null;
  el_altitude_ft: number | null;
  cape_surface_jkg: number | null;
  cin_surface_jkg: number | null;
  lifted_index: number | null;
  k_index: number | null;
  total_totals: number | null;
  precipitable_water_mm: number | null;
  freezing_level_ft: number | null;
  minus10c_level_ft: number | null;
  minus20c_level_ft: number | null;
  bulk_shear_0_6km_kt: number | null;
  bulk_shear_0_1km_kt: number | null;
  sounding_ceiling_ft: number | null;
  nwp_ceiling_ft: number | null;
  nwp_cape_jkg: number | null;
  nwp_cape_type: string | null;
  nwp_cin_jkg: number | null;
  nwp_lifted_index: number | null;
  nwp_freezing_level_ft: number | null;
  cape_raw_vs_calc_divergent: boolean | null;
}

export interface EnhancedCloudLayer {
  base_ft: number;
  top_ft: number;
  thickness_ft: number | null;
  mean_temperature_c: number | null;
  coverage: CloudCoverage;
  mean_dewpoint_depression_c: number | null;
  mean_cloud_cover_pct: number | null;
  source: string;
}

export interface IcingZone {
  base_ft: number;
  top_ft: number;
  risk: IcingRisk;
  icing_type: IcingType;
  sld_risk: boolean;
  mean_temperature_c: number | null;
  mean_wet_bulb_c: number | null;
  mean_rh_pct: number | null;
  mean_icing_index: number | null;
}

export interface SfipZone {
  base_ft: number;
  top_ft: number;
  risk: IcingRisk;
  icing_type: IcingType;
  mean_sfip_100: number | null;
  mean_temperature_c: number | null;
  mean_rh_pct: number | null;
  variant: string;  // "full" or "proxy"
}

export interface SldZone {
  base_ft: number;
  top_ft: number;
  risk: IcingRisk;
  mechanism: string;  // "warm_nose" or "coalescence"
  mean_temperature_c: number | null;
}

export interface ConvectiveAssessment {
  risk_level: ConvectiveRisk;
  cape_jkg: number | null;
  cin_jkg: number | null;
  lcl_altitude_ft: number | null;
  lfc_altitude_ft: number | null;
  el_altitude_ft: number | null;
  bulk_shear_0_6km_kt: number | null;
  lifted_index: number | null;
  k_index: number | null;
  total_totals: number | null;
  severe_modifiers: string[];
  base_ft: number | null;
  top_ft: number | null;
  cover_pct: number | null;
  convective_precip_mm_h: number | null;
  method: string;
}

export interface CATRiskLayer {
  base_ft: number;
  top_ft: number;
  base_pressure_hpa: number | null;
  top_pressure_hpa: number | null;
  richardson_number: number | null;
  risk: CATRiskLevel;
  /** Layer lies wholly inside the boundary layer (#533) — a SEVERE one is
   *  graded by route percentage rather than forcing RED on its own. */
  boundary_layer?: boolean;
}

export interface VerticalMotionAssessment {
  classification: VerticalMotionClass;
  max_omega_pa_s: number | null;
  max_w_fpm: number | null;
  max_w_level_ft: number | null;
  cat_risk_layers: CATRiskLayer[];
  e_shear_layers: CATRiskLayer[];
  convective_contamination: boolean;
  /** Top of the surface well-mixed layer, when detected (#533). CAT layers
   *  below it are suppressed as boundary-layer roughness, not KH shear. */
  mixed_layer_top_ft?: number | null;
  /** Which detector produced `mixed_layer_top_ft` (#540): "model" = the
   *  model's own diagnosed PBL height (ECMWF `blh`), "derived" = the θv
   *  parcel walk. The two disagree by thousands of feet on stable profiles,
   *  where the walk is blind. Absent on older packs. */
  mixed_layer_top_source?: string | null;
  /** The model's own ground in the column's height datum (#541), from its
   *  surface pressure. The AGL datum for `boundary_layer`, and the cut below
   *  which levels are sub-surface extrapolation. Absent on older packs. */
  model_surface_altitude_ft?: number | null;
}

export interface InversionLayer {
  base_ft: number;
  top_ft: number;
  base_pressure_hpa: number | null;
  top_pressure_hpa: number | null;
  strength_c: number;
  base_temperature_c: number | null;
  top_temperature_c: number | null;
  surface_based: boolean;
}

export interface NWPCloudLayerDiag {
  cover_pct: number | null;
  base_ft: number | null;
  top_ft: number | null;
  top_temp_c: number | null;
}

export interface NWPCloudDiagnostics {
  low: NWPCloudLayerDiag;
  mid: NWPCloudLayerDiag;
  high: NWPCloudLayerDiag;
  convective_cover_pct: number | null;
  convective_base_ft: number | null;
  convective_top_ft: number | null;
  total_cover_pct: number | null;
  boundary_cover_pct: number | null;
  ceiling_ft: number | null;
}

export interface SoundingAnalysis {
  indices: ThermodynamicIndices | null;
  cloud_layers: EnhancedCloudLayer[];
  nwp_cloud_layers: EnhancedCloudLayer[] | null;
  icing_zones: IcingZone[];
  icing_ogimet_nwp_zones: IcingZone[];
  sfip_zones: SfipZone[];
  ieng_icing_zones?: IcingZone[];
  sld_zones?: SldZone[];
  inversion_layers: InversionLayer[];
  convective: ConvectiveAssessment | null;
  convective_nwp: ConvectiveAssessment | null;
  vertical_motion: VerticalMotionAssessment | null;
  cloud_cover_low_pct: number | null;
  cloud_cover_mid_pct: number | null;
  cloud_cover_high_pct: number | null;
  // Surface fields used for surface-obscuration cross-section layer.
  // Optional for backward-compat with snapshots taken before these
  // fields were added to SoundingAnalysis.
  visibility_m?: number | null;
  temperature_2m_c?: number | null;
  dewpoint_2m_c?: number | null;
  nwp_cloud_diagnostics: NWPCloudDiagnostics | null;
}

export interface VerticalRegime {
  floor_ft: number;
  ceiling_ft: number;
  in_cloud: boolean;
  icing_risk: IcingRisk;
  icing_type: IcingType;
  inversion: boolean;
  cloud_cover_pct: number | null;
  cat_risk: string | null;
  strong_vertical_motion: boolean;
  label: string;
  // Cloud diagnostics
  cloud_coverage: string | null;
  mean_temperature_c: number | null;
  mean_dewpoint_depression_c: number | null;
  // Icing diagnostics
  sld_risk: boolean;
  mean_wet_bulb_c: number | null;
  mean_rh_pct: number | null;
  mean_icing_index: number | null;
  // Inversion diagnostics
  inversion_strength_c: number | null;
  inversion_surface_based: boolean;
}

export interface AltitudeAdvisory {
  advisory_type: string;
  altitude_ft: number | null;
  feasible: boolean;
  reason: string;
  per_model_ft: Record<string, number | null>;
}

export interface AltitudeAdvisories {
  regimes: Record<string, VerticalRegime[]>;
  advisories: AltitudeAdvisory[];
  cruise_in_icing: boolean;
  cruise_icing_risk: IcingRisk;
}

export interface WaypointAnalysis {
  waypoint: { icao: string; name: string };
  sounding: Record<string, SoundingAnalysis>;
  altitude_advisories: AltitudeAdvisories | null;
  model_divergence: ModelDivergence[];
}

export interface WeatherDigest {
  // Short-range (within GRIB horizon) fields. Optional because a long-range
  // digest carries `outlook`/`outlook_reason` instead (the two shapes are
  // distinguished by the presence of `outlook`).
  assessment?: 'GREEN' | 'AMBER' | 'RED';
  assessment_reason?: string;
  specific_concerns?: string;
  // Long-range (beyond GRIB horizon) outlook fields.
  outlook?: 'TRENDING_SETTLED' | 'TRENDING_UNSETTLED' | 'MIXED_SIGNALS';
  outlook_reason?: string;
  // Shared fields (present in both regimes).
  synoptic: string;
  trend: string;
  watch_items: string;
  model_agreement?: string;
  // Profile tracking: which profile was active when digest was generated
  profile_id?: number | null;
  profile_name?: string | null;
  // Legacy fields (may be present in older digests)
  winds?: string;
  cloud_visibility?: string;
  precipitation_convection?: string;
  icing?: string;
}

/** One cloud group of a METAR's observed part (#1139). */
export interface MetarCloudLayer {
  amount: 'FEW' | 'SCT' | 'BKN' | 'OVC' | 'VV' | string;
  /** Above the aerodrome; null for a "///" height. */
  base_ft: number | null;
  type: string | null;
}

export interface AirportObservation {
  icao: string;
  name: string | null;
  distance_from_route_nm: number;
  enroute_distance_nm: number | null;
  nearest_waypoint_icao: string;
  metar_raw: string | null;
  metar_time: string | null;
  metar_flight_category: string | null;
  metar_ceiling_ft: number | null;
  metar_visibility_m: number | null;
  metar_wind_dir: number | null;
  metar_wind_speed_kt: number | null;
  metar_wind_gust_kt: number | null;
  metar_weather: string[];
  metar_temperature_c: number | null;
  metar_dewpoint_c: number | null;
  metar_qnh: number | null;
  taf_raw: string | null;
  // Validity of the TAF and whether it contains the ETA (#610). False keeps
  // the raw text but leaves every at-ETA field empty; absent on older packs.
  taf_valid_from?: string | null;
  taf_valid_to?: string | null;
  taf_valid_at_eta?: boolean | null;
  /** Worse of the prevailing and temporary categories at ETA. */
  taf_flight_category_at_eta: string | null;
  taf_trend_type: string | null;
  taf_prevailing_category_at_eta?: string | null;
  /** Worst TEMPO/PROB group at ETA, set only when worse than prevailing. */
  taf_temporary_category_at_eta?: string | null;
  taf_temporary_type?: string | null;
  /** TS, FG, FZ*, SN, GR… and CB/TCU at ETA. */
  taf_significant_weather?: string[];
  taf_wind_dir: number | null;
  taf_wind_speed_kt: number | null;
  taf_wind_gust_kt: number | null;
  taf_applicable_lines: number[];
  metar_wind_advisory: string | null;
  metar_best_runway_id: string | null;
  metar_crosswind_kt: number | null;
  metar_headwind_kt: number | null;
  taf_wind_advisory: string | null;
  taf_best_runway_id: string | null;
  taf_crosswind_kt: number | null;
  taf_headwind_kt: number | null;
  has_metar: boolean;
  has_taf: boolean;
  eta_hour_offset: number | null;
  /** #637 — "METAR" or "SPECI"; absent on older packs. */
  metar_report_type?: string | null;
  metar_previous_flight_category?: string | null;
  metar_previous_time?: string | null;
  taf_issue_time?: string | null;
  /** #758 — the METAR / TAF-at-ETA dddVddd range; absent on older packs. */
  metar_wind_variable_from?: number | null;
  metar_wind_variable_to?: number | null;
  taf_wind_variable_from?: number | null;
  taf_wind_variable_to?: number | null;
  /** #758 — runways and the winds on them, for the runway + wind widget.
   *  Absent on older packs; null when the airport has no runway data. */
  runway_wind?: RunwayWindPicture | null;
  /** #767 — a nearby station standing in for a field with no METAR / no TAF
   *  of its own. The station's report stays on its own row. Absent on older
   *  packs; null when the field reports itself. */
  metar_proxy?: ObsProxy | null;
  taf_proxy?: ObsProxy | null;
  /** #767 — server-built gray line for a proxied field ("using EGLL as proxy ·
   *  8 NM NE"); null otherwise. */
  proxy_caption?: string | null;
  /** #776 — the caption named for its field ("EGTF: using EGLL as proxy ·
   *  8 NM NE"), for the line above the observations table. Absent on packs
   *  written before #776; null when the field reports itself. */
  proxy_line?: string | null;
  // --- #880: the airport card's readings, all server-computed. Absent on
  // older servers; the card leaves a missing one out rather than derive it.
  /** The TAF hour by hour: the card's strip. Empty without a TAF. */
  taf_hours?: TafHour[];
  /** "better" / "worse" against `metar_previous_flight_category`. */
  metar_trend?: 'better' | 'worse' | null;
  /** The dot on the four equal bands LIFR | IFR | MVFR | VFR, 0..1. */
  metar_ceiling_meter?: number | null;
  metar_visibility_meter?: number | null;
  /** "BKN 1,200 ft", "CAVOK", "VV 100 ft". */
  metar_sky_text?: string | null;
  /** The METAR's cloud layers in report order (#1139): FEW/SCT/BKN/OVC and VV,
   *  bases above the aerodrome. [] = no cloud reported; null/absent = no METAR,
   *  unparseable, or a pack built before the field. */
  metar_cloud_layers?: MetarCloudLayer[] | null;
  /** True → sun icon, false → cloud icon. */
  metar_cavok?: boolean;
  /** "10 km+", "6 km", "800 m". */
  metar_visibility_text?: string | null;
  /** "290/15G25", "VRB 03", "Calm". */
  metar_wind_short?: string | null;
  metar_weather_words?: WeatherWord[];
  /** The METAR wind's crosswind on its best runway end; null on `/live/at`. */
  metar_crosswind?: CrosswindReading | null;
}

/** One TAF hour (#880, `models/observations.py::TafHour`). */
export interface TafHour {
  /** The hour's start. */
  time: string;
  prevailing_category: string | null;
  /** The worst TEMPO/PROB group, only when worse than prevailing. */
  temporary_category?: string | null;
  temporary_type?: string | null;
  /** The ETA hour (the ETD's for the departure): outlined. */
  is_eta: boolean;
}

/** A METAR present-weather group in words (#880). */
export interface WeatherWord {
  code: string;
  text: string;
  /** thunder, hail, snow, freezing, showers, rain, drizzle, fog, mist, haze,
   *  smoke, dust, squall, funnel, other. */
  icon: string;
}

/** The crosswind on the best runway end (#880). */
export interface CrosswindReading {
  runway: string;
  /** Where it comes from: "left" / "right" / "" (down the runway). */
  side: string;
  kt: number;
  gust_kt?: number | null;
  /** "10G16 kt". */
  text: string;
}

/** #767 (server: models/observations.py ObsProxy). */
export interface ObsProxy {
  icao: string;
  distance_nm: number;
  /** True bearing field → station. */
  bearing_deg?: number | null;
  /** Station minus field elevation (ft). */
  elevation_diff_ft?: number | null;
  source?: 'auto' | 'override' | string;
}

// --- Runway + wind picture (#758; server: models/runway_wind.py) -----------
// Everything is TRUE north: runway headings are euro_aip heading_degT and
// METAR/TAF winds are true. Idents are as painted. No magnetic variation is
// applied anywhere, on purpose.

export interface RunwayEndInfo {
  ident: string;
  heading_true: number;
}

export interface RunwayInfo {
  id: string;
  length_ft: number | null;
  surface: string | null;
  hard: boolean | null;
  ends: RunwayEndInfo[];
}

export interface WindSample {
  source: 'metar' | 'taf' | 'model';
  time: string | null;
  /** Null when VRB. Calm keeps the reported 000 — read `calm` first. */
  direction_true: number | null;
  speed_kt: number | null;
  gust_kt: number | null;
  variable: boolean;
  variable_from: number | null;
  variable_to: number | null;
  calm: boolean;
}

export interface EndComponents {
  ident: string;
  /** Negative = tailwind. */
  headwind_kt: number;
  /** Signed, positive = from the right. */
  crosswind_kt: number;
  side: 'left' | 'right' | '';
  gust_headwind_kt: number | null;
  gust_crosswind_kt: number | null;
  /** Worst case over the variable range and the gust. */
  max_crosswind_kt: number;
}

export interface WindAtAirport {
  wind: WindSample;
  ends: EndComponents[];
  /** The METAR/TAF table's best runway and its tier — same picker. */
  best_end: string | null;
  advisory: string | null;
}

export interface RunwayWindPicture {
  icao: string;
  runways: RunwayInfo[];
  winds: WindAtAirport[];
}

export interface ObservationComparison {
  icao: string;
  obs_category: string | null;
  model_category: string | null;
  category_match: string;
  ceiling_delta_ft: number | null;
  visibility_delta_m: number | null;
  wind_speed_delta_kt: number | null;
  model_wind_dir: number | null;
  model_wind_speed_kt: number | null;
  model_wind_gust_kt: number | null;
  model_wind_advisory: string | null;
  model_best_runway_id: string | null;
  model_crosswind_kt: number | null;
  wind_advisory_match: string | null;
  detail: string;
}

export interface RouteObservations {
  corridor_nm: number;
  fetch_time: string;
  airports_found: number;
  airports_with_metar: number;
  airports_with_taf: number;
  airports: AirportObservation[];
  comparisons: ObservationComparison[];
  worst_metar_category: string | null;
  worst_taf_category: string | null;
  has_conflicts: boolean;
  phenomena_along_route: string[];
}

export interface SigmetAlongRoute {
  fir_id: string;
  fir_name: string | null;
  hazard: string | null;
  qualifier: string | null;
  base_ft: number | null;
  top_ft: number | null;
  valid_from: string | null;
  valid_to: string | null;
  direction: string | null;
  speed_kt: number | null;
  raw_text: string;
  matched_firs: string[];
  min_distance_nm: number | null;
  enroute_distance_from_nm: number | null;
  enroute_distance_to_nm: number | null;
  // Polygon outline as [lon, lat] vertices (for a future map/cross-section overlay).
  coords: Array<[number, number]>;
}

export interface RouteSigmets {
  corridor_nm: number;
  fetch_time: string;
  altitude_low_ft: number | null;
  altitude_high_ft: number | null;
  time_window_from: string | null;
  time_window_to: string | null;
  route_firs: string[];
  sigmets: SigmetAlongRoute[];
  /** False: the source did not respond, so `sigmets` is empty because nothing
   *  was checked, not because none are listed (#686, #734). Absent on older packs. */
  fetch_ok?: boolean;
  /** When the source was successfully queried (#686). */
  queried_at?: string[] | null;
  hazards: string[];
  has_severe: boolean;
  count: number;
}

// --- Observed conditions (#574) --------------------------------------------
//
// What a pilot can SEE along the corridor right now — radar, lightning and
// satellite cloud tops — sampled in concentric discs around each route point.
// Phase 1 displays observations only: nothing here carries a verdict and no
// advisory reads it. The cross-check is visual, with the observed-tops layer
// drawn over the NWP cloud bands.
//
// Two invariants the shapes below exist to preserve, and that any consumer
// must respect:
//
//   1. Absence is three-state, per source. `nodata_px` (the sensor does not
//      look here — about half the OPERA grid) is never the same thing as
//      `undetect_px` (it looked and saw nothing). Rendering a `nodata` disc as
//      clear sky is the single worst bug this layer can have, which is what
//      `insufficient_coverage` is for.
//   2. There is no shared timestamp. Each field carries its own frame's
//      `valid_time` and `age_minutes`; a radar composite is a rolling
//      10-minute maximum plus delivery lag, so an echo on screen can be ~15
//      minutes old — about 30 NM of own-ship at 120 kt.

export interface ObservedAttribution {
  producer: string | null;
  license: string | null;
  url: string | null;
  /** Ready-to-render provenance line — use this rather than recomposing. */
  text: string;
}

/** One station × one radius × one field. Cumulative disc, not a ring. */
export interface ObservedAnnulus {
  radius_nm: number;
  total_px: number;
  valid_px: number;
  /** Pixels the sensor does not cover. NOT "nothing there". */
  nodata_px: number;
  /** Pixels the sensor covered and found empty — a real observation. */
  undetect_px: number;
  detected_px: number;
  max_value: number | null;
  mean_value: number | null;
  p90_value: number | null;
  coverage_fraction: number;
  /** `null` when nothing was looked at — deliberately not 0, which reads as clear. */
  detected_fraction: number | null;
  /** True → render "no coverage", never a value and never "clear". */
  insufficient_coverage: boolean;
}

/** Cloud-top disc: adds the histograms a single top-per-pixel value destroys. */
export interface ObservedTopsAnnulus extends ObservedAnnulus {
  /** Pixel counts per coarse FL band. Right for prose ("87% above FL250"),
   *  misleading as geometry — see `fl_fine`. */
  fl_bins: Record<string, number>;
  /** Sparse fine histogram: only non-empty 10-FL bands, keyed by the band's
   *  lower edge in FL ("60" == FL060-070). This is what a renderer should
   *  draw: a bar spanning a coarse bucket claims cloud through air where none
   *  was measured, and erases the gaps between decks. */
  fl_fine: Record<string, number>;
  /** Per-method pixel counts. "0" = no cloud (a positive observation);
   *  "9" = the retrieval's own multi-layer-suspect flag. */
  quality_method: Record<string, number>;
  highest_fl: number | null;
  /** Coldest top in the disc (K) — the deepest convection, not an average. */
  coldest_top_k: number | null;
  /** Effective cloudiness at the highest top, and the disc median (0-1). */
  highest_cloudiness: number | null;
  median_cloudiness: number | null;
  /** Pressure-based FL of the highest top. Coarse (10 FL steps) and can
   *  diverge from the geometric height; secondary, never a replacement. */
  highest_aviation_fl: number | null;
}

/** Lightning disc. No coverage split: the imager sees the whole disc, so an
 *  absence of flashes is an observation rather than a gap. */
export interface ObservedFlashAnnulus {
  radius_nm: number;
  flash_count: number;
  area_km2: number;
  window_minutes: number;
  nearest_flash_nm: number | null;
  latest_flash_time: string | null;
  flashes_per_1000km2_per_min: number | null;
}

export interface ObservedStationRef {
  id: string;
  name: string | null;
  lat: number;
  lon: number;
  enroute_distance_nm: number | null;
  distance_from_route_nm: number | null;
}

export interface ObservedStationSamples<A> {
  station_id: string;
  annuli: A[];
}

interface ObservedFieldMeta {
  source: string;
  quantity: string;
  units: string;
  valid_time: string;
  age_minutes: number;
  /** Width of the product's own accumulation / rolling-maximum window.
   *  0 for an instantaneous retrieval. */
  window_minutes: number;
  attribution: ObservedAttribution;
}

export interface ObservedField extends ObservedFieldMeta {
  stations: Array<ObservedStationSamples<ObservedAnnulus>>;
}

export interface ObservedTopsField extends ObservedFieldMeta {
  stations: Array<ObservedStationSamples<ObservedTopsAnnulus>>;
}

export interface ObservedFlashField extends ObservedFieldMeta {
  stations: Array<ObservedStationSamples<ObservedFlashAnnulus>>;
}

export interface ObservedSourceStatus {
  source: string;
  available: boolean;
  reason: string | null;
  latest_valid_time: string | null;
  /** Share of route stations inside the source's domain; absent on older packs. */
  covered_fraction?: number | null;
}

/** One radar whose sweeps fed the volume profile (#1093). */
export interface ObservedRadarSite {
  id: string;
  name: string;
  lat: number;
  lon: number;
  height_m: number | null;
  newest_scan_time: string | null;
  oldest_scan_time: string | null;
  sweeps: number;
  max_elevation_deg: number | null;
}

/** Observed reflectivity by altitude along the route, from the single-site
 *  radar volumes (#1093). A distance × altitude grid; each column is
 *  run-length encoded bottom up as `[code, count]`, `code` a whole dBZ,
 *  `RADAR_CLEAR` (-127, looked and found nothing) or `RADAR_NOT_SEEN`
 *  (-128, no beam there: never clear air). Built on the server; clients
 *  decode and draw only. */
export interface ObservedRadarProfile {
  valid_time: string;
  oldest_scan_time: string | null;
  age_minutes: number;
  alt_step_ft: number;
  alt_top_ft: number;
  distances_nm: number[];
  columns: Array<Array<[number, number]>>;
  echo_top_dbz: number;
  core_dbz: number;
  echo_top_ft: Array<number | null>;
  echo_top_capped: boolean[];
  core_top_ft: Array<number | null>;
  core_top_capped: boolean[];
  column_age_minutes: Array<number | null>;
  seen_fraction: number;
  radars: ObservedRadarSite[];
  attribution: ObservedAttribution;
}

export interface ObservedConditions {
  computed_at: string;
  corridor_nm: number;
  /** All radii ship together, so the corridor selector is a client-side pick
   *  with no re-fetch. */
  radii_nm: number[];
  stations: ObservedStationRef[];
  reflectivity: ObservedField | null;
  rain_rate: ObservedField | null;
  cloud_tops: ObservedTopsField | null;
  lightning: ObservedFlashField | null;
  /** Deterministic "Observed now" readout — no LLM. */
  summary: string;
  /** Structured form of the readout: one entry per clause, tagged with the
   *  source it came from and the metric-catalog card that explains it. The
   *  clauses are not uniformly shaped ("Radar: heavy echo, peak 44 dBZ…" vs
   *  "Precip rate to 18.0 mm/h (heavy)…"), so never recover the source — or
   *  the intensity, which is on `category` — by parsing the prose. */
  summary_entries: ObservedSummaryEntry[];
  summary_lines: string[];
  sources: ObservedSourceStatus[];
  has_any_field: boolean;
  /** Radar volume profile (#1093): live layer only, absent elsewhere. */
  radar_profile?: ObservedRadarProfile | null;
  radar_profile_reason?: string | null;
}

export interface ObservedSummaryEntry {
  /** lightning | reflectivity | rain_rate | cloud_tops | coverage | unavailable */
  kind: string;
  text: string;
  /** Metric-catalog id for the (i) popup; empty when no card explains it. */
  metric_id: string;
  /** Intensity class this clause reports: light | moderate | heavy |
   *  very_heavy | extreme, on the NWS VIP ladder. Empty on clauses that carry
   *  no intensity (lightning, cloud tops, coverage) and on a detection too
   *  faint for the scale to name. The word is already inside `text`; this is
   *  here so a row can be styled, or the word re-rendered from a locale file,
   *  without parsing prose. It is a class, never a severity — see
   *  `observed/intensity.py`. */
  category: string;
}

/** What got worse since the previous real-time refresh (deterministic, no LLM). */
export interface RefreshDelta {
  worsened: boolean;
  messages: string[];
  computed_at: string | null;
}

/** Combined output of the cheap D-0 real-time refresh: observations + SIGMETs. */
export interface RealtimeRefreshResult {
  observations: RouteObservations;
  sigmets: RouteSigmets | null;
  delta?: RefreshDelta | null;
  /** Re-sampled from locally-held frames, which is why the refresh button
   *  updates the observed panel without any provider fetch. */
  observed?: ObservedConditions | null;
  /** #637 — newest live-layer update and the changes since the briefing. */
  live_updated_at?: string | null;
  changes?: LiveChanges | null;
}

// --- Live observation layer (#637) ------------------------------------------

export type LiveChangeKind =
  | 'metar_category'
  | 'metar_convective'
  | 'metar_weather'
  | 'metar_wind'
  | 'taf_category'
  | 'sigmet_issued'
  | 'sigmet_cancelled'
  | 'lightning'
  | 'radar';

export type LiveChangeSource = 'METAR' | 'SPECI' | 'TAF' | 'SIGMET' | 'LIGHTNING' | 'RADAR';

/** One significant change since the briefing (server-side hysteresis applied). */
export interface LiveChange {
  /** "metar:EGLL" (category) | "conv:EGLL" | "wx:EGLL" | "wind:EGLL" | "taf:EGLL"
   *  | "sigmet:LFFF|3" | "lightning:route" | "radar:route" */
  key: string;
  kind: LiveChangeKind;
  source: LiveChangeSource;
  /** 'updated' (#689): neither, e.g. a plain reissue of a briefed SIGMET. */
  direction: 'worse' | 'better' | 'updated';
  /** alert = what the pilot must not miss (destination/departure weather,
   *  convective weather ahead, a SIGMET on the route); see §36. */
  tier: 'highlight' | 'alert';
  role: 'departure' | 'destination' | 'alternate' | 'route';
  icao: string | null;
  station_id: string | null;
  from_value: string | null;
  to_value: string | null;
  observed_at: string | null;
  enroute_distance_nm: number | null;
  /** Deterministic, language-neutral shorthand, e.g. "EGLL METAR: VFR → IFR". */
  message: string;
  new_alert?: boolean;
  /** Recent history (#669), on `/live` and refresh responses only (never the
   *  snapshot overlay). Display only. */
  trail?: LiveChangeTrail | null;
  /** Only on `recently_cleared` rows: when it left the screen. */
  cleared_at?: string | null;
  /** #682: on a SIGMET reissue row, the SIGMET it replaces ("LFMM T01"). The
   *  key is then "<chain's first SIGMET>+<this SIGMET>". Display only. */
  replaces?: string | null;
  /** #790: where the change sits on the route, when it has a position
   *  (`message` already carries the words). Display only. */
  place?: RoutePlace | null;
}

/** One period a change was on screen; `end` null while it still is. */
export interface LiveTrailSpan {
  start: string;
  end: string | null;
}

/** One METAR/SPECI for a `metar_category` row's strip. */
export interface LiveTrailReport {
  at: string;
  category: string | null;
  report_type: string | null;
}

/** A change's recent history (#669), computed server-side from the flight's
 *  live history (`tasks/live_trail.py`). Grouped by key + direction. */
export interface LiveChangeTrail {
  spans: LiveTrailSpan[];
  /** Times on screen over the flight day, this one included. */
  times_today: number;
  /** `metar_category` only: the airport's category per report, oldest first. */
  reports?: LiveTrailReport[] | null;
  /** What `from_value` is measured against. */
  baseline_source?: 'briefing' | 'live_start' | null;
}

/** Changes since the briefing (vs the pack's own observations). Already sorted. */
export interface LiveChanges {
  /** = pack fetch timestamp (what the assessment/digest saw), or — when the
   *  pack had no observations (briefed before flight day) — when the live
   *  layer recorded its own starting point (`baseline_source: 'live_start'`). */
  baseline_at: string | null;
  baseline_source?: 'briefing' | 'live_start';
  computed_at: string;
  changes: LiveChange[];
  /** #669: cleared on the weather within the hour, newest first. Never
   *  counted, never an alert. Absent on the snapshot overlay. */
  recently_cleared?: LiveChange[] | null;
  /** #689: keys of the listed SIGMETs new to the flight (their reissue chain
   *  did not start in the briefing). Absent from an older server. */
  new_sigmets?: string[] | null;
  worsened_count: number;
  improved_count: number;
  alert_count: number;
}

// ===========================================================================
// SYNC — mirrors src/weatherbrief/models/live.py (#688 storms, #690 glance /
// ribbon / focus) and app/.../Models/API/LiveGlance.swift.
//
// Built on the server once per live tick (`tasks/live_glance.py`) and served
// on `GET /flights/{id}/live`, so web, iOS and the agent `live` block show the
// same text. Clients render; they don't derive. These blocks are NOT folded
// into the snapshot (`overlay_live` leaves them out), so they are only ever
// read off `state.live`.
//
// Fields the server may add later are optional. The string unions below are
// closed (they list exactly today's values), which is deliberate: it keeps
// autocomplete and exhaustiveness useful. At runtime a value the server adds
// later still renders — every `switch` over one of these has a `default`
// branch — it just isn't in the type until someone widens it here.
// ===========================================================================

/** Where the map opens when an item is tapped (#690 tap-to-map contract). */
export interface LiveFocus {
  kind: 'storm' | 'sigmet' | 'station' | 'segment';
  /** storm: lineage id; sigmet: "sigmet:LECM|6"; station: ICAO; segment: "seg:<n>". */
  id: string;
  /** [min_lon, min_lat, max_lon, max_lat]. */
  bbox: [number, number, number, number];
  /** Any of route, radar, cells, lightning, sigmets, metar. */
  layers: string[];
  /** The frame to show; null = now. */
  time?: string | null;
}

/** A storm's observed off-track position at one earlier frame. */
export interface StormTrackPoint {
  at: string;
  offtrack_nm: number;
  /** Signed: + right of track, − left (facing the direction of flight). */
  cross_nm: number;
}

/** Closest approach to the planned 4-D track at current motion (#688
 *  addendum). A projection, not an observation: shown only in a storm's
 *  detail, labelled "Estimate at current motion", never in the nutshell, the
 *  ribbon or an alert until the scoring shows skill at that horizon. */
export interface StormEstimate {
  cpa_nm: number;
  cpa_time: string;
  at_eta_offtrack_nm?: number | null;
  /** cpa_time − frame time, minutes. */
  horizon_min: number;
}

/** A route position in the pilot's terms (#790, server
 *  `analysis/route_locator.py`). Server-built so every surface words the same
 *  point the same way. `text` names the anchor in full ("10 NM before
 *  Middelburg (EHMZ)"), `short` by ICAO ("10 NM before EHMZ"); neither
 *  carries the lateral offset, which is `lateral` (", 6 NM left of track",
 *  leading comma included; null under 3 NM). */
export interface RoutePlace {
  text: string;
  short: string;
  lateral?: string | null;
  relation: 'near' | 'abeam' | 'before' | 'after' | 'between' | 'over_sea' | 'mid_crossing'
    | 'off_departure' | 'past_destination';
  /** The anchor's key: an ICAO, a waypoint, "coast_out@127". */
  anchor?: string | null;
  anchor_kind?: 'waypoint' | 'station' | 'coast_out' | 'coast_in' | null;
  anchor_icao?: string | null;
  /** The anchor's town, when the server knows one. */
  anchor_name?: string | null;
  /** NM from the anchor along the route (signed: + after), or from the
   *  route's end for off_departure / past_destination. */
  distance_nm?: number | null;
  along_nm?: number | null;
  cross_nm?: number | null;
  side?: 'left' | 'right' | null;
}

/** One rung of the route locator's anchor ladder (#790). Informational. */
export interface RouteAnchor {
  key: string;
  kind: 'waypoint' | 'station' | 'coast_out' | 'coast_in';
  along_nm: number;
  lat: number;
  lon: number;
  icao?: string | null;
  town?: string | null;
}

/** One radar storm against the route (#688): a core35 cell with the core41s
 *  inside it, or a core41 on its own. Everything but `estimate` is an
 *  observation of the newest cell frame. */
export interface LiveStorm {
  id: string;
  cell_ids: string[];
  lat: number;
  lon: number;
  peak_dbz: number;
  /** "heavy" / "very heavy" / "extreme" (the VIP ladder, §33); null below heavy. */
  intensity?: string | null;
  flashes?: number | null;
  flashes_pending?: boolean;
  top_fl?: number | null;
  truncated?: boolean;
  trend?: string | null;
  d_peak_db?: number | null;
  area_ratio?: number | null;
  d_flashes?: number | null;
  motion_status?: string | null;
  speed_kt?: number | null;
  toward_deg?: number | null;
  along_nm: number;
  offtrack_nm: number;
  cross_nm: number;
  side?: 'left' | 'right' | null;
  /** Before the route's first point / past its last: say where from the
   *  airport, not left/right of track. */
  end?: 'departure' | 'destination' | null;
  end_icao?: string | null;
  end_bearing?: string | null;
  abeam_eta?: string | null;
  minutes_to_abeam?: number | null;
  ahead?: boolean;
  relative_motion?: 'closing' | 'moving_away' | 'parallel' | 'stationary' | 'unknown';
  closing_kt?: number | null;
  history?: StormTrackPoint[];
  /** En-route stations whose CB/TCU/TS report backs this storm ("LFMT CB"). */
  backing?: string[];
  estimate?: StormEstimate | null;
  focus?: LiveFocus | null;
  /** #790: where it is in the pilot's terms; null on a pre-#790 layer. */
  place?: RoutePlace | null;
}

/** The radar storms near the route at the newest cell frame (#688). `status`
 *  is never silently "nothing": a dark feed says so. */
export interface LiveStorms {
  status: 'available' | 'stale' | 'disabled' | 'unavailable';
  frame_time?: string | null;
  unavailable_since?: string | null;
  lightning_pending?: boolean;
  corridor_nm: number;
  route_nm?: number | null;
  storms: LiveStorm[];
  policy_version?: string | null;
}

/** One nutshell line (#690): one phase of the flight in one sentence of
 *  " · "-separated clauses. Server-built; observations only. */
export interface LiveGlanceLine {
  phase: 'departure' | 'enroute' | 'arrival';
  /** The airport the line is about; null en route. */
  icao?: string | null;
  text: string;
  /** An alert-tier change row belongs to this phase. Styling hint only. */
  alert?: boolean;
  /** The phase is behind the flight at plan — clients may dim the line. */
  passed?: boolean;
  /** Sources this line could not read ("metar", "taf", "storms", …). */
  unavailable?: string[];
  /** What the line summarises: "metar:LPPR", "storm:<id>", "sigmet:LECM|6". */
  sources?: string[];
  focus?: LiveFocus | null;
  /** #767 — the terminal reads a nearby station: "using EGLL as proxy · 8 NM
   *  NE". Shown as a gray line under the text; null otherwise. */
  proxy_caption?: string | null;
}

/** The Observed section's top block (#690): one "as of", one comparison line,
 *  then one line per phase. */
export interface LiveGlance {
  as_of: string;
  /** "Observed 14:29Z · as briefed". */
  headline: string;
  comparison: 'as_briefed' | 'worse' | 'better' | 'mixed' | 'unavailable';
  lines: LiveGlanceLine[];
  /** The flight strip (#816); absent on an older server or without
   *  progress, null for a viewer the owner does not share position with. */
  flight?: LiveGlanceFlight | null;
  /** "Destination at your ETA" (#816); absent on an older server. */
  destination?: LiveGlanceDestination | null;
  /** The departure card's block (#880); absent on an older server. */
  departure?: LiveGlanceDeparture | null;
  /** The model-written one-glance highlight (#697); null/absent until the
   *  first generation lands, after a rejected generation and after arrival —
   *  show `headline` in its place then. */
  highlight?: LiveHighlight | null;
}

/** The flight strip (#816), `models/live.py::LiveGlanceFlight`. Every word
 *  is the server's. */
export interface LiveGlanceFlight {
  phase: 'planned' | 'ground' | 'enroute' | 'landed';
  /** "120 of 280 NM · ETA LPPT 10:32Z (+12 min vs plan) · position 4 min ago". */
  text: string;
  source: string;
  eta?: string | null;
  eta_delay_min?: number | null;
  along_nm?: number | null;
  route_nm?: number | null;
  fix_age_min?: number | null;
  estimated?: boolean;
  departed_at?: string | null;
  landed_at?: string | null;
  /** The ribbon marker's caption: "You · 4 min ago", "Estimated position",
   *  "Planned position" or "Landed". */
  marker_label: string;
}

export interface LiveDestinationCell {
  id: string;
  /** "9 NM NE · 45 dBZ, lightning · closing 8 kt". */
  text: string;
  focus?: LiveFocus | null;
}

/** "Destination at your ETA" (#816), `models/live.py::LiveGlanceDestination`. */
export interface LiveGlanceDestination {
  icao: string;
  name?: string | null;
  eta?: string | null;
  metar_text: string;
  metar_category?: string | null;
  metar_time?: string | null;
  proxy_caption?: string | null;
  taf_text: string;
  taf_category?: string | null;
  wind_text?: string | null;
  /** green / amber / red: the server's own wind advisory. */
  wind_advisory?: string | null;
  cells_text: string;
  /** "7 cells ≤20 NM": the card's count line; absent from an older server. */
  cells_short?: string | null;
  cells?: LiveDestinationCell[];
  lightning_text?: string | null;
  /** #881: an alert-tier change stands behind the card's cells / lightning
   *  row (the server's routing of its own alert tier): tone that row. */
  cells_alert?: boolean;
  lightning_alert?: boolean;
  alert?: boolean;
  unavailable?: string[];
  focus?: LiveFocus | null;
  /** The field as the card reads it (#880): its own row, or with its proxy
   *  station's METAR/TAF laid in. Never pick `route_observations` rows. */
  airport?: AirportObservation | null;
}

/** The departure card's block (#880), `models/live.py::LiveGlanceDeparture`:
 *  the destination's twin read at the ETD, plus the fold. */
export interface LiveGlanceDeparture extends Omit<LiveGlanceDestination, 'eta'> {
  etd?: string | null;
  /** The departure is behind the flight, by evidence (never the plan). */
  folded?: boolean;
  folded_at?: string | null;
  folded_source?: 'takeoff' | 'fixes' | null;
  /** "LFPN 290/15G25 · RWY 25R · departed ~10:09Z"; null while unfolded. */
  folded_text?: string | null;
}

/** `glance.highlight` as `/live` serves it (the server's gate is stripped).
 *  A rating sends these four fields back verbatim as its `context`. */
export interface LiveHighlight {
  text: string;
  model: string;
  facts_hash: string;
  /** When the line was written: older than the layer when carried forward. */
  generated_at: string;
}

export interface RibbonWaypoint {
  icao: string;
  along_nm: number;
  eta?: string | null;
}

/** One stretch of the route on the ribbon, lanes already binned. Named
 *  `LiveRibbonSegment` because `RibbonSegment` is the cross-section's verdict
 *  ribbon (`visualization/types.ts`) — as on iOS. */
export interface LiveRibbonSegment {
  index: number;
  from_nm: number;
  to_nm: number;
  eta_from?: string | null;
  eta_to?: string | null;
  radar_max_dbz?: number | null;
  radar_intensity?: string | null;
  /** "measured" (null dBZ = nothing detected), "no_coverage" (the radar could
   *  not see enough of it) or "no_sample" (no observed point / no field). */
  radar_status?: 'measured' | 'no_coverage' | 'no_sample';
  lightning?: boolean | null;
  sigmet_ids?: string[];
  storm_ids?: string[];
  focus?: LiveFocus | null;
}

/** An airport on the station lane: METAR now, TAF at its ETA. */
export interface RibbonStation {
  icao: string;
  role: 'departure' | 'destination' | 'alternate' | 'route';
  /** Since #790 negative for an airport behind the departure and past
   *  `route_nm` for one beyond the destination; the drawing clamps it. */
  along_nm?: number | null;
  /** Signed: + right of track, − left (null without a position). */
  cross_nm?: number | null;
  eta?: string | null;
  metar_category?: string | null;
  metar_time?: string | null;
  /** CB / TCU / TS in the observed part of the METAR. */
  convective?: string[];
  taf_category_at_eta?: string | null;
  /** PROB30 / TEMPO / … and its category, when worse than prevailing. */
  taf_temporary_type?: string | null;
  taf_temporary_category?: string | null;
  taf_weather?: string[];
  focus?: LiveFocus | null;
  /** #767 — a departure/destination read through these proxy stations. */
  via?: string[] | null;
  /** #790: the airport's town ("Dortmund"). */
  name?: string | null;
  /** #790: where it is against the route's other anchors; null for the
   *  departure / destination and on a pre-#790 layer. */
  place?: RoutePlace | null;
}

/** A route SIGMET on the SIGMET band. */
export interface RibbonSigmet {
  id: string;
  /** "LECM 6: EMBD TS". */
  label: string;
  hazard?: string | null;
  qualifier?: string | null;
  from_nm?: number | null;
  to_nm?: number | null;
  /** Closest distance to the route when it does not cross it. */
  min_distance_nm?: number | null;
  /** #790: the stretch it covers in pilot words ("from Uden (EHVK) to
   *  Rijen (EHGR)"); null on a pre-#790 layer. */
  span_text?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  pending?: boolean;
  /** New to the flight; null when not known. */
  new?: boolean | null;
  motion?: 'toward' | 'away' | 'parallel' | 'stationary' | 'unknown';
  focus?: LiveFocus | null;
}

/** One rain area or convective core beside the route, from the cells feed's
 *  outlines (`observed/route_bands.py`) — the symbolic map's bands. */
export interface RibbonWeather {
  id: string;
  /** rain: the rain20 outline (≥ 20 dBZ); core: a core35 outline (≥ 35 dBZ). */
  tier: 'rain' | 'core';
  from_nm: number;
  to_nm: number;
  /** "both" when the area lies across the track. */
  side: 'left' | 'right' | 'both';
  /** Off-track distance of its nearest / farthest edge (capped at the
   *  corridor); near is 0 across the track. */
  near_nm: number;
  far_nm: number;
  /** Per `weather_bin_nm` of route: [along_nm (bin centre), cross_lo, cross_hi]
   *  — the signed off-track range the outline covers there (− left, + right). */
  profile?: [number, number, number][];
  peak_dbz?: number | null;
  intensity?: string | null;
  flashes?: number | null;
  /** Motion relative to the course, degrees: 0 along it, +90 toward the right
   *  of track, −90 toward the left, ±180 back down it. */
  motion_rel_deg?: number | null;
  speed_kt?: number | null;
  /** The storm (`LiveStorms.storms`) this core is, for its detail. */
  storm_id?: string | null;
}

/** The route ribbon (#690, observed-tab-presentation §3 layer 1): x = distance
 *  along the route with ETAs, y = left/right of track.
 *
 *  The storm lane is `LiveStorms` itself, not copied here. `weather` holds the
 *  symbolic map's rain/core bands; when `weather_status` is not "available"
 *  clients fall back to the radar `segments`. */
export interface LiveRibbon {
  route_nm: number;
  /** Planned position now (on-time departure, constant speed); null untimed. */
  flown_nm?: number | null;
  departure_at?: string | null;
  arrival_at?: string | null;
  segment_nm: number;
  radar_radius_nm: number;
  radar_time?: string | null;
  waypoints?: RibbonWaypoint[];
  segments?: LiveRibbonSegment[];
  stations?: RibbonStation[];
  sigmets?: RibbonSigmet[];
  weather?: RibbonWeather[];
  weather_status?: string | null;
  weather_corridor_nm?: number | null;
  weather_bin_nm?: number | null;
  /** #790: the anchors the server words positions against. Informational. */
  anchors?: RouteAnchor[];
}

/** GET /flights/{id}/live — the latest pack's live overlay. */
export interface LiveLayer {
  flight_id: string;
  /** The latest pack this layer is relative to. */
  pack_timestamp: string;
  /** null => no live data yet; keep the pack's own observations. */
  live_updated_at: string | null;
  /** #815: when the highlight was patched in after this tick's commit;
   *  null/absent since the last commit (or from an older server). */
  highlight_updated_at?: string | null;
  route_observations: RouteObservations | null;
  observations_updated_at: string | null;
  route_sigmets: RouteSigmets | null;
  sigmets_updated_at: string | null;
  observed_conditions: ObservedConditions | null;
  observed_updated_at: string | null;
  /** Radar storms against the route (#688) and the Observed section's
   *  nutshell + route ribbon (#690). Only ever on this response — the
   *  snapshot overlay (`overlay_live`) does not carry them, so a client that
   *  reads the snapshot alone sees none of this. */
  storms?: LiveStorms | null;
  glance?: LiveGlance | null;
  ribbon?: LiveRibbon | null;
  /** Where the server places the flight (#760); absent on an older server,
   *  redacted for a viewer the owner does not share position with. */
  progress?: LiveProgress | null;
  changes: LiveChanges | null;
  last_refresh_delta: RefreshDelta | null;
}

/** `models/live.py::LiveProgress`, the fields the web reads. `departed_at` /
 *  `landed_at` are entered, app-detected or inferred from a fix, never the
 *  plan alone; `eta_destination` is the effective arrival (the plan, moved by
 *  a take-off or a fix, or the landing itself). */
export interface LiveProgress {
  source: string;
  as_of: string;
  departed_at?: string | null;
  eta_destination?: string | null;
  landed_at?: string | null;
  delay_min?: number | null;
}

/** GET /flights/{id}/live/at?tick= (#711): the Observed section as it stood
 *  at one recorded tick, in the `/live` shape. `route_observations` is rebuilt
 *  from the history's raw reports (no runway/wind picture). */
export interface LiveTickResponse extends LiveLayer {
  tick_at: string;
  radar_time?: string | null;
}

/** One radar-lane stretch of a recorded tick (`/live/ticks?segments=1`). */
export interface TickSegment {
  from_nm: number;
  to_nm: number;
  radar_status?: 'measured' | 'no_coverage' | 'no_sample' | null;
  radar_max_dbz?: number | null;
  lightning?: boolean | null;
}

/** One recorded tick of the live window (`/live/ticks`), oldest first. */
export interface LiveTickEntry {
  tick_at: string | null;
  radar_time?: string | null;
  pack_timestamp?: string | null;
  flown_nm?: number | null;
  progress_source?: string | null;
  alert_count?: number | null;
  /** The alert-tier changes on screen differ from the previous tick's. */
  alert_changed?: boolean | null;
  segments?: TickSegment[] | null;
}

export interface LiveTicksResponse {
  flight_id: string;
  ticks: LiveTickEntry[];
}

/** One stretch on the recap's diagonal (#711): observed when the aircraft
 *  was there, or why not. */
export interface RecapSegment {
  index?: number | null;
  from_nm: number;
  to_nm: number;
  /** The aircraft's time at the stretch's midpoint. */
  at?: string | null;
  status: 'observed' | 'not_reached' | 'before_recording' | 'untimed' | string;
  tick_at?: string | null;
  radar_time?: string | null;
  pack_timestamp?: string | null;
  gap_min?: number | null;
  weather_status?: string | null;
  radar_max_dbz?: number | null;
  radar_intensity?: string | null;
  radar_status?: 'measured' | 'no_coverage' | 'no_sample' | null;
  lightning?: boolean | null;
  sigmet_ids?: string[] | null;
  storm_ids?: string[] | null;
}

export interface RecapWeather extends Partial<RibbonWeather> {
  tick_at?: string | null;
  segment_index?: number | null;
}

export interface RecapStorm extends Partial<LiveStorm> {
  tick_at?: string | null;
  segment_index?: number | null;
}

/** An alert raised or cleared over the flight day, at the aircraft's
 *  position then. */
export interface RecapAlert {
  at?: string | null;
  event: 'raised' | 'cleared';
  tier?: string | null;
  direction?: string | null;
  key?: string | null;
  kind?: string | null;
  role?: string | null;
  icao?: string | null;
  message?: string | null;
  observed_at?: string | null;
  enroute_distance_nm?: number | null;
  aircraft_nm?: number | null;
}

/** [from_nm, to_nm, severity]: a gapless partition of the route. */
export type ForecastLaneBand = [number, number, string];

export interface ForecastLaneAdvisory {
  advisory_id: string;
  aggregate_status?: string | null;
  representative_model?: string | null;
  per_model: { model: string; status?: string | null; ribbon: ForecastLaneBand[] }[];
}

/** One pack's forecast row (`forecast_lane.json`). */
export interface RecapForecast {
  pack_timestamp: string;
  chosen_by: 'default' | 'request' | string;
  planned_departure?: string | null;
  available: boolean;
  route_nm?: number | null;
  cruise_altitude_ft?: number | null;
  models?: string[];
  aggregation?: string | null;
  advisories?: ForecastLaneAdvisory[];
}

/** GET /flights/{id}/recap[?pack=] (#711). */
export interface RecapResponse {
  flight_id: string;
  note: string;
  status: 'ok' | 'no_live_window' | 'not_recorded' | 'untimed' | string;
  message?: string | null;
  cancelled: boolean;
  time_base?: 'planned' | 'partial' | 'observed' | string | null;
  progress_source?: string | null;
  departed_at?: string | null;
  arrival_at?: string | null;
  ticks: number;
  first_tick_at?: string | null;
  last_tick_at?: string | null;
  capped: boolean;
  forecast?: RecapForecast | null;
  alerts: RecapAlert[];
  route_nm?: number | null;
  segment_nm?: number | null;
  radar_radius_nm?: number | null;
  weather_corridor_nm?: number | null;
  weather_bin_nm?: number | null;
  waypoints: RibbonWaypoint[];
  segments: RecapSegment[];
  weather: RecapWeather[];
  storms: RecapStorm[];
  packs: string[];
}

/** One weather-based divert candidate (issue #210). */
/** One criterion (ceiling or visibility) vs its requirement band (#249). */
export interface CriterionAssessment {
  label: string;
  unit: string;
  forecast: number | null;
  required_min: number;
  required_max: number;
  verdict: 'likely' | 'marginal' | 'unlikely' | 'not_required' | 'required';
}

/** Destination "alternate required?" for one regulatory regime (#249). */
export interface RegAlternateTrigger {
  regime: 'faa' | 'easa';
  status: 'not_required' | 'marginal' | 'required';
  reason: string;
  source: 'taf' | 'nwp' | 'none';
  triggered_by_tempo: boolean;
  ceiling: CriterionAssessment;
  visibility: CriterionAssessment;
  /** Provenance of the ceiling requirement (approach class · est DH + margin). */
  ceiling_basis?: string | null;
}

/** Per-candidate alternate-minima qualification for one regime (#249). */
export interface AlternateQual {
  regime: 'faa' | 'easa';
  verdict: 'likely' | 'marginal' | 'unlikely';
  reason: string;
  ceiling: CriterionAssessment;
  visibility: CriterionAssessment;
  /** Forecast provenance: 'taf' when a TAF covered the candidate's ETA window
   * (D-0), else 'nwp' for the NWP-consensus model estimate. */
  source: 'taf' | 'nwp';
  /** Provenance of the ceiling requirement (approach class · est DH + margin). */
  ceiling_basis?: string | null;
}

/** A TAF TEMPO/PROB group overlapping the ETA window (descriptive, #249). */
export interface ConditionalGroup {
  kind: string;
  probability: number | null;
  ceiling_ft: number | null;
  visibility_m: number | null;
  validity: string | null;
  counted: boolean;
}

/** Regulatory alternate-requirement assessment for the destination (#249). */
export interface AlternateRequirement {
  destination_icao: string;
  eta: string | null;
  faa: RegAlternateTrigger;
  easa: RegAlternateTrigger;
  caveats: string[];
  main_body_ceiling_ft: number | null;
  main_body_visibility_m: number | null;
  conditionals: ConditionalGroup[];
  computed_at: string | null;
}

export interface OperationalFlag {
  code: string;
  label: string;
  detail: string;
  severity: 'amber' | 'red';
}

export interface AlternateAirport {
  icao: string;
  name: string | null;
  lat: number;
  lon: number;
  distance_from_dest_nm: number;
  enroute_distance_nm: number | null;
  segment_distance_nm: number | null;
  position: 'before' | 'after';
  detour_early_nm: number | null;
  detour_late_nm: number | null;
  flight_category: string;
  wind_speed_kt: number | null;
  crosswind_kt: number | null;
  headwind_kt: number | null;
  best_runway_id: string | null;
  ceiling_ft: number | null;
  visibility_m: number | null;
  agreement: Record<string, string>;
  per_model: Record<string, Record<string, unknown>>;
  has_instrument_approach: boolean;
  best_approach_type: string | null;
  longest_runway_ft: number | null;
  has_hard_runway: boolean;
  point_of_entry: boolean;
  iso_country: string | null;
  is_major: boolean;
  operational_flags: OperationalFlag[];
  better_category: boolean;
  better_wind: boolean;
  better_crosswind: boolean;
  dominates_destination: boolean;
  faa: AlternateQual | null;
  easa: AlternateQual | null;
}

/** The nearest improving alternate for one deficient axis. */
export interface AlternateAxisPick {
  axis: 'category' | 'wind' | 'crosswind';
  icao: string | null;
  distance_from_dest_nm: number | null;
  position: 'before' | 'after' | null;
}

/** Weather-based alternates for a route's destination (D-2 inward). */
export interface RouteAlternates {
  destination_icao: string;
  destination_category: string;
  destination_crosswind_kt: number | null;
  destination_ceiling_ft: number | null;
  destination_visibility_m: number | null;
  eta: string | null;
  corridor_nm: number;
  radius_nm: number;
  require_approach: boolean;
  approach_filter_relaxed: boolean;
  candidates_evaluated: number;
  alternates: AlternateAirport[];
  nearest_improving: AlternateAxisPick[];
  alternate_requirement: AlternateRequirement | null;
  computed_at: string | null;
}

export interface ForecastSnapshot {
  route: {
    name: string;
    waypoints: Array<{ icao: string; name: string; lat: number; lon: number }>;
    cruise_altitude_ft: number;
  };
  target_date: string;
  fetch_date: string;
  days_out: number;
  analyses: WaypointAnalysis[];
  route_observations?: RouteObservations | null;
  route_sigmets?: RouteSigmets | null;
  /** Observed radar / lightning / cloud tops along the corridor (#574).
   *  D-0 only, and only where the observed collector is enabled. */
  observed_conditions?: ObservedConditions | null;
  alternates?: RouteAlternates | null;
  last_refresh_delta?: RefreshDelta | null;
  /** #637 — set when the snapshot carries the live overlay. */
  live_updated_at?: string | null;
  live_changes?: LiveChanges | null;
}

export interface WindComponent {
  wind_speed_kt: number;
  wind_direction_deg: number;
  track_deg: number;
  headwind_kt: number;
  crosswind_kt: number;
}

export interface RoutePointAnalysis {
  point_index: number;
  lat: number;
  lon: number;
  distance_from_origin_nm: number;
  waypoint_icao: string | null;
  waypoint_name: string | null;
  interpolated_time: string;
  forecast_hour: string;
  track_deg: number;
  wind_components: Record<string, WindComponent>;
  sounding: Record<string, SoundingAnalysis>;
  altitude_advisories: AltitudeAdvisories | null;
  model_divergence: ModelDivergence[];
  /** model -> temperature (°C) at the elected cruise level. Absent on old packs. */
  cruise_temperature_c?: Record<string, number>;
  /** Cloud in a line across the track (#1131): model -> layers from the most
   *  cloud in the corridor. Absent on old packs; a model missing from it has
   *  no corridor data at this point; an empty list is a clear corridor. */
  corridor_cloud_layers?: Record<string, CorridorCloudLayer[]>;
  /** Icing in the same corridor (#1137): model -> bands per method. A model
   *  absent has no corridor icing at this point. */
  corridor_icing?: Record<string, CorridorIcing>;
}

/** One corridor icing band (#1137): the worst risk among the corridor's
 *  samples level by level, with the shares of the corridor at light+ and
 *  moderate+ (null where fewer than half the samples are known). `shade` is
 *  the Graded view's opacity factor, built on the server. */
export interface CorridorIcingBand {
  base_ft: number;
  top_ft: number;
  base_pressure_hpa?: number | null;
  top_pressure_hpa?: number | null;
  risk: string;
  icing_type: string;
  mean_temperature_c?: number | null;
  light_share_pct: number | null;
  moderate_share_pct: number | null;
  shade: number;
}

export interface CorridorIcing {
  ogimet_nwp: CorridorIcingBand[];
  sfip: CorridorIcingBand[];
}

/** A layer built from the corridor maximum (#1131), with its share of the
 *  corridor that is cloudy. `shade` is the Graded view's opacity factor,
 *  built on the server so every client shades the same way. */
export interface CorridorCloudLayer extends EnhancedCloudLayer {
  cloudy_share_pct: number | null;
  bkn_share_pct: number | null;
  shade: number;
}

/** How a briefing's corridor cloud was sampled (#1131). */
export interface CloudCorridorInfo {
  width_km: number;
  sample_spacing_km: number;
  samples_per_point: number;
  models: Record<string, string>;
  version: number;
  /** Models whose corridor also carries icing (#1137). */
  icing_models?: string[];
}

export interface NightInterval {
  start_distance_nm: number;
  end_distance_nm: number;
  start_time: string;
  end_time: string;
  phase: 'twilight' | 'night';
}

export interface SunSideSegment {
  side: 'left' | 'right';
  start_distance_nm: number;
  end_distance_nm: number;
}

export interface SunSideSummary {
  dominant_side: 'left' | 'right' | 'none';
  dominant_side_pct: number;
  segments: SunSideSegment[];
}

export interface GlareAssessment {
  phase: 'takeoff' | 'landing';
  airport_icao: string;
  runway_ident: string | null;
  runway_heading_true: number | null;
  sun_azimuth_true: number | null;
  sun_elevation_deg: number | null;
  relative_bearing_deg: number | null;
  into_sun: boolean;
  is_dark: boolean;
}

export interface SunPoint {
  distance_nm: number;
  elevation_deg: number;
  azimuth_deg: number;
  /** Signed sun azimuth − track, ±180; positive = right of track. */
  relative_bearing_deg: number;
}

export interface RouteSunAnalysis {
  night_intervals: NightInterval[];
  sun_side: SunSideSummary;
  /** Per-route-point sun geometry for the hover readout. Absent on old packs. */
  points?: SunPoint[];
  takeoff: GlareAssessment | null;
  landing: GlareAssessment | null;
}

export interface RouteAnalysesManifest {
  route_name: string;
  target_date: string;
  departure_time: string;
  flight_duration_hours: number;
  total_distance_nm: number;
  cruise_altitude_ft: number;
  models: string[];
  analyses: RoutePointAnalysis[];
  /** Solar analysis (issue #227) — absent on old packs. */
  sun?: RouteSunAnalysis | null;
  /** Climb / cruise / descent path (#1005) — absent on old packs and when off. */
  flight_path?: FlightPath | null;
  /** WB_FLIGHT_PATH mode the path was built under: the cards grade on it only when 'live'. */
  flight_path_mode?: 'shadow' | 'live' | null;
  /** Corridor cloud sampling (#1131) — absent on old packs and when no model had it. */
  cloud_corridor?: CloudCorridorInfo | null;
}

/** The briefing's flight path (#1005), computed on the server. */
export interface FlightPath {
  cruise_altitude_ft: number;
  total_distance_nm: number;
  toc_nm: number;
  tod_nm: number;
  cruise_reached: boolean;
  peak_ft: number;
  duration_h: number;
  time_scale: number;
  /** The wind the path was flown in (#1007): the models' median, or none. */
  wind?: 'consensus' | 'still_air';
  /** Dense path: [distance_nm, altitude_ft, time_s] in route order. */
  profile: [number, number, number][];
  /** #1106: a stepped flight's levels, requested vs flown; empty when single-level. */
  levels?: {
    start_nm: number;
    end_nm: number;
    requested_ft: number;
    reached_ft: number;
    waypoint?: string | null;
  }[];
}

export interface ElevationPoint {
  distance_nm: number;
  elevation_ft: number;
  lat: number;
  lon: number;
}

export interface ElevationProfile {
  route_name: string;
  points: ElevationPoint[];
  max_elevation_ft: number;
  total_distance_nm: number;
}

// --- Past-flights archive (#1031 server, #1032 clients) ---

/** One Past flight as `GET /api/flights/archive?view=list` returns it. */
export interface ArchiveRow {
  id: string;
  departure_time: string;
  departure: string | null;
  destination: string | null;
  route_name: string;
  trip: { id: string; name: string } | null;
  /** Worst status per tag, amber or worse only: `{ ICE: 'red' }`. */
  forecast_tags: Record<string, 'amber' | 'red'>;
  forecast_worst: 'amber' | 'red' | null;
  /** False: the briefing was gone before it was recorded ("not recorded", never "none"). */
  tags_recorded: boolean;
  reported_tags: string[];
  decision: 'flown' | 'cancelled' | 'monitoring' | null;
  debriefed: boolean;
  differs_from_forecast: boolean;
  distance_nm: number | null;
  /** The flight's aircraft (server label), null when it has none. */
  aircraft: { key: string; label: string } | null;
}

/** One aircraft in the archive facets: `key` is the aircraft id as a string,
 *  or `none` (flights with no aircraft, `label` null). Ordered by the server. */
export interface ArchiveAircraftFacet {
  key: string;
  label: string | null;
  icao_type: string | null;
  count: number;
}

export interface ArchiveFacets {
  source: 'forecast' | 'reported';
  tags: Record<string, number>;
  outcomes: Record<string, number>;
  not_recorded: number;
  aircraft: ArchiveAircraftFacet[];
}

export interface ArchiveListResponse {
  view: 'list';
  total: number;
  limit: number;
  offset: number;
  facets: ArchiveFacets;
  rows: ArchiveRow[];
}
