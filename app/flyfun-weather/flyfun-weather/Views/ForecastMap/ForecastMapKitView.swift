import MapKit
import SwiftUI
import UIKit

/// The forecast-map canvas: `MKMapView` via `UIViewRepresentable`, **no
/// clustering**. 619 `MKAnnotationView`s (reused, `displayPriority = .required`
/// so MapKit never declutters them) are comfortable where 619 SwiftUI
/// `Annotation`s would jank, and clustering is rejected on semantics — a cluster
/// can't be both "the best airport here" (where can I fly) and "the worst" (what's
/// dangerous), so every airport always shows (#420).
///
/// A metric or model switch is a **pure recolour** of the existing views — no
/// annotation rebuild, no refetch. Only a new payload (`payloadRevision` bump:
/// cold-open first load or a day/hour swap) rebuilds annotations.
struct ForecastMapKitView: UIViewRepresentable {
    let payload: ForecastMapResponse?
    let catalog: ForecastMapCatalog?
    let metric: String
    let mode: ForecastModelMode
    let selectedIcao: String?
    /// Revision of the current payload — annotations rebuild when this changes, so
    /// the nil→populated transition on cold open and every slot swap both
    /// repopulate. (Gating on a day/hour string missed the cold-open payload,
    /// which arrives *after* the first `updateUIView` for the same slot.)
    let payloadRevision: Int
    let initialRegion: MKCoordinateRegion
    let focusRequest: ForecastMapViewModel.FocusRequest?
    let onSelect: (String) -> Void
    let onFocusApplied: () -> Void
    /// The user panned/zoomed the map (freezes cold-open recentring).
    let onUserInteraction: () -> Void

    // MARK: Observed layers (#1074, the Now mode; empty on Forecast and Past)

    /// Radar / satellite tiles, already resolved by `ObservedMapImagery.compose`.
    var observedLayers: [ObservedMapImagery.TileLayerSpec] = []
    var observedTileFetcher: (@Sendable (String) async throws -> Data)? = nil
    /// The radar-cell overlay to draw, and its identity (request path).
    var cellsDisplay: CellDisplay? = nil
    var cellsDisplayKey: String? = nil
    /// Draw the rain areas (≥20 dBZ) with the cores, as the web Now tab's Rain toggle.
    var cellsShowRain = false
    /// Lightning bolts, already faded; the overlay is replaced when the revision moves.
    var lightningFlashes: [ObservedLightning.DrawableFlash] = []
    var lightningRevision = -1
    /// The visible region after every pan or zoom (lightning follows the viewport).
    var onRegionChange: ((MKCoordinateRegion) -> Void)? = nil

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> MKMapView {
        let map = MKMapView()
        map.delegate = context.coordinator
        map.pointOfInterestFilter = .excludingAll
        map.showsUserLocation = true
        map.showsCompass = true
        map.register(AirportMarkerView.self,
                     forAnnotationViewWithReuseIdentifier: AirportMarkerView.reuseID)
        map.register(CellMarkerView.self,
                     forAnnotationViewWithReuseIdentifier: CellMarkerView.reuseID)
        map.setRegion(initialRegion, animated: false)
        context.coordinator.map = map
        context.coordinator.currentDiameter = Coordinator.diameter(for: map)
        return map
    }

    func updateUIView(_ map: MKMapView, context: Context) {
        context.coordinator.update(parent: self)
    }

    // MARK: - Coordinator

