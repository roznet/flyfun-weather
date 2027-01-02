import Foundation

// Reader for the `.a3d` step file of the 3D Synoptic view (#1088, port of the web's
// `web/ts/visualization/atmos3d/decode.ts`; the server writes it in `atmos3d/encode.py`).
//
//   "A3D1" | u32 header_len | header JSON (utf-8, space-padded to 4 bytes)
//          | arrays, little-endian, each starting on a 4-byte boundary
//
// Physical value = q * scale + add; q == nodata -> NaN. Every array spec is checked against the
// buffer (dtype, length = shape x itemsize, aligned, inside the file) before any value is read.
// Arrays are looked up by name, unknown names and header keys are ignored and every array is
// optional (designs/atmos3d.md § Format versions): one of four readers (Python, web, iOS, Android).

nonisolated enum A3D {
    static let magic = "A3D1"
    static let format = 1
}

nonisolated struct A3DFormatError: Error, LocalizedError, Equatable {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

nonisolated struct A3DLattice: Equatable, Sendable {
    let lat0, lon0, dlat, dlon: Double
    let nLat, nLon: Int
}

nonisolated struct A3DCentre: Sendable {
    let kind: String
    let lat, lon, mslHpa: Double
    let closedBy: String?
    /// On the frame's edge: the real centre lies outside the data.
    let outside: Bool
}

nonisolated struct A3DTower: Sendable {
    let lat, lon: Double
    let baseM: Double?
    let topM: Double
    let nCells: Int
    let areaKm2, cpMaxMmH: Double
    let risk: String?
    let mucapeMaxJkg, lightningMax: Double?
    let lightning: Bool?
    /// weak / moderate / strong (server's, from CAPE + lightning); nil on older steps.
    let strength: String?
}

/// One vertex of a front line: lon, lat, height m MSL (nil: the level's fallback height).
nonisolated struct A3DFrontPoint: Sendable {
    let lon, lat: Double
    let zM: Double?
}

/// [segment, upper line index, upper vertex a, upper vertex b]
nonisolated struct A3DFrontLink: Sendable {
    let segment, upperLine, a, b: Int
}

nonisolated struct A3DFrontLine: Sendable {
    let kind: String
    let lengthKm: Double
    let points: [A3DFrontPoint]
    let links: [A3DFrontLink]
    /// (segment, side): side +1 = symbols on the left of the line's direction.
    let symbols: [(Int, Int)]
}

nonisolated struct A3DFronts: Sendable {
    let levels: [String: [A3DFrontLine]]
    let status: String
    let gate: String
    let experimental: Bool
}

nonisolated struct A3DArraySpec: Sendable {
    let name: String
    let dtype: String
    let shape: [Int]
    let offset, length: Int
    let scale, add: Double
    let nodata: Int
}

nonisolated struct A3DHeader: @unchecked Sendable {
    let format: Int
    let model, initTime, valid: String
    let step: Int
    let europe, wide: A3DLattice
    let levels, windLevels, frontLevels: [Int]
    /// Extra cloud levels (#1162: 950/900/800 hPa), drawn with `levels` as cloud only; empty on
    /// steps built before them.
    let cloudLevels: [Int]
    let centres: [A3DCentre]
    let towers: [A3DTower]
    let fronts: A3DFronts?
    /// `rules` and `provenance` as parsed JSON (the legend reads a few keys).
    let rules: [String: Any]
    let provenance: [String: Any]
    let arrays: [A3DArraySpec]
}

nonisolated struct A3DStep: Sendable {
    let header: A3DHeader
    let arrays: [String: [Float]]
}

nonisolated enum A3DDecoder {
    private static let dtypes: [String: (size: Int, nodata: Int)] = [
        "uint8": (1, 255), "int8": (1, -128), "uint16": (2, 65535), "int16": (2, -32768),
    ]

    /// Parse one step file. Throws `A3DFormatError` on anything malformed.
    static func decode(_ data: Data) throws -> A3DStep {
        let bytes = [UInt8](data)
        guard bytes.count >= 8 else { throw A3DFormatError("file too short") }
        guard String(bytes: bytes[0..<4], encoding: .isoLatin1) == A3D.magic else { throw A3DFormatError("bad magic") }
        let hlen = Int(UInt32(bytes[4]) | UInt32(bytes[5]) << 8 | UInt32(bytes[6]) << 16 | UInt32(bytes[7]) << 24)
        let start = 8 + hlen
        guard hlen > 0, start <= bytes.count else { throw A3DFormatError("header length past end of file") }
        guard start % 4 == 0 else { throw A3DFormatError("array block not aligned") }
        let json: Any
        do {
            json = try JSONSerialization.jsonObject(with: Data(bytes[8..<start]))
        } catch {
            throw A3DFormatError("header is not JSON (\(error.localizedDescription))")
        }
        guard let h = json as? [String: Any], int(h["format"]) == A3D.format else {
            throw A3DFormatError("unknown format version")
        }
        guard let arrayList = h["arrays"] as? [Any] else { throw A3DFormatError("no array list") }
        let body = bytes.count - start
        let specs = try arrayList.map(parseSpec)
        var arrays: [String: [Float]] = [:]
        for spec in specs {
            guard let dt = dtypes[spec.dtype] else { throw A3DFormatError("\(spec.name): unknown dtype \(spec.dtype)") }
            // Shape dims are each <= Int32.max: multiply without trapping on a hostile header.
            let product = spec.shape.reduce((1, false)) { acc, d in
                let r = acc.0.multipliedReportingOverflow(by: d)
                return (r.partialValue, acc.1 || r.overflow)
            }
            guard !product.1, product.0 <= Int(Int32.max) else { throw A3DFormatError("\(spec.name): bad shape") }
            let n = product.0
            guard spec.length == n * dt.size else { throw A3DFormatError("\(spec.name): length does not match shape") }
            guard spec.offset >= 0, spec.offset % 4 == 0, spec.offset + spec.length <= body else {
                throw A3DFormatError("\(spec.name): outside the file")
            }
            guard spec.nodata == dt.nodata else { throw A3DFormatError("\(spec.name): unexpected nodata") }
            arrays[spec.name] = readArray(bytes, at: start + spec.offset, count: n, spec: spec)
        }
        return A3DStep(header: try parseHeader(h, specs: specs), arrays: arrays)
    }

    private static func readArray(_ b: [UInt8], at: Int, count n: Int, spec: A3DArraySpec) -> [Float] {
        var out = [Float](repeating: 0, count: n)
        for i in 0..<n {
            let q: Int
            switch spec.dtype {
            case "uint8": q = Int(b[at + i])
            case "int8": q = Int(Int8(bitPattern: b[at + i]))
            case "uint16": q = Int(UInt16(b[at + 2 * i]) | UInt16(b[at + 2 * i + 1]) << 8)
            default: q = Int(Int16(bitPattern: UInt16(b[at + 2 * i]) | UInt16(b[at + 2 * i + 1]) << 8))
            }
            out[i] = q == spec.nodata ? .nan : Float(Double(q) * spec.scale + spec.add)
        }
        return out
    }

    private static func parseSpec(_ e: Any) throws -> A3DArraySpec {
        guard let o = e as? [String: Any] else { throw A3DFormatError("array spec is not an object") }
        guard let name = o["name"] as? String else { throw A3DFormatError("array spec without a name") }
        guard let shapeList = o["shape"] as? [Any] else { throw A3DFormatError("\(name): bad shape") }
        let shape: [Int] = try shapeList.map {
            guard let d = number($0), d >= 0, d == d.rounded(), d <= Double(Int32.max) else { throw A3DFormatError("\(name): bad shape") }
            return Int(d)
        }
        func need(_ k: String) throws -> Double {
            guard let v = number(o[k]) else { throw A3DFormatError("\(name): no \(k)") }
            return v
        }
        // Int(Double) traps outside Int's range (1e30, NaN): a whole number within Int32, else malformed.
        func needInt(_ k: String) throws -> Int {
            let d = try need(k)
            guard d == d.rounded(), abs(d) <= Double(Int32.max) else { throw A3DFormatError("\(name): bad \(k)") }
            return Int(d)
        }
        return A3DArraySpec(
            name: name, dtype: o["dtype"] as? String ?? "", shape: shape,
            offset: try needInt("offset"), length: try needInt("length"),
            scale: try need("scale"), add: number(o["add"]) ?? 0, nodata: try needInt("nodata")
        )
    }

    private static func lattice(_ o: Any?) throws -> A3DLattice {
        guard let o = o as? [String: Any] else { throw A3DFormatError("no frame") }
        return A3DLattice(
            lat0: number(o["lat0"]) ?? 0, lon0: number(o["lon0"]) ?? 0,
            dlat: number(o["dlat"]) ?? 1, dlon: number(o["dlon"]) ?? 1,
            nLat: int(o["n_lat"]) ?? 0, nLon: int(o["n_lon"]) ?? 0
        )
    }

    private static func parseHeader(_ h: [String: Any], specs: [A3DArraySpec]) throws -> A3DHeader {
        guard let frame = h["frame"] as? [String: Any] else { throw A3DFormatError("no frame") }
        let centres: [A3DCentre] = (h["centres"] as? [Any] ?? []).compactMap { c in
            guard let o = c as? [String: Any], let kind = o["kind"] as? String,
                  let lat = number(o["lat"]), let lon = number(o["lon"]), let msl = number(o["msl_hpa"]) else { return nil }
            return A3DCentre(kind: kind, lat: lat, lon: lon, mslHpa: msl, closedBy: o["closed_by"] as? String,
                             outside: o["outside"] as? Bool ?? false)
        }
        let towers: [A3DTower] = (h["towers"] as? [Any] ?? []).compactMap { t in
            guard let o = t as? [String: Any], let lat = number(o["lat"]), let lon = number(o["lon"]),
                  let top = number(o["top_m"]) else { return nil }
            return A3DTower(
                lat: lat, lon: lon, baseM: number(o["base_m"]), topM: top, nCells: int(o["n_cells"]) ?? 0,
                areaKm2: number(o["area_km2"]) ?? 0, cpMaxMmH: number(o["cp_max_mm_h"]) ?? 0, risk: o["risk"] as? String,
                mucapeMaxJkg: number(o["mucape_max_jkg"]), lightningMax: number(o["lightning_max"]),
                lightning: o["lightning"] as? Bool, strength: o["strength"] as? String
            )
        }
        return A3DHeader(
            format: int(h["format"]) ?? A3D.format,
            model: h["model"] as? String ?? "ecmwf",
            initTime: h["init"] as? String ?? "",
            valid: h["valid"] as? String ?? "",
            step: int(h["step"]) ?? 0,
            europe: try lattice(frame["europe"]),
            wide: try lattice(frame["wide"]),
            levels: ints(h["levels"]),
            windLevels: ints(h["wind_levels"]),
            frontLevels: ints(h["front_levels"]),
            cloudLevels: ints(h["cloud_levels"]),
            centres: centres,
            towers: towers,
            fronts: (h["fronts"] as? [String: Any]).map(parseFronts),
            rules: h["rules"] as? [String: Any] ?? [:],
            provenance: h["provenance"] as? [String: Any] ?? [:],
            arrays: specs
        )
    }

    private static func parseFronts(_ o: [String: Any]) -> A3DFronts {
        var levels: [String: [A3DFrontLine]] = [:]
        for (k, v) in o["levels"] as? [String: Any] ?? [:] {
            levels[k] = (v as? [Any] ?? []).compactMap(parseFrontLine)
        }
        return A3DFronts(levels: levels, status: o["status"] as? String ?? "", gate: o["gate"] as? String ?? "default",
                         experimental: o["experimental"] as? Bool ?? false)
    }

    private static func parseFrontLine(_ e: Any) -> A3DFrontLine? {
        guard let o = e as? [String: Any] else { return nil }
        let points: [A3DFrontPoint] = (o["points"] as? [Any] ?? []).compactMap { p in
            guard let a = p as? [Any], a.count >= 2, let lon = number(a[0]), let lat = number(a[1]) else { return nil }
            return A3DFrontPoint(lon: lon, lat: lat, zM: a.count > 2 ? number(a[2]) : nil)
        }
        let links: [A3DFrontLink] = (o["links"] as? [Any] ?? []).compactMap { l in
            let a = (l as? [Any] ?? []).compactMap(int)
            return a.count >= 4 ? A3DFrontLink(segment: a[0], upperLine: a[1], a: a[2], b: a[3]) : nil
        }
        let symbols: [(Int, Int)] = (o["symbols"] as? [Any] ?? []).compactMap { s in
            let a = (s as? [Any] ?? []).compactMap(int)
            return a.count >= 2 ? (a[0], a[1]) : nil
        }
        return A3DFrontLine(kind: o["kind"] as? String ?? "other", lengthKm: number(o["length_km"]) ?? 0,
                            points: points, links: links, symbols: symbols)
    }

    // Tolerant JSON readers: a missing or mistyped value reads as nil. JSONSerialization gives
    // NSNumber for numbers and booleans; a boolean is not a number here.
    static func number(_ v: Any?) -> Double? {
        guard let n = v as? NSNumber, !isBool(n) else { return nil }
        return n.doubleValue
    }

    /// A whole number within Int32, else nil (never traps, unlike `Int(Double)`).
    static func int(_ v: Any?) -> Int? {
        guard let d = number(v), d == d.rounded(), abs(d) <= Double(Int32.max) else { return nil }
        return Int(d)
    }

    private static func isBool(_ n: NSNumber) -> Bool {
        #if canImport(Darwin)
        return CFGetTypeID(n) == CFBooleanGetTypeID()
        #else
        return type(of: n) == type(of: NSNumber(value: true))
        #endif
    }

    private static func ints(_ v: Any?) -> [Int] { (v as? [Any] ?? []).compactMap(int) }
}
