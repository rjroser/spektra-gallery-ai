'use strict';
/* Foxden front end: library grid, develop view with a WebGL renderer
   that applies spektrafilm-baked 3D LUTs live, batch tools and export queue. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const deep = (o) => JSON.parse(JSON.stringify(o));
const isMac = navigator.platform.includes('Mac');

const api = {
  async get(url) { const r = await fetch(url); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText); return r.json(); },
  async post(url, body, opts = {}) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}), signal: opts.signal });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    return r;
  },
  async postJSON(url, body) { return (await api.post(url, body)).json(); },
};

// Errors in the window go to the app's log, for bug reports. A repeated one is noted once.
const notedErrors = new Set();
function noteError(e) {
  const msg = e && e.stack ? (e.stack.includes(e.message) ? e.stack : `${e.name}: ${e.message}\n${e.stack}`) : String((e && e.message) || e);
  if (notedErrors.has(msg) || notedErrors.size >= 30) return;
  notedErrors.add(msg); api.post('/api/page-error', { message: msg }).catch(() => {});
}
window.addEventListener('error', (e) => noteError(e.error || e.message));
window.addEventListener('unhandledrejection', (e) => noteError(e.reason));

// ------------------------------------------------------------------ state
const S = {
  init: null, consts: null,
  images: [], byId: new Map(), filtered: [],
  sel: new Set(), active: null, anchor: null, prevActive: null,
  view: 'library', autoSync: false,
  clipboard: null, clipboardKeys: null,
  history: [], redo: [], txn: null,
  seq: 0, folder: null,
  pendingSave: new Set(), inflightSaves: new Map(),
  hoverPreset: null,
  accurateOn: true, before: false,
  cropMode: false, cropDraft: null, cropAspect: 'free',
  zoom: { fit: true, scale: 1, cx: 0, cy: 0 },
  jobs: [],
};

// ------------------------------------------------------------------ control schema
const LABEL_GROUPS = { stock: 'Film & print stock', exposure: 'Exposure', wb: 'White balance', enlarger: 'Negative & enlarger',
  tone: 'Tone & color', wheels: 'Color wheels', effects: 'Grain & optics', denoise: 'Noise reduction', advanced: 'Diffusion filters & advanced', remove: 'AI removals', geometry: 'Crop & rotate' };

// what each one does, in plain words, is in tips.js
const SECTIONS = [
  { title: 'Film stock', rows: [
    { k: 'film', type: 'film', label: 'Film' },
    { k: 'print', type: 'print', label: 'Print' },
    { k: 'scan_film', type: 'check', label: 'Scan the film directly (no print)' },
  ] },
  { title: 'Exposure & white balance', extra: 'autowb', rows: [
    { k: 'auto_exposure', type: 'check', label: 'Auto exposure', dyn: 'autoev' },
    { k: 'exposure', label: 'Exposure', min: -4, max: 4, step: 0.05, fmt: 2 },
    { k: 'temp', label: 'Temperature', min: -100, max: 100, step: 1, fmt: 0, cls: 'wb-t' },
    { k: 'tint', label: 'Tint', min: -100, max: 100, step: 1, fmt: 0, cls: 'wb-g' },
  ] },
  { title: 'Negative & enlarger', rows: [
    { k: 'neg_exposure', label: 'Neg. exposure', min: -4, max: 4, step: 0.05, fmt: 2 },
    { k: 'print_exposure', label: 'Print exposure', min: -2, max: 2, step: 0.02, fmt: 2 },
    { k: 'y_filter', label: 'Y filter',  min: -30, max: 30, step: 0.5, fmt: 1, cls: 'f-y' },
    { k: 'm_filter', label: 'M filter', min: -30, max: 30, step: 0.5, fmt: 1, cls: 'f-m' },
    { k: 'preflash', label: 'Pre-flash', min: 0, max: 0.1, step: 0.001, fmt: 3 },
  ] },
  { title: 'Tone', rows: [
    { k: 'contrast', label: 'Film gamma', min: 0.5, max: 1.6, step: 0.01, fmt: 2 },
    { k: 'couplers', label: 'DIR couplers', min: 0, max: 2, step: 0.01, fmt: 2 },
    { k: 'saturation', label: 'Saturation', min: -100, max: 100, step: 1, fmt: 0 },
  ] },
  { title: 'Color wheels', custom: 'wheels' },
  { title: 'Grain & optics', rows: [
    { k: 'grain', type: 'check', label: 'Film grain' },
    { k: 'grain_size', label: 'Grain size', min: 0.2, max: 4, step: 0.05, fmt: 2 },
    { k: 'format', type: 'format', label: 'Film format' },
    { k: 'halation', label: 'Halation', min: 0, max: 5, step: 0.05, fmt: 2 },
    { k: 'scatter', label: 'Scatter', min: 0, max: 5, step: 0.05, fmt: 2 },
    { k: 'sharpen', label: 'Scan sharpen', min: 0, max: 2, step: 0.05, fmt: 2 },
  ] },
  { title: 'Noise reduction', extra: 'noise', rows: [
    { k: 'nr_ai', type: 'check', label: 'AI denoise' },
    { k: 'nr_ai_amount', label: 'AI amount', min: 0, max: 100, step: 1, fmt: 0 },
    { k: 'nr_luma', label: 'Luminance', min: 0, max: 100, step: 1, fmt: 0 },
    { k: 'nr_detail', label: 'Detail', min: 0, max: 100, step: 1, fmt: 0 },
    { k: 'nr_color', label: 'Color', min: 0, max: 100, step: 1, fmt: 0 },
  ] },
  { title: 'AI Remove', custom: 'heal' },
  { title: 'Crop & rotate', custom: 'crop' },
];
const SLIDERS = {};
SECTIONS.forEach((sec) => (sec.rows || []).forEach((r) => (SLIDERS[r.k] = r)));

// ------------------------------------------------------------------ helpers
function img(id) { return S.byId.get(id); }
function activeImg() { return S.active ? img(S.active) : null; }
function readyIds(ids) { return ids.filter((id) => img(id) && img(id).status === 'ready'); }
function selectedIds() { return S.filtered.filter((id) => S.sel.has(id)); }
// the selection, or else the current photo, unless a filter hides it from the Library
function batchIds() {
  const ids = selectedIds();
  return ids.length ? ids : S.active && (S.view === 'develop' || S.filtered.includes(S.active)) ? [S.active] : [];
}
function toast(msg, ms = 1800) {
  const t = $('#toast'); t.textContent = msg; t.classList.remove('hidden');
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add('hidden'), ms);
}
function lookKey(s) { return JSON.stringify(S.init.lut_keys.map((k) => (typeof s[k] === 'number' ? +s[k].toFixed(4) : s[k]))); }
function isEdited(s) {
  const d = S.init.defaults;
  return Object.keys(d).some((k) => JSON.stringify(d[k]) !== JSON.stringify(s[k]));
}
function stockName(id) {
  const st = S.init.stocks; const f = [...st.films, ...st.prints].find((x) => x.id === id); return f ? f.name : id;
}
function filmInfo(id) { return S.init.stocks.films.find((x) => x.id === id); }
function filmISO(id) {
  const f = S.init && S.init.stocks && S.init.stocks.films.find((x) => x.id === id);
  if (f && f.iso) return f.iso;
  const m = /(\d{2,4})/.exec(id); return m ? +m[1] : 200;
}
function isMonoStock(id) {
  const st = S.init && S.init.stocks; if (!st) return false;
  const f = [...st.films, ...st.prints].find((x) => x.id === id); return !!(f && f.mono);
}
function isMono(s) { return isMonoStock(s.film) || (!s.scan_film && isMonoStock(s.print)); }
function hashStr(s) { let h = 2166136261; for (const c of s) { h ^= c.charCodeAt(0); h = Math.imul(h, 16777619); } return (h >>> 0) / 4294967296; }

// scene gains - mirror of engine.scene_gains
const XYZ_TO_PROPHOTO = [[1.3459433, -0.2556075, -0.0511118], [-0.5445989, 1.5081673, 0.0205351], [0, 0, 1.2118128]];
const PROPHOTO_Y = [0.2880402, 0.7118741, 0.0000857];
function daylightXY(t) {
  t = clamp(t, 4000, 25000);
  const x = t <= 7000 ? -4.6070e9 / t ** 3 + 2.9678e6 / t ** 2 + 0.09911e3 / t + 0.244063
    : -2.0064e9 / t ** 3 + 1.9018e6 / t ** 2 + 0.24748e3 / t + 0.237040;
  return [x, -3 * x * x + 2.870 * x - 0.275];
}
function whiteRGB(t) {
  const [x, y] = daylightXY(t); const X = x / y, Z = (1 - x - y) / y;
  return XYZ_TO_PROPHOTO.map((r) => r[0] * X + r[1] + r[2] * Z);
}
function sceneGains(s, autoEv) {
  const tRef = 6500, tLight = 1e6 / (1e6 / tRef - s.temp);
  const a = whiteRGB(tRef), b = whiteRGB(tLight);
  const g = [a[0] / b[0], a[1] / b[1], a[2] / b[2]];
  g[1] *= 2 ** (-s.tint * 0.006);
  const y = PROPHOTO_Y[0] * g[0] + PROPHOTO_Y[1] * g[1] + PROPHOTO_Y[2] * g[2];
  const ev = s.exposure + (s.auto_exposure ? (autoEv || 0) : 0);
  const m = 2 ** ev / y;
  return g.map((v) => v * m);
}
// color wheels - mirror of engine.wheel_params
const WHEELS = [['wheel_shadows', 'Shadows'], ['wheel_midtones', 'Midtones'], ['wheel_highlights', 'Highlights']];
const wheelRGB = (x, y) => [1.5748 * y, -0.1873 * x - 0.4681 * y, 1.8556 * x];
function wheelParams(s) {
  const [a, b, c] = WHEELS.map(([k]) => s[k] || [0, 0, 0]);
  if (![...a, ...b, ...c].some((v) => v)) return null;
  return {
    lift: wheelRGB(a[0], a[1]).map((v) => 0.12 * v + 0.2 * a[2]),
    power: wheelRGB(b[0], b[1]).map((v) => 2 ** -(0.5 * v + b[2])),
    gain: wheelRGB(c[0], c[1]).map((v) => 2 ** (0.3 * v + 0.7 * c[2])),
  };
}
const FORMAT_MM = { half: 24, 35: 36, 645: 56, 66: 56, 67: 70, 69: 84, 45: 120 };
function grainAmp(s) {
  const mm = FORMAT_MM[s.format] || 36;
  return 0.045 * Math.sqrt(filmISO(s.film) / 400) * Math.sqrt(s.grain_size) * (36 / mm);
}

// ------------------------------------------------------------------ WebGL renderer
const VS = `#version 300 es
in vec2 p; void main(){ gl_Position = vec4(p, 0.0, 1.0); }`;
const FS = `#version 300 es
precision highp float; precision highp sampler3D;
uniform sampler2D uImg; uniform sampler2D uHalo; uniform sampler3D uLut;
uniform vec2 uCanvas; uniform vec2 uOffset; uniform float uScale;
uniform vec2 uRotSize; uniform vec4 uCrop; uniform int uRot;
uniform vec3 uGains; uniform vec3 uBeforeGains; uniform float uHal; uniform float uSat; uniform float uMono;
uniform float uWheels; uniform vec3 uLift; uniform vec3 uPower; uniform vec3 uGain;
uniform float uCamK; uniform float uCamLod; uniform float uEnlK; uniform float uEnlLod;
uniform float uGrainAmp; uniform float uGrainCells; uniform float uPxPerCell; uniform float uSeed;
uniform int uMode; uniform float uLutN; uniform float uEvLo; uniform float uEvSpan; uniform vec3 uBg;
out vec4 o;
vec2 srcUV(vec2 r){
  if(uRot==1) return vec2(r.y, 1.0-r.x);
  if(uRot==2) return vec2(1.0-r.x, 1.0-r.y);
  if(uRot==3) return vec2(1.0-r.y, r.x);
  return r;
}
float h(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * 0.1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
vec3 cellNoise(vec2 c){
  float a = (h(c) - 0.5) * 3.4641;
  vec3 per = (vec3(h(c + 17.17), h(c + 41.31), h(c + 73.97)) - 0.5) * 3.4641;
  return 0.75 * a + 0.45 * per;
}
vec3 grain(vec2 c){
  vec2 i = floor(c); vec2 f = fract(c); f = f*f*(3.0-2.0*f);
  vec3 a = cellNoise(i), b = cellNoise(i+vec2(1,0)), cc = cellNoise(i+vec2(0,1)), d = cellNoise(i+vec2(1,1));
  return mix(mix(a,b,f.x), mix(cc,d,f.x), f.y) * 1.6;
}
vec3 srgbEnc(vec3 x){ x = clamp(x, 0.0, 1.0); return mix(12.92*x, 1.055*pow(x, vec3(1.0/2.4)) - 0.055, step(0.0031308, x)); }
void main(){
  vec2 frag = vec2(gl_FragCoord.x, uCanvas.y - gl_FragCoord.y);
  vec2 fp = (frag - uOffset) / uScale;
  vec2 frame = uCrop.zw * uRotSize;
  if (fp.x < 0.0 || fp.y < 0.0 || fp.x > frame.x || fp.y > frame.y) { o = vec4(uBg, 1.0); return; }
  vec2 uv = srcUV(uCrop.xy + fp / uRotSize);
  vec3 lin = texture(uImg, uv).rgb;
  if (uMode == 1) {
    // "before": plain linear-to-sRGB of the camera data (ProPhoto primaries approx. converted)
    vec3 x = lin * uBeforeGains;
    mat3 m = mat3(2.0341, -0.2288, -0.0086, -0.7276, 1.2317, -0.1533, -0.3065, -0.0029, 1.1619);
    o = vec4(srgbEnc(m * x), 1.0); return;
  }
  vec3 x = lin;
  if (uHal > 0.0) { vec3 b = texture(uHalo, uv).rgb; vec3 s = vec3(0.06, 0.018, 0.0) * uHal; x = x * (1.0 - s) + b * s; }
  // diffusion filters (approximation; the full simulation replaces it): lens = glow, enlarger = shadow glow
  if (uCamK > 0.0) { vec3 b = textureLod(uHalo, uv, uCamLod).rgb; x = x * (1.0 - uCamK) + b * uCamK; }
  if (uEnlK > 0.0) { vec3 b = textureLod(uHalo, uv, uEnlLod).rgb; x = 1.0 / ((1.0 - uEnlK) / max(x, vec3(1e-6)) + uEnlK / max(b, vec3(1e-6))); }
  x *= uGains;
  vec3 u = clamp((log2(max(x, vec3(1e-12)) / 0.18) - uEvLo) / uEvSpan, 0.0, 1.0);
  vec3 y = texture(uLut, u * (uLutN - 1.0) / uLutN + 0.5 / uLutN).rgb;
  if (uGrainAmp > 0.0) {
    vec2 gc = fp / max(frame.x, frame.y) * uGrainCells + uSeed;
    float att = min(1.0, sqrt(max(uPxPerCell, 1e-3)));
    vec3 bell = 4.0 * y * (1.0 - y);
    y = clamp(y + uGrainAmp * att * grain(gc) * (0.25 + 0.75 * bell), 0.0, 1.0);
  }
  if (uMono > 0.5) y = vec3(dot(y, vec3(0.2126, 0.7152, 0.0722)));   // B&W stock: neutral, mono grain
  else if (uSat != 0.0) { float l = dot(y, vec3(0.2126, 0.7152, 0.0722)); y = clamp(l + (y - l) * (1.0 + uSat / 100.0), 0.0, 1.0); }
  if (uWheels > 0.5) y = clamp(pow(max(uGain * (y + uLift * (1.0 - y)), vec3(1e-9)), uPower), 0.0, 1.0);
  o = vec4(y, 1.0);
}`;

class Renderer {
  constructor(canvas) {
    this.c = canvas;
    const gl = (this.gl = canvas.getContext('webgl2', { antialias: false, premultipliedAlpha: false, alpha: false }));
    if (!gl) throw new Error('WebGL2 is not available in this browser');
    this.extCBF = gl.getExtension('EXT_color_buffer_float');
    const sh = (t, src) => { const s = gl.createShader(t); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
    const p = (this.prog = gl.createProgram());
    gl.attachShader(p, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    this.u = {};
    const n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
    for (let i = 0; i < n; i++) { const a = gl.getActiveUniform(p, i); this.u[a.name] = gl.getUniformLocation(p, a.name); }
    this.vao = gl.createVertexArray(); gl.bindVertexArray(this.vao);
    const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(p, 'p'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    this.lut = null; this.image = null;
    // small offscreen target for the histogram
    this.histW = 192; this.histH = 128;
    this.fbo = gl.createFramebuffer(); this.fboTex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, this.fboTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, this.histW, this.histH, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.fboTex, 0);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    this.histPixels = new Uint8Array(this.histW * this.histH * 4);
  }
  makeImageTexture(u16, w, h, mip) {
    const gl = this.gl;
    const rgba = new Uint16Array(w * h * 4);
    for (let i = 0, j = 0; i < u16.length; i += 3, j += 4) { rgba[j] = u16[i]; rgba[j + 1] = u16[i + 1]; rgba[j + 2] = u16[i + 2]; rgba[j + 3] = 0x3c00; }
    const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, rgba);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    if (mip && this.extCBF) { gl.generateMipmap(gl.TEXTURE_2D); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR); }
    else gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    return t;
  }
  makeLut(u16, n) {
    const gl = this.gl; const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_3D, t);
    gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGB16F, n, n, n, 0, gl.RGB, gl.HALF_FLOAT, u16);
    for (const p of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T, gl.TEXTURE_WRAP_R]) gl.texParameteri(gl.TEXTURE_3D, p, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    return t;
  }
  del(t) { if (t) this.gl.deleteTexture(t); }
  resize() {
    const dpr = window.devicePixelRatio || 1; const r = this.c.getBoundingClientRect();
    const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
    if (this.c.width !== w || this.c.height !== h) { this.c.width = w; this.c.height = h; }
    return { w, h, dpr };
  }
  draw(P, target) {
    const gl = this.gl; const u = this.u;
    const W = target ? this.histW : this.c.width, H = target ? this.histH : this.c.height;
    gl.bindFramebuffer(gl.FRAMEBUFFER, target ? this.fbo : null);
    gl.viewport(0, 0, W, H);
    if (!this.image || !this.lut) { gl.clearColor(0.067, 0.071, 0.075, 1); gl.clear(gl.COLOR_BUFFER_BIT); return; }
    gl.useProgram(this.prog); gl.bindVertexArray(this.vao);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this.image.tex); gl.uniform1i(u.uImg, 0);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, this.image.halo); gl.uniform1i(u.uHalo, 1);
    gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_3D, this.lut); gl.uniform1i(u.uLut, 2);
    gl.uniform2f(u.uCanvas, W, H);
    gl.uniform2f(u.uOffset, P.offset[0], P.offset[1]); gl.uniform1f(u.uScale, P.scale);
    gl.uniform2f(u.uRotSize, P.rotSize[0], P.rotSize[1]);
    gl.uniform4f(u.uCrop, ...P.crop); gl.uniform1i(u.uRot, P.rot);
    gl.uniform3f(u.uGains, ...P.gains); gl.uniform3f(u.uBeforeGains, ...P.beforeGains);
    gl.uniform1f(u.uHal, P.hal); gl.uniform1f(u.uSat, P.sat); gl.uniform1f(u.uMono, P.mono ? 1 : 0);
    gl.uniform1f(u.uWheels, P.wheels ? 1 : 0);
    if (P.wheels) { gl.uniform3f(u.uLift, ...P.wheels.lift); gl.uniform3f(u.uPower, ...P.wheels.power); gl.uniform3f(u.uGain, ...P.wheels.gain); }
    gl.uniform1f(u.uCamK, P.camK || 0); gl.uniform1f(u.uCamLod, P.camLod || 0);
    gl.uniform1f(u.uEnlK, P.enlK || 0); gl.uniform1f(u.uEnlLod, P.enlLod || 0);
    gl.uniform1f(u.uGrainAmp, P.grainAmp); gl.uniform1f(u.uGrainCells, P.grainCells);
    gl.uniform1f(u.uPxPerCell, P.pxPerCell); gl.uniform1f(u.uSeed, P.seed);
    gl.uniform1i(u.uMode, P.mode); gl.uniform1f(u.uLutN, S.consts.LUT_N);
    gl.uniform1f(u.uEvLo, S.consts.EV_LO); gl.uniform1f(u.uEvSpan, S.consts.EV_SPAN);
    gl.uniform3f(u.uBg, 0.067, 0.071, 0.075);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (target) { gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, this.histPixels); gl.bindFramebuffer(gl.FRAMEBUFFER, null); }
  }
}

let R = null;
const texCache = new Map(); // `${id}|${healHash}` -> {tex, halo, w, h, heal}
const shown = new Map();    // id -> texture entry currently displayed for that photo
const lutCache = new Map(); // lookKey -> texture
const loading = new Map();  // `${id}${healSig}` -> promise
const healHashes = new Map();
let lutInflight = null, lutWanted = null, currentLutKey = null;

function stableJSON(v) {
  if (Array.isArray(v)) return '[' + v.map(stableJSON).join(',') + ']';
  if (v && typeof v === 'object') return '{' + Object.keys(v).sort().map((k) => JSON.stringify(k) + ':' + stableJSON(v[k])).join(',') + '}';
  return JSON.stringify(v);
}
function healSig(id) { return stableJSON((img(id).settings.heal) || []); }
const NR_KEYS = ['nr_ai', 'nr_ai_amount', 'nr_luma', 'nr_detail', 'nr_color'];
function nrOf(s) { return s.nr_ai || s.nr_luma > 0 || s.nr_color > 0 ? Object.fromEntries(NR_KEYS.map((k) => [k, s[k]])) : null; }
function nrSig(id) { const nr = nrOf(img(id).settings); return nr ? stableJSON(nr) : ''; }
function upToDate(id) { const e = shown.get(id); return !!e && e.heal === healSig(id) && e.nr === nrSig(id); }
// query string of the preview with these removals and noise reduction (built on the server on first use, then cached)
async function variantQuery(id, heal, nr) {
  if (!heal.length && !nr) return '';
  const k = id + stableJSON([heal, nr]);
  if (healHashes.has(k)) return healHashes.get(k);
  const r = await api.postJSON('/api/heal', { id, heal, nr });
  const q = '?' + [r.h && `h=${r.h}`, r.n && `n=${r.n}`].filter(Boolean).join('&');
  healHashes.set(k, q); return q;
}
async function fetchPreview(id, heal, nr) {
  for (let attempt = 0; ; attempt++) {
    const q = await variantQuery(id, heal, nr);
    const [a, b] = await Promise.all([fetch(`/api/preview/${id}${q}`), fetch(`/api/halo/${id}${q}`)]);
    if (a.ok && b.ok) return [a, b];
    healHashes.delete(id + stableJSON([heal, nr]));     // it was tidied away on the server: build it again
    if (attempt) throw new Error('preview not available');
  }
}
async function loadPreview(id, { plain = false } = {}) {
  const heal = deep(img(id).settings.heal || []); const sig = stableJSON(heal);
  const nr = plain ? null : nrOf(img(id).settings); const nsig = nr ? stableJSON(nr) : '';
  const key = id + sig + '|' + nsig;
  if (loading.has(key)) return loading.get(key);
  const p = (async () => {
    let e = texCache.get(key);
    if (e) { texCache.delete(key); texCache.set(key, e); }
    else {
      const [a, b] = await fetchPreview(id, heal, nr);
      const w = +a.headers.get('X-W'), hgt = +a.headers.get('X-H');
      const hw = +b.headers.get('X-W'), hh = +b.headers.get('X-H');
      const [ab, bb] = await Promise.all([a.arrayBuffer(), b.arrayBuffer()]);
      e = { id, tex: R.makeImageTexture(new Uint16Array(ab), w, hgt, true), halo: R.makeImageTexture(new Uint16Array(bb), hw, hh, true), w, h: hgt, hw, hh, heal: sig, nr: nsig };
      texCache.set(key, e);
    }
    // show it if it's the current removals, or an earlier step of them that's further along than
    // what's on screen (so quick successive strokes appear one by one instead of all at the end)
    if (img(id) && !upToDate(id) && (healSig(id) === sig || prefixLen(id, sig) > prefixLen(id, (shown.get(id) || {}).heal))) {
      shown.set(id, e);
      if (id === S.active) { requestRender(); drawHealOverlay(); }
    }
    trimTextures(e);
    return e;
  })();
  loading.set(key, p);
  try { return await p; } finally { loading.delete(key); }
}
function trimTextures(keep) {
  const drop = ([k, v]) => {
    if (shown.get(v.id) === v) shown.delete(v.id);
    R.del(v.tex); R.del(v.halo); texCache.delete(k);
  };
  // trying out noise reduction makes a new picture for every slider position: keep the last few
  const tries = [...texCache].filter(([, v]) => v.id === keep.id && v.heal === keep.heal && v.nr && v !== keep && shown.get(v.id) !== v);
  tries.slice(0, -3).forEach(drop);
  while (texCache.size > 9) {
    const old = [...texCache].find(([, v]) => v.id !== S.active && v !== keep);
    if (!old) break;
    drop(old);
  }
}
// how many of the photo's current removals a displayed heal signature covers (-1 if it isn't a prefix)
function prefixLen(id, sig) {
  if (sig === undefined) return -1;
  const cur = img(id).settings.heal || [];
  for (let n = cur.length; n >= 0; n--) if (stableJSON(cur.slice(0, n)) === sig) return n;
  return -1;
}
S.healBusy = false; S.nrBusy = false;
const nrRunning = new Set();
async function refreshHeal(id) {
  const want = id + healSig(id) + '|' + nrSig(id);
  const onlyNoise = !texCache.has(want) && (shown.get(id) || {}).heal === healSig(id);
  if (onlyNoise) {      // one at a time while a slider moves; the newest position follows
    if (nrRunning.has(id)) return;
    nrRunning.add(id);
  }
  if (id === S.active) { if (onlyNoise) S.nrBusy = true; else if (!texCache.has(want)) S.healBusy = true; updateBadge(); }
  try { await loadPreview(id); }
  catch (e) { toast((onlyNoise ? 'Noise reduction failed: ' : 'AI remove failed: ') + e.message, 4000); }
  finally {
    if (onlyNoise) nrRunning.delete(id);
    if (id === S.active) {
      S.nrBusy = nrRunning.has(id);
      S.healBusy = !S.nrBusy && [...loading.keys()].some((k) => k.startsWith(id + '['));   // other strokes still running
      requestRender(); invalidateAccurate(); updateBadge(); drawHealOverlay();
    }
    if (onlyNoise && img(id) && !upToDate(id) && want !== id + healSig(id) + '|' + nrSig(id)) refreshHeal(id);
  }
}

function ensureLut(settings) {
  const key = lookKey(settings);
  if (lutCache.has(key)) {
    const t = lutCache.get(key); lutCache.delete(key); lutCache.set(key, t);
    if (R.lut !== t) { R.lut = t; currentLutKey = key; requestRender(); }
    lutWanted = null;
    return;
  }
  lutWanted = { key, settings: deep(settings) };
  if (!lutInflight) fetchLut();
}
async function fetchLut() {
  if (!lutWanted) return;
  const want = lutWanted; lutWanted = null;
  lutInflight = want.key;
  setBadge('busy', 'Baking film LUT…', true);
  try {
    const r = await api.post('/api/lut', { settings: want.settings });
    const n = +r.headers.get('X-N');
    const t = R.makeLut(new Uint16Array(await r.arrayBuffer()), n);
    lutCache.set(want.key, t);
    while (lutCache.size > 40) { const [k, v] = lutCache.entries().next().value; if (v === R.lut) break; R.del(v); lutCache.delete(k); }
    const cur = displaySettings();
    if (cur && lookKey(cur) === want.key) { R.lut = t; currentLutKey = want.key; requestRender(); }
  } catch (e) { console.error(e); noteError(e); toast('LUT error: ' + e.message); }
  lutInflight = null;
  if (lutWanted) fetchLut(); else { const cur = displaySettings(); if (cur) ensureLut(cur); updateBadge(); }
}

// ------------------------------------------------------------------ develop view geometry
function displaySettings() {
  const im = activeImg(); if (!im) return null;
  if (S.hoverPreset) { const h = S.hoverPreset; return { ...im.settings, ...h, adv: { ...(im.settings.adv || {}), ...(h.adv || {}) } }; }
  return im.settings;
}
function frameGeom(s, e) {
  const rot = s.rotate % 4;
  const rotSize = rot % 2 ? [e.h, e.w] : [e.w, e.h];
  const crop = S.cropMode ? [0, 0, 1, 1] : s.crop;
  return { rot, rotSize, crop, frame: [crop[2] * rotSize[0], crop[3] * rotSize[1]] };
}
function viewTransform(g) {
  const { w, h, dpr } = R.resize();
  const pad = 18 * dpr;
  const fitScale = Math.min((w - 2 * pad) / g.frame[0], (h - 2 * pad) / g.frame[1]);
  let scale, cx, cy;
  if (S.zoom.fit || S.cropMode) { scale = fitScale; cx = g.frame[0] / 2; cy = g.frame[1] / 2; }
  else {
    scale = S.zoom.scale;
    const hw = w / 2 / scale, hh = h / 2 / scale;
    S.zoom.cx = g.frame[0] <= 2 * hw ? g.frame[0] / 2 : clamp(S.zoom.cx, hw, g.frame[0] - hw);
    S.zoom.cy = g.frame[1] <= 2 * hh ? g.frame[1] / 2 : clamp(S.zoom.cy, hh, g.frame[1] - hh);
    cx = S.zoom.cx; cy = S.zoom.cy;
  }
  return { scale, fitScale, offset: [w / 2 - cx * scale, h / 2 - cy * scale], w, h, dpr };
}

let renderQueued = false, histTimer = null;
function requestRender() { if (!renderQueued) { renderQueued = true; requestAnimationFrame(render); } }
function render() {
  renderQueued = false;
  if (S.view !== 'develop' || !R) return;
  const im = activeImg(); const e = im && shown.get(im.id);
  R.image = e || null;
  if (!im || !e) { R.draw({}); return; }
  const s = displaySettings();
  const g = frameGeom(s, e); const v = viewTransform(g);
  const cells = 4200 * Math.max(g.crop[2] * (g.rot % 2 ? e.h : e.w), g.crop[3] * (g.rot % 2 ? e.w : e.h)) / Math.max(e.w, e.h);
  const frameLong = Math.max(g.frame[0], g.frame[1]);
  const P = {
    offset: v.offset, scale: v.scale, rotSize: g.rotSize, crop: g.crop, rot: g.rot,
    gains: sceneGains(s, im.auto_ev), beforeGains: [2 ** (im.auto_ev || 0), 2 ** (im.auto_ev || 0), 2 ** (im.auto_ev || 0)],
    hal: s.halation, sat: s.saturation, mono: isMono(s), wheels: wheelParams(s), ...diffusionUniforms(s, e),
    grainAmp: s.grain ? grainAmp(s) : 0, grainCells: cells, pxPerCell: v.scale * frameLong / cells,
    seed: hashStr(im.id) * 1000, mode: S.before ? 1 : 0,
  };
  R.draw(P);
  $('#zoom-label').textContent = S.zoom.fit || S.cropMode ? 'Fit' : `${Math.round(v.scale * 100)}% of preview`;
  $('#viewer').classList.toggle('zoomed', !S.zoom.fit);
  positionOverlays(g, v);
  clearTimeout(histTimer);
  histTimer = setTimeout(() => drawHistogram(P, g), 60);
}

function fitRectCss(g, v) {
  return { left: v.offset[0] / v.dpr, top: v.offset[1] / v.dpr, width: g.frame[0] * v.scale / v.dpr, height: g.frame[1] * v.scale / v.dpr };
}
function positionOverlays(g, v) {
  const r = fitRectCss(g, v);
  for (const el of [$('#accurate'), $('#placeholder')]) Object.assign(el.style, { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' });
  if (S.cropMode) positionCropBox(g, v);
  if (S.healMode) drawHealOverlay();
}

function drawHistogram(P, g) {
  if (!R || !R.image || !R.lut) return;
  const sc = Math.min(R.histW / g.frame[0], R.histH / g.frame[1]);
  const Q = { ...P, scale: sc, offset: [(R.histW - g.frame[0] * sc) / 2, (R.histH - g.frame[1] * sc) / 2], grainAmp: 0, mode: S.before ? 1 : 0 };
  R.draw(Q, true);
  const px = R.histPixels; const bins = [new Uint32Array(64), new Uint32Array(64), new Uint32Array(64)];
  const x0 = Math.ceil(Q.offset[0]), x1 = Math.floor(R.histW - Q.offset[0]), y0 = Math.ceil(Q.offset[1]), y1 = Math.floor(R.histH - Q.offset[1]);
  for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) { const i = (y * R.histW + x) * 4; bins[0][px[i] >> 2]++; bins[1][px[i + 1] >> 2]++; bins[2][px[i + 2] >> 2]++; }
  const c = $('#hist'); const ctx = c.getContext('2d');
  const W = c.width = c.clientWidth * devicePixelRatio, H = c.height = c.clientHeight * devicePixelRatio;
  ctx.clearRect(0, 0, W, H);
  let mx = 1; for (const b of bins) for (let i = 1; i < 63; i++) mx = Math.max(mx, b[i]);
  ctx.globalCompositeOperation = 'lighter';
  const cols = ['rgba(230,80,70,0.65)', 'rgba(90,200,110,0.6)', 'rgba(80,130,240,0.65)'];
  bins.forEach((b, ci) => {
    ctx.fillStyle = cols[ci]; ctx.beginPath(); ctx.moveTo(0, H);
    for (let i = 0; i < 64; i++) ctx.lineTo((i + 0.5) / 64 * W, H - Math.min(1, b[i] / mx) * (H - 4));
    ctx.lineTo(W, H); ctx.closePath(); ctx.fill();
  });
  ctx.globalCompositeOperation = 'source-over';
}

// ------------------------------------------------------------------ accurate (full simulation) preview
let accTimer = null, accAbort = null, accShownFor = null;
function invalidateAccurate() {
  $('#accurate').classList.add('hidden'); accShownFor = null;
  if (accAbort) { accAbort.abort(); accAbort = null; }
  clearTimeout(accTimer);
  if (S.view === 'develop') accTimer = setTimeout(requestAccurate, 650);
  updateBadge();
}
async function requestAccurate() {
  const im = activeImg(); const e = im && shown.get(im.id);
  if (!S.accurateOn || S.view !== 'develop' || !im || !e || !upToDate(im.id) || S.healMode || S.cropMode || S.hoverPreset || !S.zoom.fit || S.before) { updateBadge(); return; }
  const s = deep(im.settings); const key = im.id + JSON.stringify(s);
  const g = frameGeom(s, e); const v = viewTransform(g);
  const longEdge = Math.round(Math.max(g.frame[0], g.frame[1]) * v.scale);
  const ctl = new AbortController(); accAbort = ctl;
  setBadge('busy', 'Rendering full simulation…', true);
  try {
    const r = await api.post('/api/accurate', { id: im.id, settings: s, long_edge: Math.min(2048, longEdge) }, { signal: ctl.signal });
    if (r.status === 204) return;
    const blob = await r.blob();
    const cur = activeImg();
    if (!cur || cur.id + JSON.stringify(cur.settings) !== key || ctl.signal.aborted) return;
    const el = $('#accurate');
    const url = URL.createObjectURL(blob);
    el.onload = () => { URL.revokeObjectURL(el._u); el._u = url; if (accShownFor === key && S.zoom.fit && !S.before) el.classList.remove('hidden'); updateBadge(); };
    accShownFor = key; el.src = url;
  } catch (err) { if (err.name !== 'AbortError') { console.error(err); setBadge('', 'Full simulation failed: ' + err.message); } }
  finally { if (accAbort === ctl) accAbort = null; updateBadge(); }
}
function setBadge(kind, text, transient) {
  const b = $('#badge'); b.className = 'badge ' + (kind || ''); b.textContent = text;
  if (!transient) b._t = text;
}
function updateBadge() {
  if (S.healBusy) return setBadge('busy', 'AI removing…', true);
  if (S.nrBusy) return setBadge('busy', 'Reducing noise…', true);
  if (lutInflight) return setBadge('busy', 'Baking film LUT…', true);
  if (accAbort) return setBadge('busy', 'Rendering full simulation…', true);
  if (!$('#accurate').classList.contains('hidden')) return setBadge('full', '✓ Full simulation');
  if (S.hoverPreset) return setBadge('', 'Preset preview');
  setBadge('', S.accurateOn ? 'GPU preview' : 'GPU preview (full sim off · A)');
}

// ------------------------------------------------------------------ editing
function targetIds() {
  const sel = readyIds(selectedIds());
  if (S.view === 'library') return sel.length ? sel : batchIds();
  const multi = S.autoSync && sel.length > 1 && sel.includes(S.active);
  return multi ? sel : (S.active ? [S.active] : []);
}
function beginTxn(ids) {
  if (S.txn) return;
  S.txn = { ids, before: Object.fromEntries(ids.map((id) => [id, deep(img(id).settings)])) };
}
function commitTxn() {
  const t = S.txn; S.txn = null; if (!t) return;
  const after = Object.fromEntries(t.ids.map((id) => [id, deep(img(id).settings)]));
  if (JSON.stringify(after) === JSON.stringify(t.before)) return;
  S.history.push({ ids: t.ids, before: t.before, after }); S.redo = [];
  if (S.history.length > 300) S.history.shift();
}
function setParam(k, v, { commit = true } = {}) {
  const ids = targetIds(); if (!ids.length) return;
  beginTxn(ids);
  for (const id of ids) { img(id).settings[k] = deep(v); markDirty(id); }
  if (commit) commitTxn();
  afterSettingsChange(ids);
}
function applySettingsMap(map, label) {
  const ids = Object.keys(map).filter((id) => img(id)); if (!ids.length) return;
  const before = Object.fromEntries(ids.map((id) => [id, deep(img(id).settings)]));
  for (const id of ids) { img(id).settings = deep(map[id]); markDirty(id); }
  S.history.push({ ids, before, after: deep(map) }); S.redo = [];
  afterSettingsChange(ids);
  if (label) toast(label);
}
function patchIds(ids, patch, label, { mergeAdv = false } = {}) {
  ids = readyIds(ids);
  if (!ids.length) return toast('Nothing selected');
  const map = {};
  for (const id of ids) {
    const cur = deep(img(id).settings);
    map[id] = { ...cur, ...deep(patch) };
    if (mergeAdv && patch.adv) map[id].adv = { ...(cur.adv || {}), ...deep(patch.adv) };
  }
  applySettingsMap(map, label ? `${label} → ${ids.length} photo${ids.length > 1 ? 's' : ''}` : null);
}
function afterSettingsChange(ids) {
  if (ids.includes(S.active)) {
    if (shown.has(S.active) && !upToDate(S.active)) refreshHeal(S.active);
    const s = displaySettings(); if (s) ensureLut(s);
    requestRender(); invalidateAccurate(); syncControls();
  }
  for (const id of ids) updateCell(id);
}
function undo() {
  const h = S.history.pop(); if (!h) return toast('Nothing to undo');
  for (const id of h.ids) if (img(id)) { img(id).settings = deep(h.before[id]); markDirty(id); }
  S.redo.push(h); afterSettingsChange(h.ids); toast('Undo');
}
function redo() {
  const h = S.redo.pop(); if (!h) return;
  for (const id of h.ids) if (img(id)) { img(id).settings = deep(h.after[id]); markDirty(id); }
  S.history.push(h); afterSettingsChange(h.ids); toast('Redo');
}

let saveTimer = null;
function markDirty(id) { S.pendingSave.add(id); clearTimeout(saveTimer); saveTimer = setTimeout(flushSaves, 140); }
let saving = null;
// one save at a time, so an older one can never land after a newer one
async function flushSaves() {
  clearTimeout(saveTimer);
  while (saving) await saving;
  const ids = [...S.pendingSave].filter((id) => img(id)); S.pendingSave.clear();
  if (!ids.length) return true;
  const folder = S.folder, map = Object.fromEntries(ids.map((id) => [id, deep(img(id).settings)]));
  ids.forEach((id) => S.inflightSaves.set(id, (S.inflightSaves.get(id) || 0) + 1));
  let ok = true;
  saving = api.postJSON('/api/settings', { folder, settings_by_id: map }).catch((e) => {
    ok = false; toast('Save failed, trying again: ' + e.message);
    if (S.folder === folder) ids.forEach((id) => S.pendingSave.add(id));
    clearTimeout(saveTimer); saveTimer = setTimeout(flushSaves, 2000);
  });
  await saving; saving = null;
  ids.forEach((id) => S.inflightSaves.set(id, S.inflightSaves.get(id) - 1));
  return ok;
}

// ------------------------------------------------------------------ controls panel
function fmtVal(r, v) { return (+v).toFixed(r.fmt ?? 2); }
function buildControls() {
  const root = $('#controls'); root.innerHTML = '';
  const st = S.init.stocks;
  const closed = JSON.parse(localStorage.getItem('sg.closed') || '[]');
  for (const sec of SECTIONS) {
    const el = document.createElement('div'); el.className = 'sec' + (closed.includes(sec.title) ? ' closed' : '');
    el.innerHTML = `<div class="sh"><span>${sec.title}</span><span class="tw">▾</span></div><div class="sb"></div>`;
    $('.sh', el).onclick = () => {
      el.classList.toggle('closed');
      const c = $$('.sec.closed .sh span:first-child').map((x) => x.textContent); localStorage.setItem('sg.closed', JSON.stringify(c));
    };
    const body = $('.sb', el);
    if (sec.custom === 'heal') buildHealPanel(body);
    if (sec.custom === 'wheels') buildWheels(body);
    if (sec.custom === 'crop') {
      body.innerHTML = `<div class="tools">
        <button id="t-crop" title="Crop tool (R)">Crop tool</button>
        <button id="t-rotl" title="Rotate left (⌘[)">⟲ Left</button>
        <button id="t-rotr" title="Rotate right (⌘])">⟳ Right</button>
        <button id="t-cropreset" title="Reset crop and rotation">Reset</button></div>
        <div class="row full" style="margin-top:8px"><label>Aspect</label><select id="t-aspect">
          <option value="free">Free</option><option value="orig">Original</option><option value="1">1 : 1</option>
          <option value="1.5">3 : 2</option><option value="0.6667">2 : 3</option><option value="1.25">5 : 4</option><option value="0.8">4 : 5</option>
          <option value="1.3333">4 : 3</option><option value="1.7778">16 : 9</option><option value="2.39">2.39 : 1</option></select></div>`;
      $('#t-crop', body).onclick = () => toggleCrop();
      $('#t-rotl', body).onclick = () => rotate(-1);
      $('#t-rotr', body).onclick = () => rotate(1);
      $('#t-cropreset', body).onclick = () => { setParam('crop', [0, 0, 1, 1], { commit: false }); setParam('rotate', 0); if (S.cropMode) { S.cropDraft = [0, 0, 1, 1]; requestRender(); } };
      $('#t-aspect', body).onchange = (ev) => { S.cropAspect = ev.target.value; if (S.cropMode) { applyAspectToDraft(); requestRender(); } };
    }
    for (const r of sec.rows || []) {
      const row = document.createElement('div'); row.dataset.k = r.k;
      if (r.type === 'check') {
        row.className = 'row full';
        row.innerHTML = `<span></span><label class="check"><input type="checkbox"> <span>${r.label}</span></label>`;
        const cb = $('input', row); cb.onchange = () => setParam(r.k, cb.checked);
        if (r.dyn === 'autoev') row.querySelector('label span').id = 'autoev-label';
      } else if (r.type === 'film' || r.type === 'print' || r.type === 'format') {
        row.className = 'row full';
        let opts = '';
        if (r.type === 'film') {
          const grp = (t, list) => `<optgroup label="${t}">` + list.map((f) => `<option value="${f.id}">${f.name}</option>`).join('') + '</optgroup>';
          const col = st.films.filter((f) => !f.mono);
          opts = grp('Color negative', col.filter((f) => f.type === 'negative' && f.use !== 'cine'))
            + grp('Cinema negative', col.filter((f) => f.type === 'negative' && f.use === 'cine'))
            + grp('Slide (positive)', col.filter((f) => f.type === 'positive'))
            + grp('Black & white', st.films.filter((f) => f.mono));
        } else if (r.type === 'print') {
          const grp = (t, list) => `<optgroup label="${t}">` + list.map((f) => `<option value="${f.id}">${f.name}</option>`).join('') + '</optgroup>';
          opts = grp('Color', st.prints.filter((f) => !f.mono)) + grp('Black & white', st.prints.filter((f) => f.mono));
        }
        else opts = Object.entries(S.init.formats).map(([k, v]) => `<option value="${k}">${v}</option>`).join('');
        row.innerHTML = `<label>${r.label}</label><select>${opts}</select>`;
        const sel = $('select', row);
        sel.onchange = () => {
          if (r.type === 'film') {
            const f = filmInfo(sel.value); const ids = targetIds(); beginTxn(ids);
            for (const id of ids) {
              const s = img(id).settings; s.film = sel.value;
              if (f) {
                s.scan_film = f.type === 'positive';
                const hasTarget = f.target_print && S.init.stocks.prints.some((p) => p.id === f.target_print);
                if (hasTarget && (f.use === 'cine' || f.mono)) s.print = f.target_print;
                // leaving B&W: don't keep a colour film on B&W print film
                else if (!f.mono && isMonoStock(s.print)) s.print = hasTarget ? f.target_print : 'kodak_portra_endura';
              }
              markDirty(id);
            }
            commitTxn(); afterSettingsChange(ids);
          } else setParam(r.k, sel.value);
        };
      } else {
        row.className = 'row';
        row.innerHTML = `<label>${r.label}</label>
          <input type="range" min="${r.min}" max="${r.max}" step="${r.step}" class="${r.cls || ''}">
          <input type="number" min="${r.min}" max="${r.max}" step="${r.step}">`;
        const rng = $('input[type=range]', row), num = $('input[type=number]', row);
        rng.addEventListener('input', () => { num.value = fmtVal(r, rng.value); setParam(r.k, +rng.value, { commit: false }); });
        rng.addEventListener('change', () => commitTxn());
        rng.addEventListener('dblclick', () => setParam(r.k, S.init.defaults[r.k]));
        num.addEventListener('change', () => {
          if (num.value === '') return syncControls();      // emptied: back to what it was
          // typing can go past the slider, except where that means nothing
          const [lo, hi] = r.k === 'temp' || r.k.startsWith('nr_') ? [r.min, r.max] : [r.min < 0 ? r.min * 4 : r.min, r.max * 4];
          num.value = fmtVal(r, clamp(+num.value, lo, hi)); setParam(r.k, +num.value);
        });
        $('label', row).addEventListener('dblclick', () => setParam(r.k, S.init.defaults[r.k]));
      }
      body.appendChild(row);
    }
    if (sec.extra === 'autowb') {
      const t = document.createElement('div'); t.className = 'tools';
      t.innerHTML = '<button id="t-autowb" title="Neutralize the light, per photo, for the selected photos (⇧⌘U)">Auto white balance</button>';
      body.appendChild(t); $('#t-autowb', t).onclick = () => autoWB();
    }
    if (sec.extra === 'noise') {
      const t = document.createElement('div'); t.className = 'tools noise-tools';
      t.innerHTML = '<button id="t-noise" title="Compare before and after at full size (N)">Compare at 100%…</button>';
      body.appendChild(t); $('#t-noise', t).onclick = () => noiseDialog();
      const n = document.createElement('div'); n.className = 'sub-note';
      n.textContent = 'AI denoise runs on your Mac, free. It cleans the photo before the film look, so film grain is still added. For a fully clean photo, turn off Film grain too.';
      body.appendChild(n);
    }
    root.appendChild(el);
  }
  buildAdvanced(root);
}
// Auto white balance: measured per photo on the server (cached linear thumbnail), then applied
// to every target photo in one undoable step
async function autoWB() {
  const ids = targetIds(); if (!ids.length) return toast('Nothing selected');
  toast(ids.length > 1 ? `Measuring white balance on ${ids.length} photos…` : 'Measuring white balance…', 15000);
  let r;
  try { r = await api.postJSON('/api/autowb', { ids }); } catch (e) { return toast('Auto white balance failed: ' + e.message, 4000); }
  const map = {};
  for (const id of ids) {
    const v = r.wb && r.wb[id];
    if (v && img(id)) map[id] = { ...deep(img(id).settings), temp: v.temp, tint: v.tint };
  }
  const n = Object.keys(map).length;
  if (!n) return toast('Auto white balance: photos are still importing');
  const sg = (v) => (v > 0 ? '+' : '') + v;
  const one = n === 1 ? map[Object.keys(map)[0]] : null;
  applySettingsMap(map, one ? `Auto white balance: temperature ${sg(one.temp)}, tint ${sg(one.tint)}` : `Auto white balance → ${n} photos`);
}
// Color wheels: drag anywhere on a wheel to nudge it from where it is (half speed, Shift = finer), as in Resolve
function buildWheels(body) {
  const stops = Array.from({ length: 25 }, (_, i) => {   // the ring shows the color each direction adds
    const t = (90 - i * 15) * Math.PI / 180; const c = wheelRGB(Math.cos(t), Math.sin(t));
    const lo = Math.min(...c), hi = Math.max(...c);
    return `rgb(${c.map((v) => Math.round(45 + 185 * (v - lo) / (hi - lo))).join(' ')}) ${i * 15}deg`;
  }).join(',');
  body.innerHTML = `<div class="wheels">${WHEELS.map(([k, label]) => `<div class="wheel" data-w="${k}">
      <label>${label}</label>
      <div class="disc" style="--ring: conic-gradient(${stops})"><i></i></div>
      <input type="range" min="-100" max="100" step="1" aria-label="${label} brightness">
      <input type="number" min="-100" max="100" step="1" aria-label="${label} brightness"></div>`).join('')}</div>
    <div class="tools"><button id="t-wheels-reset">Reset wheels</button></div>`;
  $('#t-wheels-reset', body).onclick = () => { WHEELS.forEach(([k]) => setParam(k, [0, 0, 0], { commit: false })); commitTxn(); };
  for (const el of $$('.wheel', body)) {
    const k = el.dataset.w; const disc = $('.disc', el), rng = $('input[type=range]', el), num = $('input[type=number]', el);
    const cur = () => { const im = activeImg(); return (im && im.settings[k]) || [0, 0, 0]; };
    const setLevel = (v, opts) => { const [x, y] = cur(); setParam(k, [x, y, clamp(v, -100, 100) / 100], opts); };
    let drag = null;
    disc.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      e.preventDefault(); disc.setPointerCapture(e.pointerId);
      const [x, y] = cur(); drag = { x, y, px: e.clientX, py: e.clientY };
    });
    disc.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const f = (e.shiftKey ? 0.125 : 0.5) / (disc.clientWidth / 2);
      drag.x += (e.clientX - drag.px) * f; drag.y -= (e.clientY - drag.py) * f; drag.px = e.clientX; drag.py = e.clientY;
      const r = Math.max(1, Math.hypot(drag.x, drag.y)); drag.x /= r; drag.y /= r;
      setParam(k, [+drag.x.toFixed(4), +drag.y.toFixed(4), cur()[2]], { commit: false });
    });
    const end = () => { if (drag) { drag = null; commitTxn(); } };
    disc.addEventListener('pointerup', end); disc.addEventListener('pointercancel', end);
    disc.addEventListener('dblclick', () => setParam(k, [0, 0, cur()[2]]));
    rng.addEventListener('input', () => setLevel(+rng.value, { commit: false }));
    rng.addEventListener('change', () => commitTxn());
    rng.addEventListener('dblclick', () => setLevel(0));
    num.addEventListener('change', () => setLevel(+num.value || 0));
    $('label', el).addEventListener('dblclick', () => setParam(k, [0, 0, 0]));
  }
}
function syncWheels(s, others) {
  for (const el of $$('#controls .wheel')) {
    const k = el.dataset.w; const [x, y, level] = s[k] || [0, 0, 0];
    el.classList.toggle('mixed', others.length > 1 && others.some((o) => JSON.stringify(o[k]) !== JSON.stringify(others[0][k])));
    const dot = $('.disc i', el); dot.style.left = `${50 + 44 * x}%`; dot.style.top = `${50 - 44 * y}%`;
    const rng = $('input[type=range]', el), num = $('input[type=number]', el);
    rng.value = Math.round(level * 100);
    if (document.activeElement !== num) num.value = Math.round(level * 100);
  }
}
// Noise reduction at full resolution: before and after side by side under a movable divider
function noiseDialog() {
  const im = activeImg(); if (!im || im.status !== 'ready' || $('#nz')) return;
  const rows = SECTIONS.find((x) => x.extra === 'noise').rows;
  const st = noiseDialog.last && noiseDialog.last.id === im.id ? noiseDialog.last : (noiseDialog.last = { id: im.id, u: 0.5, v: 0.5 });
  let split = 0.5, busy = false, again = false, closed = false, view = null;
  modal(`<h2>Noise reduction at 100%</h2>
    <div class="nz-main"><div id="nz"><img id="nz-b" alt="" draggable="false"><img id="nz-a" alt="" draggable="false"><i id="nz-line"></i>
        <span class="badge" id="nz-l">Before</span><span class="badge right">After</span><span class="badge center hidden" id="nz-busy"></span></div>
      <div class="nz-side"><div id="nz-map" title="Click to look at another part"><img src="${thumbUrl(im)}" alt="" draggable="false"><i></i></div>
        ${rows.map((r) => (r.type === 'check'
    ? `<label class="check" data-k="${r.k}"><input type="checkbox"> <span>${r.label}</span></label>`
    : `<div class="row" data-k="${r.k}"><label>${r.label}</label><input type="range" min="0" max="100"><input type="number" min="0" max="100"></div>`)).join('')}
        <div class="sub-note">Drag the photo to move around, and the line to compare. Film grain is left out here so you can see the noise itself.</div></div></div>
    <div class="actions"><div class="spacer"></div><button class="primary" data-a="ok">Done</button></div>`, (root, close) => {
    root.classList.add('nz-modal');
    const box = $('#nz', root), map = $('#nz-map', root);
    const show = () => {
      const pct = split * 100; $('#nz-b', root).style.clipPath = `inset(0 ${100 - pct}% 0 0)`; $('#nz-a', root).style.clipPath = `inset(0 0 0 ${pct}%)`;
      $('#nz-line', root).style.left = pct + '%';
    };
    const sync = () => {
      for (const el of $$('[data-k]', root)) {
        const v = im.settings[el.dataset.k];
        for (const i of $$('input', el)) if (i.type === 'checkbox') i.checked = !!v; else if (document.activeElement !== i || i.type === 'number') i.value = Math.round(v);
      }
    };
    const load = async () => {
      if (busy) { again = true; return; }
      busy = true; again = false;
      const slow = setTimeout(() => { const b = $('#nz-busy', root); b.textContent = view ? 'Reducing noise…' : 'Loading the full-size photo…'; b.classList.remove('hidden'); }, 250);
      try {
        const dpr = window.devicePixelRatio || 1; const w = box.clientWidth, h = box.clientHeight;
        const r = await api.postJSON('/api/noise', { id: im.id, settings: im.settings, u: st.u, v: st.v, size: [Math.round(w * dpr), Math.round(h * dpr)] });
        if (closed) return;
        view = r; if (!again) { st.u = r.u; st.v = r.v; }
        await Promise.all([['#nz-b', r.before], ['#nz-a', r.after]].map(([q, src]) => { const el = $(q, root); el.src = src; return el.decode().catch(() => {}); }));
        $('#nz-b', root).style.transform = $('#nz-a', root).style.transform = '';
        const c = toView([r.u, r.v]); const m = $('i', map); const rot = im.settings.rotate % 2;
        Object.assign(m.style, { left: `${(c[0] - (rot ? r.h : r.w) / 2) * 100}%`, top: `${(c[1] - (rot ? r.w : r.h) / 2) * 100}%`, width: `${(rot ? r.h : r.w) * 100}%`, height: `${(rot ? r.w : r.h) * 100}%` });
      } catch (e) { if (!closed) toast('Could not load the photo at full size: ' + e.message, 5000); }
      finally { clearTimeout(slow); busy = false; if (!closed) { $('#nz-busy', root).classList.add('hidden'); if (again) load(); } }
    };
    // the small photo shows the crop; positions are in the uncropped, unrotated photo
    const toView = (uv) => { const p = invSrcUV(uv, im.settings.rotate % 4), c = im.settings.crop; return [(p[0] - c[0]) / c[2], (p[1] - c[1]) / c[3]]; };
    const go = (uv) => { st.u = clamp(uv[0], 0, 1); st.v = clamp(uv[1], 0, 1); load(); };
    map.onpointerdown = (e) => { const b = $('img', map).getBoundingClientRect(), c = im.settings.crop;
      go(srcUV([c[0] + c[2] * (e.clientX - b.left) / b.width, c[1] + c[3] * (e.clientY - b.top) / b.height], im.settings.rotate % 4)); };
    let drag = null;
    box.onpointerdown = (e) => {
      const b = box.getBoundingClientRect(); const x = (e.clientX - b.left) / b.width;
      drag = { line: Math.abs(x - split) * b.width < 14, x: e.clientX, y: e.clientY }; box.setPointerCapture(e.pointerId); e.preventDefault();
    };
    box.onpointermove = (e) => {
      if (!drag) return;
      const b = box.getBoundingClientRect();
      if (drag.line) { split = clamp((e.clientX - b.left) / b.width, 0, 1); show(); }
      else for (const q of ['#nz-b', '#nz-a']) $(q, root).style.transform = `translate(${e.clientX - drag.x}px, ${e.clientY - drag.y}px)`;
    };
    box.onpointerup = (e) => {
      const d = drag; drag = null; if (!d || d.line || !view) return;
      const b = box.getBoundingClientRect(); const rot = im.settings.rotate % 4; const fw = rot % 2 ? view.h : view.w, fh = rot % 2 ? view.w : view.h;
      const p = invSrcUV([st.u, st.v], rot); go(srcUV([p[0] - (e.clientX - d.x) / b.width * fw, p[1] - (e.clientY - d.y) / b.height * fh], rot));
    };
    for (const el of $$('[data-k]', root)) {
      const k = el.dataset.k; const inputs = $$('input', el);
      const set = (v, commit) => { setParam(k, v, { commit }); sync(); load(); };
      if (inputs[0].type === 'checkbox') inputs[0].onchange = () => set(inputs[0].checked, true);
      else {
        inputs[0].oninput = () => set(+inputs[0].value, false); inputs[0].onchange = () => commitTxn();
        inputs[0].ondblclick = () => set(S.init.defaults[k], true);
        inputs[1].onchange = () => set(clamp(+inputs[1].value || 0, 0, 100), true);
      }
    }
    $('[data-a=ok]', root).onclick = close;
    new MutationObserver((_, o) => { if (!root.isConnected) { closed = true; o.disconnect(); } }).observe($('#modal-root'), { childList: true });
    sync(); show(); load();
  });
}
function syncControls() {
  const im = activeImg();
  $('#controls').classList.toggle('disabled-panel', !im || im.status !== 'ready');
  if (!im) { $('#meta-line').textContent = ''; return; }
  const s = displaySettings();
  const sel = readyIds(selectedIds());
  const others = (S.view === 'library' || S.autoSync) && sel.length > 1 ? sel.map((id) => img(id).settings) : [];
  for (const row of $$('#controls .row[data-k]')) {
    const k = row.dataset.k; const r = SLIDERS[k]; const v = s[k];
    const mixed = others.length > 1 && others.some((o) => JSON.stringify(o[k]) !== JSON.stringify(others[0][k]));
    row.classList.toggle('mixed', mixed);
    if (r.type === 'check') $('input', row).checked = !!v;
    else if (r.type) $('select', row).value = v;
    else {
      const rng = $('input[type=range]', row), num = $('input[type=number]', row);
      if (document.activeElement !== rng) rng.value = v;
      if (document.activeElement !== num) num.value = fmtVal(r, v);
    }
  }
  syncWheels(s, others);
  syncAdvanced(s);
  syncHealPanel();
  const al = $('#autoev-label'); if (al) al.textContent = `Auto exposure (${(im.auto_ev >= 0 ? '+' : '') + (im.auto_ev || 0).toFixed(2)} EV)`;
  const sh = sel.length > 1 ? ` · editing ${targetIds().length}` : '';
  $('#meta-line').textContent = `${im.name}${im.src_w ? ` · ${im.src_w}×${im.src_h}` : ''} · ${stockName(s.film)}${s.scan_film ? '' : ' → ' + stockName(s.print)}${sh}`;
  const ct = $('#t-crop'); if (ct) ct.classList.toggle('on', S.cropMode);
}

// ------------------------------------------------------------------ AI remove tool
S.healMode = false; S.brush = +(localStorage.getItem('sg.brush') || 40); S.healHover = -1;
let healStroke = null, healCursor = null;
function srcUV(r, rot) { return rot === 1 ? [r[1], 1 - r[0]] : rot === 2 ? [1 - r[0], 1 - r[1]] : rot === 3 ? [1 - r[1], r[0]] : r; }
function invSrcUV(u, rot) { return rot === 1 ? [1 - u[1], u[0]] : rot === 2 ? [1 - u[0], 1 - u[1]] : rot === 3 ? [u[1], 1 - u[0]] : u; }
function viewCtx() {
  const im = activeImg(); const e = im && shown.get(im.id); if (!e) return null;
  const s = displaySettings(); const g = frameGeom(s, e); const v = viewTransform(g); return { im, e, s, g, v };
}
function screenToSrc(x, y, c) {
  const fp = [(x * c.v.dpr - c.v.offset[0]) / c.v.scale, (y * c.v.dpr - c.v.offset[1]) / c.v.scale];
  return srcUV([c.g.crop[0] + fp[0] / c.g.rotSize[0], c.g.crop[1] + fp[1] / c.g.rotSize[1]], c.g.rot);
}
function srcToScreen(u, c) {
  const r = invSrcUV(u, c.g.rot);
  const fp = [(r[0] - c.g.crop[0]) * c.g.rotSize[0], (r[1] - c.g.crop[1]) * c.g.rotSize[1]];
  return [(c.v.offset[0] + fp[0] * c.v.scale) / c.v.dpr, (c.v.offset[1] + fp[1] * c.v.scale) / c.v.dpr];
}
const brushToSrc = (c) => (S.brush * c.v.dpr) / c.v.scale / Math.max(c.e.w, c.e.h);
const srcToBrush = (r, c) => (r * Math.max(c.e.w, c.e.h) * c.v.scale) / c.v.dpr;
function setBrush(px) {
  S.brush = clamp(Math.round(px), 3, 400); localStorage.setItem('sg.brush', S.brush);
  const r = $('#t-brush'), n = $('#t-brush-n'); if (r) r.value = S.brush; if (n) n.value = S.brush;
  drawHealOverlay();
}
S.healTool = localStorage.getItem('sg.healtool') || 'remove'; S.genPending = null; S.genResult = null; S.gen = { configured: false };
function buildHealPanel(body) {
  body.innerHTML = `<div class="seg heal-seg"><button data-t="remove" title="Free, runs on your Mac (LaMa)">Remove</button><button data-t="gen" title="Generative fill with Google Gemini">✦ Generate</button></div>
    <div class="sub-note" id="t-heal-help"></div>
    <div class="tools"><button id="t-heal" title="Brush tool (Q)">✦ Brush tool</button><button id="t-heal-undo" title="Delete the last removal or fill">Undo last</button><button id="t-heal-clear">Clear all</button></div>
    <div class="row" style="margin-top:8px"><label>Brush size</label><input type="range" id="t-brush" min="3" max="400" step="1"><input type="number" id="t-brush-n" min="3" max="400"></div>
    <div class="sub-note">[ and ] change size · ⌘-scroll to zoom in · Esc to finish</div>
    <div id="gen-box" class="hidden">
      <textarea id="gen-prompt" rows="2" placeholder="What should appear there? e.g. “a wooden bench”, “calm sea”. Leave empty to remove."></textarea>
      <div class="tools"><button id="gen-go" class="primary">Generate</button><button id="gen-cancel">Cancel selection</button>
        <span class="spacer"></span><button id="gen-settings" title="Choose FLUX or Gemini, keys, model and variations">⚙︎ AI services</button></div>
      <div class="sub-note" id="gen-status"></div>
      <div id="gen-cands"></div>
    </div>
    <div id="t-heal-list"></div>`;
  $$('.heal-seg button', body).forEach((b) => (b.onclick = () => setHealTool(b.dataset.t)));
  $('#t-heal', body).onclick = () => toggleHeal();
  $('#t-heal-clear', body).onclick = () => { clearGenResult(); setHeal([]); };
  $('#t-heal-undo', body).onclick = () => { const im = activeImg(); if (im && im.settings.heal.length) { clearGenResult(); setHeal(im.settings.heal.slice(0, -1)); } };
  $('#t-brush', body).oninput = (e) => setBrush(+e.target.value);
  $('#t-brush-n', body).onchange = (e) => setBrush(+e.target.value);
  $('#gen-go', body).onclick = () => runGenerate();
  $('#gen-cancel', body).onclick = () => { S.genPending = null; drawHealOverlay(); syncGenBox(); };
  $('#gen-settings', body).onclick = () => geminiDialog();
  $('#gen-prompt', body).addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runGenerate(); } });
  setTimeout(() => { setBrush(S.brush); setHealTool(S.healTool, true); }, 0);
}
function setHealTool(t, quiet) {
  S.healTool = t; localStorage.setItem('sg.healtool', t);
  $$('.heal-seg button').forEach((b) => b.classList.toggle('on', b.dataset.t === t));
  $('#t-heal-help').textContent = t === 'gen'
    ? `Paint an area, describe what should be there, and ${svcName()} generates options to choose from. The fill goes in before the film simulation, so grain and colour match. Sends a square crop around the area to ${S.gen.provider === 'flux' ? 'Black Forest Labs' : 'Google'}.`
    : 'Paint over anything to remove it. A local AI model (LaMa) fills it in from the surroundings, on your Mac and free.';
  if (t !== 'gen') S.genPending = null;
  syncGenBox(); drawHealOverlay();
  if (!quiet && t === 'gen' && !S.gen.configured) geminiDialog();
}
function syncGenBox() {
  const box = $('#gen-box'); if (!box) return;
  box.classList.toggle('hidden', S.healTool !== 'gen');
  const st = $('#gen-status');
  if (!S.gen.configured) st.innerHTML = `No ${svcName()} API key yet. <a href="#" id="gen-setkey">Add one</a>.`;
  else if (S.genBusy) st.textContent = `${svcName()} is generating ${S.gen.variations} variation${S.gen.variations > 1 ? 's' : ''}… (usually 10–40 s)`;
  else if (S.genPending) st.textContent = 'Area selected. Describe it and press Generate (or Enter).';
  else if (S.genResult) st.textContent = 'Pick the variation you like. Paint again to generate somewhere else.';
  else st.textContent = `Paint the area to fill. Using ${S.gen.provider === 'flux' ? 'FLUX.1 Fill [pro]' : (S.gen.labels?.[S.gen.model] || S.gen.model)}.`;
  const a = $('#gen-setkey'); if (a) a.onclick = (e) => { e.preventDefault(); geminiDialog(); };
  $('#gen-go').disabled = !S.genPending || S.genBusy || !S.gen.configured;
  const c = $('#gen-cands');
  const r = S.genResult;
  c.innerHTML = r && r.id === S.active ? r.candidates.map((x, i) => `<img src="${x.thumb}" data-i="${i}" class="${i === r.chosen ? 'on' : ''}" title="Variation ${i + 1}">`).join('')
    + `<div class="tools" style="width:100%"><button id="gen-keep" class="primary">Keep</button><button id="gen-discard">Discard</button><button id="gen-more">More variations</button></div>` : '';
  $$('img', c).forEach((el) => (el.onclick = () => chooseCandidate(+el.dataset.i)));
  if (r && r.id === S.active) {
    $('#gen-keep').onclick = () => clearGenResult();
    $('#gen-discard').onclick = () => { const im = activeImg(); const heal = im.settings.heal.slice(); heal.splice(r.index, 1); clearGenResult(); setHeal(heal); };
    $('#gen-more').onclick = () => { const im = activeImg(); const heal = im.settings.heal.slice(); heal.splice(r.index, 1); S.genPending = { pts: r.entry.pts, r: r.entry.r }; $('#gen-prompt').value = r.entry.prompt; clearGenResult(); setHeal(heal); runGenerate(); };
  }
}
function clearGenResult() { S.genResult = null; syncGenBox(); }
async function runGenerate() {
  const im = activeImg(); if (!im || !S.genPending || S.genBusy) return;
  if (!S.gen.configured) return geminiDialog();
  const stroke = S.genPending; const prompt = $('#gen-prompt').value.trim();
  S.genBusy = true; syncGenBox(); setBadge('busy', `${svcName()} is generating…`, true);
  try {
    const r = await api.postJSON('/api/genfill', { id: im.id, stroke, prompt, base_heal: im.settings.heal, n: S.gen.variations });
    if (S.active !== im.id) return;
    S.genPending = null;
    const heal = [...im.settings.heal, { ...r.entry, asset: r.candidates[0].asset }];
    S.genResult = { id: im.id, entry: r.entry, candidates: r.candidates, chosen: 0, index: heal.length - 1 };
    setHeal(heal);
    if (r.errors && r.errors.length) toast(`${r.candidates.length} of ${S.gen.variations} variations worked: ${r.errors[0]}`, 5000);
  } catch (e) { toast(e.message, 7000); }
  finally { S.genBusy = false; syncGenBox(); updateBadge(); drawHealOverlay(); }
}
function chooseCandidate(i) {
  const r = S.genResult; const im = activeImg(); if (!r || !im || r.id !== im.id) return;
  const heal = im.settings.heal.slice(); if (!heal[r.index]) return;
  heal[r.index] = { ...r.entry, asset: r.candidates[i].asset }; r.chosen = i;
  setHeal(heal); syncGenBox();
}
async function loadGenStatus() { try { S.gen = await api.postJSON('/api/gen/status'); } catch { /* ignore */ } syncGenBox(); if ($('#t-heal-help')) setHealTool(S.healTool, true); }
const svcName = () => (S.gen.provider === 'flux' ? 'FLUX' : 'Gemini');
function geminiDialog() {
  const g = S.gen; const models = g.models && g.models.length ? g.models : Object.keys(g.labels || {}).filter((m) => m !== g.flux_model);
  modal(`<h2>AI services for ✦ Generate</h2>
    <div class="mrow"><span>Use</span><div class="radio">
      <label><input type="radio" name="svc" value="flux" ${g.provider === 'flux' ? 'checked' : ''}><span>FLUX.1 Fill [pro] — Black Forest Labs ${g.flux_configured ? '✓' : ''}<small>Made for masked fills (like Lightroom). About 5¢ per image, prepaid credits, so spending stops when they run out.</small></span></label>
      <label><input type="radio" name="svc" value="gemini" ${g.provider !== 'flux' ? 'checked' : ''}><span>Google Gemini (Nano Banana) ${g.gemini_configured ? '✓' : ''}<small>About 3¢ (2 Lite) to 13¢ (Pro) per image, billed to your Google Cloud billing account.</small></span></label>
    </div></div>
    <div id="svc-flux">
      <div class="mrow"><span>FLUX API key</span><input type="password" id="fk" placeholder="${g.flux_configured ? '•••••••• saved in Keychain — paste to replace' : 'Paste your Black Forest Labs key'}" autocomplete="off"></div>
      <div class="note">Get a key and buy credits at dashboard.bfl.ai (API → Keys, API → Credits). $10 is about 200 fills.</div>
    </div>
    <div id="svc-gemini">
      <div class="mrow"><span>Gemini API key</span><input type="password" id="gk" placeholder="${g.gemini_configured ? '•••••••• saved in Keychain — paste to replace' : 'Paste your Gemini API key'}" autocomplete="off"></div>
      <div class="mrow"><span>Gemini model</span><select id="gm">${models.map((m) => `<option value="${m}" ${m === g.model ? 'selected' : ''}>${(g.labels || {})[m] || m}</option>`).join('')}</select></div>
      <div class="note">Image models need billing turned on for your Google Cloud project (AI Studio → Set up billing).</div>
    </div>
    <div class="mrow"><span>Variations</span><select id="gv">${[1, 2, 3, 4].map((n) => `<option ${n === g.variations ? 'selected' : ''}>${n}</option>`).join('')}</select></div>
    <div class="note">Each variation is one paid image. Keys are stored in your Mac's Keychain.</div>
    <div class="note" id="gmsg"></div>
    <div class="actions"><button data-a="get">Get a key…</button><button data-a="del">Remove key</button><div class="spacer"></div><button data-a="cancel">Close</button><button class="primary" data-a="ok">Save</button></div>`,
  (root, close) => {
    const svc = () => $('input[name=svc]:checked', root).value;
    const show = () => {
      $('#svc-flux', root).classList.toggle('hidden', svc() !== 'flux'); $('#svc-gemini', root).classList.toggle('hidden', svc() !== 'gemini');
      const has = svc() === 'flux' ? g.flux_configured && !g.flux_from_env : g.gemini_configured && !g.from_env;
      $('[data-a=del]', root).classList.toggle('hidden', !has);
    };
    $$('input[name=svc]', root).forEach((r) => (r.onchange = show)); show();
    if (g.flux_configured) api.postJSON('/api/gen/flux-credits').then((r) => {
      const n = $('#svc-flux .note', root); if (!n) return;
      if (r.credits != null) n.textContent = `✓ Key saved. Balance: ${Math.round(r.credits)} credits (about $${(r.credits / 100).toFixed(2)}, roughly ${Math.floor(r.credits / 5)} fills). Top up at dashboard.bfl.ai.`;
      else if (r.error) n.textContent = '⚠ ' + r.error;
    }).catch(() => {});
    $('[data-a=get]', root).onclick = () => api.postJSON('/api/open-url', { url: svc() === 'flux' ? 'https://dashboard.bfl.ai' : 'https://aistudio.google.com/apikey' });
    $('[data-a=cancel]', root).onclick = close;
    $('[data-a=del]', root).onclick = async () => {
      S.gen = await api.postJSON(svc() === 'flux' ? '/api/gen/flux-key' : '/api/gen/key', { delete: true }); syncGenBox(); close(); toast(`${svc() === 'flux' ? 'FLUX' : 'Gemini'} key removed`);
    };
    $('[data-a=ok]', root).onclick = async () => {
      const msg = $('#gmsg', root); const fk = $('#fk', root).value.trim(); const gk = $('#gk', root).value.trim();
      try {
        if (fk) { msg.textContent = 'Checking the FLUX key with Black Forest Labs…'; S.gen = await api.postJSON('/api/gen/flux-key', { key: fk }); }
        if (gk) { msg.textContent = 'Checking the Gemini key with Google…'; S.gen = await api.postJSON('/api/gen/key', { key: gk }); }
        const gm = $('#gm', root).value;
        S.gen = await api.postJSON('/api/gen/settings', { provider: svc(), model: S.gen.models?.length && !S.gen.models.includes(gm) ? S.gen.model : gm, variations: +$('#gv', root).value });
        syncGenBox(); setHealTool(S.healTool, true); close();
        toast(S.gen.configured ? `${svcName()} ready` : `Saved — add a ${svcName()} key to generate`);
      } catch (e) { msg.textContent = '⚠ ' + e.message; }
    };
  });
}

