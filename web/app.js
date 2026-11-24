// Flight Patterns player: draws an export from scripts/export_web.py with WebGL2.
//
// Trails are drawn additively into a half-float texture (R: other traffic, G: selected flights), each fragment
// weighted by (1 - age/trail)^fade like render_movie.py; a second pass tone-maps with 1 - exp(-v * exposure)
// and looks up the palettes. Selection is a per-flight lookup texture, so filtering never touches the vertices.
// Altitude colour: B accumulates weight x altitude (thousands of feet, to stay inside half-float range), and the
// tone pass divides by the matching weight to colour each pixel by the weighted mean altitude of its trails.

const TRAIL_S = 15 * 60;
const FADE = 2.0;
const EXPOSURE = 0.6;   // render_movie.py's default, tuned at 960 px wide
const BASE_DIM = 0.3;   // other traffic when a filter is active
const HL_GAIN = 3;      // extra exposure for selected flights (as render_movie.py's themed holders)
const MAX_ZOOM = 64;
const SEL_W = 4096;     // width of the selection texture
const NO_FLIGHT = 0xffffffff;
const ALT_MAX_KFT = 45;  // top of the altitude lookup texture

// Flightradar24's trail colours ("Why does the aircraft's trail change colour?", support.fr24.com): the colour
// from each altitude up, in feet; white below 300 ft. Interpolated between bands here, since a pixel shows the
// mean altitude of the trails crossing it.
const FR24 = [
  [0, "#ffffff"], [300, "#ffe062"], [700, "#ffea00"], [1000, "#f0ff00"], [1300, "#ccff00"], [2000, "#42ff00"],
  [2600, "#1eff00"], [3300, "#00ff0c"], [3900, "#00ff36"], [4900, "#00ff72"], [6600, "#00ff9c"], [8200, "#00ffd2"],
  [9800, "#00ffe4"], [11500, "#00eaff"], [13100, "#00c0ff"], [14800, "#00a8ff"], [16400, "#0096ff"],
  [18000, "#0078ff"], [19700, "#0054ff"], [21300, "#0030ff"], [23000, "#001eff"], [24600, "#0000ff"],
  [26200, "#1200ff"], [27900, "#2400ff"], [29500, "#3600ff"], [31200, "#4e00ff"], [32800, "#6000ff"],
  [34400, "#7800ff"], [36100, "#9600ff"], [37700, "#ae00ff"], [39400, "#d800ff"], [41000, "#ff00e4"],
  [42600, "#ff0000"],
];

// render_movie.py PALETTES
const PALETTES = {
  koblin: ["#000000", "#0d1a14", "#2a4a3a", "#6f8f80", "#c8d8d0", "#ffffff"],
  // selected flights start at mid-brightness so a single faint trail still shows (render_still.py HIGHLIGHT)
  amber: ["#000000", "#995000", "#cc6a00", "#ffb340", "#fff2cc"],
};

const $ = (id) => document.getElementById(id);
const canvas = $("map");
const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, preserveDrawingBuffer: false });

const state = {
  meta: null, flights: null, chunks: [], T: 0, playing: false, speed: 1800,
  center: [0, 0], zoom: 1, fit: 1, filterActive: false, selCount: 0, loading: 0, colour: "single",
};

function fail(msg) {
  $("status").textContent = msg;
  throw new Error(msg);
}

if (!gl) fail("WebGL2 is not available in this browser.");
if (!gl.getExtension("EXT_color_buffer_float")) fail("This browser can't render to float textures (EXT_color_buffer_float).");

// ---------------------------------------------------------------- shaders

function compile(type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) fail(gl.getShaderInfoLog(s));
  return s;
}

function program(vs, fs) {
  const p = gl.createProgram();
  gl.attachShader(p, compile(gl.VERTEX_SHADER, vs));
  gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) fail(gl.getProgramInfoLog(p));
  const u = {};
  const n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
  for (let i = 0; i < n; i++) {
    const name = gl.getActiveUniform(p, i).name;
    u[name] = gl.getUniformLocation(p, name);
  }
  return { p, u };
}

