import SwiftUI

/// Resolves a server swatch (a colour *scale* + its input) against the active
/// cross-section theme, so a row's square matches the band on the chart (#963).
@MainActor
enum InspectorSwatchResolver {
    static func color(_ swatch: InspectorSwatch?) -> Color? {
        guard let swatch else { return nil }
        let label = swatch.value?.label
        let number = swatch.value?.number
        switch swatch.scale {
        case "cloud_dd":
            return ColorScales.cloudFill(dewpointDepressionC: number, coverage: swatch.coverage ?? "bkn")
        case "nwp_cloud":
            let pct = number ?? swatch.coverage.map(ColorScales.coverageToPct) ?? 50
            return ColorScales.nwpCloudFill(pct: pct)
        case "icing":
            return label.map(ColorScales.icingRiskColor)
        case "sfip":
            return label.map(ColorScales.sfipRiskColor)
        case "cat":
            return label.map(ColorScales.catRiskColor)
        case "convective_tower":
            return label.map(ColorScales.convectiveTowerFill)
        case "convective_wash":
            return label.map(ColorScales.convectiveBgWash)
        case "inversion":
            return number.map { ColorScales.inversionColor.opacity(ColorScales.inversionOpacity($0)) }
        case "line":
            switch label {
            case "freezing-level": return ColorScales.freezingLevelColor
            case "minus-10c": return ColorScales.minus10cColor
            case "minus-20c": return ColorScales.minus20cColor
            case "lcl": return ColorScales.lclColor
            case "lfc": return ColorScales.lfcColor
            case "el": return ColorScales.elColor
            default: return nil
            }
        default:
            // A scale this build does not know (newer server): no swatch,
            // the text still says what it is.
            return nil
        }
    }
}

/// The point inspector (#963): every band in the column under the crosshair,
/// top-down like the chart, with the rows that contain the cursor altitude
/// highlighted and scrolled into view. Rows are the server's
/// (`InspectorRows`); this view only filters and lists them.
struct InspectorListView: View {
    let header: String
    let rows: [InspectorRow]
    let cursorAltitudeFt: Double?
    /// Shown instead of rows while they load or when the server has none.
    var emptyMessage: String = "Nothing drawn in this column."

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(header)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.text)
                .padding(.horizontal, Theme.cardPadding)
                .padding(.vertical, Theme.spacingS)
                .accessibilityIdentifier("exploreInspectorHeader")
            Divider()
            if rows.isEmpty {
                Text(emptyMessage)
                    .font(.caption)
                    .foregroundStyle(Theme.textMuted)
                    .padding(Theme.cardPadding)
                Spacer(minLength: 0)
            } else {
                ScrollViewReader { proxy in
                    List {
                        ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                            InspectorRowView(row: row, highlighted: isHit(row))
                                .id(index)
                                .listRowInsets(EdgeInsets(top: 4, leading: Theme.cardPadding,
                                                          bottom: 4, trailing: Theme.cardPadding))
                                .listRowBackground(isHit(row) ? Theme.primary.opacity(0.12) : Color.clear)
                        }
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .accessibilityIdentifier("exploreInspector")
                    .onChange(of: firstHitIndex) { _, index in
                        guard let index else { return }
                        withAnimation(.easeInOut(duration: 0.2)) { proxy.scrollTo(index, anchor: .center) }
                    }
                }
            }
        }
        .background(Theme.surface)
    }

    private func isHit(_ row: InspectorRow) -> Bool {
        guard let alt = cursorAltitudeFt, row.kind != .column else { return false }
        return row.contains(altitudeFt: alt)
    }

    private var firstHitIndex: Int? {
        rows.firstIndex(where: isHit)
    }
}

private struct InspectorRowView: View {
    let row: InspectorRow
    let highlighted: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: Theme.spacingS) {
            swatch
            VStack(alignment: .leading, spacing: 1) {
                if let group = row.group {
                    Text(group).font(.caption2).foregroundStyle(Theme.textMuted)
                }
                Text(row.text)
                    .font(.caption.monospacedDigit())
                    .fontWeight(highlighted ? .semibold : .regular)
                    .foregroundStyle(Theme.text)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var swatch: some View {
        let color = InspectorSwatchResolver.color(row.swatch)
        if row.kind == .line {
            Capsule().fill(color ?? .clear).frame(width: 12, height: 3)
        } else {
            RoundedRectangle(cornerRadius: 2)
                .fill(color ?? .clear)
                .background(RoundedRectangle(cornerRadius: 2).fill(ColorScales.skyBlue))
                .overlay(RoundedRectangle(cornerRadius: 2).stroke(Theme.border, lineWidth: 0.5))
                .frame(width: 12, height: 12)
                .opacity(color == nil ? 0 : 1)
        }
    }
}
