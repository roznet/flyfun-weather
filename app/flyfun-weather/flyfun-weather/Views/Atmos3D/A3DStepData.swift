import Foundation

// Decoded step -> the fields the scene reads, plus the pure geometry helpers (sampling, contours,
// projection, camera presets). Port of the web's `step-data.ts` (#1088): same projection, same
// numbers, so the three clients put every mark at the same place.

/// Equirectangular about 47°N, 1 scene unit = 20 km horizontally; heights are metres x vertical
/// factor. x east, z south (north is -z), y up.
nonisolated enum A3DProjection {
    static let kmPerUnit = 20.0
    static let kmPerDeg = 111.2
    static let cos47 = cos(47 * Double.pi / 180)
    static let lon0 = 11.0
    static let lat0 = 47.0

    static func px(_ lon: Double) -> Double { (lon - lon0) * cos47 * kmPerDeg / kmPerUnit }
    static func pz(_ lat: Double) -> Double { -(lat - lat0) * kmPerDeg / kmPerUnit }
    static func lonOf(_ x: Double) -> Double { x * kmPerUnit / (cos47 * kmPerDeg) + lon0 }
    static func latOf(_ z: Double) -> Double { -z * kmPerUnit / kmPerDeg + lat0 }
    /// Scene units per metre of height at vertical factor `vex`.
    static func unitsPerMetre(_ vex: Double) -> Double { vex / 1000 / kmPerUnit }
}

/// Great-circle distance, km.
nonisolated func a3dDistanceKm(_ lat1: Double, _ lon1: Double, _ lat2: Double, _ lon2: Double) -> Double {
    let r = Double.pi / 180
    let s1 = sin((lat2 - lat1) * r / 2), s2 = sin((lon2 - lon1) * r / 2)
    let a = s1 * s1 + cos(lat1 * r) * cos(lat2 * r) * s2 * s2
    return 2 * 6371 * asin(min(1, a.squareRoot()))
}

nonisolated struct A3DGrid: Equatable, Sendable {
    let lat0, lon0, dlat, dlon: Double
    let nlat, nlon: Int

    var latMax: Double { lat0 + Double(nlat - 1) * dlat }
    var lonMax: Double { lon0 + Double(nlon - 1) * dlon }

    init(lat0: Double, lon0: Double, dlat: Double, dlon: Double, nlat: Int, nlon: Int) {
        self.lat0 = lat0; self.lon0 = lon0; self.dlat = dlat; self.dlon = dlon; self.nlat = nlat; self.nlon = nlon
    }

    init(_ l: A3DLattice) { self.init(lat0: l.lat0, lon0: l.lon0, dlat: l.dlat, dlon: l.dlon, nlat: l.nLat, nlon: l.nLon) }
}

nonisolated final class A3DStepData: @unchecked Sendable {
    let header: A3DHeader
    let grid: A3DGrid
    let wideGrid: A3DGrid
    let msl: [Float]
    let wide: [Float]?
    let zs: [Float]?
    let deg0: [Float]?
    let degm10: [Float]?
    let tp: [Float]?
    let ptype: [Float]?
    /// Only levels with both height and cover are drawn as cloud.
    let levels: [Int]
    let gh: [[Float]]
    let cc: [[Float]]
    let phase: [[Float]?]
    /// Cloud shade 0 (lit) – 1 (darkest) per drawn level (#1100), nil for steps built before it.
    let shade: [[Float]?]
    /// Every level drawn as cloud puffs (#1162): `levels` plus the header's `cloud_levels`, bottom up
    /// (pressure descending), with their fields. Only the clouds read them; every other layer keeps
    /// `levels`.
    let cloudLevels: [Int]
    let cloudGh: [[Float]]
    let cloudCc: [[Float]]
    let cloudPhase: [[Float]?]
    let cloudShade: [[Float]?]
    let u: [Int: [Float]]
    let v: [Int: [Float]]

    init(_ step: A3DStep) throws {
        let a = step.arrays
        header = step.header
        grid = A3DGrid(header.europe)
        wideGrid = A3DGrid(header.wide)
        guard let m = a["msl"] else { throw A3DFormatError("3D step has no msl") }
        msl = m
        wide = a["wide_msl"]
        zs = a["zs"]
        deg0 = a["deg0l"]
        degm10 = a["degm10l"]
        tp = a["tp"]
        ptype = a["ptype"]
        levels = header.levels.filter { a["gh_\($0)"] != nil && a["cc_\($0)"] != nil }
        gh = levels.map { a["gh_\($0)"]! }
        cc = levels.map { a["cc_\($0)"]! }
        phase = levels.map { a["phase_\($0)"] }
        shade = levels.map { a["shade_\($0)"] }
        let drawn = levels
        let extra = header.cloudLevels.filter { !drawn.contains($0) && a["gh_\($0)"] != nil && a["cc_\($0)"] != nil }
        cloudLevels = (levels + extra).sorted(by: >)
        cloudGh = cloudLevels.map { a["gh_\($0)"]! }
        cloudCc = cloudLevels.map { a["cc_\($0)"]! }
        cloudPhase = cloudLevels.map { a["phase_\($0)"] }
        cloudShade = cloudLevels.map { a["shade_\($0)"] }
        var uu: [Int: [Float]] = [:], vv: [Int: [Float]] = [:]
        for l in header.windLevels {
            if let ul = a["u_\(l)"], let vl = a["v_\(l)"] { uu[l] = ul; vv[l] = vl }
        }
        u = uu
        v = vv
        // Every field is indexed by its lattice: a header whose arrays don't match its frame would
        // read out of bounds while drawing, so it is malformed here.
        let n = grid.nlat * grid.nlon
        guard grid.nlat >= 2, grid.nlon >= 2 else { throw A3DFormatError("3D step: Europe lattice too small") }
        var onGrid: [[Float]?] = [msl, zs, deg0, degm10, tp, ptype]
        onGrid += cloudGh.map { Optional($0) }
        onGrid += cloudCc.map { Optional($0) }
        onGrid += cloudPhase
        onGrid += cloudShade
        onGrid += uu.values.map { Optional($0) }
        onGrid += vv.values.map { Optional($0) }
        guard onGrid.allSatisfy({ $0 == nil || $0!.count == n }) else { throw A3DFormatError("3D step: an array does not match the Europe lattice") }
        if let wide, wide.count != wideGrid.nlat * wideGrid.nlon || wideGrid.nlat < 2 || wideGrid.nlon < 2 {
            throw A3DFormatError("3D step: wide_msl does not match the wide frame")
        }
    }

    func levelIndex(_ level: Int) -> Int? { levels.firstIndex(of: level) }

    /// msl (hPa) at a point: Europe lattice, else the wide frame, else NaN.
    func mslAt(_ lat: Double, _ lon: Double) -> Double {
        let p = a3dBilinear(msl, grid, lat, lon)
        guard p.isNaN, let wide else { return p }
        return a3dBilinear(wide, wideGrid, lat, lon)
    }

    func frontLines(_ level: Int) -> [A3DFrontLine] { header.fronts?.levels[String(level)] ?? [] }
}

