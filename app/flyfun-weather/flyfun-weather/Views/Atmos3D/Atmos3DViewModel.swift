import Foundation
import Observation
import UIKit

/// Where the 3D view opens: from the forecast map (valid time + model) or from a Synoptic link.
enum Atmos3DOpen: Identifiable, Equatable {
    case atValid(model: String, validMs: Int64)
    case fromLink(Atmos3DLink)

    var model: String {
        switch self {
        case .atValid(let m, _): m
        case .fromLink(let l): l.model
        }
    }

    var id: String {
        switch self {
        case .atValid(let m, let v): "valid-\(m)-\(v)"
        case .fromLink(let l): "link-\(l.model)-\(l.initTime ?? "")-\(l.hour)"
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

    let reducedMotion = UIAccessibility.isReduceMotionEnabled
    /// The wind ribbons; stepped by the renderer.
    let wind: A3DWind

    @ObservationIgnored private let repository: any BriefingRepository
    @ObservationIgnored private let clock: () -> Date
    @ObservationIgnored private var model = "ecmwf"
    @ObservationIgnored private var basemap: A3DBasemap?
    @ObservationIgnored private let steps = Atmos3DLru<A3DStepData>(capacity: 4)
    @ObservationIgnored private var dots: [A3DAirportDot] = []
    @ObservationIgnored private var loadTask: Task<Void, Never>?
    @ObservationIgnored private var buildTask: Task<Void, Never>?
    @ObservationIgnored private var opened = false

    /// The basemap is the same for every step and model: kept for the process.
    private static var cachedBasemap: A3DBasemap?

    init(repository: any BriefingRepository, clock: @escaping () -> Date = Date.init) {
        self.repository = repository
        self.clock = clock
        wind = A3DWind(A3DWind.particles(reducedMotion: UIAccessibility.isReduceMotionEnabled))
    }

    /// Layer keys the renderer shows (web `applyLayerVisibility`): raw cells replace the puffs.
    var visibleLayers: Set<String> {
        var out: Set<String> = ["base"]
        for l in A3DLayer.allCases where settings.on(l) { out.insert(l.rawValue) }
        if settings.on(.cells) { out.remove("clouds") }
        if !(settings.on(.cells) && settings.on(.clouds)) { out.remove("cells") }
        if settings.wind > 0 { out.insert("wind") }
        return out
    }

    /// The steps the picker offers for the drawn run.
    var pickerSteps: [Atmos3DStepEntry] { run?.pickerSteps ?? [] }

    /// Open once (later calls are ignored).
    func open(_ at: Atmos3DOpen) {
        guard !opened else { return }
        opened = true
        model = at.model
        if case .fromLink(let l) = at { settings = l.settings }
        Task { [weak self] in await self?.loadBasemap() }
        loadTask = Task { [weak self] in
            guard let self else { return }
            if let m = await self.loadManifest() {
                let choice: Atmos3DStepChoice = switch at {
                case .atValid(_, let validMs): Atmos3DChooser.atValid(m, validMs: validMs)
                case .fromLink(let l): Atmos3DChooser.forLink(m, model: l.model, initTime: l.initTime, hour: l.hour)
                }
                switch choice {
                case .step(let run, let entry): await self.showStep(run, entry)
                case .none(let reason):
                    self.loading = false
                    self.message = reason
                }
            }
        }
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

    private func loadManifest() async -> Atmos3DManifest? {
        do {
            return try await repository.atmos3dManifest(model: model)
        } catch {
            if Task.isCancelled { return nil }
            loading = false
            message = "The 3D snapshot list did not load (\(error.localizedDescription))."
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
        let s = settings, b = basemap, d = dots
        buildTask?.cancel()
        buildTask = Task { [weak self] in
            let built = await Task.detached { A3DSceneBuilder(data, settings: s, basemap: b, dots: d).build() }.value
            guard let self, !Task.isCancelled, self.stepData === data else { return }
            self.scene = built
            self.loading = false
            self.setWind()
        }
    }

    private func setWind() {
        if let data = stepData, let scene, settings.wind > 0 {
            wind.set(data, level: settings.wind, heightAt: scene.heightAt)
        }
        renderToken += 1
    }
}
