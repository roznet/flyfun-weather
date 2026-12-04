import Foundation

/// Maps between data coordinates (distance_nm, altitude_ft) and pixel coordinates.
///
/// The plot shows a visible *window* (`distanceRange` × `altitudeRange`) of the
/// full extent (`0…maxDistanceNm` × `0…maxAltitudeFt`). The window defaults to
/// the full extent, so every existing caller draws exactly as before; the
/// full-screen Explore view (#963) narrows it to zoom by re-rendering, never by
/// scaling a bitmap, so labels and line widths stay crisp. Values outside the
/// window map outside the plot area (no clamping); the renderer clips to it.
struct CoordTransform {
    let plotArea: PlotArea
    /// Full route extent, independent of the window.
    let maxDistanceNm: Double
    /// Full chart height (the flight ceiling + margin), independent of the window.
    let maxAltitudeFt: Double
    /// Visible distance window (nm). Defaults to `0…maxDistanceNm`.
    let distanceRange: ClosedRange<Double>
    /// Visible altitude window (ft). Defaults to `0…maxAltitudeFt`.
    let altitudeRange: ClosedRange<Double>

    struct PlotArea {
        let left: CGFloat
        let top: CGFloat
        let width: CGFloat
        let height: CGFloat

        var right: CGFloat { left + width }
        var bottom: CGFloat { top + height }
    }

    static let margins = (left: CGFloat(50), right: CGFloat(40), top: CGFloat(20), bottom: CGFloat(30))

    /// Gap between a left-axis value label and the plot edge. The route graph
    /// reserves `margins.left - axisLabelPadding` for its fixed-width Y labels so
    /// its plot area lines up with the cross-section's (#6).
    static let axisLabelPadding: CGFloat = 6

    init(size: CGSize, maxDistanceNm: Double, maxAltitudeFt: Double,
         distanceRange: ClosedRange<Double>? = nil,
         altitudeRange: ClosedRange<Double>? = nil) {
        self.maxDistanceNm = maxDistanceNm
        self.maxAltitudeFt = maxAltitudeFt
        self.distanceRange = Self.nonEmpty(distanceRange ?? 0...maxDistanceNm)
        self.altitudeRange = Self.nonEmpty(altitudeRange ?? 0...maxAltitudeFt)
        self.plotArea = PlotArea(
            left: Self.margins.left,
            top: Self.margins.top,
            width: size.width - Self.margins.left - Self.margins.right,
            height: size.height - Self.margins.top - Self.margins.bottom
        )
    }

    /// A zero-width range would divide by zero; widen it by a hair.
    private static func nonEmpty(_ r: ClosedRange<Double>) -> ClosedRange<Double> {
        r.upperBound > r.lowerBound ? r : r.lowerBound...(r.lowerBound + 1)
    }

    /// True when the window is narrower than the full extent on either axis.
    var isZoomed: Bool {
        distanceRange.lowerBound > 0 || distanceRange.upperBound < maxDistanceNm
            || altitudeRange.lowerBound > 0 || altitudeRange.upperBound < maxAltitudeFt
    }

    private var distanceSpan: Double { distanceRange.upperBound - distanceRange.lowerBound }
    private var altitudeSpan: Double { altitudeRange.upperBound - altitudeRange.lowerBound }

    func distanceToX(_ distanceNm: Double) -> CGFloat {
        plotArea.left + CGFloat((distanceNm - distanceRange.lowerBound) / distanceSpan) * plotArea.width
    }

    func altitudeToY(_ altitudeFt: Double) -> CGFloat {
        plotArea.top + (1.0 - CGFloat((altitudeFt - altitudeRange.lowerBound) / altitudeSpan)) * plotArea.height
    }

    func xToDistance(_ x: CGFloat) -> Double {
        distanceRange.lowerBound + Double((x - plotArea.left) / plotArea.width) * distanceSpan
    }

