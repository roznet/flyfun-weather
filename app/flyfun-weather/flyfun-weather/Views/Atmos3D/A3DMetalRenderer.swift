import MetalKit
import OSLog
import QuartzCore
import UIKit

/// Metal renderer of the 3D Synoptic view (#1088). Draws the engine-neutral batches of
/// `A3DBuiltScene` the way the web's three.js scene does: unlit vertex colours, 1 px lines,
/// size-attenuated textured points, linear fog, alpha blending in draw order, and the linear ->
/// sRGB step at output (the drawable is a plain, non-sRGB format, so blending happens on sRGB
/// values exactly as WebGL does). Renders on demand: the view is paused unless a flight, the wind,
/// lightning or falling precipitation animates. Same pipeline as the Android `A3DGlRenderer.kt`.
final class A3DMetalRenderer: NSObject, MTKViewDelegate {
    private static let logger = Logger(subsystem: "aero.flyfun.weather", category: "Atmos3D")

    private struct Gpu {
        let pos: MTLBuffer
        let col: MTLBuffer
        let size: MTLBuffer?
        /// Falling precipitation (#1099): (span, seed, speed, tail) per vertex.
        let fall: MTLBuffer?
        let idx: MTLBuffer?
        let count: Int
        var revision: Int
    }

    /// Uniform block, matching `Uniforms` in the shader source.
    private struct Uniforms {
        var mvp: (SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>)
        var view: (SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>)
        var tint: SIMD4<Float>
        var fog: SIMD4<Float>
        /// fog near, fog far, point scale (half the drawable height), alpha test.
        var params: SIMD4<Float>
        /// Falling precipitation: time (s), sideways sway (scene units), unused, unused.
        var anim: SIMD4<Float>
    }

    private static let fogNear: Float = 380
    private static let fogFar: Float = 900
    private static let spriteSize = 64

    let camera: A3DCamera
    private let device: MTLDevice
    private let queue: MTLCommandQueue
    private var pipelines: [String: MTLRenderPipelineState] = [:]
    private var depthStates: [String: MTLDepthStencilState] = [:]
    private var textures: [A3DSprite: MTLTexture] = [:]
    private let sampler: MTLSamplerState

    private var scene: A3DBuiltScene?
    private var drawList: [A3DBatch] = []
    private var gpu: [ObjectIdentifier: Gpu] = [:]

    /// Layer keys shown ("base" always).
    var visible: Set<String> = []
    /// The wind ribbons, stepped here each frame; nil = off.
    var wind: A3DWind?
    /// The seasonal visitor (#1111), stepped here each frame while shown; nil = none.
    var seasonal: A3DSeasonal?
    var reducedMotion = false
    /// Called after every drawn frame with the measured frame rate (labels follow the camera).
    var onFrame: ((Int) -> Void)?

    /// Clock of the falling precipitation (#1099); held at 0 with reduced motion.
    private let fallT0 = CACurrentMediaTime()
    private var lastTime = CACurrentMediaTime()
    private var frames = 0
    private var fpsT0 = CACurrentMediaTime()
    private(set) var fps = 0

    init?(view: MTKView, camera: A3DCamera) {
        guard let device = view.device ?? MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else { return nil }
        self.device = device
        self.queue = queue
        self.camera = camera
        let sd = MTLSamplerDescriptor()
        sd.minFilter = .linear
        sd.magFilter = .linear
        sd.mipFilter = .linear
        sd.sAddressMode = .clampToEdge
        sd.tAddressMode = .clampToEdge
        guard let sampler = device.makeSamplerState(descriptor: sd) else { return nil }
        self.sampler = sampler
        super.init()
        view.device = device
        view.colorPixelFormat = .bgra8Unorm
        view.depthStencilPixelFormat = .depth32Float
        let bg = A3DColour.srgb8(A3DColour.linear(A3DPaper.bgHex))
        view.clearColor = MTLClearColor(red: Double(bg.0) / 255, green: Double(bg.1) / 255, blue: Double(bg.2) / 255, alpha: 1)
        view.isPaused = true
        view.enableSetNeedsDisplay = true
        view.preferredFramesPerSecond = 60
        do {
            try buildPipelines(view)
        } catch {
            Self.logger.error("Metal pipeline failed: \(error, privacy: .public)")
            return nil
        }
        textures[.soft] = makeTexture(Self.softPixel)
        textures[.disc] = makeTexture(Self.discPixel)
        view.delegate = self
    }

