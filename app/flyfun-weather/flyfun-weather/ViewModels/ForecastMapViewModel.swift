import Foundation
import MapKit
import OSLog

/// State for the pan-European forecast map (#420): the day/hour/metric/model
/// selection, the per-(day, hour) payload with an in-memory LRU + adjacent-hour
/// prefetch, and the tapped-airport selection. One instance is shared by the
/// iPhone `fullScreenCover` and iPad detail-pane containers, so the map view
/// itself stays container-agnostic.
///
/// Metric and model switches are a **pure recolour** — they mutate published
/// state and the map re-reads the already-fetched payload. Only a day/hour
/// change hits the network.
@Observable
@MainActor
final class ForecastMapViewModel {
    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "ForecastMap")

    /// Identity of one payload slot.
    struct SlotKey: Hashable { let day: Int; let hour: Int }

    /// A camera move the map view should apply once, then clear.
    struct FocusRequest: Equatable {
        let center: CLLocationCoordinate2D
        /// Zoom span (nil = keep current zoom).
        let span: MKCoordinateSpan?
        /// Bias the centre latitude down so the airport sits above a bottom sheet.
        let biasForSheet: Bool

        static func == (l: FocusRequest, r: FocusRequest) -> Bool {
            l.center.latitude == r.center.latitude && l.center.longitude == r.center.longitude
                && l.span?.latitudeDelta == r.span?.latitudeDelta && l.biasForSheet == r.biasForSheet
        }
    }

    // MARK: - Published state

    /// The ragged day/hour/model grid, drawn from `/maps/forecast/days`.
    private(set) var days: [ForecastDay] = []
    private(set) var maxDay = 6

    private(set) var selectedDay = 0
    private(set) var selectedHour = 12
    var metric = "flight_category"
    var mode: ForecastModelMode = .worst
    private(set) var selectedIcao: String?

    /// The airport card's view (#1158): one hour (the model matrix) or every day.
    enum AirportCardView: String, Sendable { case hour, days }
    /// Kept across airports and slot changes, like the web panel's view (`fc.apView`).
    var airportCardView: AirportCardView = .hour
    /// The Days view's own Worst / Majority / model switch (a mode token). nil =
    /// the default: the map's model when it shows one, else Majority. It never
    /// changes the map.
    var daysModeOverride: String?
    /// Opened days (ISO dates). Every day starts folded.
    var openDays: Set<String> = []
    /// The Days payload of the selected airport (nil while loading or failed).
    private(set) var airportDays: AirportDaysResponse?
    private(set) var airportDaysLoading = false
    private(set) var airportDaysError: String?

    /// Current slot's payload (nil until first load).
    private(set) var payload: ForecastMapResponse?
    /// Bumped on every payload assignment. The map rebuilds its annotations when
    /// this changes (NOT on the day/hour string), so the nil→populated transition
    /// on cold open and every slot swap both repopulate markers; a metric/model
    /// switch leaves it unchanged and is a pure recolour.
    private(set) var payloadRevision = 0
    private(set) var isLoading = false
    private(set) var loadError: String?
    /// Set when a linked `fc.date` couldn't be shown as is (#840): says which
    /// day is shown instead. Cleared when the pilot picks a day.
    private(set) var linkedDateNotice: String?
    /// True once the grid + first payload have loaded (drives the placeholder).
    private(set) var didLoadOnce = false

    /// Initial camera region (Europe, or centred on the pilot's usual departure
    /// area once frequent airports resolve). Consumed by the map on first appear.
    private(set) var initialRegion = ForecastMapViewModel.europeRegion
    /// A one-shot camera move (hour step recolour never moves; selection nudges).
    var focusRequest: FocusRequest?

    // MARK: - Private

    private let repository: any BriefingRepository
    private var slots: [SlotKey: ForecastMapResponse] = [:]
    private var lruOrder: [SlotKey] = []
    private static let lruCapacity = 8
    /// Cold-open target from frequent airports; resolved to a region once a
    /// payload with coordinates arrives. Cleared after it's applied once.
    private var coldOpenIcao: String?
    /// A deep-link may pin an airport to open once the payload loads.
    private var pendingOpenIcao: String?
    /// Suppresses cold-open centring when a deep link already set the view.
    private var hasExplicitLocation = false
    /// The link pinned `fc.hour`. Without it the cold-open smart hour still
    /// applies, as on the web (a view- or metric-only link keeps it).
    private var hourFromLink = false
    /// A linked absolute date (`fc.date`), resolved against the grid once it loads.
    private var linkedDate: String?
    /// Set once the user pans/zooms the map, so a late-resolving cold-open target
    /// never yanks the camera out from under them.
    private var userDidInteract = false
    /// Slots with a fetch in flight, so a `selectHour` and a prefetch racing on the
    /// same (day, hour) don't both hit the network.
    private var inFlight: Set<SlotKey> = []
    private var loadTask: Task<Void, Never>?
    /// The grid is `fallbackDays()` (the days request failed), so it says
    /// nothing about which days really exist.
    private var gridIsFallback = false
    /// Days payloads by ICAO with their fetch time (15 min, as the web panel).
    private var daysCache: [String: (resp: AirportDaysResponse, at: Date)] = [:]
    private static let daysMaxAge: TimeInterval = 15 * 60

    /// `deepLink` is the parsed `/maps.html?fc.*` share state (`MapDeepLink`), or
    /// nil for a plain "open the map" (toolbar button). It's applied once at init;
    /// a *new* inbound deep link re-creates the view (`.id` on the container) so a
    /// re-entrant link isn't dropped.
    init(repository: any BriefingRepository, deepLink: MapDeepLink? = nil) {
        self.repository = repository
        if let deepLink {
            hasExplicitLocation = true
            if let d = deepLink.day { selectedDay = d }
            if let h = deepLink.hour { selectedHour = h; hourFromLink = true }
            linkedDate = deepLink.date
            if let m = deepLink.model { mode = ForecastModelMode(token: m) }
            if let mt = deepLink.metric { metric = mt }
            pendingOpenIcao = deepLink.airport
            if deepLink.airportView == "days" { airportCardView = .days }
            if let v = deepLink.view { initialRegion = Self.region(for: v) }
        }
    }

    // MARK: - Loading

    /// Load the grid, resolve the initial slot, then fetch it. Idempotent — safe
    /// to call on appear.
    func start() {
        guard !didLoadOnce, loadTask == nil else { return }
        loadTask = Task { await initialLoad() }
    }

    private func initialLoad() async {
        isLoading = true
        loadError = nil
        // 1. The grid (best-effort; a failure falls back to a near-days default).
        do {
            let resp = try await repository.forecastDays()
            days = resp.days
            maxDay = resp.maxDay
        } catch {
            Self.logger.warning("forecast days failed: \(error.localizedDescription)")
            days = Self.fallbackDays()
            gridIsFallback = true
        }
        // 2. A linked absolute date wins over `fc.day` (#840); then snap the
        //    selection into the real grid (deep link may be off-grid).
        applyLinkedDate()
        snapSelectionIntoGrid(smartDefaultHour: !hourFromLink)
        // 3. Cold-open centring target (non-blocking, non-fatal).
        if !hasExplicitLocation {
            Task { await resolveColdOpenTarget() }
        }
        // 4. First payload.
        await loadSlot(day: selectedDay, hour: selectedHour, moveCamera: false)
        didLoadOnce = true
        isLoading = false
        loadTask = nil
        // 5. Open (and centre on) a deep-linked airport once its data is present,
        //    so a shared link lands on that airport, not just its day/hour/metric.
        if let apt = pendingOpenIcao, payload?.airports.contains(where: { $0.icao == apt }) == true {
            select(icao: apt, biasForSheet: false)
            pendingOpenIcao = nil
        }
        prefetchAdjacentHours()
    }

    /// Change day: snap the hour into the new day's grid, snap the model if the
    /// active one can't reach it, then fetch.
    func selectDay(_ day: Int) {
        guard day != selectedDay else { return }
        selectedDay = day
        linkedDateNotice = nil
        selectedHour = Self.snapHour(selectedHour, into: hours(forDay: day))
        snapModeIntoDay()
        Task { await loadSlot(day: selectedDay, hour: selectedHour, moveCamera: false) }
    }

    func selectHour(_ hour: Int) {
        guard hour != selectedHour else { return }
        selectedHour = Self.snapHour(hour, into: hours(forDay: selectedDay))
        Task { await loadSlot(day: selectedDay, hour: selectedHour, moveCamera: false) }
    }

    /// Step the hour by ±1 within the current day's sample hours (the `‹ ›` feel).
    func stepHour(_ delta: Int) {
        let hrs = hours(forDay: selectedDay)
        guard let idx = hrs.firstIndex(of: selectedHour) else {
            if let first = hrs.first { selectHour(first) }
            return
        }
        let next = idx + delta
        guard hrs.indices.contains(next) else { return }
        selectHour(hrs[next])
    }

    var canStepHourBack: Bool {
        let hrs = hours(forDay: selectedDay)
        guard let idx = hrs.firstIndex(of: selectedHour) else { return false }
        return idx > 0
    }

    var canStepHourForward: Bool {
        let hrs = hours(forDay: selectedDay)
        guard let idx = hrs.firstIndex(of: selectedHour) else { return false }
        return idx < hrs.count - 1
    }

    /// Fetch a slot from the LRU or the network and publish it. `moveCamera`
    /// stays false — a day/hour change recolours in place, it never re-centres.
    private func loadSlot(day: Int, hour: Int, moveCamera: Bool) async {
        let key = SlotKey(day: day, hour: hour)
        // The spinner is a single shared flag, so it must track only the *selected*
        // slot: rapid `‹ ›` stepping spawns overlapping fetches, and a superseded one
        // finishing must not clear the spinner while a newer slot is still loading.
        func isCurrent() -> Bool { selectedDay == day && selectedHour == hour }
        if let cached = slots[key] {
            touchLRU(key)
            setPayload(cached)
            if isCurrent() { isLoading = false }
            prefetchAdjacentHours()
            return
        }
        guard !inFlight.contains(key) else { return }  // a prefetch already owns it
        inFlight.insert(key)
        defer { inFlight.remove(key) }
        if isCurrent() { isLoading = true }
        loadError = nil
        do {
            let resp = try await repository.forecastMap(day: day, hour: hour)
            // `store` publishes the payload iff this slot is still the selected one,
            // so a late fetch for a scrubbed-past slot doesn't clobber the view, and
            // an in-flight *prefetch* the user then selects still shows (loadSlot
            // may have bailed on the in-flight guard above — store is the one seam).
            store(resp, for: key)
        } catch let error as APIError where error.isCancellation {
            // benign
        } catch {
            Self.logger.warning("forecast map \(day)/\(hour) failed: \(error.localizedDescription)")
            if isCurrent(), payload == nil {
                loadError = error.localizedDescription
            }
        }
        if isCurrent() { isLoading = false }
        prefetchAdjacentHours()
    }

    /// Prefetch the current day's neighbouring hours (server-cached, so cheap) so
    /// `‹ ›` stepping feels instant.
    private func prefetchAdjacentHours() {
        let hrs = hours(forDay: selectedDay)
        guard let idx = hrs.firstIndex(of: selectedHour) else { return }
        for neighbour in [idx - 1, idx + 1] where hrs.indices.contains(neighbour) {
            let key = SlotKey(day: selectedDay, hour: hrs[neighbour])
            guard slots[key] == nil, !inFlight.contains(key) else { continue }
            inFlight.insert(key)
            Task { [weak self] in
                guard let self else { return }
                defer { self.inFlight.remove(key) }
                if let resp = try? await self.repository.forecastMap(day: key.day, hour: key.hour) {
                    self.store(resp, for: key)
                }
            }
        }
    }

    // MARK: - Selection

    func select(icao: String, biasForSheet: Bool) {
        selectedIcao = icao
        if let apt = payload?.airports.first(where: { $0.icao == icao }) {
            focusRequest = FocusRequest(
                center: CLLocationCoordinate2D(latitude: apt.lat, longitude: apt.lon),
                span: nil, biasForSheet: biasForSheet
            )
        }
    }

    func deselect() { selectedIcao = nil }

    // MARK: - Airport Days view (#1158)

    /// The mode the Days view shows (see `daysModeOverride`).
    var daysMode: String {
        let wanted = daysModeOverride ?? AirportDaysFormat.defaultMode(mapMode: mode)
        guard let airportDays else { return wanted }
        return AirportDaysFormat.resolveMode(airportDays, wanted: wanted)
    }

    func toggleDay(_ date: String) {
        if openDays.contains(date) { openDays.remove(date) } else { openDays.insert(date) }
    }

    /// Load the selected airport's Days payload (cached 15 min per airport).
    /// A late answer for an airport no longer selected is dropped.
    func loadAirportDays(icao: String) async {
        if let hit = daysCache[icao], Date().timeIntervalSince(hit.at) < Self.daysMaxAge {
            airportDays = hit.resp
            airportDaysError = nil
            return
        }
        if airportDays?.icao != icao { airportDays = nil }
        airportDaysLoading = true
        airportDaysError = nil
        defer { if selectedIcao == icao { airportDaysLoading = false } }
        do {
            let resp = try await repository.airportDays(icao: icao)
            daysCache[icao] = (resp, Date())
            if daysCache.count > 20, let oldest = daysCache.min(by: { $0.value.at < $1.value.at })?.key {
                daysCache.removeValue(forKey: oldest)
            }
            guard selectedIcao == icao else { return }
            airportDays = resp
        } catch let error as APIError where error.isCancellation {
            // benign
        } catch {
            Self.logger.warning("airport days \(icao) failed: \(error.localizedDescription)")
            guard selectedIcao == icao else { return }
            airportDaysError = error.localizedDescription
        }
    }

    /// Move the map to a slot picked in the Days view (relative day + hour),
    /// staying in the Days view.
    func selectSlot(day: Int, hour: Int) {
        guard day != selectedDay || hour != selectedHour else { return }
        if day != selectedDay {
            selectedDay = day
            linkedDateNotice = nil
            snapModeIntoDay()
        }
        selectedHour = Self.snapHour(hour, into: hours(forDay: day))
        Task { await loadSlot(day: selectedDay, hour: selectedHour, moveCamera: false) }
    }

    /// The Windy meteogram for the selected airport at the map's slot and model.
    var windyURL: URL? {
        guard let apt = selectedAirport, let iso = payload?.forecastTime,
              let time = ISO8601DateFormatter().date(from: iso) else { return nil }
        let model: String? = if case .model(let m) = mode { m } else { nil }
        return WindyLink.meteogramURL(lat: apt.lat, lon: apt.lon, time: time, model: model)
    }

    var selectedAirport: ForecastAirport? {
        guard let selectedIcao else { return nil }
        return payload?.airports.first { $0.icao == selectedIcao }
    }

    // MARK: - Grid helpers

    /// Sample hours available for a day, from the grid (falls back to the fine set).
    func hours(forDay day: Int) -> [Int] {
        if let entry = days.first(where: { $0.day == day }), !entry.hours.isEmpty {
            return entry.hours
        }
        return day >= 6 ? [6, 12, 18] : [6, 9, 12, 15, 18]
    }

    /// Models present for a day (empty → assume all three, pre-grid).
    func models(forDay day: Int) -> [String] {
        days.first(where: { $0.day == day })?.models ?? ["gfs", "icon", "ecmwf"]
    }

    /// Whether a model can reach a day — greyed-but-tappable models must never
    /// read as agreement, so the picker disables (not hides) absent ones.
    func modelAvailable(_ model: String, day: Int) -> Bool {
        models(forDay: day).contains(model)
    }

    // MARK: - Linked date (fc.date, #840)

    /// Why a linked date could not be shown as is.
    nonisolated enum LinkedDateFallback: Equatable, Sendable {
        case past, beyond, unavailable
    }

    /// Resolve a linked `YYYY-MM-DD` to a relative day against the offered
    /// (available) days. Not offered → nearest offered day, never silently: a
    /// past date shows the first offered day (today), one beyond the horizon
    /// the last, one inside it but not fetched yet the nearest (ties to the
    /// earlier). Nil for a malformed date or an empty grid (`fc.day` applies).
    /// Same rules as the web's `resolveLinkedDate` (`forecast-url.ts`).
    nonisolated static func resolveLinkedDate(
        _ date: String, offered: [Int], today: Date
    ) -> (day: Int, fallback: LinkedDateFallback?)? {
        guard let linked = isoDayStart(date), !offered.isEmpty else { return nil }
        let todayStart = utcCalendar.startOfDay(for: today)
        let day = Int((linked.timeIntervalSince(todayStart) / 86_400).rounded())
        let sorted = offered.sorted()
        if sorted.contains(day) { return (day, nil) }
        if day < sorted[0] { return (sorted[0], .past) }
        if day > sorted[sorted.count - 1] { return (sorted[sorted.count - 1], .beyond) }
        let nearest = sorted.reduce(sorted[0]) { abs($1 - day) < abs($0 - day) ? $1 : $0 }
        return (nearest, .unavailable)
    }

    /// UTC midnight of a strict `YYYY-MM-DD`, or nil (bad shape, a sign such as
    /// `+026`, or a date like 2026-02-30 that the calendar would roll forward).
    nonisolated static func isoDayStart(_ s: String) -> Date? {
        guard s.allSatisfy({ $0 == "-" || ("0"..."9").contains($0) }) else { return nil }
        let parts = s.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]) else { return nil }
        let comps = DateComponents(year: y, month: m, day: d)
        guard let date = utcCalendar.date(from: comps) else { return nil }
        let back = utcCalendar.dateComponents([.year, .month, .day], from: date)
        guard back.year == y, back.month == m, back.day == d else { return nil }
        return date
    }

    private nonisolated static let utcCalendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()

    private func applyLinkedDate() {
        guard let linked = linkedDate else { return }
        linkedDate = nil
        let offered = days.filter(\.available).map(\.day)
        // One clock reading for both the resolution and the notice's label, so a
        // UTC-midnight rollover in between can't mislabel the shown day.
        let now = Date()
        guard let resolved = Self.resolveLinkedDate(linked, offered: offered, today: now) else { return }
        selectedDay = resolved.day
        // Against the fallback grid only "has passed" is a true claim; "beyond"
        // or "not forecast yet" would be invented by the guessed D+0…D+3.
        if let fallback = resolved.fallback, !gridIsFallback || fallback == .past {
            linkedDateNotice = Self.linkedDateNotice(
                linked: linked, shownDay: resolved.day, fallback: fallback, today: now)
        }
    }

    /// "This link was for Sat 25 Oct, which has passed: showing Tue 28 Oct instead."
    nonisolated static func linkedDateNotice(
        linked: String, shownDay: Int, fallback: LinkedDateFallback, today: Date = Date()
    ) -> String {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.timeZone = TimeZone(identifier: "UTC")
        fmt.dateFormat = "EEE d MMM"
        let linkedLabel = isoDayStart(linked).map(fmt.string(from:)) ?? linked
        let shown = utcCalendar.date(byAdding: .day, value: shownDay, to: utcCalendar.startOfDay(for: today))
        let shownLabel = shown.map(fmt.string(from:)) ?? "D+\(shownDay)"
        switch fallback {
        case .past:
            return "This link was for \(linkedLabel), which has passed: showing \(shownLabel) instead."
        case .beyond:
            return "This link was for \(linkedLabel), beyond the forecast range: showing \(shownLabel), the last forecast day."
        case .unavailable:
            return "This link was for \(linkedLabel), not forecast yet: showing \(shownLabel) instead."
        }
    }

    private func snapSelectionIntoGrid(smartDefaultHour: Bool) {
        selectedDay = min(max(selectedDay, 0), maxDay)
        let hrs = hours(forDay: selectedDay)
        if smartDefaultHour {
            // Cold open: nearest sample hour to the current UTC hour, not always 12Z.
            selectedHour = Self.snapHour(Self.currentUTCHour(), into: hrs)
        } else {
            selectedHour = Self.snapHour(selectedHour, into: hrs)
        }
        snapModeIntoDay()
    }

    /// Fall back to worst consensus when the active individual model can't reach
    /// the selected day (web behaviour).
    private func snapModeIntoDay() {
        if case .model(let m) = mode, !modelAvailable(m, day: selectedDay) {
            mode = .worst
        }
    }

    private static func snapHour(_ hour: Int, into hours: [Int]) -> Int {
        guard !hours.isEmpty else { return hour }
        if hours.contains(hour) { return hour }
        return hours.min(by: { abs($0 - hour) < abs($1 - hour) }) ?? hour
    }

    private static func currentUTCHour() -> Int {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "UTC")!
        return cal.component(.hour, from: Date())
    }

    // MARK: - Cold-open centring

    private func resolveColdOpenTarget() async {
        guard let freq = try? await repository.frequentAirports() else { return }
        coldOpenIcao = freq.departures.first?.icao ?? freq.destinations.first?.icao
        applyColdOpenIfPossible()
    }

    /// The user panned/zoomed — freeze cold-open so it can't recentre later.
    func markUserInteracted() { userDidInteract = true }

    private func applyColdOpenIfPossible() {
        guard !hasExplicitLocation, !userDidInteract, let icao = coldOpenIcao,
              let apt = payload?.airports.first(where: { $0.icao == icao }) else { return }
        initialRegion = MKCoordinateRegion(
            center: CLLocationCoordinate2D(latitude: apt.lat, longitude: apt.lon),
            span: MKCoordinateSpan(latitudeDelta: 8, longitudeDelta: 10)
        )
        focusRequest = FocusRequest(
            center: initialRegion.center, span: initialRegion.span, biasForSheet: false)
        coldOpenIcao = nil
    }

    /// Publish a payload and bump the revision so the map rebuilds its markers.
    private func setPayload(_ resp: ForecastMapResponse) {
        payload = resp
        payloadRevision &+= 1
    }

    // MARK: - LRU

    private func store(_ resp: ForecastMapResponse, for key: SlotKey) {
        slots[key] = resp
        touchLRU(key)
        let current = SlotKey(day: selectedDay, hour: selectedHour)
        // Publish only when this is the on-screen slot (covers both the user-driven
        // loadSlot and a prefetch the user has since navigated onto).
        if key == current { setPayload(resp) }
        // A payload may arrive before the cold-open target resolved.
        applyColdOpenIfPossible()
        while lruOrder.count > Self.lruCapacity {
            let evict = lruOrder.removeFirst()
            if evict == current {
                // Never drop the on-screen slot — re-queue it as most-recent so it
                // stays tracked (dropping it from lruOrder while keeping it in
                // `slots` leaked the entry and pinned stale data).
                lruOrder.append(evict)
            } else {
                slots[evict] = nil
            }
        }
    }

    private func touchLRU(_ key: SlotKey) {
        lruOrder.removeAll { $0 == key }
        lruOrder.append(key)
    }

    // MARK: - Regions & defaults

    nonisolated static let europeRegion = MKCoordinateRegion(
        center: CLLocationCoordinate2D(latitude: 48, longitude: 10),
        span: MKCoordinateSpan(latitudeDelta: 22, longitudeDelta: 26)
    )

    /// The region a shared web `*.view` shows. Leaflet zoom is calibrated so the
    /// web's default view (zoom 5) is `europeRegion`; each zoom step halves the
    /// span. Approximate by design — the phone's aspect differs from the sender's
    /// window, and MapKit fits the region to the screen. The span is linear in
    /// degrees, so far from 48°N (e.g. Scandinavia) the latitude extent is wider
    /// than the sender's Mercator view.
    nonisolated static func region(for view: MapViewport) -> MKCoordinateRegion {
        let scale = pow(2.0, Double(5 - view.zoom))
        return MKCoordinateRegion(
            center: CLLocationCoordinate2D(latitude: view.lat, longitude: view.lon),
            span: MKCoordinateSpan(
                latitudeDelta: min(europeRegion.span.latitudeDelta * scale, 170),
                longitudeDelta: min(europeRegion.span.longitudeDelta * scale, 360))
        )
    }

    /// Near-days fallback grid when `/maps/forecast/days` is unreachable (mirrors
    /// the web `fallbackDayGrid`): D+0…D+3, five hours, all three models.
    private static func fallbackDays() -> [ForecastDay] {
        (0...3).map { d in
            ForecastDay(day: d, date: "", available: true,
                        hours: [6, 9, 12, 15, 18], models: ["ecmwf", "gfs", "icon"])
        }
    }
}
