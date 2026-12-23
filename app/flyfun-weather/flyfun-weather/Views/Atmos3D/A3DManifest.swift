import Foundation

// Manifest, step choice, step cache and Synoptic links of the 3D view (#1088, port of the web's
// `loader.ts`). The phones open the scene from the forecast map, so the main choice is by valid
// time: the newest 3D run with a step at that valid time, never a neighbouring hour.

nonisolated struct Atmos3DStepEntry: Codable, Hashable, Sendable {
    let hour: Int
    let valid: String
    let file: String
    let bytes: Int?

    init(hour: Int, valid: String, file: String = "", bytes: Int? = nil) {
        self.hour = hour
        self.valid = valid
        self.file = file
        self.bytes = bytes
    }
}

nonisolated struct Atmos3DRun: Codable, Hashable, Sendable {
    let format: Int?
    let model: String
    let initTime: String
    let builtAt: String?
    let levels: [Int]?
    let steps: [Atmos3DStepEntry]

    enum CodingKeys: String, CodingKey {
        case format, model, levels, steps
        case initTime = "init"
        case builtAt = "built_at"
    }

    init(model: String, initTime: String, steps: [Atmos3DStepEntry]) {
        self.format = 1
        self.model = model
        self.initTime = initTime
        self.builtAt = nil
        self.levels = nil
        self.steps = steps
    }

    /// The steps the 3D step picker offers: every step after +0 h (+0 h has no rain rate).
    var pickerSteps: [Atmos3DStepEntry] { steps.filter { $0.hour > 0 }.sorted { $0.hour < $1.hour } }
}

nonisolated struct Atmos3DManifest: Codable, Sendable {
    let model: String
    let runs: [Atmos3DRun]

    var runsNewestFirst: [Atmos3DRun] {
        runs.sorted { (A3DTime.ms($0.initTime) ?? .min) > (A3DTime.ms($1.initTime) ?? .min) }
    }
}

nonisolated enum A3DTime {
    /// ISO 8601 (with or without fractional seconds, `Z` or an offset) -> epoch ms.
    static func ms(_ iso: String?) -> Int64? {
        guard let iso, !iso.isEmpty else { return nil }
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        if let d = f.date(from: iso) { return Int64((d.timeIntervalSince1970 * 1000).rounded()) }
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f.date(from: iso) { return Int64((d.timeIntervalSince1970 * 1000).rounded()) }
        return nil
    }

    static func iso(_ ms: Int64) -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f.string(from: Date(timeIntervalSince1970: Double(ms) / 1000))
    }
}

/// The 3D model drawn for a forecast-map model token: ICON for `icon`, else ECMWF (web `atmos3dModel`).
nonisolated func atmos3dModel(_ pickerModel: String?) -> String { pickerModel == "icon" ? "icon" : "ecmwf" }

nonisolated enum Atmos3DStepChoice: Sendable {
    case step(Atmos3DRun, Atmos3DStepEntry)
    case none(String)
}

nonisolated enum Atmos3DChooser {
    static let noRuns = "No 3D snapshot on the server yet."
    static let noCover = "No 3D snapshot covers this valid time (ECMWF and ICON-EU, kept runs, every 3 h to +117 h)."

    /// The newest run with a step after +0 h at `validMs` (+0 h has no rain rate and is not in the
    /// picker), so a valid time on the newest run's init is drawn from an older run at that exact
    /// hour. Only when no run has one does +0 h move to that run's first later step.
    static func atValid(_ manifest: Atmos3DManifest?, validMs: Int64) -> Atmos3DStepChoice {
        let runs = manifest?.runsNewestFirst ?? []
        guard !runs.isEmpty else { return .none(noRuns) }
        for run in runs {
            if let step = run.steps.first(where: { $0.hour > 0 && A3DTime.ms($0.valid) == validMs }) {
                return .step(run, step)
            }
        }
        for run in runs where run.steps.contains(where: { $0.hour == 0 && A3DTime.ms($0.valid) == validMs }) {
            if let next = run.pickerSteps.first { return .step(run, next) }
        }
        return .none(noCover)
    }

    /// The web's choice for a Synoptic link (`syn.model`, `syn.init`, `syn.hour`).
    static func forLink(_ manifest: Atmos3DManifest?, model: String, initTime: String?, hour: Int) -> Atmos3DStepChoice {
        let runs = manifest?.runsNewestFirst ?? []
        guard !runs.isEmpty else { return .none(noRuns) }
        guard let initMs = A3DTime.ms(initTime) else {
            let run = runs[0]
            if let step = run.steps.first(where: { $0.hour == hour && $0.hour > 0 }) ?? run.pickerSteps.first {
                return .step(run, step)
            }
            return .none("The 3D run has no step at +\(hour) h.")
        }
        if model == manifest?.model,
           let same = runs.first(where: { A3DTime.ms($0.initTime) == initMs }),
           let step = same.steps.first(where: { $0.hour == hour && $0.hour > 0 }) {
            return .step(same, step)
        }
        return atValid(manifest, validMs: initMs + Int64(hour) * 3_600_000)
    }

    /// A step this close to a flight's departure covers it (server `COVER_WINDOW_S`).
    static let coverWindowMs: Int64 = 5_400_000

    /// The run and step a flight's route view opens on (#1142): the newest run with a step after
    /// +0 h within `coverWindowMs` of departure, on its step nearest departure (a tie goes to the
    /// earlier step). For a past flight that is the last kept run before it left; nil when no
    /// kept run covers it. One rule with the server (`atmos3d.departure_step`) and the web
    /// (`departureStep`); the shared route fixture's `departure` cases hold them to it.
    static func nearDeparture(_ manifest: Atmos3DManifest?, departureMs: Int64) -> Atmos3DStepChoice? {
        for run in manifest?.runsNewestFirst ?? [] {
            var best: (gap: Int64, valid: Int64, step: Atmos3DStepEntry)?
            for step in run.steps where step.hour > 0 {
                guard let v = A3DTime.ms(step.valid) else { continue }
                let gap = abs(v - departureMs)
                guard gap <= coverWindowMs else { continue }
                if best == nil || gap < best!.gap || (gap == best!.gap && v < best!.valid) { best = (gap, v, step) }
            }
            if let best { return .step(run, best.step) }
        }
        return nil
    }
}

