import SwiftUI
import UIKit

/// Two-finger pinch / pan for the Explore view (#963), via UIKit because
/// SwiftUI's `MagnifyGesture` does not report the fingers' centroid as they
/// move, and the zoom must stay anchored under them. One recognizer covers
/// both: the centroid drives the pan, the scale the zoom (`ExploreMath`).
/// A second, two-finger pan recognizer reports the same events when the
/// fingers move without spreading (the pinch recognizer may not begin then).
struct ExplorePinchGesture: UIGestureRecognizerRepresentable {
    enum Phase { case began, changed, ended }
    /// (phase, scale since the gesture began, centroid in the view's space)
    let onChange: @MainActor (Phase, CGFloat, CGPoint) -> Void

    func makeUIGestureRecognizer(context: Context) -> UIPinchGestureRecognizer {
        let recognizer = UIPinchGestureRecognizer()
        recognizer.delegate = context.coordinator
        return recognizer
    }

    func handleUIGestureRecognizerAction(_ recognizer: UIPinchGestureRecognizer, context: Context) {
        let location = context.converter.localLocation
        switch recognizer.state {
        case .began: onChange(.began, recognizer.scale, location)
        case .changed: onChange(.changed, recognizer.scale, location)
        case .ended, .cancelled, .failed: onChange(.ended, recognizer.scale, location)
        default: break
        }
    }

    func makeCoordinator(converter: CoordinateSpaceConverter) -> SimultaneousDelegate {
        SimultaneousDelegate()
    }
}

/// Two-finger pan with no scale change (see `ExplorePinchGesture`).
struct ExploreTwoFingerPanGesture: UIGestureRecognizerRepresentable {
    let onChange: @MainActor (ExplorePinchGesture.Phase, CGPoint) -> Void

    func makeUIGestureRecognizer(context: Context) -> UIPanGestureRecognizer {
        let recognizer = UIPanGestureRecognizer()
        recognizer.minimumNumberOfTouches = 2
        recognizer.maximumNumberOfTouches = 2
        recognizer.delegate = context.coordinator
        return recognizer
    }

    func handleUIGestureRecognizerAction(_ recognizer: UIPanGestureRecognizer, context: Context) {
        let location = context.converter.localLocation
        switch recognizer.state {
        case .began: onChange(.began, location)
        case .changed: onChange(.changed, location)
        case .ended, .cancelled, .failed: onChange(.ended, location)
        default: break
        }
    }

    func makeCoordinator(converter: CoordinateSpaceConverter) -> SimultaneousDelegate {
        SimultaneousDelegate()
    }
}

/// Lets the pinch, the two-finger pan and SwiftUI's own gestures run together.
final class SimultaneousDelegate: NSObject, UIGestureRecognizerDelegate {
    func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer,
                           shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool {
        true
    }
}

/// Tracks one two-finger gesture across both recognizers: whichever reports
/// first owns it, so the pan and the pinch never fight over the window.
@MainActor
final class ExploreGestureTracker {
    enum Owner { case pinch, pan }
    private(set) var owner: Owner?
    private(set) var startCentroid: CGPoint = .zero
    var isActive: Bool { owner != nil }

    /// Returns true when `who` may drive the window for this event.
    func accept(_ who: Owner, phase: ExplorePinchGesture.Phase, centroid: CGPoint) -> Bool {
        switch phase {
        case .began:
            if owner == nil || who == .pinch {
                // A pinch that starts after a pan takes over (it carries scale).
                let restart = owner != who
                owner = who
                if restart { startCentroid = centroid }
                return true
            }
            return false
        case .changed:
            return owner == who
        case .ended:
            guard owner == who else { return false }
            owner = nil
            return true
        }
    }

    /// Re-anchor after a hand-over (the new owner's start is "now").
    func rebase(centroid: CGPoint) { startCentroid = centroid }
}
