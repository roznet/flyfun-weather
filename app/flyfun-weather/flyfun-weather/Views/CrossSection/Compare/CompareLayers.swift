import Foundation

/// The layers compare mode can show, one at a time (#1044). The same set as web
/// `compare-layers.ts`, keyed by the **server's** ids (the keys of
/// `CompareAgreement.bands` / `.lines`), which differ from the single-model
/// layer ids for the lines (`minus-10c-level` here, `minus-10c` there).
///
/// Grouped by `LayerFamily`, because compare mode re-uses the family chips under
/// the chart as a pick-one: a tap picks the family, press and hold picks the
/// method inside it.
struct CompareLayer: Identifiable, Equatable {
    enum Kind { case band, line }

    /// Server id, e.g. `sfip-bands`.
    let id: String
    let family: LayerFamily
    /// The method's short name, shown on the chip: `Icing · SFIP`.
    let method: String
    /// Full name for the readout and accessibility: `SFIP icing`.
    let name: String
    let kind: Kind
}

/// How the `some` tier and the turbulence ramp are drawn (web `textureKindFor`).
enum CompareTexture: Equatable {
    /// Clouds: sparse dots.
    case dots
    /// Icing and convection: thin diagonal hatch.
    case hatch
    /// CAT and inversions (a hue ramp): opacity tiers instead of textures.
    case opacity
}

enum CompareLayers {
    static let all: [CompareLayer] = [
        // Clouds keep the square ids: the texture needs crisp shapes (web).
        CompareLayer(id: "square-nwp-cloud-bands", family: .clouds, method: "NWP", name: "NWP clouds", kind: .band),
        CompareLayer(id: "square-cloud-bands", family: .clouds, method: "DD", name: "DD clouds", kind: .band),
        CompareLayer(id: "thermo-convective-bg", family: .convection, method: "Thermo", name: "Thermo convection", kind: .band),
        CompareLayer(id: "nwp-convective-bg", family: .convection, method: "NWP", name: "NWP convection", kind: .band),
        CompareLayer(id: "icing-ogimet-nwp-bands", family: .icing, method: "Ogimet-NWP", name: "Ogimet-NWP icing", kind: .band),
        CompareLayer(id: "icing-bands", family: .icing, method: "Ogimet-DD", name: "Ogimet-DD icing", kind: .band),
        CompareLayer(id: "sfip-bands", family: .icing, method: "SFIP", name: "SFIP icing", kind: .band),
        CompareLayer(id: "cat-bands", family: .turbulence, method: "CAT", name: "CAT", kind: .band),
        CompareLayer(id: "inversion-bands", family: .turbulence, method: "Inversions", name: "Inversions", kind: .band),
        CompareLayer(id: "freezing-level", family: .levels, method: "0°C", name: "0°C level", kind: .line),
        CompareLayer(id: "minus-10c-level", family: .levels, method: "−10°C", name: "−10°C level", kind: .line),
        CompareLayer(id: "minus-20c-level", family: .levels, method: "−20°C", name: "−20°C level", kind: .line),
        CompareLayer(id: "lcl-line", family: .stability, method: "LCL", name: "LCL", kind: .line),
        CompareLayer(id: "lfc-line", family: .stability, method: "LFC", name: "LFC", kind: .line),
        CompareLayer(id: "el-line", family: .stability, method: "EL", name: "EL", kind: .line),
    ]

    /// Web's default compare layer (`vizSettings.compareLayer`).
    static let defaultLayerId = "icing-bands"

    /// The families compare offers, in bar order. Observed is not a model
    /// output, so there is nothing to compare.
    static let families: [LayerFamily] = LayerFamily.allCases.filter { family in
        all.contains { $0.family == family }
    }

    static func layer(_ id: String) -> CompareLayer? { all.first { $0.id == id } }

    static func layers(in family: LayerFamily) -> [CompareLayer] { all.filter { $0.family == family } }

    static func texture(for id: String) -> CompareTexture {
        switch id {
        case "square-cloud-bands", "square-nwp-cloud-bands": .dots
        case "cat-bands", "inversion-bands": .opacity
        default: .hatch
        }
    }

    static func isConvection(_ id: String) -> Bool {
        id == "thermo-convective-bg" || id == "nwp-convective-bg"
    }

    /// The layer a family opens on: the method this briefing graded with (the
    /// same `gradedMethods` FlyFun resolves through), else the family's first.
    /// Clouds always resolve to the square style, whatever the user draws in.
    static func preferredLayer(in family: LayerFamily, gradedMethods: [LayerGroup: String]) -> CompareLayer? {
        let candidates = layers(in: family)
        for group in family.groups where CrossSectionPresets.methodGroups.contains(group) {
            if let id = CrossSectionPresets.preferredLayer(for: group, method: gradedMethods[group], cloudStyle: .square),
               let hit = candidates.first(where: { $0.id == id }) {
                return hit
            }
        }
        return candidates.first
    }