/// Bilinear sample of a row-major lattice field (row 0 = southernmost). NaN outside.
nonisolated func a3dBilinear(_ arr: [Float], _ g: A3DGrid, _ lat: Double, _ lon: Double) -> Double {
    let fi = (lat - g.lat0) / g.dlat
    let fj = (lon - g.lon0) / g.dlon
    guard g.nlat >= 2, g.nlon >= 2, arr.count >= g.nlat * g.nlon,
          fi >= 0, fj >= 0, fi <= Double(g.nlat - 1), fj <= Double(g.nlon - 1) else { return .nan }
    let i0 = min(Int(fi.rounded(.down)), g.nlat - 2)
    let j0 = min(Int(fj.rounded(.down)), g.nlon - 2)
    let ti = fi - Double(i0), tj = fj - Double(j0)
    let w = g.nlon
    let a = Double(arr[i0 * w + j0]), b = Double(arr[i0 * w + j0 + 1])
    let c = Double(arr[(i0 + 1) * w + j0]), d = Double(arr[(i0 + 1) * w + j0 + 1])
    return (a * (1 - tj) + b * tj) * (1 - ti) + (c * (1 - tj) + d * tj) * ti
}

/// Marching squares: flat [lat, lon, lat, lon, ...] segment list, all levels together. Cells with
/// a NaN corner, or for which `skip` is true, draw nothing.
nonisolated func a3dContourSegments(_ f: [Float], _ g: A3DGrid, _ levels: [Double], skip: ((Int, Int) -> Bool)? = nil) -> [Double] {
    var out: [Double] = []
    let w = g.nlon
    let ci = [0, 0, 1, 1], cj = [0, 1, 1, 0]
    guard g.nlat >= 2, w >= 2 else { return out }
    for i in 0..<(g.nlat - 1) {
        for j in 0..<(w - 1) {
            if let skip, skip(i, j) { continue }
            let v = [Double(f[i * w + j]), Double(f[i * w + j + 1]), Double(f[(i + 1) * w + j + 1]), Double(f[(i + 1) * w + j])]
            if v.contains(where: \.isNaN) { continue }
            let lo = v.min()!, hi = v.max()!
            for lv in levels where lv >= lo && lv <= hi {
                var pts: [Double] = []
                for e in 0..<4 {
                    let a = v[e], b = v[(e + 1) % 4]
                    if (a < lv) != (b < lv) {
                        let t = (lv - a) / (b - a)
                        let ia = Double(ci[e]), ja = Double(cj[e]), ib = Double(ci[(e + 1) % 4]), jb = Double(cj[(e + 1) % 4])
                        pts.append(g.lat0 + (Double(i) + ia + (ib - ia) * t) * g.dlat)
                        pts.append(g.lon0 + (Double(j) + ja + (jb - ja) * t) * g.dlon)
                    }
                }
                var q = 0
                while q + 3 < pts.count {
                    out.append(contentsOf: pts[q..<(q + 4)])
                    q += 4
                }
            }
        }
    }
    return out
}