const trails = program(`#version 300 es
layout(location = 0) in float a_x;
layout(location = 1) in float a_y;
layout(location = 2) in float a_t;
layout(location = 3) in uint a_flight;
layout(location = 4) in float a_alt;     // altitude / 200 ft
uniform vec4 u_quant;    // x0, y0, width, height of the quantisation box, metres
uniform vec2 u_center;   // metres
uniform vec2 u_scale;    // clip units per metre
uniform float u_t0;      // chunk start, seconds after the export's start
uniform bool u_filter;
uniform highp usampler2D u_sel;
out float v_t;
out float v_alt;
flat out float v_sel;
void main() {
  v_alt = a_alt * 0.2;  // thousands of feet
  vec2 m = u_quant.xy + vec2(a_x, a_y) * u_quant.zw;
  gl_Position = vec4((m - u_center) * u_scale, 0.0, 1.0);
  v_t = u_t0 + a_t;
  v_sel = 0.0;
  if (u_filter && a_flight != 0xffffffffu) {
    v_sel = float(texelFetch(u_sel, ivec2(int(a_flight % ${SEL_W}u), int(a_flight / ${SEL_W}u)), 0).r);
  }
}`, `#version 300 es
precision highp float;
uniform float u_T;
uniform float u_trail;
uniform float u_fade;
uniform bool u_filter;
in float v_t;
in float v_alt;
flat in float v_sel;
out vec4 o;
void main() {
  float age = u_T - v_t;
  if (age < 0.0 || age > u_trail) discard;
  float w = pow(1.0 - age / u_trail, u_fade);
  // B: weighted altitude of whatever gets colour by altitude (selected flights, or everything with no filter)
  if (v_sel > 0.5) o = vec4(0.0, w, w * v_alt, 0.0);
  else o = vec4(w, 0.0, u_filter ? 0.0 : w * v_alt, 0.0);
}`);

const tone = program(`#version 300 es
void main() {
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`, `#version 300 es
precision highp float;
uniform sampler2D u_acc;
uniform sampler2D u_base;
uniform sampler2D u_hl;
uniform float u_exposure;
uniform float u_dim;
uniform float u_gain;
uniform bool u_altMode;
uniform bool u_filter;
uniform sampler2D u_alt;
out vec4 o;
vec3 lut(sampler2D t, float v) {
  float x = 1.0 - exp(-v * u_exposure);
  return texelFetch(t, ivec2(min(int(x * 255.0), 255), 0), 0).rgb;
}
// altitude colour for weighted altitude sum b over weight w, at brightness from w
vec3 altColour(float b, float w, float gain) {
  if (w <= 0.0) return vec3(0.0);
  float kft = b / w;
  vec3 c = texelFetch(u_alt, ivec2(clamp(int(kft / ${ALT_MAX_KFT}.0 * 511.0), 0, 511), 0), 0).rgb;
  float v = 1.0 - exp(-w * u_exposure * gain);
  // dim trails darken towards black; the brightest (busiest) pixels lift towards white, like the palettes' heads
  return mix(c * v, vec3(1.0), smoothstep(0.85, 1.0, v) * 0.6);
}
void main() {
  vec4 a = texelFetch(u_acc, ivec2(gl_FragCoord.xy), 0);
  if (!u_altMode) {
    o = vec4(max(lut(u_base, a.r) * u_dim, lut(u_hl, a.g * u_gain)), 1.0);
  } else if (!u_filter) {
    o = vec4(altColour(a.b, a.r, 2.0), 1.0);
  } else {
    o = vec4(max(lut(u_base, a.r) * u_dim, altColour(a.b, a.g, u_gain)), 1.0);
  }
}`);

