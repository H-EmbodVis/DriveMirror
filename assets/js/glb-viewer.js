/* Minimal GLB viewer for the DriveMirror scene models (WebGL2, no dependencies).
   Reads POSITION, indices, optional COLOR_0, the node hierarchy (matrix or TRS), each material's
   pbrMetallicRoughness.baseColorFactor and the glTF animations (translation / rotation / scale channels,
   LINEAR, STEP or CUBICSPLINE samplers; morph weights are ignored). Static geometry is flattened into one
   world-space batch; every animated node keeps its own index range and is drawn with a per-node model
   matrix. Shading is flat (normals from screen-space derivatives), so the models need no normals.
   Drag to orbit, wheel or pinch to zoom, right-drag or shift-drag to pan, double-click to reset.

   Usage: var v = DMGlb.mount(container, url, opts)
            -> { destroy(), setTime(seconds), duration }      (duration: animation length in s, 0 if static
                                                                or not loaded yet)
   opts.label     aria-label of the canvas
   opts.clock     function returning the current time in seconds; while the canvas is on screen the viewer
                  reads it every animation frame and redraws only when the value changes. Without a clock the
                  model stays at t = 0 (or the last setTime) and renders on demand.
   opts.follow    false to keep the orbit centre fixed; by default it travels with the ego vehicle (the
                  "ego_track" node) so the view stays on the ego as in the chase video.
   opts.target, opts.azimuth, opts.distance, opts.onload(info) as before. */
