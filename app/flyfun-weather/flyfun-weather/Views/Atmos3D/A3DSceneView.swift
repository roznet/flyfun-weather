import MetalKit
import SwiftUI
import UIKit

/// The 3D canvas (#1088): a Metal view, the text labels as a UIKit overlay that follows the
/// camera every frame, and the gestures of the web scene (one finger rotates, two fingers pan and
/// pinch, a tap picks an airport, a double tap flies in).
final class A3DSceneUIView: UIView, UIGestureRecognizerDelegate {
    let camera = A3DCamera()
    private let mtkView = MTKView()
    private let overlay = UIView()
    private var labelViews: [UILabel] = []
    private(set) var renderer: A3DMetalRenderer?

    private var scene: A3DBuiltScene?
    private var visible: Set<String> = []
    /// Called with the tapped airport's index in the scene, or nil for a tap on nothing.
    var onTapAirport: ((Int?) -> Void)?
    /// Frame rate, for the run details.
    var onFps: ((Int) -> Void)?
    private var lastFps = -1

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .black
        mtkView.translatesAutoresizingMaskIntoConstraints = false
        overlay.translatesAutoresizingMaskIntoConstraints = false
        overlay.isUserInteractionEnabled = false
        addSubview(mtkView)
        addSubview(overlay)
        for v in [mtkView, overlay] {
            NSLayoutConstraint.activate([
                v.leadingAnchor.constraint(equalTo: leadingAnchor), v.trailingAnchor.constraint(equalTo: trailingAnchor),
                v.topAnchor.constraint(equalTo: topAnchor), v.bottomAnchor.constraint(equalTo: bottomAnchor),
            ])
        }
        mtkView.accessibilityIdentifier = "atmos3dCanvas"
        renderer = A3DMetalRenderer(view: mtkView, camera: camera)
        renderer?.onFrame = { [weak self] fps in self?.frameDrawn(fps) }
        installGestures()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// Draw a new frame (after a gesture, a setting or a scene change).
    func redraw() { mtkView.setNeedsDisplay() }

    private var token = -1

    /// `token` changes whenever something drawn changed without a new scene (the wind level).
    func update(scene: A3DBuiltScene?, visible: Set<String>, wind: A3DWind?, seasonal: A3DSeasonal? = nil, reducedMotion: Bool, token: Int) {
        let changed = scene !== self.scene || visible != self.visible || wind !== renderer?.wind || seasonal !== renderer?.seasonal
            || reducedMotion != renderer?.reducedMotion || token != self.token
        guard changed else { return }
        self.token = token
        if scene !== self.scene {
            self.scene = scene
            renderer?.setScene(scene)
            rebuildLabels()
        }
        // Shown again after being hidden: no trail streak from where it flew meanwhile.
        if visible.contains(A3DSeasonal.layer) && !self.visible.contains(A3DSeasonal.layer) { seasonal?.resetTrail() }
        self.visible = visible
        renderer?.visible = visible
        renderer?.wind = wind
        renderer?.seasonal = seasonal
        renderer?.reducedMotion = reducedMotion
        redraw()
    }

    // MARK: Labels

    private func rebuildLabels() {
        labelViews.forEach { $0.removeFromSuperview() }
        labelViews = (scene?.labels ?? []).map { l in
            let v = UILabel()
            v.text = l.text
            v.font = .systemFont(ofSize: l.size * 0.8, weight: .semibold)
            v.textColor = UIColor(red: CGFloat((l.colour >> 16) & 255) / 255, green: CGFloat((l.colour >> 8) & 255) / 255,
                                  blue: CGFloat(l.colour & 255) / 255, alpha: 1)
            v.backgroundColor = UIColor(red: 16 / 255, green: 25 / 255, blue: 30 / 255, alpha: 0.55)
            v.textAlignment = .center
            v.sizeToFit()
            v.bounds.size.width += 8
            v.isHidden = true
            overlay.addSubview(v)
            return v
        }
    }

    private func frameDrawn(_ fps: Int) {
        if fps != lastFps {
            lastFps = fps
            onFps?(fps)
        }
        guard let scene else { return }
        let vp = camera.viewProjection()
        let s = mtkView.contentScaleFactor
        for (k, l) in scene.labels.enumerated() where k < labelViews.count {
            let v = labelViews[k]
            guard visible.contains(l.layer), let p = camera.project(vp, l.x, l.y, l.z) else {
                v.isHidden = true
                continue
            }
            v.isHidden = false
            v.center = CGPoint(x: p.x / s, y: p.y / s)
        }
    }

    // MARK: Gestures