function lutTexture(colors) {
  const rgb = colors.map((c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)));
  const data = new Uint8Array(256 * 4);
  for (let i = 0; i < 256; i++) {
    const x = (i / 255) * (rgb.length - 1);
    const k = Math.min(Math.floor(x), rgb.length - 2);
    const f = x - k;
    for (let c = 0; c < 3; c++) data[i * 4 + c] = Math.round(rgb[k][c] + (rgb[k + 1][c] - rgb[k][c]) * f);
    data[i * 4 + 3] = 255;
  }
  const t = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, t);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 256, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  return t;
}

function altTexture(stops) {
  const rgb = stops.map(([, c]) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)));
  const data = new Uint8Array(512 * 4);
  for (let i = 0; i < 512; i++) {
    const ft = (i / 511) * ALT_MAX_KFT * 1000;
    let k = stops.findIndex(([a]) => a > ft) - 1;
    if (k < 0) k = stops.length - 1;  // above the last band
    const next = Math.min(k + 1, stops.length - 1);
    const f = next === k ? 0 : (ft - stops[k][0]) / (stops[next][0] - stops[k][0]);
    for (let c = 0; c < 3; c++) data[i * 4 + c] = Math.round(rgb[k][c] + (rgb[next][c] - rgb[k][c]) * f);
    data[i * 4 + 3] = 255;
  }
  const t = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, t);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 512, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  return t;
}

const altLut = altTexture(FR24);
const baseLut = lutTexture(PALETTES.koblin);
const hlLut = lutTexture(PALETTES.amber);

// ---------------------------------------------------------------- accumulation target

let acc = null, fbo = null;

function resize() {
  const dpr = window.devicePixelRatio || 1;
  const w = Math.round(canvas.clientWidth * dpr), h = Math.round(canvas.clientHeight * dpr);
  if (w === canvas.width && h === canvas.height && acc) return;
  canvas.width = w;
  canvas.height = h;
  if (acc) gl.deleteTexture(acc);
  acc = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, acc);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  if (!fbo) fbo = gl.createFramebuffer();
  gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, acc, 0);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  if (state.meta) fitView(false);
}

// ---------------------------------------------------------------- selection

const selTex = gl.createTexture();

function uploadSelection(mask) {
  const rows = Math.max(1, Math.ceil(mask.length / SEL_W));
  const data = new Uint8Array(rows * SEL_W);
  data.set(mask);
  gl.bindTexture(gl.TEXTURE_2D, selTex);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8UI, SEL_W, rows, 0, gl.RED_INTEGER, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
}
uploadSelection(new Uint8Array(1));

function codes(s) {
  return s.toUpperCase().split(",").map((c) => c.trim()).filter(Boolean);
}

function indexSet(dict, list) {
  const pos = new Map(dict.map((c, i) => [c, i]));
  return new Set(list.map((c) => pos.get(c)).filter((i) => i !== undefined));
}