function syncHealPanel() {
  const im = activeImg(); const list = $('#t-heal-list'); if (!list) return;
  $('#t-heal').classList.toggle('on', S.healMode); syncGenBox();
  const heal = (im && im.settings.heal) || [];
  list.innerHTML = heal.map((h, i) => `<div class="heal-item" data-i="${i}"><span>${h.type === 'gen' ? '✦ ' + (h.prompt ? h.prompt.replace(/</g, '&lt;').slice(0, 40) : 'Generative remove') : 'Removal ' + (i + 1)}</span><span class="x" title="Delete this removal">✕</span></div>`).join('')
    || '<div class="sub-note">No removals on this photo.</div>';
  $$('.heal-item', list).forEach((el) => {
    const i = +el.dataset.i;
    el.onmouseenter = () => { S.healHover = i; drawHealOverlay(true); };
    el.onmouseleave = () => { S.healHover = -1; drawHealOverlay(); };
    $('.x', el).onclick = () => { S.healHover = -1; clearGenResult(); setHeal(heal.filter((_, j) => j !== i)); };
  });
}
function setHeal(heal) {
  const im = activeImg(); if (!im) return;
  const ids = [im.id];                      // removals are per photo, never synced
  beginTxn(ids); im.settings.heal = deep(heal); markDirty(im.id); commitTxn();
  afterSettingsChange(ids); syncHealPanel(); drawHealOverlay();
}
function toggleHeal() { if (S.healMode) exitHeal(); else enterHeal(); }
function enterHeal() {
  const im = activeImg(); if (!im || im.status !== 'ready' || S.view !== 'develop') return;
  if (S.cropMode) exitCrop(true);
  S.healMode = true; $('#heal-ui').classList.remove('hidden');
  invalidateAccurate(); syncHealPanel(); drawHealOverlay();
  toast(S.healTool === 'gen' ? 'Generate: paint the area to fill' : 'Remove tool: paint over what you want gone');
}
function exitHeal() {
  if (!S.healMode) return;
  S.healMode = false; healStroke = null; S.genPending = null; $('#heal-ui').classList.add('hidden');
  syncHealPanel(); invalidateAccurate();
}
function drawHealOverlay(showAll) {
  const cv = $('#heal-ui'); if (!cv || cv.classList.contains('hidden')) return;
  const dpr = devicePixelRatio || 1; const rect = cv.getBoundingClientRect();
  if (cv.width !== Math.round(rect.width * dpr)) { cv.width = Math.round(rect.width * dpr); cv.height = Math.round(rect.height * dpr); }
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, rect.width, rect.height);
  const c = viewCtx(); if (!c) return;
  const path = (st) => {
    const rr = srcToBrush(st.r, c); ctx.lineWidth = 2 * rr; ctx.lineCap = 'round'; ctx.lineJoin = 'round';
    ctx.beginPath(); st.pts.forEach((p, i) => { const [x, y] = srcToScreen(p, c); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    if (st.pts.length === 1) { const [x, y] = srcToScreen(st.pts[0], c); ctx.lineTo(x + 0.01, y); }
    ctx.stroke();
  };
  const all = c.im.settings.heal || [];
  // strokes the displayed image doesn't include yet (the AI is still working on them) stay red
  const applied = Math.max(0, prefixLen(c.im.id, (shown.get(c.im.id) || {}).heal));
  all.forEach((st, i) => {
    if (i === S.healHover) { ctx.strokeStyle = 'rgba(255,70,60,0.55)'; path(st); }
    else if (i >= applied && st.type !== 'gen') { ctx.strokeStyle = 'rgba(255,70,60,0.45)'; path(st); }
    else if (showAll || S.healHover < 0) { ctx.strokeStyle = 'rgba(255,255,255,0.10)'; path(st); }
  });
  if (S.genPending) { ctx.strokeStyle = 'rgba(90,150,255,0.5)'; path(S.genPending); }
  if (healStroke) { ctx.strokeStyle = S.healTool === 'gen' ? 'rgba(90,150,255,0.5)' : 'rgba(255,70,60,0.5)'; path(healStroke); }
  if (healCursor) {
    ctx.lineWidth = 1.5; ctx.strokeStyle = 'rgba(255,255,255,0.9)'; ctx.beginPath(); ctx.arc(healCursor[0], healCursor[1], S.brush, 0, Math.PI * 2); ctx.stroke();
    ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(0,0,0,0.6)'; ctx.beginPath(); ctx.arc(healCursor[0], healCursor[1], S.brush + 1.5, 0, Math.PI * 2); ctx.stroke();
  }
}
function setupHealPaint() {
  const cv = $('#heal-ui');
  const pos = (e) => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  cv.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return; const c = viewCtx(); if (!c) return;
    e.preventDefault(); cv.setPointerCapture(e.pointerId);
    const [x, y] = pos(e);
    healStroke = { pts: [screenToSrc(x, y, c).map((v) => +v.toFixed(5))], r: +brushToSrc(c).toFixed(5), _last: [x, y] };
    drawHealOverlay();
  });
  cv.addEventListener('pointermove', (e) => {
    const [x, y] = pos(e); healCursor = [x, y];
    if (healStroke) {
      const c = viewCtx();
      if (c && Math.hypot(x - healStroke._last[0], y - healStroke._last[1]) > Math.max(2, S.brush * 0.25)) {
        healStroke.pts.push(screenToSrc(x, y, c).map((v) => +v.toFixed(5))); healStroke._last = [x, y];
      }
    }
    drawHealOverlay();
  });
  const finish = () => {
    if (!healStroke) return; const st = { pts: healStroke.pts, r: healStroke.r }; healStroke = null;
    const im = activeImg(); if (!im) return;
    if (S.healTool === 'gen') { S.genPending = st; clearGenResult(); drawHealOverlay(); syncGenBox(); setTimeout(() => $('#gen-prompt').focus(), 0); return; }
    setHeal([...(im.settings.heal || []), st]);
  };
  cv.addEventListener('pointerup', finish);
  cv.addEventListener('pointercancel', () => { healStroke = null; drawHealOverlay(); });
  cv.addEventListener('pointerleave', () => { healCursor = null; drawHealOverlay(); });
  cv.addEventListener('wheel', (e) => { // let ⌘/pinch zoom and trackpad pan work while painting
    $('#viewer').dispatchEvent(new WheelEvent('wheel', e)); e.preventDefault();
  }, { passive: false });
}

