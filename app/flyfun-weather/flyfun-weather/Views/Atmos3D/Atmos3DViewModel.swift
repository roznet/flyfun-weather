import Foundation
import Observation
import UIKit

/// Where the 3D view opens: from the forecast map (valid time + model), from a Synoptic link,
/// or from a flight's cross-section with its route (#1089).
enum Atmos3DOpen: Identifiable, Equatable {
    case atValid(model: String, validMs: Int64)
    case fromLink(Atmos3DLink)
    case route(model: String, ref: A3DRouteRef)

    var model: String {
        switch self {
        case .atValid(let m, _): m
        case .fromLink(let l): l.model
        case .route(let m, _): m
        }
    }

    /// The flight drawn in the scene, if any.
    var routeRef: A3DRouteRef? {
        switch self {
        case .atValid: nil
        case .fromLink(let l): l.route
        case .route(_, let r): r
        }
    }

    var id: String {
        switch self {
        case .atValid(let m, let v): "valid-\(m)-\(v)"
        case .fromLink(let l): "link-\(l.model)-\(l.initTime ?? "")-\(l.hour)-\(l.route?.token ?? "")"
        case .route(let m, let r): "route-\(m)-\(r.token)"
        }
    }
}

/// The 3D Synoptic view's state (#1088): manifest, the drawn run and step, the built scene, the
/// airport dots and the layer settings. Everything is fetched from the server and built off the
/// main thread; nothing meteorological is derived here (the web's `view.ts` without the 2D map).
/// Mirrors the Android `Atmos3DViewModel.kt`.
@Observable
final class Atmos3DViewModel {
    private(set) var loading = true
    /// Why nothing is drawn (no snapshot for this time, a failed load), or nil.
    private(set) var message: String?
    private(set) var run: Atmos3DRun?
    private(set) var step: Atmos3DStepEntry?
    private(set) var stepData: A3DStepData?
    private(set) var scene: A3DBuiltScene?
    private(set) var settings = A3DSettings()
    private(set) var airportCount = 0
    /// "loading", a reason there are none, or nil when drawn.
    private(set) var airportNote: String? = "loading"
    /// The forecast-map hour the dots are from when it is not the valid time (ISO).
    private(set) var airportSlot: String?
    private(set) var airportBorrowedHour: Int?
    /// Bumped when something drawn changes without a new scene (the wind level).
    private(set) var renderToken = 0
    /// The drawn model (`ecmwf` / `icon`), switchable in the view (#1096).
    private(set) var model = "ecmwf"
    /// The valid time on screen (epoch ms): kept across a model switch, also when the other
    /// model has no step there, so switching back restores the same hour.
    private(set) var validMs: Int64?

    /// The model of what is on screen: the drawn step's while the next model loads, so the label
    /// never names a model over another model's weather; the selected one when nothing is drawn.
    var drawnModel: String { stepData?.header.model ?? model }

    /// The models the view switches between, in the order the control shows them.
    static let models = ["ecmwf", "icon"]
    static func modelLabel(_ m: String) -> String { m == "icon" ? "ICON-EU" : "ECMWF" }
    /// The flight drawn in the scene (#1089), once loaded; nil without one or after the chip's x.
    private(set) var route: A3DRoute3D?
    /// Why the route is not drawn when its load failed, or nil.
    private(set) var routeError: String?
    /// Bumped once, when the first scene with the route is built: the screen flies to "Route: side".
    private(set) var routeFlyRequest = 0
    /// The canvas aspect (width / height) the route cameras frame for; set by the screen.
    @ObservationIgnored var aspect = 0.5

    let reducedMotion = UIAccessibility.isReduceMotionEnabled
    /// The wind ribbons; stepped by the renderer.
    let wind: A3DWind
    /// The seasonal visitor (#1111); stepped by the renderer on its days.
    let seasonal: A3DSeasonal
    /// The drawn step is one the seasonal visitor flies on (its switch shows only then).
    private(set) var seasonalDay = false
    /// The user's switch for it, kept in UserDefaults; on unless hidden.
    private(set) var seasonalOn = UserDefaults.standard.object(forKey: Atmos3DViewModel.seasonalKey) as? Bool ?? true
    static let seasonalKey = "a3d.seasonal"