// Same rules as flights.select_flights: route is either direction; every field given must match.
function applyFilters() {
  const form = new FormData($("filters"));
  const f = Object.fromEntries([...form.entries()].map(([k, v]) => [k, v.trim()]));
  const params = new URLSearchParams(location.search);
  for (const k of ["route", "from", "into", "airline"]) f[k] ? params.set(k, f[k].toUpperCase()) : params.delete(k);
  history.replaceState(null, "", "?" + params.toString());

  const fl = state.flights;
  state.filterActive = !!(fl && (f.route || f.from || f.into || f.airline));
  if (!state.filterActive) {
    $("selected").textContent = "";
    return;
  }
  const { origin, dest, airline } = fl.columns;
  const ap = fl.dicts.airports;
  let ra = null, rb = null;
  if (f.route) {
    const ends = f.route.split("-");
    if (ends.length !== 2) {
      $("selected").textContent = "route: A-B";
      state.filterActive = false;
      return;
    }
    ra = indexSet(ap, codes(ends[0]));
    rb = indexSet(ap, codes(ends[1]));
  }
  const fromSet = f.from ? indexSet(ap, codes(f.from)) : null;
  const intoSet = f.into ? indexSet(ap, codes(f.into)) : null;
  const alSet = f.airline ? indexSet(fl.dicts.airlines, codes(f.airline)) : null;
  const mask = new Uint8Array(fl.n);
  let count = 0;
  for (let i = 0; i < fl.n; i++) {
    const o = origin[i], d = dest[i];
    if (ra && !((ra.has(o) && rb.has(d)) || (rb.has(o) && ra.has(d)))) continue;
    if (fromSet && !fromSet.has(o)) continue;
    if (intoSet && !intoSet.has(d)) continue;
    if (alSet && !alSet.has(airline[i])) continue;
    mask[i] = 1;
    count++;
  }
  uploadSelection(mask);
  $("selected").textContent = `${count.toLocaleString()} flight${count === 1 ? "" : "s"}`;
}

// ---------------------------------------------------------------- data

async function fetchJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}

async function fetchGz(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  const stream = r.body.pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).arrayBuffer();
}

function uploadChunk(info, buf) {
  const L = info.legs, N = info.vertices;
  const legStart = new Uint32Array(buf, 0, L);
  const legFlight = new Int32Array(buf, 4 * L, L);
  const vao = gl.createVertexArray();
  gl.bindVertexArray(vao);

  const vbo = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
  gl.bufferData(gl.ARRAY_BUFFER, new Uint8Array(buf, 8 * L), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 1, gl.UNSIGNED_SHORT, true, 0, 0);
  gl.enableVertexAttribArray(1);
  gl.vertexAttribPointer(1, 1, gl.UNSIGNED_SHORT, true, 0, 2 * N);
  gl.enableVertexAttribArray(2);
  gl.vertexAttribPointer(2, 1, gl.SHORT, false, 0, 4 * N);
  gl.enableVertexAttribArray(4);
  gl.vertexAttribPointer(4, 1, gl.UNSIGNED_BYTE, false, 0, 6 * N);

  // flight per vertex, from flight per leg
  const flight = new Uint32Array(N);
  const index = new Uint32Array(N + L);
  let k = 0;
  for (let l = 0; l < L; l++) {
    const a = legStart[l], b = l + 1 < L ? legStart[l + 1] : N;
    flight.fill(legFlight[l] < 0 ? NO_FLIGHT : legFlight[l], a, b);
    for (let v = a; v < b; v++) index[k++] = v;
    index[k++] = 0xffffffff;  // primitive restart: WebGL2 always restarts strips on the maximum index
  }
  const fbuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, fbuf);
  gl.bufferData(gl.ARRAY_BUFFER, flight, gl.STATIC_DRAW);
  gl.enableVertexAttribArray(3);
  gl.vertexAttribIPointer(3, 1, gl.UNSIGNED_INT, 0, 0);

  const ibo = gl.createBuffer();
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, index, gl.STATIC_DRAW);
  gl.bindVertexArray(null);
  return { t0: info.t0 - state.meta.start, vao, count: k, buffers: [vbo, fbuf, ibo] };
}

function dropChunks() {
  for (const c of state.chunks) {
    if (!c) continue;
    gl.deleteVertexArray(c.vao);
    c.buffers.forEach((b) => gl.deleteBuffer(b));
  }
  state.chunks = [];
}

let loadToken = 0;

