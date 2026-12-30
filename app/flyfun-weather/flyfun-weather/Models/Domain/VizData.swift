import SwiftUI

// MARK: - Route-level visualization data

nonisolated struct VizRouteData {
    /// `var` because changing the observed corridor width re-resolves the discs
    /// and re-folds them onto these points in place — every sampled radius already
    /// shipped with the pack, so it must not cost a rebuild from the API response.
    var points: [VizPoint]
    let cruiseAltitudeFt: Double
    let ceilingAltitudeFt: Double
    let flightCeilingFt: Double  // Y-axis max = max(ceiling, cruise) + 5000
    let totalDistanceNm: Double
    let waypointMarkers: [WaypointMarker]
    let departureTime: String
    let flightDurationHours: Double
    let terrainProfile: [TerrainPoint]?
    /// D-0 observed conditions resolved to one sample per route point at the
    /// selected corridor width (#574). Built by `extractVizData` from the
    /// snapshot's `observedConditions`; nil on D-1+ packs, on a deployment with
    /// the collector switched off, and on any pack built before #574.
    var observed: VizObserved? = nil
    /// D-0 METAR columns + route SIGMET zones for the current-conditions layer.
    /// Built by `extractVizData` from the snapshot's `routeObservations` /
    /// `routeSigmets` (which the live layer patches in place, so this is always
    /// the latest live data once a tick has been applied). nil when neither
    /// carries anything placeable — the layer then greys out.
    var currentConditions: VizCurrentConditions? = nil
    /// Advisory highlight geometry (scrim + verdict ribbon, #374) for the
    /// tracked advisory × the rendered model. Unlike the fields above it is NOT
    /// built by `extractVizData` (the geometry lives in the advisories manifest,
    /// a separate artifact) — the cross-section scene attaches the derived value
    /// just before rendering, mirroring web `briefing-main`. nil → the highlight
    /// layer no-ops.
    var advisoryHighlights: VizAdvisoryHighlights? = nil
    /// Air-mass boundaries (Hewson fronts, #196) linked across
    /// 925/850/700 hPa by the server, for the rendered model. Empty when the
    /// pack has no front artifact, the model carries none, or the pack predates
    /// vertical linking — the layer then greys out.
    var frontChains: [FrontChain] = []
    /// The climb / cruise / descent line (#1005). nil draws the flat cruise line:
    /// see `CrossSectionViewModel.drawnFlightPath` for when it is set.
    var flightPath: [VizFlightPathPoint]? = nil
}

/// One point of the drawn flight path.
nonisolated struct VizFlightPathPoint: Equatable, Sendable {
    let distanceNm: Double
    let altitudeFt: Double
}

nonisolated extension Array where Element == VizFlightPathPoint {
    /// Where the path's label goes: the top of climb, or the start of the path
    /// on a short leg that never reaches the cruise level (as on the web).
    func labelPoint(cruiseFt: Double) -> VizFlightPathPoint? {
        first { $0.altitudeFt >= cruiseFt - 1 } ?? first
    }
}

/// Domain mirror of the API `AdvisoryHighlights` (#374). `Equatable` because the
/// static cross-section scene's redraw gate compares it by value — the geometry
/// is re-derived on every body evaluation, so identity can't be used.
nonisolated struct VizAdvisoryHighlights: Equatable {
    struct Segment: Equatable {
        let distFromNm: Double
        let distToNm: Double
        let severity: String
    }

    /// `baseFt`/`topFt` both nil = full column (terrain-to-top).
    struct Region: Equatable {
        let distFromNm: Double
        let distToNm: Double
        let baseFt: Double?
        let topFt: Double?
        let kind: String
        let severity: String
    }

    let ribbon: [Segment]
    let regions: [Region]
    let peakDistNm: Double?

    init(ribbon: [Segment], regions: [Region], peakDistNm: Double?) {
        self.ribbon = ribbon
        self.regions = regions
        self.peakDistNm = peakDistNm
    }

    init(from api: AdvisoryHighlights) {
        ribbon = api.ribbon.map {
            Segment(distFromNm: $0.distFromNm, distToNm: $0.distToNm, severity: $0.severity)
        }
        regions = api.regions.map {
            Region(distFromNm: $0.distFromNm, distToNm: $0.distToNm,
                   baseFt: $0.baseFt, topFt: $0.topFt, kind: $0.kind, severity: $0.severity)
        }
        peakDistNm = api.peakDistNm
    }
}

