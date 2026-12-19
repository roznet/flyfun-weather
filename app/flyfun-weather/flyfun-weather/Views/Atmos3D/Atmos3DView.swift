import SwiftUI

/// The 3D Synoptic view (#1088), full screen, opened from the forecast map's 3D button or a
/// Synoptic link in 3D mode. The server's step drawn as the web's scene: ground with relief,
/// isobars and H/L, fronts, cloud by cover band, CBs with lightning, wind ribbons, the 0 °C and
/// −10 °C levels, precipitation and airport dots. Layers, legend, presets and the step picker
/// mirror the web panel and the Android screen.
struct Atmos3DView: View {
    let open: Atmos3DOpen
    let onClose: () -> Void
    @State private var viewModel: Atmos3DViewModel
    @State private var controller = A3DSceneController()
    @State private var showLayers = false
    @State private var showLegend = false

    init(repository: any BriefingRepository, open: Atmos3DOpen, onClose: @escaping () -> Void) {
        self.open = open
        self.onClose = onClose
        _viewModel = State(initialValue: Atmos3DViewModel(repository: repository))
    }

    private static let panel = Color(red: 16 / 255, green: 25 / 255, blue: 30 / 255).opacity(0.82)

    var body: some View {
        ZStack {
            A3DSceneRepresentable(
                controller: controller, scene: viewModel.scene, visible: viewModel.visibleLayers,
                wind: viewModel.settings.wind > 0 ? viewModel.wind : nil, seasonal: viewModel.seasonal, reducedMotion: viewModel.reducedMotion,
                token: viewModel.renderToken
            )
            .ignoresSafeArea()

            VStack(spacing: 8) {
                topBar
                notes
                Spacer()
                if let tip = airportTip {
                    Text(tip)
                        .font(.footnote)
                        .foregroundStyle(.white)
                        .padding(8)
                        .background(Self.panel, in: RoundedRectangle(cornerRadius: 6))
                        .accessibilityIdentifier("atmos3dAirportTip")
                }
                routeChip
                stepPicker
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)

            HStack {
                Spacer()
                VStack(spacing: 8) {
                    roundButton("plus", label: "Zoom in") { controller.zoomBy(0.75) }
                    roundButton("minus", label: "Zoom out") { controller.zoomBy(1 / 0.75) }
                }
            }
            .padding(.trailing, 12)

            if viewModel.loading {
                ProgressView().tint(.white).controlSize(.large)
            }
            if let message = viewModel.message {
                Text(message)
                    .foregroundStyle(.white)
                    .padding(16)
                    .background(Self.panel, in: RoundedRectangle(cornerRadius: 8))
                    .padding(24)
                    .accessibilityIdentifier("atmos3dMessage")
            }
        }
        .background(Color(red: 16 / 255, green: 25 / 255, blue: 30 / 255).ignoresSafeArea())
        .preferredColorScheme(.dark)
        .onGeometryChange(for: Double.self) { $0.size.width / max(1, $0.size.height) } action: { viewModel.aspect = $0 }
        .task { viewModel.open(open) }
        // The camera flies to "Route: side" once, when the first step with the route is drawn.
        .onChange(of: viewModel.routeFlyRequest) { flyToRoute() }
        .onDisappear { viewModel.close() }
        .onChange(of: viewModel.step?.hour) { controller.tappedAirport = nil }
        .onChange(of: viewModel.model) { controller.tappedAirport = nil }
        .sheet(isPresented: $showLayers) {
            Atmos3DLayersSheet(
                settings: Binding(get: { viewModel.settings }, set: { viewModel.setSettings($0) }),
                seasonal: viewModel.seasonalDay ? Binding(get: { viewModel.seasonalOn }, set: { viewModel.setSeasonalOn($0) }) : nil
            )
                .presentationDetents([.medium, .large])
        }
        .sheet(isPresented: $showLegend) {
            Atmos3DLegendSheet(viewModel: viewModel, fps: controller.fps)
                .presentationDetents([.medium, .large])
        }
    }

    // MARK: Top bar