async function loadDataset(name) {
  const token = ++loadToken;
  dropChunks();
  $("status").textContent = `Loading ${name}…`;
  const base = `data/${name}/`;
  const meta = await fetchJSON(base + "meta.json");
  if (token !== loadToken) return;
  state.meta = meta;
  state.flights = meta.flights ? await fetchJSON(base + meta.flights) : null;
  if (token !== loadToken) return;
  fillDatalists();
  applyFilters();
  $("time").max = Math.floor(meta.end - meta.start);
  state.T = Math.min(state.T, meta.end - meta.start);
  state.chunks = new Array(meta.chunks.length).fill(null);
  fitView(true);

  // nearest chunks to the current time first
  const order = meta.chunks.map((c, i) => i)
    .sort((a, b) => Math.abs(meta.chunks[a].t0 - meta.start - state.T) - Math.abs(meta.chunks[b].t0 - meta.start - state.T));
  let done = 0;
  state.loading = order.length;
  const queue = order.slice();
  const worker = async () => {
    while (queue.length) {
      const i = queue.shift();
      const buf = await fetchGz(base + meta.chunks[i].file);
      if (token !== loadToken) return;
      state.chunks[i] = uploadChunk(meta.chunks[i], buf);
      done++;
      state.loading = order.length - done;
      $("status").textContent = state.loading ? `Loading ${done}/${order.length}` : "";
    }
  };
  await Promise.all([worker(), worker(), worker()]);
}

function fillDatalists() {
  const fl = state.flights;
  $("airports").innerHTML = "";
  $("airlines").innerHTML = "";
  if (!fl) return;
  // most-used codes first
  const top = (cols, dict) => {
    const n = new Uint32Array(dict.length);
    for (const col of cols) for (const v of col) if (v >= 0) n[v]++;
    return dict.map((c, i) => [c, n[i]]).sort((a, b) => b[1] - a[1]).slice(0, 300);
  };
  const opts = (list) => list.map(([c, n]) => `<option value="${c}">${n.toLocaleString()} flights</option>`).join("");
  $("airports").innerHTML = opts(top([fl.columns.origin, fl.columns.dest], fl.dicts.airports));
  $("airlines").innerHTML = opts(top([fl.columns.airline], fl.dicts.airlines));
}

// ---------------------------------------------------------------- view

function fitView(reset) {
  const [x0, y0, x1, y1] = state.meta.extent;
  state.fit = Math.min(canvas.width / (x1 - x0), canvas.height / (y1 - y0));  // pixels per metre at zoom 1
  if (reset) {
    state.center = [(x0 + x1) / 2, (y0 + y1) / 2];
    state.zoom = 1;
  }
}

function pxPerMetre() {
  return state.fit * state.zoom;
}

function screenToWorld(sx, sy) {
  const dpr = window.devicePixelRatio || 1;
  const s = pxPerMetre();
  return [state.center[0] + (sx * dpr - canvas.width / 2) / s, state.center[1] - (sy * dpr - canvas.height / 2) / s];
}

function clampCenter() {
  const [x0, y0, x1, y1] = state.meta.extent;
  state.center[0] = Math.min(Math.max(state.center[0], x0), x1);
  state.center[1] = Math.min(Math.max(state.center[1], y0), y1);
}

canvas.addEventListener("wheel", (e) => {
  if (!state.meta) return;
  e.preventDefault();
  const before = screenToWorld(e.offsetX, e.offsetY);
  state.zoom = Math.min(MAX_ZOOM, Math.max(1, state.zoom * Math.exp(-e.deltaY * 0.0015)));
  const after = screenToWorld(e.offsetX, e.offsetY);
  state.center[0] += before[0] - after[0];
  state.center[1] += before[1] - after[1];
  clampCenter();
}, { passive: false });

let drag = null;
canvas.addEventListener("pointerdown", (e) => {
  drag = { x: e.clientX, y: e.clientY };
  canvas.setPointerCapture(e.pointerId);
  canvas.classList.add("dragging");
});
canvas.addEventListener("pointermove", (e) => {
  if (!drag || !state.meta) return;
  const dpr = window.devicePixelRatio || 1;
  const s = pxPerMetre();
  state.center[0] -= ((e.clientX - drag.x) * dpr) / s;
  state.center[1] += ((e.clientY - drag.y) * dpr) / s;
  drag = { x: e.clientX, y: e.clientY };
  clampCenter();
});
canvas.addEventListener("pointerup", () => {
  drag = null;
  canvas.classList.remove("dragging");
});
canvas.addEventListener("dblclick", () => state.meta && fitView(true));

