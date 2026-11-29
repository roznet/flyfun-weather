import Foundation

/// Cross-section compare mode (#1044): one layer across several models, painted
/// from the server's agreement answer (`CompareAgreement`, #1043).
///
/// Its own small model rather than more state on `CrossSectionViewModel`, and
/// deliberately **not** the shared `BriefingViewModel.selectedModel`: the Map tab,
/// the advisories and the route graph keep reading the one model the pilot came
/// from, so "Compare" can never leak into them as a pseudo-model.
///
/// UX (agreed with Brice, 2026-11-29, issue #1044 option B): enter from the
/// bottom of the Model menu, leave by picking a model there. While on, the family
/// chips under the chart are a pick-one (`selectFamily`), press and hold picks the
/// method (`selectLayer`), and a row of model chips sets which models count
/// (`toggleModel`, at least two). Focus and Emulate are hidden.
///
/// Persisted (call 2: it survives reopening a briefing, like the web): the mode,
/// the layer and the model choices, under their own keys.
@Observable
@MainActor
final class CompareModeModel {
    enum Status: Equatable {
        case idle, loading, ready
        /// The pack has no agreement (404): an old pack, or no route analyses.
        case unavailable
        /// No connection and nothing cached for this model set.
        case offline
        case error
    }

    private(set) var isOn: Bool
    /// Server id of the layer being compared (`CompareLayers`).
    private(set) var layerId: String
    /// Model → included. A model absent from the map is included, so a model
    /// that appears in a later briefing joins by default (web `compareModels`).
    private(set) var modelChoices: [String: Bool]
    private(set) var agreement: CompareAgreement?
    private(set) var status: Status = .idle
    /// Bumped whenever `agreement` changes: the static scene's redraw gate keys
    /// on it instead of diffing the payload.
    private(set) var agreementVersion = 0

    /// The request the current `agreement` / `status` answer.
    private var loadedKey: String?
    /// The method last picked in each family this session, so going Icing ·
    /// SFIP → Clouds → Icing comes back to SFIP.
    private var lastLayerByFamily: [LayerFamily: String] = [:]

    nonisolated static let onDefaultsKey = "crossSectionCompareOn"
    nonisolated static let layerDefaultsKey = "crossSectionCompareLayer"
    nonisolated static let modelsDefaultsKey = "crossSectionCompareModels"
    nonisolated static let persistedDefaultsKeys = [onDefaultsKey, layerDefaultsKey, modelsDefaultsKey]

