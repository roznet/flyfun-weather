import Foundation

// Seasonal visitor (#1111, web `seasonal-path.ts` + `layers/seasonal.ts`): on steps valid on 24 or
// 25 December (UTC) a small model built from primitives in code flies a random wandering path above
// all the step's weather, eased back towards the middle near the lattice edge. It does not follow
// the wind: a December jet pinned it on the downwind edge.
// Not weather. The model is unlit vertex colours with the web's fixed light baked in; each frame
// the few thousand vertices are moved here and re-uploaded (like the wind ribbons). With reduced
// motion it is parked and still. Same rules as the Android `A3DSeasonal.kt`.

/// The pure flight rules, line for line with the web's `seasonal-path.ts`.
nonisolated enum A3DSeasonalPath {
    /// Height used when the step has no cloud level, m.
    static let fallbackM = 9000.0
    /// Clearance above the step's highest weather (cloud levels, tower tops), m.
    static let clearanceM = 2000.0
    /// Ground speed, degrees of latitude per second.
    static let degPerS = 0.6
    /// Heading random walk; kicks scale with the square root of dt, so the frame rate does not matter.
    static let wander = 0.9
    /// Margin from the lattice edge, degrees, over which the pull home grows from nothing to full.
    static let edgeDeg = 8.0
    /// Turn rate towards the middle at the edge itself, rad/s.
    static let turnRate = 1.6

    struct State: Equatable {
        var lat: Double
        var lon: Double
        var heading: Double
        var track: Double
        var turn: Double
    }

    /// Whether a valid time (ISO) is on 24 or 25 December, UTC.
    static func isDay(_ validIso: String?) -> Bool {
        guard let ms = A3DTime.ms(validIso) else { return false }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "UTC")!
        let c = cal.dateComponents([.month, .day], from: Date(timeIntervalSince1970: Double(ms) / 1000))
        return c.month == 12 && (c.day == 24 || c.day == 25)
    }

    /// The one height it flies at on a step, m: above the top level's geopotential anywhere and
    /// every tower top, so no cloud hides it.
    static func cruiseM(topGh: [Float]?, towerTops: [Double]) -> Double {
        var top = fallbackM
        for h in topGh ?? [] where Double(h) > top { top = Double(h) }
        for t in towerTops where t.isFinite && t > top { top = t }
        return top + clearanceM
    }

    static func start(_ g: A3DGrid) -> State {
        State(lat: (g.lat0 + g.latMax) / 2, lon: (g.lon0 + g.lonMax) / 2, heading: .pi / 2, track: .pi / 2, turn: 0)
    }

    static func angleTo(_ a: Double, _ b: Double) -> Double {
        var d = (b - a).truncatingRemainder(dividingBy: 2 * .pi)
        if d > .pi { d -= 2 * .pi }
        if d < -.pi { d += 2 * .pi }
        return d
    }

    /// How far into the edge margin a point is: 0 at `edgeDeg` or more from every side, 1 on the edge.
    static func edgeness(_ g: A3DGrid, _ lat: Double, _ lon: Double) -> Double {
        let near = min(lat - g.lat0, g.latMax - lat, lon - g.lon0, g.lonMax - lon)
        return min(1, max(0, 1 - near / edgeDeg))
    }

    /// One frame. `rand` returns [0, 1).
    static func step(_ s: inout State, _ g: A3DGrid, dt: Double, rand: () -> Double) {
        let midLat = (g.lat0 + g.latMax) / 2, midLon = (g.lon0 + g.lonMax) / 2
        let edge = edgeness(g, s.lat, s.lon)
        if edge > 0 {
            // Turn towards the middle, harder the closer to the edge, while the wander fades out.
            let home = atan2((midLon - s.lon) * cos(s.lat * .pi / 180), midLat - s.lat)
            let d = angleTo(s.heading, home)
            s.heading += (d < 0 ? -1 : d > 0 ? 1 : 0) * min(abs(d), turnRate * edge * dt)
        }
        s.heading += (rand() - 0.5) * 2 * wander * (1 - edge) * max(0, dt).squareRoot()
        let dist = degPerS * dt
        s.lat += cos(s.heading) * dist
        s.lon += sin(s.heading) * dist / max(0.2, cos(s.lat * .pi / 180))
        s.lat = min(g.latMax, max(g.lat0, s.lat))
        s.lon = min(g.lonMax, max(g.lon0, s.lon))
        // The model follows the heading, eased so it does not snap round.
        let turn = angleTo(s.track, s.heading) * min(1, dt * 3)
        s.track += turn
        s.turn = dt > 0 ? turn / dt : 0
    }
}