/// True when lattice cell (i, j)..(i+1, j+1) of `outer` lies inside `inner`.
nonisolated func a3dCellInside(_ outer: A3DGrid, _ inner: A3DGrid, _ i: Int, _ j: Int) -> Bool {
    let la0 = outer.lat0 + Double(i) * outer.dlat, lo0 = outer.lon0 + Double(j) * outer.dlon
    let la1 = la0 + outer.dlat, lo1 = lo0 + outer.dlon
    let eps = 1e-6
    return la0 >= inner.lat0 - eps && la1 <= inner.latMax + eps && lo0 >= inner.lon0 - eps && lo1 <= inner.lonMax + eps
}

// MARK: - Camera

/// Orbit camera: target (tx, ty, tz), distance r, azimuth th, polar angle ph (radians).
nonisolated struct A3DOrbit: Equatable, Sendable {
    var tx, ty, tz, r, th, ph: Double

    /// Camera position (it looks at the target).
    var position: SIMD3<Double> {
        SIMD3(tx + r * sin(ph) * sin(th), ty + r * cos(ph), tz + r * sin(ph) * cos(th))
    }

    static let overview = A3DOrbit(tx: 2, ty: 0, tz: -14, r: 250, th: -0.3, ph: 0.9)
    /// Vertical field of view of the scene camera, degrees.
    static let fovDeg = 42.0
    static let rMin = 20.0
    static let rMax = 600.0
    static let phMin = 0.12
    static let phMax = 1.5
}

/// Visible width (km) at the orbit target, for a camera at distance `r`.
nonisolated func a3dViewWidthKm(_ r: Double, aspect: Double, fovDeg: Double = A3DOrbit.fovDeg) -> Double {
    2 * r * tan(fovDeg * Double.pi / 360) * aspect * A3DProjection.kmPerUnit
}

nonisolated enum A3DPreset: String, CaseIterable, Sendable {
    case overview = "Overview"
    case lowestLow = "Lowest low"
    case longestFront = "Longest front near the view centre"
    case routeSide = "Route: side"
    case routeAbove = "Route: above"
}

/// The deepest low, closed or on the frame edge ("centre outside").
nonisolated func a3dLowestLow(_ centres: [A3DCentre]) -> A3DCentre? {
    centres.filter { $0.kind == "L" }.min { $0.mslHpa < $1.mslHpa }
}

/// The longest front within `radiusKm` of (lat, lon), else the longest overall; nil when none.
nonisolated func a3dLongestFrontNear(_ lines: [A3DFrontLine], lat: Double, lon: Double, radiusKm: Double = 1200)
    -> (line: A3DFrontLine, lat: Double, lon: Double)? {
    var near: (line: A3DFrontLine, lat: Double, lon: Double)?
    var any: (line: A3DFrontLine, lat: Double, lon: Double)?
    for line in lines where line.points.count >= 2 {
        let mid = line.points[line.points.count >> 1]
        let cand = (line: line, lat: mid.lat, lon: mid.lon)
        if any == nil || line.lengthKm > any!.line.lengthKm { any = cand }
        let close = line.points.contains { a3dDistanceKm(lat, lon, $0.lat, $0.lon) <= radiusKm }
        if close && (near == nil || line.lengthKm > near!.line.lengthKm) { near = cand }
    }
    return near ?? any
}

/// Presets for a step: Overview always; the others when they exist (web `presets()`). The route
/// cameras (#1089) when the scene draws a flight, framed for the view's `aspect`.
nonisolated func a3dPresets(
    _ s: A3DStepData?, current: A3DOrbit, routeFrame: A3DRouteFrame? = nil, aspect: Double = 1.6
) -> [(A3DPreset, A3DOrbit)] {
    var out: [(A3DPreset, A3DOrbit)] = [(.overview, .overview)]
    guard let s else { return out }
    let p = A3DProjection.self
    if let low = a3dLowestLow(s.header.centres) {
        out.append((.lowestLow, A3DOrbit(tx: p.px(low.lon), ty: 4, tz: p.pz(low.lat), r: 90, th: 0.35, ph: 1.0)))
    }
    let level = s.header.frontLevels.first ?? 925
    if let f = a3dLongestFrontNear(s.frontLines(level), lat: p.latOf(current.tz), lon: p.lonOf(current.tx)) {
        out.append((.longestFront, A3DOrbit(tx: p.px(f.lon), ty: 6, tz: p.pz(f.lat), r: 85, th: -0.55, ph: 1.12)))
    }
    if let routeFrame {
        let o = routeFrame.orbits(aspect: aspect)
        out.append((.routeSide, o.side))
        out.append((.routeAbove, o.above))
    }
    return out
}