nonisolated struct WaypointMarker {
    let distanceNm: Double
    let icao: String
    let lat: Double
    let lon: Double
}

nonisolated struct TerrainPoint {
    let distanceNm: Double
    let elevationFt: Double
}

nonisolated extension Array where Element == TerrainPoint {
    /// Terrain elevation (ft MSL) at an along-route distance, linearly
    /// interpolated between the two bracketing samples and clamped to the
    /// profile's ends. Port of web `interpolateTerrainElevation`
    /// (`web/ts/visualization/data-extract.ts`).
    ///
    /// Interpolating rather than snapping matters for the AGL ceiling metrics:
    /// route points and elevation samples are on different grids, so a snap can
    /// put a ceiling several hundred feet off over rising ground — enough to
    /// flip which side of a VFR minimum it reads as.
    func elevationFt(atDistanceNm distanceNm: Double) -> Double {
        guard let first, let last else { return 0 }
        if distanceNm <= first.distanceNm { return first.elevationFt }
        if distanceNm >= last.distanceNm { return last.elevationFt }
        for (a, b) in zip(self, dropFirst())
        where distanceNm >= a.distanceNm && distanceNm <= b.distanceNm {
            let span = b.distanceNm - a.distanceNm
            guard span > 0 else { return a.elevationFt }
            let t = (distanceNm - a.distanceNm) / span
            return a.elevationFt + t * (b.elevationFt - a.elevationFt)
        }
        return 0
    }
}

// MARK: - Per-point data

nonisolated struct VizPoint {
    let distanceNm: Double
    let lat: Double
    let lon: Double
    let time: String
    let altitudeLines: AltitudeLines
    let cloudLayers: [VizCloudLayer]
    /// Native NWP cloud envelope (GRIB or model-percentage-derived).
    /// nil = no NWP source for this point; [] = clear sky.
    let nwpCloudLayers: [VizCloudLayer]?
    let icingZones: [VizIcingZone]
    let icingOgimetNwpZones: [VizIcingZone]
    let sfipZones: [VizSfipZone]
    let catLayers: [VizCATLayer]
    let inversions: [VizInversionLayer]
    let convectiveRisk: String
    let convectiveBaseFt: Double?
    let convectiveTopFt: Double?
    let nwpConvectiveRisk: String
    let nwpConvectiveBaseFt: Double?
    let nwpConvectiveTopFt: Double?
    let nwpConvectiveCoverPct: Double?
    let nwpConvectiveMethod: String?
    let hasNwpConvective: Bool
    let cloudCoverTotalPct: Double
    let cloudCoverLowPct: Double
    let cloudCoverMidPct: Double
    let headwindKt: Double
    let crosswindKt: Double
    let capeSurfaceJkg: Double
    let worstModelAgreement: String
    let nwpCloudDiag: VizCloudDiag?
    let temperatureC: Double?
    let precipitationMm: Double?
    /// Surface-based CIN (J/kg) — companion to `capeSurfaceJkg`, and like it read
    /// straight off the selected model's sounding indices rather than
    /// `model_divergence`. Convention-negative: energy that inhibits convection.
    ///
    /// `var` with a default, like the trailing fields below: the extractor always
    /// supplies a real value, but the test fixtures build points field-by-field
    /// and a `let` default would be dropped from the memberwise initializer.
    var cinSurfaceJkg: Double = 0
    /// Sounding-derived ceiling (ft MSL), nil when the point has no sounding.
    /// The route graph converts to AGL against `terrainElevationFt`.
    var soundingCeilingFt: Double? = nil
    /// Terrain elevation at this point (ft MSL), for AGL conversion. Linearly
    /// interpolated from the elevation profile, matching the web extractor —
    /// unlike the observed strip's deliberate nearest-neighbour snap, which
    /// wants the sampled ground it draws on, not a value between samples.
    var terrainElevationFt: Double = 0
    /// ISA deviation (°C) at the elected cruise level: actual − ISA standard.
    /// Positive = warmer than standard (higher density altitude, degraded
    /// TAS/climb). nil when the pack carries no cruise temperature.
    var isaDevC: Double? = nil
    /// QNH (hPa, canonical) from `model_divergence.pressure_msl_hpa`.
    var qnhHpa: Double? = nil
    /// The observed sample matched to this point by along-route distance, so a
    /// hover can report everything measured here without re-deriving the match.
    /// nil when no observed station fell within `observedMatchToleranceNm`.
    var observed: VizObservedPoint? = nil
    /// 2 m dewpoint (°C) off the selected model's sounding, not
    /// `model_divergence`, so it stays out of model-agreement scoring (#948).
    /// nil when the pack or the point has none.
    var dewpointC: Double? = nil
    /// Wind speed (kt) at cruise for the selected model, from its wind
    /// components (#998, route map Wind Speed). nil without wind data.
    var windSpeedKt: Double? = nil
    /// Model visibility (m) from `model_divergence.visibility_m` (#998, route
    /// map Visibility). nil when the model has none (ICON after the
    /// native-grid switch, so the map shows no data rather than a guess).
    var visibilityM: Double? = nil

    // MARK: Observed convenience accessors
    //
    // The web extractor mirrors the measured scalars onto VizPoint itself so a
    // metric getter is a one-liner; iOS keeps them nested under `observed`.
    // These bridge the two shapes so the route-graph metric table reads the same
    // on both platforms rather than reaching through an optional inline.

    /// Observed radar rain rate (mm/h). nil means EITHER the radar looked and
    /// found nothing OR it does not cover this point — `observedRadarNoCoverage`
    /// is what disambiguates, and a renderer must not collapse the two.
    var observedRateMmH: Double? { observed?.rateMmH }

    /// True when the radar does not cover enough of this disc to say anything.
    /// Either coverage flag alone is enough: if the composite does not reach here
    /// there is no rate to derive either, so both gate the rate metric — matching
    /// the web extractor's `radarNoCoverage || rateNoCoverage`.
    var observedRadarNoCoverage: Bool {
        guard let observed else { return false }
        return observed.radarNoCoverage || observed.rateNoCoverage
    }

    /// Flashes per 1000 km² per minute — comparable between corridor widths.
    var observedFlashRate: Double? { observed?.flashRate }
}

