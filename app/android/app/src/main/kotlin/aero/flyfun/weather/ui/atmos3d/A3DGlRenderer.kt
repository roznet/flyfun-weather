package aero.flyfun.weather.ui.atmos3d

import aero.flyfun.weather.model.atmos3d.A3DBatch
import aero.flyfun.weather.model.atmos3d.A3DBuiltScene
import aero.flyfun.weather.model.atmos3d.A3DColour
import aero.flyfun.weather.model.atmos3d.A3DCull
import aero.flyfun.weather.model.atmos3d.A3DPaper
import aero.flyfun.weather.model.atmos3d.A3DPrimitive
import aero.flyfun.weather.model.atmos3d.A3DSeasonal
import aero.flyfun.weather.model.atmos3d.A3DSprite
import aero.flyfun.weather.model.atmos3d.A3DStyle
import aero.flyfun.weather.model.atmos3d.A3DWind
import android.opengl.GLES30
import android.opengl.GLSurfaceView
import android.os.SystemClock
import android.util.Log
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.nio.IntBuffer
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min

/**
 * OpenGL ES 3 renderer of the 3D Synoptic view (#1088). Draws the engine-neutral batches of
 * [A3DBuiltScene] the way the web's three.js scene does: unlit vertex colours, 1 px lines,
 * size-attenuated textured points, linear fog, alpha blending in draw order, and the linear ->
 * sRGB step at output. Renders on demand: a frame is drawn when something changed, and the loop
 * keeps going only while a flight, the wind, lightning or falling precipitation animates.
 */