/// Builds the model once (local vertices per node) and poses it each frame.
nonisolated final class A3DSeasonal: @unchecked Sendable {
    /// Model length is about 6.5 model units; one model unit is this many scene units at the overview
    /// (1 unit = 20 km): about 300 km nose to tail, as on the web.
    static let sizeAtOverview = 2.4
    static let trailCount = 48
    static let trailDt = 0.06
    static let layer = "seasonal"

    /// One rigid part of the model: vertices in its node's frame.
    private struct Node {
        var parent: Int?
        /// Fixed offset in the parent frame.
        var offset: SIMD3<Float>
    }

    private var nodes: [Node] = []
    /// Per vertex: node index and local position.
    private var vNode: [Int] = []
    private var local: [Float] = []
    /// Team animals: root node and four hip nodes, with a gallop phase.
    private var team: [(root: Int, legs: [Int], phase: Double)] = []
    private var reinLocal: [Float] = []

    let mesh: A3DBatch
    let reins: A3DBatch
    let glow: A3DBatch
    let trail: A3DBatch
    var batches: [A3DBatch] { [mesh, reins, glow, trail] }

    private let still: Bool
    private var state: A3DSeasonalPath.State?
    private var data: A3DStepData?
    /// The step's cruise height, m (above all its weather).
    private var cruiseM = 0.0
    private var y: (Double, Double, Double) -> Double = { _, _, _ in 0 }
    private var t = 0.0
    private var trailN = 0
    private var trailAcc = 0.0
    private var trailPos: [Float]
    private var rng = A3DSeededRandom(seed: 1111)
    private var day = false
    /// Camera distance, for the size.
    var radius = 250.0

    init(reducedMotion: Bool) {
        still = reducedMotion
        trailPos = Array(repeating: 0, count: Self.trailCount * 3)
        var colours: [Float] = []
        var indices: [UInt32] = []
        Self.buildModel(into: &nodes, vNode: &vNode, local: &local, colours: &colours, indices: &indices, team: &team)
        mesh = A3DBatch(Self.layer, .triangles, positions: local, colors: colours, indices: indices, order: 8)
        let goldL = A3DColour.linear(Self.gold)
        for (x, z) in Self.teamXZ { reinLocal += [0, 0.6, -0.7, Float(x), 0.7, Float(z) + 0.2] }
        reins = A3DBatch(
            Self.layer, .lines, positions: reinLocal,
            colors: Array((0..<(reinLocal.count / 3)).flatMap { _ in [goldL.x, goldL.y, goldL.z, 1] }), order: 8
        )
        let glowC = A3DColour.linear(0xffd27a)
        glow = A3DBatch(
            Self.layer, .points, positions: [0, 0, 0], colors: [glowC.x, glowC.y, glowC.z, 0.45], pointSizes: [4.5],
            sprite: .soft, transparent: true, depthWrite: false, additive: true, order: 9
        )
        trail = A3DBatch(
            Self.layer, .points, positions: trailPos, colors: Array(repeating: 0, count: Self.trailCount * 4),
            pointSizes: Array(repeating: 0.9, count: Self.trailCount), sprite: .soft, transparent: true, depthWrite: false,
            additive: true, order: 9
        )
    }

    /// On 24 / 25 Dec and with a step to fly over.
    var active: Bool { day && data != nil }
    /// Whether it moves (and so keeps the render loop going).
    var moving: Bool { active && !still }

    /// Point it at a step; it keeps its place across steps unless off the lattice.
    func set(_ step: A3DStepData?, heightAt: @escaping (Double, Double, Double) -> Double) {
        data = step
        y = heightAt
        day = step.map { A3DSeasonalPath.isDay($0.header.valid) } ?? false
        guard let step, day else { return }
        let top = step.levels.min().flatMap { step.levelIndex($0) }
        cruiseM = A3DSeasonalPath.cruiseM(topGh: top.map { step.gh[$0] }, towerTops: step.header.towers.map(\.topM))
        let g = step.grid
        if let s = state, s.lat >= g.lat0, s.lat <= g.latMax, s.lon >= g.lon0, s.lon <= g.lonMax {
            // keep
        } else {
            state = A3DSeasonalPath.start(g)
            trailN = 0
        }
        pose()
    }

    /// Move and pose for this frame. Returns whether it moved.
    @discardableResult
    func step(_ dt: Double) -> Bool {
        guard active, var s = state, let d = data else { return false }
        if still { pose(); return false }
        t += dt
        A3DSeasonalPath.step(&s, d.grid, dt: dt) { rng.nextDouble() }
        state = s
        let p = pose()
        trailAcc += dt
        if trailAcc >= Self.trailDt {
            trailAcc = 0
            var k = (Self.trailCount - 1) * 3 - 1
            while k >= 0 { trailPos[3 + k] = trailPos[k]; k -= 1 }
            let sz = size()
            let back = 0.9 * sz
            trailPos[0] = p.x - Float(sin(s.track) * back)
            trailPos[1] = p.y + Float(0.4 * sz)
            trailPos[2] = p.z + Float(cos(s.track) * back)
            trailN = min(Self.trailCount, trailN + 1)
        }
        let n = Self.trailCount
        var col = [Float](repeating: 0, count: n * 4)
        for i in 0..<n {
            let a = i < trailN ? (1 - Float(i) / Float(n)) * 0.8 : 0
            let tw = Float(0.75 + 0.25 * sin(t * 14 + Double(i) * 1.7))
            let f = Float(i) / Float(n)
            col[i * 4] = 1; col[i * 4 + 1] = 0.85 + 0.15 * f; col[i * 4 + 2] = 0.55 + 0.45 * f; col[i * 4 + 3] = a * tw
        }
        trail.positions = trailPos
        trail.colors = col
        trail.pointSizes = Array(repeating: Float(0.9 * size() / Self.sizeAtOverview), count: n)
        trail.revision += 1
        return true
    }

    /// Clear the trail (shown again after being hidden).
    func resetTrail() {
        trailN = 0
        trail.colors = Array(repeating: 0, count: Self.trailCount * 4)
        trail.revision += 1
    }

    private func size() -> Double { Self.sizeAtOverview * min(1.4, max(0.1, radius / 250)) }

    private func height(_ lat: Double, _ lon: Double) -> Double { y(lat, lon, cruiseM) }

    /// Write the posed vertices; returns the anchor (scene units).
    @discardableResult
    private func pose() -> SIMD3<Float> {
        guard let s = state else { return .zero }
        let k = Float(size())
        let anchor = SIMD3<Float>(
            Float(A3DProjection.px(s.lon)), Float(height(s.lat, s.lon)) + 0.6 * k, Float(A3DProjection.pz(s.lat))
        )
        // Model faces -z (north at track 0): yaw by -track, bank into the turn.
        let yaw = Float(-s.track)
        let roll = still ? 0 : Float(max(-0.5, min(0.5, -s.turn * 0.35)))
        let world = Self.rotY(yaw) * Self.rotZ(roll)
        // Node frames in model space: (rotation, translation).
        var nr = [A3DM3](repeating: A3DM3.identity, count: nodes.count)
        var nt = [SIMD3<Float>](repeating: .zero, count: nodes.count)
        var bob = [Int: Float]()
        var swing = [Int: Float]()
        if !still {
            for a in team {
                let w = t * 9 + a.phase
                bob[a.root] = Float(abs(sin(w)) * 0.12)
                for (j, leg) in a.legs.enumerated() { swing[leg] = Float(sin(w + (j < 2 ? 0 : .pi)) * 0.6) }
            }
        }
        for (i, n) in nodes.enumerated() {
            var off = n.offset
            if let b = bob[i] { off.y += b }
            let r = swing[i].map { Self.rotX($0) } ?? A3DM3.identity
            if let p = n.parent {
                nr[i] = nr[p] * r
                nt[i] = nt[p] + nr[p] * off
            } else {
                nr[i] = r
                nt[i] = off
            }
        }
        var pos = mesh.positions
        for vi in 0..<vNode.count {
            let ni = vNode[vi]
            let l = SIMD3<Float>(local[vi * 3], local[vi * 3 + 1], local[vi * 3 + 2])
            let m = nr[ni] * l + nt[ni]
            let w = world * m * k + anchor
            pos[vi * 3] = w.x; pos[vi * 3 + 1] = w.y; pos[vi * 3 + 2] = w.z
        }
        mesh.positions = pos
        mesh.revision += 1
        var rp = reins.positions
        for vi in 0..<(reinLocal.count / 3) {
            let l = SIMD3<Float>(reinLocal[vi * 3], reinLocal[vi * 3 + 1], reinLocal[vi * 3 + 2])
            let w = world * l * k + anchor
            rp[vi * 3] = w.x; rp[vi * 3 + 1] = w.y; rp[vi * 3 + 2] = w.z
        }
        reins.positions = rp
        reins.revision += 1
        let g = world * SIMD3<Float>(0, 0.8, -1.4) * k + anchor
        glow.positions = [g.x, g.y, g.z]
        glow.pointSizes = [4.5 * k]
        glow.revision += 1
        return anchor
    }

    // MARK: Model

    static let red = 0xc8102e
    static let gold = 0xe8b84a
    static let white = 0xf4f4f0
    static let skin = 0xf1c7a5
    static let coat = 0x7a4a2a
    static let antler = 0xd9c39a
    static let dark = 0x1a1a1a
    /// Team positions (x, z) ahead of the sled, lead one last (red nose).
    static let teamXZ: [(Double, Double)] = [(-0.3, -1.7), (0.3, -1.7), (-0.3, -2.8), (0.3, -2.8), (0, -3.9)]

    static func rotX(_ a: Float) -> A3DM3 {
        A3DM3(SIMD3(1, 0, 0), SIMD3(0, cos(a), sin(a)), SIMD3(0, -sin(a), cos(a)))
    }
    static func rotY(_ a: Float) -> A3DM3 {
        A3DM3(SIMD3(cos(a), 0, -sin(a)), SIMD3(0, 1, 0), SIMD3(sin(a), 0, cos(a)))
    }
    static func rotZ(_ a: Float) -> A3DM3 {
        A3DM3(SIMD3(cos(a), sin(a), 0), SIMD3(-sin(a), cos(a), 0), SIMD3(0, 0, 1))
    }
    /// three.js Euler order XYZ: Rx * Ry * Rz.
    static func euler(_ x: Float, _ y: Float, _ z: Float) -> A3DM3 { rotX(x) * rotY(y) * rotZ(z) }

    /// The web's lights baked into a colour: ambient plus a directional light from (-2, 4, 1).
    static func shade(_ hex: Int, _ n: SIMD3<Float>, unlit: Bool) -> SIMD3<Float> {
        let c = A3DColour.linear(hex)
        if unlit { return c }
        let l = a3dNormalize(SIMD3<Float>(-2, 4, 1))
        let k = 0.75 + 0.9 * max(0, a3dDot(a3dNormalize(n), l))
        return a3dMin1(c * min(1.6, k))
    }

    private static func buildModel(
        into nodes: inout [Node], vNode: inout [Int], local: inout [Float], colours: inout [Float], indices: inout [UInt32],
        team: inout [(root: Int, legs: [Int], phase: Double)]
    ) {
        func add(_ shape: A3DShape, node: Int, hex: Int, at p: SIMD3<Float>, rot: A3DM3 = A3DM3.identity, unlit: Bool = false) {
            let base = UInt32(vNode.count)
            for (q, n) in zip(shape.positions, shape.normals) {
                let w = rot * q + p
                local += [w.x, w.y, w.z]
                vNode.append(node)
                let c = shade(hex, rot * n, unlit: unlit)
                colours += [c.x, c.y, c.z, 1]
            }
            indices += shape.indices.map { $0 + base }
        }
        nodes.append(Node(parent: nil, offset: .zero))
        // Sled.
        add(.box(0.9, 0.42, 1.4), node: 0, hex: red, at: SIMD3(0, 0.42, 0))
        add(.box(0.9, 0.55, 0.16), node: 0, hex: red, at: SIMD3(0, 0.85, 0.62))
        add(.box(0.94, 0.05, 1.44), node: 0, hex: gold, at: SIMD3(0, 0.64, 0))
        for side: Float in [-0.42, 0.42] {
            add(.box(0.05, 0.05, 1.9), node: 0, hex: gold, at: SIMD3(side, 0.02, -0.05))
            add(.torus(0.2, 0.025, 6, 12, .pi), node: 0, hex: gold, at: SIMD3(side, 0.22, -1.0), rot: euler(0, .pi / 2, .pi / 2))
            for z: Float in [-0.45, 0.45] { add(.box(0.04, 0.22, 0.04), node: 0, hex: gold, at: SIMD3(side, 0.13, z)) }
        }
        // Driver.
        add(.cylinder(0.22, 0.3, 0.62, 12), node: 0, hex: red, at: SIMD3(0, 0.92, 0.15))
        add(.cylinder(0.255, 0.27, 0.07, 12), node: 0, hex: dark, at: SIMD3(0, 0.82, 0.15))
        add(.sphere(0.17, 12, 10), node: 0, hex: skin, at: SIMD3(0, 1.38, 0.15))
        add(.cylinder(0, 0.15, 0.3, 10), node: 0, hex: white, at: SIMD3(0, 1.22, 0.04), rot: rotX(.pi))
        add(.torus(0.15, 0.04, 6, 14, 2 * .pi), node: 0, hex: white, at: SIMD3(0, 1.53, 0.17), rot: rotX(.pi / 2))
        add(.cylinder(0, 0.15, 0.38, 12), node: 0, hex: red, at: SIMD3(0, 1.7, 0.2), rot: rotX(0.35))
        add(.sphere(0.06, 8, 6), node: 0, hex: white, at: SIMD3(0, 1.86, 0.28))
        for side: Float in [-1, 1] {
            add(.cylinder(0.06, 0.07, 0.42, 6), node: 0, hex: red, at: SIMD3(side * 0.27, 1.0, -0.05), rot: rotX(1.1))
            add(.sphere(0.06, 6, 5), node: 0, hex: dark, at: SIMD3(side * 0.27, 0.92, -0.24))
        }
        add(.sphere(0.32, 12, 10), node: 0, hex: 0x8a5a2b, at: SIMD3(0.12, 0.95, 0.5))
        add(.box(0.22, 0.22, 0.22), node: 0, hex: 0x2e8b57, at: SIMD3(-0.28, 0.75, 0.48))
        // Team.
        for (i, (x, z)) in teamXZ.enumerated() {
            let root = nodes.count
            nodes.append(Node(parent: 0, offset: SIMD3(Float(x), 0.15, Float(z))))
            let lead = i == teamXZ.count - 1
            add(.capsule(0.16, 0.5, 4, 8), node: root, hex: coat, at: SIMD3(0, 0.55, 0), rot: rotX(.pi / 2))
            add(.cylinder(0.06, 0.08, 0.32, 6), node: root, hex: coat, at: SIMD3(0, 0.78, -0.38), rot: rotX(-0.6))
            add(.sphere(0.11, 10, 8), node: root, hex: coat, at: SIMD3(0, 0.93, -0.5))
            add(.cylinder(0.05, 0.07, 0.16, 6), node: root, hex: coat, at: SIMD3(0, 0.9, -0.6), rot: rotX(.pi / 2))
            add(.sphere(lead ? 0.05 : 0.035, 8, 6), node: root, hex: lead ? 0xff2a2a : 0x2a1a10, at: SIMD3(0, 0.9, -0.69), unlit: lead)
            for side: Float in [-1, 1] {
                add(.cylinder(0.012, 0.02, 0.26, 4), node: root, hex: antler, at: SIMD3(side * 0.06, 1.12, -0.48), rot: rotZ(side * -0.5))
                add(.cylinder(0.01, 0.015, 0.12, 4), node: root, hex: antler, at: SIMD3(side * 0.1, 1.15, -0.56), rot: rotX(-0.7))
            }
            var legs: [Int] = []
            for (lx, lz) in [(-0.09, -0.22), (0.09, -0.22), (-0.09, 0.22), (0.09, 0.22)] as [(Float, Float)] {
                let hip = nodes.count
                nodes.append(Node(parent: root, offset: SIMD3(lx, 0.5, lz)))
                add(.cylinder(0.03, 0.025, 0.5, 5), node: hip, hex: coat, at: SIMD3(0, -0.25, 0))
                legs.append(hip)
            }
            add(.sphere(0.05, 6, 5), node: root, hex: white, at: SIMD3(0, 0.62, 0.34))
            team.append((root, legs, Double(i) * 0.9))
        }
    }
}

