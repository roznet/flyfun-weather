import SwiftUI

/// Observed radar heights from the single-site volume scans (#1093) — group
/// `conditions`, default OFF.
///
/// SYNC — port of web/ts/visualization/cross-section/layers/observed-radar.ts.
///
/// The server samples the nearby radars' tilts along the route and ships a
/// distance × altitude grid; this layer only draws it. Three states, never
/// two: an echo cell in the VIP colours of `ObservedSurfaceLayer.echoColor`,
/// a clear cell left empty, a not-seen cell (no beam there) as a light grey
/// wash with a sparse hatch, never as clear air. The 18 dBZ echo top is a
/// dashed line and the 45 dBZ core top a solid one; a caret marks a top with
/// nothing seen above it. An echo top is never a cloud top.
struct ObservedRadarLayer: CrossSectionLayerProtocol {
    let id = "observed-radar"
    let name = "Observed radar heights"
    let group: LayerGroup = .conditions

    /// Weakest echo drawn (web `RADAR_DRAW_MIN_DBZ`).
    static let drawMinDbz = 10
    private static let staleAfterMin: Double = 15
    private static let echoAlpha: Double = 0.7
    private static let staleAlpha: Double = 0.35
    private static let notSeenAlpha: Double = 0.1
    private static let caretPx: CGFloat = 4
    private static let echoTopColor = Color(red: 0.216, green: 0.255, blue: 0.318)  // #374151
    private static let coreTopColor = Color(red: 0.616, green: 0.090, blue: 0.302)  // #9d174d

    func render(context: inout GraphicsContext, transform: CoordTransform, data: VizRouteData) {
        guard let observed = data.observed, let profile = observed.radarProfile else { return }
        drawCells(profile, context: &context, transform: transform)
        drawTopLine(profile, tops: profile.echoTopFt, capped: profile.echoTopCapped,
                    color: Self.echoTopColor, dash: [5, 3], context: &context, transform: transform)
        drawTopLine(profile, tops: profile.coreTopFt, capped: profile.coreTopCapped,
                    color: Self.coreTopColor, dash: [], context: &context, transform: transform)

        // Below the cloud-top and surface badges when those layers have frames.
        let row = (observed.cloudTops != nil ? 1 : 0)
            + (observed.reflectivity != nil || observed.lightning != nil ? 1 : 0)
        ObservedBadge.draw(
            &context, transform: transform,
            text: ObservedBadge.ageText(profile.validTime, profile.ageMinutes, "Radar volumes"),
            row: row
        )
    }

    static func columnEdges(_ profile: VizRadarProfile, _ i: Int) -> (Double, Double) {
        let d = profile.distancesNm
        let half = d.count > 1 ? (d[1] - d[0]) / 2 : 0.5
        let left = i > 0 ? (d[i - 1] + d[i]) / 2 : d[i] - half
        let right = i < d.count - 1 ? (d[i] + d[i + 1]) / 2 : d[i] + (i > 0 ? (d[i] - d[i - 1]) / 2 : half)
        return (left, right)
    }

    private func drawCells(_ profile: VizRadarProfile, context: inout GraphicsContext, transform: CoordTransform) {
        let noCoverage = CrossSectionTheme.active.observed.noCoverageColor
        var notSeen = Path()
        for (i, col) in profile.cells.enumerated() {
            let (d0, d1) = Self.columnEdges(profile, i)
            let x0 = transform.distanceToX(d0)
            let width = max(1, transform.distanceToX(d1) - x0 + 0.5)
            let stale = (profile.columnAgeMinutes[safe: i] ?? nil).map { $0 > Self.staleAfterMin } ?? false
            let alpha = stale ? Self.staleAlpha : Self.echoAlpha
            var r = 0
            while r < col.count {
                let code = col[r]
                var end = r + 1
                while end < col.count && col[end] == code { end += 1 }
                let yTop = transform.altitudeToY(Double(end) * profile.altStepFt)
                let yBottom = transform.altitudeToY(Double(r) * profile.altStepFt)
                let rect = CGRect(x: x0, y: yTop, width: width, height: yBottom - yTop)
                if code == ObservedRadarProfile.radarNotSeen {
                    notSeen.addRect(rect)
                } else if code >= Self.drawMinDbz {
                    context.fill(Path(rect), with: .color(ObservedSurfaceLayer.echoColor(Double(code)).opacity(alpha)))
                }
                r = end
            }
        }
        guard !notSeen.isEmpty else { return }
        context.fill(notSeen, with: .color(noCoverage.opacity(Self.notSeenAlpha)))
        // Sparse diagonal hatch clipped to the not-seen cells, so the wash
        // cannot read as a light echo or as clear air.
        var hatchContext = context
        hatchContext.clip(to: notSeen)
        let area = transform.plotArea
        var hatch = Path()
        var x = area.left - area.height
        while x < area.left + area.width {
            hatch.move(to: CGPoint(x: x, y: area.top + area.height))
            hatch.addLine(to: CGPoint(x: x + area.height, y: area.top))
            x += 14
        }
        hatchContext.stroke(hatch, with: .color(noCoverage.opacity(0.35)), lineWidth: 1)
    }

    private func drawTopLine(
        _ profile: VizRadarProfile, tops: [Int?], capped: [Bool], color: Color, dash: [CGFloat],
        context: inout GraphicsContext, transform: CoordTransform
    ) {
        var line = Path()
        var drawing = false
        for (i, top) in tops.enumerated() {
            guard let top else { drawing = false; continue }
            let (d0, d1) = Self.columnEdges(profile, i)
            let y = transform.altitudeToY(Double(top))
            let p0 = CGPoint(x: transform.distanceToX(d0), y: y)
            if drawing { line.addLine(to: p0) } else { line.move(to: p0) }
            line.addLine(to: CGPoint(x: transform.distanceToX(d1), y: y))
            drawing = true
        }
        context.stroke(line, with: .color(color), style: StrokeStyle(lineWidth: 1.6, dash: dash))

        // One caret per run of capped columns, at its highest top.
        var carets = Path()
        var i = 0
        while i < tops.count {
            guard let first = tops[i], capped[safe: i] == true else { i += 1; continue }
            var end = i
            var peak = i
            var peakTop = first
            while end + 1 < tops.count, let next = tops[end + 1], capped[safe: end + 1] == true {
                end += 1
                if next > peakTop { peak = end; peakTop = next }
            }
            let x = transform.distanceToX(profile.distancesNm[peak])
            let y = transform.altitudeToY(Double(peakTop)) - 2
            carets.move(to: CGPoint(x: x - Self.caretPx, y: y))
            carets.addLine(to: CGPoint(x: x, y: y - Self.caretPx))
            carets.addLine(to: CGPoint(x: x + Self.caretPx, y: y))
            i = end + 1
        }
        context.stroke(carets, with: .color(color), lineWidth: 1.6)
    }
}
