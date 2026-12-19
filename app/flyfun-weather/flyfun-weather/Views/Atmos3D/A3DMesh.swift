import Foundation

// Engine-neutral draw batches of the 3D Synoptic view (#1088). The scene builder turns a step
// into these; the platform renderer (Metal here, OpenGL ES on Android) only uploads and draws them.
// Everything the web draws is one of three things: unlit vertex-coloured triangles, 1 px lines,
// or camera-facing textured points, with blending and a draw order.

nonisolated enum A3DPrimitive: Sendable { case triangles, lines, points }

nonisolated enum A3DCull: Sendable { case none, back, front }

/// Point sprite textures: a soft radial puff, or a disc with a dark ring (airports).
nonisolated enum A3DSprite: Sendable { case soft, disc }

nonisolated final class A3DBatch: @unchecked Sendable {
    /// Visibility key: a layer key ("clouds", "fronts", ...) or "base" (always shown).
    let layer: String
    let primitive: A3DPrimitive
    /// x, y, z per vertex, scene units. Mutable for animated batches (wind, lightning halos).
    var positions: [Float]
    /// r, g, b, a per vertex, linear colour.
    var colors: [Float]
    /// Triangle or line indices; nil = draw vertices in order.
    let indices: [UInt32]?
    /// Points only: world size per point (three.js `size * psize`, size-attenuated). Mutable for
    /// animated point batches (the seasonal visitor's trail, #1111); the count must not change.
    var pointSizes: [Float]?
    let sprite: A3DSprite?
    let transparent: Bool
    let depthWrite: Bool
    let depthTest: Bool
    let cull: A3DCull
    let additive: Bool
    /// Points only: fragments under this alpha are discarded (three.js `alphaTest`).
    let alphaTest: Float
    /// Draw order (three.js `renderOrder`): lower first; opaque batches go before transparent ones.
    let order: Int
    /// Fronts: the level this batch belongs to; nil for bands between levels.
    let frontLevel: Int?
    /// Falling precipitation (#1099), lines only: (span, seed, speed, tail) per vertex, scene
    /// units; the positions are the drop's ground point. The renderer's shader places each
    /// vertex from these and the time, so nothing is uploaded per frame. Nil for other batches.
    let fall: [Float]?
    /// Sideways sway of a falling batch, scene units (snow types), 0 for none.
    let fallSway: Float

    /// Colour multiplier (rgb) and opacity factor (a), changed per frame by lightning.
    var tint = SIMD4<Float>(1, 1, 1, 1)
    /// Bumped by animated batches (wind) when the renderer must upload again.
    var revision = 0

    var vertexCount: Int { positions.count / 3 }

    init(
        _ layer: String, _ primitive: A3DPrimitive, positions: [Float], colors: [Float], indices: [UInt32]? = nil,
        pointSizes: [Float]? = nil, sprite: A3DSprite? = nil, transparent: Bool = false, depthWrite: Bool = true,
        depthTest: Bool = true, cull: A3DCull = .none, additive: Bool = false, alphaTest: Float = 0, order: Int = 0,
        frontLevel: Int? = nil, fall: [Float]? = nil, fallSway: Float = 0
    ) {
        self.layer = layer
        self.primitive = primitive
        self.positions = positions
        self.colors = colors
        self.indices = indices
        self.pointSizes = pointSizes
        self.sprite = sprite
        self.transparent = transparent
        self.depthWrite = depthWrite
        self.depthTest = depthTest
        self.cull = cull
        self.additive = additive
        self.alphaTest = alphaTest
        self.order = order
        self.frontLevel = frontLevel
        self.fall = fall
        self.fallSway = fallSway
    }
}

/// A text label drawn as a 2D overlay at a projected scene point.
nonisolated struct A3DLabel: Sendable {
    let layer: String
    let text: String
    /// sRGB colour, 0xRRGGBB.
    let colour: Int
    /// Font size in points (web label `size`).
    let size: Double
    let x, y, z: Float
}

/// One airport dot, for the 3D layer and for tapping.
nonisolated struct A3DAirportDot: Sendable, Equatable {
    let icao: String
    let lat, lon: Double
    let category: String
    let ceilingFt: Double?
    let visibilityM: Double?
}

/// A built step: batches, labels, and the animated parts the renderer drives each frame.
nonisolated final class A3DBuiltScene: @unchecked Sendable {
    let batches: [A3DBatch]
    let labels: [A3DLabel]
    let lightning: A3DLightning?
    /// Scene position of each airport dot, same order as the dots (for tapping).
    let airportPositions: [Float]
    let airports: [A3DAirportDot]
    let puffCount: Int
    /// Falling drops drawn (#1099); the renderer keeps its loop running while they are shown.
    let dropCount: Int
    /// The height function the wind layer places its ribbons with.
    let heightAt: @Sendable (Double, Double, Double) -> Double
    /// The flight's ends and drawn heights, for the route cameras (#1089); nil without a route.
    let routeFrame: A3DRouteFrame?

    init(
        batches: [A3DBatch], labels: [A3DLabel], lightning: A3DLightning?, airportPositions: [Float],
        airports: [A3DAirportDot], puffCount: Int, dropCount: Int = 0, heightAt: @escaping @Sendable (Double, Double, Double) -> Double,
        routeFrame: A3DRouteFrame? = nil
    ) {
        self.routeFrame = routeFrame
        self.batches = batches
        self.labels = labels
        self.lightning = lightning
        self.airportPositions = airportPositions
        self.airports = airports
        self.puffCount = puffCount
        self.dropCount = dropCount
        self.heightAt = heightAt
    }
}
