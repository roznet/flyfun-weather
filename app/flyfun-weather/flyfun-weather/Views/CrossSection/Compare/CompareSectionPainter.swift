import SwiftUI

/// What the compare scene draws: one layer from the server's agreement, or a
/// message where there is none yet. Equatable on the cheap identity (layer id +
/// the model's `agreementVersion` + message), so the static scene's redraw gate
/// never diffs the payload.
struct CompareDrawing: Equatable {
    let layer: CompareLayer
    let agreement: CompareAgreement?
    let version: Int
    let message: String?

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.layer.id == rhs.layer.id && lhs.version == rhs.version && lhs.message == rhs.message
    }
}

/// Paints compare mode's layer (#1044): colour = what the models say, texture =
/// how many agree. Port of web `compare-renderer.ts` + `compare-paint.ts`.
/// Nothing about agreement is counted here: tiers, severity, worst and the
/// outline flag all come from the server.
///
/// Textures are drawn procedurally (diagonal lines or dots, anchored to the
/// canvas so neighbouring cells line up) rather than as a tiled image: the
/// static scene redraws only on a real change, so the cost is paid once.
@MainActor
struct CompareSectionPainter {
    let drawing: CompareDrawing

    /// Draw inside the plot clip, before terrain.
    func render(context: inout GraphicsContext, transform: CoordTransform) {
        guard let agreement = drawing.agreement else { return }
        let id = drawing.layer.id
        switch drawing.layer.kind {
        case .band:
            let points = agreement.bands[id] ?? []
            if CompareLayers.isConvection(id) {
                renderConvection(&context, transform, id, points, models: agreement.models)
            } else {
                renderTierBands(&context, transform, id, points)
            }
        case .line:
            renderLineEnvelope(&context, transform, id, agreement.lines[id] ?? [])
        }
    }

    /// The "why is it empty" line, drawn over the plot.
    func renderMessage(context: inout GraphicsContext, transform: CoordTransform) {
        guard let message = drawing.message else { return }
        let plot = transform.plotArea
        let text = context.resolve(Text(message).font(.caption).foregroundColor(.secondary))
        context.draw(text, at: CGPoint(x: plot.left + plot.width / 2, y: plot.top + plot.height / 2), anchor: .center)
    }

    // MARK: Geometry

    /// One flat cell per interval per point, out to the midpoints between
    /// neighbours (the first and last stop at their own point). Not smoothed:
    /// the server splits each point differently, and interpolating between
    /// differently split stacks draws tapers that read as weather (web).
    static func cellSpans(_ points: [AgreementBandPoint]) -> [(point: AgreementBandPoint, left: Double, right: Double)] {
        var out: [(point: AgreementBandPoint, left: Double, right: Double)] = []
        for (i, p) in points.enumerated() {
            let left = i > 0 ? (points[i - 1].distanceNm + p.distanceNm) / 2 : p.distanceNm
            let right = i < points.count - 1 ? (p.distanceNm + points[i + 1].distanceNm) / 2 : p.distanceNm
            if right > left { out.append((point: p, left: left, right: right)) }
        }
        return out
    }

    private func renderTierBands(_ ctx: inout GraphicsContext, _ t: CoordTransform, _ id: String,
                                 _ points: [AgreementBandPoint]) {
        var cells: [(rect: CGRect, interval: AgreementInterval)] = []
        for span in Self.cellSpans(points) {
            let x0 = t.distanceToX(span.left), x1 = t.distanceToX(span.right)
            for iv in span.point.intervals {
                let yTop = t.altitudeToY(iv.topFt), yBase = t.altitudeToY(iv.baseFt)
                guard yBase > yTop else { continue }
                cells.append((CGRect(x: x0, y: yTop, width: x1 - x0, height: yBase - yTop), iv))
            }
        }
        // Fills, then edges, then the worst-case outlines on top of everything.
        for cell in cells { fill(&ctx, cell.rect, CompareStyle.tier(id, cell.interval)) }
        for cell in cells {
            if let edge = CompareStyle.tier(id, cell.interval).edge { strokeTopAndBase(&ctx, cell.rect, edge) }
        }
        for cell in cells where cell.interval.worseOutline == true {
            strokeTopAndBase(&ctx, cell.rect, CompareStyle.worstOutline)
        }
    }

