import Foundation

// The stylised cumulonimbus of the convection layer (#1088, web `layers/convection.ts`): one
// continuous mesh of noise-bumped ellipsoid billows, shaded by a fixed light in vertex colours,
// and the lightning that flickers inside columns where ECMWF forecasts it.

/// Smooth lumps on a unit direction (a few sine octaves, seeded per billow).
nonisolated private func lumps(_ x: Double, _ y: Double, _ z: Double, _ s: Double) -> Double {
    0.55 * sin(4.1 * x + s) * sin(3.7 * y + 1.3 * s) * sin(4.3 * z + 0.7 * s)
        + 0.3 * sin(9.3 * x + 2.1 * s) * sin(8.7 * y + s) * sin(9.9 * z + 1.7 * s)
        + 0.15 * sin(17 * x + s) * sin(19 * y + 2.3 * s) * sin(18 * z + s)
}

nonisolated enum A3DIcosphere {
    /// Unit icosphere, three.js `IcosahedronGeometry(1, 2)` non-indexed: 180 triangles.
    static let vertices: [Float] = {
        let t = (1 + 5.0.squareRoot()) / 2
        let v: [Double] = [
            -1, t, 0, 1, t, 0, -1, -t, 0, 1, -t, 0,
            0, -1, t, 0, 1, t, 0, -1, -t, 0, 1, -t,
            t, 0, -1, t, 0, 1, -t, 0, -1, -t, 0, 1,
        ]
        let f: [Int] = [
            0, 11, 5, 0, 5, 1, 0, 1, 7, 0, 7, 10, 0, 10, 11, 1, 5, 9, 5, 11, 4, 11, 10, 2, 10, 7, 6, 7, 1, 8,
            3, 9, 4, 3, 4, 2, 3, 2, 6, 3, 6, 8, 3, 8, 9, 4, 9, 5, 2, 4, 11, 6, 2, 10, 8, 6, 7, 9, 8, 1,
        ]
        let cols = 3 // detail 2 + 1
        var out: [Float] = []
        func vert(_ i: Int) -> SIMD3<Double> { SIMD3(v[i * 3], v[i * 3 + 1], v[i * 3 + 2]) }
        func lerp(_ a: SIMD3<Double>, _ b: SIMD3<Double>, _ k: Double) -> SIMD3<Double> { a + (b - a) * k }
        func push(_ p: SIMD3<Double>) {
            let l = (p * p).sum().squareRoot()
            out.add3(p.x / l, p.y / l, p.z / l)
        }
        var q = 0
        while q < f.count {
            let a = vert(f[q]), b = vert(f[q + 1]), c = vert(f[q + 2])
            var g: [[SIMD3<Double>]] = []
            for i in 0...cols {
                let aj = lerp(a, c, Double(i) / Double(cols))
                let bj = lerp(b, c, Double(i) / Double(cols))
                let rows = cols - i
                g.append((0...rows).map { j in j == 0 && i == cols ? aj : lerp(aj, bj, Double(j) / Double(rows)) })
            }
            for i in 0..<cols {
                for j in 0..<(2 * (cols - i) - 1) {
                    let k = j / 2
                    if j % 2 == 0 { push(g[i][k + 1]); push(g[i + 1][k]); push(g[i][k]) } else { push(g[i][k + 1]); push(g[i + 1][k + 1]); push(g[i + 1][k]) }
                }
            }
            q += 3
        }
        return out
    }()
}

/// The fixed light of the CB shading (web `LIGHT`), normalised.
nonisolated private let cbLight: SIMD3<Double> = {
    let v = SIMD3<Double>(-0.45, 0.8, 0.4)
    return v / (v * v).sum().squareRoot()
}()

/// Accumulates billows into one solid vertex-coloured mesh.
nonisolated final class A3DCbMesh {
    private var pos: [Float] = []
    private var col: [Float] = []

    var isEmpty: Bool { pos.isEmpty }

    /// One billow: a bumped ellipsoid (flat underside), coloured lo -> hi along its own height.
    func billow(
        _ cx: Double, _ cy: Double, _ cz: Double,
        _ rx: Double, _ ry: Double, _ rz: Double,
        yaw: Double, bump: Double, seed: Double,
        lo: A3DRGB, hi: A3DRGB
    ) {
        let ico = A3DIcosphere.vertices
        let n = ico.count / 3
        let cyw = cos(yaw), syw = sin(yaw)
        var pts = [Double](repeating: 0, count: n * 3)
        for k in 0..<n {
            let x = Double(ico[k * 3]), y = Double(ico[k * 3 + 1]), z = Double(ico[k * 3 + 2])
            let f = 1 + bump * lumps(x, y, z, seed)
            let yy = y < 0 ? y * 0.45 : y
            let lx = x * rx * f, lz = z * rz * f
            pts[k * 3] = cx + lx * cyw + lz * syw
            pts[k * 3 + 1] = cy + yy * ry * f
            pts[k * 3 + 2] = cz - lx * syw + lz * cyw
        }
        var k = 0
        while k + 2 < n {
            let a = SIMD3(pts[k * 3], pts[k * 3 + 1], pts[k * 3 + 2])
            let e1 = SIMD3(pts[k * 3 + 3], pts[k * 3 + 4], pts[k * 3 + 5]) - a
            let e2 = SIMD3(pts[k * 3 + 6], pts[k * 3 + 7], pts[k * 3 + 8]) - a
            var nrm = SIMD3(e1.y * e2.z - e1.z * e2.y, e1.z * e2.x - e1.x * e2.z, e1.x * e2.y - e1.y * e2.x)
            let l = (nrm * nrm).sum().squareRoot()
            nrm /= l > 0 ? l : 1
            let lit = Float(0.5 + 0.5 * max(0, (nrm * cbLight).sum()))
            for v in 0..<3 {
                let dirY = Double(ico[(k + v) * 3 + 1])
                let t = min(1, max(0, (dirY + 1) / 2))
                let c = A3DColour.mix(lo, hi, t)
                pos.add3(pts[(k + v) * 3], pts[(k + v) * 3 + 1], pts[(k + v) * 3 + 2])
                col.add4(c.x * lit, c.y * lit, c.z * lit, 1)
            }
            k += 3
        }
    }

    func batch() -> A3DBatch { A3DBatch("convection", .triangles, positions: pos, colors: col, order: 0) }
}

