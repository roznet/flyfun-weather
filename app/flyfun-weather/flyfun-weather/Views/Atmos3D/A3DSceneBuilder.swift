import Foundation

// Step -> draw batches for the 3D Synoptic view (#1088): the web's `layers/` rules and numbers
// (paper, isobars, H/L, fronts, clouds, cells, convection, sheets, precipitation, airports), as
// engine-neutral batches. Nothing meteorological is derived here: every mark is the server's.
// Mirrors the Android `A3DSceneBuilder.kt` line for line; change both together.

nonisolated enum A3DStyle {
    /// Pressure dip, scene units per hPa (web `RELIEF_UNITS_PER_HPA`).
    static let reliefUnitsPerHpa = 0.7
    static let isobarStepHpa = 4

    static let kindColour: [String: Int] = ["cold": 0x4d8bff, "warm": 0xe0262e]
    static let frontHalo = 0xf4f6f7
    static let otherFront = 0x9b4dca
    static let frontFallbackM: [Int: Double] = [925: 760, 850: 1460, 700: 3000]

    static let maxPuffs = 40_000
    static let precipMinMmH: Float = 0.5

    /// Falling precipitation (#1099, web `layers/precip.ts`): drops per lattice cell by rate band
    /// (mm/h): light below 2.5, moderate 2.5-7.6, heavy above 7.6 (4x light).
    static let precipBands: [(minMmH: Float, drops: Int)] = [(precipMinMmH, 3), (2.5, 6), (7.6, 12)]
    /// Whole-scene cap; above it every n-th drop is kept, evenly (like the puffs).
    static let maxDrops = 30_000
    /// Per type: fall speed and streak length in metres of the drawn height, and whether it
    /// sways. Snow at 1/5 of rain.
    static let precipFall: [Int: (speedM: Double, tailM: Double, sway: Bool)] = [
        1: (1500, 400, false), // rain
        3: (1500, 400, false), // freezing rain
        5: (300, 120, true), // snow
        6: (300, 150, true), // wet snow
        7: (800, 250, true), // rain/snow mix
        8: (1800, 150, false), // ice pellets
        12: (600, 150, false), // freezing drizzle
    ]
    /// Sideways sway of the snow types, scene units.
    static let precipSwayUnits: Float = 0.15
    /// Shortest column a drop falls through, metres.
    static let precipMinSpanM = 300.0
    static let precipOpacity: Float = 0.75
    /// The shader's time wraps here, seconds (float precision; one jump an hour).
    static let precipTimeWrapS = 3600.0

    static func dropsPerCell(_ rate: Float) -> Int {
        var n = 0
        for b in precipBands where rate >= b.minMmH { n = b.drops }
        return n
    }

    /// Cloud cover in aviation bands: puff size (x base) and opacity (web `COVER_BANDS`).
    struct CoverBand: Sendable {
        let name: String
        let minPct: Int
        let size: Float
        let alpha: Float
    }

    static let coverBands = [
        CoverBand(name: "FEW", minPct: 0, size: 0.7, alpha: 0.25),
        CoverBand(name: "SCT", minPct: 38, size: 0.85, alpha: 0.4),
        CoverBand(name: "BKN", minPct: 63, size: 1.25, alpha: 0.6),
        CoverBand(name: "OVC", minPct: 88, size: 1.8, alpha: 0.85),
    ]

    static func coverBand(_ pct: Double) -> CoverBand {
        var b = coverBands[0]
        for x in coverBands where pct >= Double(x.minPct) { b = x }
        return b
    }

    /// WMO 4.201 precipitation type -> name, sRGB colour (web `PTYPE`).
    static let ptype: [Int: (name: String, hex: Int)] = [
        1: ("rain", 0x4f8fe6),
        3: ("freezing rain", 0xff3b8a),
        5: ("snow", 0xffffff),
        6: ("wet snow", 0xb6d6f2),
        7: ("rain/snow mix", 0x9cc3e6),
        8: ("ice pellets", 0xc58cff),
        12: ("freezing drizzle", 0xff3b8a),
    ]

    /// Flight-category colours of the web map (`flightCategoryColor`).
    static let flightCategory: [String: Int] = ["VFR": 0x2d8a4e, "MVFR": 0x2563eb, "IFR": 0xc0392b, "LIFR": 0x8e24aa]
    static let flightCategoryUnknown = 0x94a3b8

    static let freezingHex = 0x4fb3e8
    static let m10Hex = 0x9a7cf0

    /// CB greys (base, mid, top, anvil), darker for a stronger column (web `CB_SHADES`).
    static let cbShades: [String: [Int]] = [
        "weak": [0x7b8288, 0xb0b5b9, 0xe4e6e8, 0xd8dbdd],
        "moderate": [0x3b4148, 0x6f767d, 0xbcc2c6, 0xa9b0b5],
        "strong": [0x1f2328, 0x474e56, 0x9ea5ab, 0x878f96],
    ]
    static let cbUnknown = [0x4a5057, 0x82898f, 0xc8cdd0, 0xb6bcc1]

    /// Wind ribbon colour per level, linear rgb (web `wind.ts` COLOURS).
    static let windColours: [Int: A3DRGB] = [
        925: A3DRGB(0.55, 0.94, 0.8),
        850: A3DRGB(0.4, 0.88, 0.74),
        700: A3DRGB(0.3, 0.8, 0.68),
        500: A3DRGB(0.3, 0.74, 0.7),
        300: A3DRGB(0.36, 0.76, 0.78),
        250: A3DRGB(0.42, 0.8, 0.84),
    ]

    /// three.js PointsMaterial size of the cloud puffs (x the band size).
    static let cloudPuffSize: Float = 4.2

    /// Puff grey for shade 0 (lit) and 1 (deep cloud above), one range for every model (web
    /// `SHADE_GREY_LIT` / `SHADE_GREY_DARK`, #1100).
    static let shadeGreyLit: Float = 0.97
    static let shadeGreyDark: Float = 0.35

    /// The grey of one puff (web `puffGrey`): from the level's server shade where the step has it,
    /// else the height rule of steps built before #1100.
    static func puffGrey(_ shade: [Float]?, _ q: Int, _ h: Double) -> Float {
        if let shade, !shade[q].isNaN {
            return shadeGreyLit - (shadeGreyLit - shadeGreyDark) * min(1, max(0, shade[q]))
        }
        return Float(0.76 + 0.24 * min(1, h / 9000))
    }
}

