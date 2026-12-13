import CoreLocation
import MapKit
import SwiftUI

/// The map's **Now** mode (#1074), the iOS port of the web "Now" tab (#656):
/// current conditions across Europe on one map. The latest METAR per airport
/// as flight-category markers, radar over satellite IR, lightning and the
/// experimental radar cells (rain areas as a sub-toggle), each layer switched
/// from the bottom panel and labelled by its own age.
///
/// Laid out like the Forecast and Past maps with the shared `MapChrome`: close,
/// the Forecast | Past | Now switch and hide on top, the per-layer age chips
/// under them, one bottom panel with the layers, refresh and share. Refreshes
/// every 5 min while on screen and stops in the background.
struct NowMapView: View {
    @Environment(AppState.self) private var appState
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    @Environment(\.scenePhase) private var scenePhase
    @State private var viewModel: NowMapViewModel
    @State private var locator = OneShotLocator()
    @State private var controlsHidden = MapChrome.controlsHidden
    @State private var showDetails = false
    private let onClose: (() -> Void)?
    private let onToggleSidebar: (() -> Void)?
    /// The Forecast | Past | Now switch.
    private let onSwitch: ((MapChrome.Kind) -> Void)?

    init(repository: any BriefingRepository,
         deepLink: NowMapDeepLink? = nil,
         onClose: (() -> Void)? = nil,
         onToggleSidebar: (() -> Void)? = nil,
         onSwitch: ((MapChrome.Kind) -> Void)? = nil) {
        _viewModel = State(initialValue: NowMapViewModel(repository: repository, deepLink: deepLink))
        self.onClose = onClose
        self.onToggleSidebar = onToggleSidebar
        self.onSwitch = onSwitch
    }

    private var isCompact: Bool { horizontalSizeClass == .compact }
    private var catalog: ForecastMapCatalog? { appState.helpCatalog.mapsCatalog }

    var body: some View {
        ZStack(alignment: .top) {
            mapLayer
            topControls
            if !controlsHidden {
                bottomControls
            }
        }
        // Refreshes only while on screen and the app is active (web: tab and
        // page visible); restarts on coming back.
        .task(id: scenePhase == .active) {
            guard scenePhase == .active else { return }
            await viewModel.run()
        }
        .onChange(of: controlsHidden) { MapChrome.controlsHidden = controlsHidden }
        .onChange(of: locator.located) {
            guard let c = locator.located else { return }
            viewModel.focusRequest = ForecastMapViewModel.FocusRequest(
                center: CLLocationCoordinate2D(latitude: c.lat, longitude: c.lon),
                span: MKCoordinateSpan(latitudeDelta: 4, longitudeDelta: 5), biasForSheet: false)
        }
        .modifier(MapCardPresenter(
            isPresented: Binding(
                get: { viewModel.selectedIcao != nil },
                set: { if !$0 { viewModel.deselect() } }
            ),
            isCompact: isCompact
        ) {
            if let airport = viewModel.selectedAirport {
                NowAirportCard(airport: airport, catalog: catalog, card: viewModel.selectedCard)
            } else {
                Color.clear
            }
        })
        .sheet(isPresented: $showDetails) { detailsSheet }
    }

    // MARK: - Map

    private var mapLayer: some View {
        let tiles = viewModel.composition.layers
        let lightningOn = viewModel.layers[.lightning]
        let cellsOn = viewModel.layers[.cells]
        return ForecastMapKitView(
            payload: viewModel.mapPayload,
            catalog: catalog,
            metric: "flight_category",
            mode: .model(HistoricalSource.metar.rawValue),
            selectedIcao: viewModel.selectedIcao,
            payloadRevision: viewModel.payloadRevision,
            initialRegion: viewModel.initialRegion,
            focusRequest: viewModel.focusRequest,
            onSelect: { viewModel.select(icao: $0, biasForSheet: isCompact) },
            onFocusApplied: { viewModel.focusRequest = nil },
            onUserInteraction: {},
            observedLayers: tiles,
            observedTileFetcher: viewModel.imagery.tileFetcher,
            cellsDisplay: cellsOn ? viewModel.cells.display : nil,
            cellsDisplayKey: cellsOn ? viewModel.cells.displayPath : nil,
            cellsShowRain: viewModel.layers.showsRain,
            lightningFlashes: lightningOn ? viewModel.lightning.drawable : [],
            lightningRevision: lightningOn ? viewModel.lightning.revision : -1,
            onRegionChange: { viewModel.regionChanged($0) }
        )
        .ignoresSafeArea(edges: isCompact ? .all : [])
        .accessibilityIdentifier("nowMap")
    }

    // MARK: - Top controls