    func yToAltitude(_ y: CGFloat) -> Double {
        altitudeRange.lowerBound + (1.0 - Double((y - plotArea.top) / plotArea.height)) * altitudeSpan
    }

    /// Whether a distance lies inside the visible window (axis labels and
    /// waypoint ICAOs are only drawn for these).
    func isVisible(distanceNm: Double) -> Bool {
        distanceRange.contains(distanceNm)
    }

    func isVisible(altitudeFt: Double) -> Bool {
        altitudeRange.contains(altitudeFt)
    }

    // MARK: - Axis ticks

    /// Altitude tick step for a visible span: the same 1k/2k/5k steps the full
    /// chart always used, plus 500 ft once zoomed under 4,000 ft.
    static func altitudeTickInterval(span: Double) -> Double {
        if span <= 4000 { return 500 }
        if span <= 8000 { return 1000 }
        if span <= 15000 { return 2000 }
        return 5000
    }

    /// Distance tick step for a visible span. The full chart keeps its old
    /// steps (10 nm minimum); a zoomed window gets 2 / 5 nm steps too.
    static func distanceTickInterval(span: Double, zoomed: Bool = false) -> Double {
        if zoomed, span <= 10 { return 2 }
        if zoomed, span <= 25 { return 5 }
        if span <= 50 { return 10 }
        if span <= 200 { return 25 }
        if span <= 500 { return 50 }
        return 100
    }

    /// Tick values inside `range`, on multiples of `step`, starting at the first
    /// multiple at or above the window's lower bound.
    static func ticks(in range: ClosedRange<Double>, step: Double, includeLower: Bool = true) -> [Double] {
        guard step > 0 else { return [] }
        var v = (range.lowerBound / step).rounded(.up) * step
        if !includeLower, v <= range.lowerBound { v += step }
        var out: [Double] = []
        while v <= range.upperBound + 1e-9 {
            out.append(v)
            v += step
        }
        return out
    }
}

/// The visible window of the full-screen Explore view (#963) and the pure
/// zoom / pan math behind its gestures. Value type, so the view model can keep
/// it and tests can drive it without a view.
struct CrossSectionViewport: Equatable {
    /// Full extent.
    let maxDistanceNm: Double
    let maxAltitudeFt: Double
    private(set) var distanceRange: ClosedRange<Double>
    private(set) var altitudeRange: ClosedRange<Double>

    /// Deepest zoom on distance (8× the full route).
    static let maxDistanceZoom: Double = 8
    /// Smallest altitude window, so a pinch never shows a single band.
    static let minAltitudeSpanFt: Double = 3000

    init(maxDistanceNm: Double, maxAltitudeFt: Double) {
        self.maxDistanceNm = max(maxDistanceNm, 1)
        self.maxAltitudeFt = max(maxAltitudeFt, Self.minAltitudeSpanFt)
        self.distanceRange = 0...self.maxDistanceNm
        self.altitudeRange = 0...self.maxAltitudeFt
    }

    var isFullExtent: Bool {
        distanceRange == 0...maxDistanceNm && altitudeRange == 0...maxAltitudeFt
    }

    var distanceZoom: Double { maxDistanceNm / (distanceRange.upperBound - distanceRange.lowerBound) }

    var minDistanceSpan: Double { maxDistanceNm / Self.maxDistanceZoom }

    var distanceSpan: Double { distanceRange.upperBound - distanceRange.lowerBound }
    var altitudeSpan: Double { altitudeRange.upperBound - altitudeRange.lowerBound }