// ------------------------------------------------------------------ advanced options (from spektrafilm's manifest)
const FAMILY_NAMES = { glimmerglass: 'Glimmerglass', black_pro_mist: 'Black Pro-Mist', pro_mist: 'Pro-Mist', cinebloom: 'CineBloom' };
const FAMILY_APPROX = { glimmerglass: [0.68, 0.55], black_pro_mist: [1.0, 0.8], pro_mist: [1.7, 1.0], cinebloom: [2.6, 1.2] };
const advFields = new Map();
S.advDefaults = new Map();
function diffusionApprox(s, which) { // mirror of engine.diffusion_approx
  const a = s.adv || {}; const pre = `${which}.diffusion_filter.`;
  if (!a[pre + 'active']) return [0, 0];
  const [r, amt] = FAMILY_APPROX[a[pre + 'filter_family'] || 'black_pro_mist'] || [1, 0.8];
  const strength = a[pre + 'strength'] ?? 0.5, scale = a[pre + 'spatial_scale'] ?? 1;
  const mm = FORMAT_MM[s.format] || 36;
  return [Math.min(0.16 * amt * Math.max(strength, 0) ** 0.8, 0.6), 0.0106 * r * scale * (36 / mm)];
}
function diffusionUniforms(s, e) {
  const hl = Math.max(e.hw || 512, e.hh || 512); const out = {};
  for (const [w, kk, ll] of [['camera', 'camK', 'camLod'], ['enlarger', 'enlK', 'enlLod']]) {
    const [k, sig] = diffusionApprox(s, w); out[kk] = k; out[ll] = Math.max(0, Math.log2(Math.max(sig * hl, 0.5) * 1.6));
  }
  return out;
}
function advDefaultsFor(s) {
  const key = s.film + '|' + s.print;
  if (S.advDefaults.has(key)) return S.advDefaults.get(key);
  S.advDefaults.set(key, null);
  api.get(`/api/adv-defaults?film=${encodeURIComponent(s.film)}&print=${encodeURIComponent(s.print)}`)
    .then((d) => { S.advDefaults.set(key, d); syncControls(); }).catch(() => S.advDefaults.delete(key));
  return null;
}
function advValue(s, path) {
  const a = s.adv || {};
  if (path in a) return a[path];
  const d = advDefaultsFor(s); return d ? d[path] : undefined;
}
function setAdv(path, v, { commit = true } = {}) {
  const ids = targetIds(); if (!ids.length) return;
  beginTxn(ids);
  const m = /^(camera|enlarger)\.diffusion_filter\.(.+)$/.exec(path);
  const chem = path.startsWith('print_render.density_curves_morph.') && 'print_render.density_curves_morph.active';
  for (const id of ids) {
    const s = img(id).settings; s.adv = { ...(s.adv || {}) };
    if (v === undefined) delete s.adv[path]; else s.adv[path] = deep(v);
    // touching a filter's settings switches that filter on, and the same for print chemistry
    if (m && m[2] !== 'active' && v !== undefined) s.adv[`${m[1]}.diffusion_filter.active`] = true;
    if (chem && path !== chem && v !== undefined) s.adv[chem] = true;
    markDirty(id);
  }
  if (commit) commitTxn();
  afterSettingsChange(ids);
}
function fmtAdv(f, v) {
  if (v === undefined || v === null) return '';
  const dec = f.kind === 'int' ? 0 : Math.max(0, Math.min(4, Math.ceil(-Math.log10(f.step || 0.01))));
  return (+v).toFixed(dec);
}
function buildAdvanced(root) {
  const schema = S.init.adv_schema || [];
  const open = JSON.parse(localStorage.getItem('sg.advopen') || '["diff_cam"]');
  const expert = localStorage.getItem('sg.expert') === '1';
  root.classList.toggle('expert', expert);
  for (const sec of schema) {
    if (sec.id === 'halation') {
      const hdr = document.createElement('div'); hdr.className = 'adv-hdr';
      hdr.innerHTML = `<span>Advanced (spektrafilm)</span><label class="check" title="Show every developer parameter from the original spektrafilm GUI"><input type="checkbox" ${expert ? 'checked' : ''}> Expert</label>`;
      $('input', hdr).onchange = (ev) => { localStorage.setItem('sg.expert', ev.target.checked ? '1' : '0'); root.classList.toggle('expert', ev.target.checked); };
      root.appendChild(hdr);
    }
    const el = document.createElement('div');
    const devOnly = sec.fields.every((f) => f.tier !== 'basic');
    el.className = 'sec adv' + (open.includes(sec.id) ? '' : ' closed') + (devOnly ? ' dev-only' : '');
    el.dataset.sec = sec.id;
    el.innerHTML = `<div class="sh"><span>${sec.title}</span><span class="tw">▾</span></div><div class="sb"></div>`;
    $('.sh', el).onclick = () => {
      el.classList.toggle('closed');
      localStorage.setItem('sg.advopen', JSON.stringify($$('.sec.adv:not(.closed)').map((x) => x.dataset.sec)));
    };
    const body = $('.sb', el);
    if (sec.id.startsWith('diff_')) {
      const n = document.createElement('div'); n.className = 'sub-note';
      n.textContent = sec.id === 'diff_cam' ? 'In front of the camera lens: highlights bloom into the shadows.' : 'Under the enlarger lens: shadows glow into the highlights.';
      body.appendChild(n);
    }
    for (const f of sec.fields) {
      advFields.set(f.path, f);
      const row = document.createElement('div'); row.className = 'row arow'; row.dataset.adv = f.path; row.dataset.tier = f.tier;
      if (f.kind === 'bool') {
        row.classList.add('full');
        row.innerHTML = `<span></span><label class="check"><input type="checkbox"> <span>${f.label}</span></label>`;
        const cb = $('input', row); cb.onchange = () => setAdv(f.path, cb.checked);
        $('label', row).addEventListener('dblclick', (ev) => { ev.preventDefault(); setAdv(f.path, undefined); });
      } else if (f.kind === 'enum') {
        row.classList.add('full');
        row.innerHTML = `<label>${f.label}</label><select>${(f.choices || []).map((c) => `<option value="${c}">${FAMILY_NAMES[c] || c}</option>`).join('')}</select>`;
        const sel = $('select', row); sel.onchange = () => setAdv(f.path, sel.value);
        $('label', row).addEventListener('dblclick', () => setAdv(f.path, undefined));
      } else if (f.kind === 'vec') {
        row.classList.add('vec');
        const names = f.n === 3 ? ['R', 'G', 'B'] : f.n === 2 ? ['a', 'b'] : [];
        row.innerHTML = `<label>${f.label}</label><div class="vecin">${Array.from({ length: f.n }, (_, i) => `<input type="number" step="${f.step}" min="${f.min}" title="${names[i] || i}">`).join('')}</div>`;
        $$('input', row).forEach((inp) => (inp.onchange = () => {
          const cur = advValue(img(S.active).settings, f.path) || [];
          const v = $$('input', row).map((x, i) => (x.value === '' ? cur[i] : +x.value));
          setAdv(f.path, v);
        }));
        $('label', row).addEventListener('dblclick', () => setAdv(f.path, undefined));
      } else {
        row.innerHTML = `<label>${f.label}</label>
          <input type="range" min="${f.min}" max="${f.max}" step="${f.step}">
          <input type="number" min="${f.min}" step="${f.step}">`;
        const rng = $('input[type=range]', row), num = $('input[type=number]', row);
        rng.addEventListener('input', () => { num.value = fmtAdv(f, rng.value); setAdv(f.path, +rng.value, { commit: false }); });
        rng.addEventListener('change', () => commitTxn());
        num.addEventListener('change', () => setAdv(f.path, +num.value));
        $('label', row).addEventListener('dblclick', () => setAdv(f.path, undefined));
      }
      body.appendChild(row);
    }
    root.appendChild(el);
  }
}
function syncAdvanced(s) {
  const a = s.adv || {};
  for (const row of $$('#controls .row[data-adv]')) {
    const path = row.dataset.adv; const f = advFields.get(path); const v = advValue(s, path);
    row.classList.toggle('changed', path in a);
    if (f.kind === 'bool') $('input', row).checked = !!v;
    else if (f.kind === 'enum') { if (v !== undefined) $('select', row).value = v; }
    else if (f.kind === 'vec') $$('input', row).forEach((inp, i) => { if (document.activeElement !== inp) inp.value = v ? fmtAdv(f, v[i]) : ''; });
    else {
      const rng = $('input[type=range]', row), num = $('input[type=number]', row);
      if (v !== undefined && +v > +rng.max) rng.max = +v * 2;
      if (document.activeElement !== rng && v !== undefined) rng.value = v;
      if (document.activeElement !== num) num.value = fmtAdv(f, v);
    }
  }
  for (const w of ['camera', 'enlarger']) {
    const on = !!advValue(s, `${w}.diffusion_filter.active`);
    const sec = $(`.sec.adv[data-sec="${w === 'camera' ? 'diff_cam' : 'diff_enl'}"]`);
    if (sec) { sec.classList.toggle('inactive', !on); $('.sh span', sec).textContent = (w === 'camera' ? 'Lens diffusion filter' : 'Enlarger diffusion filter') + (on ? ` · ${FAMILY_NAMES[advValue(s, `${w}.diffusion_filter.filter_family`)] || ''}` : ''); }
  }
}