/// Small LRU of decoded steps (each ~1.3 MB of floats): the web keeps 4.
nonisolated final class Atmos3DLru<Value>: @unchecked Sendable {
    private var keys: [String] = []
    private var values: [String: Value] = [:]
    private let capacity: Int
    private let lock = NSLock()

    init(capacity: Int = 4) { self.capacity = capacity }

    static func key(_ run: Atmos3DRun, hour: Int) -> String { "\(run.model)|\(run.initTime)|\(hour)" }

    func get(_ key: String) -> Value? {
        lock.lock(); defer { lock.unlock() }
        guard let v = values[key] else { return nil }
        keys.removeAll { $0 == key }
        keys.append(key)
        return v
    }

    func put(_ key: String, _ value: Value) {
        lock.lock(); defer { lock.unlock() }
        values[key] = value
        keys.removeAll { $0 == key }
        keys.append(key)
        while keys.count > capacity { values[keys.removeFirst()] = nil }
    }

    func contains(_ key: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return values[key] != nil
    }

    var count: Int {
        lock.lock(); defer { lock.unlock() }
        return values.count
    }
}

/// A web Synoptic link in 3D mode (`maps.html?tab=synoptic&syn.mode=3d`), opened in the 3D view.
nonisolated struct Atmos3DLink: Hashable, Sendable {
    let model: String
    let initTime: String?
    let hour: Int
    let settings: A3DSettings
    /// A flight's route drawn in the scene (#1089, `syn.route`), or nil.
    let route: A3DRouteRef?

    /// Compact form for the pending-navigation store: `model|init|hour|l3d|wind|cloud|vex[|route]`.
    var token: String {
        var p = [model, initTime ?? "", String(hour), settings.layerOverrides, String(settings.wind), String(settings.cloudMin),
                 String(settings.vex)]
        if let route { p.append(route.token) }
        return p.joined(separator: "|")
    }

    init(model: String, initTime: String?, hour: Int, settings: A3DSettings, route: A3DRouteRef? = nil) {
        self.model = model
        self.initTime = initTime
        self.hour = hour
        self.settings = settings
        self.route = route
    }

    init?(token: String) {
        let p = token.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        guard p.count == 7 || p.count == 8, !p[0].isEmpty, let hour = Int(p[2]) else { return nil }
        self.init(
            model: atmos3dModel(p[0]), initTime: p[1].isEmpty ? nil : p[1], hour: hour,
            settings: A3DSettings.fromLink(l3d: p[3], wind: Int(p[4]), cloud: Int(p[5]), vex: Int(p[6])),
            route: p.count == 8 ? A3DRouteRef(token: p[7]) : nil
        )
    }

    /// From the link's query; nil unless it asks for the 3D mode. With a route (`syn.route`) the
    /// pressure dip is off unless `syn.l3d` names it (web `synRouteDipOff`).
    static func from(_ value: (String) -> String?) -> Atmos3DLink? {
        guard value("syn.mode") == "3d" else { return nil }
        let l3d = value("syn.l3d")
        var settings = A3DSettings.fromLink(
            l3d: l3d, wind: value("syn.wind3d").flatMap(Int.init),
            cloud: value("syn.cloud3d").flatMap(Int.init), vex: value("syn.vex").flatMap(Int.init)
        )
        let route = A3DRouteRef(token: value("syn.route"))
        let namesDip = (l3d ?? "").split(separator: ",").contains { $0.trimmingCharacters(in: CharacterSet(charactersIn: "+-")) == "dip" }
        if route != nil && !namesDip { settings.layers.remove(.dip) }
        return Atmos3DLink(
            model: atmos3dModel(value("syn.model")),
            initTime: value("syn.init").flatMap { A3DTime.ms($0) != nil ? $0 : nil },
            hour: value("syn.hour").flatMap(Int.init) ?? 0,
            settings: settings, route: route
        )
    }
}
