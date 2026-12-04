import RZSkewT
import SwiftUI

/// Full-screen Skew-T (#963 phase 3): the sounding of the shared active point,
/// zoomable, with an inspector listing every side-panel variable at the
/// cursor level.
///
/// Zoom narrows pressure and temperature together around the cursor level
/// (`SkewTWindow`), re-fitted with RZSkewT's `SkewTTransform.fit` so the
/// isotherms stay at 45° at any zoom; nothing in RZSkewT changes (it already
/// renders any `pBottom/pTop/tMin/tMax`). Pinch zooms (1–4×), double-tap
/// toggles 2× / full. The cursor is linked to the cross-section: entering
/// puts it at the cross-section crosshair's altitude, moving it here moves
/// that altitude, so toggling back keeps point and level.
struct SkewTExploreView: View {
    let viewModel: BriefingViewModel
    @Binding var cursorAltitudeFt: Double?
    /// False in phone landscape: the plot takes the screen; the level readout
    /// shrinks to one line over it.
    var showsInspector: Bool = true

    @State private var response: SoundingProfileResponse?
    @State private var profile: SoundingProfile?
    @State private var groups: [SkewTVarGroup] = []
    @State private var extent: ClosedRange<Double>?
    @State private var loadError: Error?
    @State private var selectedPressureHPa: Double?
    @State private var zoom: Double = 1
    @State private var pinchBase: Double?
    @State private var zoomCentreHPa: Double = 700

    private let margins = SkewTConfiguration.Margins(left: 36, right: 40, top: 16, bottom: 22)
    private var baseConfig: SkewTConfiguration {
        SkewTConfiguration(pBottom: SkewTWindow.fullBottom, pTop: SkewTWindow.fullTop,
                           tMin: -60, tMax: 40, margins: margins, showWindBarbs: false)
    }

    private var pointIndex: Int? { viewModel.activePointIndex }

    var body: some View {
        GeometryReader { geo in
            let wide = geo.size.width > geo.size.height * 1.2
            Group {
                if let profile {
                    if showsInspector && wide {
                        HStack(spacing: 0) {
                            plot(profile)
                            Divider()
                            levelInspector.frame(width: min(320, geo.size.width * 0.38))
                        }
                    } else if showsInspector {
                        VStack(spacing: 0) {
                            plot(profile).frame(height: geo.size.height * 0.58)
                            Divider()
                            levelInspector
                        }
                    } else {
                        plot(profile)
                            .overlay(alignment: .bottomTrailing) { compactReadout }
                    }
                } else if let loadError {
                    ContentUnavailableView("Sounding Unavailable", systemImage: "chart.dots.scatter",
                                           description: Text(loadError.localizedDescription))
                } else {
                    ProgressView("Loading sounding…").frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
        }
        .task(id: "\(pointIndex ?? -1)#\(viewModel.selectedModel)") { await load() }
        .onChange(of: selectedPressureHPa) { _, p in
            guard let p, let level = nearestLevel(p) else { return }
            if let alt = level.altitudeFt { cursorAltitudeFt = alt }
        }
        .accessibilityIdentifier("exploreSkewT")
    }

    // MARK: Plot

    private func plot(_ profile: SoundingProfile) -> some View {
        GeometryReader { geo in
            let available = CGSize(width: max(1, geo.size.width - margins.left - margins.right),
                                   height: max(1, geo.size.height - margins.top - margins.bottom))
            let cfg = windowConfig(available: available)
            SkewTView(profile: profile, config: cfg.config, selectedPressureHPa: $selectedPressureHPa)
                .frame(width: cfg.plotSize.width + margins.left + margins.right,
                       height: cfg.plotSize.height + margins.top + margins.bottom)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .contentShape(Rectangle())
        .simultaneousGesture(MagnifyGesture()
            .onChanged { value in
                if pinchBase == nil {
                    pinchBase = zoom
                    zoomCentreHPa = selectedPressureHPa ?? zoomCentreHPa
                }
                zoom = min(max((pinchBase ?? 1) * value.magnification, 1), SkewTWindow.maxZoom)
            }
            .onEnded { _ in pinchBase = nil })
        .simultaneousGesture(TapGesture(count: 2).onEnded {
            zoomCentreHPa = selectedPressureHPa ?? zoomCentreHPa
            withAnimation(.snappy) { zoom = zoom > 1.01 ? 1 : 2 }
        })
        .overlay(alignment: .topTrailing) {
            if zoom > 1.01 {
                Text(String(format: "%.1f×", zoom))
                    .font(.caption2.monospacedDigit())
                    .padding(4)
                    .background(.ultraThinMaterial, in: Capsule())
                    .padding(6)
            }
        }
    }

    /// The fitted config for the current zoom; at 1× exactly the page's
    /// #962 fit (window centred on the sounding's own extent).
    private func windowConfig(available: CGSize) -> (config: SkewTConfiguration, plotSize: CGSize) {
        let base = baseConfig
        guard zoom > 1.01 else {
            let fit = SkewTTransform.fit(availableSize: available, extent: extent, config: base)
            return (SkewTConfiguration(pBottom: base.pBottom, pTop: base.pTop, tMin: fit.tMin, tMax: fit.tMax,
                                       margins: margins, showWindBarbs: false), fit.plotSize)
        }
        let centreT = nearestLevel(zoomCentreHPa)?.temperatureC ?? 0
        let window = SkewTWindow.make(zoom: zoom, centreHPa: zoomCentreHPa, centreTempC: centreT,
                                      fullShiftDeg: SkewTTransform.skewShiftDeg)
        let wide = SkewTConfiguration(pBottom: window.pBottom, pTop: window.pTop,
                                      tMin: base.tMin - 40, tMax: base.tMax + 20,
                                      margins: margins, showWindBarbs: false)
        let fit = SkewTTransform.fit(availableSize: available,
                                     extent: window.skewedCentre...window.skewedCentre,
                                     config: wide, shiftDeg: window.shiftDeg, paddingDeg: 0)
        return (SkewTConfiguration(pBottom: window.pBottom, pTop: window.pTop, tMin: fit.tMin, tMax: fit.tMax,
                                   margins: margins, showWindBarbs: false), fit.plotSize)
    }

    // MARK: Inspector

    private var levelInspector: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(levelHeader)
                .font(.subheadline.weight(.semibold))
                .padding(.horizontal, Theme.cardPadding)
                .padding(.vertical, Theme.spacingS)
                .accessibilityIdentifier("exploreSkewTHeader")
            Divider()
            List {
                ForEach(levelRows, id: \.label) { row in
                    HStack(alignment: .firstTextBaseline, spacing: Theme.spacingS) {
                        Circle().fill(row.color ?? .clear).frame(width: 8, height: 8)
                        Text(row.label).font(.caption).foregroundStyle(Theme.textMuted)
                        Spacer(minLength: Theme.spacingS)
                        Text(row.value).font(.caption.monospacedDigit()).foregroundStyle(Theme.text)
                    }
                    .listRowBackground(Color.clear)
                }
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .accessibilityIdentifier("exploreSkewTInspector")
        }
        .background(Theme.surface)
    }

    private var compactReadout: some View {
        Text(levelHeader)
            .font(.caption.monospacedDigit())
            .padding(6)
            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 6))
            .padding(8)
    }