    private var topControls: some View {
        VStack(spacing: Theme.spacingS) {
            HStack(alignment: .center) {
                // Keyed on the container's callback, not size class, as the other maps.
                if let onClose {
                    MapChrome.circleButton(systemImage: "xmark", action: onClose)
                        .accessibilityLabel("Close map")
                        .accessibilityIdentifier("mapCloseButton")
                } else if let onToggleSidebar {
                    MapChrome.circleButton(systemImage: "sidebar.leading", action: onToggleSidebar)
                        .accessibilityLabel("Toggle Sidebar")
                        .accessibilityIdentifier("mapSidebarToggle")
                } else {
                    Color.clear.frame(width: 36, height: 36)
                }
                Spacer(minLength: Theme.spacingS)
                if !controlsHidden, let onSwitch {
                    MapChrome.modeSwitch(current: .now) { onSwitch($0) }
                }
                Spacer(minLength: Theme.spacingS)
                if controlsHidden {
                    MapChrome.showControlsPill(time: "Now") { controlsHidden = false }
                } else {
                    MapChrome.circleButton(systemImage: "arrow.up.left.and.arrow.down.right") { controlsHidden = true }
                        .accessibilityLabel("Hide map controls")
                        .accessibilityIdentifier("mapHideControlsButton")
                }
            }
            // The ages stay on screen even with the controls hidden: at 120 kt,
            // minutes are tens of nautical miles.
            ageChips
        }
        .frame(maxWidth: 560)
        .padding(.horizontal, Theme.spacingM)
        .padding(.top, isCompact ? Theme.spacingM : Theme.spacingS)
    }

    /// One tappable line: each drawn layer's age ("Radar 6 min · Cells 6 min ·
    /// Sat 12 min · Lightning 2 min"), orange where a layer is stale or failed,
    /// so an empty map never reads as "nothing there". Details one tap away.
    @ViewBuilder private var ageChips: some View {
        let chips = viewModel.chips
        if !chips.isEmpty {
            Button { showDetails = true } label: {
                HStack(spacing: 6) {
                    ForEach(Array(chips.enumerated()), id: \.offset) { index, chip in
                        if index > 0 { Text("·").foregroundStyle(Theme.textMuted) }
                        Text(chip.text)
                            .foregroundStyle(chip.isWarning ? Color.orange : Theme.text)
                    }
                    Image(systemName: "info.circle").foregroundStyle(Theme.textMuted)
                }
                .font(.tabularData(.caption2))
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .padding(.horizontal, 10).padding(.vertical, 6)
                .background(MapChrome.surface(Capsule()))
            }
            .buttonStyle(.plain)
            .accessibilityLabel(viewModel.badges.joined(separator: ". "))
            .accessibilityHint("Shows legends, sources and caveats")
            .accessibilityIdentifier("map.observedBadge")
        }
    }

    // MARK: - Bottom panel

    private var bottomControls: some View {
        VStack(alignment: .trailing, spacing: Theme.spacingS) {
            Spacer()
            MapChrome.circleButton(systemImage: "location") { locator.request() }
                .accessibilityLabel("Centre on my location")
            MapChrome.bottomPanel(legend: viewModel.layers[.airports]
                                  ? catalog?.legend(metric: "flight_category") : nil) {
                layersMenu
                refreshButton
                if let url = viewModel.shareURL {
                    ShareLink(item: url) {
                        Image(systemName: "square.and.arrow.up")
                            .font(.body.weight(.semibold))
                            .frame(width: 36, height: 36)
                    }
                    .accessibilityLabel("Share this map")
                    .accessibilityIdentifier("nowShareButton")
                }
            }
            .frame(maxWidth: .infinity)
        }
        .padding(Theme.spacingM)
    }

    private var layersMenu: some View {
        Menu {
            ForEach(NowLayer.allCases, id: \.self) { layer in
                Toggle(layer.label, isOn: Binding(
                    get: { viewModel.layers[layer] },
                    set: { viewModel.setLayer(layer, $0) }
                ))
                // Rain areas are part of the cell overlay (web: disabled without it).
                .disabled(layer == .rain && !viewModel.layers[.cells])
            }
        } label: {
            MapChrome.pickLabel(caption: "Layers", value: layersSummary)
        }
        .menuActionDismissBehavior(.disabled)
        .accessibilityIdentifier("nowLayersMenu")
    }

    /// "5 of 6 on", "All off".
    private var layersSummary: String {
        let on = NowLayer.allCases.filter { viewModel.layers[$0] }.count
        return on == 0 ? "All off" : "\(on) of \(NowLayer.allCases.count) on"
    }