// ------------------------------------------------------------------ library grid & filmstrip
const cellEls = new Map(), stripEls = new Map();
function starsHtml(n) { return '<span class="stars">' + '★'.repeat(n) + `<span class="off">${'★'.repeat(5 - n)}</span></span>`; }
function thumbUrl(im) { return `/api/thumb/${im.id}?v=${im.thumb_v || 0}`; }
function applyFilter() {
  const minR = +$('#f-rating').value, fl = $('#f-flag').value, q = $('#f-text').value.trim().toLowerCase();
  S.filtered = S.images.filter((id) => {
    const im = img(id);
    if (im.rating < minR) return false;
    if (fl === 'picked' && im.flag !== 1) return false;
    if (fl === 'rejected' && im.flag !== -1) return false;
    if (fl === 'norejects' && im.flag === -1) return false;
    if (q && !im.name.toLowerCase().includes(q)) return false;
    return true;
  });
  buildGrid(); buildStrip(); updateSelInfo();
}
function buildGrid() {
  const g = $('#grid'); g.innerHTML = ''; cellEls.clear();
  const frag = document.createDocumentFragment();
  for (const id of S.filtered) {
    const c = document.createElement('div'); c.className = 'cell'; c.dataset.id = id;
    c.innerHTML = `<div class="frame"></div><div class="info"><span class="name"></span><span class="st"></span></div>`;
    c.addEventListener('mousedown', (e) => onItemClick(e, id));
    c.addEventListener('dblclick', () => { setActive(id); setView('develop'); });
    cellEls.set(id, c); frag.appendChild(c); updateCell(id, c);
  }
  g.appendChild(frag);
  $('#empty').classList.toggle('hidden', S.images.length > 0);
  const nReady = S.images.filter((id) => img(id).status === 'ready').length;
  const importing = S.images.length - nReady;
  $('#count').textContent = S.folder ? `${S.filtered.length} of ${S.images.length} photos${importing ? ` · importing ${importing}…` : ''}` : '';
}
function updateCell(id, c = cellEls.get(id)) {
  const im = img(id); if (!im) return;
  if (c) {
    const frame = $('.frame', c);
    if (im.status === 'ready' && im.thumb_v) {
      let t = $('img', frame);
      if (!t) { frame.innerHTML = ''; t = document.createElement('img'); t.loading = 'lazy'; t.draggable = false; frame.appendChild(t); }
      const u = thumbUrl(im); if (t.getAttribute('src') !== u) t.src = u;
    } else if (im.status === 'error') frame.innerHTML = `<div class="status err">⚠ ${im.error || 'Import failed'}</div>`;
    else frame.innerHTML = `<div class="status">${im.status === 'ready' ? 'Rendering…' : 'Importing…'}</div>`;
    $('.name', c).textContent = im.name;
    $('.st', c).innerHTML = starsHtml(im.rating);
    c.classList.toggle('sel', S.sel.has(id)); c.classList.toggle('active', S.active === id);
    c.classList.toggle('rejected', im.flag === -1);
    let f = $('.flag', c); if (f) f.remove();
    if (im.flag) { f = document.createElement('span'); f.className = 'flag ' + (im.flag > 0 ? 'p' : 'x'); f.textContent = im.flag > 0 ? 'Pick' : 'Reject'; c.appendChild(f); }
    let b = $('.badge-edit', c); const ed = isEdited(im.settings);
    if (ed && !b) { b = document.createElement('span'); b.className = 'badge-edit'; b.title = 'Edited'; c.appendChild(b); } else if (!ed && b) b.remove();
  }
  const s = stripEls.get(id);
  if (s) {
    if (im.status === 'ready' && im.thumb_v) { let t = $('img', s); if (!t) { t = document.createElement('img'); t.draggable = false; s.prepend(t); } const u = thumbUrl(im); if (t.getAttribute('src') !== u) t.src = u; }
    s.classList.toggle('sel', S.sel.has(id)); s.classList.toggle('active', S.active === id); s.classList.toggle('rejected', im.flag === -1);
    s.classList.toggle('picked', im.flag === 1);
    const pk = $('.pk', s); pk.textContent = im.flag > 0 ? '✓' : im.flag < 0 ? '✕' : '';
    pk.title = im.flag > 0 ? 'Pick' : im.flag < 0 ? 'Reject' : '';
    $('.stars', s).innerHTML = im.rating ? '★'.repeat(im.rating) : '';
  }
}
// a regular mouse wheel (vertical) scrolls the filmstrip sideways; trackpad side-swipes stay native
function setupStripWheel() {
  const f = $('#filmstrip'); if (!f || f._wheel) return; f._wheel = true;
  f.addEventListener('wheel', (e) => {
    if (e.ctrlKey || Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
    e.preventDefault();
    const unit = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? f.clientWidth : 1;
    f.scrollLeft += e.deltaY * unit;
  }, { passive: false });
}
function buildStrip() {
  const f = $('#filmstrip'); f.innerHTML = ''; stripEls.clear(); setupStripWheel();
  for (const id of S.filtered) {
    const s = document.createElement('div'); s.className = 'strip'; s.dataset.id = id;
    s.innerHTML = '<span class="stars"></span><span class="pk"></span>';
    s.addEventListener('mousedown', (e) => onItemClick(e, id));
    stripEls.set(id, s); f.appendChild(s); updateCell(id, null);
  }
}
function refreshSelection() { for (const id of S.filtered) updateCell(id); updateSelInfo(); syncControls(); }
function updateSelInfo() {
  const n = selectedIds().length;
  $('#sel-info').textContent = n ? `${n} selected${S.active ? ' · active: ' + img(S.active).name : ''}` : 'No selection';
}
function onItemClick(e, id) {
  if (e.button !== 0) return;
  if (id !== S.active) exitCrop(true);      // before the selection changes
  const meta = e.metaKey || e.ctrlKey;
  if (e.shiftKey && S.anchor && S.filtered.includes(S.anchor)) {
    const a = S.filtered.indexOf(S.anchor), b = S.filtered.indexOf(id);
    if (!meta) S.sel.clear();
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) S.sel.add(S.filtered[i]);
    setActive(id, { keepSel: true });
  } else if (meta) {
    if (S.sel.has(id) && S.sel.size > 1) { S.sel.delete(id); if (S.active === id) setActive([...S.sel][0], { keepSel: true }); }
    else { S.sel.add(id); setActive(id, { keepSel: true }); }
    S.anchor = id;
  } else {
    if (!(S.sel.has(id) && S.sel.size > 1 && S.view === 'develop')) { S.sel.clear(); S.sel.add(id); }
    S.anchor = id; setActive(id, { keepSel: true });
  }
  refreshSelection();
}
function setActive(id, { keepSel = false } = {}) {
  if (!id) return;
  if (S.cropMode && S.active !== id) exitCrop(true);      // keep the crop, on the photo it was made for
  if (S.active && S.active !== id) S.prevActive = S.active;
  S.active = id;
  if (!keepSel) { S.sel.clear(); S.sel.add(id); S.anchor = id; }
  S.hoverPreset = null;
  if (S.cropMode) exitCrop(false);
  S.zoom.fit = true;
  S.genPending = null; if (S.genResult && S.genResult.id !== id) S.genResult = null;
  if (S.healMode) setTimeout(() => { drawHealOverlay(); syncHealPanel(); }, 0);
  refreshSelection();
  const c = cellEls.get(id); if (c && S.view === 'library') c.scrollIntoView({ block: 'nearest' });
  const st = stripEls.get(id); if (st) st.scrollIntoView({ inline: 'nearest', block: 'nearest' });
  if (S.view === 'develop') showActive();
}
async function showActive() {
  const im = activeImg(); if (!im) return;
  $('#accurate').classList.add('hidden');
  const ph = $('#placeholder');
  ensureLut(im.settings);
  if (im.status !== 'ready') { ph.classList.add('hidden'); R.image = null; requestRender(); setBadge('', im.status === 'error' ? 'Import failed' : 'Importing…'); return; }
  if (!shown.has(im.id)) {
    ph.src = thumbUrl(im); ph.classList.remove('hidden');
    // size placeholder to the thumb aspect while the preview downloads
    const r = $('#viewer').getBoundingClientRect(); const ar = (im.w && im.h) ? (frameAspect(im)) : 1.5;
    const w = Math.min(r.width - 36, (r.height - 36) * ar), h = w / ar;
    Object.assign(ph.style, { left: (r.width - w) / 2 + 'px', top: (r.height - h) / 2 + 'px', width: w + 'px', height: h + 'px' });
    setBadge('busy', 'Loading preview…', true);
    R.image = null; requestRender();
    try {
      const full = loadPreview(im.id); full.catch(() => {});
      // noise reduction can take a few seconds: show the photo without it meanwhile
      if (!nrSig(im.id) || await Promise.race([full.then(() => true), new Promise((ok) => setTimeout(ok, 400))])) await full;
      else await loadPreview(im.id, { plain: true });
    } catch (e) { setBadge('', 'Preview failed: ' + e.message); return; }
    if (S.active !== im.id) return;
  }
  ph.classList.add('hidden');
  S.nrBusy = nrRunning.has(im.id);
  const done = upToDate(im.id) ? null : refreshHeal(im.id);
  requestRender(); invalidateAccurate();
  await done;
  if (S.active === im.id) prefetchNeighbors();
}
function frameAspect(im) {
  const s = im.settings; const rot = s.rotate % 2; const w = rot ? im.h : im.w, h = rot ? im.w : im.h;
  return (s.crop[2] * w) / (s.crop[3] * h);
}
async function prefetchNeighbors() {
  const i = S.filtered.indexOf(S.active);
  for (const j of [i + 1, i - 1, i + 2]) {
    const id = S.filtered[j]; if (!id || img(id).status !== 'ready' || upToDate(id)) continue;
    try { await loadPreview(id); } catch { /* ignore */ }
    if (S.active !== S.filtered[i]) return;
  }
  for (const j of [i + 1, i - 1]) { const id = S.filtered[j]; if (id && img(id).status === 'ready') ensureLutCached(img(id).settings); }
}
async function ensureLutCached(s) {
  const key = lookKey(s); if (lutCache.has(key) || lutInflight) return;
  try { const r = await api.post('/api/lut', { settings: s }); lutCache.set(key, R.makeLut(new Uint16Array(await r.arrayBuffer()), +r.headers.get('X-N'))); } catch { /* ignore */ }
}
function move(delta, extend) {
  if (!S.filtered.length) return;
  let i = S.filtered.indexOf(S.active); i = clamp(i < 0 ? 0 : i + delta, 0, S.filtered.length - 1);
  const id = S.filtered[i];
  if (id !== S.active) exitCrop(true);
  if (extend) { S.sel.add(id); setActive(id, { keepSel: true }); }
  else if (S.view === 'develop' && S.autoSync && S.sel.size > 1 && S.sel.has(id)) setActive(id, { keepSel: true });
  else setActive(id);
}
function gridColumns() {
  const cells = [...cellEls.values()]; if (cells.length < 2) return 1;
  const top = cells[0].offsetTop; let n = 0; for (const c of cells) { if (c.offsetTop !== top) break; n++; } return n;
}
function setView(v) {
  if (v !== 'develop') exitCrop(true);      // first: in the Library an edit goes to every selected photo
  const from = S.view; S.view = v;
  document.body.classList.toggle('culling', v === 'cull');
  if (v === 'cull') enterCull(); else if (from === 'cull') leaveCull();
  $$('#view-seg button').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  $('#library').classList.toggle('hidden', v !== 'library');
  $('#develop').classList.toggle('hidden', v !== 'develop');
  if (v === 'develop') {
    if (!S.active && S.filtered.length) setActive(S.filtered[0]);
    showActive(); requestRender();
  } else {
    if (S.healMode) exitHeal();
    if (accAbort) accAbort.abort();
    const c = cellEls.get(S.active); if (c) c.scrollIntoView({ block: 'nearest' });
  }
  syncControls();
}