    func setScene(_ s: A3DBuiltScene?) {
        let keep = Set(([wind?.batch].compactMap { $0 } + (seasonal?.batches ?? [])).map { ObjectIdentifier($0) })
        gpu = gpu.filter { key, _ in keep.contains(key) }
        scene = s
        drawList = (s?.batches ?? []).sorted(by: Self.drawOrder)
    }

    private static func drawOrder(_ a: A3DBatch, _ b: A3DBatch) -> Bool {
        if a.transparent != b.transparent { return !a.transparent }
        return a.order < b.order
    }

    // MARK: MTKViewDelegate

    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {
        camera.setSize(Double(size.width), Double(size.height))
        view.setNeedsDisplay()
    }

    func draw(in view: MTKView) {
        let now = CACurrentMediaTime()
        let dt = min(0.05, now - lastTime)
        lastTime = now
        camera.setSize(Double(view.drawableSize.width), Double(view.drawableSize.height))

        var animating = camera.stepFlight()
        let windOn = wind.map { $0.active && visible.contains("wind") && scene != nil } ?? false
        if windOn, let w = wind {
            w.radius = camera.orbit.r
            w.step(dt)
            animating = true
        }
        if let fx = scene?.lightning, visible.contains("convection") {
            if fx.reducedMotion != reducedMotion { fx.reducedMotion = reducedMotion }
            _ = fx.update(now * 1000)
            if fx.active { animating = true }
        }
        let seasonalOn = seasonal.map { $0.active && visible.contains(A3DSeasonal.layer) && scene != nil } ?? false
        if seasonalOn, let sv = seasonal {
            sv.radius = camera.orbit.r
            sv.step(dt)
            if sv.moving { animating = true }
        }
        // Falling precipitation: only the time uniform changes (#1099).
        let fallTime: Float = reducedMotion ? 0 : Float((now - fallT0).truncatingRemainder(dividingBy: A3DStyle.precipTimeWrapS))
        if !reducedMotion, (scene?.dropCount ?? 0) > 0, visible.contains("precip") { animating = true }

        guard let pass = view.currentRenderPassDescriptor, let drawable = view.currentDrawable,
              let cmd = queue.makeCommandBuffer(), let enc = cmd.makeRenderCommandEncoder(descriptor: pass) else { return }
        if scene != nil {
            let vp = camera.viewProjection()
            let vw = camera.viewMatrix()
            let bg = A3DColour.linear(A3DPaper.bgHex)
            var list = drawList
            if windOn, let w = wind { list = (list + [w.batch]).sorted(by: Self.drawOrder) }
            if seasonalOn, let sv = seasonal { list = (list + sv.batches).sorted(by: Self.drawOrder) }
            enc.setFrontFacing(.counterClockwise)
            for b in list {
                if b.layer != "base" && !visible.contains(b.layer) { continue }
                if b.tint.w <= 0 { continue }
                draw(b, enc, vp: vp, view: vw, fog: SIMD4(bg.x, bg.y, bg.z, 0), time: fallTime)
            }
        }
        enc.endEncoding()
        cmd.present(drawable)
        cmd.commit()

        frames += 1
        if now - fpsT0 >= 1 {
            fps = Int((Double(frames) / (now - fpsT0)).rounded())
            frames = 0
            fpsT0 = now
        }
        onFrame?(fps)
        // Keep the loop running only while something moves; otherwise draw on request.
        view.isPaused = !animating
    }