class A3DGlRenderer(
    private val camera: A3DCamera,
    private val requestRender: () -> Unit,
    /** Called on the GL thread after every drawn frame (the label overlay follows the camera). */
    private val onFrame: (fps: Int) -> Unit,
) : GLSurfaceView.Renderer {

    /** `fall`: falling precipitation's (span, seed, speed, tail) per vertex (#1099), else 0. */
    private class Gpu(val pos: Int, val col: Int, val size: Int, val idx: Int, val fall: Int, var count: Int, var revision: Int)

    @Volatile private var pending: A3DBuiltScene? = null
    @Volatile private var pendingClear = false
    private var scene: A3DBuiltScene? = null
    private var drawList: List<A3DBatch> = emptyList()
    private val gpu = HashMap<A3DBatch, Gpu>()

    /** Layer keys shown ("base" always). */
    @Volatile var visible: Set<String> = emptySet()

    /** The wind ribbons, stepped here each frame; null = off. */
    @Volatile var wind: A3DWind? = null

    /** The seasonal visitor (#1111), stepped here each frame while shown; null = none. */
    @Volatile var seasonal: A3DSeasonal? = null

    @Volatile var reducedMotion = false

    private var meshProg = 0
    private var pointProg = 0
    private var fallProg = 0

    /** Clock of the falling precipitation (#1099); held at 0 with reduced motion. */
    private val fallT0 = SystemClock.uptimeMillis()
    private var fallTime = 0f
    private val tex = IntArray(2)
    private var maxPointSize = 256f
    private var lastMs = 0L
    private var frames = 0
    private var fpsT0 = 0L
    private var fps = 0

    fun setScene(s: A3DBuiltScene) {
        pending = s
        requestRender()
    }

    fun clearScene() {
        pendingClear = true
        requestRender()
    }

    override fun onSurfaceCreated(gl: GL10?, config: EGLConfig?) {
        gpu.clear() // a new context: every buffer is gone
        meshProg = program(MESH_VS, MESH_FS)
        pointProg = program(POINT_VS, POINT_FS)
        fallProg = program(FALL_VS, MESH_FS)
        GLES30.glGenTextures(2, tex, 0)
        upload(tex[0], softTexture())
        upload(tex[1], discTexture())
        val range = FloatArray(2)
        GLES30.glGetFloatv(GLES30.GL_ALIASED_POINT_SIZE_RANGE, range, 0)
        maxPointSize = max(16f, range[1])
        lastMs = SystemClock.uptimeMillis()
        fpsT0 = lastMs
    }

    override fun onSurfaceChanged(gl: GL10?, width: Int, height: Int) {
        GLES30.glViewport(0, 0, width, height)
        camera.setSize(width, height)
    }

    override fun onDrawFrame(gl: GL10?) {
        val now = SystemClock.uptimeMillis()
        val dt = min(0.05, (now - lastMs) / 1000.0)
        lastMs = now
        if (pendingClear) {
            pendingClear = false
            release()
            scene = null
            drawList = emptyList()
        }
        pending?.let {
            pending = null
            release()
            scene = it
            drawList = it.batches.sortedWith(compareBy({ b -> b.transparent }, { b -> b.order }))
        }
        var animating = camera.stepFlight()
        val w = wind
        if (w != null && w.active && "wind" in visible && scene != null) {
            w.radius = camera.orbit.r
            w.step(dt)
            animating = true
        }
        val sv = seasonal
        val seasonalOn = sv != null && sv.active && A3DSeasonal.LAYER in visible && scene != null
        if (seasonalOn && sv != null) {
            sv.radius = camera.orbit.r
            sv.step(dt)
            if (sv.moving) animating = true
        }
        val fx = scene?.lightning
        if (fx != null && "convection" in visible) {
            fx.reducedMotion = reducedMotion
            fx.update(now.toDouble())
            if (fx.active) animating = true
        }
        // Falling precipitation: only the time uniform changes (#1099).
        fallTime = if (reducedMotion) 0f else (((now - fallT0) / 1000.0) % A3DStyle.PRECIP_TIME_WRAP_S).toFloat()
        if (!reducedMotion && (scene?.dropCount ?: 0) > 0 && "precip" in visible) animating = true

        val bg = A3DColour.linear(A3DPaper.BG_HEX)
        val bgOut = A3DColour.srgb8(bg)
        GLES30.glClearColor(bgOut[0] / 255f, bgOut[1] / 255f, bgOut[2] / 255f, 1f)
        GLES30.glDepthMask(true)
        GLES30.glClear(GLES30.GL_COLOR_BUFFER_BIT or GLES30.GL_DEPTH_BUFFER_BIT)
        if (scene != null) {
            val view = camera.viewMatrix()
            val vp = camera.viewProjection()
            // Fog of the web scene: 380 .. 900 scene units, background colour.
            val fog = floatArrayOf(bg[0], bg[1], bg[2])
            var extra = emptyList<A3DBatch>()
            if (w != null && w.active && "wind" in visible) extra = extra + w.batch
            if (seasonalOn && sv != null) extra = extra + sv.batches
            val list = if (extra.isNotEmpty()) {
                (drawList + extra).sortedWith(compareBy({ b -> b.transparent }, { b -> b.order }))
            } else {
                drawList
            }
            for (b in list) {
                if (b.layer != "base" && b.layer !in visible) continue
                if (b.tint[3] <= 0f) continue
                draw(b, vp, view, fog)
            }
        }
        frames++
        if (now - fpsT0 >= 1000) {
            fps = Math.round(frames * 1000f / (now - fpsT0))
            frames = 0
            fpsT0 = now
        }
        onFrame(fps)
        if (animating) requestRender()
    }

    private fun draw(b: A3DBatch, vp: FloatArray, view: FloatArray, fog: FloatArray) {
        val g = gpuFor(b) ?: return
        if (g.count == 0) return
        val points = b.primitive == A3DPrimitive.POINTS
        val falling = g.fall != 0
        val prog = if (points) pointProg else if (falling) fallProg else meshProg
        GLES30.glUseProgram(prog)
        GLES30.glUniformMatrix4fv(GLES30.glGetUniformLocation(prog, "uMvp"), 1, false, vp, 0)
        GLES30.glUniformMatrix4fv(GLES30.glGetUniformLocation(prog, "uView"), 1, false, view, 0)
        GLES30.glUniform4fv(GLES30.glGetUniformLocation(prog, "uTint"), 1, b.tint, 0)
        GLES30.glUniform3fv(GLES30.glGetUniformLocation(prog, "uFog"), 1, fog, 0)
        GLES30.glUniform2f(GLES30.glGetUniformLocation(prog, "uFogRange"), FOG_NEAR, FOG_FAR)
        if (points) {
            GLES30.glUniform1f(GLES30.glGetUniformLocation(prog, "uPointScale"), camera.viewHeightPx / 2f)
            GLES30.glUniform1f(GLES30.glGetUniformLocation(prog, "uMaxPoint"), maxPointSize)
            GLES30.glUniform1f(GLES30.glGetUniformLocation(prog, "uAlphaTest"), b.alphaTest)
            GLES30.glActiveTexture(GLES30.GL_TEXTURE0)
            GLES30.glBindTexture(GLES30.GL_TEXTURE_2D, if (b.sprite == A3DSprite.DISC) tex[1] else tex[0])
            GLES30.glUniform1i(GLES30.glGetUniformLocation(prog, "uTex"), 0)
        }
        if (falling) {
            GLES30.glUniform1f(GLES30.glGetUniformLocation(prog, "uTime"), fallTime)
            GLES30.glUniform1f(GLES30.glGetUniformLocation(prog, "uSway"), b.fallSway)
        }
        // State: depth, blending, culling.
        GLES30.glEnable(GLES30.GL_DEPTH_TEST)
        GLES30.glDepthFunc(if (b.depthTest) GLES30.GL_LEQUAL else GLES30.GL_ALWAYS)
        GLES30.glDepthMask(b.depthWrite)
        if (b.transparent || b.additive) {
            GLES30.glEnable(GLES30.GL_BLEND)
            if (b.additive) {
                GLES30.glBlendFuncSeparate(GLES30.GL_SRC_ALPHA, GLES30.GL_ONE, GLES30.GL_ZERO, GLES30.GL_ONE)
            } else {
                GLES30.glBlendFuncSeparate(GLES30.GL_SRC_ALPHA, GLES30.GL_ONE_MINUS_SRC_ALPHA, GLES30.GL_ONE, GLES30.GL_ONE_MINUS_SRC_ALPHA)
            }
        } else {
            GLES30.glDisable(GLES30.GL_BLEND)
        }
        when (b.cull) {
            A3DCull.NONE -> GLES30.glDisable(GLES30.GL_CULL_FACE)
            A3DCull.BACK -> { GLES30.glEnable(GLES30.GL_CULL_FACE); GLES30.glCullFace(GLES30.GL_BACK) }
            A3DCull.FRONT -> { GLES30.glEnable(GLES30.GL_CULL_FACE); GLES30.glCullFace(GLES30.GL_FRONT) }
        }
        GLES30.glFrontFace(GLES30.GL_CCW)

        GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, g.pos)
        GLES30.glEnableVertexAttribArray(0)
        GLES30.glVertexAttribPointer(0, 3, GLES30.GL_FLOAT, false, 0, 0)
        GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, g.col)
        GLES30.glEnableVertexAttribArray(1)
        GLES30.glVertexAttribPointer(1, 4, GLES30.GL_FLOAT, false, 0, 0)
        if (points && g.size != 0) {
            GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, g.size)
            GLES30.glEnableVertexAttribArray(2)
            GLES30.glVertexAttribPointer(2, 1, GLES30.GL_FLOAT, false, 0, 0)
        } else if (falling) {
            GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, g.fall)
            GLES30.glEnableVertexAttribArray(2)
            GLES30.glVertexAttribPointer(2, 4, GLES30.GL_FLOAT, false, 0, 0)
        } else {
            GLES30.glDisableVertexAttribArray(2)
            GLES30.glVertexAttrib1f(2, 1f)
        }
        val mode = when (b.primitive) {
            A3DPrimitive.TRIANGLES -> GLES30.GL_TRIANGLES
            A3DPrimitive.LINES -> GLES30.GL_LINES
            A3DPrimitive.POINTS -> GLES30.GL_POINTS
        }
        if (g.idx != 0) {
            GLES30.glBindBuffer(GLES30.GL_ELEMENT_ARRAY_BUFFER, g.idx)
            GLES30.glDrawElements(mode, g.count, GLES30.GL_UNSIGNED_INT, 0)
        } else {
            GLES30.glDrawArrays(mode, 0, g.count)
        }
        GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, 0)
    }

    /** Upload a batch on first use, and again when an animated batch changed. */
    private fun gpuFor(b: A3DBatch): Gpu? {
        val have = gpu[b]
        if (have != null) {
            if (have.revision != b.revision) {
                GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, have.pos)
                GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, b.positions.size * 4, floats(b.positions), GLES30.GL_DYNAMIC_DRAW)
                GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, have.col)
                GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, b.colors.size * 4, floats(b.colors), GLES30.GL_DYNAMIC_DRAW)
                val ps = b.pointSizes
                if (ps != null && have.size != 0) {
                    // Animated point batches (the seasonal trail, #1111) change their sizes too.
                    GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, have.size)
                    GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, ps.size * 4, floats(ps), GLES30.GL_DYNAMIC_DRAW)
                }
                GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, 0)
                have.revision = b.revision
            }
            return have
        }
        if (b.positions.isEmpty()) return null
        val ids = IntArray(5)
        GLES30.glGenBuffers(5, ids, 0)
        GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, ids[0])
        GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, b.positions.size * 4, floats(b.positions), GLES30.GL_DYNAMIC_DRAW)
        GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, ids[1])
        GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, b.colors.size * 4, floats(b.colors), GLES30.GL_DYNAMIC_DRAW)
        val sizes = b.pointSizes
        if (sizes != null) {
            GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, ids[2])
            GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, sizes.size * 4, floats(sizes), GLES30.GL_STATIC_DRAW)
        }
        val fall = b.fall
        if (fall != null) {
            GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, ids[4])
            GLES30.glBufferData(GLES30.GL_ARRAY_BUFFER, fall.size * 4, floats(fall), GLES30.GL_STATIC_DRAW)
        }
        val idx = b.indices
        if (idx != null) {
            GLES30.glBindBuffer(GLES30.GL_ELEMENT_ARRAY_BUFFER, ids[3])
            GLES30.glBufferData(GLES30.GL_ELEMENT_ARRAY_BUFFER, idx.size * 4, ints(idx), GLES30.GL_STATIC_DRAW)
            GLES30.glBindBuffer(GLES30.GL_ELEMENT_ARRAY_BUFFER, 0)
        }
        GLES30.glBindBuffer(GLES30.GL_ARRAY_BUFFER, 0)
        val g = Gpu(ids[0], ids[1], if (sizes != null) ids[2] else 0, if (idx != null) ids[3] else 0,
            if (fall != null) ids[4] else 0, idx?.size ?: b.vertexCount, b.revision,
        )
        gpu[b] = g
        return g
    }

    /** Free every buffer of the drawn scene (the wind and seasonal batches are kept: they outlive steps). */
    private fun release() {
        val keep = listOfNotNull(wind?.batch) + (seasonal?.batches ?: emptyList())
        val it = gpu.entries.iterator()
        while (it.hasNext()) {
            val (b, g) = it.next()
            if (keep.any { it === b }) continue
            GLES30.glDeleteBuffers(5, intArrayOf(g.pos, g.col, g.size, g.idx, g.fall), 0)
            it.remove()
        }
    }

    private fun program(vs: String, fs: String): Int {
        fun shader(type: Int, src: String): Int {
            val s = GLES30.glCreateShader(type)
            GLES30.glShaderSource(s, src)
            GLES30.glCompileShader(s)
            val ok = IntArray(1)
            GLES30.glGetShaderiv(s, GLES30.GL_COMPILE_STATUS, ok, 0)
            if (ok[0] == 0) Log.e(TAG, "shader: ${GLES30.glGetShaderInfoLog(s)}")
            return s
        }
        val p = GLES30.glCreateProgram()
        GLES30.glAttachShader(p, shader(GLES30.GL_VERTEX_SHADER, vs))
        GLES30.glAttachShader(p, shader(GLES30.GL_FRAGMENT_SHADER, fs))
        GLES30.glBindAttribLocation(p, 0, "aPos")
        GLES30.glBindAttribLocation(p, 1, "aCol")
        GLES30.glBindAttribLocation(p, 2, "aSize")
        GLES30.glLinkProgram(p)
        val ok = IntArray(1)
        GLES30.glGetProgramiv(p, GLES30.GL_LINK_STATUS, ok, 0)
        if (ok[0] == 0) Log.e(TAG, "program: ${GLES30.glGetProgramInfoLog(p)}")
        return p
    }

    private fun upload(id: Int, rgba: ByteBuffer) {
        GLES30.glBindTexture(GLES30.GL_TEXTURE_2D, id)
        GLES30.glTexImage2D(GLES30.GL_TEXTURE_2D, 0, GLES30.GL_RGBA, SPRITE, SPRITE, 0, GLES30.GL_RGBA, GLES30.GL_UNSIGNED_BYTE, rgba)
        GLES30.glTexParameteri(GLES30.GL_TEXTURE_2D, GLES30.GL_TEXTURE_MIN_FILTER, GLES30.GL_LINEAR_MIPMAP_LINEAR)
        GLES30.glTexParameteri(GLES30.GL_TEXTURE_2D, GLES30.GL_TEXTURE_MAG_FILTER, GLES30.GL_LINEAR)
        GLES30.glTexParameteri(GLES30.GL_TEXTURE_2D, GLES30.GL_TEXTURE_WRAP_S, GLES30.GL_CLAMP_TO_EDGE)
        GLES30.glTexParameteri(GLES30.GL_TEXTURE_2D, GLES30.GL_TEXTURE_WRAP_T, GLES30.GL_CLAMP_TO_EDGE)
        GLES30.glGenerateMipmap(GLES30.GL_TEXTURE_2D)
    }

    companion object {
        private const val TAG = "A3DGlRenderer"
        private const val FOG_NEAR = 380f
        private const val FOG_FAR = 900f
        private const val SPRITE = 64

        private fun floats(a: FloatArray): FloatBuffer =
            ByteBuffer.allocateDirect(a.size * 4).order(ByteOrder.nativeOrder()).asFloatBuffer().put(a).also { it.position(0) }

        private fun ints(a: IntArray): IntBuffer =
            ByteBuffer.allocateDirect(a.size * 4).order(ByteOrder.nativeOrder()).asIntBuffer().put(a).also { it.position(0) }

        /** The web's soft puff: white, alpha 1 at the centre, .55 at 45 %, 0 at the edge (straight alpha). */
        fun softTexture(): ByteBuffer = sprite { r ->
            val t = r / 32.0
            val a = when {
                t <= 2 / 32.0 -> 1.0
                t <= 0.45 -> 1.0 + (0.55 - 1.0) * (t - 2 / 32.0) / (0.45 - 2 / 32.0)
                t <= 1.0 -> 0.55 * (1 - (t - 0.45) / 0.55)
                else -> 0.0
            }
            intArrayOf(255, 255, 255, (a * 255).toInt().coerceIn(0, 255))
        }

        /** The web's airport disc: white fill radius 27 with a dark 6 px ring (#14191d). */
        fun discTexture(): ByteBuffer = sprite { r ->
            val edge = (30.0 - r).coerceIn(0.0, 1.0)
            val ring = r > 24.0
            if (ring) intArrayOf(0x14, 0x19, 0x1d, (edge * 255).toInt()) else intArrayOf(255, 255, 255, 255)
        }

        private fun sprite(px: (Double) -> IntArray): ByteBuffer {
            val buf = ByteBuffer.allocateDirect(SPRITE * SPRITE * 4).order(ByteOrder.nativeOrder())
            for (y in 0 until SPRITE) for (x in 0 until SPRITE) {
                val c = px(hypot(x + 0.5 - 32, y + 0.5 - 32))
                for (k in 0 until 4) buf.put(c[k].toByte())
            }
            buf.position(0)
            return buf
        }

        private const val SRGB = """
vec3 toSrgb(vec3 c) {
    c = clamp(c, 0.0, 1.0);
    return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(vec3(0.0031308), c));
}
"""

        private const val MESH_VS = """#version 300 es
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec4 aCol;
uniform mat4 uMvp;
uniform mat4 uView;
out vec4 vCol;
out float vDepth;
void main() {
    vec4 v = uView * vec4(aPos, 1.0);
    vDepth = -v.z;
    vCol = aCol;
    gl_Position = uMvp * vec4(aPos, 1.0);
}
"""

        private const val MESH_FS = """#version 300 es
precision highp float;
in vec4 vCol;
in float vDepth;
uniform vec4 uTint;
uniform vec3 uFog;
uniform vec2 uFogRange;
out vec4 outColor;
$SRGB
void main() {
    vec3 c = vCol.rgb * uTint.rgb;
    c = mix(c, uFog, smoothstep(uFogRange.x, uFogRange.y, vDepth));
    outColor = vec4(toSrgb(c), vCol.a * uTint.a);
}
"""

        /** Falling precipitation (#1099): aPos is the drop's ground point, aFall = (span, seed,
         *  speed, tail). Same formula as the web's precip.ts and iOS's A3DMetalRenderer. */
        private const val FALL_VS = """#version 300 es
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec4 aCol;
layout(location = 2) in vec4 aFall;
uniform mat4 uMvp;
uniform mat4 uView;
uniform float uTime;
uniform float uSway;
out vec4 vCol;
out float vDepth;
void main() {
    vec3 q = aPos;
    float ph = fract(aFall.y + uTime * aFall.z / max(aFall.x, 1e-4));
    float head = q.y + aFall.x * (1.0 - ph);
    q.y = min(q.y + aFall.x, head + aFall.w);
    q.x += uSway * sin(uTime * 1.3 + aFall.y * 6.2832);
    q.z += uSway * sin(uTime * 0.9 + aFall.y * 4.7);
    vec4 v = uView * vec4(q, 1.0);
    vDepth = -v.z;
    vCol = aCol;
    gl_Position = uMvp * vec4(q, 1.0);
}
"""

        private const val POINT_VS = """#version 300 es
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec4 aCol;
layout(location = 2) in float aSize;
uniform mat4 uMvp;
uniform mat4 uView;
uniform float uPointScale;
uniform float uMaxPoint;
out vec4 vCol;
out float vDepth;
void main() {
    vec4 v = uView * vec4(aPos, 1.0);
    vDepth = -v.z;
    vCol = aCol;
    gl_Position = uMvp * vec4(aPos, 1.0);
    gl_PointSize = clamp(aSize * uPointScale / max(vDepth, 0.001), 1.0, uMaxPoint);
}
"""

        private const val POINT_FS = """#version 300 es
precision highp float;
in vec4 vCol;
in float vDepth;
uniform sampler2D uTex;
uniform vec4 uTint;
uniform vec3 uFog;
uniform vec2 uFogRange;
uniform float uAlphaTest;
out vec4 outColor;
$SRGB
void main() {
    vec4 t = texture(uTex, vec2(gl_PointCoord.x, 1.0 - gl_PointCoord.y));
    float a = vCol.a * t.a * uTint.a;
    if (a < uAlphaTest) discard;
    vec3 c = vCol.rgb * t.rgb * uTint.rgb;
    c = mix(c, uFog, smoothstep(uFogRange.x, uFogRange.y, vDepth));
    outColor = vec4(toSrgb(c), a);
}
"""
    }
}