// ------------------------------------------------------------------ ratings & flags
async function setMeta(field, value) {
  const ids = batchIds();
  if (!ids.length) return;
  for (const id of ids) img(id)[field] = value;
  ids.forEach((id) => updateCell(id));
  try { await api.postJSON('/api/meta', { folder: S.folder, ids, [field]: value }); } catch (e) { toast(e.message); }
  if (field === 'rating') toast(value ? `${'★'.repeat(value)} · ${ids.length} photo${ids.length > 1 ? 's' : ''}` : 'Rating cleared');
  else toast(value > 0 ? 'Picked' : value < 0 ? 'Rejected' : 'Unflagged');
}

// ------------------------------------------------------------------ copy / paste / sync / presets
function groupKeys(groups) { return groups.flatMap((g) => S.init.groups[g]); }
const DEFAULT_COPY_GROUPS = ['stock', 'exposure', 'wb', 'enlarger', 'tone', 'wheels', 'effects', 'denoise', 'advanced'];
function copySettings(groups = DEFAULT_COPY_GROUPS) {
  const im = activeImg(); if (!im) return;
  const keys = groupKeys(groups);
  S.clipboard = Object.fromEntries(keys.map((k) => [k, deep(im.settings[k])]));
  toast(`Copied ${groups.map((g) => LABEL_GROUPS[g]).join(', ')}`);
}
function pasteSettings() {
  if (!S.clipboard) return toast('Nothing copied yet (⌘C)');
  const ids = batchIds();
  patchIds(ids, S.clipboard, 'Pasted settings');
}
function pastePrevious() {
  const p = S.prevActive && img(S.prevActive); if (!p) return toast('No previous photo');
  const patch = Object.fromEntries(groupKeys(DEFAULT_COPY_GROUPS).map((k) => [k, p.settings[k]]));
  patchIds(batchIds(), patch, `Settings from ${p.name}`);
}
function groupChooser(title, okLabel, defaults, onOk) {
  const groups = Object.keys(S.init.groups);
  modal(`<h2>${title}</h2><div class="checks">${groups.map((g) => `<label class="check"><input type="checkbox" value="${g}" ${defaults.includes(g) ? 'checked' : ''}> ${LABEL_GROUPS[g]}</label>`).join('')}</div>
    <div class="note">Auto exposure stays per-photo: each image keeps its own measured value even when the setting is synced.</div>
    <div class="actions"><button data-a="all">Check all</button><div class="spacer"></div><button data-a="cancel">Cancel</button><button class="primary" data-a="ok">${okLabel}</button></div>`,
  (root, close) => {
    $('[data-a=all]', root).onclick = () => $$('input', root).forEach((i) => (i.checked = true));
    $('[data-a=cancel]', root).onclick = close;
    $('[data-a=ok]', root).onclick = () => { const sel = $$('input:checked', root).map((i) => i.value); close(); if (sel.length) onOk(sel); };
  });
}
function syncDialog() {
  const im = activeImg(); const ids = selectedIds().filter((id) => id !== S.active);
  if (!im || !ids.length) return toast('Select the photos to sync to (⌘/⇧-click), with the source photo active');
  groupChooser(`Sync settings from “${im.name}” to ${ids.length} photo${ids.length > 1 ? 's' : ''}`, 'Synchronize', DEFAULT_COPY_GROUPS, (groups) => {
    const patch = Object.fromEntries(groupKeys(groups).map((k) => [k, deep(im.settings[k])]));
    patchIds(ids, patch, 'Synced');
  });
}
function resetSelection() {
  const ids = batchIds();
  const map = {}; for (const id of readyIds(ids)) map[id] = deep(S.init.defaults);
  applySettingsMap(map, `Reset ${Object.keys(map).length} photo(s)`);
}
function builtinPresets() {
  const st = S.init.stocks; const out = [];
  for (const f of st.films) {
    const s = { film: f.id, scan_film: f.type === 'positive' };
    if (f.type === 'positive') s.neg_exposure = 0;
    if (f.mono) s.print = f.target_print || 'bw_print_2302_normal';
    else if (f.use === 'cine' && f.target_print && st.prints.some((p) => p.id === f.target_print)) s.print = f.target_print;
    else if (f.type !== 'positive') s.print = 'kodak_portra_endura';
    const group = f.mono ? 'Black & white' : f.type === 'positive' ? 'Slide film' : f.use === 'cine' ? 'Cinema' : 'Color negative';
    out.push({ group, name: f.name, settings: s });
  }
  out.push({ group: 'Looks', name: 'Soft & airy (overexposed neg)', settings: { neg_exposure: 1.3, print_exposure: 0.15, contrast: 0.9, couplers: 0.8 } });
  out.push({ group: 'Looks', name: 'Punchy (underexposed neg)', settings: { neg_exposure: -0.7, contrast: 1.12, couplers: 1.3 } });
  out.push({ group: 'Looks', name: 'Matte (pre-flash)', settings: { preflash: 0.03, contrast: 0.92 } });
  out.push({ group: 'Looks', name: 'Strong halation', settings: { halation: 3.0, scatter: 1.6 } });
  out.push({ group: 'Looks', name: 'Medium format 6x7', settings: { format: '67' } });
  out.push({ group: 'Looks', name: 'Clean (no grain)', settings: { grain: false } });
  const mist = (fam, strength) => ({ adv: { 'camera.diffusion_filter.active': true, 'camera.diffusion_filter.filter_family': fam, 'camera.diffusion_filter.strength': strength } });
  out.push({ group: 'Diffusion filters', name: 'Glimmerglass 1/2', settings: mist('glimmerglass', 0.5) });
  out.push({ group: 'Diffusion filters', name: 'Black Pro-Mist 1/8', settings: mist('black_pro_mist', 0.125) });
  out.push({ group: 'Diffusion filters', name: 'Black Pro-Mist 1/4', settings: mist('black_pro_mist', 0.25) });
  out.push({ group: 'Diffusion filters', name: 'Black Pro-Mist 1/2', settings: mist('black_pro_mist', 0.5) });
  out.push({ group: 'Diffusion filters', name: 'Black Pro-Mist 1', settings: mist('black_pro_mist', 1) });
  out.push({ group: 'Diffusion filters', name: 'Pro-Mist 1/2', settings: mist('pro_mist', 0.5) });
  out.push({ group: 'Diffusion filters', name: 'Pro-Mist 1', settings: mist('pro_mist', 1) });
  out.push({ group: 'Diffusion filters', name: 'CineBloom 1/4', settings: mist('cinebloom', 0.25) });
  out.push({ group: 'Diffusion filters', name: 'CineBloom 1/2', settings: mist('cinebloom', 0.5) });
  out.push({ group: 'Diffusion filters', name: 'No diffusion filter', settings: { adv: { 'camera.diffusion_filter.active': false, 'enlarger.diffusion_filter.active': false } } });
  const order = ['Color negative', 'Cinema', 'Slide film', 'Black & white', 'Diffusion filters', 'Looks'];
  return out.sort((a, b) => order.indexOf(a.group) - order.indexOf(b.group));
}
function buildPresets() {
  const root = $('#presets'); root.innerHTML = '';
  const user = S.init.presets || [];
  const all = [...user.map((p, i) => ({ ...p, group: 'My presets', userIndex: i })), ...builtinPresets()];
  let g = null;
  for (const p of all) {
    if (p.group !== g) { g = p.group; const h = document.createElement('div'); h.className = 'pgroup'; h.textContent = g; root.appendChild(h); }
    const el = document.createElement('div'); el.className = 'preset';
    el.innerHTML = `<span></span>${p.userIndex !== undefined ? '<span class="x" title="Delete preset">✕</span>' : ''}`;
    el.firstChild.textContent = p.name;
    el.onmouseenter = () => { if (S.view !== 'develop' || !activeImg()) return; S.hoverPreset = p.settings; ensureLut(displaySettings()); invalidateAccurate(); requestRender(); };
    el.onmouseleave = () => { if (!S.hoverPreset) return; S.hoverPreset = null; ensureLut(displaySettings()); invalidateAccurate(); requestRender(); };
    el.onclick = (e) => {
      if (e.target.classList.contains('x')) {
        S.hoverPreset = null; if (activeImg()) { ensureLut(displaySettings()); invalidateAccurate(); requestRender(); }
        S.init.presets.splice(p.userIndex, 1); api.postJSON('/api/presets', { presets: S.init.presets }); buildPresets(); return;
      }
      S.hoverPreset = null;
      const ids = batchIds();
      patchIds(ids, p.settings, p.name, { mergeAdv: true });
    };
    root.appendChild(el);
  }
}
function savePresetDialog() {
  const im = activeImg(); if (!im) return toast('Select a photo first');
  modal(`<h2>New preset from “${im.name}”</h2><div class="mrow"><span>Name</span><input type="text" id="pn" value="${stockName(im.settings.film)} look"></div>
    <div class="checks">${Object.keys(S.init.groups).map((g) => `<label class="check"><input type="checkbox" value="${g}" ${['stock', 'enlarger', 'tone', 'wheels', 'effects'].includes(g) ? 'checked' : ''}> ${LABEL_GROUPS[g]}</label>`).join('')}</div>
    <div class="actions"><button data-a="cancel">Cancel</button><button class="primary" data-a="ok">Save preset</button></div>`, (root, close) => {
    const n = $('#pn', root); n.focus(); n.select();
    $('[data-a=cancel]', root).onclick = close;
    const ok = () => {
      const groups = $$('.checks input:checked', root).map((i) => i.value);
      const settings = Object.fromEntries(groupKeys(groups).map((k) => [k, deep(im.settings[k])]));
      S.init.presets = [...(S.init.presets || []), { name: n.value.trim() || 'Preset', settings }];
      api.postJSON('/api/presets', { presets: S.init.presets }); buildPresets(); close(); toast('Preset saved');
    };
    $('[data-a=ok]', root).onclick = ok; n.onkeydown = (e) => { if (e.key === 'Enter') ok(); };
  });
}