    private func draw(_ b: A3DBatch, _ enc: MTLRenderCommandEncoder, vp: A3DMat4, view: A3DMat4, fog: SIMD4<Float>, time: Float) {
        guard let g = gpuFor(b), g.count > 0 else { return }
        let points = b.primitive == .points
        let falling = g.fall != nil
        let blend = b.additive ? "add" : (b.transparent ? "alpha" : "opaque")
        let kind = points ? "point-" : (falling ? "fall-" : "mesh-")
        guard let pipe = pipelines[kind + blend] else { return }
        enc.setRenderPipelineState(pipe)
        enc.setDepthStencilState(depthState(test: b.depthTest, write: b.depthWrite))
        switch b.cull {
        case .none: enc.setCullMode(.none)
        case .back: enc.setCullMode(.back)
        case .front: enc.setCullMode(.front)
        }
        var u = Uniforms(
            mvp: Self.columns(vp), view: Self.columns(view), tint: b.tint, fog: fog,
            params: SIMD4(Self.fogNear, Self.fogFar, Float(camera.height / 2), b.alphaTest),
            anim: SIMD4(time, b.fallSway, 0, 0)
        )
        enc.setVertexBuffer(g.pos, offset: 0, index: 0)
        enc.setVertexBuffer(g.col, offset: 0, index: 1)
        enc.setVertexBuffer(g.fall ?? g.size ?? g.pos, offset: 0, index: 2)
        enc.setVertexBytes(&u, length: MemoryLayout<Uniforms>.stride, index: 3)
        enc.setFragmentBytes(&u, length: MemoryLayout<Uniforms>.stride, index: 3)
        if points {
            enc.setFragmentTexture(textures[b.sprite ?? .soft], index: 0)
            enc.setFragmentSamplerState(sampler, index: 0)
        }
        let type: MTLPrimitiveType = switch b.primitive {
        case .triangles: .triangle
        case .lines: .line
        case .points: .point
        }
        if let idx = g.idx {
            enc.drawIndexedPrimitives(type: type, indexCount: g.count, indexType: .uint32, indexBuffer: idx, indexBufferOffset: 0)
        } else {
            enc.drawPrimitives(type: type, vertexStart: 0, vertexCount: g.count)
        }
    }

    /// Upload a batch on first use, and again when an animated batch changed.
    private func gpuFor(_ b: A3DBatch) -> Gpu? {
        let key = ObjectIdentifier(b)
        if var have = gpu[key] {
            if have.revision != b.revision {
                // Animated batches (wind) keep their vertex count; a grown batch would be cut short here.
                assert(b.positions.count * MemoryLayout<Float>.stride <= have.pos.length, "animated batch grew")
                b.positions.withUnsafeBytes { have.pos.contents().copyMemory(from: $0.baseAddress!, byteCount: min($0.count, have.pos.length)) }
                b.colors.withUnsafeBytes { have.col.contents().copyMemory(from: $0.baseAddress!, byteCount: min($0.count, have.col.length)) }
                if let size = have.size, let ps = b.pointSizes {
                    assert(ps.count * MemoryLayout<Float>.stride <= size.length, "animated batch grew")
                    ps.withUnsafeBytes { size.contents().copyMemory(from: $0.baseAddress!, byteCount: min($0.count, size.length)) }
                }
                have.revision = b.revision
                gpu[key] = have
            }
            return have
        }
        guard !b.positions.isEmpty,
              let pos = b.positions.withUnsafeBytes({ device.makeBuffer(bytes: $0.baseAddress!, length: $0.count, options: .storageModeShared) }),
              let col = b.colors.withUnsafeBytes({ device.makeBuffer(bytes: $0.baseAddress!, length: $0.count, options: .storageModeShared) })
        else { return nil }
        let size = b.pointSizes.flatMap { s in s.withUnsafeBytes { device.makeBuffer(bytes: $0.baseAddress!, length: $0.count, options: .storageModeShared) } }
        let fall = b.fall.flatMap { f -> MTLBuffer? in
            f.isEmpty ? nil : f.withUnsafeBytes { device.makeBuffer(bytes: $0.baseAddress!, length: $0.count, options: .storageModeShared) }
        }
        if b.fall != nil && fall == nil { return nil }
        let idx = b.indices.flatMap { i -> MTLBuffer? in
            i.isEmpty ? nil : i.withUnsafeBytes { device.makeBuffer(bytes: $0.baseAddress!, length: $0.count, options: .storageModeShared) }
        }
        if b.indices != nil && idx == nil { return nil }
        let g = Gpu(pos: pos, col: col, size: size, fall: fall, idx: idx, count: b.indices?.count ?? b.vertexCount, revision: b.revision)
        gpu[key] = g
        return g
    }

    private func depthState(test: Bool, write: Bool) -> MTLDepthStencilState? {
        let key = "\(test)-\(write)"
        if let s = depthStates[key] { return s }
        let d = MTLDepthStencilDescriptor()
        d.depthCompareFunction = test ? .lessEqual : .always
        d.isDepthWriteEnabled = write
        let s = device.makeDepthStencilState(descriptor: d)
        depthStates[key] = s
        return s
    }