    /// Fewer than this and there is nothing to compare.
    static let minimumModels = 2

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        isOn = defaults.bool(forKey: Self.onDefaultsKey)
        let stored = defaults.string(forKey: Self.layerDefaultsKey)
        layerId = stored.flatMap { CompareLayers.layer($0)?.id } ?? CompareLayers.defaultLayerId
        if let data = defaults.data(forKey: Self.modelsDefaultsKey),
           let decoded = try? JSONDecoder().decode([String: Bool].self, from: data) {
            modelChoices = decoded
        } else {
            modelChoices = [:]
        }
    }

    var layer: CompareLayer {
        CompareLayers.layer(layerId) ?? CompareLayers.all[0]
    }

    // MARK: Mode

    /// Turn compare on. An active Focus lens picks the first family (the Icing
    /// lens opens on icing at the graded method); otherwise the last layer
    /// stays.
    func enter(lens: AdvisoryPreset?, gradedMethods: [LayerGroup: String]) {
        if let lens, let family = CompareLayers.family(forLens: lens), family != layer.family {
            selectFamily(family, gradedMethods: gradedMethods)
        }
        isOn = true
        defaults.set(true, forKey: Self.onDefaultsKey)
    }

    func exit() {
        isOn = false
        defaults.set(false, forKey: Self.onDefaultsKey)
    }

    // MARK: Layer

    /// Pick a family: its last method this session, else the graded one. A tap
    /// on the family already shown keeps its method.
    func selectFamily(_ family: LayerFamily, gradedMethods: [LayerGroup: String]) {
        guard family != layer.family else { return }
        if let last = lastLayerByFamily[family], CompareLayers.layer(last) != nil {
            selectLayer(last)
        } else if let preferred = CompareLayers.preferredLayer(in: family, gradedMethods: gradedMethods) {
            selectLayer(preferred.id)
        }
    }

    func selectLayer(_ id: String) {
        guard let picked = CompareLayers.layer(id) else { return }
        layerId = picked.id
        lastLayerByFamily[picked.family] = picked.id
        defaults.set(picked.id, forKey: Self.layerDefaultsKey)
    }

    // MARK: Models

    func isIncluded(_ model: String) -> Bool { modelChoices[model] != false }

    /// The models that count, in the briefing's order. Never fewer than two
    /// while two exist: a stored choice that no longer leaves two (a model gone
    /// from this briefing) falls back to all of them.
    func includedModels(from available: [String]) -> [String] {
        let picked = available.filter(isIncluded)
        return picked.count >= Self.minimumModels ? picked : available
    }

    /// Whether this model's chip may be switched off now.
    func canExclude(_ model: String, available: [String]) -> Bool {
        includedModels(from: available).filter { $0 != model }.count >= Self.minimumModels
    }

    func toggleModel(_ model: String, available: [String]) {
        let shown = includedModels(from: available)
        if shown.contains(model) {
            guard canExclude(model, available: available) else { return }
            // Write the whole visible set, so a fallback-to-all becomes explicit.
            for m in available { modelChoices[m] = shown.contains(m) && m != model }
        } else {
            modelChoices[model] = true
        }
        if let data = try? JSONEncoder().encode(modelChoices) {
            defaults.set(data, forKey: Self.modelsDefaultsKey)
        }
    }

    /// Tick every model again ("Use all models" when offline with a subset).
    func includeAll(available: [String]) {
        for m in available { modelChoices[m] = true }
        if let data = try? JSONEncoder().encode(modelChoices) {
            defaults.set(data, forKey: Self.modelsDefaultsKey)
        }
    }

    /// Whether some model chip is unticked, so the set is not the default one.
    func isSubset(of available: [String]) -> Bool {
        includedModels(from: available) != available
    }

    /// The `models` to send for the agreement. All models go as `[]` (the
    /// server's "every model"), whose cache entry `compare-agreement` is the one
    /// the offline bundle carries (#1046), so the default set draws in the air.
    func requestModels(from available: [String]) -> [String] {
        isSubset(of: available) ? includedModels(from: available) : []
    }

    // MARK: Loading

    /// The identity of one agreement request: pack + model set.
    static func requestKey(flightId: String, packTimestamp: String, models: [String]) -> String {
        "\(flightId)|\(packTimestamp)|\(models.joined(separator: ","))"
    }

    /// Fetch the agreement for this pack and model set, unless it is already
    /// loaded. One call returns every layer, so switching layer never comes
    /// here. A failure leaves `loadedKey` unset, so the next appearance (or Retry) retries.
    func load(key: String, fetch: () async throws -> CompareAgreement) async {
        // Only a ready answer short-circuits. An in-flight load for the same key
        // may be a cancelled task's, which resets to idle when it unwinds, so a
        // repeat request must run rather than wait on it.
        guard key != loadedKey || status != .ready else { return }
        if key != loadedKey {
            agreement = nil
            agreementVersion += 1
        }
        loadedKey = key
        status = .loading
        do {
            let result = try await fetch()
            guard loadedKey == key else { return }  // a newer request took over
            agreement = result
            agreementVersion += 1
            status = .ready
        } catch {
            guard loadedKey == key else { return }
            if Task.isCancelled || (error as? APIError)?.isCancellation == true || error is CancellationError {
                loadedKey = nil
                status = .idle
                return
            }
            loadedKey = nil
            status = Self.status(for: error)
        }
    }

    static func status(for error: Error) -> Status {
        guard let api = error as? APIError else { return .error }
        if case .notFound = api { return .unavailable }
        if api.isTransientNetwork { return .offline }
        return .error
    }

    /// `emptyMessage`, naming the subset when offline with a chip unticked:
    /// only the default set is in the offline bundle (#1046).
    func emptyMessage(available: [String]) -> String? {
        if status == .offline && isSubset(of: available) { return "Needs a connection to compare this set" }
        return emptyMessage
    }

    /// What the chart says instead of a picture, or nil while there is one.
    var emptyMessage: String? {
        switch status {
        case .ready: nil
        case .idle, .loading: "Loading model agreement…"
        case .unavailable: "Model agreement is not available for this briefing"
        case .offline: "Needs a connection to compare models"
        case .error: "Model agreement could not be loaded"
        }
    }
}