// ------------------------------------------------------------------ crop & rotate
function rotate(dir) {
  const ids = targetIds(); if (!ids.length) return;
  beginTxn(ids);
  for (const id of ids) {
    const s = img(id).settings; const [x, y, w, h] = s.crop;
    s.crop = dir > 0 ? [1 - y - h, x, h, w] : [y, 1 - x - w, h, w];
    s.rotate = (s.rotate + (dir > 0 ? 1 : 3)) % 4; markDirty(id);
  }
  commitTxn();
  if (S.cropMode) S.cropDraft = deep(activeImg().settings.crop);
  afterSettingsChange(ids);
}
function toggleCrop() { if (S.cropMode) exitCrop(true); else enterCrop(); }
function enterCrop() {
  const im = activeImg(); if (!im || im.status !== 'ready' || S.view !== 'develop') return;
  S.cropMode = true; S.cropDraft = deep(im.settings.crop); S.zoom.fit = true;
  $('#crop-ui').classList.remove('hidden'); invalidateAccurate(); requestRender(); syncControls();
}
function exitCrop(commit) {
  if (!S.cropMode) return;
  S.cropMode = false; $('#crop-ui').classList.add('hidden');
  if (commit && S.cropDraft) {
    const im = activeImg(); const d = S.cropDraft.map((v) => +v.toFixed(5));
    if (im && JSON.stringify(d) !== JSON.stringify(im.settings.crop)) setParam('crop', d);
  }
  S.cropDraft = null; requestRender(); invalidateAccurate(); syncControls();
}
function rotatedSize() { const im = activeImg(); const e = shown.get(im.id); return im.settings.rotate % 2 ? [e.h, e.w] : [e.w, e.h]; }
function aspectValue() {
  if (S.cropAspect === 'free') return null;
  const [W, H] = rotatedSize();
  return S.cropAspect === 'orig' ? W / H : +S.cropAspect;
}
function applyAspectToDraft() {
  const a = aspectValue(); if (!a || !S.cropDraft) return;
  const [W, H] = rotatedSize(); let [x, y, w, h] = S.cropDraft;
  const cx = x + w / 2, cy = y + h / 2;
  let nh = (w * W) / a / H; let nw = w;
  if (nh > 1) { nh = 1; nw = (a * H) / W; }
  if (nw > 1) { nw = 1; nh = W / a / H; }
  S.cropDraft = [clamp(cx - nw / 2, 0, 1 - nw), clamp(cy - nh / 2, 0, 1 - nh), nw, nh];
}
let cropGV = null;
function positionCropBox(g, v) {
  cropGV = { g, v };
  const r = fitRectCss(g, v); const [x, y, w, h] = S.cropDraft;
  Object.assign($('#crop-box').style, { left: r.left + x * r.width + 'px', top: r.top + y * r.height + 'px', width: w * r.width + 'px', height: h * r.height + 'px' });
}
function setupCropDrag() {
  const box = $('#crop-box');
  box.addEventListener('pointerdown', (e) => {
    if (!cropGV) return; e.preventDefault(); e.stopPropagation();
    const handle = e.target.dataset.h || 'move';
    const r = fitRectCss(cropGV.g, cropGV.v); const start = [...S.cropDraft]; const sx = e.clientX, sy = e.clientY;
    const [W, H] = rotatedSize();
    box.setPointerCapture(e.pointerId);
    const onMove = (ev) => {
      const dx = (ev.clientX - sx) / r.width, dy = (ev.clientY - sy) / r.height;
      let [x, y, w, h] = start; const a = aspectValue(); const MIN = 0.03;
      if (handle === 'move') { x = clamp(x + dx, 0, 1 - w); y = clamp(y + dy, 0, 1 - h); }
      else {
        let x0 = x, y0 = y, x1 = x + w, y1 = y + h;
        if (handle.includes('w')) x0 = clamp(x0 + dx, 0, x1 - MIN);
        if (handle.includes('e')) x1 = clamp(x1 + dx, x0 + MIN, 1);
        if (handle.includes('n')) y0 = clamp(y0 + dy, 0, y1 - MIN);
        if (handle.includes('s')) y1 = clamp(y1 + dy, y0 + MIN, 1);
        if (a) {
          const horizontal = handle === 'e' || handle === 'w';
          const vertical = handle === 'n' || handle === 's';
          let nw = x1 - x0, nh = y1 - y0;
          if (vertical) nw = (nh * H * a) / W; else nh = (nw * W) / a / H;
          if (!horizontal && !vertical) { // corner: keep opposite corner fixed
            if (handle.includes('n')) y0 = y1 - nh; else y1 = y0 + nh;
          } else if (horizontal) { const cy = (y0 + y1) / 2; y0 = cy - nh / 2; y1 = cy + nh / 2; }
          else { const cx = (x0 + x1) / 2; x0 = cx - nw / 2; x1 = cx + nw / 2; }
          if (x0 < 0 || x1 > 1 || y0 < 0 || y1 > 1) return; // reject moves that would break the aspect
        }
        x = x0; y = y0; w = x1 - x0; h = y1 - y0;
      }
      S.cropDraft = [x, y, w, h]; positionCropBox(cropGV.g, cropGV.v);
    };
    const onUp = () => { box.removeEventListener('pointermove', onMove); box.removeEventListener('pointerup', onUp); };
    box.addEventListener('pointermove', onMove); box.addEventListener('pointerup', onUp);
  });
}

// ------------------------------------------------------------------ viewer interaction (zoom/pan)
function setupViewer() {
  const vw = $('#viewer');
  let drag = null;
  vw.addEventListener('pointerdown', (e) => {
    if (S.cropMode || S.healMode || e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, cx: S.zoom.cx, cy: S.zoom.cy, moved: false };
    vw.setPointerCapture(e.pointerId);
  });
  vw.addEventListener('pointermove', (e) => {
    if (!drag || S.zoom.fit) { if (drag && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) > 4) drag.moved = true; return; }
    const dpr = devicePixelRatio || 1;
    const dx = (e.clientX - drag.x) * dpr / S.zoom.scale, dy = (e.clientY - drag.y) * dpr / S.zoom.scale;
    if (Math.abs(dx) + Math.abs(dy) > 0.5) drag.moved = true;
    S.zoom.cx = drag.cx - dx; S.zoom.cy = drag.cy - dy; requestRender();
  });
  vw.addEventListener('pointerup', (e) => {
    if (drag && !drag.moved) toggleZoom(e);
    drag = null;
  });
  vw.addEventListener('wheel', (e) => {
    if (S.cropMode) return;
    e.preventDefault();
    const im = activeImg(); const tex = im && shown.get(im.id); if (!tex) return;
    const g = frameGeom(im.settings, tex); const v = viewTransform(g);
    if (!(e.ctrlKey || e.metaKey) && S.zoom.fit) return;
    if (!(e.ctrlKey || e.metaKey)) { // pan with trackpad
      S.zoom.cx += e.deltaX * v.dpr / v.scale; S.zoom.cy += e.deltaY * v.dpr / v.scale; requestRender(); return;
    }
    const rect = vw.getBoundingClientRect();
    const px = (e.clientX - rect.left) * v.dpr, py = (e.clientY - rect.top) * v.dpr;
    const fx = (px - v.offset[0]) / v.scale, fy = (py - v.offset[1]) / v.scale;
    const ns = clamp(v.scale * Math.exp(-e.deltaY * 0.01), v.fitScale, 8);
    if (ns <= v.fitScale * 1.001) { S.zoom.fit = true; requestRender(); invalidateAccurate(); return; }
    const wasFit = S.zoom.fit;
    S.zoom.fit = false; S.zoom.scale = ns;
    S.zoom.cx = fx - (px - v.w / 2) / ns; S.zoom.cy = fy - (py - v.h / 2) / ns;
    if (wasFit) invalidateAccurate();
    requestRender();
  }, { passive: false });
  window.addEventListener('resize', () => { requestRender(); if (S.view === 'develop') invalidateAccurate(); });
}
function toggleZoom(e) {
  const im = activeImg(); const tex = im && shown.get(im.id); if (!tex || S.cropMode) return;
  const g = frameGeom(im.settings, tex); const v = viewTransform(g);
  if (S.zoom.fit) {
    const rect = $('#viewer').getBoundingClientRect();
    let fx = g.frame[0] / 2, fy = g.frame[1] / 2;
    if (e && e.clientX !== undefined) { fx = ((e.clientX - rect.left) * v.dpr - v.offset[0]) / v.scale; fy = ((e.clientY - rect.top) * v.dpr - v.offset[1]) / v.scale; }
    S.zoom = { fit: false, scale: Math.max(1, v.fitScale * 1.5), cx: fx, cy: fy };
  } else S.zoom.fit = true;
  requestRender(); invalidateAccurate();
}