nonisolated struct AltitudeLines {
    let freezingLevelFt: Double?
    let minus10cLevelFt: Double?
    let minus20cLevelFt: Double?
    let lclAltitudeFt: Double?
    let lfcAltitudeFt: Double?
    let elAltitudeFt: Double?
}

// MARK: - Layer data

nonisolated struct VizCloudLayer {
    let baseFt: Double
    let topFt: Double
    let coverage: String
    let meanDewpointDepressionC: Double?
    /// Granular model cloud fraction (NWP source); nil for DD layers. When
    /// present the natural/square NWP colour uses it directly instead of the
    /// 4-bucket coverage category — matches the web factory.
    let meanCloudCoverPct: Double?
    /// Corridor layers only (#1131): share (%) of the corridor that is cloudy
    /// (FEW or more) and at BKN or more.
    var corridorSharePct: Double? = nil
    var corridorBknSharePct: Double? = nil
    /// Graded view only (#1131): the server's opacity factor (0–1).
    var corridorShade: Double? = nil

    /// The Graded view's opacity factor of a (possibly matched) layer; 1 when
    /// it carries none. Same rule as web `corridorShade`.
    static func shade(_ a: VizCloudLayer, _ b: VizCloudLayer?) -> Double {
        switch (a.corridorShade, b?.corridorShade) {
        case (nil, nil): return 1
        case let (x?, y?): return (x + y) / 2
        case let (x?, nil): return x
        case let (nil, y?): return y
        }
    }
}

/// Which NWP cloud the cross-section draws (#1131): at the route (default), the
/// most cloud in the corridor, or that maximum shaded by how much of the
/// corridor is cloudy. Raw values match the web `vizSettings.cloudView`.
nonisolated enum CloudView: String, CaseIterable, Identifiable, Sendable {
    case route, max, graded
    var id: String { rawValue }

    /// Help text, same as the web hint.
    static let help = "NWP cloud and icing at the route, or the worst case on a line 15 km either side of track. The 30 km views show the worst case nearby: layers from opposite sides of the track can appear stacked. Graded fades a layer by how much of the corridor has it; moderate and severe icing never fade below clearly visible. Icing: Ogimet-NWP and SFIP only (DD, IENG and SLD stay on the route). This choice changes the picture, not the grades. Focusing a cloud or icing card shows the view it was graded on."

    /// Menu title; the same picker drives cloud and icing (#1137).
    static let title = "Cloud and icing at"

    var label: String {
        switch self {
        case .route: return "Route only"
        case .max: return "30 km: worst case"
        case .graded: return "30 km: graded"
        }
    }
}

