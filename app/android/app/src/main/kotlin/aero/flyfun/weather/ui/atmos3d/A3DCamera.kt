package aero.flyfun.weather.ui.atmos3d

import aero.flyfun.weather.model.atmos3d.A3DOrbit
import android.opengl.Matrix
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin

/**
 * Orbit camera of the 3D Synoptic view (#1088), the web scene's: drag rotates, two fingers pan and
 * pinch, double tap flies to the ground point one zoom step closer, presets fly with an ease.
 * Touched from the UI thread (gestures) and the GL thread (drawing), hence the lock.
 */
class A3DCamera {
    private val lock = Any()
    private var orb = A3DOrbit.OVERVIEW
    private var goal: A3DOrbit? = null
    private var width = 1
    private var height = 1

    /** Screen density, to keep the web's per-CSS-pixel gesture rates. */
    var density = 1f

    val orbit: A3DOrbit get() = synchronized(lock) { orb }
    val target: A3DOrbit get() = synchronized(lock) { goal ?: orb }
    val aspect: Double get() = synchronized(lock) { width.toDouble() / max(1, height) }
    val viewHeightPx: Int get() = synchronized(lock) { height }

    fun setSize(w: Int, h: Int) = synchronized(lock) { width = max(1, w); height = max(1, h) }

    fun cancelFlight() = synchronized(lock) { goal = null }

    fun fly(o: A3DOrbit) = synchronized(lock) { goal = o }

    val flying: Boolean get() = synchronized(lock) { goal != null }

    /** Ease toward the goal (8 % per frame, as the web); false when there is none. */
    fun stepFlight(): Boolean = synchronized(lock) {
        val g = goal ?: return false
        fun ease(a: Double, b: Double): Double = if (abs(b - a) > 1e-3) a + (b - a) * 0.08 else b
        val n = A3DOrbit(ease(orb.tx, g.tx), ease(orb.ty, g.ty), ease(orb.tz, g.tz), ease(orb.r, g.r), ease(orb.th, g.th), ease(orb.ph, g.ph))
        orb = n
        if (n == g) goal = null
        true
    }

    /** One-finger drag, in screen pixels. */
    fun rotate(dxPx: Float, dyPx: Float) = synchronized(lock) {
        val dx = dxPx / density
        val dy = dyPx / density
        orb = orb.copy(th = orb.th - dx * 0.006, ph = min(A3DOrbit.PH_MAX, max(A3DOrbit.PH_MIN, orb.ph - dy * 0.005)))
    }

    /** Move the view centre by a screen offset (drag the map). */
    fun pan(dxPx: Float, dyPx: Float) = synchronized(lock) { orb = panned(orb, dxPx / density, dyPx / density) }

    private fun panned(o: A3DOrbit, dx: Float, dy: Float): A3DOrbit {
        val s = o.r * 0.0016
        val c = cos(o.th)
        val n = sin(o.th)
        return o.copy(tx = o.tx - (dx * c - dy * n) * s, tz = o.tz - (-dx * n - dy * c) * s)
    }

    /** Pinch: distance x [f] (< 1 in). */
    fun zoom(f: Double) = synchronized(lock) {
        orb = orb.copy(r = min(A3DOrbit.R_MAX, max(A3DOrbit.R_MIN, orb.r * f)))
    }

    /** +/- buttons: zoom by a factor, eased like a preset. */
    fun zoomBy(f: Double) = synchronized(lock) {
        val from = goal ?: orb
        goal = from.copy(r = min(A3DOrbit.R_MAX, max(A3DOrbit.R_MIN, from.r * f)))
    }

    /** Double tap: fly to centre the ground under (x, y), one zoom step closer. */
    fun flyToPoint(x: Float, y: Float) {
        val p = groundAt(x, y) ?: return
        synchronized(lock) {
            val from = goal ?: orb
            goal = from.copy(tx = p[0], tz = p[2], ty = min(10.0, max(0.0, p[1])), r = max(A3DOrbit.R_MIN, from.r * 0.6))
        }
    }

    fun viewMatrix(): FloatArray = synchronized(lock) {
        val m = FloatArray(16)
        val e = orb.position()
        Matrix.setLookAtM(
            m, 0, e[0].toFloat(), e[1].toFloat(), e[2].toFloat(),
            orb.tx.toFloat(), orb.ty.toFloat(), orb.tz.toFloat(), 0f, 1f, 0f,
        )
        m
    }

    fun projectionMatrix(): FloatArray = synchronized(lock) {
        FloatArray(16).also { Matrix.perspectiveM(it, 0, A3DOrbit.FOV_DEG.toFloat(), width.toFloat() / height, NEAR, FAR) }
    }

    fun viewProjection(): FloatArray {
        val out = FloatArray(16)
        Matrix.multiplyMM(out, 0, projectionMatrix(), 0, viewMatrix(), 0)
        return out
    }

    /** Screen position (px) of a scene point under [vp], or null behind the camera. */
    fun project(vp: FloatArray, x: Float, y: Float, z: Float): FloatArray? {
        val v = floatArrayOf(x, y, z, 1f)
        val o = FloatArray(4)
        Matrix.multiplyMV(o, 0, vp, 0, v, 0)
        if (o[3] <= 1e-4f) return null
        val (w, h) = synchronized(lock) { width to height }
        return floatArrayOf((o[0] / o[3] * 0.5f + 0.5f) * w, (0.5f - o[1] / o[3] * 0.5f) * h)
    }

    /** The point at the view target's height under a screen point; null when the ray points at the sky. */
    fun groundAt(x: Float, y: Float): DoubleArray? {
        val vp = viewProjection()
        val inv = FloatArray(16)
        if (!Matrix.invertM(inv, 0, vp, 0)) return null
        val (w, h, ty) = synchronized(lock) { Triple(width, height, orb.ty) }
        val nx = x / w * 2 - 1
        val ny = 1 - y / h * 2
        fun unproject(z: Float): DoubleArray {
            val o = FloatArray(4)
            Matrix.multiplyMV(o, 0, inv, 0, floatArrayOf(nx, ny, z, 1f), 0)
            return doubleArrayOf((o[0] / o[3]).toDouble(), (o[1] / o[3]).toDouble(), (o[2] / o[3]).toDouble())
        }
        val a = unproject(-1f)
        val b = unproject(1f)
        val dy = b[1] - a[1]
        if (abs(dy) < 1e-9) return null
        val t = (ty - a[1]) / dy
        if (t < 0) return null
        return doubleArrayOf(a[0] + (b[0] - a[0]) * t, ty, a[2] + (b[2] - a[2]) * t)
    }

    companion object {
        const val NEAR = 1f
        const val FAR = 3000f
    }
}