    private var levelHeader: String {
        guard let level = selectedLevel else { return "Drag on the sounding to read a level" }
        var parts = ["\(Int(level.pressureHPa.rounded())) hPa"]
        if let alt = level.altitudeFt { parts.append(ExploreMath.flightLevelText(alt)) }
        if let r = response {
            parts.append(r.waypointIcao ?? "\(Int(r.distanceFromOriginNm.rounded())) nm")
        }
        return parts.joined(separator: " · ")
    }

    private struct LevelRow { let label: String; let value: String; let color: Color? }

    /// T / Td / wind, then every side-panel variable with a value at this
    /// level, in the catalog's order. Values are read off the server's
    /// sounding (the same closures the side panel plots), never re-derived.
    private var levelRows: [LevelRow] {
        guard let level = selectedLevel else { return [] }
        var rows = [LevelRow(label: "Temperature", value: String(format: "%.1f °C", level.temperatureC), color: .red)]
        if let td = level.dewpointC {
            rows.append(LevelRow(label: "Dewpoint", value: String(format: "%.1f °C", td), color: .green))
        }
        if let ws = level.windSpeedKt, let wd = level.windDirectionDeg {
            rows.append(LevelRow(label: "Wind", value: String(format: "%03.0f° / %.0f kt", wd, ws), color: nil))
        }
        for group in groups {
            for v in group.variables {
                let primary = v.value(level)
                let secondary = v.secondaryValue?(level)
                guard primary != nil || secondary != nil else { continue }
                let unit = v.unit.isEmpty ? "" : " \(v.unit)"
                var text = primary.map { Self.format($0) + unit } ?? "—"
                if let secondary { text += " · XW \(Self.format(secondary))\(unit)" }
                rows.append(LevelRow(label: v.label, value: text, color: v.color))
            }
        }
        return rows
    }

    private static func format(_ v: Double) -> String {
        abs(v) >= 100 ? String(format: "%.0f", v) : String(format: "%.1f", v)
    }

    // MARK: Data

    private var selectedLevel: SoundingLevel? {
        selectedPressureHPa.flatMap(nearestLevel)
    }

    private func nearestLevel(_ p: Double) -> SoundingLevel? {
        profile?.levels.min { abs($0.pressureHPa - p) < abs($1.pressureHPa - p) }
    }

    private func load() async {
        guard let index = pointIndex else { return }
        do {
            let r = try await viewModel.fetchSoundingProfile(pointIndex: index)
            let p = r.toSoundingProfile()
            response = r
            profile = p
            loadError = nil
            extent = SkewTDetailView.skewedExtent(p, config: baseConfig)
            let track: Double? = {
                if case .loaded(let analyses) = viewModel.routeAnalysesState {
                    return analyses.analyses.first { $0.pointIndex == index }?.trackDeg
                }
                return nil
            }()
            groups = SkewTVariableCatalog.grouped(for: r, levels: p.levels, trackDeg: track)
            // Linked cursor: start at the cross-section crosshair's altitude.
            if let alt = cursorAltitudeFt,
               let pressure = SoundingProfileResponse.pressure(atAltitudeFt: alt, levels: r.levels) {
                selectedPressureHPa = pressure
                zoomCentreHPa = pressure
            }
        } catch is CancellationError {
            return
        } catch let apiError as APIError where apiError.isCancellation {
            return
        } catch {
            loadError = error
        }
    }
}