nonisolated struct VizIcingZone {
    let baseFt: Double
    let topFt: Double
    let risk: String
    let type: String
    /// Corridor bands only (#1137): shares (%) of the corridor at light+ and
    /// moderate+, and the Graded view's opacity factor (0–1).
    var corridorLightSharePct: Double? = nil
    var corridorModerateSharePct: Double? = nil
    var corridorShade: Double? = nil
}

/// The Graded corridor view's opacity factor of a (possibly matched) icing
/// zone (#1137); 1 when it carries none. Same rule as web `corridorZoneShade`.
nonisolated func corridorZoneShade(_ a: Double?, _ b: Double?) -> Double {
    switch (a, b) {
    case (nil, nil): return 1
    case let (x?, y?): return Swift.max(x, y)
    case let (x?, nil): return x
    case let (nil, y?): return y
    }
}

nonisolated struct VizSfipZone {
    let baseFt: Double
    let topFt: Double
    let risk: String
    let type: String
    let meanSfip100: Double?
    let variant: String
    /// Corridor bands only (#1137), as on `VizIcingZone`.
    var corridorLightSharePct: Double? = nil
    var corridorModerateSharePct: Double? = nil
    var corridorShade: Double? = nil
}

nonisolated struct VizCATLayer {
    let baseFt: Double
    let topFt: Double
    let risk: String
}

nonisolated struct VizInversionLayer {
    let baseFt: Double
    let topFt: Double
    let strengthC: Double
}

nonisolated struct VizCloudDiag {
    let low: VizCloudDiagBand
    let mid: VizCloudDiagBand
    let high: VizCloudDiagBand
    let ceilingFt: Double?
}

nonisolated struct VizCloudDiagBand {
    let coverPct: Double?
    let baseFt: Double?
    let topFt: Double?
}

// MARK: - Observed conditions (#574)
//
// SYNC — mirrors the `VizObserved*` interfaces in
// web/ts/visualization/types.ts and the `buildObserved` resolver in
// web/ts/visualization/data-extract.ts. These are the *resolved* shapes: the
// API payload carries every station × every radius, and the resolver collapses
// it to one sample per route point at one corridor width, so switching the
// corridor is a client-side re-resolve with no request.

/// One populated flight-level band of the cloud-top histogram.
nonisolated struct VizObservedTopBin {
    let label: String
    let loFt: Double
    let hiFt: Double
    /// Share of the disc's LOOKED-AT SKY with its top in this band, 0–1.
    ///
    /// Denominator is `validPx` — every pixel the retrieval could answer for,
    /// cloudy or clear — not the cloudy pixels alone. So a band reads directly
    /// as "this much of the sky around the point", the bands sum to how cloudy
    /// the disc was, and a thin deck in an otherwise clear sky can no longer
    /// draw as bright as a solid overcast simply for being most of the little
    /// cloud there was.
    ///
    /// It is also what the drawing floor is measured against, so "5% of the sky"
    /// means the same thing in the filter, in the colour ramp and in the legend.
    let fraction: Double
    /// Pixels in this band, so a hover can say "12 of 201" rather than only a
    /// percentage — 4% of 201 and 4% of 3 are very different evidence.
    let count: Int
}

/// Every observed quantity at one route point, for the selected corridor.
///
/// The three-state split survives the trip: `dbz == nil` with
/// `radarNoCoverage == false` means the radar looked and found no echo, while
/// `radarNoCoverage == true` means it does not see there at all. Collapsing the
/// two would paint about half the OPERA grid as clear sky.
nonisolated struct VizObservedPoint {
    let distanceNm: Double
    /// Peak reflectivity (dBZ), or nil when nothing was detected.
    var dbz: Double? = nil
    /// True when the radar does not cover enough of this disc to say anything.
    /// Renderers MUST distinguish this from `dbz == nil`.
    var radarNoCoverage = false
    var rateMmH: Double? = nil
    var rateNoCoverage = false
    var flashCount = 0
    /// Flashes per 1000 km² per minute — comparable between corridor widths.
    var flashRate: Double? = nil
    /// Highest observed cloud top (ft), or nil when the disc was clear.
    var topsHighestFt: Double? = nil
    var topsBins: [VizObservedTopBin] = []
    /// Share of cloudy pixels the retrieval flagged multi-layer-suspect (qm 9).
    var topsMultiLayerFraction: Double = 0
    var topsNoCoverage = false
    /// Coldest top in the disc (°C). Deepest convection, not an average.
    var topsColdestC: Double? = nil
    /// Effective cloudiness at the highest top, 0–1. Separates a solid deck from
    /// wispy cirrus — height alone renders both identically.
    var topsHighestCloudiness: Double? = nil
    var topsMedianCloudiness: Double? = nil
    /// Pressure-based FL of the highest top, what an altimeter agrees with.
    /// Coarse (10 FL steps) and can diverge from the geometric `topsHighestFt`,
    /// so it is secondary to it, never a replacement.
    var topsHighestAviationFl: Double? = nil
}

