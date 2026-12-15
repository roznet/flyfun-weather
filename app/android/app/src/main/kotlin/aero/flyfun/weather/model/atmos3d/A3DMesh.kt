package aero.flyfun.weather.model.atmos3d

/*
 * Engine-neutral draw batches of the 3D Synoptic view (#1088). The scene builder turns a step
 * into these; the platform renderer (OpenGL ES here, Metal on iOS) only uploads and draws them.
 * Everything the web draws is one of three things: unlit vertex-coloured triangles, 1 px lines,
 * or camera-facing textured points, with blending and a draw order.
 */

enum class A3DPrimitive { TRIANGLES, LINES, POINTS }

enum class A3DCull { NONE, BACK, FRONT }

/** Point sprite textures: a soft radial puff, or a disc with a dark ring (airports). */
enum class A3DSprite { SOFT, DISC }

class A3DBatch(
    /** Visibility key: a layer key ("clouds", "fronts", ...) or "base" (always shown). */
    val layer: String,
    val primitive: A3DPrimitive,
    /** x, y, z per vertex, scene units. */
    val positions: FloatArray,
    /** r, g, b, a per vertex, linear colour. */
    val colors: FloatArray,
    /** Triangle or line indices; null = draw vertices in order. */
    val indices: IntArray? = null,
    /** Points only: world size per point (three.js `size * psize`, size-attenuated). */
    val pointSizes: FloatArray? = null,
    val sprite: A3DSprite? = null,
    val transparent: Boolean = false,
    val depthWrite: Boolean = true,
    val depthTest: Boolean = true,
    val cull: A3DCull = A3DCull.NONE,
    val additive: Boolean = false,
    /** Points only: fragments under this alpha are discarded (three.js `alphaTest`). */
    val alphaTest: Float = 0f,
    /** Draw order (three.js `renderOrder`): lower first; opaque batches go before transparent ones. */
    val order: Int = 0,
    /** Fronts: the level this batch belongs to; null for bands between levels. */
    val frontLevel: Int? = null,
    /** Falling precipitation (#1099), lines only: (span, seed, speed, tail) per vertex, scene
     *  units; the positions are the drop's ground point. The renderer's shader places each vertex
     *  from these and the time, so nothing is uploaded per frame. Null for other batches. */
    val fall: FloatArray? = null,
    /** Sideways sway of a falling batch, scene units (snow types), 0 for none. */
    val fallSway: Float = 0f,
) {
    /** Colour multiplier (rgb) and opacity factor (a), changed per frame by lightning. */
    val tint: FloatArray = floatArrayOf(1f, 1f, 1f, 1f)

    /** Set by animated batches (wind) when the renderer must upload again. */
    @Volatile var revision: Int = 0

    val vertexCount: Int get() = positions.size / 3
}

/** A text label drawn as a 2D overlay at a projected scene point. */
data class A3DLabel(
    val layer: String,
    val text: String,
    /** sRGB colour, 0xRRGGBB. */
    val colour: Int,
    /** Font size in points (web label `size`). */
    val size: Float,
    val x: Float,
    val y: Float,
    val z: Float,
)

/** One airport dot, for the 3D layer and for tapping. */
data class A3DAirportDot(
    val icao: String,
    val lat: Double,
    val lon: Double,
    val category: String,
    val ceilingFt: Double?,
    val visibilityM: Double?,
)

/** A built step: batches, labels, and the animated parts the renderer drives each frame. */
class A3DBuiltScene(
    val batches: List<A3DBatch>,
    val labels: List<A3DLabel>,
    val lightning: A3DLightning?,
    /** Scene position of each airport dot, same order as the dots (for tapping). */
    val airportPositions: FloatArray,
    val airports: List<A3DAirportDot>,
    val puffCount: Int,
    /** The height function the wind layer places its ribbons with. */
    val heightAt: (Double, Double, Double) -> Double,
    /** The flight's ends and drawn heights, for the route cameras (#1089); null without a route. */
    val routeFrame: A3DRouteFrame? = null,
    /** Falling drops drawn (#1099); the renderer keeps its loop running while they are shown. */
    val dropCount: Int = 0,
)