    /// The family a Focus lens is about, for seeding compare: the first family
    /// that owns one of the lens's groups and has something to compare.
    static func family(forLens lens: AdvisoryPreset) -> LayerFamily? {
        for group in lens.groups {
            if let family = LayerFamily.family(for: group), families.contains(family) { return family }
        }
        return nil
    }
}

// MARK: - Readout text (pure; unit-tested)

enum CompareReadout {
    static func phrase(_ tier: AgreementTier) -> String {
        switch tier {
        case .all: "all agree"
        case .most: "most agree"
        case .some: "few agree"
        }
    }

    /// A value as the readout prints it: `35%`, `✓`/`✗` for inversions, else
    /// the label (`moderate`).
    static func value(_ v: AgreementValue, layerId: String) -> String {
        switch v {
        case .percent(let n): return "\(Int(n.rounded()))%"
        case .label(let s):
            if layerId == "inversion-bands" { return s == "none" ? "✗" : "✓" }
            return s
        }
    }

    /// `2 of 3, most agree, most reach moderate, worst severe`, the server's
    /// interval in words (web `formatIntervalReadout`).
    static func summary(_ iv: AgreementInterval, layerId: String) -> String {
        var s = "\(iv.agree) of \(iv.withData), \(phrase(iv.tier))"
        if layerId != "inversion-bands" {
            if iv.tier != .some { s += ", most reach \(value(iv.severity, layerId: layerId))" }
            s += ", worst \(value(iv.worst, layerId: layerId))"
        }
        return s
    }

    /// `ECMWF moderate · GFS light`, in the order the agreement lists models.
    static func perModel(_ byModel: [String: AgreementValue], order: [String], layerId: String) -> String {
        order.compactMap { m in
            byModel[m].map { "\(m.shortModelName) \(value($0, layerId: layerId))" }
        }.joined(separator: " · ")
    }

    /// The interval that covers an altitude at a point, or nil.
    static func interval(at altitudeFt: Double, in point: AgreementBandPoint?) -> AgreementInterval? {
        point?.intervals.first { altitudeFt >= $0.baseFt && altitudeFt <= $0.topFt }
    }

    /// The readout chips at a cursor: what the server says at that cell, then
    /// each model's own value. Empty when there is nothing to say.
    static func chips(
        agreement: CompareAgreement, layer: CompareLayer, pointIndex: Int, altitudeFt: Double?
    ) -> [String] {
        switch layer.kind {
        case .band:
            guard let points = agreement.bands[layer.id],
                  let point = points.first(where: { $0.pointIndex == pointIndex }) ?? points[safe: pointIndex]
            else { return [] }
            var out: [String] = []
            if let alt = altitudeFt, let iv = interval(at: alt, in: point) {
                out.append("\(layer.name): \(summary(iv, layerId: layer.id))")
                out.append(perModel(iv.byModel, order: agreement.models, layerId: layer.id))
            } else if let byModel = point.byModel {
                // Convection outside a tower: still each model's own risk here.
                out.append(perModel(byModel.mapValues { .label($0) }, order: agreement.models, layerId: layer.id))
            } else {
                out.append("\(layer.name): none of \(point.withData)")
            }
            if !point.noData.isEmpty {
                out.append("No data: " + point.noData.map(\.shortModelName).joined(separator: ", "))
            }
            return out.filter { !$0.isEmpty }
        case .line:
            guard let points = agreement.lines[layer.id],
                  let p = points.first(where: { $0.pointIndex == pointIndex }) ?? points[safe: pointIndex],
                  p.withData > 0, let lo = p.minFt, let hi = p.maxFt, let mean = p.meanFt
            else { return [] }
            let models = p.withData == 1 ? "1 model" : "\(p.withData) models"
            return ["\(layer.name): \(altitude(lo))–\(altitude(hi)), mean \(Int(mean.rounded()).formatted()) ft (\(models))"]
        }
    }

    static func altitude(_ ft: Double) -> String {
        ft >= 10000 ? "FL\(Int((ft / 100).rounded()))" : "\(Int(ft.rounded()).formatted()) ft"
    }
}

nonisolated extension Array {
    /// Element at `index`, or nil when out of range.
    subscript(safe index: Int) -> Element? {
        indices.contains(index) ? self[index] : nil
    }
}
