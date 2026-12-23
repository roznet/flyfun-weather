import Foundation

// A flight's route in the 3D Synoptic view (#1089): payload, time and camera rules, and the
// route's draw batches. Port of the web's `atmos3d/route.ts` (rules) and `layers/route.ts`
// (drawing): same constants, same names, so the three clients agree on the shared fixture
// (web/tests/fixtures/atmos3d/route.json). The server places the briefing's climb / cruise /
// descent path on its route (`GET /api/flights/{id}/packs/{ts}/route-3d`); nothing is computed
// here but interpolation between its samples. Mirrors the Android `A3DRoute.kt`.

/// One path sample: `[lat, lon, altitude_ft, time_s, distance_nm]` on the wire, distance order.
nonisolated struct A3DRouteSample: Decodable, Equatable, Sendable {
    let lat, lon, altFt, timeS, distNm: Double

    init(lat: Double, lon: Double, altFt: Double, timeS: Double, distNm: Double) {
        self.lat = lat
        self.lon = lon
        self.altFt = altFt
        self.timeS = timeS
        self.distNm = distNm
    }

    init(from decoder: Decoder) throws {
        var c = try decoder.unkeyedContainer()
        lat = try c.decode(Double.self)
        lon = try c.decode(Double.self)
        altFt = try c.decode(Double.self)
        timeS = try c.decode(Double.self)
        distNm = try c.decode(Double.self)
    }
}

/// The route payload (web `Route3D`). `samples` is empty (and `note` says why) when the
/// briefing has no flight path.
nonisolated struct A3DRoute3D: Decodable, Equatable, Sendable {
    let origin: String?
    let destination: String?
    let departureTime: String
    let cruiseAltitudeFt: Double?
    let flightPathMode: String?
    let preset: String?
    let tocNm: Double?
    let todNm: Double?
    let totalNm: Double?
    let peakFt: Double?
    let durationS: Double?
    let samples: [A3DRouteSample]
    let note: String?
    /// Whether the NEWEST 3D run has the departure step: the rule of app versions from before
    /// #1142, kept for them. Read only when `atmos3dKeptCovered` is missing (an older server).
    let atmos3dCovered: Bool?
    /// Whether a kept 3D run, the newest or an older one, has the step the view opens on
    /// (`Atmos3DChooser.nearDeparture`, #1142). Nil with `atmos3dCovered` nil counts as covered;
    /// when false the entry button is greyed out with `atmos3dNote` and the chip shows it.
    let atmos3dKeptCovered: Bool?
    let atmos3dNote: String?

    enum CodingKeys: String, CodingKey {
        case origin, destination, preset, samples, note
        case departureTime = "departure_time"
        case cruiseAltitudeFt = "cruise_altitude_ft"
        case flightPathMode = "flight_path_mode"
        case tocNm = "toc_nm"
        case todNm = "tod_nm"
        case totalNm = "total_nm"
        case peakFt = "peak_ft"
        case durationS = "duration_s"
        case atmos3dCovered = "atmos3d_covered"
        case atmos3dKeptCovered = "atmos3d_kept_covered"
        case atmos3dNote = "atmos3d_note"
    }

    init(
        origin: String?, destination: String?, departureTime: String, samples: [A3DRouteSample], note: String? = nil,
        cruiseAltitudeFt: Double? = nil, atmos3dCovered: Bool? = nil, atmos3dKeptCovered: Bool? = nil,
        atmos3dNote: String? = nil
    ) {
        self.origin = origin
        self.destination = destination
        self.departureTime = departureTime
        self.cruiseAltitudeFt = cruiseAltitudeFt
        self.flightPathMode = nil
        self.preset = nil
        self.tocNm = nil
        self.todNm = nil
        self.totalNm = nil
        self.peakFt = nil
        self.durationS = nil
        self.samples = samples
        self.note = note
        self.atmos3dCovered = atmos3dCovered
        self.atmos3dKeptCovered = atmos3dKeptCovered
        self.atmos3dNote = atmos3dNote
    }

    /// Whether there is a path to draw.
    var drawable: Bool { samples.count > 1 }

    /// Why the 3D view cannot show this flight's weather (no kept run has its departure step),
    /// or nil when it can. `atmos3d_kept_covered` wins; without it (an older server),
    /// `atmos3d_covered`; neither counts as covered.
    var uncoveredNote: String? {
        (atmos3dKeptCovered ?? atmos3dCovered) == false
            ? (atmos3dNote ?? "3D weather for this flight is no longer available") : nil
    }
}

