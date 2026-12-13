import SwiftUI
import UIKit

/// Full-screen Explore view for the cross-section (#963).
///
/// Entered from the expand button on the briefing page (a full-screen cover)
/// and, on iPhone, by rotating to landscape (embedded in place of the old
/// landscape focus mode). Touch model, as in Maps / Photos: a tap places the
/// crosshair; a drag pans the window (both axes) once zoomed, and moves the
/// crosshair at full extent where there is nothing to pan; touch-and-hold then
/// drag scrubs the crosshair at any zoom (a light haptic marks the switch);
/// two fingers pinch-zoom (and pan with the centroid); a double-tap zooms 2×
/// around the touch or back out.
///
/// Zoom and pan re-render the chart for the window as the fingers move
/// (`CoordTransform`'s `distanceRange` / `altitudeRange`), so the newly
/// revealed part is real data, not a slid picture: labels, ICAOs and line
/// widths stay crisp and the axes re-tick.
///
/// The inspector lists the server's rows for the column under the crosshair
/// (`InspectorRows`), highlighting those at the crosshair altitude. Layout
/// follows the space (`CrossSectionLayoutMode`): phone portrait = chart over a
/// control row over the inspector; phone landscape = chart edge to edge, a
/// floating button for the controls sheet, a collapsible inspector panel;
/// iPad (and any regular width) = controls on top, chart + inspector panel.
/// Orientation is never forced.
struct CrossSectionExploreView: View {
    let viewModel: BriefingViewModel
    @Bindable var csVM: CrossSectionViewModel
    /// The advisory highlight the briefing page is showing, if any.
    let highlights: VizAdvisoryHighlights?
    let aircraft: CrossSectionRenderer.AircraftPosition?
    /// The crosshair, shared with the briefing page (same point both ways).
    @Binding var cursorDistanceNm: Double?
    @Binding var cursorAltitudeFt: Double?
    /// Close button action; nil when embedded as phone landscape (rotating
    /// back to portrait is how you leave, as before).
    var onClose: (() -> Void)? = nil

    @State private var viewport: CrossSectionViewport?
    /// The window when the current two-finger gesture began.
    @State private var gestureStart: CrossSectionViewport?
    /// The current one-finger gesture (tap / pan / scrub), nil between touches.
    @State private var oneFinger: OneFingerGesture?
    @State private var tracker = ExploreGestureTracker()
    @State private var canvasSize: CGSize = .zero
    @State private var inspector: InspectorRows?
    @State private var inspectorUnavailable = false
    @State private var showingSkewT = false
    @State private var showingControls = false
    @State private var showingOptions = false
    @State private var chromeHidden = false
    @State private var openFamily: LayerFamily?
    @AppStorage("exploreInspectorCollapsed") private var inspectorCollapsed = false
    @AppStorage("exploreRotateHintSeen") private var rotateHintSeen = false
    @Environment(\.horizontalSizeClass) private var hSizeClass
    @Environment(\.verticalSizeClass) private var vSizeClass

    private var mode: CrossSectionLayoutMode {
        CrossSectionLayoutMode(horizontal: hSizeClass, vertical: vSizeClass)
    }

    var body: some View {
        Group {
            switch mode {
            case .phonePortrait: portraitLayout
            case .phoneLandscape: landscapeLayout
            case .regular: regularLayout
            }
        }
        .background(Theme.bg)
        .task(id: viewModel.inspectorRequestKey) { await loadInspector() }
        .onChange(of: extentKey, initial: true) {
            if let v = csVM.vizData {
                viewport = CrossSectionViewport(maxDistanceNm: v.totalDistanceNm, maxAltitudeFt: v.flightCeilingFt)
            }
        }
        .onChange(of: mode) { _, newMode in
            if newMode == .phoneLandscape { rotateHintSeen = true }
        }
        .sheet(isPresented: $showingControls) { controlsSheet }
        .sheet(isPresented: $showingOptions) {
            CrossSectionConfigSheet(csVM: csVM, showsLayerPills: true, snapshot: snapshot)
        }
        .toolbar(mode == .phoneLandscape ? .hidden : .automatic, for: .tabBar)
        .toolbar(mode == .phoneLandscape ? .hidden : .automatic, for: .navigationBar)
        .statusBarHidden(mode == .phoneLandscape)
    }

    // MARK: - Layouts

