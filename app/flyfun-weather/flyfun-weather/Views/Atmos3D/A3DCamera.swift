import Foundation

// Orbit camera of the 3D Synoptic view (#1088), the web scene's: drag rotates, two fingers pan
// and pinch, double tap flies to the ground point one zoom step closer, presets fly with an ease.
// Gestures and drawing both run on the main thread here (MTKView draws on main), so no lock.
// Same numbers as the Android `A3DCamera.kt`.

/// Column-major 4x4 float matrix (the layout Metal's `float4x4` reads).
nonisolated struct A3DMat4: Equatable, Sendable {
    var m: [Float]

    static let identity = A3DMat4(m: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])

    static func * (a: A3DMat4, b: A3DMat4) -> A3DMat4 {
        var o = [Float](repeating: 0, count: 16)
        for c in 0..<4 {
            for r in 0..<4 {
                var s: Float = 0
                for k in 0..<4 { s += a.m[k * 4 + r] * b.m[c * 4 + k] }
                o[c * 4 + r] = s
            }
        }
        return A3DMat4(m: o)
    }

    func apply(_ v: SIMD4<Float>) -> SIMD4<Float> {
        SIMD4(
            m[0] * v.x + m[4] * v.y + m[8] * v.z + m[12] * v.w,
            m[1] * v.x + m[5] * v.y + m[9] * v.z + m[13] * v.w,
            m[2] * v.x + m[6] * v.y + m[10] * v.z + m[14] * v.w,
            m[3] * v.x + m[7] * v.y + m[11] * v.z + m[15] * v.w
        )
    }

    /// Right-handed look-at (gluLookAt).
    static func lookAt(eye: SIMD3<Float>, target: SIMD3<Float>, up: SIMD3<Float>) -> A3DMat4 {
        func norm(_ v: SIMD3<Float>) -> SIMD3<Float> { let l = (v * v).sum().squareRoot(); return l > 0 ? v / l : v }
        func cross(_ a: SIMD3<Float>, _ b: SIMD3<Float>) -> SIMD3<Float> {
            SIMD3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x)
        }
        let f = norm(target - eye)
        let s = norm(cross(f, up))
        let u = cross(s, f)
        return A3DMat4(m: [
            s.x, u.x, -f.x, 0,
            s.y, u.y, -f.y, 0,
            s.z, u.z, -f.z, 0,
            -(s * eye).sum(), -(u * eye).sum(), (f * eye).sum(), 1,
        ])
    }

    /// Perspective with Metal's clip depth (0...1), vertical field of view in degrees.
    static func perspective(fovDeg: Float, aspect: Float, near: Float, far: Float) -> A3DMat4 {
        let f = 1 / tan(fovDeg * .pi / 360)
        return A3DMat4(m: [
            f / aspect, 0, 0, 0,
            0, f, 0, 0,
            0, 0, far / (near - far), -1,
            0, 0, near * far / (near - far), 0,
        ])
    }

    /// General inverse; nil when singular.
    var inverse: A3DMat4? {
        let a = m.map(Double.init)
        var inv = [Double](repeating: 0, count: 16)
        inv[0] = a[5] * a[10] * a[15] - a[5] * a[11] * a[14] - a[9] * a[6] * a[15] + a[9] * a[7] * a[14] + a[13] * a[6] * a[11] - a[13] * a[7] * a[10]
        inv[4] = -a[4] * a[10] * a[15] + a[4] * a[11] * a[14] + a[8] * a[6] * a[15] - a[8] * a[7] * a[14] - a[12] * a[6] * a[11] + a[12] * a[7] * a[10]
        inv[8] = a[4] * a[9] * a[15] - a[4] * a[11] * a[13] - a[8] * a[5] * a[15] + a[8] * a[7] * a[13] + a[12] * a[5] * a[11] - a[12] * a[7] * a[9]
        inv[12] = -a[4] * a[9] * a[14] + a[4] * a[10] * a[13] + a[8] * a[5] * a[14] - a[8] * a[6] * a[13] - a[12] * a[5] * a[10] + a[12] * a[6] * a[9]
        inv[1] = -a[1] * a[10] * a[15] + a[1] * a[11] * a[14] + a[9] * a[2] * a[15] - a[9] * a[3] * a[14] - a[13] * a[2] * a[11] + a[13] * a[3] * a[10]
        inv[5] = a[0] * a[10] * a[15] - a[0] * a[11] * a[14] - a[8] * a[2] * a[15] + a[8] * a[3] * a[14] + a[12] * a[2] * a[11] - a[12] * a[3] * a[10]
        inv[9] = -a[0] * a[9] * a[15] + a[0] * a[11] * a[13] + a[8] * a[1] * a[15] - a[8] * a[3] * a[13] - a[12] * a[1] * a[11] + a[12] * a[3] * a[9]
        inv[13] = a[0] * a[9] * a[14] - a[0] * a[10] * a[13] - a[8] * a[1] * a[14] + a[8] * a[2] * a[13] + a[12] * a[1] * a[10] - a[12] * a[2] * a[9]
        inv[2] = a[1] * a[6] * a[15] - a[1] * a[7] * a[14] - a[5] * a[2] * a[15] + a[5] * a[3] * a[14] + a[13] * a[2] * a[7] - a[13] * a[3] * a[6]
        inv[6] = -a[0] * a[6] * a[15] + a[0] * a[7] * a[14] + a[4] * a[2] * a[15] - a[4] * a[3] * a[14] - a[12] * a[2] * a[7] + a[12] * a[3] * a[6]
        inv[10] = a[0] * a[5] * a[15] - a[0] * a[7] * a[13] - a[4] * a[1] * a[15] + a[4] * a[3] * a[13] + a[12] * a[1] * a[7] - a[12] * a[3] * a[5]
        inv[14] = -a[0] * a[5] * a[14] + a[0] * a[6] * a[13] + a[4] * a[1] * a[14] - a[4] * a[2] * a[13] - a[12] * a[1] * a[6] + a[12] * a[2] * a[5]
        inv[3] = -a[1] * a[6] * a[11] + a[1] * a[7] * a[10] + a[5] * a[2] * a[11] - a[5] * a[3] * a[10] - a[9] * a[2] * a[7] + a[9] * a[3] * a[6]
        inv[7] = a[0] * a[6] * a[11] - a[0] * a[7] * a[10] - a[4] * a[2] * a[11] + a[4] * a[3] * a[10] + a[8] * a[2] * a[7] - a[8] * a[3] * a[6]
        inv[11] = -a[0] * a[5] * a[11] + a[0] * a[7] * a[9] + a[4] * a[1] * a[11] - a[4] * a[3] * a[9] - a[8] * a[1] * a[7] + a[8] * a[3] * a[5]
        inv[15] = a[0] * a[5] * a[10] - a[0] * a[6] * a[9] - a[4] * a[1] * a[10] + a[4] * a[2] * a[9] + a[8] * a[1] * a[6] - a[8] * a[2] * a[5]
        let det = a[0] * inv[0] + a[1] * inv[4] + a[2] * inv[8] + a[3] * inv[12]
        guard abs(det) > 1e-12 else { return nil }
        return A3DMat4(m: inv.map { Float($0 / det) })
    }
}