    private var refreshButton: some View {
        Button {
            Task { await viewModel.refresh() }
        } label: {
            Group {
                if viewModel.isRefreshing {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "arrow.clockwise").font(.body.weight(.semibold))
                }
            }
            .frame(width: 36, height: 36)
        }
        .disabled(viewModel.isRefreshing)
        .accessibilityLabel("Refresh")
        .accessibilityIdentifier("nowRefreshButton")
    }

    // MARK: - Details

    /// Everything the chips leave out: each layer's full line, the legends and
    /// the caveats (the briefing route map's sheet, for the whole of Europe).
    private var detailsSheet: some View {
        let legend = viewModel.layers[.radar] ? viewModel.imagery.legends[NowMapViewModel.radarSource] : nil
        return NavigationStack {
            List {
                Section {
                    ForEach(viewModel.badges, id: \.self) { line in
                        Text(line).font(.footnote).foregroundStyle(Theme.text)
                    }
                } header: {
                    Text("Layers")
                } footer: {
                    Text("Observed imagery shows the sky as it was, not as it is: at 120 kt, ten minutes is twenty nautical miles.")
                }
                if let legend, let stops = legend.legend, stops.count >= 2 {
                    Section(ObservedMapImagery.label(for: NowMapViewModel.radarSource)) {
                        ObservedLegends.radar(legend, stops: stops)
                    }
                }
                if viewModel.layers[.lightning] {
                    Section {
                        ObservedLegends.lightning
                    } header: {
                        Text("Lightning")
                    } footer: {
                        Text("Satellite total lightning (in-cloud and cloud-to-ground) in the area on screen, each flash at its own time.")
                    }
                }
                if viewModel.layers[.cells] {
                    Section {
                        ObservedLegends.cells
                    } header: {
                        Text("Radar cells (experimental)")
                    } footer: {
                        Text("Markers are coloured by trend; the magenta arrow points to where a core would be in 30 min if its motion continued. Tap a marker for its measurements. "
                             + (viewModel.layers.showsRain ? "Dashed grey outlines are rain areas (≥20 dBZ). " : "")
                             + CellsOverlay.caveat)
                    }
                }
            }
            .navigationTitle("Now")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { showDetails = false }
                }
            }
        }
        .presentationDetents([.medium, .large])
        .accessibilityIdentifier("map.observedDetails")
    }
}

/// The Now mode's tapped airport (web Now panel): the briefing's airport card
/// with no flight (`/maps/now/airports/{icao}`) once it has loaded, the raw
/// reports folded below it. Until then, or when the server has none, the
/// flight category, when the report was observed and the raw METAR, from the
/// payload the map already holds.
struct NowAirportCard: View {
    let airport: HistoricalAirport
    let catalog: ForecastMapCatalog?
    var card: NowMapViewModel.CardState = .none

    var body: some View {
        ScrollView {
            if case .card(let observation) = card {
                cardBody(observation)
            } else {
                rawBody
            }
        }
        .background(Theme.bg)
        .accessibilityIdentifier("nowAirportCard")
    }

    private func cardBody(_ a: AirportObservation) -> some View {
        VStack(alignment: .leading, spacing: Theme.spacingM) {
            AirportCard(block: NowAirportTerminal(a), role: .now)
            if a.metarRaw != nil || a.tafRaw != nil {
                DisclosureGroup("Raw METAR / TAF") {
                    VStack(alignment: .leading, spacing: Theme.spacingS) {
                        if let raw = a.metarRaw { rawReport("METAR", raw) }
                        if let raw = a.tafRaw { rawReport("TAF", raw) }
                    }
                    .padding(.top, 4)
                }
                .font(.caption)
                .tint(Theme.textMuted)
                .accessibilityIdentifier("nowAirportRaw")
            }
        }
        .padding(Theme.cardPadding)
    }

    private func rawReport(_ label: String, _ raw: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).font(.caption2.weight(.semibold)).foregroundStyle(Theme.textMuted)
            Text(raw)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(Theme.text)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(8)
                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private var rawBody: some View {
            VStack(alignment: .leading, spacing: Theme.spacingM) {
                HStack(alignment: .center, spacing: Theme.spacingM) {
                    categoryBadge
                    VStack(alignment: .leading, spacing: 2) {
                        Text(airport.icao).font(.title3.bold()).foregroundStyle(Theme.text)
                        Text(observedLabel).font(.caption).foregroundStyle(Theme.textMuted).monospacedDigit()
                    }
                    Spacer()
                }
                if let raw = airport.metar?.raw { rawReport("METAR", raw) }
                if card == .loading {
                    ProgressView().frame(maxWidth: .infinity)
                }
            }
            .padding(Theme.cardPadding)
    }

    private var categoryBadge: some View {
        let cell = airport.metar?.values
        let bg: UIColor = {
            guard let catalog, let shown = airport.forecastAirport(for: .metar) else { return ForecastMapCatalog.muted }
            return catalog.color(metric: "flight_category", cell: cell, airport: shown, mode: HistoricalSource.metar.mapMode)
        }()
        return Text(cell?.categoryField("flight_category") ?? "—")
            .font(.headline.weight(.bold))
            .foregroundStyle(Color(uiColor: bg.readableText))
            .padding(.horizontal, 12).padding(.vertical, 8)
            .background(Color(uiColor: bg), in: RoundedRectangle(cornerRadius: 10))
    }

    /// "Observed 14:20Z · 12 min old · SPECI", or that there is no recent report.
    private var observedLabel: String {
        guard let metar = airport.metar else { return "No METAR in the last 90 min" }
        var text = "Observed \(CellsOverlay.hhmmZ(metar.observationTime))"
        if let age = metar.ageMin { text += " · \(age) min old" }
        if metar.reportType == "SPECI" { text += " · SPECI" }
        return text
    }
}