    @MainActor
    final class Coordinator: NSObject {
        private var parent: ForecastMapKitView
        weak var map: MKMapView?
        private var renderedRevision: Int?
        private var appliedFocus: ForecastMapViewModel.FocusRequest?
        /// Last (metric, mode, selection) the markers were coloured for. SwiftUI
        /// calls `updateUIView` on *any* parent re-render (e.g. the `isLoading`
        /// spinner toggling), so without this every such tick would recolour all
        /// ~619 markers even when nothing colour-affecting changed.
        private var appliedColorKey: ColorKey?
        var currentDiameter: CGFloat = 14
        /// Observed layers (#1074): what is on the map, so an update only touches what changed.
        private var liveTiles: [String: ObservedTileOverlay] = [:]
        private var appliedMuted = false
        private var renderedCellsKey: String?
        private var lightningOverlay: LightningOverlay?
        private var renderedLightningRevision: Int?
        /// A new radar frame is drawn over the old one, which goes after this
        /// (as the route map), so a swap never flashes an empty sky.
        static let frameSwapDelay: Duration = .seconds(4)

        /// The inputs `configure` reads — a recolour is only needed when one changes.
        private struct ColorKey: Equatable {
            let metric: String
            let mode: ForecastModelMode
            let selectedIcao: String?
        }

        init(_ parent: ForecastMapKitView) {
            self.parent = parent
        }

        func update(parent: ForecastMapKitView) {
            self.parent = parent
            guard let map else { return }

            let rebuilt = renderedRevision != parent.payloadRevision
            if rebuilt {
                renderedRevision = parent.payloadRevision
                rebuildAnnotations(on: map)
            }
            // Recolour on a rebuild (fresh markers need it) or when the colour
            // inputs changed; skip the ~619-marker pass on incidental re-renders.
            let colorKey = ColorKey(metric: parent.metric, mode: parent.mode,
                                    selectedIcao: parent.selectedIcao)
            if rebuilt || colorKey != appliedColorKey {
                appliedColorKey = colorKey
                recolorVisible(on: map)
            }

            updateBaseMap(on: map)
            updateObservedTiles(on: map)
            updateCells(on: map)
            updateLightning(on: map)

            if let focus = parent.focusRequest, focus != appliedFocus {
                appliedFocus = focus
                apply(focus: focus, on: map)
                let cb = parent.onFocusApplied
                DispatchQueue.main.async { cb() }
            }
        }

        // MARK: Annotations

        private func rebuildAnnotations(on map: MKMapView) {
            let existing = map.annotations.compactMap { $0 as? ForecastAnnotation }
            map.removeAnnotations(existing)
            guard let airports = parent.payload?.airports else { return }
            map.addAnnotations(airports.map(ForecastAnnotation.init))
        }

        private func recolorVisible(on map: MKMapView) {
            for annotation in map.annotations {
                guard let a = annotation as? ForecastAnnotation,
                      let view = map.view(for: a) as? AirportMarkerView else { continue }
                configure(view, airport: a.airport)
            }
        }

        /// Fill + border encode (active metric colour + per-metric agreement ring).
        private func configure(_ view: AirportMarkerView, airport: ForecastAirport) {
            let fill = parent.catalog?.color(metric: parent.metric, airport: airport, mode: parent.mode)
                ?? ForecastMapCatalog.muted
            let isSelected = airport.icao == parent.selectedIcao

            let border: UIColor
            let weight: CGFloat
            if isSelected {
                border = UIColor(rgbHex: 0xfbbf24)  // amber
                weight = 4
            } else if parent.mode.isConsensus {
                // Ring = "the models disagree about the thing you're looking at".
                let label = airport.consensus(mode: parent.mode).agreement(forMetric: parent.metric)
                border = parent.catalog?.agreementColor(label) ?? ForecastMapCatalog.muted
                weight = 2
            } else {
                border = fill
                weight = 1
            }
            view.apply(fill: fill, border: border, borderWidth: weight,
                       diameter: currentDiameter, bringToFront: isSelected)
        }

        // MARK: Observed layers (#1074)
        //
        // The briefing route map's rules (`RouteMapKitView`), without its route
        // and corridor box: tiles at `.aboveRoads` (satellite under radar), cell
        // outlines and arrows then lightning at `.aboveLabels`. Airport markers
        // are annotations, so they stay on top of all of it.