    /// Convection: textured towers per point column, a full-height wash where
    /// most models fire, and one thin strip per model along the top.
    private func renderConvection(_ ctx: inout GraphicsContext, _ t: CoordTransform, _ id: String,
                                  _ points: [AgreementBandPoint], models: [String]) {
        let plot = t.plotArea
        for (i, p) in points.enumerated() {
            let x = t.distanceToX(p.distanceNm)
            let xLeft = i == 0 ? plot.left : (t.distanceToX(points[i - 1].distanceNm) + x) / 2
            let xRight = i == points.count - 1 ? plot.right : (x + t.distanceToX(points[i + 1].distanceNm)) / 2
            let w = xRight - xLeft
            guard w > 0 else { continue }

            if p.mostFire == true, let risk = p.majorityRisk {
                ctx.fill(Path(CGRect(x: xLeft, y: plot.top, width: w, height: plot.height)),
                         with: .color(ColorScales.convectiveBgWash(risk)))
            }
            for iv in p.intervals {
                let yTop = t.altitudeToY(iv.topFt), yBase = t.altitudeToY(iv.baseFt)
                guard yBase > yTop else { continue }
                let rect = CGRect(x: xLeft, y: yTop, width: w, height: yBase - yTop)
                let style = CompareStyle.tier(id, iv)
                fill(&ctx, rect, style)
                if let edge = style.edge { strokeTopAndBase(&ctx, rect, edge) }
            }
            for (k, m) in models.enumerated() {
                let y = plot.top + CGFloat(k) * (Self.stripHeight + Self.stripGap)
                let strip = Path(CGRect(x: xLeft, y: y, width: w, height: Self.stripHeight))
                if p.noData.contains(m) {
                    ctx.fill(strip, with: .color(.gray.opacity(0.12)))
                } else if let risk = p.byModel?[m] {
                    ctx.fill(strip, with: .color(ColorScales.convectiveStripColor(risk)))
                }
            }
        }
        // Name the strips once, under them: "↑ ECMWF · GFS · ICON".
        if !models.isEmpty {
            let y = plot.top + CGFloat(models.count) * (Self.stripHeight + Self.stripGap) + 2
            let label = "↑ " + models.map(\.shortModelName).joined(separator: " · ")
            let text = ctx.resolve(Text(label).font(.system(size: 9)).foregroundColor(.secondary))
            ctx.draw(text, at: CGPoint(x: plot.left + 4, y: y), anchor: .topLeading)
        }
    }

    /// Per-model strip height on the phone: thinner than the web's 6 px, so
    /// five models (no cap, Brice 2026-11-29) still leave the towers readable.
    static let stripHeight: CGFloat = 4
    static let stripGap: CGFloat = 1

    /// Level lines: the server's min/max band across models plus the mean.
    private func renderLineEnvelope(_ ctx: inout GraphicsContext, _ t: CoordTransform, _ id: String,
                                    _ points: [AgreementLinePoint]) {
        let style = CompareStyle.line(id)
        // Split into runs where every model value is present, so a gap in the
        // data is a gap on the chart, never a line drawn across it.
        var runs: [[AgreementLinePoint]] = [[]]
        for p in points {
            if p.minFt != nil, p.maxFt != nil, p.meanFt != nil, p.withData > 0 {
                runs[runs.count - 1].append(p)
            } else if !(runs.last?.isEmpty ?? true) {
                runs.append([])
            }
        }
        for run in runs where run.count >= 2 {
            var band = Path()
            for (i, p) in run.enumerated() {
                let pt = CGPoint(x: t.distanceToX(p.distanceNm), y: t.altitudeToY(p.maxFt ?? 0))
                if i == 0 { band.move(to: pt) } else { band.addLine(to: pt) }
            }
            for p in run.reversed() {
                band.addLine(to: CGPoint(x: t.distanceToX(p.distanceNm), y: t.altitudeToY(p.minFt ?? 0)))
            }
            band.closeSubpath()
            ctx.fill(band, with: .color(style.color.opacity(0.15)))

            var mean = Path()
            for (i, p) in run.enumerated() {
                let pt = CGPoint(x: t.distanceToX(p.distanceNm), y: t.altitudeToY(p.meanFt ?? 0))
                if i == 0 { mean.move(to: pt) } else { mean.addLine(to: pt) }
            }
            ctx.stroke(mean, with: .color(style.color), style: StrokeStyle(lineWidth: style.width, dash: style.dash))
        }
    }

