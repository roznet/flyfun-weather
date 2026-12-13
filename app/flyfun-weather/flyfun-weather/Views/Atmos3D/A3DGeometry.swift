import Foundation

// Geometry helpers shared by the 3D layers (#1088): the web's `layers/common.ts` without three.js.

extension Array where Element == Float {
    nonisolated mutating func add3(_ x: Double, _ y: Double, _ z: Double) {
        append(Float(x)); append(Float(y)); append(Float(z))
    }

    nonisolated mutating func add4(_ r: Float, _ g: Float, _ b: Float, _ a: Float) {
        append(r); append(g); append(b); append(a)
    }
}

/// Deterministic jitter in [0, 1) (web `hash`).
nonisolated func a3dHash(_ a: Double, _ b: Double) -> Double {
    let s = sin(a * 127.1 + b * 311.7) * 43758.5453
    return s - s.rounded(.down)
}

/// A lattice mesh: positions, optional rgb colours, triangle indices; quads with a NaN corner dropped.
nonisolated struct A3DLatticeMesh {
    var positions: [Float]
    var colors: [Float]?
    var indices: [UInt32]
}

nonisolated func a3dLatticeMesh(
    _ g: A3DGrid,
    height: (Int, Int, Double, Double) -> Double,
    colour: ((Int, Int) -> A3DRGB)?,
    stride: Int = 1
) -> A3DLatticeMesh {
    let ni = (g.nlat - 1) / stride + 1
    let nj = (g.nlon - 1) / stride + 1
    var pos = [Float](repeating: 0, count: ni * nj * 3)
    var col: [Float]? = colour != nil ? [Float](repeating: 0, count: ni * nj * 3) : nil
    var ok = [Bool](repeating: false, count: ni * nj)
    for a in 0..<ni {
        for b in 0..<nj {
            let i = a * stride, j = b * stride
            let lat = g.lat0 + Double(i) * g.dlat
            let lon = g.lon0 + Double(j) * g.dlon
            let h = height(i, j, lat, lon)
            let k = a * nj + b
            ok[k] = !h.isNaN
            pos[k * 3] = Float(A3DProjection.px(lon))
            pos[k * 3 + 1] = h.isNaN ? 0 : Float(h)
            pos[k * 3 + 2] = Float(A3DProjection.pz(lat))
            if let colour {
                let c = colour(i, j)
                col![k * 3] = c.x; col![k * 3 + 1] = c.y; col![k * 3 + 2] = c.z
            }
        }
    }
    var idx: [UInt32] = []
    idx.reserveCapacity(ni * nj * 6)
    if ni >= 2, nj >= 2 {
        for a in 0..<(ni - 1) {
            for b in 0..<(nj - 1) {
                let k = a * nj + b
                if ok[k] && ok[k + 1] && ok[k + nj] && ok[k + nj + 1] {
                    idx.append(contentsOf: [k, k + nj, k + 1, k + 1, k + nj, k + nj + 1].map { UInt32($0) })
                }
            }
        }
    }
    return A3DLatticeMesh(positions: pos, colors: col, indices: idx)
}

/// Per-vertex normals of an indexed mesh (area-weighted, as three.js `computeVertexNormals`).
nonisolated func a3dVertexNormals(_ pos: [Float], _ idx: [UInt32]) -> [Float] {
    var n = [Float](repeating: 0, count: pos.count)
    var t = 0
    while t + 2 < idx.count {
        let a = Int(idx[t]) * 3, b = Int(idx[t + 1]) * 3, c = Int(idx[t + 2]) * 3
        // three.js: (c - b) x (a - b), unnormalised, so larger faces weigh more.
        let cbx = pos[c] - pos[b], cby = pos[c + 1] - pos[b + 1], cbz = pos[c + 2] - pos[b + 2]
        let abx = pos[a] - pos[b], aby = pos[a + 1] - pos[b + 1], abz = pos[a + 2] - pos[b + 2]
        let nx = cby * abz - cbz * aby
        let ny = cbz * abx - cbx * abz
        let nz = cbx * aby - cby * abx
        for v in [a, b, c] { n[v] += nx; n[v + 1] += ny; n[v + 2] += nz }
        t += 3
    }
    var k = 0
    while k < n.count {
        let l = (n[k] * n[k] + n[k + 1] * n[k + 1] + n[k + 2] * n[k + 2]).squareRoot()
        if l > 0 { n[k] /= l; n[k + 1] /= l; n[k + 2] /= l }
        k += 3
    }
    return n
}

/// Shade a lattice's rgb colours by slope (web `hillshade`): level ground keeps its colour.
nonisolated func a3dHillshade(_ m: inout A3DLatticeMesh) {
    guard var col = m.colors else { return }
    let n = a3dVertexNormals(m.positions, m.indices)
    for k in 0..<(col.count / 3) {
        let f = Float(A3DPaper.shadeFactor(Double(n[k * 3]), Double(n[k * 3 + 1]), Double(n[k * 3 + 2])))
        col[k * 3] *= f; col[k * 3 + 1] *= f; col[k * 3 + 2] *= f
    }
    m.colors = col
}

