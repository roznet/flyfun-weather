import SwiftUI

/// Legends of the observed layers, shared by the briefing route map's details
/// sheet and the forecast map's Now mode (#1074).
enum ObservedLegends {

    /// Cell markers are coloured by trend (evolution, not safety); the magenta
    /// arrow is where a core would be in 30 min if its motion continued.
    static var cells: some View {
        HStack(spacing: 6) {
            ForEach(CellsOverlay.trendOrder, id: \.self) { state in
                HStack(spacing: 2) {
                    Circle()
                        .fill(Color(uiColor: CellsOverlay.trendColor(state)))
                        .overlay(Circle().stroke(Color(white: 0.13), lineWidth: 0.5))
                        .frame(width: 7, height: 7)
                    Text(state)
                }
            }
            Text("━").foregroundStyle(Color(uiColor: CellsOverlay.arrowColor))
            Text("30 min")
        }
        .font(.caption2)
        .foregroundStyle(Theme.text)
    }

    /// The server's own ramp, ends labelled (a label per stop is unreadable).
    /// `stops` has at least two entries.
    static func radar(_ status: ObservedImagerySourceStatus, stops: [ObservedLegendStop]) -> some View {
        HStack(spacing: 6) {
            Text(ObservedMapImagery.legendValue(stops[0].value, units: nil))
            HStack(spacing: 0) {
                ForEach(Array(stops.enumerated()), id: \.offset) { _, stop in
                    Rectangle()
                        .fill(Color(uiColor: ObservedMapImagery.color(hex: stop.color) ?? .clear))
                        .frame(width: 12, height: 6)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 2))
            Text(ObservedMapImagery.legendValue(stops[stops.count - 1].value, units: status.units))
        }
        .font(.tabularData(.caption2))
        .foregroundStyle(Theme.text)
    }

    /// One flash, fading over the trail.
    static var lightning: some View {
        HStack(spacing: 6) {
            Image(systemName: "bolt.fill")
                .foregroundStyle(Color(uiColor: ObservedLightning.color))
            Text("one flash, fading over \(Int(ObservedLightning.trailMinutes)) min")
        }
        .font(.caption2)
        .foregroundStyle(Theme.text)
    }
}