        /// A quiet base map under the imagery (web parity). Forecast and Past
        /// never draw imagery, so they keep the configuration `makeUIView` set.
        private func updateBaseMap(on map: MKMapView) {
            let muted = !parent.observedLayers.isEmpty
            guard muted != appliedMuted else { return }
            appliedMuted = muted
            let configuration = MKStandardMapConfiguration(emphasisStyle: muted ? .muted : .default)
            configuration.pointOfInterestFilter = .excludingAll
            map.preferredConfiguration = configuration
        }

        /// Keep overlays whose frame is still wanted (updating opacity), add new
        /// ones in stacking order, retire the rest after `frameSwapDelay`.
        private func updateObservedTiles(on map: MKMapView) {
            let wanted = parent.observedTileFetcher == nil ? [] : parent.observedLayers
            let wantedKeys = Set(wanted.map(\.key))
            var added: [ObservedTileOverlay] = []
            for spec in wanted {
                if let existing = liveTiles[spec.key] {
                    let opacity = CGFloat(spec.opacity)
                    if existing.opacity != opacity {
                        existing.opacity = opacity
                        map.renderer(for: existing)?.alpha = opacity
                    }
                    continue
                }
                guard let fetch = parent.observedTileFetcher else { continue }
                let overlay = ObservedTileOverlay(spec: spec, fetch: fetch)
                if let predecessor = liveTiles.values.first(where: {
                    $0.spec.source == spec.source && !wantedKeys.contains($0.spec.key)
                }) {
                    map.insertOverlay(overlay, above: predecessor)
                } else if !spec.isUnderlay,
                          let underlay = (Array(liveTiles.values) + added).last(where: { $0.spec.isUnderlay }) {
                    map.insertOverlay(overlay, above: underlay)
                } else {
                    map.insertOverlay(overlay, at: 0, level: .aboveRoads)
                }
                added.append(overlay)
                liveTiles[spec.key] = overlay
            }
            for (key, overlay) in liveTiles where !wantedKeys.contains(key) {
                liveTiles.removeValue(forKey: key)
                if added.contains(where: { $0.spec.source == overlay.spec.source }) {
                    Task { @MainActor [weak map] in
                        try? await Task.sleep(for: Self.frameSwapDelay)
                        map?.removeOverlay(overlay)
                    }
                } else {
                    map.removeOverlay(overlay)
                }
            }
        }

        /// Rebuild the cell layers when the overlay (or the rain toggle) changes.
        private func updateCells(on map: MKMapView) {
            let key = parent.cellsDisplay == nil ? nil
                : "\(parent.cellsDisplayKey ?? "")|rain=\(parent.cellsShowRain)"
            guard key != renderedCellsKey else { return }
            renderedCellsKey = key
            map.removeOverlays(map.overlays.filter { $0 is CellOutlineOverlay || $0 is CellArrowOverlay })
            map.removeAnnotations(map.annotations.filter { $0 is CellAnnotation })
            guard let display = parent.cellsDisplay else { return }
            let showRain = parent.cellsShowRain
            // Outlines first: rain areas under the cores, core35 under core41.
            for tier in (showRain ? ["rain20"] : []) + ["core35", "core41"] {
                for line in display.outlines?[tier] ?? [] {
                    let coords = line.compactMap { p in
                        p.count == 2 ? CLLocationCoordinate2D(latitude: p[0], longitude: p[1]) : nil
                    }
                    guard coords.count >= 2 else { continue }
                    let overlay = CellOutlineOverlay(coordinates: coords, count: coords.count)
                    overlay.tier = tier
                    addBelowLightning(overlay, on: map)
                }
            }
            let drawn = display.cells.filter { $0.isCore || (showRain && $0.tier == "rain20") }
            // Arrows for cores only: a frontal band's centroid motion is not a useful "where will it be".
            for cell in drawn where cell.isCore {
                guard let end = CellsOverlay.arrowEnd(cell) else { continue }
                let coords = [CLLocationCoordinate2D(latitude: cell.lat, longitude: cell.lon), end]
                addBelowLightning(CellArrowOverlay(coordinates: coords, count: 2), on: map)
            }
            map.addAnnotations(drawn.map(CellAnnotation.init))
        }

