import CoreGraphics
import Foundation

/// Pure geometry behind the full-screen Explore view (#963): the live pinch
/// window, the preview transform shown during a pinch, and point stepping.
/// Kept free of views so the unit tests can pin it.
enum ExploreMath {

    /// The window a two-finger gesture is showing right now.
    ///
    /// The data point under the fingers' centroid when the gesture started
    /// (`startCentroid` in the `start` window) stays under the current
    /// centroid, and the span shrinks by `scale` on both axes. So one pinch
    /// recognizer handles zoom and two-finger pan together: moving the fingers
    /// without spreading them pans.
    static func gestureViewport(start: CrossSectionViewport, plot: CoordTransform.PlotArea,
                                startCentroid: CGPoint, centroid: CGPoint,
                                scale: Double) -> CrossSectionViewport {
        let t0 = CoordTransform(size: CGSize(width: plot.width + CoordTransform.margins.left + CoordTransform.margins.right,
                                             height: plot.height + CoordTransform.margins.top + CoordTransform.margins.bottom),
                                maxDistanceNm: start.maxDistanceNm, maxAltitudeFt: start.maxAltitudeFt,
                                distanceRange: start.distanceRange, altitudeRange: start.altitudeRange)
        let anchorNm = t0.xToDistance(startCentroid.x)
        let anchorFt = t0.yToAltitude(startCentroid.y)
        let fx = plot.width > 0 ? Double((centroid.x - plot.left) / plot.width) : 0.5
        let fyFromTop = plot.height > 0 ? Double((centroid.y - plot.top) / plot.height) : 0.5
        var out = start
        out.place(distanceSpan: start.distanceSpan / max(scale, 1e-6),
                  altitudeSpan: start.altitudeSpan / max(scale, 1e-6),
                  anchorNm: anchorNm, atDistanceFraction: fx,
                  anchorFt: anchorFt, atAltitudeFraction: 1 - fyFromTop)
        return out
    }

    /// The affine transform that makes a scene rendered for `committed` look
    /// like one rendered for `live`, inside the same plot area. Applied to the
    /// cached static scene while the fingers move, so a pinch never re-runs
    /// the expensive layer stack; the scene re-renders at the live window when
    /// the gesture ends.
    static func previewTransform(committed: CoordTransform, live: CoordTransform) -> CGAffineTransform {
        let plot = committed.plotArea
        let cD = committed.distanceRange, lD = live.distanceRange
        let cA = committed.altitudeRange, lA = live.altitudeRange
        let cSpanD = cD.upperBound - cD.lowerBound, lSpanD = lD.upperBound - lD.lowerBound
        let cSpanA = cA.upperBound - cA.lowerBound, lSpanA = lA.upperBound - lA.lowerBound
        guard cSpanD > 0, lSpanD > 0, cSpanA > 0, lSpanA > 0 else { return .identity }
        let ax = CGFloat(cSpanD / lSpanD)
        let ay = CGFloat(cSpanA / lSpanA)
        // x_live = ax·x_committed + bx, from x = L + (d − lo)/span·W on each side.
        let bx = plot.left * (1 - ax) + CGFloat((cD.lowerBound - lD.lowerBound) / lSpanD) * plot.width
        // y = T + H − (h − lo)/span·H on each side.
        let bottom = plot.top + plot.height
        let by = bottom * (1 - ay) - CGFloat((cA.lowerBound - lA.lowerBound) / lSpanA) * plot.height
        return CGAffineTransform(a: ax, b: 0, c: 0, d: ay, tx: bx, ty: by)
    }

    /// Altitude as the web tooltip and the server rows print it (`fmtFL`):
    /// FL with three digits from 5,000 ft, feet below.
    static func flightLevelText(_ ft: Double) -> String {
        if ft >= 5000 { return String(format: "FL%03d", Int((ft / 100).rounded())) }
        return "\(Int(ft.rounded()).formatted(.number.grouping(.automatic))) ft"
    }

    /// Index (into `distances`, sorted ascending) of the point nearest `distanceNm`.
    static func nearestIndex(_ distances: [Double], to distanceNm: Double) -> Int? {
        guard !distances.isEmpty else { return nil }
        var best = 0
        for i in distances.indices where abs(distances[i] - distanceNm) < abs(distances[best] - distanceNm) {
            best = i
        }
        return best
    }

    /// ‹ / › stepping: the next route point in `direction` (−1 / +1) from the
    /// one nearest `distanceNm`, clamped to the route.
    static func step(_ distances: [Double], from distanceNm: Double, direction: Int) -> Int? {
        guard let i = nearestIndex(distances, to: distanceNm) else { return nil }
        return min(max(i + direction, 0), distances.count - 1)
    }
}

// MARK: - Skew-T window (#963 phase 3)

/// The pressure / temperature window of the full-screen Skew-T at a zoom.
///
/// Zoom narrows log-pressure around `centreHPa` by `zoom`; the skew shift
/// across the window shrinks by the same factor, so `SkewTTransform.fit`
/// keeps 45° isotherms (#962) and the temperature window narrows with it.
/// `skewedCentre` is the temperature, read at the window's bottom axis, that
/// the window centres on: the cursor level's temperature, skewed.
struct SkewTWindow: Equatable {
    let pBottom: Double
    let pTop: Double
    let shiftDeg: Double
    let skewedCentre: Double

    /// Widest pressure range the briefing ever shows.
    static let fullBottom: Double = 1050
    static let fullTop: Double = 250
    static let maxZoom: Double = 4

    static func make(zoom: Double, centreHPa: Double, centreTempC: Double,
                     fullShiftDeg: Double) -> SkewTWindow {
        let z = min(max(zoom, 1), maxZoom)
        let lnB = log(fullBottom), lnT = log(fullTop)
        let span = (lnB - lnT) / z
        let lnC = min(max(log(centreHPa), lnT), lnB)
        // Clamp the window inside the full range.
        let lower = min(max(lnC - span / 2, lnT), lnB - span)   // ln of the top pressure
        let pTop = exp(lower)
        let pBottom = exp(lower + span)
        let shift = fullShiftDeg / z
        let frac = (log(pBottom) - lnC) / span                  // 0 at the bottom axis
        return SkewTWindow(pBottom: pBottom, pTop: pTop, shiftDeg: shift,
                           skewedCentre: centreTempC + shift * frac)
    }
}