// ---------------------------------------------------------------- controls

function setPlaying(p) {
  state.playing = p;
  $("play").textContent = p ? "❚❚" : "▶";
}

$("play").addEventListener("click", () => setPlaying(!state.playing));

function setColour(mode) {
  state.colour = mode === "altitude" ? "altitude" : "single";
  $("colour").value = state.colour;
  $("legend").hidden = state.colour !== "altitude";
  const params = new URLSearchParams(location.search);
  state.colour === "altitude" ? params.set("colour", "altitude") : params.delete("colour");
  history.replaceState(null, "", "?" + params.toString());
}
$("colour").addEventListener("change", (e) => setColour(e.target.value));

// the legend: FR24's bands as a gradient, labelled in thousands of feet
(function legend() {
  const top = 43000;
  const stops = FR24.map(([ft, c]) => `${c} ${((ft / top) * 100).toFixed(1)}%`).join(", ");
  $("legend-bar").style.background = `linear-gradient(to right, ${stops})`;
  $("legend-ticks").innerHTML = [0, 10, 20, 30, 40]
    .map((k) => `<span style="left:${((k * 1000) / top) * 100}%">${k ? k + "k" : "0"}</span>`).join("");
})();
$("speed").addEventListener("change", (e) => (state.speed = +e.target.value));
$("time").addEventListener("input", (e) => (state.T = +e.target.value));
$("dataset").addEventListener("change", (e) => {
  const params = new URLSearchParams(location.search);
  params.set("data", e.target.value);
  history.replaceState(null, "", "?" + params.toString());
  loadDataset(e.target.value);
});

let filterTimer = 0;
$("filters").addEventListener("input", () => {
  clearTimeout(filterTimer);
  filterTimer = setTimeout(applyFilters, 150);
});
$("filters").addEventListener("submit", (e) => {
  e.preventDefault();
  applyFilters();
});
$("clear").addEventListener("click", () => {
  $("filters").reset();
  applyFilters();
});

window.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" && e.target.type !== "range") return;
  if (e.code === "Space") {
    e.preventDefault();
    setPlaying(!state.playing);
  } else if (e.code === "ArrowRight" || e.code === "ArrowLeft") {
    e.preventDefault();
    state.T += e.code === "ArrowRight" ? 300 : -300;
  }
});

// ---------------------------------------------------------------- frame

let clockFmt = null;

function overlays() {
  const m = state.meta;
  const c = m.counter;
  const k = Math.round(state.T / c.step);
  const planes = c.counts[Math.min(Math.max(k, 0), c.counts.length - 1)];
  $("planes").textContent = `${planes.toLocaleString()} planes`;
  if (!clockFmt || clockFmt.resolvedOptions().timeZone !== m.tz) {
    clockFmt = new Intl.DateTimeFormat("en-US", {
      timeZone: m.tz, day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZoneName: "short",
    });
  }
  $("clock").textContent = clockFmt.format(new Date((m.start + state.T) * 1000));
  if (document.activeElement !== $("time")) $("time").value = Math.floor(state.T);
}