        private func addBelowLightning(_ overlay: MKOverlay, on map: MKMapView) {
            if let lightningOverlay {
                map.insertOverlay(overlay, below: lightningOverlay)
            } else {
                map.addOverlay(overlay, level: .aboveLabels)
            }
        }

        /// Replace the bolt overlay when the flashes (or their fade) change.
        private func updateLightning(on map: MKMapView) {
            let revision = parent.lightningFlashes.isEmpty ? nil : parent.lightningRevision
            guard revision != renderedLightningRevision else { return }
            renderedLightningRevision = revision
            if let old = lightningOverlay { map.removeOverlay(old) }
            lightningOverlay = nil
            guard revision != nil else { return }
            let overlay = LightningOverlay(flashes: parent.lightningFlashes)
            lightningOverlay = overlay
            map.addOverlay(overlay, level: .aboveLabels)
        }

        // MARK: Camera

        private func apply(focus: ForecastMapViewModel.FocusRequest, on map: MKMapView) {
            var center = focus.center
            let span = focus.span ?? map.region.span
            if focus.biasForSheet {
                // Nudge the airport up so it doesn't land under the bottom sheet.
                center.latitude -= span.latitudeDelta * 0.25
            }
            map.setRegion(MKCoordinateRegion(center: center, span: span), animated: true)
        }

        /// Marker diameter from the map's zoom (web `markerRadius`: 5px at z≤4 →
        /// 11px at z≥8), doubled to a diameter. Shares the zoom formula with the
        /// briefing route-map overlay via `AirportMarkerSizing` (#429 review).
        static func diameter(for map: MKMapView) -> CGFloat {
            AirportMarkerSizing.diameter(for: map, radii: [5, 6, 7, 9, 11], fallback: 14)
        }
    }
}

// MapKit calls these on the main thread; the `@MainActor` coordinator satisfies
// the (non-isolated) delegate protocol through an inferred isolated conformance
// (same pattern as `FlightTrackingService`'s `CLLocationManagerDelegate`).
extension ForecastMapKitView.Coordinator: MKMapViewDelegate {
    func mapView(_ mapView: MKMapView, rendererFor overlay: MKOverlay) -> MKOverlayRenderer {
        if let tiles = overlay as? ObservedTileOverlay {
            let r = MKTileOverlayRenderer(tileOverlay: tiles)
            r.alpha = tiles.opacity
            return r
        }
        if let outline = overlay as? CellOutlineOverlay {
            let style = CellsOverlay.outlineStyle(outline.tier)
            let r = MKPolylineRenderer(polyline: outline)
            r.strokeColor = style.color.withAlphaComponent(0.95)
            r.lineWidth = style.width
            if outline.tier == "rain20" { r.lineDashPattern = [3, 3] }
            return r
        }
        if let arrow = overlay as? CellArrowOverlay {
            let r = CellArrowRenderer(polyline: arrow)
            r.strokeColor = CellsOverlay.arrowColor
            r.lineWidth = 2.5
            r.lineCap = .round
            return r
        }
        if let lightning = overlay as? LightningOverlay {
            return LightningRenderer(overlay: lightning)
        }
        return MKOverlayRenderer(overlay: overlay)
    }

    func mapView(_ mapView: MKMapView, viewFor annotation: MKAnnotation) -> MKAnnotationView? {
        if let cell = annotation as? CellAnnotation {
            let view = mapView.dequeueReusableAnnotationView(withIdentifier: CellMarkerView.reuseID, for: cell)
            (view as? CellMarkerView)?.configure(cell.cell)
            return view
        }
        guard let a = annotation as? ForecastAnnotation else { return nil }  // user location → default
        guard let view = mapView.dequeueReusableAnnotationView(
            withIdentifier: AirportMarkerView.reuseID, for: a) as? AirportMarkerView else { return nil }
        view.annotation = a
        configure(view, airport: a.airport)
        return view
    }

