import Foundation

// Wind ribbons (#1088, web `layers/wind.ts`): particles advected by the step's u/v at one level,
// drawn at that level's height as fading strips (lines are 1 px). Ribbon width follows the
// camera distance; trails are pre-warmed on every reseed. The speed factor is for display only.

nonisolated final class A3DWind: @unchecked Sendable {
    static let history = 14
    static let seg = history - 1
    private static let width = 0.65
    /// Display speed factor: degrees per (m/s · s). Not physical.
    private static let speed = 0.06
    private static let prewarmSteps = 60
    private static let prewarmDt = 0.025

    /// Particles: the web's touch count, fewer with reduced motion.
    static func particles(reducedMotion: Bool) -> Int { reducedMotion ? 900 : 1200 }

    private let n: Int
    private var hist: [Float]
    private var pl: [Double]
    private var age: [Double]
    private var hc: [Int]
    private var s: A3DStepData?
    private var level = 850
    private var hacc = 0.0
    private var y: (Double, Double, Double) -> Double = { _, _, _ in 0 }
    private var rng = A3DSeededRandom(seed: 1088)

    /// Camera distance, for the ribbon width.
    var radius = 250.0

    /// The ribbons, rewritten by `step`: 6 vertices per segment.
    let batch: A3DBatch

    init(_ n: Int) {
        self.n = n
        hist = Array(repeating: 0, count: n * Self.history * 3)
        pl = Array(repeating: 0, count: n * 2)
        age = Array(repeating: 0, count: n)
        hc = Array(repeating: 0, count: n)
        batch = A3DBatch(
            "wind", .triangles, positions: Array(repeating: 0, count: n * Self.seg * 18),
            colors: Array(repeating: 0, count: n * Self.seg * 24), transparent: true, depthWrite: false, order: 4
        )
    }

    func set(_ step: A3DStepData, level: Int, heightAt: @escaping (Double, Double, Double) -> Double) {
        s = step
        self.level = level
        y = heightAt
        reseed()
    }

    var active: Bool {
        guard let s else { return false }
        return s.u[level] != nil && s.levelIndex(level) != nil
    }

    private func seed(_ i: Int) {
        let g = s!.grid
        let laSpan = Double(g.nlat - 1) * g.dlat
        let loSpan = Double(g.nlon - 1) * g.dlon
        pl[i * 2] = g.lat0 + 0.2 + rng.nextDouble() * (laSpan - 0.4)
        pl[i * 2 + 1] = g.lon0 + 0.2 + rng.nextDouble() * (loSpan - 0.4)
        age[i] = 3 + rng.nextDouble() * 5
        hc[i] = 0
    }

    func reseed() {
        for k in batch.colors.indices { batch.colors[k] = 0 }
        if active {
            for i in 0..<n { seed(i) }
            for _ in 0..<Self.prewarmSteps { step(Self.prewarmDt) }
        }
        batch.revision += 1
    }

    func step(_ dt: Double) {
        guard active, let st = s, let u = st.u[level], let v = st.v[level], let li = st.levelIndex(level) else { return }
        let gh = st.gh[li]
        let g = st.grid
        let c = A3DStyle.windColours[level] ?? A3DRGB(0.5, 0.5, 0.5)
        let history = Self.history, seg = Self.seg
        hacc += dt
        let push = hacc >= 0.1
        if push { hacc = 0 }
        let ww = Self.width * min(1, max(0.25, radius / 250))
        var pos = batch.positions
        var col = batch.colors
        batch.positions = []
        batch.colors = []
        defer {
            batch.positions = pos
            batch.colors = col
            batch.revision += 1
        }
        for i in 0..<n {
            var la = pl[i * 2]
            var lo = pl[i * 2 + 1]
            let uu = a3dBilinear(u, g, la, lo)
            let vv = a3dBilinear(v, g, la, lo)
            age[i] -= dt
            let hb = i * history * 3
            let pb = i * seg * 18
            let cb = i * seg * 24
            if uu.isNaN || vv.isNaN || age[i] < 0 {
                seed(i)
                for k in cb..<(cb + seg * 24) { col[k] = 0 }
                continue
            }
            la += vv * Self.speed * dt
            lo += uu * Self.speed * dt / cos(la * Double.pi / 180)
            pl[i * 2] = la
            pl[i * 2 + 1] = lo
            let hh = a3dBilinear(gh, g, la, lo)
            let yy = y(la, lo, hh.isNaN ? 1500 : hh) + 0.3
            if push || hc[i] == 0 {
                var k = (history - 1) * 3 - 1
                while k >= 0 { hist[hb + 3 + k] = hist[hb + k]; k -= 1 }
                hc[i] = min(history, hc[i] + 1)
            }
            hist[hb] = Float(A3DProjection.px(lo))
            hist[hb + 1] = Float(yy)
            hist[hb + 2] = Float(A3DProjection.pz(la))
            let life = Float(min(1, age[i] * 2))
            for sg in 0..<seg {
                let o = pb + sg * 18
                let oc = cb + sg * 24
                if sg + 1 >= hc[i] {
                    for k in oc..<(oc + 24) { col[k] = 0 }
                    continue
                }
                let ax = hist[hb + sg * 3], ay = hist[hb + sg * 3 + 1], az = hist[hb + sg * 3 + 2]
                let bx = hist[hb + sg * 3 + 3], by = hist[hb + sg * 3 + 4], bz = hist[hb + sg * 3 + 5]
                let dx = bx - ax, dz = bz - az
                let l0 = hypot(dx, dz)
                let l = l0 > 0 ? l0 : 1
                let wa = Float(ww * (1 - Double(sg) / Double(seg)) * 0.5)
                let wb = Float(ww * (1 - Double(sg + 1) / Double(seg)) * 0.5)
                let nx = -dz / l, nz = dx / l
                pos[o] = ax + nx * wa; pos[o + 1] = ay; pos[o + 2] = az + nz * wa
                pos[o + 3] = ax - nx * wa; pos[o + 4] = ay; pos[o + 5] = az - nz * wa
                pos[o + 6] = bx + nx * wb; pos[o + 7] = by; pos[o + 8] = bz + nz * wb
                pos[o + 9] = ax - nx * wa; pos[o + 10] = ay; pos[o + 11] = az - nz * wa
                pos[o + 12] = bx - nx * wb; pos[o + 13] = by; pos[o + 14] = bz - nz * wb
                pos[o + 15] = bx + nx * wb; pos[o + 16] = by; pos[o + 17] = bz + nz * wb
                let aa = life * (1 - Float(sg) / Float(seg))
                let ab = life * (1 - Float(sg + 1) / Float(seg))
                for q in 0..<6 {
                    let a = (q == 0 || q == 1 || q == 3) ? aa : ab
                    col[oc + q * 4] = c.x; col[oc + q * 4 + 1] = c.y; col[oc + q * 4 + 2] = c.z; col[oc + q * 4 + 3] = a
                }
            }
        }
    }
}

/// Small deterministic generator (SplitMix64), so the ribbons seed the same way on every run.
nonisolated struct A3DSeededRandom {
    private var state: UInt64

    init(seed: UInt64) { state = seed }

    mutating func next() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }

    /// Uniform in [0, 1).
    mutating func nextDouble() -> Double { Double(next() >> 11) / Double(1 << 53) }
}