    private static func columns(_ m: A3DMat4) -> (SIMD4<Float>, SIMD4<Float>, SIMD4<Float>, SIMD4<Float>) {
        let a = m.m
        return (SIMD4(a[0], a[1], a[2], a[3]), SIMD4(a[4], a[5], a[6], a[7]), SIMD4(a[8], a[9], a[10], a[11]), SIMD4(a[12], a[13], a[14], a[15]))
    }

    // MARK: Pipelines and sprites

    private func buildPipelines(_ view: MTKView) throws {
        let lib = try device.makeLibrary(source: Self.shaderSource, options: nil)
        let fns: [String: (String, String)] = [
            "mesh": ("a3dMeshVertex", "a3dMeshFragment"),
            "point": ("a3dPointVertex", "a3dPointFragment"),
            "fall": ("a3dFallVertex", "a3dMeshFragment"),
        ]
        for (kind, (vs, fs)) in fns {
            for blend in ["opaque", "alpha", "add"] {
                let d = MTLRenderPipelineDescriptor()
                d.vertexFunction = lib.makeFunction(name: vs)
                d.fragmentFunction = lib.makeFunction(name: fs)
                d.depthAttachmentPixelFormat = view.depthStencilPixelFormat
                let c = d.colorAttachments[0]!
                c.pixelFormat = view.colorPixelFormat
                switch blend {
                case "alpha":
                    c.isBlendingEnabled = true
                    c.sourceRGBBlendFactor = .sourceAlpha
                    c.destinationRGBBlendFactor = .oneMinusSourceAlpha
                    c.sourceAlphaBlendFactor = .one
                    c.destinationAlphaBlendFactor = .oneMinusSourceAlpha
                case "add":
                    c.isBlendingEnabled = true
                    c.sourceRGBBlendFactor = .sourceAlpha
                    c.destinationRGBBlendFactor = .one
                    c.sourceAlphaBlendFactor = .zero
                    c.destinationAlphaBlendFactor = .one
                default:
                    c.isBlendingEnabled = false
                }
                pipelines["\(kind)-\(blend)"] = try device.makeRenderPipelineState(descriptor: d)
            }
        }
    }

