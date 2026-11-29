import SwiftUI

/// Compare mode's controls (#1044, option B): the legend, the family chips as a
/// pick-one (each naming its method, `Icing · SFIP`), and the model chips.
///
/// The same rule as the single-model layer bar (#605): nothing a pilot flips to
/// compare ever covers the chart. A tap on a family changes the chart in place;
/// press and hold opens that family's methods in a row below the chips.
struct CompareBarView: View {
    enum Style {
        /// iPhone portrait and iPad: wrapping chips, the methods row, the model row.
        case full
        /// iPhone landscape: one scrolling row, no methods row, no model row
        /// (those live in portrait and the options sheet).
        case strip
    }

    @Bindable var compare: CompareModeModel
    let availableModels: [String]
    let gradedMethods: [LayerGroup: String]
    var style: Style = .full
    @Binding var openFamily: LayerFamily?

    var body: some View {
        switch style {
        case .full:
            VStack(alignment: .leading, spacing: Theme.spacingS) {
                CompareLegend(layer: compare.layer)
                FlowLayout(spacing: 6) { familyChips(allowsDetail: true) }
                if let family = openFamily {
                    methodRow(family)
                }
                modelRow
            }
            .accessibilityElement(children: .contain)
            .accessibilityIdentifier("compareBar")
        case .strip:
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    familyChips(allowsDetail: false)
                    CompareLegend(layer: compare.layer, compact: true)
                }
            }
            .accessibilityIdentifier("compareBar")
        }
    }

    // MARK: Family chips (pick-one)

    @ViewBuilder private func familyChips(allowsDetail: Bool) -> some View {
        ForEach(CompareLayers.families) { family in
            familyChip(family, allowsDetail: allowsDetail)
        }
    }

    private func familyChip(_ family: LayerFamily, allowsDetail: Bool) -> some View {
        let selected = compare.layer.family == family
        let open = openFamily == family
        return HStack(spacing: 5) {
            Circle()
                .strokeBorder(selected ? Theme.primary : Theme.textMuted, lineWidth: 1.5)
                .background(Circle().fill(selected ? Theme.primary : .clear).padding(2.5))
                .frame(width: 11, height: 11)
            Text(family.label)
            if selected {
                Text("· \(compare.layer.method)").foregroundStyle(Theme.primary)
            }
        }
        .font(.caption.weight(selected ? .semibold : .regular))
        .foregroundStyle(selected ? Theme.text : Theme.textMuted)
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(selected ? Theme.primary.opacity(0.12) : Theme.surface, in: Capsule())
        .overlay(Capsule().stroke(open ? Theme.primary : (selected ? Theme.primary.opacity(0.6) : Theme.border),
                                  lineWidth: open ? 1.5 : 1))
        .contentShape(Capsule())
        .onTapGesture {
            compare.selectFamily(family, gradedMethods: gradedMethods)
            if openFamily != nil, openFamily != family { openFamily = nil }
        }
        .modifier(CompareHoldToOpen(enabled: allowsDetail) {
            compare.selectFamily(family, gradedMethods: gradedMethods)
            withAnimation(.snappy(duration: 0.2)) { openFamily = open ? nil : family }
        })
        .sensoryFeedback(.selection, trigger: selected)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? AccessibilityTraits([.isButton, .isSelected]) : AccessibilityTraits.isButton)
        .accessibilityLabel(selected ? "\(family.label), \(compare.layer.method)" : family.label)
        .accessibilityHint("Compares \(family.label.lowercased()) across the models")
        .accessibilityAction(named: "Choose method") {
            if allowsDetail { openFamily = family }
        }
        .accessibilityIdentifier("compareFamily-\(family.rawValue)")
    }

    // MARK: Methods row (pick-one)

    private func methodRow(_ family: LayerFamily) -> some View {
        HStack(spacing: Theme.spacingS) {
            Text(family.label).font(.caption.weight(.semibold)).foregroundStyle(Theme.text)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(CompareLayers.layers(in: family)) { layer in
                        let on = compare.layerId == layer.id
                        Button {
                            compare.selectLayer(layer.id)
                        } label: {
                            Text(layer.method)
                                .font(.caption.weight(on ? .semibold : .regular))
                                .foregroundStyle(on ? Color.white : Theme.text)
                                .padding(.horizontal, 10).padding(.vertical, 5)
                                .background(on ? Theme.primary : Theme.surface, in: Capsule())
                                .overlay(Capsule().stroke(on ? Theme.primary : Theme.border, lineWidth: 1))
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(on ? AccessibilityTraits.isSelected : AccessibilityTraits())
                        .accessibilityIdentifier("compareMethod-\(layer.id)")
                    }
                }
            }
            Button {
                withAnimation(.snappy(duration: 0.2)) { openFamily = nil }
            } label: {
                Image(systemName: "xmark.circle.fill").foregroundStyle(Theme.textMuted)
            }
            .buttonStyle(.borderless)
            .accessibilityLabel("Close \(family.label.lowercased()) methods")
        }
    }

    // MARK: Models row

    private var modelRow: some View {
        HStack(spacing: 6) {
            Text("MODELS")
                .font(.caption2.weight(.semibold))
                .tracking(0.6)
                .foregroundStyle(Theme.textMuted)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(availableModels, id: \.self) { model in
                        modelChip(model)
                    }
                }
            }
        }
    }

    private func modelChip(_ model: String) -> some View {
        let on = compare.includedModels(from: availableModels).contains(model)
        let locked = on && !compare.canExclude(model, available: availableModels)
        return Button {
            compare.toggleModel(model, available: availableModels)
        } label: {
            HStack(spacing: 3) {
                Image(systemName: on ? "checkmark" : "plus").font(.caption2.weight(.bold))
                Text(model.shortModelName)
            }
            .font(.caption.weight(on ? .semibold : .regular))
            .foregroundStyle(on ? Theme.text : Theme.textMuted)
            .padding(.horizontal, 9).padding(.vertical, 5)
            .background(on ? Theme.primary.opacity(0.12) : Theme.surface, in: Capsule())
            .overlay(Capsule().stroke(on ? Theme.primary.opacity(0.6) : Theme.border, lineWidth: 1))
            .opacity(locked ? 0.7 : 1)
        }
        .buttonStyle(.plain)
        .accessibilityValue(on ? "Included" : "Not included")
        .accessibilityHint(locked ? "At least two models stay in the comparison" : "")
        .accessibilityIdentifier("compareModel-\(model)")
    }
}