    // MARK: Fill + texture

    private func fill(_ ctx: inout GraphicsContext, _ rect: CGRect, _ style: CompareStyle.Tier) {
        switch style.fill {
        case .solid(let color):
            ctx.fill(Path(rect), with: .color(color))
        case .texture(let texture, let ink):
            var clipped = ctx
            clipped.clip(to: Path(rect))
            switch texture {
            case .stripes: diagonalLines(&clipped, rect, tile: 6, width: 3.3, ink: ink)
            case .hatch: diagonalLines(&clipped, rect, tile: 6, width: 1.2, ink: ink)
            case .dots: dots(&clipped, rect, tile: 5, radius: 1.15, ink: ink)
            }
        }
    }

    /// Lines x + y = k·tile (bottom-left to top-right, as the web tile draws),
    /// anchored to the canvas so adjacent cells continue the same stripes.
    private func diagonalLines(_ ctx: inout GraphicsContext, _ r: CGRect, tile: CGFloat, width: CGFloat, ink: Color) {
        let kMin = Int(((r.minX + r.minY) / tile).rounded(.down)) - 1
        let kMax = Int(((r.maxX + r.maxY) / tile).rounded(.up)) + 1
        var path = Path()
        for k in kMin...kMax {
            let c = CGFloat(k) * tile
            path.move(to: CGPoint(x: c - r.maxY, y: r.maxY))
            path.addLine(to: CGPoint(x: c - r.minY, y: r.minY))
        }
        ctx.stroke(path, with: .color(ink), lineWidth: width)
    }

    private func dots(_ ctx: inout GraphicsContext, _ r: CGRect, tile: CGFloat, radius: CGFloat, ink: Color) {
        var path = Path()
        var y = (r.minY / tile).rounded(.down) * tile + tile / 2
        while y < r.maxY + tile {
            var x = (r.minX / tile).rounded(.down) * tile + tile / 2
            while x < r.maxX + tile {
                path.addEllipse(in: CGRect(x: x - radius, y: y - radius, width: radius * 2, height: radius * 2))
                x += tile
            }
            y += tile
        }
        ctx.fill(path, with: .color(ink))
    }

    private func strokeTopAndBase(_ ctx: inout GraphicsContext, _ r: CGRect, _ edge: CompareStyle.Edge) {
        var path = Path()
        path.move(to: CGPoint(x: r.minX, y: r.minY))
        path.addLine(to: CGPoint(x: r.maxX, y: r.minY))
        path.move(to: CGPoint(x: r.minX, y: r.maxY))
        path.addLine(to: CGPoint(x: r.maxX, y: r.maxY))
        ctx.stroke(path, with: .color(edge.color), style: StrokeStyle(lineWidth: edge.width, dash: edge.dash))
    }
}

/// The fill and edge for one interval (web `tierStyle`), and the line styles.
@MainActor
enum CompareStyle {
    enum Texture: Equatable { case stripes, dots, hatch }
    enum Fill { case solid(Color), texture(Texture, ink: Color) }
    struct Edge {
        let color: Color
        let width: CGFloat
        var dash: [CGFloat] = []
    }
    struct Tier {
        let fill: Fill
        let edge: Edge?
    }

    /// "The worst model is worse than what is drawn" (icing).
    static let worstOutline = Edge(color: Color(.sRGB, red: 40 / 255, green: 20 / 255, blue: 60 / 255, opacity: 0.95),
                                   width: 1.4, dash: [5, 3])

    /// Opacity tiers for turbulence (a hue ramp): all, most, one.
    static func turbulenceAlpha(_ tier: AgreementTier) -> Double {
        switch tier {
        case .all: 0.85
        case .most: 0.48
        case .some: 0.18
        }
    }

