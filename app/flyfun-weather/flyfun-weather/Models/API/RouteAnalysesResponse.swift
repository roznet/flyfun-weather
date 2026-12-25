import Foundation

/// Route analyses manifest — per-point sounding + wind data for all models.
nonisolated struct RouteAnalysesResponse: Codable, Sendable {
    let routeName: String
    let targetDate: String
    let departureTime: String
    let flightDurationHours: Double
    let totalDistanceNm: Double
    let cruiseAltitudeFt: Int
    let models: [String]
    let analyses: [RoutePointAnalysis]
    /// The climb / cruise / descent path (#1005). nil on packs built before it
    /// or with the path switched off.
    var flightPath: FlightPathResponse? = nil
    /// `"shadow"` or `"live"`; only a live path is drawn.
    var flightPathMode: String? = nil
    /// How the corridor cloud was sampled (#1131). nil on packs built before it.
    var cloudCorridor: CloudCorridorInfo? = nil
}

/// Corridor cloud sampling of a briefing (#1131): a line across the track at
/// every route point, `widthKm` wide in total.
nonisolated struct CloudCorridorInfo: Codable, Sendable {
    let widthKm: Double
    var sampleSpacingKm: Double? = nil
    var samplesPerPoint: Int? = nil
}

/// The fields of the server's `FlightPath` the app reads. `profile` is
/// `[distance_nm, altitude_ft, time_s]` every 500 ft, in route order. Only the
/// altitude and profile are required: a missing summary field must not stop the
/// whole cross-section from loading.
nonisolated struct FlightPathResponse: Codable, Sendable {
    let cruiseAltitudeFt: Double
    let tocNm: Double?
    let todNm: Double?
    let cruiseReached: Bool?
    let peakFt: Double?
    let profile: [[Double]]
}

nonisolated struct RoutePointAnalysis: Codable, Sendable {
    let pointIndex: Int
    let lat: Double
    let lon: Double
    let distanceFromOriginNm: Double
    let waypointIcao: String?
    let waypointName: String?
    let interpolatedTime: String
    let trackDeg: Double
    let windComponents: [String: WindComponent]
    let sounding: [String: SoundingAnalysis]
    let modelDivergence: [ModelDivergence]
    /// Per-model temperature (°C) interpolated at the elected cruise level.
    /// Optional because packs built before the field existed omit it entirely —
    /// the route graph's ISA-deviation metric reads nil there rather than
    /// deriving a deviation from a surface temperature.
    let cruiseTemperatureC: [String: Double]?
    /// Where the flight path puts the aircraft at this point (#1005).
    var plannedAltitudeFt: Double? = nil
    /// `"climb"`, `"cruise"` or `"descent"`.
    var phase: String? = nil
    /// Cloud in a line across the track (#1131): model -> layers built on the
    /// server from the most cloud in the corridor. A model missing here has no
    /// corridor data at this point; an empty list is a clear corridor.
    var corridorCloudLayers: [String: [EnhancedCloudLayer]]? = nil
    /// Icing in the same corridor (#1137): model -> bands per method. A model
    /// missing here has no corridor icing at this point.
    var corridorIcing: [String: CorridorIcing]? = nil
}

/// Corridor icing of one model at one point (#1137), per method.
nonisolated struct CorridorIcing: Codable, Sendable {
    var ogimetNwp: [CorridorIcingBand]? = nil
    var sfip: [CorridorIcingBand]? = nil
}

/// One corridor icing band (#1137): the worst risk among the corridor's samples
/// level by level, the shares of the corridor at light+ and moderate+ (nil where
/// fewer than half the samples are known), and the Graded view's opacity factor,
/// all built on the server.
nonisolated struct CorridorIcingBand: Codable, Sendable {
    let baseFt: Double
    let topFt: Double
    let risk: String
    let icingType: String
    var meanTemperatureC: Double? = nil
    var lightSharePct: Double? = nil
    var moderateSharePct: Double? = nil
    var shade: Double? = nil
}

/// Full sounding analysis for cross-section rendering.
nonisolated struct SoundingAnalysis: Codable, Sendable {
    let indices: ThermodynamicIndices?
    let cloudLayers: [EnhancedCloudLayer]?
    /// Native NWP cloud envelope. nil = no NWP source for this model;
    /// empty array = model says clear sky. Non-empty = render layers.
    let nwpCloudLayers: [EnhancedCloudLayer]?
    let icingZones: [IcingZone]?
    let icingOgimetNwpZones: [IcingZone]?
    let sfipZones: [SfipZone]?
    let inversionLayers: [InversionLayer]?
    let convective: ConvectiveAssessment?
    let convectiveNwp: ConvectiveAssessment?
    let verticalMotion: VerticalMotionAssessment?
    let cloudCoverLowPct: Double?
    let cloudCoverMidPct: Double?
    let cloudCoverHighPct: Double?
    /// 2 m dewpoint (°C) for the route graph's dewpoint line (#948).
    let dewpoint2mC: Double?
    let nwpCloudDiagnostics: NWPCloudDiagnostics?
}