/// Where a route comes from: the flight and the briefing pack (`<flight_id>/<pack timestamp>`,
/// the web's `syn.route`).
nonisolated struct A3DRouteRef: Hashable, Sendable {
    let flightId: String
    let packTimestamp: String

    var token: String { "\(flightId)/\(packTimestamp)" }

    init(flightId: String, packTimestamp: String) {
        self.flightId = flightId
        self.packTimestamp = packTimestamp
    }

    /// From `syn.route`: split at the first `/` (the pack timestamp has none).
    init?(token: String?) {
        guard let token, let cut = token.firstIndex(of: "/"), cut != token.startIndex else { return nil }
        let ts = String(token[token.index(after: cut)...])
        guard !ts.isEmpty else { return nil }
        self.init(flightId: String(token[..<cut]), packTimestamp: ts)
    }
}

/// The route's ends and drawn heights (pressure dip included), for the route cameras.
nonisolated struct A3DRouteFrame: Equatable, Sendable {
    let ax, az, bx, bz, yLo, yHi: Double

    func orbits(aspect: Double) -> (side: A3DOrbit, above: A3DOrbit) {
        A3DRoute.orbits(ax, az, bx, bz, yLo: yLo, yHi: yHi, aspect: aspect)
    }
}

nonisolated enum A3DRoute {
    /// Route parts further than this from the scene's valid time are faded.
    static let fadeH = 1.5
    /// The route cameras frame the route (or this span, centred on a shorter one) at
    /// `frameFraction` of the view, so the weather around shows.
    static let minFrameNm = 250.0
    static let frameFraction = 1.0 / 3
    /// "Route: side" looks down on the route from this far above the horizon.
    static let sideElevationDeg = 20.0
    /// "Route: above": a steeper look-down.
    static let aboveElevationDeg = 50.0

    static let colour = 0xffc21a
    /// Tube radius as a fraction of the route camera's distance: the same thickness on screen
    /// for a short or a long route at its own framing.
    static let tubeRPerR = 0.0045
    static let xrayOpacity: Float = 0.35
    static let ftToM = 0.3048

    static func departureMs(_ r: A3DRoute3D) -> Int64? { A3DTime.ms(r.departureTime) }

    static func durationS(_ r: A3DRoute3D) -> Double { r.samples.last?.timeS ?? 0 }

    /// Position on the path `t` seconds after departure; nil outside the flight.
    static func positionAt(_ r: A3DRoute3D, _ t: Double) -> (lat: Double, lon: Double, altFt: Double)? {
        let s = r.samples
        guard s.count >= 2, t >= s[0].timeS, t <= s[s.count - 1].timeS else { return nil }
        for i in 1..<s.count {
            if s[i].timeS < t { continue }
            let a = s[i - 1], b = s[i]
            let f = b.timeS == a.timeS ? 0 : (t - a.timeS) / (b.timeS - a.timeS)
            return (a.lat + (b.lat - a.lat) * f, a.lon + (b.lon - a.lon) * f, a.altFt + (b.altFt - a.altFt) * f)
        }
        return nil
    }

    /// Whether a sample is within the fade window of the scene's time (nil: no scene time).
    static func nearSceneTime(_ tS: Double, _ sceneT: Double?) -> Bool {
        guard let sceneT else { return true }
        return abs(tS - sceneT) <= fadeH * 3600
    }

    /// The run's step (hours after init, a multiple of `stride`) nearest `targetMs`; a tie goes
    /// to the earlier step. Nil when outside `[0, maxH]`.
    static func nearestStepHour(initMs: Int64, targetMs: Int64, stride: Int, maxH: Int) -> Int? {
        let k = (Double(targetMs - initMs) / 3_600_000 / Double(stride) - 0.5).rounded(.up)
        let h = Int(k) * stride
        return h >= 0 && h <= maxH ? h : nil
    }

    /// "aircraft at +0:40", "aircraft not yet departed (0:20 to go)", "aircraft landed 0:10 ago".
    static func aircraftText(_ r: A3DRoute3D, sceneValidMs: Int64) -> String {
        func hm(_ s: Double) -> String {
            let m = Int((abs(s) / 60).rounded())
            return "\(m / 60):\(String(format: "%02d", m % 60))"
        }
        let t = Double(sceneValidMs - (departureMs(r) ?? sceneValidMs)) / 1000
        let dur = durationS(r)
        if t < 0 { return "aircraft not yet departed (\(hm(-t)) to go)" }
        if t > dur { return "aircraft landed \(hm(t - dur)) ago" }
        return "aircraft at +\(hm(t))"
    }

    /// The two route cameras. Inputs in scene units: route ends (x, z), the lowest ground and
    /// highest path point as drawn (pressure dip included), and the view's aspect. "Route: side"
    /// looks square onto the route with departure on the left.
    static func orbits(
        _ ax: Double, _ az: Double, _ bx: Double, _ bz: Double, yLo: Double, yHi: Double, aspect: Double
    ) -> (side: A3DOrbit, above: A3DOrbit) {
        let dx = bx - ax, dz = bz - az
        let len = hypot(dx, dz)
        let minLen = minFrameNm * 1.852 / A3DProjection.kmPerUnit
        let a = max(aspect, 0.1)
        let need = max(len, minLen, (yHi - yLo) * a) / frameFraction
        let r = need / (2 * tan(A3DOrbit.fovDeg * Double.pi / 360) * a)
        // The camera sits at (sin th, cos th) ∝ (−dz, dx) from the target: on the right of the
        // direction of flight, looking across it, so departure is on the left (an eastbound route
        // seen from the south, +z being south).
        let th = atan2(-dz, dx)
        func ph(_ e: Double) -> Double { (90 - e) * Double.pi / 180 }
        let tx = (ax + bx) / 2, ty = (yLo + yHi) / 2, tz = (az + bz) / 2
        return (
            A3DOrbit(tx: tx, ty: ty, tz: tz, r: r, th: th, ph: ph(sideElevationDeg)),
            A3DOrbit(tx: tx, ty: ty, tz: tz, r: r * 1.1, th: th, ph: ph(aboveElevationDeg))
        )
    }

    /// The route chip's text after the airports: "scene 09:00Z · aircraft at +0:40", the reason
    /// there is no path, or why no 3D run covers the flight any more.
    static func chipText(_ r: A3DRoute3D, sceneValid: String?) -> String {
        guard r.drawable else { return r.note ?? "no flight path in this briefing" }
        if let why = r.uncoveredNote { return why }
        guard let valid = sceneValid, let ms = A3DTime.ms(valid) else { return "" }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "HH:mm"
        return "scene \(f.string(from: Date(timeIntervalSince1970: Double(ms) / 1000)))Z · \(aircraftText(r, sceneValidMs: ms))"
    }

    // MARK: Drawing (web layers/route.ts)

    private struct P {
        let x, y, z, g, t: Double
    }

    /// The route's batches on the scene's heights (`h.y` = the clouds' dipped paper, `h.ground`
    /// = the drawn ground): a tube at true altitude with an x-ray copy drawn without depth test
    /// (without it the route vanishes inside cloud and terrain), a translucent curtain down to the
    /// ground, the aircraft at the scene's valid time, and white stems at departure, arrival and
    /// under the aircraft. Samples more than `fadeH` from the scene time are faded. `sceneT`: the
    /// scene's valid time in seconds after departure. `camR`: the route camera's distance.
    static func batches(_ r: A3DRoute3D, heights h: A3DHeights, sceneT: Double?, camR: Double) -> [A3DBatch] {
        let proj = A3DProjection.self
        let pts = r.samples.map { s in
            P(x: proj.px(s.lon), y: h.y(s.lat, s.lon, s.altFt * ftToM), z: proj.pz(s.lat), g: h.ground(s.lat, s.lon), t: s.timeS)
        }
        guard pts.count >= 2 else { return [] }
        var out: [A3DBatch] = []
        let radius = max(0.03, camR * tubeRPerR)
        let c = A3DColour.linear(colour)

        func flush(_ run: [P], near: Bool) {
            guard run.count >= 2 else { return }
            let opacity: Float = near ? 1 : 0.25
            let tb = a3dTube(run.map { SIMD3($0.x, $0.y, $0.z) }, r: radius, sides: 6)
            let n = tb.positions.count / 3
            out.append(A3DBatch(
                "route", .triangles, positions: tb.positions, colors: a3dSolidColours(n, c, opacity), indices: tb.indices,
                transparent: opacity < 1, depthWrite: opacity >= 1, cull: .back, order: 10
            ))
            // The x-ray copy: through cloud and terrain, drawn last.
            out.append(A3DBatch(
                "route", .triangles, positions: tb.positions, colors: a3dSolidColours(n, c, opacity * xrayOpacity),
                indices: tb.indices, transparent: true, depthWrite: false, depthTest: false, cull: .back, order: 20
            ))
            var pos: [Float] = []
            for i in 1..<run.count {
                let a = run[i - 1], b = run[i]
                pos.add3(a.x, a.g, a.z); pos.add3(b.x, b.g, b.z); pos.add3(b.x, b.y, b.z)
                pos.add3(a.x, a.g, a.z); pos.add3(b.x, b.y, b.z); pos.add3(a.x, a.y, a.z)
            }
            out.append(A3DBatch(
                "route", .triangles, positions: pos, colors: a3dSolidColours(pos.count / 3, c, near ? 0.16 : 0.05),
                transparent: true, depthWrite: false, order: 9
            ))
        }

        // Runs of near / far samples, sharing their boundary sample.
        var run = [pts[0]]
        var cur = nearSceneTime(pts[0].t, sceneT)
        for i in 1..<pts.count {
            run.append(pts[i])
            let n = nearSceneTime(pts[i].t, sceneT)
            if n != cur {
                flush(run, near: cur)
                run = [pts[i]]
                cur = n
            }
        }
        flush(run, near: cur)

        // Stems at departure, arrival and under the aircraft, so they read against the ground.
        var stems: [Float] = []
        for p in [pts[0], pts[pts.count - 1]] {
            stems.add3(p.x, p.g, p.z); stems.add3(p.x, p.y + radius * 4, p.z)
        }
        if let sceneT, let at = positionAt(r, sceneT) {
            let x = proj.px(at.lon), y = h.y(at.lat, at.lon, at.altFt * ftToM), z = proj.pz(at.lat)
            let sph = a3dSphere(SIMD3(x, y, z), r: radius * 3, widthSegments: 16, heightSegments: 12)
            let n = sph.positions.count / 3
            let white = A3DRGB(1, 1, 1)
            out.append(A3DBatch(
                "route", .triangles, positions: sph.positions, colors: a3dSolidColours(n, white, 1), indices: sph.indices,
                cull: .back, order: 11
            ))
            out.append(A3DBatch(
                "route", .triangles, positions: sph.positions, colors: a3dSolidColours(n, white, 0.45), indices: sph.indices,
                transparent: true, depthWrite: false, depthTest: false, cull: .back, order: 21
            ))
            stems.add3(x, h.ground(at.lat, at.lon), z); stems.add3(x, y, z)
        }
        out.append(A3DBatch(
            "route", .lines, positions: stems, colors: a3dSolidColours(stems.count / 3, A3DRGB(1, 1, 1), 0.7),
            transparent: true, order: 12
        ))
        return out
    }

    /// The route cameras' frame on the scene's heights: ends, lowest ground and highest path point.
    static func frame(_ r: A3DRoute3D, heights h: A3DHeights) -> A3DRouteFrame? {
        guard let a = r.samples.first, let b = r.samples.last, r.drawable else { return nil }
        var yLo = Double.infinity, yHi = -Double.infinity
        for s in r.samples {
            yLo = min(yLo, h.ground(s.lat, s.lon))
            yHi = max(yHi, h.y(s.lat, s.lon, s.altFt * ftToM))
        }
        let p = A3DProjection.self
        return A3DRouteFrame(ax: p.px(a.lon), az: p.pz(a.lat), bx: p.px(b.lon), bz: p.pz(b.lat), yLo: yLo, yHi: yHi)
    }
}