/// Per-source identity and age. There is no combined timestamp on purpose —
/// the four streams are minutes apart and nothing here lets a client pretend
/// otherwise.
nonisolated struct VizObservedSource {
    let source: String
    let label: String
    let validTime: String
    let ageMinutes: Double
    /// Width of the product's own accumulation / rolling-max window; 0 = instant.
    let windowMinutes: Double
    let attribution: String
}

nonisolated struct VizObserved {
    /// All sampled radii — switching between them is a client-side pick.
    let radiiNm: [Double]
    /// The radius these `points` were resolved at.
    let radiusNm: Double
    let points: [VizObservedPoint]
    let reflectivity: VizObservedSource?
    let rainRate: VizObservedSource?
    let cloudTops: VizObservedSource?
    let lightning: VizObservedSource?
    let summaryLines: [String]
    /// Radar heights from the volume scans (#1093); nil off the live layer.
    var radarProfile: VizRadarProfile? = nil
}

/// Radar volume profile (#1093), decoded from the server's run-length form.
/// `cells[c][r]` is column `c`, row `r` (bottom up): a whole dBZ,
/// `ObservedRadarProfile.radarClear` or `.radarNotSeen`.
///
/// SYNC — mirrors `VizRadarProfile` in web/ts/visualization/types.ts.
nonisolated struct VizRadarProfile {
    let validTime: String
    let ageMinutes: Double
    let altStepFt: Double
    let distancesNm: [Double]
    let cells: [[Int]]
    let echoTopFt: [Int?]
    let echoTopCapped: [Bool]
    let coreTopFt: [Int?]
    let coreTopCapped: [Bool]
    let columnAgeMinutes: [Double?]
    let attribution: String

    /// Expand the run-length columns. Decoding only: every value was computed
    /// on the server. SYNC — `decodeRadarProfile` in data-extract.ts.
    static func decode(_ profile: ObservedRadarProfile?) -> VizRadarProfile? {
        guard let profile, !profile.columns.isEmpty, profile.altStepFt > 0 else { return nil }
        let rows = profile.altTopFt / profile.altStepFt
        let cells: [[Int]] = profile.columns.map { runs in
            var col = [Int](repeating: ObservedRadarProfile.radarNotSeen, count: rows)
            var r = 0
            for run in runs where run.count == 2 {
                let end = min(rows, r + run[1])
                if r < end { for k in r..<end { col[k] = run[0] } }
                r += run[1]
            }
            return col
        }
        return VizRadarProfile(
            validTime: profile.validTime,
            ageMinutes: profile.ageMinutes,
            altStepFt: Double(profile.altStepFt),
            distancesNm: profile.distancesNm,
            cells: cells,
            echoTopFt: profile.echoTopFt,
            echoTopCapped: profile.echoTopCapped,
            coreTopFt: profile.coreTopFt,
            coreTopCapped: profile.coreTopCapped,
            columnAgeMinutes: profile.columnAgeMinutes,
            attribution: profile.attribution?.text ?? ""
        )
    }

    /// Index of the column nearest `distanceNm`, nil beyond 1 NM.
    func column(at distanceNm: Double) -> Int? {
        var best: Int?
        var bestGap = Double.infinity
        for (i, d) in distancesNm.enumerated() where abs(d - distanceNm) < bestGap {
            bestGap = abs(d - distanceNm)
            best = i
        }
        return bestGap <= 1.0 ? best : nil
    }
}

// MARK: - Current conditions (METAR columns + SIGMET zones)
//
// SYNC — mirrors `VizMetarColumn` / `VizSigmetZone` / `VizCurrentConditions` in
// web/ts/visualization/types.ts and `buildCurrentConditions` in
// web/ts/visualization/data-extract.ts. Deliberately separate from
// `VizObserved`: these are point reports and airspace notices, not
// remotely-sensed samples resolved onto route points.