function draw() {
  const m = state.meta;
  const W = canvas.width, H = canvas.height;
  gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
  gl.viewport(0, 0, W, H);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE);
  gl.useProgram(trails.p);
  const [qx0, qy0, qx1, qy1] = m.quant;
  const s = pxPerMetre();
  gl.uniform4f(trails.u.u_quant, qx0, qy0, qx1 - qx0, qy1 - qy0);
  gl.uniform2f(trails.u.u_center, state.center[0], state.center[1]);
  gl.uniform2f(trails.u.u_scale, (2 * s) / W, (2 * s) / H);
  gl.uniform1f(trails.u.u_T, state.T);
  gl.uniform1f(trails.u.u_trail, TRAIL_S);
  gl.uniform1f(trails.u.u_fade, FADE);
  gl.uniform1i(trails.u.u_filter, state.filterActive ? 1 : 0);  // used by both stages
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, selTex);
  gl.uniform1i(trails.u.u_sel, 0);
  const lo = state.T - TRAIL_S, hi = state.T + m.max_seg_s;
  for (const c of state.chunks) {
    if (!c || c.t0 > hi || c.t0 + m.chunk_s < lo) continue;
    gl.uniform1f(trails.u.u_t0, c.t0);
    gl.bindVertexArray(c.vao);
    gl.drawElements(gl.LINE_STRIP, c.count, gl.UNSIGNED_INT, 0);
  }
  gl.bindVertexArray(null);
  gl.disable(gl.BLEND);

  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.viewport(0, 0, W, H);
  gl.useProgram(tone.p);
  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_2D, acc);
  gl.uniform1i(tone.u.u_acc, 0);
  gl.activeTexture(gl.TEXTURE1);
  gl.bindTexture(gl.TEXTURE_2D, baseLut);
  gl.uniform1i(tone.u.u_base, 1);
  gl.activeTexture(gl.TEXTURE2);
  gl.bindTexture(gl.TEXTURE_2D, hlLut);
  gl.uniform1i(tone.u.u_hl, 2);
  // render_movie.py scales exposure by width / 960 and, for zoomed boxes, by the square root of the ground
  // resolution: here, the view's width in pixels at zoom 1, and the zoom
  const [x0, , x1] = m.extent;
  gl.uniform1f(tone.u.u_exposure, EXPOSURE * ((x1 - x0) * state.fit / 960) * Math.sqrt(state.zoom));
  gl.uniform1f(tone.u.u_dim, state.filterActive ? BASE_DIM : 1.0);
  gl.uniform1f(tone.u.u_gain, HL_GAIN);
  gl.uniform1i(tone.u.u_altMode, state.colour === "altitude" ? 1 : 0);
  gl.uniform1i(tone.u.u_filter, state.filterActive ? 1 : 0);
  gl.activeTexture(gl.TEXTURE3);
  gl.bindTexture(gl.TEXTURE_2D, altLut);
  gl.uniform1i(tone.u.u_alt, 3);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
}

let last = performance.now();
function frame(now) {
  const dt = Math.min((now - last) / 1000, 0.1);
  last = now;
  resize();
  if (state.meta) {
    const span = state.meta.end - state.meta.start;
    if (state.playing) {
      state.T += dt * state.speed;
      if (state.T > span) state.T = 0;
    }
    state.T = Math.min(Math.max(state.T, 0), span);
    draw();
    overlays();
  }
  requestAnimationFrame(frame);
}

// ---------------------------------------------------------------- start

(async () => {
  const params = new URLSearchParams(location.search);
  for (const k of ["route", "from", "into", "airline"]) {
    if (params.get(k)) $("filters").elements[k].value = params.get(k);
  }
  setColour(params.get("colour"));
  let names = [];
  try {
    names = (await fetchJSON("data/index.json")).datasets;
  } catch {
    if (!params.get("data")) fail("No data/index.json: run scripts/export_web.py first.");
  }
  const name = params.get("data") || names[names.length - 1];
  if (name && !names.includes(name)) names.push(name);
  $("dataset").innerHTML = names.map((n) => `<option${n === name ? " selected" : ""}>${n}</option>`).join("");
  resize();
  requestAnimationFrame(frame);
  // start mid-morning, when the sky is filling up
  state.T = 5 * 3600;
  await loadDataset(name);
  setPlaying(true);
})().catch((e) => fail(String(e.message || e)));
