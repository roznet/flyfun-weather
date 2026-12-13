import Foundation

// Layer switches and choices of the 3D Synoptic view (#1088): the web's `state.ts`, same keys,
// same defaults, same labels, so a pilot moving between clients finds the same scene.

nonisolated enum A3DLayer: String, CaseIterable, Hashable, Sendable {
    case terrain, isobars, centres, fronts, clouds, cells, convection, freezing, m10, icing, precip, airports, dip

    var label: String {
        switch self {
        case .terrain: "Terrain"
        case .isobars: "Isobars"
        case .centres: "H / L"
        case .fronts: "Fronts (exp.)"
        case .clouds: "Cloud"
        case .cells: "Show cells"
        case .convection: "Convection"
        case .freezing: "0 °C level"
        case .m10: "−10 °C level"
        case .icing: "Icing proxy"
        case .precip: "Precip"
        case .airports: "Airports"
        case .dip: "Pressure dip"
        }
    }

    var isDefault: Bool {
        switch self {
        case .cells, .freezing, .m10, .icing: false
        default: true
        }
    }
}

nonisolated struct A3DSettings: Hashable, Sendable {
    var layers: Set<A3DLayer> = Set(A3DLayer.allCases.filter(\.isDefault))
    /// Wind ribbon level, hPa; 0 = off.
    var wind: Int = A3DSettings.defaultWind
    /// Cloud puff threshold, %.
    var cloudMin: Int = A3DSettings.defaultCloudMin
    /// Vertical exaggeration.
    var vex: Int = A3DSettings.defaultVex

    func on(_ l: A3DLayer) -> Bool { layers.contains(l) }

    func toggled(_ l: A3DLayer) -> A3DSettings {
        var s = self
        if on(l) { s.layers.remove(l) } else { s.layers.insert(l) }
        return s
    }

    /// Overrides of the defaults, the web's `syn.l3d` ("-fronts,icing"), in layer order.
    var layerOverrides: String {
        A3DLayer.allCases.filter { on($0) != $0.isDefault }.map { on($0) ? $0.rawValue : "-\($0.rawValue)" }.joined(separator: ",")
    }

    static let windChoices = [0, 925, 850, 700, 500, 300, 250]
    static let defaultWind = 850
    static let cloudChoices = [30, 50, 70, 90]
    static let defaultCloudMin = 50
    static let vexChoices = [30, 60, 120]
    static let defaultVex = 60

    /// Flight level of a pressure surface: pressure altitude on 1013.25 hPa (web `LEVEL_FL`).
    static let levelFL: [Int: Int] = [925: 25, 850: 50, 700: 100, 500: 180, 300: 300, 250: 340]

    /// "Wind FL50 (850 hPa)", or "Wind off" for 0.
    static func windLabel(_ hpa: Int) -> String {
        if hpa == 0 { return "Wind off" }
        guard let fl = levelFL[hpa] else { return "Wind \(hpa) hPa" }
        return "Wind FL\(fl) (\(hpa) hPa)"
    }

    /// "precip,-fronts" -> layer set; unknown names ignored (web `parseLayerOverrides`).
    static func parseLayerOverrides(_ raw: String?) -> Set<A3DLayer> {
        var out = Set(A3DLayer.allCases.filter(\.isDefault))
        for tok in (raw ?? "").split(separator: ",") {
            let t = tok.trimmingCharacters(in: .whitespaces)
            guard !t.isEmpty else { continue }
            var key = t
            if key.hasPrefix("-") || key.hasPrefix("+") { key.removeFirst() }
            guard let layer = A3DLayer(rawValue: key) else { continue }
            if t.hasPrefix("-") { out.remove(layer) } else { out.insert(layer) }
        }
        return out
    }

    static func fromLink(l3d: String?, wind: Int?, cloud: Int?, vex: Int?) -> A3DSettings {
        A3DSettings(
            layers: parseLayerOverrides(l3d),
            wind: wind.flatMap { windChoices.contains($0) ? $0 : nil } ?? defaultWind,
            cloudMin: cloud.flatMap { cloudChoices.contains($0) ? $0 : nil } ?? defaultCloudMin,
            vex: vex.flatMap { vexChoices.contains($0) ? $0 : nil } ?? defaultVex
        )
    }
}