nonisolated final class A3DCamera {
    static let near: Float = 1
    static let far: Float = 3000

    private(set) var orbit = A3DOrbit.overview
    private var goal: A3DOrbit?
    /// Drawable size in pixels.
    private(set) var width = 1.0
    private(set) var height = 1.0
    /// Points per pixel inverse (screen scale), to keep the web's per-CSS-pixel gesture rates.
    var scale = 1.0

    var target: A3DOrbit { goal ?? orbit }
    var aspect: Double { width / max(1, height) }
    var flying: Bool { goal != nil }

    func setSize(_ w: Double, _ h: Double) { width = max(1, w); height = max(1, h) }

    func cancelFlight() { goal = nil }

    func fly(_ o: A3DOrbit) { goal = o }

    /// Ease toward the goal (8 % per frame, as the web); false when there is none.
    @discardableResult
    func stepFlight() -> Bool {
        guard let g = goal else { return false }
        func ease(_ a: Double, _ b: Double) -> Double { abs(b - a) > 1e-3 ? a + (b - a) * 0.08 : b }
        let n = A3DOrbit(tx: ease(orbit.tx, g.tx), ty: ease(orbit.ty, g.ty), tz: ease(orbit.tz, g.tz),
                         r: ease(orbit.r, g.r), th: ease(orbit.th, g.th), ph: ease(orbit.ph, g.ph))
        orbit = n
        if n == g { goal = nil }
        return true
    }

    /// One-finger drag, in points (the web's CSS pixels).
    func rotate(_ dx: Double, _ dy: Double) {
        orbit.th -= dx * 0.006
        orbit.ph = min(A3DOrbit.phMax, max(A3DOrbit.phMin, orbit.ph - dy * 0.005))
    }

    /// Move the view centre by a screen offset in points (drag the map).
    func pan(_ dx: Double, _ dy: Double) {
        let s = orbit.r * 0.0016
        let c = cos(orbit.th), n = sin(orbit.th)
        orbit.tx -= (dx * c - dy * n) * s
        orbit.tz -= (-dx * n - dy * c) * s
    }

    /// Pinch: distance x `f` (< 1 in).
    func zoom(_ f: Double) { orbit.r = min(A3DOrbit.rMax, max(A3DOrbit.rMin, orbit.r * f)) }

    /// +/- buttons: zoom by a factor, eased like a preset.
    func zoomBy(_ f: Double) {
        var g = goal ?? orbit
        g.r = min(A3DOrbit.rMax, max(A3DOrbit.rMin, g.r * f))
        goal = g
    }

    /// Double tap: fly to centre the ground under the point (pixels), one zoom step closer.
    func flyToPoint(_ x: Double, _ y: Double) {
        guard let p = groundAt(x, y) else { return }
        var g = goal ?? orbit
        g.tx = p.x; g.tz = p.z; g.ty = min(10, max(0, p.y)); g.r = max(A3DOrbit.rMin, g.r * 0.6)
        goal = g
    }

    func viewMatrix() -> A3DMat4 {
        let e = orbit.position
        return .lookAt(eye: SIMD3(Float(e.x), Float(e.y), Float(e.z)),
                       target: SIMD3(Float(orbit.tx), Float(orbit.ty), Float(orbit.tz)), up: SIMD3(0, 1, 0))
    }

    func projectionMatrix() -> A3DMat4 {
        .perspective(fovDeg: Float(A3DOrbit.fovDeg), aspect: Float(aspect), near: Self.near, far: Self.far)
    }

    func viewProjection() -> A3DMat4 { projectionMatrix() * viewMatrix() }

    /// Screen position (pixels) of a scene point under `vp`, or nil behind the camera.
    func project(_ vp: A3DMat4, _ x: Float, _ y: Float, _ z: Float) -> (x: Double, y: Double)? {
        let o = vp.apply(SIMD4(x, y, z, 1))
        guard o.w > 1e-4 else { return nil }
        return (Double(o.x / o.w * 0.5 + 0.5) * width, Double(0.5 - o.y / o.w * 0.5) * height)
    }

    /// The point at the view target's height under a screen point (pixels); nil when the ray points at the sky.
    func groundAt(_ x: Double, _ y: Double) -> SIMD3<Double>? {
        guard let inv = viewProjection().inverse else { return nil }
        let nx = Float(x / width * 2 - 1), ny = Float(1 - y / height * 2)
        func unproject(_ z: Float) -> SIMD3<Double> {
            let o = inv.apply(SIMD4(nx, ny, z, 1))
            return SIMD3(Double(o.x / o.w), Double(o.y / o.w), Double(o.z / o.w))
        }
        let a = unproject(0), b = unproject(1)
        let dy = b.y - a.y
        guard abs(dy) > 1e-9 else { return nil }
        let t = (orbit.ty - a.y) / dy
        guard t >= 0 else { return nil }
        return SIMD3(a.x + (b.x - a.x) * t, orbit.ty, a.z + (b.z - a.z) * t)
    }
}