    /// Set the window from spans (clamped to the zoom limits) so that
    /// `anchorNm` sits at `fx` of the width (0 = left) and `anchorFt` at `fy`
    /// of the height (0 = bottom). The pinch gesture's core (`ExploreMath`).
    mutating func place(distanceSpan: Double, altitudeSpan: Double,
                        anchorNm: Double, atDistanceFraction fx: Double,
                        anchorFt: Double, atAltitudeFraction fy: Double) {
        let dSpan = min(maxDistanceNm, max(minDistanceSpan, distanceSpan))
        let aSpan = min(maxAltitudeFt, max(Self.minAltitudeSpanFt, altitudeSpan))
        distanceRange = Self.clampedWindow(lower: anchorNm - fx * dSpan, span: dSpan, full: 0...maxDistanceNm)
        altitudeRange = Self.clampedWindow(lower: anchorFt - fy * aSpan, span: aSpan, full: 0...maxAltitudeFt)
    }

    mutating func reset() {
        distanceRange = 0...maxDistanceNm
        altitudeRange = 0...maxAltitudeFt
    }

    /// Zoom by `scale` (>1 zooms in) on each axis, keeping the data point under
    /// `anchorNm` / `anchorFt` fixed on screen.
    mutating func zoom(distanceScale: Double, altitudeScale: Double,
                       anchorNm: Double, anchorFt: Double) {
        distanceRange = Self.scaled(distanceRange, by: distanceScale, anchor: anchorNm,
                                    minSpan: minDistanceSpan, full: 0...maxDistanceNm)
        altitudeRange = Self.scaled(altitudeRange, by: altitudeScale, anchor: anchorFt,
                                    minSpan: Self.minAltitudeSpanFt, full: 0...maxAltitudeFt)
    }

    /// Pan by a data-space delta (positive moves the window right / up).
    mutating func pan(distanceNm: Double, altitudeFt: Double) {
        distanceRange = Self.shifted(distanceRange, by: distanceNm, full: 0...maxDistanceNm)
        altitudeRange = Self.shifted(altitudeRange, by: altitudeFt, full: 0...maxAltitudeFt)
    }

    /// Double-tap: zoom 2× around the point, or back to the full extent when
    /// already zoomed.
    mutating func toggleZoom(anchorNm: Double, anchorFt: Double) {
        if isFullExtent {
            zoom(distanceScale: 2, altitudeScale: 2, anchorNm: anchorNm, anchorFt: anchorFt)
        } else {
            reset()
        }
    }

    /// Centre the distance window on `distanceNm` without changing its span
    /// (the ‹ › point stepper keeps the selected point in view).
    mutating func reveal(distanceNm: Double) {
        guard !distanceRange.contains(distanceNm) else { return }
        let centre = (distanceRange.lowerBound + distanceRange.upperBound) / 2
        pan(distanceNm: distanceNm - centre, altitudeFt: 0)
    }

    static func scaled(_ r: ClosedRange<Double>, by scale: Double, anchor: Double,
                       minSpan: Double, full: ClosedRange<Double>) -> ClosedRange<Double> {
        guard scale > 0, scale.isFinite else { return r }
        let fullSpan = full.upperBound - full.lowerBound
        let span = r.upperBound - r.lowerBound
        let newSpan = min(fullSpan, max(minSpan, span / scale))
        let a = min(max(anchor, r.lowerBound), r.upperBound)
        let frac = span > 0 ? (a - r.lowerBound) / span : 0.5
        let lower = a - frac * newSpan
        return clampedWindow(lower: lower, span: newSpan, full: full)
    }

    static func shifted(_ r: ClosedRange<Double>, by delta: Double,
                        full: ClosedRange<Double>) -> ClosedRange<Double> {
        clampedWindow(lower: r.lowerBound + delta, span: r.upperBound - r.lowerBound, full: full)
    }

    /// A window of `span` starting near `lower`, slid back inside `full`.
    static func clampedWindow(lower: Double, span: Double, full: ClosedRange<Double>) -> ClosedRange<Double> {
        let fullSpan = full.upperBound - full.lowerBound
        let s = min(span, fullSpan)
        let lo = min(max(lower, full.lowerBound), full.upperBound - s)
        return lo...(lo + s)
    }
}