    /// Chart on top (about half the screen), one control row, the inspector below.
    private var portraitLayout: some View {
        GeometryReader { geo in
            VStack(spacing: 0) {
                topBar
                if showingSkewT {
                    SkewTExploreView(viewModel: viewModel, cursorAltitudeFt: $cursorAltitudeFt,
                                     showsInspector: true)
                } else {
                    chartArea
                        .frame(height: max(220, geo.size.height * 0.48))
                    controlRow
                    if !rotateHintSeen { rotateHint }
                    inspectorPanel
                }
            }
        }
    }

    /// Chart edge to edge, no control rows: a floating button opens the
    /// controls sheet, the inspector is a narrow collapsible side panel.
    private var landscapeLayout: some View {
        HStack(spacing: 0) {
            ZStack(alignment: .topLeading) {
                if showingSkewT {
                    SkewTExploreView(viewModel: viewModel, cursorAltitudeFt: $cursorAltitudeFt,
                                     showsInspector: false)
                } else {
                    chartArea
                }
                if chromeHidden {
                    // The one way back: everything else, the controls sheet
                    // included, is reached from the buttons it hid.
                    floatingButton("eye", label: "Show controls", id: "exploreShowChrome") {
                        withAnimation { chromeHidden = false }
                    }
                    .opacity(0.6)
                    .padding(Theme.spacingS)
                } else {
                    floatingButtons
                }
            }
            if !chromeHidden && !inspectorCollapsed && !showingSkewT {
                Divider()
                inspectorPanel.frame(width: 260)
            }
        }
        .ignoresSafeArea(edges: .bottom)
    }

    /// iPad / any regular width: full controls on top, chart + a persistent
    /// inspector panel. In landscape the Skew-T sits beside the chart.
    private var regularLayout: some View {
        GeometryReader { geo in
            let wide = geo.size.width > geo.size.height
            VStack(spacing: 0) {
                topBar
                controlRow
                HStack(spacing: 0) {
                    if showingSkewT && wide {
                        chartArea
                        Divider()
                        SkewTExploreView(viewModel: viewModel, cursorAltitudeFt: $cursorAltitudeFt,
                                         showsInspector: true)
                            .frame(width: geo.size.width * 0.4)
                    } else if showingSkewT {
                        SkewTExploreView(viewModel: viewModel, cursorAltitudeFt: $cursorAltitudeFt,
                                         showsInspector: true)
                    } else {
                        chartArea
                        Divider()
                        inspectorPanel.frame(width: min(360, geo.size.width * 0.32))
                    }
                }
            }
        }
    }

    // MARK: - Chrome

    private var topBar: some View {
        HStack(spacing: Theme.spacingS) {
            if let onClose {
                Button(action: onClose) {
                    Image(systemName: "xmark.circle.fill").font(.title2)
                }
                .buttonStyle(.plain)
                .foregroundStyle(Theme.textMuted)
                .accessibilityLabel("Close")
                .accessibilityIdentifier("exploreClose")
            }
            Text(showingSkewT ? "Sounding" : "Cross-section")
                .font(.headline)
                .foregroundStyle(Theme.text)
            Spacer(minLength: 0)
            if isZoomed && !showingSkewT {
                Button("Reset zoom") { withAnimation(.snappy) { resetZoom() } }
                    .font(.caption)
                    .accessibilityIdentifier("exploreResetZoom")
            }
            skewTToggle
            optionsButton
        }
        .padding(.horizontal, Theme.cardPadding)
        .padding(.vertical, Theme.spacingS)
    }

    /// Model, layer chips, ‹ point ›. Wraps nothing: one line, scrolls sideways.
    private var controlRow: some View {
        HStack(spacing: Theme.spacingS) {
            modelMenu
            ScrollView(.horizontal, showsIndicators: false) {
                LayerBarView(csVM: csVM, style: mode == .regular ? .full : .compact, wraps: false,
                             openFamily: mode == .regular ? $openFamily : .constant(nil),
                             allowsDetail: mode == .regular,
                             highlightAvailable: highlights != nil)
            }
            pointStepper
        }
        .padding(.horizontal, Theme.cardPadding)
        .padding(.vertical, 6)
        .background(Theme.surface)
        .overlay(alignment: .bottom) {
            if mode == .regular, let family = openFamily {
                FamilyDetailRow(csVM: csVM, family: family) { openFamily = nil }
                    .padding(.horizontal, Theme.cardPadding)
                    .background(Theme.surface)
                    .offset(y: 40)
            }
        }
    }