    private var topBar: some View {
        HStack(spacing: 6) {
            roundButton("xmark", label: "Close 3D view", action: onClose)
                .accessibilityIdentifier("atmos3dCloseButton")
            VStack(alignment: .leading, spacing: 1) {
                Text("3D Synoptic").font(.subheadline.weight(.semibold)).foregroundStyle(.white)
                HStack(spacing: 4) {
                    modelMenu
                    if let valid = validLabel {
                        Text("· valid \(valid)")
                            .font(.caption2)
                            .foregroundStyle(Color(red: 0.79, green: 0.83, blue: 0.85))
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Menu {
                ForEach(presets, id: \.0) { p in
                    Button(p.0.rawValue) { controller.fly(p.1) }
                }
            } label: {
                roundIcon("video")
            }
            .accessibilityLabel("Camera presets")
            roundButton("square.3.layers.3d", label: "Layers") { showLayers = true }
                .accessibilityIdentifier("atmos3dLayersButton")
            roundButton("info.circle", label: "What each mark is") { showLegend = true }
        }
    }

    /// ECMWF / ICON-EU (#1096): switching keeps the valid time on screen.
    /// Hand-kept in step with Android `ModelMenu` in Atmos3DScreen.kt (chip, menu, valid-time fallback).
    private var modelMenu: some View {
        Menu {
            Picker("Model", selection: Binding(get: { viewModel.model }, set: { _ = viewModel.selectModel($0) })) {
                ForEach(Atmos3DViewModel.models, id: \.self) { Text(Atmos3DViewModel.modelLabel($0)).tag($0) }
            }
        } label: {
            HStack(spacing: 2) {
                Text(Atmos3DViewModel.modelLabel(viewModel.drawnModel))
                Image(systemName: "chevron.down").imageScale(.small)
            }
            .font(.caption2.weight(.semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Color.white.opacity(0.14), in: Capsule())
        }
        .disabled(viewModel.validMs == nil)
        .accessibilityLabel("Model, \(Atmos3DViewModel.modelLabel(viewModel.drawnModel))")
        .accessibilityIdentifier("atmos3dModelMenu")
    }

    /// The drawn step's valid time, or the kept one while the model has no step there.
    private var validLabel: String? {
        if let h = viewModel.stepData?.header { return A3DLegend.fmtUtc(h.valid) }
        return viewModel.validMs.map { A3DLegend.fmtUtc(A3DTime.iso($0)) }
    }

    @ViewBuilder private var notes: some View {
        if let h = viewModel.stepData?.header {
            let n = A3DLegend.notes(h, airportSlot: viewModel.airportSlot)
            if !n.isEmpty {
                Text(n.joined(separator: " "))
                    .font(.caption2)
                    .foregroundStyle(Color(red: 0.91, green: 0.93, blue: 0.95))
                    .padding(8)
                    .background(Self.panel, in: RoundedRectangle(cornerRadius: 8))
            }
        }
    }

    private var presets: [(A3DPreset, A3DOrbit)] {
        a3dPresets(viewModel.stepData, current: controller.orbit, routeFrame: viewModel.scene?.routeFrame,
                   aspect: controller.aspect ?? viewModel.aspect)
    }

    private func flyToRoute() {
        if let side = presets.first(where: { $0.0 == .routeSide }) { controller.fly(side.1) }
    }

    // MARK: Route chip (#1089)

    /// "ZZAA → ZZBB · scene 09:00Z · aircraft at +0:40 ×", or the reason there is no path.
    @ViewBuilder private var routeChip: some View {
        if let text = viewModel.routeChipText {
            HStack(spacing: 8) {
                if let r = viewModel.route {
                    Text("\(r.origin ?? "?") → \(r.destination ?? "?")")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Color(red: 1, green: 0.76, blue: 0.1))
                }
                Text(text)
                    .font(.caption)
                    .foregroundStyle(.white)
                    .lineLimit(2)
                Button { viewModel.clearRoute() } label: {
                    Image(systemName: "xmark").font(.caption.weight(.semibold)).foregroundStyle(.white).frame(width: 24, height: 24)
                }
                .accessibilityLabel("Remove the route")
                .accessibilityIdentifier("atmos3dRouteClear")
            }
            .padding(.leading, 10)
            .padding(.trailing, 4)
            .padding(.vertical, 4)
            .background(Self.panel, in: RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color(red: 0.54, green: 0.42, blue: 0.07), lineWidth: 1))
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("atmos3dRouteChip")
        }
    }

    private var airportTip: String? {
        guard let i = controller.tappedAirport, let sc = viewModel.scene, sc.airports.indices.contains(i) else { return nil }
        return A3DLegend.airportTip(sc.airports[i], borrowedHour: viewModel.airportBorrowedHour)
    }

    // MARK: Step picker

    @ViewBuilder private var stepPicker: some View {
        let steps = viewModel.pickerSteps
        if !steps.isEmpty {
            let idx = steps.firstIndex { $0.hour == viewModel.step?.hour } ?? -1
            HStack(spacing: 4) {
                Button { viewModel.stepBy(-1) } label: {
                    Image(systemName: "chevron.left").frame(width: 36, height: 36)
                }
                .disabled(idx <= 0)
                .accessibilityLabel("Earlier step")
                Menu {
                    ForEach(steps, id: \.hour) { s in
                        Button("\(A3DLegend.fmtUtc(s.valid)) (+\(s.hour) h)") { viewModel.selectStep(s) }
                    }
                } label: {
                    Text(viewModel.step.map { "\(A3DLegend.fmtUtc($0.valid)) (+\($0.hour) h)" } ?? "")
                        .font(.subheadline.weight(.semibold))
                        .monospacedDigit()
                        .foregroundStyle(.white)
                }
                .accessibilityIdentifier("atmos3dStepLabel")
                Button { viewModel.stepBy(1) } label: {
                    Image(systemName: "chevron.right").frame(width: 36, height: 36)
                }
                .disabled(idx < 0 || idx >= steps.count - 1)
                .accessibilityLabel("Later step")
            }
            .tint(.white)
            .padding(.horizontal, 6)
            .background(Self.panel, in: Capsule())
        }
    }

    // MARK: Buttons

    private func roundIcon(_ systemImage: String) -> some View {
        Image(systemName: systemImage)
            .font(.headline)
            .foregroundStyle(.white)
            .frame(width: 40, height: 40)
            .background(Self.panel, in: Circle())
    }

    private func roundButton(_ systemImage: String, label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { roundIcon(systemImage) }
            .accessibilityLabel(label)
    }
}

/// Layer switches and choices (web panel): same names, same order, same defaults.
struct Atmos3DLayersSheet: View {
    @Binding var settings: A3DSettings
    /// The seasonal visitor's switch (#1111), only on the steps it flies on.
    var seasonal: Binding<Bool>? = nil

    var body: some View {
        NavigationStack {
            Form {
                Section("Layers") {
                    ForEach(A3DLayer.allCases, id: \.self) { l in
                        Toggle(l.label, isOn: Binding(get: { settings.on(l) }, set: { _ in settings = settings.toggled(l) }))
                    }
                    if let seasonal {
                        Toggle("🎅", isOn: seasonal).accessibilityLabel("Seasonal visitor")
                    }
                }
                Section {
                    Picker("Wind", selection: $settings.wind) {
                        ForEach(A3DSettings.windChoices, id: \.self) { Text(A3DSettings.windLabel($0)).tag($0) }
                    }
                    Picker("Cloud from", selection: $settings.cloudMin) {
                        ForEach(A3DSettings.cloudChoices, id: \.self) { Text("≥ \($0) %").tag($0) }
                    }
                    Picker("Vertical", selection: $settings.vex) {
                        ForEach(A3DSettings.vexChoices, id: \.self) { Text("×\($0)").tag($0) }
                    }
                }
            }
            .navigationTitle("3D layers")
            .navigationBarTitleDisplayMode(.inline)
        }
    }
}

/// Run details and one line per mark stating the rule that drew it (web legend).
struct Atmos3DLegendSheet: View {
    let viewModel: Atmos3DViewModel
    let fps: Int?

    var body: some View {
        NavigationStack {
            List {
                if let h = viewModel.stepData?.header {
                    Section("Run details") {
                        ForEach(A3DLegend.runDetails(
                            h, settings: viewModel.settings, puffs: viewModel.scene?.puffCount ?? 0,
                            airportCount: viewModel.airportCount, airportNote: viewModel.airportNote,
                            airportSlot: viewModel.airportSlot, fps: fps
                        ), id: \.self) { Text($0).font(.footnote) }
                    }
                }
                Section("What each mark is") {
                    ForEach(A3DLegend.items(viewModel.stepData?.header, viewModel.settings, model: viewModel.model)
                        + (viewModel.seasonalDay ? [A3DLegend.seasonalItem(model: viewModel.drawnModel)] : [])) { item in
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 4) {
                                ForEach(Array(item.swatches.enumerated()), id: \.offset) { _, hex in
                                    RoundedRectangle(cornerRadius: 2)
                                        .fill(Color(red: Double((hex >> 16) & 255) / 255, green: Double((hex >> 8) & 255) / 255,
                                                    blue: Double(hex & 255) / 255))
                                        .frame(width: 14, height: 10)
                                }
                                Text(item.title).font(.subheadline.weight(.semibold))
                            }
                            Text(item.text).font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                }
                Section("Moving around") {
                    Text("Drag to turn, two fingers to move and pinch to zoom; double tap flies in. Tap an airport dot for its ceiling and visibility.")
                        .font(.footnote)
                }
            }
            .navigationTitle("3D Synoptic")
            .navigationBarTitleDisplayMode(.inline)
        }
    }
}