// ------------------------------------------------------------------ modals
function modal(html, setup, onClose) {
  const bg = document.createElement('div'); bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal">${html}</div>`;
  const close = () => { bg.remove(); document.removeEventListener('keydown', esc, true); onClose && onClose(); };
  const esc = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
  document.addEventListener('keydown', esc, true);
  bg.addEventListener('mousedown', (e) => { if (e.target === bg) close(); });
  $('#modal-root').appendChild(bg); setup && setup($('.modal', bg), close);
  return close;
}
function exportDialog() {
  if (!S.folder) return toast('Open a folder first');
  exitCrop(true);
  const sel = readyIds(selectedIds()); const all = readyIds(S.filtered);
  const le = S.init.last_export || {};
  modal(`<h2>Export</h2>
    <div class="mrow"><span>Photos</span><select id="x-scope"><option value="sel" ${sel.length ? '' : 'disabled'}>Selected (${sel.length})</option><option value="all" ${sel.length ? '' : 'selected'}>All shown (${all.length})</option></select></div>
    <div class="mrow"><span>Render</span><div class="radio">
      <label><input type="radio" name="x-mode" value="full" ${le.mode !== 'fast' ? 'checked' : ''}><span>Full spektrafilm simulation<small>Physical grain, halation, coupler diffusion, glare and scanner sharpening. Slowest; uses every performance core.</small></span></label>
      <label><input type="radio" name="x-mode" value="fast" ${le.mode === 'fast' ? 'checked' : ''}><span>Fast (LUT)<small>Exact spektrafilm color via the 3D LUT, approximate grain/halation. Seconds per photo.</small></span></label></div></div>
    <div class="mrow"><span>Format</span><select id="x-fmt"><option value="jpg">JPEG</option><option value="tif16">TIFF 16-bit</option><option value="tif8">TIFF 8-bit</option><option value="png">PNG</option></select></div>
    <div class="mrow" id="x-qrow"><span>JPEG quality</span><input type="number" id="x-q" min="50" max="100" value="${le.quality || 92}"></div>
    <div class="mrow"><span>Size</span><select id="x-size"><option value="">Full resolution</option><option value="6000">Long edge 6000 px</option><option value="4000">Long edge 4000 px</option><option value="3000">Long edge 3000 px</option><option value="2048">Long edge 2048 px</option><option value="1600">Long edge 1600 px</option></select></div>
    <div class="mrow"><span>Folder</span><div style="display:flex;gap:6px"><input type="text" id="x-dir" placeholder="${S.exports}" value="${le.out_dir || ''}"><button id="x-pick">Choose…</button></div></div>
    <div class="mrow"><span>File suffix</span><input type="text" id="x-suf" value="${le.suffix ?? ''}" placeholder="e.g. _portra"></div>
    <div class="mrow"><span>Processor cores</span><select id="x-w"><option value="">All available (${S.init.max_export_workers || 1})</option>${Array.from({ length: Math.max(0, (S.init.max_export_workers || 1) - 1) }, (_, i) => i + 1).map((n) => `<option value="${n}" ${n === S.init.export_cores ? 'selected' : ''}>${n}</option>`).join('')}</select></div>
    <div class="note">Exports use your Mac's performance cores, as many as its memory allows. Each photo is split into tiles that are rendered at the same time, so even a single photo exports quickly. Choose fewer cores to keep the Mac more responsive while exporting.</div>
    <div class="actions"><button data-a="cancel">Cancel</button><button class="primary" data-a="ok">Export</button></div>`, (root, close) => {
    $('#x-fmt', root).value = le.format || 'jpg'; $('#x-size', root).value = le.long_edge ? String(le.long_edge) : '';
    const fq = () => $('#x-qrow', root).classList.toggle('hidden', $('#x-fmt', root).value !== 'jpg'); fq(); $('#x-fmt', root).onchange = fq;
    $('#x-pick', root).onclick = async () => { const r = await api.postJSON('/api/pick-folder'); if (r.path) $('#x-dir', root).value = r.path; };
    $('[data-a=cancel]', root).onclick = close;
    $('[data-a=ok]', root).onclick = async () => {
      const ids = $('#x-scope', root).value === 'sel' ? sel : all;
      const w = +$('#x-w', root).value || null;
      if (w !== (S.init.export_cores || null)) { await api.postJSON('/api/export/workers', { n: w }); S.init.export_cores = w; }
      const body = { ids, mode: $('input[name=x-mode]:checked', root).value, format: $('#x-fmt', root).value, quality: +$('#x-q', root).value,
        long_edge: $('#x-size', root).value ? +$('#x-size', root).value : null, out_dir: $('#x-dir', root).value.trim() || null, suffix: $('#x-suf', root).value };
      try { await flushSaves(); await api.postJSON('/api/export', body); S.init.last_export = body; close(); toast(`Exporting ${ids.length} photo${ids.length > 1 ? 's' : ''}…`); showJobs(true); }
      catch (e) { toast(e.message); }
    };
  });
}
function helpDialog() {
  const k = (a, b) => `<span><kbd>${a}</kbd></span><span>${b}</span>`;
  const m = isMac ? '⌘' : 'Ctrl+';
  modal(`<div class="about"><img src="/static/AppIcon.png" alt=""><div><b>Foxden</b><span>A photo editor by Fox Grove Films</span></div></div>
    <label class="check" style="margin-bottom:14px"><input type="checkbox" id="tips-on" ${Tips.on ? 'checked' : ''}> Describe settings when I rest the mouse on them</label>
    <h2>Keyboard shortcuts</h2><div class="keys">
    ${k('G / D', 'Library / Develop')}${k('← →  ↑ ↓', 'Previous / next photo (⇧ extends selection)')}
    ${k('0 – 5', 'Star rating')}${k('P / X / U', 'Pick / reject / unflag')}
    ${k(m + 'A', 'Select all shown')}${k(m + 'C  /  ' + m + '⇧C', 'Copy settings / choose what to copy')}
    ${k(m + 'V', 'Paste to selection')}${k(m + '⌥V', 'Paste previous photo\'s settings')}
    ${k(m + '⇧S', 'Sync active → selected')}${k(m + '⇧R', 'Reset selection')}
    ${k(m + '⇧U', 'Auto white balance (selected photos)')}
    ${k(m + 'Z  /  ' + m + '⇧Z', 'Undo / redo')}${k('\\', 'Before / after')}
    ${k('Z / Space', 'Zoom (⌘-scroll or pinch to zoom, drag to pan)')}${k('R', 'Crop tool (Enter apply, Esc cancel)')}
    ${k(m + '[  /  ' + m + ']', 'Rotate left / right')}${k('Q', 'AI brush: Remove (local) or ✦ Generate (Gemini) · [ ] size · Esc done')}${k('A', 'Toggle full-simulation preview')}${k('N', 'Compare noise reduction at 100%')}
    ${k(m + '⇧E', 'Export')}${k(m + 'O', 'Open folder')}</div>
    <h2 style="margin-top:14px">In Cull</h2><div class="keys">
    ${k('C', 'Open Cull, then compare similar shots side by side')}${k('G / E', 'Grid / one photo')}
    ${k('P / X / U', 'Pick / reject / clear')}${k('← →', 'Previous / next photo')}${k('↑ ↓', 'Previous / next group (in the big view)')}
    ${k('Z / Space', 'Zoom to the eyes')}${k('F', 'Next face, zoomed in')}${k(m + 'Z', 'Undo a mark')}</div>
    <div class="note" style="margin-top:12px">Editing is live on the GPU using a 3D LUT baked from the spektrafilm model (exact color). When you stop for a moment, the full physical simulation (real grain, halation, coupler diffusion) renders in the background and replaces the preview.</div>
    <div class="actions"><span class="up-ver" style="margin:0">Version ${S.init.version}</span><button data-a="up">Check for updates</button><button data-a="tour">Take the tour</button><div class="spacer"></div><button class="primary" data-a="ok">Close</button></div>`,
  (root, close) => { $('#tips-on', root).onchange = (e) => Tips.set(e.target.checked);
    $('[data-a=ok]', root).onclick = close; $('[data-a=up]', root).onclick = () => { close(); checkUpdates(true); };
    $('[data-a=tour]', root).onclick = () => { close(); startTour(); }; });
}