    private func makeTexture(_ px: (Double) -> (UInt8, UInt8, UInt8, UInt8)) -> MTLTexture? {
        let n = Self.spriteSize
        let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rgba8Unorm, width: n, height: n, mipmapped: true)
        d.usage = [.shaderRead, .renderTarget] // renderTarget: generateMipmaps blits into the levels
        guard let tex = device.makeTexture(descriptor: d) else { return nil }
        var bytes = [UInt8](repeating: 0, count: n * n * 4)
        for y in 0..<n {
            for x in 0..<n {
                let c = px(hypot(Double(x) + 0.5 - 32, Double(y) + 0.5 - 32))
                let o = (y * n + x) * 4
                bytes[o] = c.0; bytes[o + 1] = c.1; bytes[o + 2] = c.2; bytes[o + 3] = c.3
            }
        }
        tex.replace(region: MTLRegionMake2D(0, 0, n, n), mipmapLevel: 0, withBytes: bytes, bytesPerRow: n * 4)
        if let cmd = queue.makeCommandBuffer(), let blit = cmd.makeBlitCommandEncoder() {
            blit.generateMipmaps(for: tex)
            blit.endEncoding()
            cmd.commit()
        }
        return tex
    }

    /// The web's soft puff: white, alpha 1 at the centre, .55 at 45 %, 0 at the edge (straight alpha).
    private static func softPixel(_ r: Double) -> (UInt8, UInt8, UInt8, UInt8) {
        let t = r / 32
        let a: Double
        if t <= 2.0 / 32 { a = 1 } else if t <= 0.45 { a = 1 + (0.55 - 1) * (t - 2.0 / 32) / (0.45 - 2.0 / 32) } else if t <= 1 { a = 0.55 * (1 - (t - 0.45) / 0.55) } else { a = 0 }
        return (255, 255, 255, UInt8(max(0, min(255, Int(a * 255)))))
    }

    /// The web's airport disc: white fill radius 27 with a dark 6 px ring (#14191d).
    private static func discPixel(_ r: Double) -> (UInt8, UInt8, UInt8, UInt8) {
        let edge = max(0, min(1, 30 - r))
        return r > 24 ? (0x14, 0x19, 0x1d, UInt8(edge * 255)) : (255, 255, 255, 255)
    }

    private static let shaderSource = """
    #include <metal_stdlib>
    using namespace metal;

    struct Uniforms {
        float4x4 mvp;
        float4x4 view;
        float4 tint;
        float4 fog;
        float4 params; // fog near, fog far, point scale, alpha test
        float4 anim;   // time (s), sway (scene units), -, -
    };

    struct VOut {
        float4 position [[position]];
        float4 color;
        float depth;
        float pointSize [[point_size]];
    };

    static float3 toSrgb(float3 c) {
        c = clamp(c, 0.0, 1.0);
        return mix(c * 12.92, 1.055 * pow(c, float3(1.0 / 2.4)) - 0.055, step(float3(0.0031308), c));
    }

    static float3 fogged(float3 c, float depth, constant Uniforms &u) {
        return mix(c, u.fog.xyz, smoothstep(u.params.x, u.params.y, depth));
    }

    vertex VOut a3dMeshVertex(uint vid [[vertex_id]],
                              const device packed_float3 *pos [[buffer(0)]],
                              const device float4 *col [[buffer(1)]],
                              constant Uniforms &u [[buffer(3)]]) {
        float4 p = float4(float3(pos[vid]), 1.0);
        VOut o;
        o.position = u.mvp * p;
        o.depth = -(u.view * p).z;
        o.color = col[vid];
        o.pointSize = 1.0;
        return o;
    }

    // Falling precipitation (#1099): pos is the drop's ground point, fall = (span, seed, speed,
    // tail). Same formula as the web's precip.ts and Android's A3DGlRenderer.
    vertex VOut a3dFallVertex(uint vid [[vertex_id]],
                              const device packed_float3 *pos [[buffer(0)]],
                              const device float4 *col [[buffer(1)]],
                              const device float4 *fall [[buffer(2)]],
                              constant Uniforms &u [[buffer(3)]]) {
        float3 q = float3(pos[vid]);
        float4 f = fall[vid];
        float t = u.anim.x;
        float ph = fract(f.y + t * f.z / max(f.x, 1e-4));
        float head = q.y + f.x * (1.0 - ph);
        q.y = min(q.y + f.x, head + f.w);
        q.x += u.anim.y * sin(t * 1.3 + f.y * 6.2832);
        q.z += u.anim.y * sin(t * 0.9 + f.y * 4.7);
        float4 p = float4(q, 1.0);
        VOut o;
        o.position = u.mvp * p;
        o.depth = -(u.view * p).z;
        o.color = col[vid];
        o.pointSize = 1.0;
        return o;
    }

    fragment float4 a3dMeshFragment(VOut in [[stage_in]], constant Uniforms &u [[buffer(3)]]) {
        float3 c = fogged(in.color.rgb * u.tint.rgb, in.depth, u);
        return float4(toSrgb(c), in.color.a * u.tint.a);
    }

    vertex VOut a3dPointVertex(uint vid [[vertex_id]],
                               const device packed_float3 *pos [[buffer(0)]],
                               const device float4 *col [[buffer(1)]],
                               const device float *size [[buffer(2)]],
                               constant Uniforms &u [[buffer(3)]]) {
        float4 p = float4(float3(pos[vid]), 1.0);
        VOut o;
        o.position = u.mvp * p;
        o.depth = -(u.view * p).z;
        o.color = col[vid];
        o.pointSize = clamp(size[vid] * u.params.z / max(o.depth, 0.001), 1.0, 511.0);
        return o;
    }

    fragment float4 a3dPointFragment(VOut in [[stage_in]], float2 pc [[point_coord]],
                                     texture2d<float> tex [[texture(0)]], sampler smp [[sampler(0)]],
                                     constant Uniforms &u [[buffer(3)]]) {
        float4 t = tex.sample(smp, pc);
        float a = in.color.a * t.a * u.tint.a;
        if (a < u.params.w) discard_fragment();
        float3 c = fogged(in.color.rgb * t.rgb * u.tint.rgb, in.depth, u);
        return float4(toSrgb(c), a);
    }
    """
}