    @ObservationIgnored private let repository: any BriefingRepository
    @ObservationIgnored private let clock: () -> Date
    /// One manifest per model with when it was fetched (the web's `MANIFESTS`).
    @ObservationIgnored private var manifests: [String: (manifest: Atmos3DManifest, at: Date)] = [:]
    @ObservationIgnored private var basemap: A3DBasemap?
    @ObservationIgnored private let steps = Atmos3DLru<A3DStepData>(capacity: 4)
    @ObservationIgnored private var dots: [A3DAirportDot] = []
    @ObservationIgnored private var loadTask: Task<Void, Never>?
    @ObservationIgnored private var buildTask: Task<Void, Never>?
    @ObservationIgnored private var opened = false
    @ObservationIgnored private var routeFlyPending = false

    /// The basemap is the same for every step and model: kept for the process.
    private static var cachedBasemap: A3DBasemap?

    init(repository: any BriefingRepository, clock: @escaping () -> Date = Date.init) {
        self.repository = repository
        self.clock = clock
        wind = A3DWind(A3DWind.particles(reducedMotion: UIAccessibility.isReduceMotionEnabled))
        seasonal = A3DSeasonal(reducedMotion: UIAccessibility.isReduceMotionEnabled)
    }

    /// Layer keys the renderer shows (web `applyLayerVisibility`): raw cells replace the puffs.
    var visibleLayers: Set<String> {
        var out: Set<String> = ["base"]
        for l in A3DLayer.allCases where settings.on(l) { out.insert(l.rawValue) }
        if settings.on(.cells) { out.remove("clouds") }
        if !(settings.on(.cells) && settings.on(.clouds)) { out.remove("cells") }
        if settings.wind > 0 { out.insert("wind") }
        out.insert("route")
        if seasonalDay && seasonalOn { out.insert(A3DSeasonal.layer) }
        return out
    }

    /// The steps the picker offers for the drawn run.
    var pickerSteps: [Atmos3DStepEntry] { run?.pickerSteps ?? [] }

    /// Open once (later calls are ignored). Returns the load, for tests to await.
    @discardableResult
    func open(_ at: Atmos3DOpen) -> Task<Void, Never>? {
        guard !opened else { return nil }
        opened = true
        model = at.model
        switch at {
        case .atValid(_, let v): validMs = v
        case .fromLink(let l):
            settings = l.settings
            // The link's time until a step is drawn, so a switch works when its model has none.
            validMs = A3DTime.ms(l.initTime).map { $0 + Int64(l.hour) * 3_600_000 }
        case .route:
            break  // the departure step sets it when drawn (showStep)
        }
        Task { [weak self] in await self?.loadBasemap() }
        let task = Task { [weak self] in
            guard let self else { return }
            async let manifest = self.loadManifest(at.model)
            async let route = self.loadRoute(at.routeRef)
            let (m, r) = await (manifest, route)
            if let r {
                self.route = r
                self.routeFlyPending = r.drawable
                // The route view's default (web `setRoute(R, {dipOff})`): a link sets its own layers.
                if case .route = at { self.settings.layers.remove(.dip) }
            }
            if let m {
                let choice: Atmos3DStepChoice = switch at {
                case .atValid(_, let validMs): Atmos3DChooser.atValid(m, validMs: validMs)
                case .fromLink(let l):
                    // An unpinned link with a route opens on the departure step, like the cross-section.
                    l.route != nil && l.initTime == nil && l.hour == 0
                        ? self.routeChoice(m, r)
                        : Atmos3DChooser.forLink(m, model: l.model, initTime: l.initTime, hour: l.hour)
                case .route: self.routeChoice(m, r)
                }
                switch choice {
                case .step(let run, let entry): await self.showStep(run, entry)
                case .none(let reason):
                    self.loading = false
                    self.message = reason
                }
            }
        }
        loadTask = task
        return task
    }

    /// Draw the other model at the valid time on screen (#1096): the newest run of `next` with a
    /// step at that time (`Atmos3DChooser.atValid`). With none, the chooser's message is shown,
    /// nothing is drawn under it and the valid time is kept, so switching back restores the scene.
    /// Layers, camera and basemap are kept; airport dots reload with the step.
    @discardableResult
    func selectModel(_ next: String) -> Task<Void, Never>? {
        guard next != model, let validMs else { return nil }
        loadTask?.cancel()
        model = next
        loading = true
        message = nil
        let task = Task { [weak self] in
            guard let self else { return }
            // On failure loadManifest has shown why. A list kept over 10 min is fetched again
            // (the old one is kept if that fails), so a long-open view does not draw a superseded run.
            guard let m = await self.loadManifest(next, force: self.manifestAge(next) > Self.manifestMaxAge) else { return }
            var choice = Atmos3DChooser.atValid(m, validMs: validMs)
            // A list fetched a while ago may predate the run that covers this time (web view.ts).
            if case .none = choice, self.manifestAge(next) > Self.manifestRetryAge,
               let fresh = await self.loadManifest(next, force: true) {
                choice = Atmos3DChooser.atValid(fresh, validMs: validMs)
            }
            guard !Task.isCancelled, self.model == next else { return }
            switch choice {
            case .step(let run, let entry): await self.showStep(run, entry)
            case .none(let reason): self.showNothing(reason)
            }
        }
        loadTask = task
        return task
    }