/// Height functions of one build (web `BuildCtx`).
nonisolated struct A3DHeights: @unchecked Sendable {
    let s: A3DStepData
    let dip: Bool
    let terrain: Bool
    /// Scene units per metre of height.
    let vs: Double

    init(_ s: A3DStepData, _ settings: A3DSettings) {
        self.s = s
        dip = settings.on(.dip)
        terrain = settings.on(.terrain)
        vs = A3DProjection.unitsPerMetre(Double(settings.vex))
    }

    /// The "paper" height at a point: pressure dip only (no terrain).
    func sheet(_ lat: Double, _ lon: Double) -> Double {
        guard dip else { return 0 }
        let p = s.mslAt(lat, lon)
        return p.isNaN ? 0 : (p - 1013) * A3DStyle.reliefUnitsPerHpa
    }

    /// Paper + model ground (when terrain is on).
    func ground(_ lat: Double, _ lon: Double) -> Double {
        var z = 0.0
        if terrain, let zs = s.zs { z = a3dBilinear(zs, s.grid, lat, lon) }
        return sheet(lat, lon) + (z.isNaN ? 0 : max(z, 0)) * vs
    }

    /// A height in metres MSL, on the dipped paper.
    func y(_ lat: Double, _ lon: Double, _ m: Double) -> Double { sheet(lat, lon) + m * vs }
}