/// Primitive meshes in the shapes of three.js's geometries (same parameters), with normals.
nonisolated struct A3DShape {
    var positions: [SIMD3<Float>] = []
    var normals: [SIMD3<Float>] = []
    var indices: [UInt32] = []

    /// BoxGeometry(w, h, d), centred.
    static func box(_ w: Float, _ h: Float, _ d: Float) -> A3DShape {
        var s = A3DShape()
        let faces: [(SIMD3<Float>, SIMD3<Float>, SIMD3<Float>)] = [
            (SIMD3(1, 0, 0), SIMD3(0, 0, -1), SIMD3(0, 1, 0)), (SIMD3(-1, 0, 0), SIMD3(0, 0, 1), SIMD3(0, 1, 0)),
            (SIMD3(0, 1, 0), SIMD3(1, 0, 0), SIMD3(0, 0, -1)), (SIMD3(0, -1, 0), SIMD3(1, 0, 0), SIMD3(0, 0, 1)),
            (SIMD3(0, 0, 1), SIMD3(1, 0, 0), SIMD3(0, 1, 0)), (SIMD3(0, 0, -1), SIMD3(-1, 0, 0), SIMD3(0, 1, 0)),
        ]
        let half = SIMD3<Float>(w / 2, h / 2, d / 2)
        for (n, a, b) in faces {
            let base = UInt32(s.positions.count)
            for (i, j) in [(-1, -1), (1, -1), (1, 1), (-1, 1)] as [(Float, Float)] {
                s.positions.append((n + a * i + b * j) * half)
                s.normals.append(n)
            }
            s.indices += [base, base + 1, base + 2, base, base + 2, base + 3]
        }
        return s
    }

    /// SphereGeometry(r, widthSegments, heightSegments).
    static func sphere(_ r: Float, _ ws: Int, _ hs: Int) -> A3DShape {
        var s = A3DShape()
        for iy in 0...hs {
            let v = Float(iy) / Float(hs)
            for ix in 0...ws {
                let u = Float(ix) / Float(ws)
                let n = SIMD3<Float>(-cos(u * 2 * .pi) * sin(v * .pi), cos(v * .pi), sin(u * 2 * .pi) * sin(v * .pi))
                s.positions.append(n * r)
                s.normals.append(n)
            }
        }
        s.grid(ws, hs)
        return s
    }

    /// CylinderGeometry(radiusTop, radiusBottom, height, radialSegments), with caps; a cone has radiusTop 0.
    static func cylinder(_ rt: Float, _ rb: Float, _ h: Float, _ rs: Int) -> A3DShape {
        var s = A3DShape()
        let slope = (rb - rt) / h
        for iy in 0...1 {
            let r = iy == 0 ? rt : rb
            let y = iy == 0 ? h / 2 : -h / 2
            for ix in 0...rs {
                let th = Float(ix) / Float(rs) * 2 * .pi
                s.positions.append(SIMD3(r * sin(th), y, r * cos(th)))
                s.normals.append(a3dNormalize(SIMD3(sin(th), slope, cos(th))))
            }
        }
        s.grid(rs, 1)
        for (r, y, ny) in [(rt, h / 2, Float(1)), (rb, -h / 2, Float(-1))] where r > 0 {
            let c = UInt32(s.positions.count)
            s.positions.append(SIMD3(0, y, 0))
            s.normals.append(SIMD3(0, ny, 0))
            for ix in 0...rs {
                let th = Float(ix) / Float(rs) * 2 * .pi
                s.positions.append(SIMD3(r * sin(th), y, r * cos(th)))
                s.normals.append(SIMD3(0, ny, 0))
            }
            for ix in 0..<UInt32(rs) { s.indices += [c, c + 1 + ix, c + 2 + ix] }
        }
        return s
    }

    /// TorusGeometry(radius, tube, radialSegments, tubularSegments, arc), in the xy plane.
    static func torus(_ R: Float, _ r: Float, _ rs: Int, _ ts: Int, _ arc: Float) -> A3DShape {
        var s = A3DShape()
        for j in 0...rs {
            let v = Float(j) / Float(rs) * 2 * .pi
            for i in 0...ts {
                let u = Float(i) / Float(ts) * arc
                let c = SIMD3<Float>(R * cos(u), R * sin(u), 0)
                let p = SIMD3<Float>((R + r * cos(v)) * cos(u), (R + r * cos(v)) * sin(u), r * sin(v))
                s.positions.append(p)
                s.normals.append(a3dNormalize(p - c))
            }
        }
        s.grid(ts, rs)
        return s
    }

    /// CapsuleGeometry(radius, length, capSegments, radialSegments) along y.
    static func capsule(_ r: Float, _ len: Float, _ caps: Int, _ rs: Int) -> A3DShape {
        var s = A3DShape()
        // Rows from the top pole down: top hemisphere, then the bottom one shifted.
        let rows = caps * 2 + 1
        for iy in 0...rows {
            let top = iy <= caps
            let phi = top ? Float(iy) / Float(caps) * .pi / 2 : .pi / 2 + Float(iy - caps - 1) / Float(caps) * .pi / 2
            let yOff: Float = top ? len / 2 : -len / 2
            for ix in 0...rs {
                let th = Float(ix) / Float(rs) * 2 * .pi
                let n = SIMD3<Float>(sin(phi) * sin(th), cos(phi), sin(phi) * cos(th))
                s.positions.append(n * r + SIMD3(0, yOff, 0))
                s.normals.append(n)
            }
        }
        s.grid(rs, rows)
        return s
    }

    /// Two triangles per cell of a (cols + 1) × (rows + 1) vertex grid.
    private mutating func grid(_ cols: Int, _ rows: Int) {
        let w = UInt32(cols + 1)
        let start = UInt32(positions.count) - w * UInt32(rows + 1)
        for y in 0..<UInt32(rows) {
            for x in 0..<UInt32(cols) {
                let a = start + y * w + x, b = a + 1, c = a + w, d = c + 1
                indices += [a, c, b, b, c, d]
            }
        }
    }
}