    /// The step nearest the flight's departure (ties earlier); out of range, the step nearest
    /// now; else the newest run's first step.
    private func routeChoice(_ m: Atmos3DManifest, _ r: A3DRoute3D?) -> Atmos3DStepChoice {
        if let dep = r.flatMap(A3DRoute.departureMs), let c = Atmos3DChooser.nearDeparture(m, departureMs: dep) { return c }
        let now = Int64(clock().timeIntervalSince1970 * 1000)
        return Atmos3DChooser.nearDeparture(m, departureMs: now) ?? Atmos3DChooser.forLink(m, model: model, initTime: nil, hour: 0)
    }

    /// Drop the route (the chip's x): the scene redraws without it.
    func clearRoute() {
        route = nil
        routeError = nil
        routeFlyPending = false
        rebuild()
    }

    /// The route chip's text after "ORIG → DEST".
    var routeChipText: String? {
        if let route { return A3DRoute.chipText(route, sceneValid: stepData?.header.valid) }
        return routeError
    }

    func close() {
        loadTask?.cancel()
        buildTask?.cancel()
    }

    func selectStep(_ entry: Atmos3DStepEntry) {
        guard let run else { return }
        loadTask?.cancel()
        loadTask = Task { [weak self] in await self?.showStep(run, entry) }
    }

    func stepBy(_ delta: Int) {
        let list = pickerSteps
        guard let i = list.firstIndex(where: { $0.hour == step?.hour }), list.indices.contains(i + delta) else { return }
        selectStep(list[i + delta])
    }

    func setSettings(_ next: A3DSettings) {
        let prev = settings
        settings = next
        // Visibility switches and the wind level do not change the built geometry.
        let geometryKeys: [A3DLayer] = [.terrain, .dip, .icing, .cells]
        let rebuildNeeded = prev.vex != next.vex || prev.cloudMin != next.cloudMin || geometryKeys.contains { prev.on($0) != next.on($0) }
        if rebuildNeeded {
            rebuild()
        } else if prev.wind != next.wind {
            setWind()
        }
    }

    // MARK: Loading

    /// A cached manifest older than this is fetched again once when it has no step at the time.
    static let manifestRetryAge: TimeInterval = 30
    /// A cached manifest older than this is fetched again on a switch.
    static let manifestMaxAge: TimeInterval = 600

    private func manifestAge(_ m: String) -> TimeInterval {
        guard let have = manifests[m] else { return .infinity }
        return clock().timeIntervalSince(have.at)
    }

    private func loadManifest(_ m: String, force: Bool = false) async -> Atmos3DManifest? {
        if !force, let have = manifests[m] { return have.manifest }
        do {
            let fetched = try await repository.atmos3dManifest(model: m)
            manifests[m] = (fetched, clock())
            return fetched
        } catch {
            if Task.isCancelled || model != m { return nil }
            if force, let have = manifests[m] { return have.manifest }
            showNothing("The 3D snapshot list did not load (\(error.localizedDescription)).")
            return nil
        }
    }

    /// Clear the drawn step and show why: never another model's or hour's weather under the message.
    private func showNothing(_ reason: String) {
        buildTask?.cancel()
        loading = false
        run = nil
        step = nil
        stepData = nil
        scene = nil
        seasonalDay = false
        dots = []
        airportCount = 0
        airportNote = nil
        airportSlot = nil
        airportBorrowedHour = nil
        message = reason
    }

    private func loadRoute(_ ref: A3DRouteRef?) async -> A3DRoute3D? {
        guard let ref else { return nil }
        do {
            return try await repository.route3d(flightId: ref.flightId, timestamp: ref.packTimestamp)
        } catch {
            if !Task.isCancelled { routeError = "The flight's route did not load (\(error.localizedDescription))." }
            return nil
        }
    }

    private func loadBasemap() async {
        if basemap != nil { return }
        var b = Self.cachedBasemap
        if b == nil, let data = try? await repository.atmos3dBasemap() {
            b = await Task.detached { A3DBasemap.parse(data) }.value
        }
        // Without it the scene draws without coasts and land: not worth a message.
        guard let b else { return }
        Self.cachedBasemap = b
        basemap = b
        if stepData != nil { rebuild() }
    }