    private func installGestures() {
        let rotate = UIPanGestureRecognizer(target: self, action: #selector(onRotate(_:)))
        rotate.maximumNumberOfTouches = 1
        let pan = UIPanGestureRecognizer(target: self, action: #selector(onPan(_:)))
        pan.minimumNumberOfTouches = 2
        let pinch = UIPinchGestureRecognizer(target: self, action: #selector(onPinch(_:)))
        let double = UITapGestureRecognizer(target: self, action: #selector(onDoubleTap(_:)))
        double.numberOfTapsRequired = 2
        let tap = UITapGestureRecognizer(target: self, action: #selector(onTap(_:)))
        tap.require(toFail: double)
        for g in [rotate, pan, pinch, double, tap] as [UIGestureRecognizer] {
            g.delegate = self
            mtkView.addGestureRecognizer(g)
        }
    }

    func gestureRecognizer(_ g: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool {
        // Two-finger pan and pinch run together; the one-finger rotate stays alone.
        (g is UIPinchGestureRecognizer && other is UIPanGestureRecognizer) || (g is UIPanGestureRecognizer && other is UIPinchGestureRecognizer)
    }

    @objc private func onRotate(_ g: UIPanGestureRecognizer) {
        if g.state == .began { camera.cancelFlight() }
        let t = g.translation(in: mtkView)
        camera.rotate(Double(t.x), Double(t.y))
        g.setTranslation(.zero, in: mtkView)
        redraw()
    }

    @objc private func onPan(_ g: UIPanGestureRecognizer) {
        if g.state == .began { camera.cancelFlight() }
        let t = g.translation(in: mtkView)
        camera.pan(Double(t.x), Double(t.y))
        g.setTranslation(.zero, in: mtkView)
        redraw()
    }

    @objc private func onPinch(_ g: UIPinchGestureRecognizer) {
        if g.state == .began { camera.cancelFlight() }
        if g.scale > 0 { camera.zoom(1 / Double(g.scale)) }
        g.scale = 1
        redraw()
    }

    @objc private func onDoubleTap(_ g: UITapGestureRecognizer) {
        let p = g.location(in: mtkView)
        let s = mtkView.contentScaleFactor
        camera.flyToPoint(Double(p.x * s), Double(p.y * s))
        onTapAirport?(nil)
        redraw()
    }

    @objc private func onTap(_ g: UITapGestureRecognizer) {
        let p = g.location(in: mtkView)
        onTapAirport?(pickAirport(at: p, radius: 24))
    }

    /// The airport dot nearest a tap (points) within `radius` points, as its index.
    private func pickAirport(at p: CGPoint, radius: Double) -> Int? {
        guard let scene, visible.contains("airports") else { return nil }
        let vp = camera.viewProjection()
        let s = Double(mtkView.contentScaleFactor)
        var best: Int?
        var bestD = radius
        let ap = scene.airportPositions
        for k in scene.airports.indices {
            guard let q = camera.project(vp, ap[k * 3], ap[k * 3 + 1], ap[k * 3 + 2]) else { continue }
            let d = hypot(q.x / s - Double(p.x), q.y / s - Double(p.y))
            if d <= bestD { bestD = d; best = k }
        }
        return best
    }
}

/// SwiftUI wrapper of the canvas. The coordinator keeps the UIView so the screen's buttons
/// (presets, zoom) can drive the camera.
struct A3DSceneRepresentable: UIViewRepresentable {
    let controller: A3DSceneController
    let scene: A3DBuiltScene?
    let visible: Set<String>
    let wind: A3DWind?
    var seasonal: A3DSeasonal? = nil
    let reducedMotion: Bool
    let token: Int

    func makeUIView(context: Context) -> A3DSceneUIView {
        let v = A3DSceneUIView(frame: .zero)
        controller.attach(v)
        return v
    }

    func updateUIView(_ v: A3DSceneUIView, context: Context) {
        v.update(scene: scene, visible: visible, wind: wind, seasonal: seasonal, reducedMotion: reducedMotion, token: token)
    }
}

/// Handle from the SwiftUI screen to the canvas: camera moves and the tap/fps callbacks.
@Observable
final class A3DSceneController {
    @ObservationIgnored private weak var view: A3DSceneUIView?
    /// Index of the tapped airport in the drawn scene.
    var tappedAirport: Int?
    var fps: Int?

    func attach(_ v: A3DSceneUIView) {
        view = v
        v.onTapAirport = { [weak self] i in self?.tappedAirport = i }
        v.onFps = { [weak self] f in self?.fps = f }
    }

    var orbit: A3DOrbit { view?.camera.orbit ?? .overview }

    /// The canvas aspect (width / height), for the route cameras; nil before layout.
    var aspect: Double? {
        guard let v = view, v.bounds.width > 0, v.bounds.height > 0 else { return nil }
        return Double(v.bounds.width / v.bounds.height)
    }

    func fly(_ o: A3DOrbit) {
        view?.camera.fly(o)
        view?.redraw()
    }

    func zoomBy(_ f: Double) {
        view?.camera.zoomBy(f)
        view?.redraw()
    }
}