    func mapView(_ mapView: MKMapView, regionWillChangeAnimated animated: Bool) {
        // Flag a user-initiated pan/zoom so a late-resolving cold-open recentre
        // doesn't fight it. We infer "user" from an active gesture recognizer on
        // the map's first internal subview — our own `setRegion` moves carry no
        // active gesture, so they don't trip this.
        //
        // FRAGILITY: `subviews.first?.gestureRecognizers` reads MapKit's private
        // view hierarchy — a known but *unsupported* trick. If a future iOS
        // reshapes `MKMapView`'s subviews this silently stops matching (cold-open
        // can yank the camera again) or, worse, could false-positive on a
        // programmatic move (cold-open never applies). There's no compiler/test
        // signal, so revisit here if cold-open recentring misbehaves; a hardened
        // version would subclass `MKMapView` and track pan/pinch recognizer state
        // directly, or compare the new region against the last `setRegion` target.
        guard let recognizers = mapView.subviews.first?.gestureRecognizers else { return }
        if recognizers.contains(where: { [.began, .changed, .ended].contains($0.state) }) {
            parent.onUserInteraction()
        }
    }

    func mapView(_ mapView: MKMapView, didSelect view: MKAnnotationView) {
        guard let a = view.annotation as? ForecastAnnotation else { return }
        // Drive selection purely from our VM, not MapKit's own selection state,
        // so re-tapping the same marker always re-fires.
        mapView.deselectAnnotation(a, animated: false)
        parent.onSelect(a.airport.icao)
    }

    func mapView(_ mapView: MKMapView, regionDidChangeAnimated animated: Bool) {
        parent.onRegionChange?(mapView.region)
        let d = Self.diameter(for: mapView)
        guard d != currentDiameter else { return }
        currentDiameter = d
        // Resize visible markers to the new zoom (radius scales with zoom, as web).
        for annotation in mapView.annotations {
            guard let a = annotation as? ForecastAnnotation,
                  let v = mapView.view(for: a) as? AirportMarkerView else { continue }
            v.resize(diameter: d)
        }
    }
}

/// One airport marker annotation.
final class ForecastAnnotation: NSObject, MKAnnotation {
    let airport: ForecastAirport
    var coordinate: CLLocationCoordinate2D { CLLocationCoordinate2D(latitude: airport.lat, longitude: airport.lon) }
    var title: String? { airport.icao }

    init(_ airport: ForecastAirport) { self.airport = airport }
}

/// A filled circle marker with a coloured ring. `displayPriority = .required` so
/// MapKit never hides one behind another (no decluttering — every airport shows).
final class AirportMarkerView: MKAnnotationView {
    static let reuseID = "airportMarker"

    override init(annotation: MKAnnotation?, reuseIdentifier: String?) {
        super.init(annotation: annotation, reuseIdentifier: reuseIdentifier)
        displayPriority = .required
        collisionMode = .none
        canShowCallout = false
        centerOffset = .zero
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    func apply(fill: UIColor, border: UIColor, borderWidth: CGFloat, diameter: CGFloat, bringToFront: Bool) {
        resize(diameter: diameter)
        backgroundColor = fill.withAlphaComponent(0.85)
        layer.borderColor = border.cgColor
        layer.borderWidth = borderWidth
        layer.zPosition = bringToFront ? 1000 : 0
    }

    /// Set the circle size (called on zoom change without recolouring).
    func resize(diameter: CGFloat) {
        bounds = CGRect(x: 0, y: 0, width: diameter, height: diameter)
        layer.cornerRadius = diameter / 2
        layer.masksToBounds = true
    }
}