/// rgb colours -> rgba with a constant alpha.
nonisolated func a3dRgba(_ rgb: [Float], _ alpha: Float) -> [Float] {
    let n = rgb.count / 3
    var out = [Float](repeating: 0, count: n * 4)
    for k in 0..<n {
        out[k * 4] = rgb[k * 3]; out[k * 4 + 1] = rgb[k * 3 + 1]; out[k * 4 + 2] = rgb[k * 3 + 2]; out[k * 4 + 3] = alpha
    }
    return out
}

/// One colour for every vertex.
nonisolated func a3dSolidColours(_ vertexCount: Int, _ c: A3DRGB, _ alpha: Float) -> [Float] {
    var out = [Float](repeating: 0, count: vertexCount * 4)
    for k in 0..<vertexCount {
        out[k * 4] = c.x; out[k * 4 + 1] = c.y; out[k * 4 + 2] = c.z; out[k * 4 + 3] = alpha
    }
    return out
}

/// Flat strips of real width for polylines ([lon, lat] runs): lines are 1 px, so borders and
/// coasts need geometry to show (web `strips`).
nonisolated func a3dStrips(_ lines: [[Double]], width: Double, lift: Double, ground: (Double, Double) -> Double) -> [Float] {
    var pos: [Float] = []
    let p = A3DProjection.self
    for ln in lines {
        var k = 0
        while k + 3 < ln.count {
            let alo = ln[k], ala = ln[k + 1], blo = ln[k + 2], bla = ln[k + 3]
            let ax = p.px(alo), az = p.pz(ala), bx = p.px(blo), bz = p.pz(bla)
            let ay = ground(ala, alo) + lift, by = ground(bla, blo) + lift
            let l0 = hypot(bx - ax, bz - az)
            let l = l0 > 0 ? l0 : 1
            let nx = (-(bz - az) / l) * width / 2
            let nz = ((bx - ax) / l) * width / 2
            pos.add3(ax + nx, ay, az + nz); pos.add3(ax - nx, ay, az - nz); pos.add3(bx + nx, by, bz + nz)
            pos.add3(ax - nx, ay, az - nz); pos.add3(bx - nx, by, bz - nz); pos.add3(bx + nx, by, bz + nz)
            k += 2
        }
    }
    return pos
}

/// Edges of a lattice's triangles as line indices (a sheet's wireframe).
nonisolated func a3dWireframe(_ idx: [UInt32]) -> [UInt32] {
    var seen = Set<UInt64>()
    var out: [UInt32] = []
    var t = 0
    while t + 2 < idx.count {
        for e in 0..<3 {
            let a = idx[t + e], b = idx[t + (e + 1) % 3]
            let key = a < b ? (UInt64(a) << 32) | UInt64(b) : (UInt64(b) << 32) | UInt64(a)
            if seen.insert(key).inserted { out.append(a); out.append(b) }
        }
        t += 3
    }
    return out
}

/// A tube along a polyline (radius `r`, `sides` around), outward-facing counter-clockwise
/// triangles. The web curve (Catmull-Rom with tension 0) is the polyline itself.
nonisolated func a3dTube(_ points: [SIMD3<Double>], r: Double, sides: Int) -> (positions: [Float], indices: [UInt32]) {
    var pos: [Float] = []
    var idx: [UInt32] = []
    let n = points.count
    for k in 0..<n {
        let a = points[max(0, k - 1)], b = points[min(n - 1, k + 1)]
        var t = b - a
        let tl = (t * t).sum().squareRoot()
        t /= tl > 0 ? tl : 1
        // Side vector: tangent x up (fronts run near level); fall back to x for a vertical tangent.
        var s = SIMD3<Double>(-t.z, 0, t.x)
        var sl = (s.x * s.x + s.z * s.z).squareRoot()
        if sl < 1e-6 { s = SIMD3(1, 0, 0); sl = 1 }
        s /= sl
        // Up-ish vector: side x tangent.
        let u = SIMD3(s.y * t.z - s.z * t.y, s.z * t.x - s.x * t.z, s.x * t.y - s.y * t.x)
        let c = points[k]
        for q in 0..<sides {
            let ang = 2 * Double.pi * Double(q) / Double(sides)
            let v = c + (s * cos(ang) + u * sin(ang)) * r
            pos.add3(v.x, v.y, v.z)
        }
    }
    if n >= 2 {
        for k in 0..<(n - 1) {
            for q in 0..<sides {
                let a = k * sides + q
                let b = k * sides + (q + 1) % sides
                let c = (k + 1) * sides + q
                let d = (k + 1) * sides + (q + 1) % sides
                idx.append(contentsOf: [a, c, b, b, c, d].map { UInt32($0) })
            }
        }
    }
    return (pos, idx)
}