(function () {
  "use strict";

  /* ------------------------------------------------------------ small mat4 helpers (column-major) */
  function ident() { return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]; }
  function mul(a, b) {
    var o = new Array(16);
    for (var c = 0; c < 4; c++) for (var r = 0; r < 4; r++) {
      o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    }
    return o;
  }
  function trs(t, q, s) {
    t = t || [0, 0, 0]; q = q || [0, 0, 0, 1]; s = s || [1, 1, 1];
    var x = q[0], y = q[1], z = q[2], w = q[3];
    return [
      (1 - 2 * (y * y + z * z)) * s[0], (2 * (x * y + z * w)) * s[0], (2 * (x * z - y * w)) * s[0], 0,
      (2 * (x * y - z * w)) * s[1], (1 - 2 * (x * x + z * z)) * s[1], (2 * (y * z + x * w)) * s[1], 0,
      (2 * (x * z + y * w)) * s[2], (2 * (y * z - x * w)) * s[2], (1 - 2 * (x * x + y * y)) * s[2], 0,
      t[0], t[1], t[2], 1
    ];
  }
  function perspective(fovy, aspect, near, far) {
    var f = 1 / Math.tan(fovy / 2), nf = 1 / (near - far);
    return [f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0];
  }
  function lookAt(e, c, u) {
    var zx = e[0] - c[0], zy = e[1] - c[1], zz = e[2] - c[2];
    var l = Math.hypot(zx, zy, zz) || 1; zx /= l; zy /= l; zz /= l;
    var xx = u[1] * zz - u[2] * zy, xy = u[2] * zx - u[0] * zz, xz = u[0] * zy - u[1] * zx;
    l = Math.hypot(xx, xy, xz) || 1; xx /= l; xy /= l; xz /= l;
    var yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
    return [xx, yx, zx, 0, xy, yy, zy, 0, xz, yz, zz, 0,
      -(xx * e[0] + xy * e[1] + xz * e[2]), -(yx * e[0] + yy * e[1] + yz * e[2]), -(zx * e[0] + zy * e[1] + zz * e[2]), 1];
  }
  function xform(m, p) {
    return [m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13], m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14]];
  }

  /* ------------------------------------------------------------ GLB parsing */
  var COMP = { 5120: Int8Array, 5121: Uint8Array, 5122: Int16Array, 5123: Uint16Array, 5125: Uint32Array, 5126: Float32Array };
  var NCOMP = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT4: 16 };
  var NORM = { 5120: 127, 5121: 255, 5122: 32767, 5123: 65535 };
  function parseGlb(buf) {
    var dv = new DataView(buf);
    if (dv.getUint32(0, true) !== 0x46546c67) throw new Error("not a GLB file");
    var off = 12, json = null, bin = null;
    while (off < buf.byteLength) {
      var len = dv.getUint32(off, true), type = dv.getUint32(off + 4, true);
      var chunk = buf.slice(off + 8, off + 8 + len);
      if (type === 0x4e4f534a) json = JSON.parse(new TextDecoder().decode(chunk));
      else if (type === 0x004e4942) bin = chunk;
      off += 8 + len;
    }
    if (!json || !bin) throw new Error("GLB without JSON or BIN chunk");
    if (json.extensionsRequired && json.extensionsRequired.length) throw new Error("unsupported extension: " + json.extensionsRequired.join(", "));
    return { json: json, bin: bin };
  }
  function accessor(g, i) {
    var a = g.json.accessors[i], bv = g.json.bufferViews[a.bufferView];
    var T = COMP[a.componentType], n = NCOMP[a.type];
    var start = (bv.byteOffset || 0) + (a.byteOffset || 0);
    var stride = bv.byteStride || 0, esize = T.BYTES_PER_ELEMENT * n;
    if ((!stride || stride === esize) && start % T.BYTES_PER_ELEMENT === 0) return { data: new T(g.bin, start, a.count * n), n: n, norm: !!a.normalized, type: a.componentType };
    stride = stride || esize;
    var out = new T(a.count * n), src = new DataView(g.bin), get = {
      5120: "getInt8", 5121: "getUint8", 5122: "getInt16", 5123: "getUint16", 5125: "getUint32", 5126: "getFloat32" }[a.componentType];
    for (var k = 0; k < a.count; k++) for (var j = 0; j < n; j++) out[k * n + j] = src[get](start + k * stride + j * T.BYTES_PER_ELEMENT, true);
    return { data: out, n: n, norm: !!a.normalized, type: a.componentType };
  }
  /* float view of an accessor (animation outputs may be normalized integers) */
  function floats(g, i) {
    var a = accessor(g, i);
    if (a.type === 5126) return a;
    var s = a.norm ? 1 / NORM[a.type] : 1, f = new Float32Array(a.data.length);
    for (var k = 0; k < f.length; k++) f[k] = a.norm ? Math.max(a.data[k] * s, -1) : a.data[k];
    return { data: f, n: a.n };
  }

  /* ------------------------------------------------------------ animation */
  function parseAnimation(g) {
    var J = g.json, chans = [], duration = 0;
    (J.animations || []).forEach(function (an) {
      (an.channels || []).forEach(function (c) {
        var path = c.target && c.target.path, node = c.target && c.target.node;
        if (node === undefined || (path !== "translation" && path !== "rotation" && path !== "scale")) return;
        var s = an.samplers[c.sampler];
        var inp = floats(g, s.input).data, out = floats(g, s.output);
        if (!inp.length) return;
        duration = Math.max(duration, inp[inp.length - 1]);
        chans.push({ node: node, path: path, t: inp, v: out.data, n: path === "rotation" ? 4 : 3,
          interp: s.interpolation === "STEP" ? 0 : s.interpolation === "CUBICSPLINE" ? 2 : 1 });
      });
    });
    return { chans: chans, duration: duration };
  }
  function sample(ch, time, out) {
    var t = ch.t, n = ch.n, last = t.length - 1, cs = ch.interp === 2 ? 3 : 1, vo = ch.interp === 2 ? n : 0;
    function val(k, j) { return ch.v[k * n * cs + vo + j]; }
    var j;
    if (time <= t[0] || last === 0) { for (j = 0; j < n; j++) out[j] = val(0, j); return out; }
    if (time >= t[last]) { for (j = 0; j < n; j++) out[j] = val(last, j); return out; }
    var lo = 0, hi = last;
    while (hi - lo > 1) { var mid = (lo + hi) >> 1; if (t[mid] <= time) lo = mid; else hi = mid; }
    if (ch.interp === 0) { for (j = 0; j < n; j++) out[j] = val(lo, j); return out; }
    var u = (time - t[lo]) / (t[hi] - t[lo]);
    if (n === 4) {                                   /* slerp, shortest arc */
      var ax = val(lo, 0), ay = val(lo, 1), az = val(lo, 2), aw = val(lo, 3);
      var bx = val(hi, 0), by = val(hi, 1), bz = val(hi, 2), bw = val(hi, 3);
      var d = ax * bx + ay * by + az * bz + aw * bw;
      if (d < 0) { bx = -bx; by = -by; bz = -bz; bw = -bw; d = -d; }
      var wa = 1 - u, wb = u;
      if (d < 0.9995) { var th = Math.acos(d), s = Math.sin(th); wa = Math.sin((1 - u) * th) / s; wb = Math.sin(u * th) / s; }
      out[0] = ax * wa + bx * wb; out[1] = ay * wa + by * wb; out[2] = az * wa + bz * wb; out[3] = aw * wa + bw * wb;
      var l = Math.hypot(out[0], out[1], out[2], out[3]) || 1;
      for (j = 0; j < 4; j++) out[j] /= l;
      return out;
    }
    for (j = 0; j < n; j++) out[j] = val(lo, j) + (val(hi, j) - val(lo, j)) * u;
    return out;
  }

  /* ------------------------------------------------------------ scene building */
  /* Static primitives are flattened into world space; primitives under an animated node (or below one)
     stay in mesh space and are drawn with that node's world matrix at the current time. */
  function build(g) {
    var J = g.json, prims = [], anim = parseAnimation(g);
    var mats = (J.materials || []).map(function (m) {
      var f = (m.pbrMetallicRoughness && m.pbrMetallicRoughness.baseColorFactor) || [0.72, 0.72, 0.72, 1];
      /* nearly transparent materials (glass, haze) are skipped; the rest are drawn opaque */
      return m.alphaMode === "BLEND" && f[3] !== undefined && f[3] < 0.3 ? null : [f[0], f[1], f[2]];
    });
    var nodes = J.nodes || [], animated = {}, parent = [];
    anim.chans.forEach(function (c) { animated[c.node] = true; });
    nodes.forEach(function (nd, i) { (nd.children || []).forEach(function (c) { parent[c] = i; }); });
    var restLocal = nodes.map(function (nd) { return nd.matrix ? nd.matrix.slice() : trs(nd.translation, nd.rotation, nd.scale); });
    var dynNodes = [];                                /* animated nodes and their descendants, parents first */
    function visit(ni, pm, dyn) {
      var nd = nodes[ni], isDyn = dyn || !!animated[ni];
      var m = mul(pm, restLocal[ni]);
      if (isDyn) dynNodes.push(ni);
      if (nd.mesh !== undefined) J.meshes[nd.mesh].primitives.forEach(function (p) {
        if (p.mode !== undefined && p.mode !== 4) return;      /* triangles only */
        if (p.attributes.POSITION === undefined) return;
        if (p.material !== undefined && mats[p.material] === null) return;
        prims.push({ p: p, m: m, node: isDyn ? ni : -1 });
      });
      (nd.children || []).forEach(function (c) { visit(c, m, isDyn); });
    }
    var scene = J.scenes ? J.scenes[J.scene || 0] : { nodes: nodes.map(function (_, i) { return i; }) };
    scene.nodes.forEach(function (n) { visit(n, ident(), false); });
    /* static first, then dynamic grouped by node */
    prims.sort(function (a, b) { return (a.node < 0 ? -1 : a.node) - (b.node < 0 ? -1 : b.node); });
    var nv = 0, ni = 0;
    prims.forEach(function (o) {
      o.pos = accessor(g, o.p.attributes.POSITION);
      o.idx = o.p.indices !== undefined ? accessor(g, o.p.indices) : null;
      nv += o.pos.data.length / 3; ni += o.idx ? o.idx.data.length : o.pos.data.length / 3;
    });
    var P = new Float32Array(nv * 3), C = new Float32Array(nv * 3), I = new Uint32Array(ni);
    var vo = 0, io = 0, lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    var staticCount = 0, draws = [];
    prims.forEach(function (o) {
      o.lo = [Infinity, Infinity, Infinity]; o.hi = [-Infinity, -Infinity, -Infinity];
      var base = mats[o.p.material] || [0.72, 0.72, 0.72], col = null, cn = 0, cs = 1;
      if (o.p.attributes.COLOR_0 !== undefined) {
        col = accessor(g, o.p.attributes.COLOR_0); cn = col.n;
        cs = col.type === 5121 ? 1 / 255 : col.type === 5123 ? 1 / 65535 : 1;
      }
      var d = o.pos.data, cnt = d.length / 3, dyn = o.node >= 0;
      for (var k = 0; k < cnt; k++) {
        var p = [d[k * 3], d[k * 3 + 1], d[k * 3 + 2]], w = xform(o.m, p);   /* w: world position at rest */
        var s = dyn ? p : w;                                               /* stored: mesh space if animated */
        P[(vo + k) * 3] = s[0]; P[(vo + k) * 3 + 1] = s[1]; P[(vo + k) * 3 + 2] = s[2];
        for (var j = 0; j < 3; j++) {
          if (w[j] < lo[j]) lo[j] = w[j]; if (w[j] > hi[j]) hi[j] = w[j];
          if (w[j] < o.lo[j]) o.lo[j] = w[j]; if (w[j] > o.hi[j]) o.hi[j] = w[j];
        }
        for (j = 0; j < 3; j++) C[(vo + k) * 3 + j] = col ? base[j] * col.data[k * cn + j] * cs : base[j];
      }
      var start = io;
      if (o.idx) { var id = o.idx.data; for (k = 0; k < id.length; k++) I[io + k] = id[k] + vo; io += id.length; }
      else { for (k = 0; k < cnt; k++) I[io + k] = vo + k; io += cnt; }
      vo += cnt;
      if (!dyn) staticCount = io;
      else if (draws.length && draws[draws.length - 1].node === o.node) draws[draws.length - 1].count += io - start;
      else draws.push({ node: o.node, offset: start, count: io - start });
    });
    /* Framing box: leave out primitives that span most of the scene horizontally (ground planes, sky
       domes, terrain skirts) so the camera frames the street rather than the empty margins. */
    var span = Math.max(hi[0] - lo[0], hi[2] - lo[2]), flo = [Infinity, Infinity, Infinity], fhi = [-Infinity, -Infinity, -Infinity], kept = 0;
    prims.forEach(function (o) {
      if (!(o.hi[0] >= o.lo[0])) return;
      if (Math.max(o.hi[0] - o.lo[0], o.hi[2] - o.lo[2]) > 0.45 * span) return;
      kept++;
      for (var j = 0; j < 3; j++) { flo[j] = Math.min(flo[j], o.lo[j]); fhi[j] = Math.max(fhi[j], o.hi[j]); }
    });
    if (!kept) { flo = lo.slice(); fhi = hi.slice(); }
    var ego = -1;
    nodes.forEach(function (nd, i) { if (nd.name === "ego_track" && animated[i]) ego = i; });
    return { P: P, C: C, I: I, lo: lo, hi: hi, flo: flo, fhi: fhi, tris: ni / 3, staticCount: staticCount, draws: draws,
      nodes: nodes, parent: parent, restLocal: restLocal, chans: anim.chans, duration: anim.duration, dynNodes: dynNodes,
      animated: animated, ego: ego };
  }
  /* world matrices of the dynamic nodes (and the ego track) at time t */
  function poseAt(f, time) {
    var local = {}, world = {}, tmp = [0, 0, 0, 0];
    f.chans.forEach(function (c) {
      var L = local[c.node];
      if (!L) {
        var nd = f.nodes[c.node];
        L = local[c.node] = { t: (nd.translation || [0, 0, 0]).slice(), r: (nd.rotation || [0, 0, 0, 1]).slice(), s: (nd.scale || [1, 1, 1]).slice() };
      }
      sample(c, time, tmp);
      var dst = c.path === "translation" ? L.t : c.path === "rotation" ? L.r : L.s;
      for (var j = 0; j < c.n; j++) dst[j] = tmp[j];
    });
    function wm(ni) {
      if (world[ni]) return world[ni];
      var L = local[ni] ? trs(local[ni].t, local[ni].r, local[ni].s) : f.restLocal[ni];
      var p = f.parent[ni];
      return (world[ni] = p === undefined ? L : mul(wm(p), L));
    }
    f.dynNodes.forEach(wm);
    if (f.ego >= 0) wm(f.ego);
    return world;
  }
  function degenerate(m) {
    return Math.abs(m[0]) + Math.abs(m[1]) + Math.abs(m[2]) + Math.abs(m[4]) + Math.abs(m[5]) + Math.abs(m[6]) +
      Math.abs(m[8]) + Math.abs(m[9]) + Math.abs(m[10]) < 1e-7;
  }

  /* ------------------------------------------------------------ rendering */
  var VS = "#version 300 es\nlayout(location=0) in vec3 aP; layout(location=1) in vec3 aC; uniform mat4 uVP; uniform mat4 uM; out vec3 vC; out vec3 vW;\n" +
    "void main(){ vC=aC; vec4 w=uM*vec4(aP,1.0); vW=w.xyz; gl_Position=uVP*w; }";
  var FS = "#version 300 es\nprecision highp float; in vec3 vC; in vec3 vW; uniform vec3 uL; uniform vec3 uEye; uniform vec3 uBg; uniform float uFog; out vec4 o;\n" +
    "void main(){ vec3 n=normalize(cross(dFdx(vW),dFdy(vW))); if(dot(n,uEye-vW)<0.0) n=-n;\n" +
    " float d=max(dot(n,normalize(uL)),0.0); float h=0.5+0.5*n.y; vec3 c=vC*(0.34+0.18*h+0.62*d);\n" +
    " float f=clamp(length(uEye-vW)*uFog,0.0,0.55); o=vec4(mix(pow(c,vec3(0.4545)),uBg,f),1.0); }";
  var IDENT = new Float32Array(ident());
  function compile(gl, type, src) {
    var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }

  /* Models ship as <name>.glb.js scripts (tools/offline_assets.py) so the page also works from file://, where
     fetch() between local files is blocked. Each script stores the binary as base64 in window.DM_GLB[url]. */
  var glbCache = {};
  function b64ToBuffer(b64) {
    var bin = atob(b64), n = bin.length, out = new Uint8Array(n);
    for (var i = 0; i < n; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function loadGlb(url) {
    var key = url.split("?")[0];
    if (glbCache[key]) return glbCache[key];
    glbCache[key] = new Promise(function (resolve, reject) {
      var store = window.DM_GLB = window.DM_GLB || {};
      function take() { var b = b64ToBuffer(store[key]); delete store[key]; resolve(b); }
      if (store[key]) { take(); return; }
      var tag = document.createElement("script");
      tag.src = key + ".js";
      tag.async = true;
      tag.onload = function () { tag.remove(); if (store[key]) take(); else reject(new Error("empty model script")); };
      tag.onerror = function () {
        tag.remove();
        fetch(url).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.arrayBuffer(); }).then(resolve, reject);
      };
      document.head.appendChild(tag);
    });
    glbCache[key].catch(function () { delete glbCache[key]; });
    return glbCache[key];
  }

  function mount(container, url, opts) {
    opts = opts || {};
    var canvas = document.createElement("canvas");
    canvas.className = "glb-canvas";
    canvas.setAttribute("aria-label", opts.label || "Interactive 3D model of the scene");
    canvas.tabIndex = 0;
    var status = document.createElement("div");
    status.className = "glb-status";
    status.textContent = "Loading 3D scene…";
    container.appendChild(canvas);
    container.appendChild(status);
    var gl = canvas.getContext("webgl2", { antialias: true });
    var dead = false, raf = 0, poll = 0, ro = null, io = null, model = null;
    var clock = typeof opts.clock === "function" ? opts.clock : null, onScreen = true;
    var time = 0, pose = null, egoOff = [0, 0, 0];
    var api = { destroy: function () {}, setTime: function () {} };
    Object.defineProperty(api, "duration", { enumerable: true, get: function () { return model ? model.f.duration : 0; } });
    if (!gl) { status.textContent = "WebGL 2 is not available in this browser."; return api; }
    var prog = gl.createProgram();
    gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, VS));
    gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(prog);
    var U = { vp: gl.getUniformLocation(prog, "uVP"), m: gl.getUniformLocation(prog, "uM"), l: gl.getUniformLocation(prog, "uL"),
      eye: gl.getUniformLocation(prog, "uEye"), bg: gl.getUniformLocation(prog, "uBg"), fog: gl.getUniformLocation(prog, "uFog") };
    var cam = { az: 0, el: 0.6, dist: 50, tgt: [0, 0, 0], home: null };
    function bgColor() {
      var c = getComputedStyle(container).backgroundColor.match(/[\d.]+/g) || [245, 241, 234];
      return [c[0] / 255, c[1] / 255, c[2] / 255];
    }
    /* evaluate the animation at time t (seconds); returns true when it changed anything */
    function applyTime(t) {
      t = +t || 0;
      if (t < 0) t = 0;
      if (Math.abs(t - time) < 1e-6 && pose) return false;
      time = t;
      if (!model || !model.f.duration) return false;
      var f = model.f;
      pose = poseAt(f, time);
      if (f.ego >= 0 && opts.follow !== false) {
        var w = pose[f.ego], r = model.ego0;
        egoOff = [w[12] - r[12], w[13] - r[13], w[14] - r[14]];
      }
      return true;
    }
    function draw() {
      raf = 0;
      if (dead || !model) return;
      var w = canvas.clientWidth, h = canvas.clientHeight, dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
      gl.viewport(0, 0, canvas.width, canvas.height);
      var bg = bgColor();
      gl.clearColor(bg[0], bg[1], bg[2], 1);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      var tg = [cam.tgt[0] + egoOff[0], cam.tgt[1] + egoOff[1], cam.tgt[2] + egoOff[2]];
      var ce = Math.cos(cam.el), eye = [tg[0] + cam.dist * ce * Math.sin(cam.az), tg[1] + cam.dist * Math.sin(cam.el), tg[2] + cam.dist * ce * Math.cos(cam.az)];
      var vp = mul(perspective(0.8, w / Math.max(h, 1), Math.max(cam.dist / 500, 0.05), cam.dist * 20 + model.radius * 4), lookAt(eye, tg, [0, 1, 0]));
      gl.useProgram(prog);
      gl.uniformMatrix4fv(U.vp, false, new Float32Array(vp));
      gl.uniform3fv(U.l, [0.45, 0.85, 0.35]);
      gl.uniform3fv(U.eye, eye);
      gl.uniform3fv(U.bg, bg);
      gl.uniform1f(U.fog, 0.55 / (model.focus * 4));
      gl.bindVertexArray(model.vao);
      gl.uniformMatrix4fv(U.m, false, IDENT);
      if (model.f.staticCount) gl.drawElements(gl.TRIANGLES, model.f.staticCount, gl.UNSIGNED_INT, 0);
      var world = pose || model.pose0;
      model.f.draws.forEach(function (d) {
        var m = world[d.node];
        if (!m || degenerate(m)) return;                 /* scale 0: hidden at this time */
        gl.uniformMatrix4fv(U.m, false, new Float32Array(m));
        gl.drawElements(gl.TRIANGLES, d.count, gl.UNSIGNED_INT, d.offset * 4);
      });
    }
    function redraw() { if (!raf && !dead) raf = requestAnimationFrame(draw); }
    function reset() { if (cam.home) { cam.az = cam.home.az; cam.el = cam.home.el; cam.dist = cam.home.dist; cam.tgt = cam.home.tgt.slice(); redraw(); } }
    /* clock polling: one cheap read per animation frame while on screen; draws only when the time moved */
    function tick() {
      poll = 0;
      if (dead || !clock || !onScreen || !model || !model.f.duration) return;
      var t;
      try { t = clock(); } catch (e) { t = time; }
      if (applyTime(t)) { if (raf) { cancelAnimationFrame(raf); raf = 0; } draw(); }
      poll = requestAnimationFrame(tick);
    }
    function startPoll() { if (!poll && !dead && clock && onScreen && model && model.f.duration) poll = requestAnimationFrame(tick); }

    /* controls */
    var drag = null, pinch = null;
    canvas.addEventListener("contextmenu", function (e) { e.preventDefault(); });
    canvas.addEventListener("pointerdown", function (e) {
      canvas.setPointerCapture(e.pointerId);
      drag = { x: e.clientX, y: e.clientY, pan: e.button === 2 || e.shiftKey, id: e.pointerId };
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!drag || drag.id !== e.pointerId || pinch) return;
      var dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      drag.x = e.clientX; drag.y = e.clientY;
      if (drag.pan) {
        var s = cam.dist * 0.0016, ca = Math.cos(cam.az), sa = Math.sin(cam.az);
        cam.tgt[0] -= (dx * ca - dy * sa * Math.sin(cam.el)) * s;
        cam.tgt[2] -= (-dx * sa - dy * ca * Math.sin(cam.el)) * s;
        cam.tgt[1] += dy * Math.cos(cam.el) * s;
      } else {
        cam.az -= dx * 0.008;
        cam.el = Math.max(0.03, Math.min(1.5, cam.el + dy * 0.006));
      }
      redraw();
    });
    function up() { drag = null; }
    canvas.addEventListener("pointerup", up);
    canvas.addEventListener("pointercancel", up);
    canvas.addEventListener("wheel", function (e) {
      e.preventDefault();
      cam.dist = Math.max(model ? model.focus * 0.04 : 1, Math.min(model ? model.radius * 3 : 1e4, cam.dist * Math.exp(e.deltaY * 0.0012)));
      redraw();
    }, { passive: false });
    canvas.addEventListener("touchstart", function (e) {
      if (e.touches.length === 2) pinch = { d: Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY), dist: cam.dist };
    }, { passive: true });
    canvas.addEventListener("touchmove", function (e) {
      if (!pinch || e.touches.length !== 2) return;
      e.preventDefault();
      var d = Math.hypot(e.touches[0].clientX - e.touches[1].clientX, e.touches[0].clientY - e.touches[1].clientY);
      cam.dist = pinch.dist * pinch.d / Math.max(d, 1);
      redraw();
    }, { passive: false });
    canvas.addEventListener("touchend", function (e) { if (e.touches.length < 2) pinch = null; });
    canvas.addEventListener("dblclick", reset);
    canvas.addEventListener("keydown", function (e) {
      var k = e.key, step = 0.08;
      if (k === "ArrowLeft") cam.az += step; else if (k === "ArrowRight") cam.az -= step;
      else if (k === "ArrowUp") cam.el = Math.min(1.5, cam.el + step); else if (k === "ArrowDown") cam.el = Math.max(0.03, cam.el - step);
      else if (k === "+" || k === "=") cam.dist *= 0.9; else if (k === "-") cam.dist *= 1.1;
      else if (k === "0") { reset(); return; } else return;
      e.preventDefault(); redraw();
    });
    if (window.ResizeObserver) { ro = new ResizeObserver(redraw); ro.observe(canvas); }
    if (clock && window.IntersectionObserver) {
      io = new IntersectionObserver(function (entries) {
        onScreen = entries[entries.length - 1].isIntersecting;
        if (onScreen) startPoll();
      });
      io.observe(canvas);
    }
    var themeObs = new MutationObserver(redraw);
    themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

    var pending = 0;
    loadGlb(url).then(function (buf) {
      if (dead) return;
      var f = build(parseGlb(buf));
      var vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      function vb(data, loc) {
        var b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 3, gl.FLOAT, false, 0, 0);
      }
      vb(f.P, 0); vb(f.C, 1);
      var ib = gl.createBuffer(); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ib); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, f.I, gl.STATIC_DRAW);
      gl.bindVertexArray(null);
      var radius = Math.max(Math.hypot(f.hi[0] - f.lo[0], f.hi[1] - f.lo[1], f.hi[2] - f.lo[2]) / 2, 1);
      var c = [(f.flo[0] + f.fhi[0]) / 2, (f.flo[1] + f.fhi[1]) / 2, (f.flo[2] + f.fhi[2]) / 2];
      var focus = Math.max(Math.hypot(f.fhi[0] - f.flo[0], f.fhi[2] - f.flo[2]) / 2, 5);
      var pose0 = poseAt(f, 0);
      model = { vao: vao, radius: radius, focus: focus, f: f, pose0: pose0, ego0: f.ego >= 0 ? pose0[f.ego] : null };
      /* the ego rig starts at the world origin; orbit around it when it lies inside the scene */
      var inside = f.flo[0] <= 0 && f.fhi[0] >= 0 && f.flo[2] <= 0 && f.fhi[2] >= 0;
      var t = opts.target || (inside ? [12, 0, 0] : [c[0], f.flo[1], c[2]]);   /* a little ahead of the ego */
      /* default: from behind and to the left of the ego (which faces +X), looking down the road */
      cam.home = { az: opts.azimuth !== undefined ? opts.azimuth : (inside ? -Math.PI / 2 + 0.35 : 0.7), el: inside ? 0.42 : 0.62,
        dist: (opts.distance || (inside ? Math.min(focus * 0.9, 60) : Math.min(focus * 1.45, 140))), tgt: t };
      pose = null;
      applyTime(clock ? (function () { try { return clock(); } catch (e) { return pending; } })() : pending);
      reset();
      status.textContent = "";
      status.classList.add("done");
      startPoll();
      if (opts.onload) opts.onload({ tris: f.tris, duration: f.duration, animatedNodes: f.draws.length, lo: f.lo, hi: f.hi, flo: f.flo, fhi: f.fhi });
    }).catch(function (err) { if (!dead) status.textContent = "Could not load the 3D scene (" + err.message + ")."; });

    api.setTime = function (seconds) {
      if (!model) { pending = +seconds || 0; return; }
      if (applyTime(seconds)) redraw();
    };
    api.destroy = function () {
      dead = true;
      if (raf) cancelAnimationFrame(raf);
      if (poll) cancelAnimationFrame(poll);
      if (ro) ro.disconnect();
      if (io) io.disconnect();
      themeObs.disconnect();
      var ext = gl.getExtension("WEBGL_lose_context"); if (ext) ext.loseContext();
      container.innerHTML = "";
    };
    return api;
  }
  window.DMGlb = { mount: mount };
})();