/// Press-and-hold to open a family's methods row; attached only where the row
/// can open, so a hold in landscape is not silently swallowed.
private struct CompareHoldToOpen: ViewModifier {
    let enabled: Bool
    let action: () -> Void

    func body(content: Content) -> some View {
        if enabled {
            content.onLongPressGesture(minimumDuration: 0.35, perform: action)
        } else {
            content
        }
    }
}

/// The key to the textures, worded for the layer shown: bands read all / most
/// / one (plus the icing worst-case outline); level lines read range + mean.
struct CompareLegend: View {
    let layer: CompareLayer
    var compact = false

    var body: some View {
        HStack(spacing: compact ? 6 : 10) {
            switch layer.kind {
            case .line:
                swatch(.range, "range")
                swatch(.mean, "mean")
            case .band:
                if CompareLayers.texture(for: layer.id) == .opacity {
                    swatch(.opacity(0.85), "all")
                    swatch(.opacity(0.48), "most")
                    swatch(.opacity(0.18), "one")
                } else {
                    swatch(.solid, "all")
                    swatch(.stripes, "most")
                    swatch(CompareLayers.texture(for: layer.id) == .dots ? .dots : .hatch, compact ? "one" : "one or few")
                    if layer.family == .icing { swatch(.worst, "worst case") }
                }
            }
        }
        .font(.caption2)
        .foregroundStyle(Theme.textMuted)
        .fixedSize()
        .accessibilityElement(children: .combine)
        .accessibilityLabel(layer.kind == .line
            ? "Band: range across the models. Line: their mean."
            : "Solid: all models agree. Stripes: most. Light texture: one or a few.")
    }

    enum Swatch { case solid, stripes, hatch, dots, worst, range, mean, opacity(Double) }

    private func swatch(_ kind: Swatch, _ label: String) -> some View {
        HStack(spacing: 3) {
            Canvas { ctx, size in
                let rect = CGRect(origin: .zero, size: size)
                let ink = Theme.textMuted
                switch kind {
                case .solid:
                    ctx.fill(Path(roundedRect: rect, cornerRadius: 2), with: .color(ink))
                case .opacity(let a):
                    ctx.fill(Path(roundedRect: rect, cornerRadius: 2), with: .color(ink.opacity(a)))
                case .stripes, .hatch:
                    var clipped = ctx
                    clipped.clip(to: Path(roundedRect: rect, cornerRadius: 2))
                    var p = Path()
                    var c: CGFloat = -size.height
                    while c < size.width + size.height {
                        p.move(to: CGPoint(x: c, y: size.height))
                        p.addLine(to: CGPoint(x: c + size.height, y: 0))
                        c += 5
                    }
                    clipped.stroke(p, with: .color(ink), lineWidth: kind.isStripes ? 2.4 : 1)
                    ctx.stroke(Path(roundedRect: rect, cornerRadius: 2), with: .color(ink.opacity(0.5)), lineWidth: 0.5)
                case .dots:
                    var p = Path()
                    var y: CGFloat = 2
                    while y < size.height {
                        var x: CGFloat = 2
                        while x < size.width {
                            p.addEllipse(in: CGRect(x: x - 1, y: y - 1, width: 2, height: 2))
                            x += 4
                        }
                        y += 4
                    }
                    ctx.fill(p, with: .color(ink))
                    ctx.stroke(Path(roundedRect: rect, cornerRadius: 2), with: .color(ink.opacity(0.5)), lineWidth: 0.5)
                case .worst:
                    ctx.stroke(Path(rect.insetBy(dx: 0.75, dy: 0.75)), with: .color(ink),
                               style: StrokeStyle(lineWidth: 1.4, dash: [3, 2]))
                case .range:
                    ctx.fill(Path(roundedRect: rect, cornerRadius: 2), with: .color(ink.opacity(0.25)))
                case .mean:
                    var p = Path()
                    p.move(to: CGPoint(x: 0, y: size.height / 2))
                    p.addLine(to: CGPoint(x: size.width, y: size.height / 2))
                    ctx.stroke(p, with: .color(ink), lineWidth: 2)
                }
            }
            .frame(width: 16, height: 9)
            Text(label)
        }
    }
}

private extension CompareLegend.Swatch {
    var isStripes: Bool {
        if case .stripes = self { return true }
        return false
    }
}