nonisolated struct ThermodynamicIndices: Codable, Sendable {
    let freezingLevelFt: Double?
    let minus10cLevelFt: Double?
    let minus20cLevelFt: Double?
    let lclAltitudeFt: Double?
    let lfcAltitudeFt: Double?
    let elAltitudeFt: Double?
    let capeSurfaceJkg: Double?
    let soundingCeilingFt: Double?
    let nwpCeilingFt: Double?

    // Phase 4 wiring — server already sends these; the Skew-T package renders
    // LCL/LFC/EL markers + the lifted index / CIN from them. Pressures let the
    // markers sit at the exact level without an altitude→pressure conversion.
    let lclPressureHpa: Double?
    let lfcPressureHpa: Double?
    let elPressureHpa: Double?
    let cinSurfaceJkg: Double?
    let liftedIndex: Double?
}

nonisolated struct EnhancedCloudLayer: Codable, Sendable {
    let baseFt: Double
    let topFt: Double
    let coverage: String
    let meanDewpointDepressionC: Double?
    /// `mean_cloud_cover_pct` — model cloud fraction for NWP layers (band
    /// cover% for GRIB, mean CAF for nwp_3d); nil for DD layers.
    let meanCloudCoverPct: Double?
    /// Corridor layers only (#1131): share (%) of the corridor at FEW or more,
    /// at BKN or more, and the Graded view's opacity factor (0–1), all built
    /// on the server.
    var cloudySharePct: Double? = nil
    var bknSharePct: Double? = nil
    var shade: Double? = nil
}

nonisolated struct IcingZone: Codable, Sendable {
    let baseFt: Double
    let topFt: Double
    let risk: String
    let icingType: String
}

nonisolated struct SfipZone: Codable, Sendable {
    let baseFt: Double
    let topFt: Double
    let risk: String
    let icingType: String
    let meanSfip100: Double?
    let variant: String
}

nonisolated struct InversionLayer: Codable, Sendable {
    let baseFt: Double
    let topFt: Double
    let strengthC: Double
}

nonisolated struct ConvectiveAssessment: Codable, Sendable {
    let riskLevel: String
    let baseFt: Double?
    let topFt: Double?
    let capeJkg: Double?
    let cinJkg: Double?
    let coverPct: Double?
    let method: String?
}

nonisolated struct VerticalMotionAssessment: Codable, Sendable {
    let classification: String?
    let catRiskLayers: [CATRiskLayer]?
    /// Top of the detected surface well-mixed layer (#533); CAT layers below
    /// it are suppressed server-side. Optional — absent on pre-#534 packs.
    let mixedLayerTopFt: Double?
    /// Which detector produced `mixedLayerTopFt` (#540): "model" = the model's
    /// own diagnosed PBL height (ECMWF `blh`), "derived" = the θv parcel walk,
    /// which is blind to a stable boundary layer. Optional — absent on
    /// pre-#540 packs.
    let mixedLayerTopSource: String?
    /// The model's own ground in the column's height datum (#541), resolved
    /// from its surface pressure. The AGL datum for `boundaryLayer`, and the
    /// cut below which levels are sub-surface extrapolation. Optional —
    /// absent on pre-#541 packs.
    let modelSurfaceAltitudeFt: Double?
}

nonisolated struct CATRiskLayer: Codable, Sendable {
    let baseFt: Double
    let topFt: Double
    let risk: String
    /// Layer lies wholly inside the boundary layer (#533): a SEVERE one is
    /// coverage-gated rather than forcing RED, and reads as "low-level wind
    /// shear" rather than CAT. Optional — absent on pre-#534 packs.
    let boundaryLayer: Bool?
}

nonisolated struct NWPCloudDiagnostics: Codable, Sendable {
    let low: NWPCloudLayerDiag
    let mid: NWPCloudLayerDiag
    let high: NWPCloudLayerDiag
    let ceilingFt: Double?
}

nonisolated struct NWPCloudLayerDiag: Codable, Sendable {
    let coverPct: Double?
    let baseFt: Double?
    let topFt: Double?
}

nonisolated struct ModelDivergence: Codable, Sendable {
    let variable: String
    let modelValues: [String: Double]
    let mean: Double
    let spread: Double
    let agreement: String
}