    private func showStep(_ run: Atmos3DRun, _ entry: Atmos3DStepEntry) async {
        loading = true
        message = nil
        self.run = run
        step = entry
        validMs = A3DTime.ms(entry.valid) ?? validMs
        let key = Atmos3DLru<A3DStepData>.key(run, hour: entry.hour)
        var data = steps.get(key)
        if data == nil {
            do {
                let raw = try await repository.atmos3dStep(model: run.model, initTime: run.initTime, hour: entry.hour)
                let decoded = try await Task.detached { try A3DStepData(A3DDecoder.decode(raw)) }.value
                steps.put(key, decoded)
                data = decoded
            } catch {
                if Task.isCancelled { return }
                // Never show another hour's weather under the message.
                loading = false
                stepData = nil
                scene = nil
                seasonalDay = false
                message = "This 3D step did not load (\(error.localizedDescription))."
                return
            }
        }
        guard let data, !Task.isCancelled else { return }
        stepData = data
        airportNote = "loading"
        airportCount = 0
        airportSlot = nil
        airportBorrowedHour = nil
        dots = []
        rebuild()
        await loadAirports(data)
    }

    private func loadAirports(_ data: A3DStepData) async {
        guard let validMs = A3DTime.ms(data.header.valid) else { return }
        let days = try? await repository.forecastDays().days.map {
            A3DLegend.DayEntry(day: $0.day, available: $0.available, hours: $0.hours, models: $0.models)
        }
        // The user may have stepped while this was in flight: never write another step's status.
        guard isCurrent(data) else { return }
        let nowMs = Int64(clock().timeIntervalSince1970 * 1000)
        switch A3DLegend.nearestMapSlot(validMs: validMs, nowMs: nowMs, days: days) {
        case .none(let reason):
            airportNote = reason
            airportCount = 0
        case .slot(let day, let hour, let slotMs):
            let resp: ForecastMapResponse
            do {
                resp = try await repository.forecastMap(day: day, hour: hour)
            } catch {
                guard isCurrent(data) else { return }
                airportNote = "the forecast map did not load"
                return
            }
            guard isCurrent(data) else { return }
            guard A3DLegend.responseMatches(forecastTime: resp.forecastTime, slotMs: slotMs) else {
                airportNote = "the forecast map answered another hour"
                return
            }
            dots = A3DLegend.airportDots(resp.airports.compactMap { a in
                guard let m = a.models[A3DLegend.airportModel] else { return nil }
                return A3DLegend.MapAirport(
                    icao: a.icao, lat: a.lat, lon: a.lon, flightCategory: m.flightCategory, ceilingFt: m.ceilingFt,
                    visibilityM: m.visibilityM, cloudCoverPct: m.cloudCoverPct, temperatureC: m.temperatureC, windSpeedKt: m.windSpeedKt
                )
            })
            let borrowed = slotMs != validMs
            airportNote = nil
            airportCount = dots.count
            airportSlot = borrowed ? A3DTime.iso(slotMs) : nil
            airportBorrowedHour = borrowed ? hour : nil
            rebuild()
        }
    }

    /// True while `data` is still the drawn step and the load was not cancelled.
    private func isCurrent(_ data: A3DStepData) -> Bool { !Task.isCancelled && stepData === data }

    private func rebuild() {
        guard let data = stepData else { return }
        let s = settings, b = basemap, d = dots, r = route, a = aspect
        buildTask?.cancel()
        buildTask = Task { [weak self] in
            let built = await Task.detached {
                A3DSceneBuilder(data, settings: s, basemap: b, dots: d, route: r, aspect: a).build()
            }.value
            guard let self, !Task.isCancelled, self.stepData === data else { return }
            self.scene = built
            self.loading = false
            if self.routeFlyPending && built.routeFrame != nil {
                self.routeFlyPending = false
                self.routeFlyRequest += 1
            }
            self.setWind()
        }
    }

    /// Show or hide the seasonal visitor (its switch in the layers sheet).
    func setSeasonalOn(_ on: Bool) {
        seasonalOn = on
        UserDefaults.standard.set(on, forKey: Self.seasonalKey)
        renderToken += 1
    }

    private func setWind() {
        if let data = stepData, let scene, settings.wind > 0 {
            wind.set(data, level: settings.wind, heightAt: scene.heightAt)
        }
        seasonal.set(stepData, heightAt: scene?.heightAt ?? { _, _, _ in 0 })
        seasonalDay = seasonal.active
        renderToken += 1
    }
}