    private var floatingButtons: some View {
        HStack(spacing: Theme.spacingS) {
            if let onClose {
                floatingButton("xmark", label: "Close", id: "exploreClose", action: onClose)
            }
            floatingButton("slider.horizontal.3", label: "Model, layers and point",
                           id: "exploreControlsButton") { showingControls = true }
            if !showingSkewT {
                floatingButton(inspectorCollapsed ? "sidebar.right" : "sidebar.squares.right",
                               label: inspectorCollapsed ? "Show details" : "Hide details",
                               id: "exploreInspectorToggle") { inspectorCollapsed.toggle() }
            }
            floatingButton(showingSkewT ? "chart.xyaxis.line" : "chart.dots.scatter",
                           label: showingSkewT ? "Show cross-section" : "Show sounding",
                           id: "exploreSkewTToggle") { showingSkewT.toggle() }
            floatingButton("eye.slash", label: "Hide controls", id: "exploreHideChrome") {
                withAnimation { chromeHidden = true }
            }
        }
        .padding(Theme.spacingS)
    }

    private func floatingButton(_ symbol: String, label: String, id: String,
                                action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.callout.weight(.medium))
                .frame(width: 34, height: 34)
                .background(.ultraThinMaterial, in: Circle())
        }
        .buttonStyle(.plain)
        .foregroundStyle(Theme.text)
        .accessibilityLabel(label)
        .accessibilityIdentifier(id)
    }

    private var skewTToggle: some View {
        Button {
            showingSkewT.toggle()
        } label: {
            Label(showingSkewT ? "Section" : "Skew-T",
                  systemImage: showingSkewT ? "chart.xyaxis.line" : "chart.dots.scatter")
                .font(.caption.weight(.medium))
                .padding(.horizontal, 10).padding(.vertical, 5)
                .background(Theme.primary.opacity(0.12), in: Capsule())
                .foregroundStyle(Theme.primary)
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("exploreSkewTToggle")
    }

    private var optionsButton: some View {
        Button { showingOptions = true } label: {
            Image(systemName: "slider.horizontal.3")
                .font(.caption.weight(.medium))
                .padding(.horizontal, 10).padding(.vertical, 5)
                .background(Theme.primary.opacity(0.12), in: Capsule())
                .foregroundStyle(Theme.primary)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Chart options")
        .accessibilityIdentifier("exploreOptions")
    }

    private var modelMenu: some View {
        ModelSelectorView(
            selectedModel: Binding(get: { viewModel.selectedModel },
                                   set: { viewModel.selectModel($0) }),
            models: viewModel.availableModels)
    }

    private var pointStepper: some View {
        HStack(spacing: 2) {
            Button { stepPoint(-1) } label: { Image(systemName: "chevron.left.circle.fill") }
                .accessibilityLabel("Previous point")
                .accessibilityIdentifier("explorePrevPoint")
            Button { stepPoint(1) } label: { Image(systemName: "chevron.right.circle.fill") }
                .accessibilityLabel("Next point")
                .accessibilityIdentifier("exploreNextPoint")
        }
        .font(.title3)
        .tint(Theme.primary)
    }

    private var rotateHint: some View {
        HStack(spacing: Theme.spacingS) {
            Image(systemName: "rotate.right")
            Text("Rotate for the whole route · pinch to zoom · tap for details")
                .font(.caption)
            Spacer(minLength: 0)
            Button { rotateHintSeen = true } label: { Image(systemName: "xmark") }
                .buttonStyle(.plain)
                .accessibilityLabel("Dismiss hint")
        }
        .foregroundStyle(Theme.textMuted)
        .padding(.horizontal, Theme.cardPadding)
        .padding(.vertical, 6)
        .accessibilityIdentifier("exploreRotateHint")
    }

    /// Landscape's controls, in a sheet so the chart keeps the whole screen.
    private var controlsSheet: some View {
        NavigationStack {
            Form {
                Section("Model") { modelMenu }
                Section("Layers") {
                    LayerBarView(csVM: csVM, style: .compact, openFamily: $openFamily,
                                 highlightAvailable: highlights != nil)
                    if let family = openFamily {
                        FamilyDetailRow(csVM: csVM, family: family) { openFamily = nil }
                    }
                }
                Section("Point") {
                    HStack {
                        Text(inspectorHeader).font(.subheadline)
                        Spacer()
                        pointStepper
                    }
                }
                Section {
                    Button("Chart options…") { showingControls = false; showingOptions = true }
                }
            }
            .navigationTitle("Explore")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { showingControls = false }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    // MARK: - Chart

    @ViewBuilder private var chartArea: some View {
        if let vizData = csVM.vizData {
            chart(vizData)
        } else {
            ProgressView("Loading cross-section…")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func chart(_ vizData: VizRouteData) -> some View {
        let committed = currentViewport(vizData)
        return ZStack {
            StaticCrossSectionScene(data: vizData, enabledLayers: csVM.effectiveEnabledLayers,
                                    dataVersion: csVM.dataVersion, themeId: csVM.themeId,
                                    renderSize: canvasSize,
                                    highlights: csVM.highlightVisible ? highlights : nil,
                                    distanceRange: committed.distanceRange,
                                    altitudeRange: committed.altitudeRange)
                .equatable()
            CrossSectionCursorOverlay(data: vizData, cursorDistanceNm: cursorDistanceNm, aircraft: aircraft,
                                      distanceRange: committed.distanceRange, altitudeRange: committed.altitudeRange,
                                      cursorAltitudeFt: cursorAltitudeFt)
        }
        .clipped()
        .contentShape(Rectangle())
        .onGeometryChange(for: CGSize.self) { $0.size } action: { canvasSize = $0 }
        .gesture(DragGesture(minimumDistance: 0)
            .onChanged { value in oneFingerChanged(value, base: committed) }
            .onEnded { value in oneFingerEnded(value, base: committed) })
        .simultaneousGesture(SpatialTapGesture(count: 2).onEnded { value in
            doubleTap(at: value.location, viewport: committed)
        })
        // UIKit recognizers attach with `.gesture`; their delegate lets them run
        // alongside SwiftUI's drag and double-tap.
        .gesture(ExplorePinchGesture { phase, scale, centroid in
            handleTwoFinger(.pinch, phase: phase, scale: Double(scale), centroid: centroid, base: committed)
        })
        .gesture(ExploreTwoFingerPanGesture { phase, centroid in
            handleTwoFinger(.pan, phase: phase, scale: 1, centroid: centroid, base: committed)
        })
        .overlay(alignment: .bottom) {
            if committed.distanceZoom > 1.01 || committed.altitudeSpan < committed.maxAltitudeFt - 1 {
                overviewStrip(committed)
            }
        }
        .accessibilityElement()
        .accessibilityIdentifier("exploreCanvas")
        .accessibilityValue(isZoomed ? "zoomed \(Int(committed.distanceZoom.rounded()))x" : "full route")
    }

    /// Where the window sits on the whole route, while zoomed.
    private func overviewStrip(_ vp: CrossSectionViewport) -> some View {
        GeometryReader { geo in
            let w = geo.size.width
            let x0 = CGFloat(vp.distanceRange.lowerBound / vp.maxDistanceNm) * w
            let x1 = CGFloat(vp.distanceRange.upperBound / vp.maxDistanceNm) * w
            ZStack(alignment: .leading) {
                Capsule().fill(Theme.textMuted.opacity(0.25))
                Capsule().fill(Theme.primary.opacity(0.8))
                    .frame(width: max(4, x1 - x0))
                    .offset(x: x0)
            }
        }
        .frame(height: 4)
        .padding(.horizontal, CoordTransform.margins.left)
        .padding(.bottom, 2)
        .allowsHitTesting(false)
        .accessibilityIdentifier("exploreOverview")
    }

    // MARK: - Inspector

    @ViewBuilder private var inspectorPanel: some View {
        if let inspector {
            InspectorListView(header: inspectorHeader, rows: inspectorRows(inspector),
                              cursorAltitudeFt: cursorAltitudeFt)
        } else if inspectorUnavailable, let vizData = csVM.vizData {
            // Older server / pack: the chip readout the page has always shown.
            VStack(spacing: 0) {
                CrossSectionReadoutView(
                    vizData: vizData, scrubDistanceNm: cursorDistanceNm, scrubAltitudeFt: cursorAltitudeFt,
                    onSounding: { showingSkewT = true },
                    currentConditionsOn: csVM.effectiveEnabledLayers["current-conditions"] == true,
                    radarHeightsOn: csVM.effectiveEnabledLayers["observed-radar"] == true)
                Spacer(minLength: 0)
            }
            .background(Theme.surface)
        } else {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity).background(Theme.surface)
        }
    }

    private func inspectorRows(_ rows: InspectorRows) -> [InspectorRow] {
        guard let index = viewModel.activePointIndex else { return [] }
        let window = viewport?.altitudeRange
        return rows.column(pointIndex: index, model: viewModel.selectedModel,
                           enabledLayers: csVM.effectiveEnabledLayers)
            .filter { window.map($0.overlaps(altitudeRange:)) ?? true }
    }

    private var inspectorHeader: String {
        var parts: [String] = []
        if let index = viewModel.activePointIndex,
           let point = inspector?.points.first(where: { $0.pointIndex == index }) ?? routePoint(index) {
            parts.append(point.waypoint ?? "Point \(index)")
            parts.append("\(Int(point.distanceNm.rounded())) nm")
            if let time = point.time, time.count >= 16 {
                let start = time.index(time.startIndex, offsetBy: 11)
                let end = time.index(time.startIndex, offsetBy: 16)
                parts.append("\(time[start..<end])Z")
            }
        } else {
            parts.append("Tap the chart")
        }
        if let alt = cursorAltitudeFt { parts.append(ExploreMath.flightLevelText(alt)) }
        return parts.joined(separator: " · ")
    }

    private func routePoint(_ index: Int) -> InspectorPoint? {
        guard case .loaded(let analyses) = viewModel.routeAnalysesState,
              let rpa = analyses.analyses.first(where: { $0.pointIndex == index }) else { return nil }
        return InspectorPoint(pointIndex: index, distanceNm: rpa.distanceFromOriginNm, time: nil,
                              waypoint: rpa.waypointIcao, terrainFt: 0)
    }

    private var snapshot: SnapshotResponse? {
        if case .loaded(let s) = viewModel.snapshotState { return s }
        return nil
    }

    private func loadInspector() async {
        guard !viewModel.inspectorRequestKey.isEmpty else { return }
        do {
            inspector = try await viewModel.fetchInspectorRows()
            inspectorUnavailable = false
        } catch {
            inspector = nil
            inspectorUnavailable = true
        }
    }

    // MARK: - Viewport + cursor

    private var isZoomed: Bool { !(viewport?.isFullExtent ?? true) }

    /// The committed window, rebuilt when the route or chart height changes
    /// (another model can raise the ceiling).
    private func currentViewport(_ vizData: VizRouteData) -> CrossSectionViewport {
        let fresh = CrossSectionViewport(maxDistanceNm: vizData.totalDistanceNm,
                                         maxAltitudeFt: vizData.flightCeilingFt)
        if let vp = viewport, vp.maxDistanceNm == fresh.maxDistanceNm, vp.maxAltitudeFt == fresh.maxAltitudeFt {
            return vp
        }
        return fresh  // `extentKey` stores it on the next pass
    }

    /// Changes when the full extent does: the stored window is dropped then.
    private var extentKey: String {
        guard let v = csVM.vizData else { return "" }
        return "\(v.totalDistanceNm)|\(v.flightCeilingFt)"
    }

    private func transform(_ vp: CrossSectionViewport) -> CoordTransform {
        CoordTransform(size: canvasSize, maxDistanceNm: vp.maxDistanceNm, maxAltitudeFt: vp.maxAltitudeFt,
                       distanceRange: vp.distanceRange, altitudeRange: vp.altitudeRange)
    }

    private func resetZoom() {
        viewport?.reset()
    }

    private func placeCursor(at location: CGPoint, viewport vp: CrossSectionViewport) {
        guard canvasSize.width > 0 else { return }
        let t = transform(vp)
        let dist = min(max(t.xToDistance(location.x), vp.distanceRange.lowerBound), vp.distanceRange.upperBound)
        let alt = min(max(t.yToAltitude(location.y), vp.altitudeRange.lowerBound), vp.altitudeRange.upperBound)
        cursorDistanceNm = dist
        cursorAltitudeFt = alt
        selectNearestPoint(to: dist)
    }

    private func doubleTap(at location: CGPoint, viewport vp: CrossSectionViewport) {
        guard canvasSize.width > 0 else { return }
        let t = transform(vp)
        var next = vp
        next.toggleZoom(anchorNm: t.xToDistance(location.x), anchorFt: t.yToAltitude(location.y))
        withAnimation(.snappy) { viewport = next }
    }

    private func handleTwoFinger(_ who: ExploreGestureTracker.Owner, phase: ExplorePinchGesture.Phase,
                                 scale: Double, centroid: CGPoint, base: CrossSectionViewport) {
        guard canvasSize.width > 0, tracker.accept(who, phase: phase, centroid: centroid) else { return }
        let plot = transform(base).plotArea
        switch phase {
        case .began:
            // A pinch taking over from a pan starts from where the pan left it.
            // Two fingers take over from a one-finger pan / scrub in progress.
            oneFinger?.cancel()
            oneFinger = nil
            gestureStart = base
            tracker.rebase(centroid: centroid)
        case .changed:
            guard let start = gestureStart else { return }
            viewport = ExploreMath.gestureViewport(start: start, plot: plot,
                                                   startCentroid: tracker.startCentroid,
                                                   centroid: centroid, scale: scale)
        case .ended:
            gestureStart = nil
        }
    }

    /// One finger: undecided until it moves (pan, or scrub at full extent),
    /// holds still for `OneFingerGesture.holdDelay` (scrub), or lifts (tap).
    private func oneFingerChanged(_ value: DragGesture.Value, base: CrossSectionViewport) {
        guard canvasSize.width > 0, !tracker.isActive else { return }
        if oneFinger == nil {
            let g = OneFingerGesture(start: base, location: value.location)
            oneFinger = g
            g.holdTask = Task { @MainActor in
                try? await Task.sleep(for: OneFingerGesture.holdDelay)
                guard !Task.isCancelled, let current = oneFinger, current === g, current.mode == .pending else { return }
                current.mode = .scrub
                UIImpactFeedbackGenerator(style: .light).impactOccurred()
                placeCursor(at: current.location, viewport: viewport ?? base)
            }
        }
        guard let g = oneFinger, g.mode != .cancelled else { return }
        g.location = value.location
        if g.mode == .pending, hypot(value.translation.width, value.translation.height) > OneFingerGesture.slop {
            g.holdTask?.cancel()
            g.mode = g.start.isFullExtent ? .scrub : .pan
        }
        switch g.mode {
        case .pan:
            viewport = ExploreMath.gestureViewport(start: g.start, plot: transform(g.start).plotArea,
                                                   startCentroid: value.startLocation,
                                                   centroid: value.location, scale: 1)
        case .scrub:
            placeCursor(at: value.location, viewport: viewport ?? base)
        case .pending, .cancelled:
            break
        }
    }

    private func oneFingerEnded(_ value: DragGesture.Value, base: CrossSectionViewport) {
        defer {
            oneFinger?.cancel()
            oneFinger = nil
        }
        // Lifted before moving or holding: a tap.
        if let g = oneFinger, g.mode == .pending, !tracker.isActive {
            placeCursor(at: value.location, viewport: viewport ?? base)
        }
    }

    private var routeDistances: [(index: Int, distanceNm: Double)] {
        guard case .loaded(let analyses) = viewModel.routeAnalysesState else { return [] }
        return analyses.analyses.map { ($0.pointIndex, $0.distanceFromOriginNm) }
            .sorted { $0.distanceNm < $1.distanceNm }
    }

    private func selectNearestPoint(to dist: Double) {
        let points = routeDistances
        guard let i = ExploreMath.nearestIndex(points.map(\.distanceNm), to: dist) else { return }
        viewModel.activePointIndex = points[i].index
    }

    private func stepPoint(_ direction: Int) {
        let points = routeDistances
        let from = cursorDistanceNm
            ?? points.first(where: { $0.index == viewModel.activePointIndex })?.distanceNm
            ?? 0
        guard let i = ExploreMath.step(points.map(\.distanceNm), from: from, direction: direction) else { return }
        viewModel.activePointIndex = points[i].index
        cursorDistanceNm = points[i].distanceNm
        viewport?.reveal(distanceNm: points[i].distanceNm)
    }
}

/// State of one single-finger touch in the Explore chart (see the type doc of
/// `CrossSectionExploreView`). A class so the hold timer sees later moves.
@MainActor
final class OneFingerGesture {
    enum Mode { case pending, pan, scrub, cancelled }
    /// Movement that commits to a drag (pan / scrub) rather than a tap or hold.
    static let slop: CGFloat = 10
    /// Hold still this long to scrub the crosshair instead of panning.
    static let holdDelay: Duration = .milliseconds(350)

    let start: CrossSectionViewport
    var location: CGPoint
    var mode: Mode = .pending
    var holdTask: Task<Void, Never>?

    init(start: CrossSectionViewport, location: CGPoint) {
        self.start = start
        self.location = location
    }

    func cancel() {
        holdTask?.cancel()
        mode = .cancelled
    }
}