/// A UV sphere (three.js `SphereGeometry`), outward-facing counter-clockwise triangles.
nonisolated func a3dSphere(_ c: SIMD3<Double>, r: Double, widthSegments: Int, heightSegments: Int)
    -> (positions: [Float], indices: [UInt32]) {
    var pos: [Float] = []
    var idx: [UInt32] = []
    let w = widthSegments, hs = heightSegments
    for iy in 0...hs {
        let v = Double(iy) / Double(hs)
        for ix in 0...w {
            let u = Double(ix) / Double(w)
            let x = -r * cos(u * 2 * Double.pi) * sin(v * Double.pi)
            let y = r * cos(v * Double.pi)
            let z = r * sin(u * 2 * Double.pi) * sin(v * Double.pi)
            pos.add3(c.x + x, c.y + y, c.z + z)
        }
    }
    for iy in 0..<hs {
        for ix in 0..<w {
            let a = iy * (w + 1) + ix + 1
            let b = iy * (w + 1) + ix
            let cc = (iy + 1) * (w + 1) + ix
            let d = (iy + 1) * (w + 1) + ix + 1
            if iy != 0 { idx.append(contentsOf: [a, b, d].map { UInt32($0) }) }
            if iy != hs - 1 { idx.append(contentsOf: [b, cc, d].map { UInt32($0) }) }
        }
    }
    return (pos, idx)
}