/// 3×3 matrix by columns (Foundation-only, so the file builds without simd).
nonisolated struct A3DM3 {
    var c0, c1, c2: SIMD3<Float>
    init(_ c0: SIMD3<Float>, _ c1: SIMD3<Float>, _ c2: SIMD3<Float>) { self.c0 = c0; self.c1 = c1; self.c2 = c2 }
    static let identity = A3DM3(SIMD3(1, 0, 0), SIMD3(0, 1, 0), SIMD3(0, 0, 1))
    static func * (m: A3DM3, v: SIMD3<Float>) -> SIMD3<Float> { m.c0 * v.x + m.c1 * v.y + m.c2 * v.z }
    static func * (a: A3DM3, b: A3DM3) -> A3DM3 { A3DM3(a * b.c0, a * b.c1, a * b.c2) }
}

nonisolated func a3dDot(_ a: SIMD3<Float>, _ b: SIMD3<Float>) -> Float { a.x * b.x + a.y * b.y + a.z * b.z }
nonisolated func a3dNormalize(_ v: SIMD3<Float>) -> SIMD3<Float> {
    let l = a3dDot(v, v).squareRoot()
    return l > 0 ? v / l : v
}
nonisolated func a3dMin1(_ v: SIMD3<Float>) -> SIMD3<Float> { SIMD3(min(v.x, 1), min(v.y, 1), min(v.z, 1)) }