// ------------------------------------------------------------------ first-launch tour
// Shown once, the first time the app opens. Skip or finish saves TOUR_VERSION as seen in prefs.json;
// "Take the tour" in the ? window replays it. When an update has major changes, update the steps and raise
// TOUR_VERSION: everyone sees the tour once more after installing it.
const TOUR_VERSION = 3;
const TOUR_STEPS = [
  { title: 'Welcome to Foxden', text: 'A quick tour of the main buttons. It takes about a minute, and you can skip it at any time.' },
  { el: '#btn-folder', title: 'Open your photos', text: 'Pick a folder of photos here (⌘O). RAW, TIFF, JPEG and PNG all work, and your original files are never changed. Your recent folders are listed here too.' },
  { el: '#view-seg [data-view=cull]', title: 'Cull before you import', text: 'Look through a memory card or folder right away. The app groups similar shots and points out closed eyes and missed focus. Press P to pick and X to reject, then import only the photos you picked. Press C to open it.' },
  { el: '#view-seg', title: 'Library and Develop', text: 'Library shows all your photos as a grid. Develop is where you edit one photo up close. Press G for Library and D for Develop.' },
  { el: '.filters', title: 'Rate and filter', text: 'Press 1 to 5 to give a photo stars, P to pick it and X to reject it. These menus then show only the photos you want, like 4 stars and up.' },
  { el: '#left .panel:first-child', title: 'Edit many photos at once', text: 'Copy the look of one photo and Paste it onto all the selected ones. Sync… lets you choose which settings to share.' },
  { el: '#left .panel.grow', title: 'Presets', text: 'Hover over a preset to preview it on your photo, and click to apply it. The ＋ button saves your current look as a new preset.' },
  { el: '#right', title: 'Editing controls', text: 'Film stock, exposure, colour, grain and more. Rest the mouse on any setting to see what it does. Every change is saved automatically. ⌘Z undoes, and the \\ key shows before and after. In Develop, press Q to paint away anything with AI Remove.' },
  { el: '#controls .wheels', title: 'New: Color wheels', text: 'Tint the shadows, midtones and highlights separately. Drag a wheel towards a color to add it, and use the slider under it to make that range brighter or darker. Double-click a wheel to reset it.' },
  { el: '#controls .noise-tools', title: 'New: Noise reduction', text: 'Turn on AI denoise to clean up grainy high-ISO photos. It runs on your Mac, for free. Or use the manual sliders. “Compare at 100%” shows before and after at full size.' },
  { el: '#btn-export', title: 'Export', text: 'Save finished photos as JPEG, TIFF or PNG (⌘⇧E). Exports run in the background while you keep working.' },
  { el: '#btn-help', title: 'Forgot a shortcut?', text: 'Click ? or press the ? key for the full list of keyboard shortcuts. You can replay this tour from there too.' },
];
function startTour() {
  if ($('#tour')) return;
  if (S.view !== 'library') setView('library');
  $$('.popover').forEach((p) => p.classList.add('hidden'));
  const root = document.createElement('div'); root.id = 'tour';
  root.innerHTML = `<div class="tour-shade"></div><div class="tour-spot hidden"></div><div class="tour-card" role="dialog" aria-live="polite">
    <div class="tour-count"></div><h2></h2><p></p>
    <div class="actions"><button data-a="skip" class="ghost">Skip tour</button><div class="spacer"></div><button data-a="back">Back</button><button data-a="next" class="primary">Next</button></div></div>`;
  $('#modal-root').appendChild(root);   // while it is open, the app's own shortcuts are paused
  const card = $('.tour-card', root), spot = $('.tour-spot', root), shade = $('.tour-shade', root);
  let i = 0;
  const finish = () => {
    root.remove(); document.removeEventListener('keydown', keys, true); window.removeEventListener('resize', show);
    if (S.init.tour_seen < TOUR_VERSION) { S.init.tour_seen = TOUR_VERSION; api.postJSON('/api/tour', { version: TOUR_VERSION }).catch(() => {}); }
  };
  const show = () => {
    const st = TOUR_STEPS[i];
    $('.tour-count', card).textContent = `${i + 1} of ${TOUR_STEPS.length}`;
    $('h2', card).textContent = st.title; $('p', card).textContent = st.text;
    $('[data-a=back]', card).classList.toggle('hidden', i === 0);
    $('[data-a=next]', card).textContent = i === 0 ? 'Show me' : i === TOUR_STEPS.length - 1 ? 'Done' : 'Next';
    $('[data-a=skip]', card).classList.toggle('hidden', i === TOUR_STEPS.length - 1);
    const t = st.el && $(st.el);
    if (t) t.scrollIntoView({ block: 'nearest' });
    const r = t && t.getBoundingClientRect();
    const W = window.innerWidth, H = window.innerHeight;
    if (!r || !r.width) {   // nothing to point at: a centred card on a dimmed window
      spot.classList.add('hidden'); shade.classList.remove('hidden');
      card.style.left = `${Math.round((W - card.offsetWidth) / 2)}px`; card.style.top = `${Math.round((H - card.offsetHeight) / 2)}px`;
      return;
    }
    shade.classList.add('hidden'); spot.classList.remove('hidden');
    const pad = 5, x = Math.max(2, r.left - pad), y = Math.max(2, r.top - pad);
    const w = Math.min(W - 4, r.right + pad) - x, h = Math.min(H - 4, r.bottom + pad) - y;
    Object.assign(spot.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` });
    const cw = card.offsetWidth, ch = card.offsetHeight, gap = 14;
    let cx, cy;
    if (y + h + gap + ch < H) { cx = x + w / 2 - cw / 2; cy = y + h + gap; }            // below
    else if (x + w + gap + cw < W) { cx = x + w + gap; cy = y + h / 2 - ch / 2; }      // right
    else if (x - gap - cw > 0) { cx = x - gap - cw; cy = y + h / 2 - ch / 2; }          // left
    else { cx = W / 2 - cw / 2; cy = H / 2 - ch / 2; }
    card.style.left = `${Math.round(Math.max(10, Math.min(W - cw - 10, cx)))}px`;
    card.style.top = `${Math.round(Math.max(10, Math.min(H - ch - 10, cy)))}px`;
  };
  const go = (d) => { const n = i + d; if (n < 0) return; if (n >= TOUR_STEPS.length) return finish(); i = n; show(); };
  const keys = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(); }
    else if (e.key === 'ArrowRight' || e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); go(1); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); e.stopPropagation(); go(-1); }
  };
  $('[data-a=skip]', card).onclick = finish; $('[data-a=back]', card).onclick = () => go(-1); $('[data-a=next]', card).onclick = () => go(1);
  document.addEventListener('keydown', keys, true); window.addEventListener('resize', show);
  show(); $('[data-a=next]', card).focus();
}

// ------------------------------------------------------------------ folders & jobs
async function openFolder(path, { ask = true, everything = false } = {}) {
  if (!path) { const r = await api.postJSON('/api/pick-folder'); path = r.path; if (!path) return; }
  opening++;
  try {
    if (!await leaveFolder()) return;
    const r = await api.postJSON('/api/open', { path, ask, everything });
    if (r.ask) return cullAsk(path, r.ask);
    S.init.recent = r.recent; S.seq = 0; loadCatalog(r.catalog);
    if (S.view === 'cull') setView('library');
  } catch (e) { toast(e.message, 3000); }
  finally { opening--; }
}
let opening = 0;
// save what isn't saved yet; false (and stay here) if that doesn't work
async function leaveFolder() {
  exitCrop(true); commitTxn();
  return await flushSaves();
}
// The app opened another folder by itself (an import finished while this one was on screen): show that one.
let following = false;
async function followFolder() {
  if (following) return; following = true;
  try {
    await new Promise((ok) => setTimeout(ok, 700));     // whoever asked for it usually shows it
    if (opening || (S.view === 'cull' && C.impWatch)) return;
    const now = await api.get('/api/poll?since=-1');
    if (now.folder === S.folder || !await leaveFolder()) return;
    const r = await api.postJSON('/api/catalog');
    if (opening || r.catalog.folder === S.folder) return;
    S.init.recent = r.recent; S.seq = 0; C.impWatch = false; loadCatalog(r.catalog);
    toast(`Import finished. Now showing “${S.folder.split('/').pop()}”.`, 5000);
  } catch { /* tried again */ } finally { following = false; }
}
function loadCatalog(cat) {
  flushSaves();     // an edit from the last moment still belongs to the previous folder
  for (const [, v] of texCache) { R.del(v.tex); R.del(v.halo); } texCache.clear(); shown.clear();
  S.folder = cat ? cat.folder : null; S.exports = cat ? cat.exports : null; S.chosen = !!(cat && cat.chosen); S.images = []; S.byId.clear(); S.sel.clear(); S.active = null; S.history = []; S.redo = []; S.txn = null; S.hoverPreset = null; S.genPending = null; S.genResult = null;
  if (cat) for (const im of cat.images) { S.byId.set(im.id, im); S.images.push(im.id); }
  $('#folder-name').textContent = S.folder ? S.folder.split('/').filter(Boolean).pop() : 'Open a folder…';
  $('#folder-name').title = S.folder || '';
  document.title = S.folder ? `${S.folder.split('/').filter(Boolean).pop()} — Foxden` : 'Foxden';
  applyFilter(); buildRecent();
  if (S.filtered.length) setActive(S.filtered[0]);
  syncControls();
}
function buildRecent() {
  const r = (S.init.recent || []).slice(0, 8);
  $('#empty-recent').innerHTML = r.length ? '<div class="label" style="color:var(--dim);margin-bottom:4px">Recent</div>' + r.map((p) => `<div class="item" data-p="${p}">${p}</div>`).join('') : '';
  $$('#empty-recent .item').forEach((el) => (el.onclick = () => openFolder(el.dataset.p)));
}
function folderMenu() {
  const m = $('#folder-menu');
  if (!m.classList.contains('hidden')) return m.classList.add('hidden');
  const r = S.init.recent || [];
  m.innerHTML = `<div class="item" data-a="open">Open folder…  <span style="color:var(--dim)">⌘O</span></div><div class="item" data-a="cull">Cull a card or folder…  <span style="color:var(--dim)">C</span></div>${S.chosen ? '<div class="sep"></div><div class="label">Only the photos you chose are shown</div><div class="item" data-a="more">Choose more photos…</div><div class="item" data-a="everything">Show every photo in this folder</div><div class="sep"></div>' : ''}${S.folder ? '<div class="item" data-a="rescan">Rescan current folder</div><div class="item" data-a="reveal">Show in Finder</div>' : ''}
    ${r.length ? '<div class="sep"></div><div class="label">Recent</div>' + r.map((p) => `<div class="item" data-p="${p}" title="${p}">${p}</div>`).join('') : ''}
    <div class="sep"></div><div class="item" data-a="previews">Clear previews…</div>`;
  const b = $('#btn-folder').getBoundingClientRect(); m.style.left = b.left + 'px';
  m.classList.remove('hidden');
  $$('.item', m).forEach((el) => (el.onclick = async () => {
    m.classList.add('hidden');
    if (el.dataset.a === 'open') openFolder();
    else if (el.dataset.a === 'cull') setView('cull');
    else if (el.dataset.a === 'more') cullOpen(S.folder);
    else if (el.dataset.a === 'everything') openFolder(S.folder, { ask: false, everything: true });
    else if (el.dataset.a === 'rescan') { if (!await leaveFolder()) return; const r2 = await api.postJSON('/api/rescan'); loadCatalog(r2.catalog); }
    else if (el.dataset.a === 'reveal') api.postJSON('/api/reveal', { path: S.folder });
    else if (el.dataset.a === 'previews') previewsDialog();
    else openFolder(el.dataset.p);
  }));
}
const gb = (n) => (n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : Math.round(n / 1e6) + ' MB');
async function previewsDialog() {
  let u; try { u = await api.get('/api/cache'); } catch (e) { return toast(e.message, 4000); }
  const none = u.other < 1e6;
  modal(`<h2>Clear previews</h2>
    <p>${none ? 'There are no previews from other folders to clear.' : `Previews from other folders use <b>${gb(u.other)}</b>.`}${u.open ? ` The open folder uses ${gb(u.open)}, which is kept while you work in it.` : ''}</p>
    <p style="color:var(--dim)">Your photos and edits aren't touched. Previews are made again when you reopen a folder.
      Ones unused for 30 days are cleared automatically, and so are the oldest when they pass 15 GB in total.</p>
    <div class="actions"><button data-a="cancel">${none ? 'Close' : 'Cancel'}</button>${none ? '' : `<button class="primary" data-a="ok">Clear ${gb(u.other)}</button>`}</div>`,
  (root, close) => {
    $('[data-a=cancel]', root).onclick = close;
    const ok = $('[data-a=ok]', root); if (!ok) return;
    ok.onclick = async () => {
      ok.disabled = true; ok.textContent = 'Clearing…';
      try { const x = await api.postJSON('/api/cache/clear', {}); close(); toast(`Cleared ${gb(x.freed)}`, 3500); }
      catch (e) { close(); toast(e.message, 4000); }
    };
  });
}
function showJobs(open) {
  const pop = $('#jobs-pop');
  if (open === true) pop.classList.remove('hidden'); else if (open === false) pop.classList.add('hidden');
  const jobs = S.jobs;
  const active = jobs.filter((j) => !j.finished);
  const btn = $('#btn-jobs');
  btn.classList.toggle('hidden', !jobs.length);
  const done = jobs.reduce((a, j) => a + j.done + j.failed, 0), total = jobs.reduce((a, j) => a + j.total, 0);
  $('.spin', btn).classList.toggle('done', !active.length);
  $('#jobs-label').textContent = active.length ? `Exporting ${done}/${total}` : 'Exports done';
  if (pop.classList.contains('hidden')) return;
  pop.innerHTML = jobs.length ? jobs.map((j) => {
    const pct = Math.round(((j.done + j.failed) / j.total) * 100);
    const el = (j.finished || Date.now() / 1000) - j.started;
    const per = j.done ? el / j.done : null;
    const eta = !j.finished && per ? ` · ~${Math.max(1, Math.round((per * (j.total - j.done - j.failed)) / 60))} min left` : '';
    const items = Object.values(j.items).map((it) => `<div class="${it.status === 'done' ? 'ok' : it.status === 'error' ? 'err' : ''}">${it.status === 'done' ? '✓' : it.status === 'error' ? '✕' : '·'} ${it.name}${it.seconds ? ` (${it.seconds}s)` : ''}${it.status === 'running' && it.tiles ? ` (${Math.round((100 * (it.tiles_done || 0)) / it.tiles)}%)` : ''}${it.error ? ' — ' + it.error : ''}</div>`).join('');
    return `<div class="job"><div class="row"><b>${j.mode === 'fast' ? 'Fast' : 'Full simulation'}</b><span style="color:var(--dim)">${j.done}/${j.total}${j.failed ? `, ${j.failed} failed` : ''}${eta}</span><div class="spacer"></div>
      ${j.finished ? `<button data-reveal="${j.out_dir}">Show</button>` : `<button data-cancel="${j.id}">Cancel</button>`}</div>
      <div class="bar"><i style="width:${pct}%"></i></div><div class="items">${items}</div></div>`;
  }).join('') : '<div class="item">No exports yet</div>';
  $$('[data-reveal]', pop).forEach((b) => (b.onclick = () => api.postJSON('/api/reveal', { path: b.dataset.reveal })));
  $$('[data-cancel]', pop).forEach((b) => (b.onclick = () => api.postJSON('/api/export/cancel', { job: b.dataset.cancel })));
}

async function pollLoop() {
  for (;;) {
    try {
      const r = await api.get(`/api/poll?since=${S.seq}`);
      if (r.folder !== S.folder) { S.seq = r.seq; if (S.folder) followFolder(); continue; }
      S.seq = r.seq;
      let gridDirty = false;
      for (const u of r.images) {
        const im = img(u.id); if (!im) continue;
        const wasReady = im.status === 'ready';
        const keepSettings = S.pendingSave.has(u.id) || (S.inflightSaves.get(u.id) || 0) > 0 || (S.txn && S.txn.ids.includes(u.id));
        for (const k of ['status', 'thumb_v', 'w', 'h', 'auto_ev', 'error', 'src_w', 'src_h', 'rating', 'flag']) if (u[k] !== undefined) im[k] = u[k];
        if (!keepSettings && u.settings) {
          im.settings = u.settings;
          const sh = shown.get(u.id);
          if (u.id === S.active && sh && !upToDate(u.id)) refreshHeal(u.id);
        }
        updateCell(u.id);
        if (!wasReady && im.status === 'ready') { gridDirty = true; if (u.id === S.active && S.view === 'develop') showActive(); }
      }
      if (gridDirty) { const nReady = S.images.filter((id) => img(id).status === 'ready').length; const imp = S.images.length - nReady; $('#count').textContent = `${S.filtered.length} of ${S.images.length} photos${imp ? ` · importing ${imp}…` : ''}`; if (S.active) syncControls(); }
      S.jobs = r.jobs; showJobs();
    } catch (e) { await new Promise((res) => setTimeout(res, 1500)); }
  }
}

// ------------------------------------------------------------------ keyboard
function setupKeys() {
  document.addEventListener('keydown', (e) => {
    const tag = (e.target.tagName || '').toLowerCase();
    if ((tag === 'input' && e.target.type !== 'range' && e.target.type !== 'checkbox') || tag === 'select' || tag === 'textarea') { if (e.key === 'Escape') e.target.blur(); return; }
    if ($('#modal-root').children.length) return;
    const m = e.metaKey || e.ctrlKey; const k = e.key;
    if (S.view === 'cull') { if (cullKey(e)) e.preventDefault(); return; }
    if (m && k.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
    if (m && k.toLowerCase() === 'c') { e.preventDefault(); e.shiftKey ? groupChooser('Copy settings', 'Copy', DEFAULT_COPY_GROUPS, (g) => copySettings(g)) : copySettings(); return; }
    if (m && k.toLowerCase() === 'v') { e.preventDefault(); e.altKey ? pastePrevious() : pasteSettings(); return; }
    if (m && k.toLowerCase() === 's' && e.shiftKey) { e.preventDefault(); syncDialog(); return; }
    if (m && k.toLowerCase() === 'r' && e.shiftKey) { e.preventDefault(); resetSelection(); return; }
    if (m && k.toLowerCase() === 'u' && e.shiftKey) { e.preventDefault(); autoWB(); return; }
    if (m && k.toLowerCase() === 'e') { e.preventDefault(); exportDialog(); return; }
    if (m && k.toLowerCase() === 'o') { e.preventDefault(); openFolder(); return; }
    if (m && k.toLowerCase() === 'a') { e.preventDefault(); S.filtered.forEach((id) => S.sel.add(id)); refreshSelection(); return; }
    if (m && k === '[') { e.preventDefault(); rotate(-1); return; }
    if (m && k === ']') { e.preventDefault(); rotate(1); return; }
    if (m) return;
    if (S.healMode && k === 'Escape') { e.preventDefault(); if (S.genPending) { S.genPending = null; drawHealOverlay(); syncGenBox(); } else exitHeal(); return; }
    if (S.cropMode) {
      if (k === 'Enter' || k === 'r' || k === 'R') { e.preventDefault(); exitCrop(true); return; }
      if (k === 'Escape') { e.preventDefault(); exitCrop(false); return; }
    }
    if (k === 'ArrowRight' || k === 'ArrowLeft') { e.preventDefault(); move(k === 'ArrowRight' ? 1 : -1, e.shiftKey); return; }
    if ((k === 'ArrowDown' || k === 'ArrowUp') && S.view === 'library') { e.preventDefault(); const c = gridColumns(); move(k === 'ArrowDown' ? c : -c, e.shiftKey); return; }
    if (k >= '0' && k <= '5') { setMeta('rating', +k); return; }
    switch (k.toLowerCase()) {
      case 'g': setView('library'); break;
      case 'c': setView('cull'); break;
      case 'd': case 'enter': if (S.view !== 'develop') setView('develop'); break;
      case 'e': if (S.view !== 'develop') setView('develop'); break;
      case 'p': setMeta('flag', 1); break;
      case 'x': setMeta('flag', -1); break;
      case 'u': setMeta('flag', 0); break;
      case 'r': if (S.view === 'develop') { if (S.healMode) exitHeal(); toggleCrop(); } break;
      case 'q': if (S.view === 'develop') toggleHeal(); break;
      case '[': if (S.healMode) setBrush(S.brush / 1.15); break;
      case ']': if (S.healMode) setBrush(S.brush * 1.15); break;
      case 'z': case ' ': if (S.view === 'develop') { e.preventDefault(); toggleZoom(); } break;
      case 'n': noiseDialog(); break;
      case 'a': S.accurateOn = !S.accurateOn; toast(S.accurateOn ? 'Full-simulation preview on' : 'Full-simulation preview off'); invalidateAccurate(); break;
      case '\\': if (S.view === 'develop') { S.before = !S.before; $('#before-label').classList.toggle('hidden', !S.before); requestRender(); invalidateAccurate(); } break;
      case '?': helpDialog(); break;
      case 'escape': if (S.view === 'develop') setView('library'); break;
      default: return;
    }
  });
}

// ------------------------------------------------------------------ feedback
// Bug reports and feature requests, sent by the app to the owner's private form (app/feedback.py). A bug report brings
// a technical report (app/report.py) that can be read here first. What was typed is kept until it has been sent, so
// closing the window or losing the connection never loses it.
const FB_KINDS = {
  bug: { tab: 'Report a bug', hint: 'What went wrong, and what were you doing just before?', send: 'Send report' },
  feature: { tab: 'Request a feature', hint: 'What would you like Foxden to do? What would it help you with?', send: 'Send request' },
};
const feedbackDraft = { kind: 'bug', contact: '', attach: true, bug: '', feature: '' };
function graphicsName() {
  try { const gl = R.gl, x = gl.getExtension('WEBGL_debug_renderer_info'); return gl.getParameter(x ? x.UNMASKED_RENDERER_WEBGL : gl.RENDERER) + (gl.isContextLost() ? ' (LOST)' : ''); }
  catch { return 'none'; }
}
function feedbackDialog() {
  const f = S.init.feedback; if (!f) return;
  const d = feedbackDraft;
  let rep = null;   // { id, text }: exactly what is shown is what is sent
  const loading = api.postJSON('/api/report', { view: S.view, photo: S.active, window: `${innerWidth}×${innerHeight}`, gpu: graphicsName() })
    .then((r) => { rep = r; }).catch(() => {});
  modal(`<h2>Feedback</h2>
    <div class="seg" id="fb-kind">${Object.entries(FB_KINDS).map(([k, v]) => `<button data-k="${k}">${v.tab}</button>`).join('')}</div>
    <textarea id="fb-text" rows="6" maxlength="${f.max}" aria-label="Your message"></textarea>
    <input type="text" id="fb-contact" maxlength="200" placeholder="Your name or email, if you'd like a reply (optional)" aria-label="Your name or email (optional)">
    <div id="fb-report">
      <label class="check"><input type="checkbox" id="fb-attach"> Include a technical report, so it can be fixed faster</label>
      <div class="note">Recent errors, your Mac's model and the settings of the open photo. Photos are never sent, and names of files, folders and people are taken out.</div>
      <details id="fb-see"><summary>See exactly what is sent</summary><pre id="fb-pre" tabindex="0">One moment…</pre></details>
    </div>
    <div class="note" id="fb-ver">Foxden's version number (${esc_(S.init.version)}) is sent along.</div>
    <p id="fb-msg" class="hidden" role="alert"></p>
    <div class="actions"><button class="hidden" id="fb-web">Open in browser</button><div class="spacer"></div><button id="fb-cancel">Cancel</button><button class="primary" id="fb-send">Send</button></div>`, (m, close) => {
    const text = $('#fb-text', m), contact = $('#fb-contact', m), attach = $('#fb-attach', m), go = $('#fb-send', m);
    const inputs = [text, contact, attach, ...$$('#fb-kind button', m)];
    const ready = () => { go.disabled = !text.value.trim(); };
    const sync = () => {
      const k = FB_KINDS[d.kind];
      text.placeholder = k.hint; text.value = d[d.kind]; go.textContent = k.send;
      $('#fb-report', m).classList.toggle('hidden', d.kind !== 'bug'); $('#fb-see', m).classList.toggle('hidden', !d.attach);
      $('#fb-ver', m).classList.toggle('hidden', d.kind === 'bug' && d.attach);
      $$('#fb-kind button', m).forEach((b) => { b.classList.toggle('on', b.dataset.k === d.kind); b.setAttribute('aria-pressed', b.dataset.k === d.kind); });
      ready();
    };
    const body = async () => {
      const bug = d.kind === 'bug' && d.attach;
      if (bug) await loading;
      return { kind: d.kind, message: d[d.kind], contact: d.contact, report: bug && rep ? rep.text : '' };
    };
    contact.value = d.contact; attach.checked = d.attach; sync();
    loading.then(() => { $('#fb-pre', m).textContent = rep ? rep.text : 'The report could not be made. Your message can still be sent.'; });
    $$('#fb-kind button', m).forEach((b) => (b.onclick = () => { d.kind = b.dataset.k; sync(); text.focus(); }));
    text.oninput = () => { d[d.kind] = text.value; ready(); };
    contact.oninput = () => { d.contact = contact.value; };
    attach.onchange = () => { d.attach = attach.checked; sync(); };
    $('#fb-cancel', m).onclick = close;
    $('#fb-web', m).onclick = async () => api.postJSON('/api/feedback', { ...(await body()), browser: true }).catch((e) => toast(e.message, 3500));
    go.onclick = async () => {
      go.disabled = true; go.textContent = 'Sending…'; inputs.forEach((x) => (x.disabled = true));
      try {
        const b = await body();
        await api.postJSON('/api/feedback', b);
        d[d.kind] = ''; close();
        toast(d.kind === 'feature' ? 'Thank you! Your request was sent.' : `Thank you! Your report was sent${b.report ? ` (${rep.id})` : ''}.`, 5000);
      } catch (e) {
        inputs.forEach((x) => (x.disabled = false)); ready(); go.textContent = 'Try again';
        $('#fb-msg', m).textContent = `${e.message} What you wrote is still here.`;
        $('#fb-msg', m).classList.remove('hidden'); $('#fb-web', m).classList.remove('hidden');
      }
    };
    text.focus();
  });
}

// ------------------------------------------------------------------ updates
const esc_ = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
async function checkUpdates(manual) {
  const b = $('#btn-update');
  let u;
  try { u = await api.postJSON('/api/update/check', { force: !!manual }); } catch (e) { u = { error: e.message }; }
  S.update = u;
  b.classList.toggle('hidden', !(u.available || u.installed));
  b.textContent = u.installed && !u.available ? 'Restart to update' : 'Update available';
  if (!manual) { if (u.prompt) promptUpdate(); return; }
  if (u.available || u.installed) updateDialog();
  else toast(u.error ? "Couldn't check for updates. Try again later." : `You have the latest version (${u.current})`, 3500);
}
// A new version opens its window by itself, but only once nothing else is going on: no other window or the tour
// open, not cropping or removing, and a few seconds without a key, click or drag.
let lastInput = 0, promptTimer = 0;
for (const t of ['keydown', 'pointerdown', 'pointermove', 'pointerup', 'wheel', 'input'])
  document.addEventListener(t, (e) => { if (t !== 'pointermove' || e.buttons) lastInput = Date.now(); }, { capture: true, passive: true });
function promptUpdate() {
  clearTimeout(promptTimer);
  if (!S.update || !S.update.available) return;
  const typing = document.activeElement && document.activeElement.matches('input:not([type=range]):not([type=checkbox]), textarea');
  const busy = $('#modal-root').children.length || $('.popover:not(.hidden)') || typing || S.cropMode || S.healMode || Date.now() - lastInput < 4000;
  if (busy) promptTimer = setTimeout(promptUpdate, 1500); else updateDialog();
}
function updateDialog() {
  const u = S.update; if (!u) return;
  clearTimeout(promptTimer);
  const ready = u.installed && !u.available;
  const notes = (u.notes || []).map((n) => `<li>${esc_(n)}</li>`).join('');
  modal(`<h2>${ready ? 'Update installed' : `Version ${esc_(u.available)} is available`}</h2>
    ${notes ? `<ul class="up-notes">${notes}</ul>` : ''}
    <p id="up-msg">${ready ? 'Restart the app to start using it. Your edits are saved.'
      : u.full_download != null ? 'This one needs a full download of the app. Ask the person who sent you the app for the new copy.'
      : 'Your photos, edits and presets stay as they are.'}</p>
    <div class="up-ver">You have version ${esc_(u.current)}</div>
    <div class="actions"><button id="up-later">Later</button>${u.full_download != null ? '' : `<button class="primary" id="up-go">${ready ? 'Restart now' : 'Install'}</button>`}</div>`,
  (m, close) => {
    $('#up-later', m).onclick = close;
    const go = $('#up-go', m); if (!go) return;
    go.onclick = async () => {
      go.disabled = true; go.textContent = ready ? 'Restarting…' : 'Installing…';
      try {
        if (ready) { await api.postJSON('/api/update/restart', {}); return; }
        S.update = await api.postJSON('/api/update/install', {});
        close(); checkUpdates(false).then(updateDialog);
      } catch (e) { $('#up-msg', m).textContent = e.message; go.disabled = false; go.textContent = 'Try again'; }
    };
  }, () => { if (!ready && S.update.available) api.postJSON('/api/update/later', { version: u.available }).catch(() => {}); });
}

// ------------------------------------------------------------------ boot
async function boot() {
  try { R = new Renderer($('#gl')); }
  catch (e) { document.body.innerHTML = `<div style="padding:40px">This browser can't run the editor: ${e.message}. Use a current Chrome, Safari or Firefox.</div>`; return; }
  S.init = await api.get('/api/init'); S.consts = S.init.consts; S.seq = S.init.seq;
  buildControls(); buildPresets(); setupViewer(); setupCropDrag(); setupHealPaint(); setupKeys(); setupCull();
  S.autoSync = localStorage.getItem('sg.autosync') === '1'; $('#auto-sync').checked = S.autoSync;
  $('#auto-sync').onchange = (e) => { S.autoSync = e.target.checked; localStorage.setItem('sg.autosync', S.autoSync ? '1' : '0'); syncControls(); };
  const ts = localStorage.getItem('sg.ts') || '200'; $('#thumb-size').value = ts; $('#grid').style.setProperty('--ts', ts + 'px');
  $('#thumb-size').oninput = (e) => { $('#grid').style.setProperty('--ts', e.target.value + 'px'); localStorage.setItem('sg.ts', e.target.value); };
  $$('#view-seg button').forEach((b) => (b.onclick = () => setView(b.dataset.view)));
  $('#btn-folder').onclick = (e) => { e.stopPropagation(); folderMenu(); };
  $('#btn-empty-open').onclick = () => openFolder(); $('#btn-empty-cull').onclick = () => setView('cull');
  $('#btn-export').onclick = exportDialog; $('#btn-help').onclick = helpDialog;
  $('#btn-feedback').onclick = feedbackDialog; $('#btn-feedback').classList.toggle('hidden', !S.init.feedback);
  $('#btn-jobs').onclick = (e) => { e.stopPropagation(); showJobs($('#jobs-pop').classList.contains('hidden')); };
  document.addEventListener('mousedown', (e) => {
    if (!e.target.closest('#folder-menu') && !e.target.closest('#btn-folder')) $('#folder-menu').classList.add('hidden');
    if (!e.target.closest('#jobs-pop') && !e.target.closest('#btn-jobs')) $('#jobs-pop').classList.add('hidden');
  });
  $('#b-copy').onclick = () => copySettings(); $('#b-paste').onclick = pasteSettings; $('#b-sync').onclick = syncDialog;
  $('#b-prev').onclick = pastePrevious; $('#b-reset').onclick = resetSelection; $('#b-save-preset').onclick = savePresetDialog;
  for (const id of ['#f-rating', '#f-flag']) $(id).onchange = applyFilter;
  $('#f-text').oninput = applyFilter;
  $('#grid').addEventListener('mousedown', (e) => { if (e.target.id === 'grid') { S.sel.clear(); if (S.active) S.sel.add(S.active); refreshSelection(); } });
  loadCatalog(S.init.catalog);
  loadGenStatus();
  updateBadge();
  pollLoop();
  $('#btn-update').onclick = updateDialog;
  if ((S.init.tour_seen || 0) < TOUR_VERSION) setTimeout(startTour, 600);
  setTimeout(() => checkUpdates(false), 3000); setInterval(() => checkUpdates(false), 1800 * 1000);   // the server asks GitHub at most once an hour
}
boot();
