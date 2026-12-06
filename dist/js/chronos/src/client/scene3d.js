import { multiply } from "../../../tools/web/src/math3d.js";
import { pieceMatrix } from "./camera3d.js";
const LIT_VS = `#version 300 es
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
uniform mat4 uViewProjection;
uniform mat4 uModel;
out vec3 vNormal;
out vec3 vWorld;
void main() {
  vec4 w = uModel * vec4(aPos, 1.0);
  vWorld = w.xyz;
  vNormal = mat3(uModel) * aNormal;
  gl_Position = uViewProjection * w;
}`;
const LIT_FS = `#version 300 es
precision highp float;
in vec3 vNormal;
in vec3 vWorld;
uniform vec3 uColor;
uniform vec3 uEmissive;
uniform float uRough;
uniform float uMetal;
uniform float uAlpha;
uniform vec3 uEye;
uniform vec3 uKeyDir;
uniform float uKey;
uniform vec3 uSky;
uniform vec3 uGround;
uniform float uSpec;
out vec4 outColor;
void main() {
  vec3 n = normalize(vNormal);
  if (!gl_FrontFacing) n = -n;
  vec3 v = normalize(uEye - vWorld);
  vec3 l = normalize(uKeyDir);
  float ndl = max(dot(n, l), 0.0);
  vec3 ambient = mix(uGround, uSky, 0.5 + 0.5 * n.z);
  vec3 h = normalize(l + v);
  float gloss = 1.0 - uRough;
  float spec = pow(max(dot(n, h), 0.0), mix(6.0, 120.0, gloss)) * gloss * uSpec;
  float rim = pow(1.0 - max(dot(n, v), 0.0), 3.0) * 0.10 * gloss;
  vec3 base = uColor * (1.0 - 0.6 * uMetal);
  vec3 c = base * (ambient + uKey * ndl) + vec3(spec) * mix(vec3(1.0), uColor, uMetal) + vec3(rim) + uEmissive;
  c = pow(clamp(c, 0.0, 1.0), vec3(1.0 / 2.2));
  outColor = vec4(c * uAlpha, uAlpha);
}`;
const FLAT_VS = `#version 300 es
layout(location = 0) in vec2 aCorner;
uniform mat4 uViewProjection;
uniform mat4 uModel;
uniform vec4 uRect;
uniform float uZ;
out vec2 vUV;
void main() {
  vec4 w = uModel * vec4(uRect.xy + aCorner * uRect.zw, uZ, 1.0);
  vUV = aCorner * 2.0;
  gl_Position = uViewProjection * w;
}`;
const FLAT_FS = `#version 300 es
precision highp float;
in vec2 vUV;
uniform vec4 uColor;
uniform int uMode;
uniform float uWidth;
out vec4 outColor;
void main() {
  vec2 p = vUV;
  float sq = max(abs(p.x), abs(p.y));
  float r = length(p);
  float a = 1.0;
  if (uMode == 1) a = smoothstep(1.0 - uWidth - 0.05, 1.0 - uWidth, sq);
  else if (uMode == 2) a = 1.0 - smoothstep(0.20, 0.25, r);
  else if (uMode == 3) a = step(0.5, fract((p.x + p.y) * 3.0));
  else if (uMode == 4) a = smoothstep(1.0 - uWidth - 0.05, 1.0 - uWidth, sq) * step(0.45, fract(atan(p.y, p.x) * 1.9099));
  else if (uMode == 5) a = pow(clamp(1.0 - r, 0.0, 1.0), 1.4);
  else if (uMode == 6) a = exp(-pow((sq - 0.86) * 7.0, 2.0));
  else if (uMode == 7) a = smoothstep(0.80 - uWidth - 0.05, 0.80 - uWidth, r) * (1.0 - smoothstep(0.80, 0.85, r));
  outColor = vec4(uColor.rgb * uColor.a * a, uColor.a * a);
}`;
const SHAPE_VS = `#version 300 es
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec2 aUV;
uniform mat4 uViewProjection;
uniform mat4 uModel;
out vec2 vUV;
void main() {
  vUV = aUV;
  gl_Position = uViewProjection * uModel * vec4(aPos, 1.0);
}`;
const SHAPE_FS = `#version 300 es
precision highp float;
in vec2 vUV;
uniform vec4 uColor;
uniform float uDashed;
out vec4 outColor;
void main() {
  float a = 1.0 - smoothstep(0.65, 1.0, abs(vUV.y));
  if (vUV.x >= 0.0 && uDashed > 0.5 && fract(vUV.x * 3.2) > 0.58) discard;
  outColor = vec4(uColor.rgb * uColor.a * a, uColor.a * a);
}`;
export class Scene3D {
    canvas;
    gl;
    lit;
    flat;
    shape;
    boardParts = [];
    pieceParts = new Map();
    quad;
    quadBuffer;
    dyn;
    dynBuffer;
    width = 1;
    height = 1;
    constructor(canvas, gl) {
        this.canvas = canvas;
        this.gl = gl;
        this.lit = this.link(LIT_VS, LIT_FS);
        this.flat = this.link(FLAT_VS, FLAT_FS);
        this.shape = this.link(SHAPE_VS, SHAPE_FS);
        const quad = gl.createVertexArray();
        const quadBuffer = gl.createBuffer();
        const dyn = gl.createVertexArray();
        const dynBuffer = gl.createBuffer();
        if (!quad || !quadBuffer || !dyn || !dynBuffer)
            throw new Error("WebGL could not allocate buffers");
        this.quad = quad;
        this.quadBuffer = quadBuffer;
        this.dyn = dyn;
        this.dynBuffer = dynBuffer;
        gl.bindVertexArray(quad);
        gl.bindBuffer(gl.ARRAY_BUFFER, quadBuffer);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-0.5, -0.5, 0.5, -0.5, -0.5, 0.5, 0.5, 0.5]), gl.STATIC_DRAW);
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
        gl.bindVertexArray(dyn);
        gl.bindBuffer(gl.ARRAY_BUFFER, dynBuffer);
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 20, 0);
        gl.enableVertexAttribArray(1);
        gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 20, 12);
        gl.bindVertexArray(null);
    }
    /** A renderer on ``canvas``, or null where the browser has no WebGL 2 (or refuses a context). */
    static create(canvas) {
        try {
            const gl = canvas.getContext("webgl2", { antialias: true, alpha: true, premultipliedAlpha: true, powerPreference: "high-performance" });
            return gl ? new Scene3D(canvas, gl) : null;
        }
        catch {
            return null;
        }
    }
    link(vs, fs) {
        const gl = this.gl;
        const compile = (type, source) => {
            const shader = gl.createShader(type);
            if (!shader)
                throw new Error("WebGL could not create a shader");
            gl.shaderSource(shader, source);
            gl.compileShader(shader);
            if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS))
                throw new Error(`Shader error: ${gl.getShaderInfoLog(shader) ?? "unknown"}`);
            return shader;
        };
        const program = gl.createProgram();
        if (!program)
            throw new Error("WebGL could not create a program");
        gl.attachShader(program, compile(gl.VERTEX_SHADER, vs));
        gl.attachShader(program, compile(gl.FRAGMENT_SHADER, fs));
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS))
            throw new Error(`Shader link error: ${gl.getProgramInfoLog(program) ?? "unknown"}`);
        return { program, loc: new Map() };
    }
    u(p, name) {
        let at = p.loc.get(name);
        if (at === undefined) {
            at = this.gl.getUniformLocation(p.program, name);
            p.loc.set(name, at);
        }
        return at;
    }
    // ------------------------------------------------------------------------------------------------------------------------------------ meshes
    upload(part, material) {
        const gl = this.gl;
        const vao = gl.createVertexArray();
        const vb = gl.createBuffer();
        const ib = gl.createBuffer();
        if (!vao || !vb || !ib)
            throw new Error("WebGL could not allocate a mesh");
        const n = part.positions.length / 3;
        const data = new Float32Array(n * 6);
        for (let i = 0; i < n; i++) {
            data[i * 6] = part.positions[i * 3] ?? 0;
            data[i * 6 + 1] = part.positions[i * 3 + 1] ?? 0;
            data[i * 6 + 2] = part.positions[i * 3 + 2] ?? 0;
            data[i * 6 + 3] = part.normals[i * 3] ?? 0;
            data[i * 6 + 4] = part.normals[i * 3 + 1] ?? 0;
            data[i * 6 + 5] = part.normals[i * 3 + 2] ?? 1;
        }
        gl.bindVertexArray(vao);
        gl.bindBuffer(gl.ARRAY_BUFFER, vb);
        gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 24, 0);
        gl.enableVertexAttribArray(1);
        gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 24, 12);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ib);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(part.indices), gl.STATIC_DRAW);
        gl.bindVertexArray(null);
        return { vao, buffers: [vb, ib], count: part.indices.length, material };
    }
    release(parts) {
        for (const p of parts) {
            this.gl.deleteVertexArray(p.vao);
            for (const b of p.buffers)
                this.gl.deleteBuffer(b);
        }
    }
    plain() { return { color: [0.5, 0.5, 0.5, 1], emissive: [0, 0, 0], roughness: 0.6, metallic: 0 }; }
    setBoard(pack) {
        this.release(this.boardParts);
        this.boardParts = pack.parts.map((part) => this.upload(part, pack.materials[part.material] ?? this.plain()));
    }
    setPieces(pack) {
        for (const parts of this.pieceParts.values())
            this.release(parts);
        this.pieceParts.clear();
        for (const [shape, entry] of Object.entries(pack.pieces))
            this.pieceParts.set(shape, entry.parts.map((part) => this.upload(part, pack.materials[part.material] ?? this.plain())));
    }
    get ready() { return this.boardParts.length > 0 && this.pieceParts.size > 0; }
    resize(cssWidth, cssHeight, dpr) {
        const w = Math.max(1, Math.round(cssWidth * dpr)), h = Math.max(1, Math.round(cssHeight * dpr));
        if (this.canvas.width !== w || this.canvas.height !== h) {
            this.canvas.width = w;
            this.canvas.height = h;
        }
        this.width = w;
        this.height = h;
    }
    // ------------------------------------------------------------------------------------------------------------------------------------ drawing
    drawParts(parts, model, sf, alpha) {
        const gl = this.gl;
        const p = this.lit;
        gl.uniformMatrix4fv(this.u(p, "uModel"), false, model);
        gl.uniform1f(this.u(p, "uAlpha"), alpha);
        for (const part of parts) {
            const m = part.material;
            gl.uniform3f(this.u(p, "uColor"), m.color[0] ?? 0, m.color[1] ?? 0, m.color[2] ?? 0);
            gl.uniform3f(this.u(p, "uEmissive"), m.emissive[0] ?? 0, m.emissive[1] ?? 0, m.emissive[2] ?? 0);
            gl.uniform1f(this.u(p, "uRough"), m.roughness);
            gl.uniform1f(this.u(p, "uMetal"), m.metallic);
            gl.bindVertexArray(part.vao);
            gl.drawElements(gl.TRIANGLES, part.count, gl.UNSIGNED_INT, 0);
        }
        void sf;
    }
    drawMark(model, vp, mark, z) {
        const gl = this.gl;
        const p = this.flat;
        const modes = { fill: 0, ring: 1, dot: 2, hatch: 3, dash: 4, soft: 5, glow: 6, circle: 7 };
        void vp;
        gl.uniform4f(this.u(p, "uRect"), mark.x, mark.y, mark.size, mark.size);
        gl.uniform1f(this.u(p, "uZ"), z);
        gl.uniform4f(this.u(p, "uColor"), mark.color[0], mark.color[1], mark.color[2], mark.color[3]);
        gl.uniform1i(this.u(p, "uMode"), modes[mark.kind]);
        gl.uniform1f(this.u(p, "uWidth"), mark.width ?? 0.1);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        void model;
    }
    /** Triangles of an arrow: a shaft and a head, ``x, y, z, along, across`` per vertex. */
    ribbonVertices(r, z) {
        const dx = r.to[0] - r.from[0], dy = r.to[1] - r.from[1];
        const len = Math.hypot(dx, dy) || 1;
        const ux = dx / len, uy = dy / len, nx = -uy, ny = ux;
        const head = Math.min(r.head, len * 0.6);
        const bx = r.to[0] - ux * head, by = r.to[1] - uy * head;
        const w = r.width / 2, hw = Math.max(w * 2.4, head * 0.55);
        const v = [];
        const push = (x, y, along, across) => { v.push(x, y, z, along, across); };
        const shaftLen = Math.max(0.01, len - head);
        // the shaft
        push(r.from[0] + nx * w, r.from[1] + ny * w, 0, 1);
        push(r.from[0] - nx * w, r.from[1] - ny * w, 0, -1);
        push(bx + nx * w, by + ny * w, shaftLen, 1);
        push(r.from[0] - nx * w, r.from[1] - ny * w, 0, -1);
        push(bx - nx * w, by - ny * w, shaftLen, -1);
        push(bx + nx * w, by + ny * w, shaftLen, 1);
        // the head (a solid triangle: ``along`` is negative so that the dashes skip it)
        push(bx + nx * hw, by + ny * hw, -1, 0);
        push(bx - nx * hw, by - ny * hw, -1, 0);
        push(r.to[0], r.to[1], -1, 0);
        return new Float32Array(v);
    }
    render(sf) {
        const gl = this.gl;
        const { frame } = sf;
        gl.viewport(0, 0, this.width, this.height);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        gl.enable(gl.DEPTH_TEST);
        gl.depthFunc(gl.LEQUAL);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
        gl.disable(gl.CULL_FACE);
        // the board and the pieces share one lit program
        const lit = this.lit;
        gl.useProgram(lit.program);
        gl.uniformMatrix4fv(this.u(lit, "uViewProjection"), false, frame.viewProjection);
        gl.uniform3f(this.u(lit, "uEye"), frame.eye[0], frame.eye[1], frame.eye[2]);
        const kd = sf.look.keyDir;
        const kl = Math.hypot(kd[0], kd[1], kd[2]) || 1;
        gl.uniform3f(this.u(lit, "uKeyDir"), kd[0] / kl, kd[1] / kl, kd[2] / kl);
        gl.uniform1f(this.u(lit, "uKey"), sf.look.key);
        gl.uniform3f(this.u(lit, "uSky"), sf.look.sky[0], sf.look.sky[1], sf.look.sky[2]);
        gl.uniform3f(this.u(lit, "uGround"), sf.look.ground[0], sf.look.ground[1], sf.look.ground[2]);
        gl.uniform1f(this.u(lit, "uSpec"), sf.look.spec);
        this.drawParts(this.boardParts, frame.model, sf, 1);
        // soft shadows, then the marks, lie on the playing surface: they test depth but do not write it
        const flat = this.flat;
        gl.useProgram(flat.program);
        gl.depthMask(false);
        gl.uniformMatrix4fv(this.u(flat, "uViewProjection"), false, frame.viewProjection);
        gl.uniformMatrix4fv(this.u(flat, "uModel"), false, frame.model);
        gl.bindVertexArray(this.quad);
        for (const piece of sf.pieces) {
            if (piece.alpha < 0.05)
                continue;
            this.drawMark(frame.model, frame.viewProjection, { x: piece.x, y: piece.y, size: 1.15 * piece.scale, kind: "soft", color: [0, 0, 0, 0.55 * piece.alpha] }, sf.surfaceZ + 0.004);
        }
        for (const mark of sf.marks)
            this.drawMark(frame.model, frame.viewProjection, mark, sf.surfaceZ + 0.008);
        gl.depthMask(true);
        // the pieces: opaque first, then those that are fading
        gl.useProgram(lit.program);
        const draw = (inst) => {
            const parts = this.pieceParts.get(inst.shape);
            if (!parts)
                return;
            this.drawParts(parts, pieceMatrix(frame.model, inst.x, inst.y, inst.z, inst.yaw, inst.scale), sf, inst.alpha);
        };
        for (const piece of sf.pieces)
            if (piece.alpha >= 0.999)
                draw(piece);
        for (const piece of sf.pieces)
            if (piece.alpha > 0.02 && piece.alpha < 0.999)
                draw(piece);
        if (sf.ghost)
            draw(sf.ghost);
        // the arrows are drawn over everything
        if (sf.arrows.length) {
            const shape = this.shape;
            gl.useProgram(shape.program);
            gl.disable(gl.DEPTH_TEST);
            gl.uniformMatrix4fv(this.u(shape, "uViewProjection"), false, frame.viewProjection);
            gl.uniformMatrix4fv(this.u(shape, "uModel"), false, frame.model);
            gl.bindVertexArray(this.dyn);
            gl.bindBuffer(gl.ARRAY_BUFFER, this.dynBuffer);
            for (const arrow of sf.arrows) {
                const halo = { ...arrow, width: arrow.width * 1.7, head: arrow.head * 1.12, color: [0, 0, 0, 0.45], dashed: false };
                for (const r of [halo, arrow]) {
                    const data = this.ribbonVertices(r, sf.surfaceZ + 0.03);
                    gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
                    gl.uniform4f(this.u(shape, "uColor"), r.color[0], r.color[1], r.color[2], r.color[3]);
                    gl.uniform1f(this.u(shape, "uDashed"), r.dashed ? 1 : 0);
                    gl.drawArrays(gl.TRIANGLES, 0, data.length / 5);
                }
            }
            gl.enable(gl.DEPTH_TEST);
        }
        gl.bindVertexArray(null);
    }
    /** The matrix a piece is drawn with (used by tests and by the picker's hover lift). */
    static pieceModel(frame, inst) { return multiply(frame.model, pieceMatrix(new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]), inst.x, inst.y, inst.z, inst.yaw, inst.scale)); }
    dispose() {
        const gl = this.gl;
        this.release(this.boardParts);
        for (const parts of this.pieceParts.values())
            this.release(parts);
        this.boardParts = [];
        this.pieceParts.clear();
        gl.deleteVertexArray(this.quad);
        gl.deleteBuffer(this.quadBuffer);
        gl.deleteVertexArray(this.dyn);
        gl.deleteBuffer(this.dynBuffer);
        for (const p of [this.lit, this.flat, this.shape])
            gl.deleteProgram(p.program);
        gl.getExtension("WEBGL_lose_context")?.loseContext();
    }
}
