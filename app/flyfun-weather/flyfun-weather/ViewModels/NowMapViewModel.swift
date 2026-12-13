import Foundation
import MapKit
import OSLog

/// State for the map's Now mode (#1074), the port of the web "Now" tab
/// (`now-tab.ts`, #656): the latest METAR per airport, radar over satellite IR,
/// lightning and the experimental radar-cell overlay, each toggleable, refreshed
/// every 5 min while the mode is on screen.
///
/// The layers reuse the briefing route map's models and rules
/// (`RouteObservedImageryModel`, `RouteCellsModel`, `RouteLightningModel`),
/// driven by the viewport instead of a route box: lightning is refetched for
/// the visible region after a pan, cells and tiles are Europe-wide and are not.
/// Online-only, nothing is cached to disk.
@Observable
@MainActor
final class NowMapViewModel {
    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "NowMap")

    /// The reflectivity source the Now mode draws (web `RADAR_SOURCE`).
    static let radarSource = "opera_dbzh"

    // MARK: - Published state

    private(set) var layers: NowLayerSet
    private(set) var payload: HistoricalMapResponse?
    /// The METARs as the shared marker layer reads them (`.model("metar")`).
    private(set) var mapPayload: ForecastMapResponse?
    private(set) var payloadRevision = 0
    /// Why the METARs did not load, nil when they did (or have not been asked).
    private(set) var airportsError: String?
    private(set) var selectedIcao: String?
    /// The tapped airport's card (`/maps/now/airports/{icao}`, the briefing
    /// card with no flight), per ICAO with the METAR time it was built on: a
    /// newer METAR on refresh refetches it. A nil card = none on the server
    /// (or it failed): the raw METAR panel stays.
    /// `hour`: the UTC hour it was built in. The TAF strip starts at the
    /// server's "now", so a new hour refetches it too.
    private(set) var cards: [String: (metarTime: String, hour: Int, card: AirportObservation?)] = [:]
    /// The METAR time a card fetch last failed for, per ICAO: shown as no
    /// card (the raw panel) but not cached, so a re-tap or refresh retries.
    private(set) var failedCards: [String: String] = [:]
    private(set) var isRefreshing = false
    /// The clock the age chips read; moves on every refresh and tick.
    private(set) var now: Date

    private(set) var initialRegion = ForecastMapViewModel.europeRegion
    var focusRequest: ForecastMapViewModel.FocusRequest?

    let imagery: RouteObservedImageryModel
    let cells: RouteCellsModel
    let lightning: RouteLightningModel

    // MARK: - Private

    private let repository: any BriefingRepository
    private let clock: () -> Date
    private let defaults: UserDefaults
    /// The visible region; lightning is fetched for it.
    private var region: MKCoordinateRegion
    private var lastRefresh: Date?
    private var pendingOpenIcao: String?
    private var refreshTask: Task<Void, Never>?
    private var panTask: Task<Void, Never>?
    private var cardTask: Task<Void, Never>?

    /// `deepLink` is the parsed `/maps.html?tab=now&now.*` state. A linked layer
    /// set wins over the pilot's saved one but is not saved until they toggle
    /// something (web parity).
    init(repository: any BriefingRepository,
         deepLink: NowMapDeepLink? = nil,
         defaults: UserDefaults = .standard,
         clock: @escaping () -> Date = { AppClock.now() }) {
        self.repository = repository
        self.defaults = defaults
        self.clock = clock
        layers = deepLink?.layers ?? NowMapRules.loadSaved(defaults)
        now = clock()
        imagery = RouteObservedImageryModel(repository: repository)
        cells = RouteCellsModel(repository: repository)
        lightning = RouteLightningModel(repository: repository)
        let start = deepLink?.view.map { ForecastMapViewModel.region(for: $0) }
            ?? ForecastMapViewModel.europeRegion
        initialRegion = start
        region = start
        pendingOpenIcao = deepLink?.airport
    }

    // MARK: - Lifecycle

    /// Refresh on appearing (unless it just did), then every 5 min, until the
    /// calling task is cancelled: the mode left the screen or the app went to
    /// the background. A 30-s tick keeps the age chips moving in between.
    func run() async {
        // A failed METAR load is retried on appearing, whatever its age.
        if airportsError != nil
            || lastRefresh.map({ clock().timeIntervalSince($0) >= NowMapRules.showRefreshSeconds }) ?? true {
            await refresh()
        }
        Task { await imagery.loadLegendsIfNeeded() }
        while !Task.isCancelled {
            try? await Task.sleep(for: .seconds(30))
            guard !Task.isCancelled else { return }
            now = clock()
            // After a failed METAR load, retry every minute rather than in 5.
            let interval = airportsError == nil
                ? TimeInterval(NowMapRules.refreshInterval.components.seconds)
                : NowMapRules.showRefreshSeconds
            if lastRefresh.map({ now.timeIntervalSince($0) >= interval }) ?? true {
                await refresh()
            }
        }
    }

    /// Everything, in the order a pilot looks: airports and tiles, then the
    /// cells (paired with the radar frame just drawn) and lightning. One at a
    /// time: the button, the tick and an appearance can all ask.
    ///
    /// The work runs in its own task on purpose: it is shared by every caller,
    /// so one caller being cancelled (the mode leaving the screen) does not
    /// cancel it; it finishes and leaves consistent state for the next appearance.
    func refresh() async {
        if let refreshTask { return await refreshTask.value }
        let task = Task { [weak self] in
            guard let self else { return }
            isRefreshing = true
            lastRefresh = clock()
            now = clock()
            await refreshAirports()
            await refreshTiles()
            await refreshCells()
            await refreshFlashes()
            now = clock()
            isRefreshing = false
        }
        refreshTask = task
        await task.value
        refreshTask = nil
    }

    // MARK: - Layers

    func setLayer(_ layer: NowLayer, _ on: Bool) {
        guard layers[layer] != on else { return }
        layers[layer] = on
        NowMapRules.save(layers, defaults)
        Task { await apply(layer) }
    }

    private func apply(_ layer: NowLayer) async {
        switch layer {
        case .airports:
            rebuildMapPayload()
        case .radar, .satellite:
            await refreshTiles()
            // Cells pair with the radar frame; a toggle changes (or clears) it.
            await refreshCells()
        case .lightning:
            await refreshFlashes()
        case .cells, .rain:
            await refreshCells()
        }
    }

    // MARK: - Airports

    private func refreshAirports() async {
        do {
            let resp = try await repository.nowMap()
            payload = resp
            airportsError = nil
        } catch {
            if Task.isCancelled || (error as? APIError)?.isCancellation == true { return }
            Self.logger.warning("now map failed: \(error.localizedDescription)")
            // Keep the last good METARs on screen; the chip says the refresh failed.
            airportsError = error.localizedDescription
        }
        rebuildMapPayload()
        loadSelectedCard()
        if let apt = pendingOpenIcao, payload?.airports.contains(where: { $0.icao == apt }) == true {
            select(icao: apt, biasForSheet: false)
        }
        if payload != nil { pendingOpenIcao = nil }
    }

    private func rebuildMapPayload() {
        mapPayload = payload.map { payload in
            ForecastMapResponse(
                forecastTime: payload.at,
                modelInitTimes: [:],
                airports: layers[.airports] ? payload.airports.compactMap { $0.forecastAirport(for: .metar) } : []
            )
        }
        payloadRevision &+= 1
        if let icao = selectedIcao, mapPayload?.airports.contains(where: { $0.icao == icao }) != true {
            selectedIcao = nil
        }
    }

    var selectedAirport: HistoricalAirport? {
        guard let icao = selectedIcao else { return nil }
        return payload?.airports.first { $0.icao == icao }
    }

    func select(icao: String, biasForSheet: Bool) {
        selectedIcao = icao
        if let apt = payload?.airports.first(where: { $0.icao == icao }) {
            focusRequest = ForecastMapViewModel.FocusRequest(
                center: CLLocationCoordinate2D(latitude: apt.lat, longitude: apt.lon),
                span: nil, biasForSheet: biasForSheet)
        }
        loadSelectedCard()
    }

    func deselect() {
        selectedIcao = nil
        cardTask?.cancel()
    }

    /// Whole UTC hours since the epoch, on the view model's clock.
    private var utcHour: Int { Int(clock().timeIntervalSince1970 / 3600) }

    /// The selected airport's card: `.loading` until it arrives, `.none` when
    /// the server has none (the raw METAR panel then stays).
    enum CardState: Equatable {
        case loading
        case none
        case card(AirportObservation)
    }

    var selectedCard: CardState {
        guard let apt = selectedAirport, let time = apt.metar?.observationTime else { return .loading }
        guard let entry = cards[apt.icao], entry.metarTime == time, entry.hour == utcHour else {
            return failedCards[apt.icao] == time ? .none : .loading
        }
        return entry.card.map { .card($0) } ?? .none
    }

    /// Fetch the selected airport's card unless the one held was built on
    /// the METAR now on the map.
    private func loadSelectedCard() {
        guard let apt = selectedAirport, let time = apt.metar?.observationTime else { return }
        if let held = cards[apt.icao], held.metarTime == time, held.hour == utcHour { return }
        let icao = apt.icao
        cardTask?.cancel()
        cardTask = Task { [weak self, repository] in
            let card: AirportObservation?
            do {
                card = try await repository.nowAirportCard(icao: icao)
            } catch {
                if Task.isCancelled || (error as? APIError)?.isCancellation == true { return }
                // Transient: not cached as "no card" (only a 404 is), so it retries.
                Self.logger.warning("now airport card failed for \(icao): \(error.localizedDescription)")
                self?.failedCards[icao] = time
                return
            }
            guard !Task.isCancelled else { return }
            self?.failedCards[icao] = nil
            guard let self else { return }
            self.cards[icao] = (time, self.utcHour, card)
        }
    }

    // MARK: - Tiles and cells

    private var imagerySources: [String] {
        (layers[.radar] ? [Self.radarSource] : []) + (layers[.satellite] ? [ObservedMapImagery.satelliteSource] : [])
    }

    private func refreshTiles() async {
        let sources = imagerySources
        guard !sources.isEmpty else { return }
        await imagery.refresh(sources, at: clock())
    }

    /// Tiles to draw, their badge lines and chips (radar first, then satellite).
    var composition: (layers: [ObservedMapImagery.TileLayerSpec], badges: [String],
                      chips: [ObservedMapImagery.SummaryChip]) {
        ObservedMapImagery.compose(
            selection: layers[.radar] ? Self.radarSource : "",
            showSatellite: layers[.satellite],
            radarOpacity: ObservedMapImagery.defaultOpacity,
            frames: imagery.frames, failed: imagery.failed, now: now)
    }

    /// The reflectivity frame on screen, which the cell overlay pairs with; nil
    /// when radar is off or stale → the newest overlay.
    private var radarStamp: String? {
        guard layers[.radar] else { return nil }
        return ObservedMapImagery.currentFrame(imagery.frames[Self.radarSource])?.stamp
    }

    private func refreshCells() async {
        guard layers[.cells] else { return }
        // The whole of Europe (no box), as the web: the server hands over the stored file.
        await cells.refresh(radarStamp: radarStamp, box: nil, at: clock())
    }

    // MARK: - Lightning

    /// The map moved: refetch lightning for the new viewport once it settles.
    /// Cells and tiles are Europe-wide and do not refetch on a pan.
    func regionChanged(_ newRegion: MKCoordinateRegion) {
        region = newRegion
        guard layers[.lightning] else { return }
        panTask?.cancel()
        panTask = Task { [weak self] in
            try? await Task.sleep(for: NowMapRules.panDebounce)
            guard !Task.isCancelled else { return }
            await self?.refreshFlashes()
        }
    }

    private func refreshFlashes() async {
        guard layers[.lightning] else {
            lightning.reset()
            return
        }
        await lightning.refresh(box: NowMapRules.flashBox(region), at: clock())
    }

    // MARK: - Label

    /// The METAR line for the details sheet (web `badges.airports`).
    var airportsBadge: String? {
        guard layers[.airports] else { return nil }
        if let airportsError { return "METAR: failed to load (\(airportsError))" }
        guard let payload else { return nil }
        let maxAge = payload.sources["metar"]?.maxAgeMin ?? 90
        return "METAR: latest report per airport (≤\(maxAge) min old) · \(mapPayload?.airports.count ?? 0) airports"
            + " · read \(CellsOverlay.hhmmZ(payload.at))"
    }

    /// One chip per drawn layer with its own age, in the web's order: radar,
    /// cells, satellite, lightning, then airports only when they failed (each
    /// marker carries its own report time).
    var chips: [ObservedMapImagery.SummaryChip] {
        let tiles = composition.chips
        var out = tiles.filter { $0.name == "Radar" }
        if layers[.cells], let chip = cells.chip { out.append(chip) }
        out += tiles.filter { $0.name != "Radar" }
        if layers[.lightning], let chip = lightning.chip { out.append(chip) }
        if layers[.airports], airportsError != nil {
            out.append(.init(name: "METAR", status: "failed", isWarning: true))
        }
        return out
    }

    /// The full line per layer, for the details sheet and VoiceOver.
    var badges: [String] {
        var out = composition.badges
        if layers[.cells], let line = cells.badge { out.append(line) }
        if layers[.lightning], let line = lightning.badge { out.append(line) }
        if let line = airportsBadge { out.append(line) }
        return out
    }

    // MARK: - Share

    /// The web URL of what is on screen: viewport, layers and the open airport.
    var shareURL: URL? {
        NowMapRules.shareURL(view: NowMapRules.viewport(for: region), layers: layers, airport: selectedIcao)
    }
}