/// Lightning inside the CBs where ECMWF forecasts it: each column flickers (1-3 strokes of
/// ~70 ms) at random intervals, more often for a higher flash density, its body lit blue-white and
/// a halo glowing around it. With reduced motion, a steady faint glow instead. Driven by the
/// renderer's frame loop via `update` (web `LightningFx`).
nonisolated final class A3DLightning: @unchecked Sendable {
    struct Flash {
        let body: A3DBatch
        let x, z, yLo, yHi: Double
        let size: Double
        /// ECMWF flash density, km⁻² day⁻¹: more means more frequent flashes.
        let density: Double
        let seed: Double
    }

    private let flashes: [Flash]
    /// One additive halo sprite per column; its position and opacity change per flash.
    let halos: [A3DBatch]
    private var next: [Double]
    private var strokes: [[Double]]
    private var lit: [Bool]
    private var rnd: Double

    init(_ flashes: [Flash]) {
        self.flashes = flashes
        halos = flashes.map { f in
            let b = A3DBatch(
                "convection", .points,
                positions: [Float(f.x), Float((f.yLo + f.yHi) / 2), Float(f.z)],
                colors: [0.62, 0.75, 1, 1], pointSizes: [Float(f.size)],
                sprite: .soft, transparent: true, depthWrite: false, additive: true, order: 1
            )
            b.tint.w = 0
            return b
        }
        next = Array(repeating: 0, count: flashes.count)
        strokes = Array(repeating: [], count: flashes.count)
        lit = Array(repeating: false, count: flashes.count)
        let r = (flashes.reduce(0) { $0 + $1.seed } + 1).truncatingRemainder(dividingBy: 1)
        let rp = r < 0 ? r + 1 : r
        rnd = rp > 0 ? rp : 0.37
    }

    var reducedMotion = false {
        didSet {
            for k in flashes.indices {
                halos[k].tint.w = reducedMotion ? 0.22 : 0
                let c: SIMD3<Float> = reducedMotion ? SIMD3(1.08, 1.1, 1.18) : SIMD3(1, 1, 1)
                flashes[k].body.tint = SIMD4(c, flashes[k].body.tint.w)
            }
        }
    }

    var active: Bool { !reducedMotion && !flashes.isEmpty }

    private func rand() -> Double {
        rnd = (rnd * 9301 + 49297).truncatingRemainder(dividingBy: 233280) / 233280
        return rnd
    }

    /// Advance to `nowMs`. True when anything changed and needs a redraw.
    func update(_ nowMs: Double) -> Bool {
        guard active else { return false }
        var changed = false
        for k in flashes.indices {
            let f = flashes[k]
            if next[k] == 0 { next[k] = nowMs + rand() * 3000 }
            if nowMs >= next[k] && strokes[k].isEmpty {
                let n = 1 + Int((rand() * 3).rounded(.down))
                var t = nowMs
                for _ in 0..<n {
                    strokes[k].append(t); strokes[k].append(t + 50 + rand() * 40)
                    t += 120 + rand() * 80
                }
                let y = f.yLo + rand() * (f.yHi - f.yLo)
                halos[k].positions[1] = Float(y)
                halos[k].revision += 1
                let mean = min(5000, max(700, 4500 / (1 + f.density * 10)))
                next[k] = t + mean * (0.4 + rand() * 1.2)
            }
            // A stroke stays lit until one frame has shown it, so a slow device still sees every flash.
            while strokes[k].count >= 2 && nowMs > strokes[k][1] && !(!lit[k] && nowMs >= strokes[k][0]) {
                strokes[k].removeFirst(2)
            }
            let on = strokes[k].count >= 2 && nowMs >= strokes[k][0]
            if on != lit[k] {
                lit[k] = on
                changed = true
                let amp = 0.6 + min(0.4, f.density)
                halos[k].tint.w = on ? Float(0.55 + 0.45 * amp) : 0
                let c: SIMD3<Float> = on ? SIMD3(1.6, 1.7, 2.0) : SIMD3(1, 1, 1)
                f.body.tint = SIMD4(c, f.body.tint.w)
            }
        }
        return changed
    }
}