/// METAR-reporting airport projected onto the cross-section X axis.
nonisolated struct VizMetarColumn: Equatable {
    let icao: String
    /// Along-route distance (nm) → column centre on the X axis.
    let enrouteDistanceNm: Double
    /// Perpendicular offset from the route (nm) → draw order (closest on top).
    /// A missing offset sorts as farthest.
    let distanceFromRouteNm: Double
    /// "VFR" | "MVFR" | "IFR" | "LIFR" (upper-cased) — drives the fill colour.
    let flightCategory: String
    /// Column base (ft MSL): terrain elevation under the column's X position
    /// (field elevation is not serialized on the observation).
    let baseFt: Double
    // Readout detail (METAR ground truth).
    let metarRaw: String?
    let ceilingFt: Double?
    let visibilityM: Double?
    let windDir: Double?
    let windSpeedKt: Double?
    let windGustKt: Double?
    /// Reported cloud layers (#1139), bases above the aerodrome; nil on older
    /// packs (outline and label only).
    var cloudLayers: [VizMetarCloud]? = nil
}

/// One reported METAR cloud layer, amount upper-cased (#1139).
nonisolated struct VizMetarCloud: Equatable {
    let amount: String
    let baseFt: Double?
}

/// Route SIGMET projected onto the cross-section (enroute span × vertical band).
nonisolated struct VizSigmetZone: Equatable {
    /// Enroute span start/end (nm) on the X axis, as served (not yet widened to
    /// the 5 nm minimum — see `CurrentConditionsLayer.sigmetSpanNm`).
    let enrouteFromNm: Double
    let enrouteToNm: Double
    /// Vertical band (ft MSL); nil → span the full plot height (unknown extent).
    let baseFt: Double?
    let topFt: Double?
    /// Hazard word (TURB/ICE/TS/MTW/VA…); "SIGMET" when the source gave none.
    let hazard: String
    /// SEV/EMBD/… — drives the severe styling.
    let qualifier: String?
    let rawText: String?
}

nonisolated struct VizCurrentConditions: Equatable {
    let airports: [VizMetarColumn]
    let sigmets: [VizSigmetZone]

    /// Map snapshot observations + SIGMETs into the route-distance-keyed structs
    /// the current-conditions layer renders. Returns nil when neither source has
    /// anything placeable (D-1+ snapshots, or D-0 with no reporting airports and
    /// no SIGMETs with an enroute span) so the layer pill can grey out.
    /// Port of web `buildCurrentConditions`.
    static func build(
        observations: RouteObservations?,
        sigmets: RouteSigmets?,
        terrainProfile: [TerrainPoint]?,
        now: Date = AppClock.now()
    ) -> VizCurrentConditions? {
        var airports: [VizMetarColumn] = []
        for a in observations?.airports ?? [] {
            // Needs a flight category (the colour) and an along-route position.
            guard let category = a.metarFlightCategory, let enroute = a.enrouteDistanceNm else { continue }
            airports.append(VizMetarColumn(
                icao: a.icao,
                enrouteDistanceNm: enroute,
                distanceFromRouteNm: a.distanceFromRouteNm ?? .greatestFiniteMagnitude,
                flightCategory: category.uppercased(),
                baseFt: terrainProfile?.elevationFt(atDistanceNm: enroute) ?? 0,
                metarRaw: a.metarRaw,
                ceilingFt: a.metarCeilingFt.map { Double($0) },
                visibilityM: a.metarVisibilityM.map { Double($0) },
                windDir: a.metarWindDir.map { Double($0) },
                windSpeedKt: a.metarWindSpeedKt.map { Double($0) },
                windGustKt: a.metarWindGustKt.map { Double($0) },
                cloudLayers: a.metarCloudLayers?.map {
                    VizMetarCloud(amount: $0.amount.uppercased(), baseFt: $0.baseFt.map(Double.init))
                }
            ))
        }

        var zones: [VizSigmetZone] = []
        for s in sigmets?.matched ?? [] {
            // Without an enroute span there is nothing to place on the X axis.
            guard let from = s.enrouteDistanceFromNm, let to = s.enrouteDistanceToNm else { continue }
            // A "now" layer: a SIGMET issued but not valid yet (#683) is not
            // drawn. The Area Hazards table and live changes show it.
            if s.pendingFrom(now: now) != nil { continue }
            zones.append(VizSigmetZone(
                enrouteFromNm: from,
                enrouteToNm: to,
                baseFt: s.baseFt.map { Double($0) },
                topFt: s.topFt.map { Double($0) },
                hazard: s.hazard ?? "SIGMET",
                qualifier: s.qualifier,
                rawText: s.rawText
            ))
        }

        if airports.isEmpty && zones.isEmpty { return nil }
        return VizCurrentConditions(airports: airports, sigmets: zones)
    }
}