    static func tier(_ layerId: String, _ iv: AgreementInterval) -> Tier {
        let base = severityColor(layerId, iv.severity)
        let solidEdge = Edge(color: withAlpha(base, 0.95), width: 1.2)
        let texture = CompareLayers.texture(for: layerId)

        if texture == .opacity {
            let color = withAlpha(base, turbulenceAlpha(iv.tier))
            switch iv.tier {
            case .all: return Tier(fill: .solid(color), edge: solidEdge)
            case .most: return Tier(fill: .solid(color), edge: nil)
            case .some: return Tier(fill: .solid(color), edge: Edge(color: withAlpha(base, 0.8), width: 1, dash: [4, 3]))
            }
        }
        switch iv.tier {
        case .all:
            return Tier(fill: .solid(base), edge: solidEdge)
        case .most:
            return Tier(fill: .texture(.stripes, ink: textureInk(base)), edge: nil)
        case .some:
            return Tier(fill: .texture(texture == .dots ? .dots : .hatch, ink: textureInk(base)),
                        edge: Edge(color: withAlpha(base, 0.8), width: 0.8, dash: [1.5, 2.5]))
        }
    }

    /// Fill colour for a majority severity, from the single-model scales.
    static func severityColor(_ layerId: String, _ value: AgreementValue) -> Color {
        switch layerId {
        case "square-cloud-bands", "square-nwp-cloud-bands":
            return ColorScales.nwpCloudFill(pct: value.percent ?? 35)
        case "icing-bands", "icing-ogimet-nwp-bands":
            return ColorScales.icingRiskColor(value.label ?? "none")
        case "sfip-bands":
            return ColorScales.sfipRiskColor(value.label ?? "none")
        case "cat-bands":
            return ColorScales.catRiskColor(value.label ?? "none")
        case "inversion-bands":
            return withAlpha(ColorScales.inversionColor, 0.6)
        case "thermo-convective-bg", "nwp-convective-bg":
            let risk = value.label ?? "none"
            let hatch = ColorScales.convectiveHatchColor(risk)
            return alpha(of: hatch) > 0 ? hatch : ColorScales.convectiveTowerFill(risk)
        default:
            return Color(.sRGB, red: 100 / 255, green: 149 / 255, blue: 237 / 255, opacity: 0.6)
        }
    }

    /// Stripes and dots cover only part of the area, so their ink is stronger
    /// than a solid fill to read at the same weight (web `textureInk`).
    static func textureInk(_ color: Color) -> Color {
        withAlpha(color, min(1, alpha(of: color) * 1.5 + 0.2))
    }

    static func alpha(of color: Color) -> Double {
        Double(color.resolve(in: EnvironmentValues()).opacity)
    }

    /// The same colour at an absolute alpha (not multiplied, unlike `.opacity`).
    static func withAlpha(_ color: Color, _ alpha: Double) -> Color {
        var resolved = color.resolve(in: EnvironmentValues())
        resolved.opacity = Float(max(0, min(1, alpha)))
        return Color(resolved)
    }

    struct LineStyle {
        let color: Color
        let width: CGFloat
        let dash: [CGFloat]
    }

    static func line(_ layerId: String) -> LineStyle {
        switch layerId {
        case "freezing-level": LineStyle(color: ColorScales.freezingLevelColor, width: 2, dash: [])
        case "minus-10c-level": LineStyle(color: ColorScales.minus10cColor, width: 1.5, dash: [6, 3])
        case "minus-20c-level": LineStyle(color: ColorScales.minus20cColor, width: 1.5, dash: [6, 3])
        case "lcl-line": LineStyle(color: ColorScales.lclColor, width: 1.5, dash: [4, 4])
        case "lfc-line": LineStyle(color: ColorScales.lfcColor, width: 1.5, dash: [4, 4])
        case "el-line": LineStyle(color: ColorScales.elColor, width: 1.5, dash: [4, 4])
        default: LineStyle(color: .blue, width: 2, dash: [])
        }
    }
}