nonisolated final class A3DSceneBuilder {
    private let s: A3DStepData
    private let settings: A3DSettings
    private let basemap: A3DBasemap?
    private let dots: [A3DAirportDot]
    private let h: A3DHeights
    private var batches: [A3DBatch] = []
    private var labels: [A3DLabel] = []
    private let p = A3DProjection.self
    private var puffs = 0
    private var drops = 0
    private var lightning: A3DLightning?
    private var airportPositions: [Float] = []
    /// The flight drawn in the scene (#1089), and the view's aspect its camera frames it for.
    private let route: A3DRoute3D?
    private let aspect: Double

    private static let icingBit = 1 << 2
    private static let ftPerM = 3.28084
    private static let maxCbLabels = 14
    private static let anvilDepthM = 1800.0
    private static let anvilMinTopM = 7600.0

    /// Box corners: bit 0 = +x, bit 1 = top, bit 2 = +z; two triangles per face.
    private static let boxFaces: [Int] = [
        0, 1, 3, 0, 3, 2, 4, 6, 7, 4, 7, 5, // -z, +z
        0, 2, 6, 0, 6, 4, 1, 5, 7, 1, 7, 3, // -x, +x
        0, 4, 5, 0, 5, 1, 2, 3, 7, 2, 7, 6, // bottom, top
    ]

    init(
        _ s: A3DStepData, settings: A3DSettings, basemap: A3DBasemap?, dots: [A3DAirportDot], route: A3DRoute3D? = nil,
        aspect: Double = 1.6
    ) {
        self.s = s
        self.settings = settings
        self.basemap = basemap
        self.dots = dots
        self.route = route
        self.aspect = aspect
        h = A3DHeights(s, settings)
    }

    func build() -> A3DBuiltScene {
        buildPaper()
        buildIsobars()
        buildCentres()
        buildFronts()
        buildClouds()
        buildConvection()
        buildSheet("freezing", s.deg0, A3DStyle.freezingHex)
        buildSheet("m10", s.degm10, A3DStyle.m10Hex)
        buildPrecip()
        buildAirports()
        let routeFrame = buildRoute()
        let hh = h
        return A3DBuiltScene(
            batches: batches, labels: labels, lightning: lightning, airportPositions: airportPositions,
            airports: dots, puffCount: puffs, dropCount: drops, heightAt: { la, lo, m in hh.y(la, lo, m) }, routeFrame: routeFrame
        )
    }

    // MARK: route (web layers/route.ts, #1089)

    /// The flight's batches; returns the route cameras' frame (nil without a drawable route).
    private func buildRoute() -> A3DRouteFrame? {
        guard let route, let frame = A3DRoute.frame(route, heights: h) else { return nil }
        let sceneT = A3DTime.ms(s.header.valid).flatMap { v in A3DRoute.departureMs(route).map { Double(v - $0) / 1000 } }
        batches += A3DRoute.batches(route, heights: h, sceneT: sceneT, camR: frame.orbits(aspect: aspect).side.r)
        return frame
    }

    // MARK: paper, isobars, centres (web layers/paper.ts)

    private func buildPaper() {
        let g = s.grid
        let w = g.nlon
        let land = basemap?.land
        let terrainOn = settings.on(.terrain)
        let zs = s.zs
        let hh = h
        var paper = a3dLatticeMesh(g, height: { _, _, la, lo in hh.ground(la, lo) - 0.02 }, colour: { i, j in
            var z = 0.0
            if terrainOn, let zs {
                let v = Double(zs[i * w + j])
                z = max(0, v.isNaN ? 0 : v)
            }
            guard let land else { return A3DPaper.unknown }
            return A3DPaper.groundColour(a3dLandAt(land, g.lat0 + Double(i) * g.dlat, g.lon0 + Double(j) * g.dlon), z)
        })
        a3dHillshade(&paper)
        batches.append(A3DBatch("base", .triangles, positions: paper.positions, colors: a3dRgba(paper.colors!, 1), indices: paper.indices, order: -2))
        if let wide = s.wide {
            let wg = s.wideGrid
            var wm = a3dLatticeMesh(wg, height: { i, j, la, lo in
                wide[i * wg.nlon + j].isNaN ? .nan : hh.sheet(la, lo) - 0.03
            }, colour: { i, j in
                guard let land else { return A3DPaper.unknown }
                return A3DColour.mix(A3DPaper.wideSea, A3DPaper.wideLand, a3dLandAt(land, wg.lat0 + Double(i) * wg.dlat, wg.lon0 + Double(j) * wg.dlon))
            })
            a3dHillshade(&wm)
            batches.append(A3DBatch("base", .triangles, positions: wm.positions, colors: a3dRgba(wm.colors!, 1), indices: wm.indices, order: -3))
        }
        // Graticule every 5° on the wide frame.
        let wf = s.wideGrid
        var gr: [Float] = []
        var lo = (wf.lon0 / 5).rounded(.up) * 5
        while lo <= wf.lonMax {
            var la = wf.lat0
            while la < wf.latMax {
                gr.add3(p.px(lo), h.sheet(la, lo) + 0.03, p.pz(la)); gr.add3(p.px(lo), h.sheet(la + 0.5, lo) + 0.03, p.pz(la + 0.5))
                la += 0.5
            }
            lo += 5
        }
        var la = (wf.lat0 / 5).rounded(.up) * 5
        while la <= wf.latMax {
            var lo2 = wf.lon0
            while lo2 < wf.lonMax {
                gr.add3(p.px(lo2), h.sheet(la, lo2) + 0.03, p.pz(la)); gr.add3(p.px(lo2 + 0.5), h.sheet(la, lo2 + 0.5) + 0.03, p.pz(la))
                lo2 += 0.5
            }
            la += 5
        }
        batches.append(A3DBatch(
            "base", .lines, positions: gr,
            colors: a3dSolidColours(gr.count / 3, A3DColour.linear(A3DPaper.graticuleHex), A3DPaper.graticuleOpacity),
            transparent: true, order: 0
        ))
        if let basemap {
            let coast = a3dStrips(basemap.coast, width: 0.16, lift: 0.1) { a, b in hh.ground(a, b) }
            batches.append(A3DBatch(
                "base", .triangles, positions: coast,
                colors: a3dSolidColours(coast.count / 3, A3DColour.linear(A3DPaper.coastHex), A3DPaper.coastOpacity),
                transparent: true, order: 0
            ))
            let borders = a3dStrips(basemap.borders, width: 0.22, lift: 0.13) { a, b in hh.ground(a, b) }
            batches.append(A3DBatch(
                "base", .triangles, positions: borders,
                colors: a3dSolidColours(borders.count / 3, A3DColour.linear(A3DPaper.borderHex), A3DPaper.borderOpacity),
                transparent: true, order: 0
            ))
        }
    }

    private func buildIsobars() {
        let lv = stride(from: 920, through: 1068, by: A3DStyle.isobarStepHpa).map(Double.init)
        var segs = [a3dContourSegments(s.msl, s.grid, lv)]
        if let wide = s.wide {
            let wg = s.wideGrid, g = s.grid
            segs.append(a3dContourSegments(wide, wg, lv) { i, j in a3dCellInside(wg, g, i, j) })
        }
        var pos: [Float] = []
        for sg in segs {
            var q = 0
            while q + 1 < sg.count {
                let la = sg[q], lo = sg[q + 1]
                pos.add3(p.px(lo), h.ground(la, lo) + 0.18, p.pz(la))
                q += 2
            }
        }
        if !pos.isEmpty {
            batches.append(A3DBatch(
                "isobars", .lines, positions: pos, colors: a3dSolidColours(pos.count / 3, A3DColour.linear(0xe3eaee), 0.6),
                transparent: true
            ))
        }
    }

    private func buildCentres() {
        for c in s.header.centres {
            let hpa = Int(c.mslHpa.rounded())
            let colour = c.kind == "L" ? 0xff5a4f : 0x6f93ff
            let text = c.outside ? "\(c.kind) \(hpa) · centre outside frame" : "\(c.kind) \(hpa)"
            let y = h.ground(c.lat, c.lon) + 5
            labels.append(A3DLabel(
                layer: "centres", text: text, colour: colour, size: c.outside ? 13 : 20,
                x: Float(p.px(c.lon)), y: Float(y), z: Float(p.pz(c.lat))
            ))
        }
    }

    // MARK: fronts (web layers/fronts.ts)

    private func frontPoints(_ line: A3DFrontLine, _ level: Int) -> [SIMD3<Double>] {
        line.points.map {
            SIMD3(p.px($0.lon), h.y($0.lat, $0.lon, $0.zM ?? A3DStyle.frontFallbackM[level] ?? 1500), p.pz($0.lat))
        }
    }

    private func buildFronts() {
        let levels = s.header.frontLevels.isEmpty ? [925, 850, 700] : s.header.frontLevels
        var pts: [Int: [[SIMD3<Double>]]] = [:]
        for lvl in levels {
            let lines = s.frontLines(lvl)
            pts[lvl] = lines.map { frontPoints($0, lvl) }
            let lowest = lvl == levels[0]
            for (k, line) in lines.enumerated() {
                let pl = pts[lvl]![k]
                if pl.count < 2 { continue }
                let r = lowest ? 0.32 : 0.22
                // Outline: a wider tube showing only its inside faces, so it peeks out around the
                // coloured tube as a rim (the "inverted hull").
                let halo = a3dTube(pl, r: r + (lowest ? 0.14 : 0.1), sides: 6)
                batches.append(A3DBatch(
                    "fronts", .triangles, positions: halo.positions,
                    colors: a3dSolidColours(halo.positions.count / 3, A3DColour.linear(A3DStyle.frontHalo), lowest ? 0.9 : 0.7),
                    indices: halo.indices, transparent: true, cull: .front, order: 6, frontLevel: lvl
                ))
                let tb = a3dTube(pl, r: r, sides: 5)
                let colour = A3DStyle.kindColour[line.kind] ?? A3DStyle.otherFront
                batches.append(A3DBatch(
                    "fronts", .triangles, positions: tb.positions,
                    colors: a3dSolidColours(tb.positions.count / 3, A3DColour.linear(colour), lowest ? 1 : 0.85),
                    indices: tb.indices, transparent: true, cull: .back, order: 7, frontLevel: lvl
                ))
            }
        }
        // Bands between linked levels.
        if levels.count >= 2 {
            for li in 0..<(levels.count - 1) {
                let lo = levels[li], hi = levels[li + 1]
                for (k, line) in s.frontLines(lo).enumerated() {
                    let lower = pts[lo]![k]
                    var pos: [Float] = []
                    var idx: [UInt32] = []
                    var edge: [Float] = []
                    for l in line.links {
                        guard let uppers = pts[hi], uppers.indices.contains(l.upperLine) else { continue }
                        let upper = uppers[l.upperLine]
                        guard lower.indices.contains(l.segment), lower.indices.contains(l.segment + 1),
                              upper.indices.contains(l.a), upper.indices.contains(l.b) else { continue }
                        let l0 = lower[l.segment], l1 = lower[l.segment + 1], ua = upper[l.a], ub = upper[l.b]
                        let n = UInt32(pos.count / 3)
                        for v in [l0, l1, ua, ub] { pos.add3(v.x, v.y, v.z) }
                        idx.append(contentsOf: [n, n + 1, n + 2, n + 1, n + 3, n + 2])
                        edge.add3(ua.x, ua.y, ua.z); edge.add3(ub.x, ub.y, ub.z)
                    }
                    if pos.isEmpty { continue }
                    let colour = A3DColour.linear(A3DStyle.kindColour[line.kind] ?? A3DStyle.otherFront)
                    batches.append(A3DBatch(
                        "fronts", .triangles, positions: pos, colors: a3dSolidColours(pos.count / 3, colour, 0.4), indices: idx,
                        transparent: true, depthWrite: false, order: 5
                    ))
                    // The band's upper rim, lighter (web: colour lerped 35 % to white).
                    let rim = A3DColour.mix(colour, A3DRGB(1, 1, 1), 0.35)
                    batches.append(A3DBatch(
                        "fronts", .lines, positions: edge, colors: a3dSolidColours(edge.count / 3, rim, 0.9),
                        transparent: true, depthWrite: false, order: 7
                    ))
                }
            }
        }
        buildSymbols(levels[0], pts[levels[0]] ?? [])
    }

    /// Triangles (cold) and semicircles (warm) lying flat at the line's height, every ~90 km.
    private func buildSymbols(_ level: Int, _ lines: [[SIMD3<Double>]]) {
        var byKind: [String: [Float]] = ["cold": [], "warm": []]
        let spacing = 90.0
        let size = 0.9
        for (k, line) in s.frontLines(level).enumerated() {
            guard k < lines.count, var out = byKind[line.kind] else { continue }
            let pl = lines[k]
            var since = spacing / 2
            var sides: [Int: Int] = [:]
            for (sg, side) in line.symbols { sides[sg] = side }
            if pl.count >= 2 {
                for sg in 0..<(pl.count - 1) {
                    let a = pl[sg], b = pl[sg + 1]
                    since += hypot(b.x - a.x, b.z - a.z) * A3DProjection.kmPerUnit
                    guard let side = sides[sg], side != 0, since >= spacing else { continue }
                    since = 0
                    let dx = b.x - a.x, dz = b.z - a.z
                    let l0 = hypot(dx, dz)
                    let l = l0 > 0 ? l0 : 1
                    let tx = dx / l, tz = dz / l
                    // In scene axes the left normal of (tx, tz) is (tz, -tx).
                    let nx = tz * Double(side), nz = -tx * Double(side)
                    let cx = (a.x + b.x) / 2, cz = (a.z + b.z) / 2, y = (a.y + b.y) / 2 + 0.05
                    if line.kind == "cold" {
                        out.add3(cx - tx * size * 0.6, y, cz - tz * size * 0.6)
                        out.add3(cx + tx * size * 0.6, y, cz + tz * size * 0.6)
                        out.add3(cx + nx * size, y, cz + nz * size)
                    } else {
                        let n = 6
                        let r = size * 0.6
                        for q in 0..<n {
                            let a0 = Double.pi * Double(q) / Double(n)
                            let a1 = Double.pi * Double(q + 1) / Double(n)
                            out.add3(cx, y, cz)
                            out.add3(cx + (cos(a0) * tx + sin(a0) * nx) * r, y, cz + (cos(a0) * tz + sin(a0) * nz) * r)
                            out.add3(cx + (cos(a1) * tx + sin(a1) * nx) * r, y, cz + (cos(a1) * tz + sin(a1) * nz) * r)
                        }
                    }
                }
            }
            byKind[line.kind] = out
        }
        for kind in ["cold", "warm"] {
            guard let arr = byKind[kind], !arr.isEmpty else { continue }
            batches.append(A3DBatch(
                "fronts", .triangles, positions: arr,
                colors: a3dSolidColours(arr.count / 3, A3DColour.linear(A3DStyle.kindColour[kind]!), 1),
                transparent: true, order: 7, frontLevel: level
            ))
        }
    }

    // MARK: clouds and cells (web layers/clouds.ts)

    private func buildClouds() {
        let g = s.grid
        let w = g.nlon
        let nl = s.levels.count
        let cloudMin = Float(settings.cloudMin)
        var n = 0
        for l in 0..<nl { for c in s.cc[l] where c >= cloudMin { n += 1 } }
        let keepEvery = max(1, Int((Double(n) / Double(A3DStyle.maxPuffs)).rounded(.up)))
        let cap = min(n, A3DStyle.maxPuffs) + 1
        var pos: [Float] = [], col: [Float] = [], sizes: [Float] = [], cells: [Float] = []
        pos.reserveCapacity(cap * 3); col.reserveCapacity(cap * 4); sizes.reserveCapacity(cap)
        let icingOn = settings.on(.icing)
        var seen = 0
        for l in 0..<nl {
            let gh = s.gh[l], cc = s.cc[l], ph = s.phase[l], sh = s.shade[l]
            let below: [Float]? = l > 0 ? s.gh[l - 1] : nil
            let above: [Float]? = l < nl - 1 ? s.gh[l + 1] : nil
            for i in 0..<g.nlat {
                for j in 0..<w {
                    let q = i * w + j
                    let c = cc[q]
                    if !(c >= cloudMin) { continue }
                    defer { seen += 1 }
                    if seen % keepEvery != 0 { continue }
                    let hh = Double(gh[q])
                    if hh.isNaN { continue }
                    let lowB: Double, upB: Double
                    if let below { lowB = (hh + Double(below[q])) / 2 } else { lowB = hh - ((above.map { Double($0[q]) } ?? (hh + 600)) - hh) / 2 }
                    if let above { upB = (hh + Double(above[q])) / 2 } else { upB = hh + (hh - (below.map { Double($0[q]) } ?? (hh - 600))) / 2 }
                    let la = g.lat0 + Double(i) * g.dlat, lo = g.lon0 + Double(j) * g.dlon
                    let jl = la + (a3dHash(Double(i + l * 7), Double(j)) - 0.5) * g.dlat
                    let jo = lo + (a3dHash(Double(j), Double(i + l * 3)) - 0.5) * g.dlon
                    let jh = hh + (a3dHash(Double(q), Double(l)) - 0.5) * (upB - lowB) * 0.6
                    pos.add3(p.px(jo), h.y(jl, jo, jh), p.pz(jl))
                    let grey = A3DStyle.puffGrey(sh, q, jh)
                    let band = A3DStyle.coverBand(Double(c))
                    var ice = false
                    if let ph { let v = ph[q]; ice = !v.isNaN && (Int(v) & Self.icingBit) != 0 }
                    if icingOn && ice { col.add4(0.5, 0.78, 0.98, max(band.alpha, 0.45)) } else { col.add4(grey, grey, grey * 1.01, band.alpha) }
                    sizes.append(A3DStyle.cloudPuffSize * band.size)
                    cells.append(contentsOf: [Float(la), Float(lo), Float(lowB), Float(upB), c, ice ? 1 : 0])
                }
            }
        }
        puffs = sizes.count
        if puffs == 0 { return }
        batches.append(A3DBatch(
            "clouds", .points, positions: pos, colors: col, pointSizes: sizes,
            sprite: .soft, transparent: true, depthWrite: false, order: 0
        ))
        if settings.on(.cells) { buildCells(cells) }
    }

    /// Raw voxels: one translucent box per puff's cell and layer (web `buildCells`).
    private func buildCells(_ ci: [Float]) {
        let g = s.grid
        let sx = g.dlon * A3DProjection.cos47 * A3DProjection.kmPerDeg / A3DProjection.kmPerUnit * 0.96
        let sz = g.dlat * A3DProjection.kmPerDeg / A3DProjection.kmPerUnit * 0.96
        let n = ci.count / 6
        var pos: [Float] = [], col: [Float] = [], idx: [UInt32] = []
        pos.reserveCapacity(n * 24); col.reserveCapacity(n * 32); idx.reserveCapacity(n * 36)
        let icingOn = settings.on(.icing)
        for q in 0..<n {
            let la = Double(ci[q * 6]), lo = Double(ci[q * 6 + 1])
            let y0 = h.y(la, lo, Double(ci[q * 6 + 2]))
            let y1 = max(y0 + 0.05, h.y(la, lo, Double(ci[q * 6 + 3])))
            let cc = ci[q * 6 + 4]
            let icy = ci[q * 6 + 5] > 0
            let x = p.px(lo), z = p.pz(la)
            let gg: Float = 0.45 + 0.55 * (cc - 30) / 70
            let rgb = icingOn && icy ? A3DRGB(0.55 * gg, 0.8 * gg, 0.97 * gg) : A3DRGB(gg, gg, gg)
            let base = pos.count / 3
            for corner in 0..<8 {
                let cx = corner & 1 != 0 ? x + sx / 2 : x - sx / 2
                let cy = corner & 2 != 0 ? y1 : y0
                let cz = corner & 4 != 0 ? z + sz / 2 : z - sz / 2
                pos.add3(cx, cy, cz)
                col.add4(rgb.x, rgb.y, rgb.z, 0.22)
            }
            for f in Self.boxFaces { idx.append(UInt32(base + f)) }
        }
        batches.append(A3DBatch(
            "cells", .triangles, positions: pos, colors: col, indices: idx,
            transparent: true, depthWrite: false, order: 0
        ))
    }

    // MARK: sheets, precipitation, airports (web layers/surfaces.ts)

    private func buildSheet(_ layer: String, _ f: [Float]?, _ hex: Int) {
        guard let f else { return }
        let w = s.grid.nlon
        let hh = h
        let m = a3dLatticeMesh(s.grid, height: { i, j, la, lo in
            let v = Double(f[i * w + j])
            return v.isNaN ? .nan : hh.y(la, lo, v)
        }, colour: nil, stride: 2)
        if m.indices.isEmpty { return }
        let c = A3DColour.linear(hex)
        batches.append(A3DBatch(
            layer, .triangles, positions: m.positions, colors: a3dSolidColours(m.positions.count / 3, c, 0.2), indices: m.indices,
            transparent: true, depthWrite: false, order: 0
        ))
        batches.append(A3DBatch(
            layer, .lines, positions: m.positions, colors: a3dSolidColours(m.positions.count / 3, c, 0.08), indices: a3dWireframe(m.indices),
            transparent: true, order: 0
        ))
    }

    /// Falling drops (#1099): one line per drop, from the lowest cloud level (>= 30 %) to the
    /// ground. Positions hold (x, ground, z); `fall` holds (span, seed, speed, tail) per vertex and
    /// the renderer's shader moves the drop with time (web `precipDrops`).
    private func buildPrecip() {
        guard let tp = s.tp else { return }
        let g = s.grid
        let w = g.nlon
        var n = 0
        for r in tp { n += A3DStyle.dropsPerCell(r) }
        let keepEvery = max(1, (n + A3DStyle.maxDrops - 1) / A3DStyle.maxDrops)
        var seen = 0
        var sets: [Bool: (pos: [Float], fall: [Float], col: [Float])] = [false: ([], [], []), true: ([], [], [])]
        let vs = h.vs
        for i in 0..<g.nlat {
            for j in 0..<w {
                let k = i * w + j
                let nd = A3DStyle.dropsPerCell(tp[k])
                if nd == 0 { continue }
                let la = g.lat0 + Double(i) * g.dlat, lo = g.lon0 + Double(j) * g.dlon
                var top = Double.nan
                for l in s.levels.indices where s.cc[l][k] >= 30 { top = Double(s.gh[l][k]); break }
                if top.isNaN { top = 1500 }
                var code = 1
                if let pt = s.ptype { let v = pt[k]; code = v.isNaN ? 1 : Int(v.rounded()) }
                if A3DStyle.ptype[code] == nil { code = 1 }
                let f = A3DStyle.precipFall[code]!
                let c = A3DColour.linear(A3DStyle.ptype[code]!.hex)
                var bucket = sets[f.sway]!
                for q in 0..<nd {
                    defer { seen += 1 }
                    if seen % keepEvery != 0 { continue }
                    let jl = la + (a3dHash(Double(k), Double(q)) - 0.5) * g.dlat
                    let jo = lo + (a3dHash(Double(q), Double(k)) - 0.5) * g.dlon
                    let x = p.px(jo), z = p.pz(jl)
                    let g0 = h.ground(jl, jo)
                    let span = max(h.y(jl, jo, top) - g0, A3DStyle.precipMinSpanM * vs)
                    let seed = a3dHash(Double(q) + 0.5, Double(k) + 0.5)
                    let speed = f.speedM * vs
                    let tail = min(f.tailM * vs, span / 2)
                    bucket.pos.add3(x, g0, z); bucket.pos.add3(x, g0, z)
                    bucket.fall += [Float(span), Float(seed), Float(speed), 0, Float(span), Float(seed), Float(speed), Float(tail)]
                    bucket.col.add4(c.x, c.y, c.z, A3DStyle.precipOpacity); bucket.col.add4(c.x, c.y, c.z, A3DStyle.precipOpacity)
                    drops += 1
                }
                sets[f.sway] = bucket
            }
        }
        for sway in [false, true] {
            guard let bucket = sets[sway], !bucket.pos.isEmpty else { continue }
            batches.append(A3DBatch(
                "precip", .lines, positions: bucket.pos, colors: bucket.col, transparent: true, order: 0,
                fall: bucket.fall, fallSway: sway ? A3DStyle.precipSwayUnits : 0
            ))
        }
    }

    private func buildAirports() {
        if dots.isEmpty { return }
        var pos: [Float] = [], col: [Float] = []
        for a in dots {
            pos.add3(p.px(a.lon), h.ground(a.lat, a.lon) + 0.45, p.pz(a.lat))
            let c = A3DColour.linear(A3DStyle.flightCategory[a.category] ?? A3DStyle.flightCategoryUnknown)
            col.add4(c.x, c.y, c.z, 1)
        }
        airportPositions = pos
        // A pale disc under each dot: a light ring that keeps VFR green readable on land.
        batches.append(A3DBatch(
            "airports", .points, positions: pos,
            colors: a3dSolidColours(dots.count, A3DColour.linear(0xf4f6f7), 0.85), pointSizes: Array(repeating: 2.9, count: dots.count),
            sprite: .soft, transparent: true, depthWrite: false, order: 4
        ))
        batches.append(A3DBatch(
            "airports", .points, positions: pos, colors: col, pointSizes: Array(repeating: 2.3, count: dots.count),
            sprite: .disc, transparent: true, alphaTest: 0.35, order: 5
        ))
    }

    // MARK: convection (web layers/convection.ts)

    private func buildConvection() {
        let towers = s.header.towers.sorted { $0.topM > $1.topM }
        if towers.isEmpty { return }
        let u3 = s.u[300], v3 = s.v[300]
        let shared = A3DCbMesh()
        var fuzz: [Float] = [], fuzzCol: [Float] = [], shadow: [Float] = []
        var flashes: [A3DLightning.Flash] = []
        var nLabels = 0
        for t in towers {
            let r = min(7, max(1.1, (t.areaKm2 / Double.pi).squareRoot() / A3DProjection.kmPerUnit * 0.6))
            let base = t.baseM ?? 0
            let top = t.topM
            let x = p.px(t.lon), z = p.pz(t.lat)
            let ua = u3.map { a3dBilinear($0, s.grid, t.lat, t.lon) } ?? 0
            let va = v3.map { a3dBilinear($0, s.grid, t.lat, t.lon) } ?? 0
            let uu = ua.isNaN ? 0 : ua, vv = va.isNaN ? 0 : va
            let sp0 = hypot(uu, vv)
            let sp = sp0 > 0 ? sp0 : 1
            // Scene x is east, scene z is south: downwind is (u, -v).
            let wx = uu / sp, wz = -vv / sp
            let heading = atan2(vv / sp, uu / sp)
            let anvil = top > Self.anvilMinTopM
            let yBase = h.y(t.lat, t.lon, base)
            let yTop = h.y(t.lat, t.lon, top)
            let yNeck = anvil ? h.y(t.lat, t.lon, top - Self.anvilDepthM) : yTop
            let span = max(0.2, yTop - yBase)
            let shades = (t.strength.flatMap { A3DStyle.cbShades[$0] } ?? A3DStyle.cbUnknown).map(A3DColour.linear)
            let cBase = shades[0], cMid = shades[1], cTop = shades[2], cAnvil = shades[3]
            let own = t.lightning == true
            let mesh = own ? A3DCbMesh() : shared
            func shade(_ y: Double) -> A3DRGB {
                let f = min(1, max(0, (y - yBase) / span))
                return f < 0.5 ? A3DColour.mix(cBase, cMid, f / 0.5) : A3DColour.mix(cMid, cTop, (f - 0.5) / 0.5)
            }
            let rCol = max(1.3, r * 0.9)
            let hgt = max(0.2, yNeck - yBase)
            let nb = max(4, min(14, Int((hgt / (rCol * 0.8)).rounded())))
            let step = hgt / Double(nb)
            for k in 0..<nb {
                let kd = Double(k)
                let f = (kd + 0.5) / Double(nb)
                let cy = yBase + step * (kd + 0.5)
                let rb = rCol * (0.65 + 0.6 * f) * (0.9 + 0.2 * a3dHash(kd, x))
                let jx = (a3dHash(kd * 2.3, z) - 0.5) * rCol * 0.35
                let jz = (a3dHash(kd * 3.1, x) - 0.5) * rCol * 0.35
                mesh.billow(
                    x + jx, cy, z + jz, rb, step * 1.05 + rb * 0.3, rb,
                    yaw: a3dHash(kd, z) * Double.pi, bump: 0.16, seed: kd * 1.7 + x, lo: shade(cy - step), hi: shade(cy + step)
                )
                if f > 0.45 {
                    for q in 0..<2 {
                        let qd = Double(q)
                        let a = a3dHash(kd * 5.3 + qd, z) * Double.pi * 2
                        let rs = rb * (0.5 + 0.25 * a3dHash(qd, kd))
                        mesh.billow(
                            x + jx + cos(a) * rb * 0.75, cy + step * 0.2, z + jz + sin(a) * rb * 0.75,
                            rs, max(rs, step * 0.5), rs, yaw: a, bump: 0.25, seed: kd * 3.1 + qd,
                            lo: shade(cy - step * 0.3), hi: shade(cy + step * 0.7)
                        )
                    }
                }
            }
            let capR = rCol * 1.15
            let rA = max(3, r * 2.6)
            if anvil {
                let ah = max(0.6, yTop - yNeck)
                mesh.billow(
                    x + wx * rA * 0.45, yNeck + ah * 0.3, z + wz * rA * 0.45, rA * 1.3, ah * 0.8, rA * 0.85,
                    yaw: heading, bump: 0.1, seed: x + z, lo: shade(yNeck - ah), hi: cAnvil
                )
                mesh.billow(x, yNeck + ah * 0.7, z, capR * 0.7, ah * 0.6, capR * 0.7, yaw: 0, bump: 0.2, seed: x * 2, lo: cMid, hi: cTop)
            } else {
                mesh.billow(x, yNeck, z, capR, max(capR * 0.8, step * 0.7), capR, yaw: 0, bump: 0.25, seed: x * 3, lo: shade(yNeck - step), hi: cTop)
            }
            if own {
                let batch = mesh.batch()
                batches.append(batch)
                flashes.append(A3DLightning.Flash(
                    body: batch, x: x, z: z, yLo: yBase + (yNeck - yBase) * 0.25, yHi: yNeck,
                    size: max(rCol * 4, (anvil ? rA : rCol) * 2.2), density: t.lightningMax ?? 0.05, seed: x * 7.1 + z
                ))
            }
            // Soft puffs on the silhouette, so the edge reads as cloud rather than a solid.
            let nFuzz = 24 + Int(min(48, t.areaKm2 / 400).rounded())
            for q in 0..<nFuzz {
                let qd = Double(q)
                let hh = a3dHash(qd, x * 1.3)
                let y = yBase + hh * (yTop - yBase)
                let a = a3dHash(qd * 3.1, z) * Double.pi * 2
                let atAnvil = anvil && y > yNeck
                let rad = atAnvil ? rA * 1.1 : rCol * (0.8 + 0.35 * hh)
                let ox = atAnvil ? wx * rA * 0.45 : 0
                let oz = atAnvil ? wz * rA * 0.45 : 0
                fuzz.add3(x + cos(a) * rad + ox, y, z + sin(a) * rad + oz)
                let c = shade(y)
                fuzzCol.add4(c.x, c.y, c.z, 0.75)
            }
            // Shadow on the ground under the cloud.
            let gy = h.ground(t.lat, t.lon) + 0.08
            let sr = max(rCol * 1.3, r * 1.1)
            let seg = 24
            for k in 0..<seg {
                let a0 = Double(k) / Double(seg) * Double.pi * 2
                let a1 = Double(k + 1) / Double(seg) * Double.pi * 2
                shadow.add3(x, gy, z)
                shadow.add3(x + cos(a0) * sr, gy, z + sin(a0) * sr)
                shadow.add3(x + cos(a1) * sr, gy, z + sin(a1) * sr)
            }
            if nLabels < Self.maxCbLabels {
                nLabels += 1
                labels.append(A3DLabel(
                    layer: "convection", text: "CB FL\(Int((top * Self.ftPerM / 100).rounded()))", colour: 0xe9eef1, size: 12,
                    x: Float(x), y: Float(yTop + 3), z: Float(z)
                ))
            }
        }
        if !shared.isEmpty { batches.append(shared.batch()) }
        if !fuzz.isEmpty {
            batches.append(A3DBatch(
                "convection", .points, positions: fuzz, colors: fuzzCol, pointSizes: Array(repeating: 3.6, count: fuzz.count / 3),
                sprite: .soft, transparent: true, depthWrite: false, order: 0
            ))
        }
        if !shadow.isEmpty {
            batches.append(A3DBatch(
                "convection", .triangles, positions: shadow, colors: a3dSolidColours(shadow.count / 3, A3DRGB(0, 0, 0), 0.28),
                transparent: true, depthWrite: false, order: 0
            ))
        }
        if !flashes.isEmpty {
            let fx = A3DLightning(flashes)
            lightning = fx
            batches.append(contentsOf: fx.halos)
        }
    }
}
