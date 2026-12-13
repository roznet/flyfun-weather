import Foundation

// The 3D scene's ground look and basemap (#1088): the web's `ground.ts`. Colours are linear RGB,
// as three.js holds them; the renderers convert to sRGB at output, as the WebGL output step does,
// so the three clients show the same land, sea and shading.

/// Linear RGB.
typealias A3DRGB = SIMD3<Float>

nonisolated struct A3DLandGrid: Sendable {
    let lat0, lon0, dlat, dlon: Double
    let nlat, nlon: Int
    /// Land fraction 0 (sea) ... 255 (land), row-major from lat0 northward.
    let frac: [UInt8]
}

/// `web/geo/atmos3d-basemap.json` (Natural Earth 50 m): coast and border lines in degrees.
nonisolated struct A3DBasemap: Sendable {
    /// [lon, lat, lon, lat, ...] per line, degrees.
    let coast: [[Double]]
    let borders: [[Double]]
    let land: A3DLandGrid?

    /// Parse the basemap JSON; nil when it is not the expected shape.
    static func parse(_ data: Data) -> A3DBasemap? {
        guard let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let scale = A3DDecoder.number(o["scale"]), scale != 0 else { return nil }
        func lines(_ k: String) -> [[Double]]? {
            guard let arr = o[k] as? [Any] else { return [] }
            var out: [[Double]] = []
            for l in arr {
                guard let nums = l as? [Any] else { return nil }
                var line: [Double] = []
                line.reserveCapacity(nums.count)
                for n in nums {
                    guard let v = A3DDecoder.number(n) else { return nil }
                    line.append(v / scale)
                }
                out.append(line)
            }
            return out
        }
        guard let coast = lines("coast"), let borders = lines("borders") else { return nil }
        var land: A3DLandGrid?
        if let d = o["land"] as? [String: Any],
           let lat0 = A3DDecoder.number(d["lat0"]), let lon0 = A3DDecoder.number(d["lon0"]),
           let dlat = A3DDecoder.number(d["dlat"]), let dlon = A3DDecoder.number(d["dlon"]),
           let nlat = A3DDecoder.int(d["nlat"]), let nlon = A3DDecoder.int(d["nlon"]),
           let b64 = d["b64"] as? String, let bytes = Data(base64Encoded: b64), bytes.count == nlat * nlon {
            land = A3DLandGrid(lat0: lat0, lon0: lon0, dlat: dlat, dlon: dlon, nlat: nlat, nlon: nlon, frac: [UInt8](bytes))
        }
        return A3DBasemap(coast: coast, borders: borders, land: land)
    }
}

/// Bilinear land fraction in [0, 1]; outside the grid counts as sea.
nonisolated func a3dLandAt(_ g: A3DLandGrid, _ lat: Double, _ lon: Double) -> Double {
    let fi = (lat - g.lat0) / g.dlat
    let fj = (lon - g.lon0) / g.dlon
    guard fi >= 0, fj >= 0, fi <= Double(g.nlat - 1), fj <= Double(g.nlon - 1) else { return 0 }
    let i = min(g.nlat - 2, Int(fi.rounded(.down)))
    let j = min(g.nlon - 2, Int(fj.rounded(.down)))
    let a = fi - Double(i), b = fj - Double(j)
    func v(_ ii: Int, _ jj: Int) -> Double { Double(g.frac[ii * g.nlon + jj]) }
    return ((1 - a) * ((1 - b) * v(i, j) + b * v(i, j + 1)) + a * ((1 - b) * v(i + 1, j) + b * v(i + 1, j + 1))) / 255
}

nonisolated enum A3DColour {
    private static func toLinear(_ c: Double) -> Double { c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4) }
    private static func toSrgb(_ c: Double) -> Double { c <= 0.0031308 ? c * 12.92 : 1.055 * pow(c, 1 / 2.4) - 0.055 }

    /// sRGB hex -> linear RGB (what `new THREE.Color(hex)` holds).
    static func linear(_ hex: Int) -> A3DRGB {
        A3DRGB(
            Float(toLinear(Double((hex >> 16) & 255) / 255)),
            Float(toLinear(Double((hex >> 8) & 255) / 255)),
            Float(toLinear(Double(hex & 255) / 255))
        )
    }

    /// Linear RGB (clamped) -> 8-bit sRGB components.
    static func srgb8(_ c: A3DRGB) -> (Int, Int, Int) {
        func f(_ v: Float) -> Int { Int((255 * toSrgb(min(1, max(0, Double(v))))).rounded()) }
        return (f(c.x), f(c.y), f(c.z))
    }

    static func mix(_ a: A3DRGB, _ b: A3DRGB, _ t: Double) -> A3DRGB { a + (b - a) * Float(t) }
}

/// Muted, mid-dark ground so white cloud is the brightest thing and the front colours keep their contrast.
nonisolated enum A3DPaper {
    static let sea = A3DColour.linear(0x34505f)
    static let land = A3DColour.linear(0x5f6b52)
    static let landMid = A3DColour.linear(0x7d7356)
    static let landHigh = A3DColour.linear(0x8a8682)
    static let wideSea = A3DColour.linear(0x2c434f)
    static let wideLand = A3DColour.linear(0x4f5747)
    static let unknown = A3DColour.linear(0x4a5a5c)

    /// Scene background (sRGB).
    static let bgHex = 0x10191e
    static let coastHex = 0xd3dde2
    static let coastOpacity: Float = 0.7
    static let borderHex = 0xc4ccd1
    static let borderOpacity: Float = 0.45
    static let graticuleHex = 0xb9c4ca
    static let graticuleOpacity: Float = 0.18

    /// Ground colour at a height above the sea, for a land fraction.
    static func groundColour(_ landFrac: Double, _ zM: Double) -> A3DRGB {
        let t = min(1, max(0, zM) / 2500)
        let relief = t < 0.4 ? A3DColour.mix(land, landMid, t / 0.4) : A3DColour.mix(landMid, landHigh, (t - 0.4) / 0.6)
        return A3DColour.mix(sea, relief, landFrac)
    }

    /// Light from the north-west, high; scene axes x east, y up, z south.
    private static let sun: SIMD3<Double> = {
        let v = SIMD3<Double>(-1, 1.4, -1)
        return v / (v * v).sum().squareRoot()
    }()
    private static let shadeGain = 2.2

    /// Colour factor for a surface normal: level ground 1, slopes facing the light brighten, others darken.
    static func shadeFactor(_ nx0: Double, _ ny0: Double, _ nz0: Double) -> Double {
        var n = SIMD3(nx0, ny0, nz0)
        if n.y < 0 { n = -n }
        let len0 = (n * n).sum().squareRoot()
        let len = len0 > 0 ? len0 : 1
        let d = (n * sun).sum() / len
        return min(1.6, max(0.45, 1 + shadeGain * (d - sun.y)))
    }
}
