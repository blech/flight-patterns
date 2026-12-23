// Flight Patterns player: draws an export from scripts/export_web.py with WebGL2.
//
// Trails are drawn additively into a half-float texture (R: other traffic, G: selected flights), each fragment
// weighted by (1 - age/trail)^fade like render_movie.py; a second pass tone-maps with 1 - exp(-v * exposure)
// and looks up the palettes. Selection is a per-flight lookup texture, so filtering never touches the vertices.
// Altitude colour: B accumulates weight x altitude (thousands of feet, to stay inside half-float range), and the
// tone pass divides by the matching weight to colour each pixel by the weighted mean altitude of its trails.
// Climb and direction colours work the same way on B and A: the weight climbing and descending, or the weighted
// direction as a vector, so opposite ways cancel to grey (motion.js has the colours and each segment's values).
// Basemap (data/basemap-<view>.json.gz): coastline and state lines drawn over the tone-mapped trails with MAX
// blending (basemap.py's np.maximum compositing), runways and IATA labels (B612 Mono, a 2D canvas on top) fading
// in as you zoom.
// Days: each loaded export is a "day" (meta, flights, chunks, its own selection texture). "Play the next day" plays on
// into the next export of the same region, preloading it before the end and keeping the previous day loaded for one
// trail length, so trails run across the join; it stops at the last day available.
// Clicking a trail selects its flight (pick.js finds it on the CPU): its whole path is drawn on a 2D canvas between the
// map and the labels, other traffic dims, and a card (card.js has its words) says what it is.

import { findFlight, flightKey, partKey } from "./link.js";
import { airportPages, altText, continuations, ending, farEnd, flightInfo, localDay, otherParts, seenText, timeText } from "./card.js";
import { ALT_STEP, ALT_TOP, band, bandParam, bandText, parseBand } from "./band.js";
import { candidates, clears, fitPath, flightPath, isCurrent, needsEnds, positionAt } from "./pick.js";
import { capacity, REF_WLU, WEIGHT_STEPS, weights } from "./capacity.js";
import { CLIMB_RGB, climbRgb, climbs, directionRgb, MIXED_RGB, WHEEL } from "./motion.js";
import { dayPath, pathFor, routeName, split, sectionDays } from "./route.js";
import { evBox, evCounts, evEnd, evEvents, evRows, evStart, evWindow, tallyText, OUTCOMES } from "./events.js";
import { crossed, labelText, marks, momentsFor, showing } from "./guide.js";
import { divBox, divClusters, divCounts, divEnd, divFlights, divGroups, divRows, divStart } from "./diversions.js";

// Display's Colour; the shaders' u_mode is the index. Capacity is the single colour with each trail's weight scaled by
// what the aircraft can carry (u_weigh). Direction is only in the menu when the address has ?colour=direction.
const COLOURS = ["single", "altitude", "climb", "direction", "capacity"];
const TRAIL_S = 15 * 60;
const FADE = 2.0;
const CAPACITY_DIM = 0.55;  // the Capacity colour's exposure is scaled by this, so a 747 and a 777 don't both reach white
const EXPOSURE = 0.6;   // render_movie.py's default, tuned at 960 px wide
const BASE_DIM = 0.3;   // other traffic when a filter is active
const HL_GAIN = 3;      // extra exposure for selected flights (as render_movie.py's themed holders)
const MAX_ZOOM = 64;
const SEL_W = 4096;     // width of the selection texture
const NO_FLIGHT = 0xffffffff;
const ALT_MAX_KFT = 45;  // top of the altitude lookup texture
const MAP_COLOURS = {
  coast: [0.16, 0.2, 0.18], states: [0.11, 0.13, 0.12], runways: [0.45, 0.45, 0.45], runways_all: [0.32, 0.32, 0.32],
};
const RUNWAY_MODES = ["off", "major", "all"];  // the Runways menu: none, the busiest airports' (zoomed in), every one
const GRID_PX = 70;     // the finest grid step whose crosses are at least this far apart (CSS px) is drawn
const CROSS_PX = 4;     // half the size of a grid cross
const RUNWAY_ZOOM = 6;  // runways fade in from half this zoom to it
const LABEL_ZOOM = 3;   // likewise the airport codes
const LABEL_PX = 12;    // CSS pixels
const CLICK_PX = 6;      // a press that moves less than this is a click
const CLICK_MS = 250;   // how long a click waits, in case a second one makes it a double-click
const DOUBLE_MS = 1000;  // clicks closer than this may be one double-click (systems allow about half a second)
const PICK_PX = { mouse: 12, touch: 20 };  // how far from a trail a click still finds it (CSS px)
const HOVER_MS = 100;   // how often the flight under the mouse is looked up, at most
const PATH_COLOUR = "#7cc7ff";
const PRELOAD_S = 3 * 3600;  // "next day" at the end: start loading the next day this long (in data time) before the end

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
const labelCanvas = $("labels");
const lctx = labelCanvas.getContext("2d");
const pathCanvas = $("path");
const pctx = pathCanvas.getContext("2d");
const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, preserveDrawingBuffer: false });

const state = {
  // meta and flights are the current day's; days holds every loaded day (previous, current, next) in time order
  dates: "text",  // "text" (Fri, 20 Nov 2026; 2:35 PM) or "iso" (2026-11-20; 14:35)
  meta: null, flights: null, day: null, days: [], names: [], T: 0, playing: false, speed: 1800,
  center: [0, 0], zoom: 1, fit: 1, filterActive: false, others: "dim", colour: "single", end: "loop",
  basemap: null, coast: true, runways: "major", grid: false,
  // the clicked flight: {day, row, path, have, matches (all the click found), at (where, in metres), view ("flight" or "others")};
  // and one pointed at in the card's list: {day, row, path, have}
  sel: null, preview: null,
  // on a diversions page (/diversions/...): {day (the export's name), airport ("" for all of the day's), possible}
  div: null,
  // on an events page (/events/...): {day, code ("" for all of the day's events)}
  ev: null,
  guide: true,  // on an events page, pause at each key moment (?guide=0: plain playback, labels still shown)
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
layout(location = 5) in vec4 a_motion;   // of the segment ending here: direction (east, north), climb (-1, 0, 1)
uniform vec4 u_quant;    // x0, y0, width, height of the quantisation box, metres
uniform vec2 u_center;   // metres
uniform vec2 u_scale;    // clip units per metre
uniform float u_t0;      // chunk start, seconds after the export's start
uniform bool u_filter;
uniform bool u_byFlight;  // a filter on flights (route, airline, ...): the lookup texture says which; else all of them
uniform highp usampler2D u_sel;
out float v_t;
out float v_alt;
flat out float v_sel;
uniform bool u_weigh;    // scale by the flight's capacity
flat out float v_weight;
flat out vec3 v_motion;  // flat takes a segment's last vertex, the one that has its values
void main() {
  v_motion = a_motion.xyz;
  v_weight = 1.0;
  if (u_weigh && a_flight != 0xffffffffu) {
    v_weight = float(texelFetch(u_sel, ivec2(int(a_flight % ${SEL_W}u), int(a_flight / ${SEL_W}u)), 0).g) / ${WEIGHT_STEPS}.0;
  }
  v_alt = a_alt * 0.2;  // thousands of feet
  vec2 m = u_quant.xy + vec2(a_x, a_y) * u_quant.zw;
  gl_Position = vec4((m - u_center) * u_scale, 0.0, 1.0);
  v_t = u_t0 + a_t;
  v_sel = 0.0;
  if (u_filter && !u_byFlight) {
    v_sel = 1.0;
  } else if (u_filter && a_flight != 0xffffffffu) {
    v_sel = float(texelFetch(u_sel, ivec2(int(a_flight % ${SEL_W}u), int(a_flight / ${SEL_W}u)), 0).r);
  }
}`, `#version 300 es
precision highp float;
uniform float u_T;
uniform float u_trail;
uniform float u_fade;
uniform bool u_filter;
uniform vec2 u_band;     // the altitude band, thousands of feet (the whole range without one)
uniform bool u_only;     // draw only the selection, not the rest dimmed
uniform int u_mode;      // index into COLOURS
flat in vec3 v_motion;
flat in float v_weight;
in float v_t;
in float v_alt;
flat in float v_sel;
out vec4 o;
void main() {
  float age = u_T - v_t;
  // a selected flight counts only inside the band, at the altitude interpolated here, so trails clip at its edges
  bool sel = v_sel > 0.5 && v_alt >= u_band.x && v_alt <= u_band.y;
  if (age < 0.0 || age > u_trail || (u_only && !sel)) discard;
  float w = pow(1.0 - age / u_trail, u_fade) * v_weight;
  // B and A: what the colour comes from, weighted, for whatever gets one (selected flights, or everything with no filter)
  vec2 c = vec2(v_alt, 0.0);
  if (u_mode == 2) c = vec2(v_motion.z > 0.5, v_motion.z < -0.5);
  else if (u_mode == 3) c = v_motion.xy;
  if (sel) o = vec4(0.0, w, w * c);
  else o = vec4(w, 0.0, u_filter ? vec2(0.0) : w * c);
}`);

const glRgb = (c) => `vec3(${c.map((v) => (v / 255).toFixed(4)).join(", ")})`;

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
uniform int u_mode;
uniform bool u_filter;
uniform sampler2D u_alt;
out vec4 o;
vec3 lut(sampler2D t, float v) {
  float x = 1.0 - exp(-v * u_exposure);
  return texelFetch(t, ivec2(min(int(x * 255.0), 255), 0), 0).rgb;
}
const vec3 WHEEL[6] = vec3[6](${WHEEL.map(glRgb).join(", ")});
// the colour for a weighted mean: altitude, shares climbing and descending, or direction (see the trails shader)
vec3 hue(vec2 m) {
  if (u_mode == 1) return texelFetch(u_alt, ivec2(clamp(int(m.x / ${ALT_MAX_KFT}.0 * 511.0), 0, 511), 0), 0).rgb;
  if (u_mode == 2) {
    return ${glRgb(CLIMB_RGB.up)} * m.x + ${glRgb(CLIMB_RGB.down)} * m.y
      + ${glRgb(CLIMB_RGB.level)} * max(0.0, 1.0 - m.x - m.y);
  }
  float len = length(m);
  if (len < 1e-4) return ${glRgb(MIXED_RGB)};
  float h = fract(atan(m.x, m.y) / 6.2831853 + 1.0) * 6.0;
  int k = int(h) % 6;
  return mix(${glRgb(MIXED_RGB)}, mix(WHEEL[k], WHEEL[(k + 1) % 6], fract(h)), min(len, 1.0));
}
// the colour for weighted sums b over weight w, at brightness from w
vec3 tint(vec2 b, float w, float gain) {
  if (w <= 0.0) return vec3(0.0);
  vec3 c = hue(b / w);
  float v = 1.0 - exp(-w * u_exposure * gain);
  // dim trails darken towards black; the brightest (busiest) pixels lift towards white, like the palettes' heads
  return mix(c * v, vec3(1.0), smoothstep(0.85, 1.0, v) * 0.6);
}
void main() {
  vec4 a = texelFetch(u_acc, ivec2(gl_FragCoord.xy), 0);
  if (u_mode == 0 || u_mode == 4) {
    o = vec4(max(lut(u_base, a.r) * u_dim, lut(u_hl, a.g * u_gain)), 1.0);
  } else if (!u_filter) {
    o = vec4(tint(a.ba, a.r, 2.0), 1.0);
  } else {
    o = vec4(max(lut(u_base, a.r) * u_dim, tint(a.ba, a.g, u_gain)), 1.0);
  }
}`);

const lines = program(`#version 300 es
layout(location = 0) in vec2 a_p;   // metres
uniform vec2 u_center;
uniform vec2 u_scale;
void main() {
  gl_Position = vec4((a_p - u_center) * u_scale, 0.0, 1.0);
  gl_PointSize = 1.0;  // all runways are also drawn as points, so a short one still marks a pixel zoomed out
}`, `#version 300 es
precision mediump float;
uniform vec3 u_colour;
out vec4 o;
void main() {
  o = vec4(u_colour, 1.0);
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

// the colour for an altitude in feet, [r, g, b], interpolated between FR24's bands
const FR24_RGB = FR24.map(([, c]) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)));
function altRgb(ft) {
  let k = FR24.findIndex(([a]) => a > ft) - 1;
  if (k < 0) k = FR24.length - 1;  // above the last band
  const next = Math.min(k + 1, FR24.length - 1);
  const f = next === k ? 0 : (ft - FR24[k][0]) / (FR24[next][0] - FR24[k][0]);
  return FR24_RGB[k].map((c, i) => Math.round(c + (FR24_RGB[next][i] - c) * f));
}

function altTexture() {
  const data = new Uint8Array(512 * 4);
  for (let i = 0; i < 512; i++) data.set([...altRgb((i / 511) * ALT_MAX_KFT * 1000), 255], i * 4);
  const t = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, t);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 512, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  return t;
}

const altLut = altTexture();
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

// per flight, whether the filter selects it and (once capacity.json is in) its weight by capacity
function uploadSelection(d) {
  const { selTex, mask, weight } = d;  // no mask until a filter is used
  const n = d.flights ? d.flights.n : 1;
  const rows = Math.max(1, Math.ceil(n / SEL_W));
  const data = new Uint8Array(2 * rows * SEL_W);
  for (let i = 0; i < n; i++) {
    data[2 * i] = mask ? mask[i] : 0;
    data[2 * i + 1] = weight ? weight[i] : WEIGHT_STEPS;
  }
  gl.bindTexture(gl.TEXTURE_2D, selTex);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RG8UI, SEL_W, rows, 0, gl.RG_INTEGER, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
}

function codes(s) {
  return s.toUpperCase().split(",").map((c) => c.trim()).filter(Boolean);
}

function indexSet(dict, list) {
  const pos = new Map(dict.map((c, i) => [c, i]));
  return new Set(list.map((c) => pos.get(c)).filter((i) => i !== undefined));
}

const FILTERS = ["route", "from", "into", "airline", "type"];

// The address: the path names the day, /<region>/<date> (/<region> alone: its latest day, / alone: the latest US day,
// which the path keeps saying until a day is picked, or a time or flight is written; routeName reads it); the query
// holds choices (filters, display, the selected flight); the hash the moment and the view, #<time>/<zoom>/<x>/<y>
// (either part may be left off). Every write keeps the parts it doesn't change.
function address(path, params, hash) {
  const q = params.toString();
  return path + (q ? "?" + q : "") + hash;
}
function writeQuery(params, path = location.pathname) {
  history.replaceState(null, "", address(path, params, location.hash));
  for (const a of document.querySelectorAll("#card .parts a")) a.href = partHref(a.pathname, a.dataset.flight);
}
// how a day change updates the path: push (a new history entry: picked by hand), replace (moved on by playback, or
// a link rewritten), keep (the path already says it: the first load, back and forward)
function writePath(name, how) {
  if (how === "keep") return;
  const params = new URLSearchParams(location.search);
  params.delete("data");  // the old form, ?data=<date>-<region>
  params.delete("flight");  // it belongs to the day being left
  history[how === "push" ? "pushState" : "replaceState"](null, "", address(dayPath(name, divPath(), section()), params, location.hash));
}

// Same rules as flights.select_flights: route is either direction; every field given must match. The altitude band
// (altBand) applies to each point of a trail, not to flights: the shader and pickAt test it.
function applyFilters() {
  const form = new FormData($("filters"));
  const f = Object.fromEntries([...form.entries()].map(([k, v]) => [k, v.trim()]));
  const params = new URLSearchParams(location.search);
  for (const k of FILTERS) f[k] ? params.set(k, f[k].toUpperCase()) : params.delete(k);
  altBand = showBand();
  altBand ? params.set("alt", bandParam(altBand)) : params.delete("alt");
  state.others = $("others").value;
  state.others === "hide" ? params.set("others", "hide") : params.delete("others");
  writeQuery(params);

  filterSpec = FILTERS.some((k) => f[k]) ? f : null;
  if (filterSpec && f.route && f.route.split("-").length !== 2) filterSpec = null;
  for (const d of state.days) selectFlights(d);
  showSelection();
}

let filterSpec = null;  // the flight fields, or null
let altBand = null;     // [low, high] feet (high Infinity for no ceiling), or null

// the band as the sliders have it, shown on their track and in the readout
function showBand() {
  const lo = Number($("alt-lo").value), hi = Number($("alt-hi").value);
  const track = $("alt-track");
  track.style.setProperty("--lo", `${(100 * lo) / ALT_TOP}%`);
  track.style.setProperty("--hi", `${(100 * hi) / ALT_TOP}%`);
  track.classList.toggle("lo-top", lo > ALT_TOP / 2);
  const b = band(lo, hi);
  $("alt-out").value = bandText(b);
  return b;
}

// a filter on flights that the current day can apply (it needs the day's flights table); a diversions or events page
// is one
const byFlight = () => !!((filterSpec || state.div || state.ev) && state.day && state.day.flights);
// other traffic not drawn at all: Other traffic set to Hidden while a filter is on
const hideOthers = () => state.filterActive && state.others === "hide";

function showSelection() {
  const d = state.day;
  state.filterActive = byFlight() || !!altBand;
  // a route needs both ends: outline the box until it has them
  const route = $("filters").elements.route;
  const bad = route.value.trim() !== "" && route.value.split("-").length !== 2;
  route.toggleAttribute("aria-invalid", bad);
  route.title = bad ? "A route is two airports, as in JFK-SFO" : "";
}

// the capacity table, fetched the first time the Capacity colour is chosen
let capTable = null, capAsked = false;
function weigh(d) {
  if (capTable && d.flights && !d.weight) d.weight = weights(capTable, d.flights);
}
async function loadCapacity() {
  if (capAsked) return;
  capAsked = true;
  try {
    capTable = await fetchJSON("/capacity.json");
  } catch (e) {
    console.warn("no capacities:", e.message || e);
    capAsked = false;
    return;
  }
  for (const d of state.days) {
    weigh(d);
    uploadSelection(d);
  }
  capacityKey();
}

// a day's selection texture from filterSpec (dictionaries differ between days, so each day has its own)
function selectFlights(d) {
  const fl = d.flights, f = filterSpec;
  if (state.div && fl) {  // a diversions page: its flights, whatever the filters say
    const mask = new Uint8Array(fl.n);
    for (const row of divRows(divFlights(d.div, d.name === state.div.day ? state.div.airport : "", state.div.possible))) {
      mask[row] = 1;
    }
    d.mask = mask;
    return uploadSelection(d);
  }
  if (state.ev && fl) {  // an events page: its flights and their onward flights
    const mask = new Uint8Array(fl.n);
    for (const row of evRows(d.ev, d.name === state.ev.day ? state.ev.code : "")) mask[row] = 1;
    d.mask = mask;
    return uploadSelection(d);
  }
  if (!f || !fl) return;
  const { origin, dest, airline, type } = fl.columns;
  const ap = fl.dicts.airports;
  let ra = null, rb = null;
  if (f.route) {
    const ends = f.route.split("-");
    ra = indexSet(ap, codes(ends[0]));
    rb = indexSet(ap, codes(ends[1]));
  }
  const fromSet = f.from ? indexSet(ap, codes(f.from)) : null;
  const intoSet = f.into ? indexSet(ap, codes(f.into)) : null;
  const alSet = f.airline ? indexSet(fl.dicts.airlines, codes(f.airline)) : null;
  const typeSet = f.type ? indexSet(fl.dicts.types, codes(f.type)) : null;
  const mask = new Uint8Array(fl.n);
  for (let i = 0; i < fl.n; i++) {
    const o = origin[i], d = dest[i];
    if (ra && !((ra.has(o) && rb.has(d)) || (rb.has(o) && ra.has(d)))) continue;
    if (fromSet && !fromSet.has(o)) continue;
    if (intoSet && !intoSet.has(d)) continue;
    if (alSet && !alSet.has(airline[i])) continue;
    if (typeSet && !typeSet.has(type[i])) continue;
    mask[i] = 1;
  }
  d.mask = mask;  // for clicks, which find only flights the filter lets through
  uploadSelection(d);
}

// ---------------------------------------------------------------- basemap

function lineLayer({ starts, xy }) {
  const N = xy.length / 2, L = starts.length;
  if (!N) return null;
  const vao = gl.createVertexArray();
  gl.bindVertexArray(vao);
  const vbo = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(xy), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const index = new Uint32Array(N + L);
  let k = 0;
  for (let l = 0; l < L; l++) {
    const b = l + 1 < L ? starts[l + 1] : N;
    for (let v = starts[l]; v < b; v++) index[k++] = v;
    index[k++] = 0xffffffff;
  }
  const ibo = gl.createBuffer();
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, index, gl.STATIC_DRAW);
  gl.bindVertexArray(null);
  return { vao, count: k, buffers: [vbo, ibo] };
}

async function loadBasemap(view) {
  if (state.basemap && state.basemap.view === view) return;
  if (state.basemap) {
    for (const l of Object.values(state.basemap.layers)) {
      if (!l) continue;
      gl.deleteVertexArray(l.vao);
      l.buffers.forEach((b) => gl.deleteBuffer(b));
    }
  }
  state.basemap = null;
  let bm;
  try {
    bm = JSON.parse(new TextDecoder().decode(await fetchGz(`/data/basemap-${view}.json.gz`)));
  } catch (e) {
    console.warn("no basemap:", e.message || e);
    return;
  }
  const layers = {};
  for (const [name, l] of Object.entries(bm.layers)) layers[name] = lineLayer(l);
  // busiest first, so the greedy label placement keeps them
  const airports = bm.airports.slice().sort((a, b) => a[3] - b[3]);
  state.basemap = { view, layers, airports, grid: bm.grid || [] };
  labelKey = "";
  // a departures-only event is framed on its airport, which comes from here
  if (state.ev && state.day && state.day.ev && !evBox(state.day.ev, state.ev.code)) frameDiversions();
}

// fade from 0 at half of z0 to 1 at z0
function fadeIn(z0) {
  return Math.min(1, Math.max(0, Math.log2(state.zoom / z0) + 1));
}

function drawBasemap(W, H, s) {
  const bm = state.basemap;
  if (!bm || (!state.coast && state.runways === "off")) return;
  gl.enable(gl.BLEND);
  gl.blendEquation(gl.MAX);
  gl.useProgram(lines.p);
  gl.uniform2f(lines.u.u_center, state.center[0], state.center[1]);
  gl.uniform2f(lines.u.u_scale, (2 * s) / W, (2 * s) / H);
  const coast = state.coast ? 1 : 0;
  // major runways fade in as you zoom; all runways show at every zoom (zoomed out, a speckle that marks the land),
  // with the major ones brightening over them as you zoom in
  const major = state.runways === "off" ? 0 : fadeIn(RUNWAY_ZOOM);
  const all = state.runways === "all" ? 1 : 0;
  for (const [name, f] of [["coast", coast], ["states", coast], ["runways_all", all], ["runways", major]]) {
    const l = bm.layers[name];
    if (!l || f <= 0) continue;
    const c = MAP_COLOURS[name];
    gl.uniform3f(lines.u.u_colour, c[0] * f, c[1] * f, c[2] * f);
    gl.bindVertexArray(l.vao);
    gl.drawElements(gl.LINE_STRIP, l.count, gl.UNSIGNED_INT, 0);
    if (name === "runways_all") gl.drawElements(gl.POINTS, l.count, gl.UNSIGNED_INT, 0);
  }
  gl.bindVertexArray(null);
  gl.blendEquation(gl.FUNC_ADD);
  gl.disable(gl.BLEND);
}

let labelKey = "";

// IATA codes beside their airports, busiest first; each tries right, left, above and below (basemap.draw_labels)
// and is skipped if all four collide. Redrawn only when the view changes.
function drawLabels() {
  const dpr = window.devicePixelRatio || 1;
  const W = canvas.width, H = canvas.height;
  const f = fadeIn(LABEL_ZOOM);
  const bm = state.basemap;
  const key = [W, H, state.center[0], state.center[1], state.zoom, state.runways, state.grid, !!bm].join();
  if (key === labelKey) return;
  labelKey = key;
  if (labelCanvas.width !== W || labelCanvas.height !== H) {
    labelCanvas.width = W;
    labelCanvas.height = H;
  }
  lctx.clearRect(0, 0, W, H);
  if (bm && state.grid) drawGrid(W, H);
  if (!bm || state.runways === "off" || f <= 0) return;
  const s = pxPerMetre();
  // once runways show, labels sit clear of a typical airfield (2.5 km from the airport's reference point)
  const size = Math.round(LABEL_PX * dpr), halo = Math.max(2, size / 6);
  const gap = Math.max(size / 2, Math.min(2500 * s * fadeIn(RUNWAY_ZOOM), 2.5 * size));
  lctx.font = `${size}px "B612 Mono", monospace`;
  lctx.textBaseline = "top";
  lctx.lineJoin = "round";
  lctx.lineWidth = halo * 2;
  lctx.strokeStyle = "#000";
  lctx.fillStyle = "#a1a1aa";
  lctx.globalAlpha = f;
  const dots = fadeIn(RUNWAY_ZOOM) < 1;
  const placed = [];
  for (const [code, x, y] of bm.airports) {
    const u = W / 2 + (x - state.center[0]) * s, v = H / 2 - (y - state.center[1]) * s;
    if (u < 0 || u >= W || v < 0 || v >= H) continue;
    const tw = lctx.measureText(code).width, th = size * 0.8;
    for (const [ox, oy] of [[gap, -th / 2], [-gap - tw, -th / 2], [-tw / 2, -gap - th], [-tw / 2, gap]]) {
      const box = [u + ox - halo, v + oy - halo, u + ox + tw + halo, v + oy + th + halo];
      if (placed.some((q) => !(box[2] <= q[0] || q[2] <= box[0] || box[3] <= q[1] || q[3] <= box[1]))) continue;
      lctx.strokeText(code, u + ox, v + oy - size * 0.1);
      lctx.fillText(code, u + ox, v + oy - size * 0.1);
      placed.push(box);
      if (dots) {
        lctx.globalAlpha = f * (1 - fadeIn(RUNWAY_ZOOM));
        lctx.fillRect(u - dpr, v - dpr, 2 * dpr, 2 * dpr);
        lctx.globalAlpha = f;
      }
      break;
    }
  }
}

// Whole-degree intersections as small crosses, a fixed size on screen: the finest of 1, 5 and 10 degrees whose
// crosses are at least GRID_PX apart (a degree of latitude is about 111 km anywhere). Each arm runs along the
// parallel or meridian through the point (the export gives their directions), not square to the screen, since
// the equal-area projections turn the graticule away from the centre.
function drawGrid(W, H) {
  const dpr = window.devicePixelRatio || 1;
  const s = pxPerMetre();
  const step = [1, 5, 10].find((k) => k * 111e3 * s >= GRID_PX * dpr);
  if (!step) return;
  const g = state.basemap.grid, r = CROSS_PX * dpr, rad = Math.PI / 1800;
  lctx.save();
  lctx.globalAlpha = 1;
  lctx.strokeStyle = "#323835";
  lctx.lineWidth = Math.max(1, dpr);
  lctx.beginPath();
  for (let i = 0; i < g.length; i += 5) {
    if (g[i + 2] < step) continue;
    const u = W / 2 + (g[i] - state.center[0]) * s, v = H / 2 - (g[i + 1] - state.center[1]) * s;
    if (u < -r || u > W + r || v < -r || v > H + r) continue;
    for (const a of [g[i + 3] * rad, g[i + 4] * rad]) {
      const du = r * Math.cos(a), dv = -r * Math.sin(a);   // screen y runs down
      lctx.moveTo(u - du, v - dv);
      lctx.lineTo(u + du, v + dv);
    }
  }
  lctx.stroke();
  lctx.restore();
}

document.fonts.load(`${LABEL_PX}px "B612 Mono"`).then(() => (labelKey = ""));

// ---------------------------------------------------------------- data

async function fetchJSON(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}

async function fetchGz(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  const buf = await r.arrayBuffer();
  // a host that labels .gz files Content-Encoding: gzip has the browser unzip them already: only gunzip if the
  // gzip signature is still there
  const b = new Uint8Array(buf, 0, Math.min(2, buf.byteLength));
  if (b[0] !== 0x1f || b[1] !== 0x8b) return buf;
  const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).arrayBuffer();
}

function uploadChunk(meta, info, buf) {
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

  // kept on the CPU too, for counting the aircraft in view (planesInView) and finding flights (pick.js)
  const cpu = {
    legStart, legFlight, x: new Uint16Array(buf, 8 * L, N), y: new Uint16Array(buf, 8 * L + 2 * N, N),
    t: new Int16Array(buf, 8 * L + 4 * N, N), alt: new Uint8Array(buf, 8 * L + 6 * N, N),
  };

  // direction and climb of the segment ending at each vertex, as signed bytes
  const motion = new Int8Array(4 * N);
  const qw = meta.quant[2] - meta.quant[0], qh = meta.quant[3] - meta.quant[1];
  // flight per vertex, from flight per leg
  const flight = new Uint32Array(N);
  const index = new Uint32Array(N + L);
  let k = 0;
  for (let l = 0; l < L; l++) {
    const a = legStart[l], b = l + 1 < L ? legStart[l + 1] : N;
    flight.fill(legFlight[l] < 0 ? NO_FLIGHT : legFlight[l], a, b);
    const climb = climbs(cpu.t, cpu.alt, a, b, 200);
    for (let v = a; v < b; v++) {
      index[k++] = v;
      if (v === a) continue;
      const dx = (cpu.x[v] - cpu.x[v - 1]) * qw, dy = (cpu.y[v] - cpu.y[v - 1]) * qh;
      const len = Math.hypot(dx, dy) || 1;
      motion[4 * v] = Math.round((127 * dx) / len);
      motion[4 * v + 1] = Math.round((127 * dy) / len);
      motion[4 * v + 2] = 127 * climb[v - a];
    }
    index[k++] = 0xffffffff;  // primitive restart: WebGL2 always restarts strips on the maximum index
  }
  const fbuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, fbuf);
  gl.bufferData(gl.ARRAY_BUFFER, flight, gl.STATIC_DRAW);
  gl.enableVertexAttribArray(3);
  gl.vertexAttribIPointer(3, 1, gl.UNSIGNED_INT, 0, 0);
  const mbuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, mbuf);
  gl.bufferData(gl.ARRAY_BUFFER, motion, gl.STATIC_DRAW);
  gl.enableVertexAttribArray(5);
  gl.vertexAttribPointer(5, 4, gl.BYTE, true, 0, 0);

  const ibo = gl.createBuffer();
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, index, gl.STATIC_DRAW);
  gl.bindVertexArray(null);
  return { t0: info.t0 - meta.start, vao, count: k, buffers: [vbo, fbuf, mbuf, ibo], cpu };
}

function dropDay(d) {
  d.dropped = true;
  if (d.pending) return;  // a preload placeholder: its loadDay drops the real day when it resolves
  forgetDay(d);
  for (const c of d.chunks) {
    if (!c) continue;
    gl.deleteVertexArray(c.vao);
    c.buffers.forEach((b) => gl.deleteBuffer(b));
  }
  d.chunks = [];
  gl.deleteTexture(d.selTex);
}

// Load one export: meta and flights first (resolves once they are in), then its chunks in the background, nearest
// to time T (seconds after the day's start) first. quiet: no progress in the status line (preloading).
async function loadDay(name, T, quiet) {
  const d = { name, meta: null, flights: null, chunks: [], selTex: gl.createTexture(), dropped: false,
    have: 0, settled: false,  // chunks in so far (and one more for ends); whether loading is over
    ends: null };  // its flights' paths before and after the day, once a selected one needs them (loadEnds)
  uploadSelection(d);
  const base = `/data/${name}/`;
  const meta = await fetchJSON(base + "meta.json", { cache: "no-cache" });  // changes when a partial day is completed
  const flights = meta.flights ? await fetchJSON(base + meta.flights) : null;
  // on a diversions page, the day's diversions (none: an export without them, or a failed fetch)
  const div = state.div && meta.diversions ? await fetchJSON(base + meta.diversions).catch(() => null) : null;
  // on an events page, the day's events
  const ev = state.ev && meta.events ? await fetchJSON(base + meta.events).catch(() => null) : null;
  if (d.dropped) return d;
  if (typeof T === "function") T = T(meta, div, ev);  // a time that needs the export's clock (a link's ?t=)
  d.T = T;
  Object.assign(d, { meta, flights, div, ev, chunks: new Array(meta.chunks.length).fill(null) });
  weigh(d);
  uploadSelection(d);
  selectFlights(d);
  const order = meta.chunks.map((c, i) => i)
    .sort((a, b) => Math.abs(meta.chunks[a].t0 - meta.start - T) - Math.abs(meta.chunks[b].t0 - meta.start - T));
  let done = 0;
  const queue = order.slice();
  const worker = async () => {
    while (queue.length && !d.dropped) {
      const i = queue.shift();
      const buf = await fetchGz(base + meta.chunks[i].file);
      if (d.dropped) return;
      d.chunks[i] = uploadChunk(meta, meta.chunks[i], buf);
      done++;
      d.have = done;
      openFlight(d);
      if (!quiet && d === state.day) $("status").textContent = done < order.length ? `Loading ${done}/${order.length}` : "";
    }
  };
  d.loaded = Promise.all([worker(), worker(), worker()]).catch((e) => console.warn(name, e))
    .then(() => {
      d.settled = true;
      openFlight(d);
      if (state.sel && state.sel.day === d) writeFlight();  // a repeated callsign's name had to wait for this
    });
  return d;
}

// The parts of a day's flight paths before its start and after its end, fetched once, when a selected path stops near there.
// Only flightPath reads them. Without them (an older export, or a failed fetch) the path stops where the day does.
async function loadEnds(d) {
  if (!d.settled || d.askedEnds || d.dropped || !d.meta.ends) return;
  d.askedEnds = true;
  try {
    const { file, runs: R, vertices: N } = d.meta.ends;
    const buf = await fetchGz(`/data/${d.name}/${file}`);
    d.ends = { t0: 0, cpu: {
      legStart: new Uint32Array(buf, 0, R), legFlight: new Int32Array(buf, 4 * R, R),
      x: new Uint16Array(buf, 8 * R, N), y: new Uint16Array(buf, 8 * R + 2 * N, N),
      t: new Int32Array(buf, 8 * R + 4 * N, N), alt: new Uint8Array(buf, 8 * R + 8 * N, N),
    } };
    d.have++;  // so the path is gathered again
  } catch (e) {
    console.warn(d.name, e);
  }
}

// make d the current day, keeping the overlays and URL in step
function setCurrent(d, how = "replace") {
  if (state.div && state.div.day !== d.name) Object.assign(state.div, { day: d.name, airport: "" });
  if (state.ev && state.ev.day !== d.name) Object.assign(state.ev, { day: d.name, code: "" });
  state.day = d;
  state.meta = d.meta;
  state.flights = d.flights;
  showDay(d.name);
  writePath(d.name, how);
  fillDatalists();
  showSelection();
  showDiversions();
  showEvents();
  loadBasemap(d.meta.view || "us");
}

// ---------------------------------------------------------------- day menus: exports are named <date>-<region>

// regions.json (the file the scripts read), in menu order: name, and an optional short name for the region menu
let REGIONS = {};

// as the region menu and the card name it
function shortLabel(r) {
  return (REGIONS[r] && REGIONS[r].short) || regionLabel(r);
}

function regionLabel(r) {
  return (REGIONS[r] && REGIONS[r].name) || r;
}

// a day as the Dates setting writes it; text: true always writes it out (screen readers)
function dateLabel(date, style = "long", text = false) {
  if (state.dates === "iso" && !text) return date;
  return new Date(date + "T12:00:00Z").toLocaleDateString("en-GB", {
    timeZone: "UTC", weekday: style === "long" ? "short" : undefined, day: "numeric", month: "short", year: "numeric",
  });
}

function fillMenus() {
  const order = Object.keys(REGIONS);
  const rank = (r) => (order.includes(r) ? order.indexOf(r) : order.length);
  const regions = [...new Set(state.names.map((n) => split(n)[1]))].sort((a, b) => rank(a) - rank(b));
  $("region").innerHTML = regions.map((r) => `<option value="${r}">${shortLabel(r)}</option>`).join("");
}

const DATE_TITLE = "Day (local time, from 03:00)";

// " · to 7:00 PM": where a partial day's data stops (00:00 UTC), in the clock's style (ISO: always UTC)
function partialNote(meta) {
  return ` · to ${timeText(meta.end * 1000, meta.tz, state.dates)}`;
}

// the day button, its neighbours and the grid of days for name's region, and the page title
function showDay(name) {
  const [date, region] = split(name);
  if ($("region").value !== region) $("region").value = region;
  const dates = regionDates(region), i = dates.indexOf(date);
  const meta = state.day && state.day.name === name ? state.day.meta : null;
  $("date").textContent = dateLabel(date) + (meta && meta.partial ? partialNote(meta) : "");
  $("date").title = meta && meta.partial ? `${DATE_TITLE}; the rest of this day appears after adsb.lol's next ` +
    "daily release (usually a few hours after midnight UTC)" : DATE_TITLE;
  $("prev-day").disabled = i <= 0;
  $("next-day").disabled = i < 0 || i >= dates.length - 1;
  buildDays(dates, date);
  document.title = `patterns.husk.org/${section() || "flights"} - ${regionLabel(region)}, ${dateLabel(date, "short")}`;
}

const regionDates = (region) => state.names.filter((n) => split(n)[1] === region).map((n) => split(n)[0]).sort();
const MONTH = (d) => d.toLocaleDateString("en-GB", { timeZone: "UTC", month: "short" });
const iso = (d) => d.toISOString().slice(0, 10);

// The day picker: whole weeks, Monday first, from the week of the first export to the week of the last; days
// with no export are disabled. The first cell and each 1st of the month carry the month's name.
function buildDays(dates, current) {
  const have = new Set(dates), day = 864e5;
  const first = new Date(dates[0] + "T00:00:00Z"), last = new Date(dates[dates.length - 1] + "T00:00:00Z");
  const start = new Date(first - ((first.getUTCDay() + 6) % 7) * day);
  const end = new Date(+last + (6 - ((last.getUTCDay() + 6) % 7)) * day);
  const cells = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].map((d) => `<span class="dow">${d}</span>`);
  for (let t = +start; t <= +end; t += day) {
    const d = new Date(t), key = iso(d), n = d.getUTCDate();
    const month = t === +start || n === 1 ? `<small>${MONTH(d)}</small>` : "";
    const attrs = have.has(key) ? `data-date="${key}"` : "disabled";
    const sel = key === current ? ` aria-current="date"` : "";
    cells.push(`<button type="button" ${attrs}${sel} tabindex="${key === current ? 0 : -1}" ` +
      `aria-label="${dateLabel(key, "long", true)}">${month}${n}</button>`);
  }
  $("days-grid").innerHTML = cells.join("");
  // "November – December 2026", or with both years if the span crosses one
  const label = (d, year) => d.toLocaleDateString("en-GB", { timeZone: "UTC", month: "long", year: year ? "numeric" : undefined });
  const sameYear = start.getUTCFullYear() === end.getUTCFullYear();
  $("days-caption").textContent = start.getUTCMonth() === end.getUTCMonth() && sameYear ? label(end, true)
    : `${label(start, !sameYear)} – ${label(end, true)}`;
}

function pickDay(date) {
  $("days").hidePopover();
  const name = `${date}-${$("region").value}`;
  if (name !== state.day.name) loadDataset(name, "push");
}

// the previous or next export of this region (also [ and ])
function stepDay(by) {
  const dates = regionDates($("region").value), i = dates.indexOf(split(state.day.name)[0]) + by;
  if (i >= 0 && i < dates.length) pickDay(dates[i]);
}
$("prev-day").addEventListener("click", () => stepDay(-1));
$("next-day").addEventListener("click", () => stepDay(1));

// open under the day button (popovers sit in the top layer, so place it by hand), with the current day focused
$("days").addEventListener("beforetoggle", (e) => {
  if (e.newState !== "open") return;
  const r = $("date").getBoundingClientRect(), pop = $("days");
  pop.style.top = `${r.bottom + 6}px`;
  pop.style.left = `${Math.max(6, Math.min(r.left, innerWidth - 270))}px`;
});
$("days").addEventListener("toggle", (e) => {
  if (e.newState === "open") $("days-grid").querySelector("[tabindex='0']")?.focus();
});
$("days-grid").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-date]");
  if (b) pickDay(b.dataset.date);
});
// arrows move a day or a week (only onto days with data), Enter or Space picks, Escape closes (the popover's own)
$("days-grid").addEventListener("keydown", (e) => {
  const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
  if (!step) return;
  e.preventDefault();
  const cells = [...$("days-grid").querySelectorAll("button")];
  const target = cells[cells.indexOf(document.activeElement) + step];
  if (target && !target.disabled) {
    cells.forEach((c) => (c.tabIndex = -1));
    target.tabIndex = 0;
    target.focus();
  }
});

$("region").addEventListener("change", (e) => {
  const date = split(state.day.name)[0];
  const names = state.names.filter((n) => split(n)[1] === e.target.value).sort();
  loadDataset(names.includes(`${date}-${e.target.value}`) ? `${date}-${e.target.value}` : names[names.length - 1], "push");
});

let loadToken = 0;

// ---------------------------------------------------------------- a time in the link: #1435 (or 14:35)
// Local clock time, as the on-screen clock shows it. The day runs from its start (03:00) to the same time next
// morning, so a time before the start is the next morning's. On the night the clocks go back, the repeated hour
// takes its first pass.
let linkTime = null;
// 1435 or 14:35 is local; a trailing Z (1935Z) makes it UTC, as the ISO clock shows it
function parseClock(t) {
  const m = /^(\d{1,2}):?(\d{2})(Z?)$/i.exec(t || "");
  return m && +m[1] < 24 && +m[2] < 60 ? { h: +m[1], m: +m[2], utc: !!m[3] } : null;
}
// the zone's offset from UTC at an instant, in ms
function tzOffset(ms, tz) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
    timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
    hour: "numeric", minute: "numeric", second: "numeric",
  }).formatToParts(ms).map((x) => [x.type, x.value]));
  return Date.UTC(+p.year, p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - ms;
}
// seconds after the export's start for clock time c on its day, or null outside it
function clockToT(meta, name, c) {
  const start = meta.start * 1000;
  if (c.utc) {  // the first instant at that UTC time from the day's start (a day is 23 to 25 hours, so at most one)
    const s = new Date(start);
    let at = Date.UTC(s.getUTCFullYear(), s.getUTCMonth(), s.getUTCDate(), c.h, c.m);
    if (at < start) at += 864e5;
    const T = (at - start) / 1000;
    return T <= meta.end - meta.start ? T : null;
  }
  const local = new Date(start + tzOffset(start, meta.tz));
  const startMin = local.getUTCHours() * 60 + local.getUTCMinutes();
  const [y, mo, d] = split(name)[0].split("-").map(Number);
  const wall = Date.UTC(y, mo - 1, d + (c.h * 60 + c.m < startMin ? 1 : 0), c.h, c.m);
  const guess = wall - tzOffset(wall, meta.tz);
  const utc = wall - tzOffset(guess, meta.tz);
  const T = (utc - start) / 1000;
  return T >= 0 && T <= meta.end - meta.start ? T : null;
}

async function loadDataset(name, how = "keep") {
  const token = ++loadToken;
  // another date of the same region keeps the view; a new region starts zoomed out (or at the link's view)
  const sameRegion = state.day && split(state.day.name)[1] === split(name)[1];
  state.days.forEach(dropDay);
  state.days = [];
  wanted = how === "keep" ? linkedFlight() : null;
  $("status").textContent = `Loading ${name}…`;
  const at = linkTime;  // only the first day loaded takes the link's time
  linkTime = null;
  // a diversions page without a time in its link starts an hour before its first diversion
  const airport = () => (state.div && state.div.day === name ? state.div.airport : "");
  const divT = (meta, div) => {
    const t = divStart(div, airport(), state.div.possible);
    return t === null ? state.T : Math.max(0, t - meta.start);
  };
  // an events page starts a little before its event's (or the day's first event's) first symptom
  const evT = (meta, div, ev) => {
    const t = evStart(ev, state.ev.day === name ? state.ev.code : "");
    return t === null ? state.T : Math.max(0, t - meta.start);
  };
  const d = await loadDay(name, at ? (meta) => clockToT(meta, name, at) ?? state.T
    : state.div ? divT : state.ev ? evT : state.T);
  if (token !== loadToken) return dropDay(d);
  state.days = [d];
  state.T = Math.min(at || state.div || state.ev ? d.T : state.T, d.meta.end - d.meta.start);
  setCurrent(d, how);
  applyFilters();  // the form may hold filters from the URL
  fitView(!sameRegion);
  if ((state.div || state.ev) && !(hashPending && parseHash().view)) frameDiversions();
  if (hashPending) readHash();
  hashPending = false;
  noteView();
  await d.loaded;
}

// the export after name: same region, next date, if listed
function nextName(name) {
  const date = new Date(name.slice(0, 10) + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + 1);
  const next = date.toISOString().slice(0, 10) + name.slice(10);
  return state.names.includes(next) ? next : null;
}

// At day's end "next", every frame: preload the next day near the end, move onto it at the end (T carries over, so
// trails run on), drop the previous day once its trails have faded. Returns false if there is no next day.
function advanceDays() {
  const d = state.day, span = d.meta.end - d.meta.start;
  const name = nextName(d.name);
  let next = state.days[state.days.indexOf(d) + 1];
  if (name && !next && state.T > span - PRELOAD_S) {
    next = { name, pending: true };
    state.days.push(next);
    const token = loadToken;
    loadDay(name, 0, true).then((n) => {
      const i = state.days.indexOf(next);
      if (token !== loadToken || i < 0) return dropDay(n);
      state.days[i] = n;
    }).catch((e) => {
      console.warn(name, e);
      state.days = state.days.filter((x) => x !== next);
    });
  }
  if (state.T >= span) {
    if (!next) return false;
    if (next.pending) {  // not in yet: wait at the end
      state.T = span;
      $("status").textContent = `Loading ${name}…`;
      return true;
    }
    state.T -= next.meta.start - d.meta.start;
    setCurrent(next, "replace");
    $("status").textContent = "";
  }
  const i = state.days.indexOf(state.day);
  if (i > 0 && state.T > TRAIL_S) {
    state.days.slice(0, i).forEach(dropDay);
    state.days = state.days.slice(i);
  }
  return true;
}

function fillDatalists() {
  const fl = state.flights;
  $("airports").innerHTML = "";
  $("airlines").innerHTML = "";
  $("types").innerHTML = "";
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
  $("types").innerHTML = opts(top([fl.columns.type], fl.dicts.types));
}

// ---------------------------------------------------------------- view

function fitView(reset) {
  const [x0, y0, x1, y1] = state.meta.extent;
  state.fit = Math.min(canvas.width / (x1 - x0), canvas.height / (y1 - y0));  // pixels per metre at zoom 1
  if (reset) {
    state.center = [(x0 + x1) / 2, (y0 + y1) / 2];
    state.zoom = 1;
    noteView();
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

// the centre can go as far as the data does (the quantisation box, a margin round the view), so zooming to
// a route, or a link to what it showed, reaches planes beyond the view's edges
function clampCenter() {
  const [x0, y0, x1, y1] = state.meta.quant;
  state.center[0] = Math.min(Math.max(state.center[0], x0), x1);
  state.center[1] = Math.min(Math.max(state.center[1], y0), y1);
  noteView();
}

// The hash: #<time>/<zoom>/<x>/<y>. The time (1435 local, or 1935Z UTC with ISO dates, as the clock shows it) is
// written while paused and left off while playing, so a link opens paused at that moment. The view: x and y the
// centre in km in the region's projection (every day of a region shares it), left off zoomed right out.
let hashPending = true;  // the next day loaded takes the view from the link (the first load, back and forward)
let hashTimer = 0;
function noteView() {
  clearTimeout(hashTimer);
  hashTimer = setTimeout(writeHash, 300);
}
function writeHash() {
  // the address holds a view not read yet, or a flight that will set the time: leave it
  if (!state.meta || hashPending || (wanted && !wanted.time)) return;
  const [x0, y0, x1, y1] = state.meta.extent;
  const home = state.zoom === 1 && state.center[0] === (x0 + x1) / 2 && state.center[1] === (y0 + y1) / 2;
  const parts = [];
  const paused = !state.playing && !autoplay;  // autoplay: still loading, about to play
  if (paused) parts.push(hashTime());
  if (!home) parts.push(state.zoom.toFixed(2), (state.center[0] / 1000).toFixed(2), (state.center[1] / 1000).toFixed(2));
  const h = parts.length ? "#" + parts.join("/") : "";
  const flight = !!state.sel && new URLSearchParams(location.search).has("flight");
  const path = pathFor(location.pathname, state.day.name, paused || flight, divPath(), section());
  if (h !== location.hash || path !== location.pathname) history.replaceState(null, "", path + location.search + h);
}
// the current time as the clock shows it, to the minute; the very end of a day is written as a minute before it,
// since its clock time (03:00) is also the day's start
function hashTime() {
  const m = state.meta;
  const at = new Date((m.start + Math.min(state.T, m.end - m.start - 60)) * 1000);
  if (state.dates === "iso") return at.toISOString().slice(11, 16).replace(":", "") + "Z";
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone: m.tz, hour: "2-digit", minute: "2-digit",
    hourCycle: "h23" }).formatToParts(at).map((x) => [x.type, x.value]));
  return p.hour + p.minute;
}
// {time, view} from the hash: one part is a time, three a view, four both
function parseHash() {
  const parts = location.hash.slice(1).split("/").filter(Boolean);
  const num = (s) => /^-?\d+(\.\d+)?$/.test(s);
  const out = { time: null, view: null };
  if (parts.length === 1 || parts.length === 4) out.time = parseClock(parts.shift());
  if (parts.length === 3 && parts.every(num)) out.view = parts.map(Number);
  return out;
}
function readHash() {
  const v = parseHash().view;
  if (!v || !state.meta) return;
  state.zoom = Math.min(MAX_ZOOM, Math.max(1, v[0]));
  state.center = [v[1] * 1000, v[2] * 1000];
  clampCenter();
}
// an edited hash: go to its view, and to its time (paused there)
window.addEventListener("hashchange", () => {
  readHash();
  const t = parseHash().time;
  const T = t && state.meta ? clockToT(state.meta, state.day.name, t) : null;
  if (T !== null) {
    state.T = T;
    setPlaying(false);
  }
});
// back and forward between days: the address names the day, its hash the moment and view
window.addEventListener("popstate", () => {
  if (!state.day) return;
  const { name, diversions, events } = routeName(state.names, location);
  // into or out of the diversions or events pages
  if ((diversions !== undefined) !== !!state.div || (events !== undefined) !== !!state.ev) return location.reload();
  if (state.div && name === state.day.name && diversions !== state.div.airport) {
    return setDivAirport(diversions, "keep");
  }
  if (state.ev && name === state.day.name && events !== state.ev.code) return setEvCode(events, "keep");
  if (!name || name === state.day.name) return;
  if (state.div) state.div.day = name;
  if (state.div) state.div.airport = diversions;
  if (state.ev) Object.assign(state.ev, { day: name, code: events });
  const at = parseHash().time;
  linkTime = at;
  hashPending = true;
  if (at) setPlaying(false);
  loadDataset(name, "keep");
});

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

// one pointer pans; two (touch) pinch-zoom about their midpoint and pan with it
const pointers = new Map();
let moved = 0;
let pinched = false;  // a second finger was down at some point since the first

function pinch() {
  const [a, b] = [...pointers.values()];
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, d: Math.hypot(a.x - b.x, a.y - b.y) };
}

canvas.addEventListener("pointerdown", (e) => {
  if (!pointers.size) {
    moved = 0;
    pinched = false;
  } else {
    pinched = true;
  }
  pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
  canvas.setPointerCapture(e.pointerId);
  canvas.classList.add("dragging");
});
canvas.addEventListener("pointermove", (e) => {
  const p = pointers.get(e.pointerId);
  if (!p || !state.meta) return;
  const before = pointers.size === 2 ? pinch() : null;
  const dx = e.offsetX - p.x, dy = e.offsetY - p.y;
  p.x = e.offsetX;
  p.y = e.offsetY;
  moved += Math.abs(dx) + Math.abs(dy);
  if (before) {
    const after = pinch();
    const anchor = screenToWorld(before.x, before.y);
    if (before.d > 0) state.zoom = Math.min(MAX_ZOOM, Math.max(1, state.zoom * after.d / before.d));
    const now = screenToWorld(after.x, after.y);
    state.center[0] += anchor[0] - now[0];
    state.center[1] += anchor[1] - now[1];
  } else if (pointers.size === 1) {
    const dpr = window.devicePixelRatio || 1;
    const s = pxPerMetre();
    state.center[0] -= (dx * dpr) / s;
    state.center[1] += (dy * dpr) / s;
  }
  clampCenter();
});
function pointerEnd(e) {
  if (!pointers.delete(e.pointerId) || pointers.size) return;
  canvas.classList.remove("dragging");
  if (e.type !== "pointerup" || pinched || moved >= CLICK_PX) return;
  if (ui.classList.contains("hidden")) setHidden(false);  // a tap brings hidden controls back
  else if (e.button === 0) clickMap(e.offsetX, e.offsetY, e.pointerType);
}
canvas.addEventListener("pointerup", pointerEnd);
canvas.addEventListener("pointercancel", pointerEnd);
canvas.addEventListener("dblclick", () => {
  undoClicks();
  if (state.meta) fitView(true);
});

// ---------------------------------------------------------------- the selected flight

// the current time in day d's own clock
function dayT(d) {
  return state.T - (d.meta.start - state.meta.start);
}

// flights whose trail passes near a point on screen, best first, in every loaded day; only the filter's, if one is on
function pickAt(sx, sy, radiusPx) {
  const mPerPx = (window.devicePixelRatio || 1) / pxPerMetre();
  const at = screenToWorld(sx, sy);
  return state.days.filter((d) => d.meta && d.flights).flatMap((d) => candidates(d, dayT(d), at, {
    mPerPx, radiusPx, trail: TRAIL_S, accept: byFlight() ? (row) => d.mask[row] === 1 : undefined, band: altBand,
  })).sort((a, b) => a.score - b.score);
}

// A click waits CLICK_MS before it selects, since a double-click zooms out. What it found, and the moment, are fixed
// at the click: playback stops at once on a hit, as the wait is minutes of flying at full speed. A double-click can
// be slower than the wait, so it puts back what was there before its first click (undoClicks).
let click = null;    // waiting to select: {matches, timer}
let before = null;   // as things were at the first of a run of clicks: {sel, playing, autoplay, at (the last click)}
function clickMap(sx, sy, pointerType) {
  if (!state.meta) return;
  const now = performance.now();
  if (!before || now - before.at > DOUBLE_MS) before = { sel: state.sel, playing: state.playing, autoplay };
  before.at = now;
  if (click) clearTimeout(click.timer);
  const matches = pickAt(sx, sy, PICK_PX[pointerType] || PICK_PX.mouse);
  // a second click on the selected flight clears it, and, like a click on nothing, leaves playback alone
  const at = screenToWorld(sx, sy), { sel } = state;
  const clear = clears(matches, sel, !!sel && Math.hypot(at[0] - sel.at[0], at[1] - sel.at[1]) * pxPerMetre() <
    CLICK_PX * (window.devicePixelRatio || 1));
  if (matches.length && !clear) setPlaying(false);
  const c = click = { matches, timer: 0 };
  c.timer = setTimeout(() => {
    click = null;
    // forgetDay may have taken some out
    c.matches.length && !clear ? select(c.matches[0], c.matches, at) : clearSelection();
  }, CLICK_MS);
}

function undoClicks() {
  if (click) clearTimeout(click.timer);
  click = null;
  if (!before) return;
  const { sel, playing, autoplay: auto } = before;
  before = null;
  if (state.sel !== sel) {
    clearSelection();
    if (sel && !sel.day.dropped) state.sel = sel;
    writeFlight();
    showCard();
  }
  if (playing !== state.playing) setPlaying(playing);
  autoplay = auto;
}

// Other traffic is dimmed for a filter, and for a clicked flight while it is in the air or its trail still shows:
// after that (or before) the path and card stay, but the rest of the sky comes back. While the day loads, when the
// path ends isn't known yet; while the card's list previews a path, the dimming helps it show.
function dimOthers() {
  const { sel, preview, filterActive } = state;
  return filterActive || !!preview || (!!sel && (!sel.day.settled || isCurrent(sel.path, dayT(sel.day), TRAIL_S)));
}

const held = ({ day, row }) => ({ day, row, path: flightPath(day, row), have: day.have });

function select(match, matches, at) {
  guideSel = false;
  state.sel = { ...held(match), matches, at, view: "flight" };
  state.preview = null;
  wanted = null;
  writeFlight();
  showCard();
}

function clearSelection() {
  state.sel = state.preview = wanted = null;
  writeFlight();
  showCard();
}

// ---- the selected flight in the address (link.js has its form): ?flight=VIR19Z

let wanted = null;  // a link's flight, until it is selected: {key, time, view (whether the hash had each)}

function linkedFlight() {
  const key = new URLSearchParams(location.search).get("flight"), { time, view } = parseHash();
  return key && { key, time: !!time, view: !!view };
}

function writeFlight() {
  const { sel } = state, params = new URLSearchParams(location.search);
  const key = sel && sel.day === state.day ? flightKey(sel.day, sel.row) : null;
  if (key === params.get("flight")) return;
  key ? params.set("flight", key) : params.delete("flight");
  writeQuery(params, key ? pathFor(location.pathname, sel.day.name, true, divPath(), section()) : location.pathname);
}

// As the linked day arrives: select the link's flight once it is certain which it is. A link with no time goes to the
// middle of the flight, once all of it is in, and one with no view either shows the whole path.
async function openFlight(d) {
  if (!wanted || d !== state.day || d.dropped) return;
  const { key, time, view } = wanted, row = findFlight(d, key);
  if (row === undefined || (!d.settled && (row === null || !time))) return;
  if (row === null) {
    clearSelection();
    noteView();
    $("status").textContent = `No flight ${key} on this day`;
    return;
  }
  const match = { day: d, row }, playing = state.playing;
  select(match, [match], [Infinity, Infinity]);  // it wasn't clicked anywhere
  if (playing) return noteView();  // started while the day loaded: leave the time and view alone
  setPlaying(false);
  if (time) return;
  const { sel } = state;
  if (needsEnds(sel.path, d.meta.end - d.meta.start)) {  // the rest of the path, before and after the day, counts too
    await loadEnds(d);
    if (state.sel !== sel || state.playing) return;
    Object.assign(sel, held(sel));
  }
  const { path } = sel;
  state.T = Math.min(Math.max((path.start + path.end) / 2, 0), d.meta.end - d.meta.start);
  if (!view) zoomToRoute();
}

// a day is going: rows of its flights table mean nothing in another
function forgetDay(d) {
  if (click) {
    click.matches = click.matches.filter((m) => m.day !== d);
    if (!click.matches.length) {
      clearTimeout(click.timer);
      click = null;
    }
  }
  if (state.preview && state.preview.day === d) state.preview = null;
  if (!state.sel) return;
  if (state.sel.day === d) {
    state.sel = state.preview = null;  // not clearSelection: the address may be another day's already (Back)
    return showCard();
  }
  state.sel.matches = state.sel.matches.filter((m) => m.day !== d);
  showCard();
}

// ---- zoom to its route: the whole path, in whichever is roomier of the space left of the card and above it

function zoomToRoute() {
  const gap = 24, W = innerWidth, H = innerHeight, dpr = window.devicePixelRatio || 1;
  const card = $("card").getBoundingClientRect(), top = $("play").closest(".bar").getBoundingClientRect().bottom + gap;
  const v = fitPath(state.sel.path, [W, H], [[gap, top, card.left - gap, H - 60], [gap, top, W - gap, card.top - gap]],
    state.fit / dpr, MAX_ZOOM);
  state.zoom = v.zoom;
  state.center = v.center;
  clampCenter();
}

// ---- the callsign of what a click would select, beside the mouse

let mouse = null;  // over the map with no button down: {x, y}
let hover = { at: -Infinity, key: "" };
function trackMouse(e) {
  mouse = e.pointerType === "mouse" && e.type !== "pointerleave" && !e.buttons ? { x: e.offsetX, y: e.offsetY } : null;
}
for (const ev of ["pointermove", "pointerdown", "pointerup", "pointerleave"]) canvas.addEventListener(ev, trackMouse);

function checkHover(now) {
  const on = mouse && !ui.classList.contains("hidden");
  const key = on ? [mouse.x, mouse.y, state.T, ...state.center, state.zoom, JSON.stringify(filterSpec), bandParam(altBand),
    ...state.days.map((d) => d.name + d.have)].join() : "";
  if (key === hover.key || (on && now - hover.at < HOVER_MS)) return;
  hover = { at: now, key };
  const matches = on ? pickAt(mouse.x, mouse.y, PICK_PX.mouse) : [];
  const tip = $("hover");
  canvas.classList.toggle("pickable", matches.length > 0);
  tip.hidden = !matches.length;
  if (!matches.length) return;
  tip.replaceChildren(callsign(flightInfo(matches[0].day.flights, matches[0].row)),
    matches.length > 1 ? ` +${matches.length - 1}` : "");
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = `${mouse.x + 14 + w > innerWidth ? mouse.x - 14 - w : mouse.x + 14}px`;
  tip.style.top = `${mouse.y + 14 + h > innerHeight ? mouse.y - 14 - h : mouse.y + 14}px`;
}

// ---- its card: what the flight is, or (Others here) everything the click found

function el(tag, props = {}, ...children) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...children);
  return e;
}
const code = (text, title = "") => el("span", { className: "code", textContent: text, title });
const airport = (c) => code(c, c === "?" ? "Not seen: outside the region, or out of coverage" : "");
const route = (f) => [airport(f.from), " → ", airport(f.to)];
// the same with each airport linked to its page on t100.husk.org, if it has one (the list arrives a little later)
let pageOf = () => null;
fetchJSON("/airport-pages.json").then((list) => {
  pageOf = airportPages(list);
  showCard();
}).catch((e) => console.warn("no airport links:", e.message || e));
const linked = (c) => {
  const href = pageOf(c);
  return href ? el("a", { className: "code", textContent: c, href, title: `${c} on t100.husk.org` }) : airport(c);
};
const linkedRoute = (f) => [linked(f.from), " → ", linked(f.to)];
// links to the flight's parts on other maps, in days that are published: Earlier in US, Later in Japan. They keep the
// display settings, not the filters, and open paused halfway along that part (openFlight).
function partLinks({ day, row }) {
  const { columns } = day.flights, name = columns.callsign?.[row], icao = columns.icao?.[row];
  return otherParts(day.flights, row).flatMap(({ end, region, t }) => {
    const date = REGIONS[region] && localDay(t, REGIONS[region].tz);
    if (!name || !icao || !state.names.includes(`${date}-${region}`)) return [];
    const key = partKey(name, icao, t);
    const a = el("a", { textContent: `${end === "origin" ? "Earlier" : "Later"} in ${shortLabel(region)}`,
      href: partHref(`/${region}/${date}`, key), title: "This flight on that region's map" });
    a.dataset.flight = key;  // writeQuery keeps the rest of the address in step
    return [a];
  });
}
// links to the flights it continued from and as, under its callsign after a landing (a diversion, a through flight):
// Continued from MCI, Continues to SFO. One on this day is selected in place, paused where it was first seen; one on
// another day opens there like a part's link.
function continueLinks({ day, row }) {
  const { columns } = day.flights, name = columns.callsign?.[row], icao = columns.icao?.[row];
  const region = split(day.name)[1];
  return continuations(day.flights, row).flatMap(({ end, airport, t }) => {
    const date = localDay(t, day.meta.tz), there = `${date}-${region}`;
    if (!name || !icao || !state.names.includes(there)) return [];
    const key = partKey(name, icao, t), when = timeText(t * 1000, day.meta.tz, state.dates, true);
    const a = el("a", { href: partHref(`/${region}/${date}`, key),
      title: end === "next" ? `Its next flight, first seen ${when}` : `Its previous flight, last seen ${when}` },
    end === "next" ? "Continues to " : "Continued from ", code(airport));
    a.dataset.flight = key;
    if (there === day.name) {
      a.onclick = (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
        const found = findFlight(day, key);
        if (found === null || found === undefined) return;  // let the link load it
        e.preventDefault();
        const match = { day, row: found };
        select(match, [match], [Infinity, Infinity]);
        setPlaying(false);
        state.T = Math.min(Math.max(state.sel.path.start, 0), day.meta.end - day.meta.start);
      };
    }
    return [a];
  });
}
function partHref(path, key) {
  const params = new URLSearchParams(location.search);
  for (const k of [...FILTERS, "data"]) params.delete(k);
  params.set("flight", key);
  return address(path, params, "");
}
const callsign = (f) => (f.callsign ? code(f.callsign) : "No callsign");

// build the card from state.sel; updateCard keeps its changing lines in step
function showCard() {
  const card = $("card"), { sel } = state;
  card.hidden = !sel;
  card.replaceChildren();
  if (!sel) return;
  if (sel.matches.length < 2) sel.view = "flight";
  const close = el("button", { type: "button", className: "close", textContent: "×", title: "Clear (Esc)",
    onclick: clearSelection });
  close.setAttribute("aria-label", "Clear the selected flight");
  const turn = (view) => () => {
    sel.view = view;
    state.preview = null;
    showCard();
    card.querySelector(view === "others" ? ".back" : ".others").focus();
  };
  if (sel.view === "others") {
    card.append(el("div", { className: "head" },
      el("button", { type: "button", className: "back", textContent: "‹ Back", onclick: turn("flight") }), close));
    const list = el("div", { className: "list" });
    for (const m of sel.matches) {
      const f = flightInfo(m.day.flights, m.row);
      const current = m.day === sel.day && m.row === sel.row;
      const show = () => { state.preview = held(m); }, unshow = () => { state.preview = null; };
      const row = el("button", { type: "button", onpointerenter: show, onfocus: show, onpointerleave: unshow, onblur: unshow,
        onclick: () => {
          select(m, sel.matches, sel.at);
          card.querySelector(".others").focus();
        } },
      el("span", {}, callsign(f)), el("span", {}, ...route(f)), el("span", { textContent: f.type }),
      el("span", { textContent: current ? "(selected)" : "" }));
      if (current) row.setAttribute("aria-current", "true");
      list.append(row);
    }
    card.append(list);
    return;
  }
  const f = flightInfo(sel.day.flights, sel.row), parts = [...continueLinks(sel), ...partLinks(sel)];
  card.append(
    el("div", { className: "head" }, el("span", {}, callsign(f), f.type ? `, ${f.type}` : ""), close),
    el("div", {}, ...linkedRoute(f)), el("div", { id: "card-alt" }), el("div", { id: "card-seen" }),
    ...(parts.length ? [el("div", { className: "parts" }, ...parts)] : []),
    el("div", { id: "card-loading", textContent: "Still loading this day…" }),
    el("div", { className: "actions" },
      el("button", { type: "button", textContent: "Zoom to route", title: "Show the whole path (double-click the map to zoom back out)",
        onclick: zoomToRoute }),
      el("button", { type: "button", className: "others", textContent: "Others here", hidden: sel.matches.length < 2,
        onclick: turn("others") })));
  updateCard();
}

// the region, as the menu names it, and map time where a flight that left this map was last seen, or null
function farText({ day, row }) {
  const far = farEnd(day.flights, row);
  return far && { place: shortLabel(far.region), time: timeText(far.t * 1000, day.meta.tz, state.dates, true) };
}

// every frame: the lines that change with the time, and as the day's data arrives
function updateCard() {
  const { sel } = state;
  if (!sel || sel.view !== "flight") return;
  const { meta } = sel.day, { path } = sel;
  const T = dayT(sel.day), at = positionAt(path, T);
  // while the day loads, the path may go on
  const ended = sel.day.settled && T > path.end
    ? ending(path, T, flightInfo(sel.day.flights, sel.row).to, meta.end - meta.start, farText(sel)) : null;
  const set = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
  set("card-alt", altText(at && at.alt, path.highest, ended));
  set("card-seen", seenText((meta.start + path.start) * 1000, (meta.start + path.end) * 1000, meta.tz, state.dates));
  $("card-loading").hidden = sel.day.settled;
}

let pathKey = "";

// The selected flight's whole path: solid to now, fainter ahead, dashed across gaps in coverage, a ring on the plane;
// and the one pointed at in the card's list. Redrawn only when something it shows has changed.
function drawPath() {
  const { sel, preview } = state;
  for (const h of [sel, preview]) {
    if (h && h.have !== h.day.have) Object.assign(h, { path: flightPath(h.day, h.row), have: h.day.have });
  }
  if (sel && needsEnds(sel.path, sel.day.meta.end - sel.day.meta.start)) loadEnds(sel.day);
  const W = canvas.width, H = canvas.height;
  const part = (h) => (h ? [h.day.name, h.row, h.have].join() : "");
  const key = [part(sel), part(preview), ...(sel || preview ? [W, H, ...state.center, state.zoom, state.colour,
    sel ? dayT(sel.day) : 0] : [])].join("|");
  if (key === pathKey) return;
  pathKey = key;
  if (pathCanvas.width !== W || pathCanvas.height !== H) {
    pathCanvas.width = W;
    pathCanvas.height = H;
  }
  pctx.clearRect(0, 0, W, H);
  pctx.lineJoin = "round";
  if (preview) strokePath(preview.path, Infinity, 1.5, 0.6);
  if (!sel) return;
  const T = dayT(sel.day);
  strokePath(sel.path, T, 2, 1);
  const at = positionAt(sel.path, T);
  if (!at) return;
  const dpr = window.devicePixelRatio || 1;
  pctx.strokeStyle = PATH_COLOUR;
  pctx.lineWidth = 1.5 * dpr;
  pctx.beginPath();
  pctx.arc(...toCanvas(at.x, at.y), 6 * dpr, 0, 2 * Math.PI);
  pctx.stroke();
}

function toCanvas(x, y) {
  const s = pxPerMetre();
  return [canvas.width / 2 + (x - state.center[0]) * s, canvas.height / 2 - (y - state.center[1]) * s];
}

// a path up to T at a width (CSS px) and opacity, and what is after T thinner and fainter
function strokePath(path, T, width, alpha) {
  const dpr = window.devicePixelRatio || 1;
  const now = positionAt(path, T);
  const flown = [], ahead = [], gaps = [];  // [x0, y0, x1, y1, colour or null]
  let prev = null;
  const mode = state.colour === "capacity" ? "single" : state.colour;
  for (const p of path.pieces) {
    const climb = mode === "climb" ? climbs(p.t, p.alt) : null;
    if (prev) gaps.push([prev.x.at(-1), prev.y.at(-1), p.x[0], p.y[0]]);
    prev = p;
    for (let i = 1; i < p.t.length; i++) {
      const rgb = mode === "altitude" ? altRgb((p.alt[i - 1] + p.alt[i]) / 2) : climb ? climbRgb(climb[i])
        : mode === "direction" ? directionRgb(p.x[i] - p.x[i - 1], p.y[i] - p.y[i - 1]) : null;
      const a = [p.x[i - 1], p.y[i - 1]], b = [p.x[i], p.y[i]];
      if (p.t[i] <= T) flown.push([...a, ...b, rgb]);
      else if (p.t[i - 1] >= T) ahead.push([...a, ...b, rgb]);
      else {
        flown.push([...a, now.x, now.y, rgb]);
        ahead.push([now.x, now.y, ...b, rgb]);
      }
    }
  }
  const stroke = (segs, w, opacity, coloured) => {
    pctx.lineWidth = w * dpr;
    pctx.globalAlpha = opacity;
    pctx.strokeStyle = PATH_COLOUR;
    pctx.beginPath();
    let x = null, y = null;
    for (const [x0, y0, x1, y1, rgb] of segs) {
      if (coloured) {
        pctx.beginPath();
        pctx.strokeStyle = `rgb(${rgb})`;
      }
      if (coloured || x0 !== x || y0 !== y) pctx.moveTo(...toCanvas(x0, y0));
      pctx.lineTo(...toCanvas(x1, y1));
      if (coloured) pctx.stroke();
      [x, y] = [x1, y1];
    }
    if (!coloured) pctx.stroke();
  };
  const coloured = mode !== "single";
  stroke(ahead, 1.5, 0.35, coloured);
  pctx.setLineDash([4 * dpr, 4 * dpr]);
  stroke(gaps, 1, 0.5, false);
  pctx.setLineDash([]);
  stroke(flown, width, alpha, coloured);
  pctx.globalAlpha = 1;
}

// ---------------------------------------------------------------- controls

// playback starts once the first day is in, unless something has started or stopped it since (a click on a trail)
let autoplay = false;

function setPlaying(p) {
  if (p && guideSel) clearSelection();  // a moment's aircraft, selected by the pause there
  autoplay = false;
  state.playing = p;
  noteView();  // the time is in the hash only while paused
  $("play").textContent = p ? "❚❚" : "▶";
}

$("play").addEventListener("click", () => togglePlay());

// play from the start again if playback stopped at the end of the day (or of the data)
function togglePlay() {
  const [lo, hi] = timeWindow();
  if (!state.playing && state.meta && state.T >= Math.min(hi, state.meta.end - state.meta.start)) state.T = lo;
  setPlaying(!state.playing);
}

// the end of the current day's data: stop there
function stopAtEnd(span) {
  state.T = span;
  setPlaying(false);
}

function setColour(mode) {
  state.colour = COLOURS.includes(mode) ? mode : "single";
  if (state.colour === "capacity") loadCapacity();
  $("colour").value = state.colour;
  $("legend").hidden = state.colour === "single";
  for (const k of $("legend").children) k.hidden = k.dataset.colour !== state.colour;
  const params = new URLSearchParams(location.search);
  state.colour !== "single" ? params.set("colour", state.colour) : params.delete("colour");
  writeQuery(params);
}
$("colour").addEventListener("change", (e) => setColour(e.target.value));

// basemap layers, in the URL as coast=0, runways=off|all and grid=1 (the defaults are left out); map=0, from
// before the layers were separate, turns off the coastline and runways
function setMapLayers({ coast = state.coast, runways = state.runways, grid = state.grid } = {}) {
  state.coast = coast;
  state.runways = RUNWAY_MODES.includes(runways) ? runways : "major";
  state.grid = grid;
  $("coast").checked = state.coast;
  $("runways").value = state.runways;
  $("grid").checked = state.grid;
  const params = new URLSearchParams(location.search);
  params.delete("map");
  state.coast ? params.delete("coast") : params.set("coast", "0");
  state.runways === "major" ? params.delete("runways") : params.set("runways", state.runways);
  state.grid ? params.set("grid", "1") : params.delete("grid");
  writeQuery(params);
}
$("coast").addEventListener("change", (e) => setMapLayers({ coast: e.target.checked }));
$("runways").addEventListener("change", (e) => setMapLayers({ runways: e.target.value }));
$("grid").addEventListener("change", (e) => setMapLayers({ grid: e.target.checked }));

// At the end of a day: loop it, stop, or play on into the next day of the region (stopping after the last).
// A partial day always stops: its end is only where the released data stops. In the URL as ?end=stop|next (the
// default, loop, left out); the older ?continuous=1 means next.
const END_MODES = ["loop", "stop", "next"];
function setEnd(mode, write = true) {
  state.end = END_MODES.includes(mode) ? mode : "loop";
  $("end").value = state.end;
  if (!write) return;
  const params = new URLSearchParams(location.search);
  params.delete("continuous");
  state.end === "loop" ? params.delete("end") : params.set("end", state.end);
  writeQuery(params);
}
$("end").addEventListener("change", (e) => setEnd(e.target.value));

// how dates and the clock are written, in the URL as ?dates=iso (the default, text, left out)
function setDates(mode, write = true) {
  state.dates = mode === "iso" ? "iso" : "text";
  $("dates").value = state.dates;
  if (state.day) showDay(state.day.name);
  showCard();
  if (!write) return;
  const params = new URLSearchParams(location.search);
  state.dates === "iso" ? params.set("dates", "iso") : params.delete("dates");
  writeQuery(params);
}
$("dates").addEventListener("change", (e) => setDates(e.target.value));

// the capacity key: a trail's brightest, for a few types, as the tone map draws it at a 1440 px window's exposure
const KEY_TYPES = [["E175", "E75L"], ["A320", "A320"], ["777-300", "B77W"], ["747-8F", "B748"]];
function capacityKey() {
  const stops = PALETTES.koblin.map((c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)));
  $("legend-capacity").innerHTML = KEY_TYPES.map(([name, type]) => {
    const wlu = capacity(capTable, type, null);
    const x = (1 - Math.exp((-wlu / REF_WLU) * EXPOSURE * CAPACITY_DIM * 1.5)) * (stops.length - 1);
    const k = Math.min(Math.floor(x), stops.length - 2);
    const rgb = stops[k].map((c, i) => Math.round(c + (stops[k + 1][i] - c) * (x - k)));
    return `<span title="${wlu.toLocaleString()} work load units"><i style="background:rgb(${rgb})"></i>${name}</span>`;
  }).join(" ");
}

// the legends: FR24's bands as a gradient, labelled in thousands of feet; the climb colours; the compass wheel
(function legend() {
  const top = 43000;
  const stops = FR24.map(([ft, c]) => `${c} ${((ft / top) * 100).toFixed(1)}%`).join(", ");
  $("legend-bar").style.background = `linear-gradient(to right, ${stops})`;
  $("legend-ticks").innerHTML = [0, 10, 20, 30, 40]
    .map((k) => `<span style="left:${((k * 1000) / top) * 100}%">${k ? k + "k" : "0"}</span>`).join("");
  for (const i of document.querySelectorAll("#legend-climb i")) i.style.background = `rgb(${CLIMB_RGB[i.dataset.climb]})`;
  $("legend-wheel").style.background = `conic-gradient(${[...WHEEL, WHEEL[0]].map((c) => `rgb(${c})`).join(", ")})`;
})();
$("speed").addEventListener("change", (e) => (state.speed = +e.target.value));
$("time").addEventListener("input", (e) => {
  const avail = state.meta ? Math.floor(state.meta.end - state.meta.start) : Infinity;
  if (+e.target.value > avail) e.target.value = avail;  // a partial day: not past where the data stops
  state.T = +e.target.value;
  noteView();
});
// ---------------------------------------------------------------- panels, hiding and idle fade

const ui = $("ui");

// one panel at a time: opening one closes the other
const PANELS = [["toggle-filters", "filters"], ["toggle-display", "display"], ["toggle-diversions", "diversions"]];
function togglePanel(button, panel, open = panel.hidden) {
  for (const [b, p] of PANELS) {
    const on = open && $(p) === panel;
    $(p).hidden = !on;
    $(b).setAttribute("aria-expanded", String(on));
  }
}
$("toggle-filters").addEventListener("click", (e) => togglePanel(e.currentTarget, $("filters")));
$("toggle-display").addEventListener("click", (e) => togglePanel(e.currentTarget, $("display")));
$("toggle-diversions").addEventListener("click", (e) => togglePanel(e.currentTarget, $("diversions")));

let toastTimer = 0;
function toast(msg) {
  $("toast").textContent = msg;
  $("toast").classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("show"), 2500);
}

// H hides the controls, the altitude key and the flight card (not its path); the counter, clock and credit stay
function setHidden(on) {
  if (on) $("days").hidePopover();  // the top layer ignores #ui's visibility
  ui.classList.toggle("hidden", on);
  $("legend").classList.toggle("hidden", on);  // a class, since the hidden attribute follows the colour mode
  $("card").classList.toggle("hidden", on);
  if (on) toast(matchMedia("(hover: hover)").matches ? "Press H to show the controls" : "Tap to show the controls");
}
$("hide").addEventListener("click", () => setHidden(true));

// while playing, the controls fade after a few seconds without the mouse or keyboard (not while typing in them)
const IDLE_MS = 4000;
let lastActive = performance.now();
function active() {
  lastActive = performance.now();
  ui.classList.remove("idle");
}
for (const ev of ["pointermove", "pointerdown", "keydown", "wheel"]) window.addEventListener(ev, active, { passive: true });
function checkIdle(now) {
  const busy = !state.playing || ui.matches(":hover") || document.activeElement.matches("#filters input[name]") ||
    $("days").matches(":popover-open");
  if (busy) lastActive = now;
  else if (now - lastActive > IDLE_MS) ui.classList.add("idle");
}

// the band's thumbs can't cross: the one moved stops a step short of the other
for (const [id, other, sign] of [["alt-lo", "alt-hi", -1], ["alt-hi", "alt-lo", 1]]) {
  $(id).addEventListener("input", () => {
    const v = Number($(id).value), o = Number($(other).value);
    if (sign * (v - o) < ALT_STEP) $(id).value = o + sign * ALT_STEP;
    showBand();
  });
}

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

// the shortcuts dialog: ? or the ? button; Escape, a click outside or Close shuts it
const keys = $("keys");
function toggleKeys() {
  keys.open ? keys.close() : keys.showModal();
}
$("show-keys").addEventListener("click", toggleKeys);
keys.addEventListener("click", (e) => e.target === keys && keys.close());

window.addEventListener("keydown", (e) => {
  if ((e.target.tagName === "INPUT" && e.target.type !== "range") || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.target.closest("#days")) return;  // the day grid has its own keys
  if (e.key === "?") {
    toggleKeys();
  } else if (keys.open) {
    return;  // the dialog handles Escape itself
  } else if (e.code === (state.ev ? "KeyE" : "KeyF")) {  // events pages: E for the Events panel
    state.div || state.ev ? togglePanel($("toggle-diversions"), $("diversions"))
      : togglePanel($("toggle-filters"), $("filters"));
  } else if (e.code === "KeyD") {
    togglePanel($("toggle-display"), $("display"));
  } else if (e.code === "BracketLeft" || e.code === "BracketRight") {
    stepDay(e.code === "BracketLeft" ? -1 : 1);
  } else if (e.code === "KeyH") {
    setHidden(!ui.classList.contains("hidden"));
  } else if (e.code === "Escape") {
    state.sel ? clearSelection() : setHidden(false);
  } else if (e.code === "Space") {
    e.preventDefault();
    togglePlay();
  } else if ((e.code === "ArrowRight" || e.code === "ArrowLeft") && !e.target.closest(".band-track")) {
    e.preventDefault();  // (the altitude band's thumbs step with the arrows themselves)
    state.T += e.code === "ArrowRight" ? 300 : -300;
    noteView();
  }
});

// ---------------------------------------------------------------- the diversions pages
// /diversions/<region>/<date>/<airport> (diversions.js): only the day's flights diverted from that airport (or from any,
// without one) and the flights they carried on as are drawn, framed on them, from an hour before the first landed.

const DIV_STOP_AFTER_S = 120;  // playback stops this long after the last diverted or onward flight landed

// on a diversions or events page, the time playback stops (seconds after the current day's start), or null
function divStopT() {
  const d = state.day;
  if (!d) return null;
  const t = state.div && d.div ? divEnd(d.div, state.div.airport, state.div.possible)
    : state.ev && d.ev ? evEnd(d.ev, state.ev.code) : null;
  return t === null ? null : t - d.meta.start + DIV_STOP_AFTER_S;
}

// the section the page is in (diversions, events; undefined: the ordinary player), and what follows the date in its
// address: the airport, or the event's code
const section = () => (state.div ? "diversions" : state.ev ? "events" : undefined);
function divPath() {
  return state.div ? state.div.airport : state.ev ? state.ev.code : undefined;
}

// zoom to the box round the shown diversions or events, in the space beside the open panel or below it
function frameDiversions() {
  let box = state.day && (state.div ? divBox(state.day.div, state.div.airport, state.div.possible)
    : evBox(state.day.ev, state.ev.code));
  if (!box && state.ev && state.day) {  // a departures-only event has no flights to frame: its airport, 250 km across
    const e = evEvents(state.day.ev, state.ev.code)[0], at = e && airportAt(e.airports[0]);
    if (at) box = [at.x - 125e3, at.y - 125e3, at.x + 125e3, at.y + 125e3];
  }
  if (!box) return;
  const gap = 24, W = innerWidth, H = innerHeight, dpr = window.devicePixelRatio || 1;
  const top = $("play").closest(".bar").getBoundingClientRect().bottom + gap;
  const panel = $("diversions").hidden ? null : $("diversions").getBoundingClientRect();
  const areas = [[gap, top, W - gap, H - 60]];
  if (panel) areas.unshift([gap, top, panel.left - gap, H - 60], [gap, panel.bottom + gap, W - gap, H - 60]);
  const path = { pieces: [{ x: [box[0], box[2]], y: [box[1], box[3]] }] };
  const v = fitPath(path, [W, H], areas, state.fit / dpr, MAX_ZOOM);
  state.zoom = v.zoom;
  state.center = v.center;
  clampCenter();
}

// another cluster of the day ("": all of them): redraw, reframe, and play from an hour before its first diversion
function setDivAirport(airport, how = "push") {
  const d = state.day;
  state.div.airport = airport;
  if (how !== "keep") {
    const params = new URLSearchParams(location.search);
    params.delete("flight");
    history[how === "push" ? "pushState" : "replaceState"](null, "", address(dayPath(d.name, airport), params, ""));
  }
  clearSelection();
  selectFlights(d);
  showDiversions();
  frameDiversions();
  const t = divStart(d.div, airport, state.div.possible);
  if (t !== null) state.T = Math.min(Math.max(t - d.meta.start, 0), d.meta.end - d.meta.start);
  setPlaying(true);
}

// the panel: the day's clusters, or one cluster's flights
function showDiversions() {
  if (!state.div || !state.day) return;
  const d = state.day, { airport, possible } = state.div, div = d.div;
  const head = $("div-head"), list = $("div-list");
  $("div-possible").checked = possible;
  list.replaceChildren();
  const go = (code) => (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
    e.preventDefault();
    setDivAirport(code);
  };
  const href = (code) => address(dayPath(d.name, code), new URLSearchParams(location.search), "");
  if (!div) {
    head.replaceChildren(el("span", { textContent: "No diversions found for this day" }));
    return;
  }
  if (!airport) {
    const clusters = divClusters(div, possible);
    head.replaceChildren(el("span", { textContent: clusters.length
      ? "Diverted flights, by the airport they were bound for" : "No diversions found for this day" }));
    // by how many diverted: each of the bigger clusters on its own line, with where its flights went; the ones and
    // twos, of which there are many, as one line of airports each
    const link = (c) => el("a", { href: href(c.airport), onclick: go(c.airport) }, code(c.airport));
    for (const g of divGroups(clusters)) {
      list.append(el("div", { className: "count", textContent: `${g.n} diverted` }));
      if (g.n <= 2) {
        list.append(el("div", { className: "airports" }, ...g.clusters.flatMap((c, i) => [i ? ", " : "", link(c)])));
        continue;
      }
      for (const c of g.clusters) {
        const to = divFlights(div, c.airport, possible).map((f) => f.dest);
        const by = [...new Set(to)].map((x) => [x, to.filter((y) => y === x).length]).sort((a, b) => b[1] - a[1]);
        list.append(el("div", { className: "cluster" }, link(c),
          el("span", { className: "muted" }, "to ", ...by.slice(0, 5).flatMap(([x, n], i) =>
            [i ? ", " : "", code(x), n > 1 ? ` ${n}` : ""]), by.length > 5 ? ", …" : "")));
      }
    }
    return;
  }
  const flights = divFlights(div, airport, possible);
  head.replaceChildren(
    el("span", {}, `${flights.length} bound for `, code(airport), " landed elsewhere"),
    el("a", { href: href(""), onclick: go(""), title: "Every airport with diversions this day" }, "All of the day's"));
  const fl = d.flights;
  for (const f of flights) {
    const info = flightInfo(fl, f.row);
    const show = () => { state.preview = held({ day: d, row: f.row }); }, unshow = () => { state.preview = null; };
    const current = state.sel && state.sel.day === d && state.sel.row === f.row;
    const row = el("button", { type: "button", onpointerenter: show, onfocus: show, onpointerleave: unshow, onblur: unshow,
      title: f.level === "likely" ? "" : "Possible: no onward flight seen",
      onclick: () => {
        const match = { day: d, row: f.row };
        select(match, [match], [Infinity, Infinity]);
        showDiversions();
      } },
    el("span", {}, info.callsign ? code(info.callsign) : "No callsign"),
    el("span", {}, code(info.from), " → ", code(f.dest)),  // as the card has it (with origins found in other regions)
    el("span", { textContent: timeText(f.landed * 1000, d.meta.tz, state.dates) }),
    el("span", { className: "muted", textContent: f.reason === "returned" ? "returned"
      : f.next >= 0 ? "flew on" : f.level === "likely" ? "flew on later" : "possible" }));
    if (current) row.setAttribute("aria-current", "true");
    list.append(row);
  }
}
// ---------------------------------------------------------------- the events pages
// /events/<region>/<date>/<code> (events.js): only one event's affected flights and the flights they carried on as
// are drawn (all the day's events', without a code), framed on them, from a little before the first symptom to the
// end. The page is the diversions pages' (their panel, tally and playback), with events' words.

// another event of the day ("": all of them): redraw, reframe, and play from just before it
function setEvCode(code, how = "push") {
  const d = state.day;
  state.ev.code = code;
  if (how !== "keep") {
    const params = new URLSearchParams(location.search);
    params.delete("flight");
    history[how === "push" ? "pushState" : "replaceState"](null, "", address(dayPath(d.name, code, "events"), params, ""));
  }
  clearSelection();
  selectFlights(d);
  showEvents();
  frameDiversions();
  const t = evStart(d.ev, code);
  if (t !== null) state.T = Math.min(Math.max(t - d.meta.start, 0), d.meta.end - d.meta.start);
  setPlaying(true);
}

const OUTCOME_WORD = { diverted: "diverted", "turned back": "turned back", "go-around": "went around", held: "held" };
const counted = (a) => OUTCOMES.filter(([k]) => a[k]).map(([k, w]) => `${a[k]} ${w}`).join(", ");

// the panel: the day's events, or one event's flights
function showEvents() {
  if (!state.ev || !state.day) return;
  const d = state.day, { code: evCode } = state.ev, ev = d.ev;
  const head = $("div-head"), list = $("div-list");
  list.replaceChildren();
  const go = (c) => (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
    e.preventDefault();
    setEvCode(c);
  };
  const href = (c) => address(dayPath(d.name, c, "events"), new URLSearchParams(location.search), "");
  const shown = evEvents(ev, evCode);
  if (!shown.length) {
    head.replaceChildren(el("span", { textContent: "No events found for this day" }));
    return;
  }
  // in the map's zone, as the clock and the flights' times are
  const span = (e) => `${timeText(e.start * 1000, d.meta.tz, state.dates)} to ${
    timeText(e.end * 1000, d.meta.tz, state.dates)}`;
  if (!evCode) {
    head.replaceChildren(el("span", { textContent: "The day's events, by when they began" }));
    for (const e of shown) {
      list.append(el("div", { className: "count", textContent: span(e) }));
      list.append(el("div", { className: "cluster" },
        el("a", { href: href(e.code), onclick: go(e.code) }, code(e.code)),
        el("span", { className: "muted" }, `${e.areas.join(", ")}: ${counted(e.arrivals) || "departures fell short"}`)));
    }
    return;
  }
  const e = shown[0];
  head.replaceChildren(
    el("span", {}, code(e.code), ` ${e.areas.join(", ")}, ${span(e)}`),
    el("a", { href: href(""), onclick: go(""), title: "Every event this day" }, "All of the day's"));
  const dep = e.departures.to_short;
  list.append(el("div", { className: "count", textContent: (counted(e.arrivals) || "no arrivals affected") +
    (dep ? `; ${dep} fewer departures to it than the usual ${e.departures.to_usual}` : "") }));
  // its moments: click to go there, as a guided pause does
  const ms = momentsFor(ev, evCode);
  if (ms.length) list.append(el("div", { className: "count", textContent: "Moments" }));
  for (const m of ms) {
    list.append(el("button", { type: "button", className: "moment", onclick: () => { pauseAt(m); showEvents(); } },
      el("span", { textContent: timeText(m.t * 1000, d.meta.tz, state.dates) }),
      el("span", { className: m.key ? "" : "muted", textContent: m.text })));
  }
  if (e.flights.length) list.append(el("div", { className: "count", textContent: "Flights" }));
  const fl = d.flights;
  for (const f of e.flights) {
    const info = flightInfo(fl, f.row);
    const show = () => { state.preview = held({ day: d, row: f.row }); }, unshow = () => { state.preview = null; };
    const current = state.sel && state.sel.day === d && state.sel.row === f.row;
    const row = el("button", { type: "button", onpointerenter: show, onfocus: show, onpointerleave: unshow, onblur: unshow,
      onclick: () => {
        const match = { day: d, row: f.row };
        select(match, [match], [Infinity, Infinity]);
        showEvents();
      } },
    el("span", {}, info.callsign ? code(info.callsign) : "No callsign"),
    el("span", {}, code(info.from), " → ", code(f.dest)),
    el("span", { textContent: timeText(f.first * 1000, d.meta.tz, state.dates) }),
    el("span", { className: "muted", textContent: (OUTCOME_WORD[f.outcome] || f.outcome) + (f.next >= 0 ? ", flew on" : "") }));
    if (current) row.setAttribute("aria-current", "true");
    list.append(row);
  }
}

// ---- guided playback (guide.js): pauses at an event's key moments, labels by the aircraft or airport

const LABEL_LINE_PX = 24;  // a guided label moved off another moves by this
let guideSel = false;  // the selection was made by a pause at a moment, and goes when play carries on
const guideMoments = () => (state.ev && state.day ? momentsFor(state.day.ev, state.ev.code) : []);
const guidePaths = new Map();  // day/row -> {path, have}: the paths of the flights labelled
function pathOf(d, row) {
  const k = `${d.name}/${row}`;
  let h = guidePaths.get(k);
  if (!h || h.have !== d.have) guidePaths.set(k, h = { path: flightPath(d, row), have: d.have });
  return h.path;
}
function airportAt(c) {
  const a = state.basemap && state.basemap.airports.find((x) => x[0] === c);
  return a ? { x: a[1], y: a[2] } : null;
}
// where a moment's label goes at T (seconds after the day's start): by its aircraft, where it is then or else where it
// was at the moment; or at its airport
function momentAt(m, T) {
  const d = state.day;
  if (m.row >= 0) {
    const path = pathOf(d, m.row);  // none until its chunks are in
    return path ? positionAt(path, T) || positionAt(path, m.t - d.meta.start) : null;
  }
  if (m.x != null) return { x: m.x, y: m.y };  // the file's position for the airport (the basemap has only 50)
  return m.airport ? airportAt(m.airport) : null;
}
// stop at a moment, with its aircraft selected (its path and card), until play carries on
function pauseAt(m) {
  const d = state.day;
  state.T = Math.min(Math.max(m.t - d.meta.start, 0), d.meta.end - d.meta.start);
  setPlaying(false);
  if (m.row >= 0) {
    const match = { day: d, row: m.row };
    select(match, [match], [Infinity, Infinity]);
    guideSel = true;
  }
}
function drawGuide() {
  const box = $("guide");
  const d = state.day;
  if (!state.ev || !d || !d.ev) {
    if (box.childElementCount) box.replaceChildren();
    return;
  }
  const dpr = window.devicePixelRatio || 1, T = state.T, now = d.meta.start + T;
  // an aircraft's label goes soon after it was last seen (its path, once its chunks are in)
  const lastSeen = (m) => { const p = m.row >= 0 ? pathOf(d, m.row) : null; return p ? d.meta.start + p.end : undefined; };
  const items = showing(guideMoments(), now, lastSeen).map((m) => ({ m, at: momentAt(m, T), ring: m.row < 0 }));
  // a departures-only event's airport is ringed while it lasts
  for (const e of evEvents(d.ev, state.ev.code)) {
    const at = !e.arrivals.total && e.start <= now && now <= e.end ? airportAt(e.airports[0]) : null;
    if (at && !items.some((i) => i.ring && i.m && i.m.airport === e.airports[0])) items.push({ at, ring: true });
  }
  const kids = [], placed = [];
  // a moment with nowhere to put it still shows its label, under the controls
  const spare = $("play").closest(".bar").getBoundingClientRect().bottom + 16;
  items.filter((i) => i.m && !i.at).forEach(({ m }, k) => {
    kids.push(el("span", { className: `label unplaced${m.key ? " key" : ""}`, style: `left: 18px; top: ${spare + k * LABEL_LINE_PX}px`,
      textContent: labelText(m, timeText(m.t * 1000, d.meta.tz, state.dates)) }));
  });
  for (const { m, at, ring } of items) {
    if (!at) continue;
    const [u, v] = toCanvas(at.x, at.y).map((c) => c / dpr);
    if (u < -50 || v < -50 || u > innerWidth + 50 || v > innerHeight + 50) continue;
    kids.push(el("span", { className: ring ? "mark ring" : "mark", style: `left: ${u}px; top: ${v}px` }));
    if (!m) continue;
    const text = labelText(m, timeText(m.t * 1000, d.meta.tz, state.dates));
    // near the right edge, the label goes on the left of its mark; one that would cover another moves down a line,
    // then up, until it is clear (newest first, so the newest keeps its place)
    const left = u > innerWidth - 320, w = 7.2 * text.length + 20, gap = ring ? 20 : 14;
    const x0 = left ? u - gap - w : u + gap;
    let y = v;
    for (const k of [0, 1, -1, 2, -2, 3, -3]) {
      const yy = v + k * LABEL_LINE_PX;
      if (!placed.some((b) => x0 < b[2] && b[0] < x0 + w && yy - 11 < b[3] && b[1] < yy + 11)) {
        y = yy;
        break;
      }
    }
    placed.push([x0, y - 11, x0 + w, y + 11]);
    kids.push(el("span", { className: `label${m.key ? " key" : ""}${ring ? " ring" : ""}${left ? " left" : ""}`,
      style: `left: ${u}px; top: ${y}px`, textContent: text }));
  }
  const sig = kids.map((k) => k.className + k.style.cssText + k.textContent).join("|");
  if (sig !== box.dataset.sig) {
    box.dataset.sig = sig;
    box.replaceChildren(...kids);
  }
}
$("guide-on").addEventListener("change", (e) => {
  state.guide = e.target.checked;
  const params = new URLSearchParams(location.search);
  state.guide ? params.delete("guide") : params.set("guide", "0");
  writeQuery(params);
});

$("div-possible").addEventListener("change", (e) => {
  state.div.possible = e.target.checked;
  const params = new URLSearchParams(location.search);
  e.target.checked ? params.set("possible", "1") : params.delete("possible");
  writeQuery(params);
  selectFlights(state.day);
  showDiversions();
});

// ---------------------------------------------------------------- frame

let clockFmt = null;

// Aircraft on screen at the current time: legs with a segment spanning it (t_a < T <= t_b, so a segment copied
// across a chunk boundary counts once) whose interpolated position is in view. Thinning keeps every leg's
// segments contiguous, so this sees every aircraft in the air; one in a short coverage gap (under the converter's
// --max-gap) still counts, unlike the overall counter, which counts aircraft heard in the last 90 s.
function planesInView() {
  const dpr = window.devicePixelRatio || 1;
  const [wx0, wy1] = screenToWorld(0, 0);
  const [wx1, wy0] = screenToWorld(canvas.width / dpr, canvas.height / dpr);
  let n = 0;
  for (const d of state.days) {
    if (!d.meta) continue;
    const T = state.T - (d.meta.start - state.meta.start);
    const [qx0, qy0, qx1, qy1] = d.meta.quant;
    const sx = (qx1 - qx0) / 65535, sy = (qy1 - qy0) / 65535;
    for (const c of d.chunks) {
      if (!c || c.t0 > T || c.t0 + d.meta.chunk_s + d.meta.max_seg_s < T) continue;
      const { legStart, x, y, t } = c.cpu, N = t.length, tt = T - c.t0;
      for (let l = 0; l < legStart.length; l++) {
        const a = legStart[l], b = l + 1 < legStart.length ? legStart[l + 1] : N;
        if (b - a < 2 || !(t[a] < tt && tt <= t[b - 1])) continue;
        let lo = a + 1, hi = b - 1;  // first vertex with t >= tt
        while (lo < hi) {
          const mid = (lo + hi) >> 1;
          if (t[mid] < tt) lo = mid + 1;
          else hi = mid;
        }
        const f = (tt - t[lo - 1]) / (t[lo] - t[lo - 1]);
        const px = qx0 + (x[lo - 1] + f * (x[lo] - x[lo - 1])) * sx;
        const py = qy0 + (y[lo - 1] + f * (y[lo] - y[lo - 1])) * sy;
        if (px >= wx0 && px <= wx1 && py >= wy0 && py <= wy1) n++;
      }
    }
  }
  return n;
}

// zoomed in, the count on screen goes in front of the overall one: "102 / 2,351 planes"
const VIEW_COUNT_MS = 250;
let viewCount = { at: -Infinity, n: 0 };

function overlays() {
  const m = state.meta;
  const c = m.counter;
  const k = Math.round(state.T / c.step);
  const planes = c.counts[Math.min(Math.max(k, 0), c.counts.length - 1)];
  $("planes-all").textContent = `${planes.toLocaleString()} planes`;
  const zoomed = state.zoom > 1.05;
  $("in-view").hidden = !zoomed;
  if (zoomed) {
    const now = performance.now();
    if (now - viewCount.at > VIEW_COUNT_MS) viewCount = { at: now, n: planesInView() };
    $("planes-view").textContent = viewCount.n.toLocaleString();
  }
  if (!clockFmt || clockFmt.resolvedOptions().timeZone !== m.tz) {
    clockFmt = new Intl.DateTimeFormat("en-US", {
      timeZone: m.tz, day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZoneName: "short",
    });
  }
  const when = new Date((m.start + state.T) * 1000);
  // ISO: always UTC, as 2026-11-13 19:35Z; otherwise the region's local time
  $("clock").textContent = state.dates === "iso" ? when.toISOString().slice(0, 16).replace("T", " ") + "Z"
    : clockFmt.format(when);
  if (state.div) {
    const n = divCounts(state.day.div, state.div.airport, state.div.possible, m.start + state.T,
      state.day.flights?.continues);
    const set = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
    for (const k of ["diverting", "continuing", "complete"]) set(`div-${k}`, `${n[k]} ${k}`);
  }
  if (state.ev && state.day) {
    const shown = evEvents(state.day.ev, state.ev.code);
    const text = shown.length && shown.every((e) => !e.arrivals.total) ? "departures only, no arrivals affected"
      : tallyText(evCounts(state.day.ev, state.ev.code, m.start + state.T));
    if ($("ev-tally").textContent !== text) $("ev-tally").textContent = text;
  }
  const slider = $("time");
  const [lo, hi] = timeWindow();
  if (+slider.min !== lo || +slider.max !== hi) setWindow(lo, hi);
  if (document.activeElement !== slider) slider.value = Math.floor(state.T);
  const frac = (v) => `${Math.min(100, (100 * (v - lo)) / (hi - lo || 1))}%`;
  slider.style.setProperty("--p", frac(+slider.value));  // the played part of the track
  slider.style.setProperty("--a", frac(m.end - m.start));  // the part with data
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
  const s = pxPerMetre();
  gl.uniform2f(trails.u.u_center, state.center[0], state.center[1]);
  gl.uniform2f(trails.u.u_scale, (2 * s) / W, (2 * s) / H);
  gl.uniform1f(trails.u.u_trail, TRAIL_S);
  gl.uniform1f(trails.u.u_fade, FADE);
  gl.uniform1i(trails.u.u_filter, state.filterActive ? 1 : 0);  // used by both stages
  gl.uniform1i(trails.u.u_mode, COLOURS.indexOf(state.colour));
  gl.uniform1i(trails.u.u_weigh, state.colour === "capacity" ? 1 : 0);
  gl.uniform1i(trails.u.u_byFlight, byFlight() ? 1 : 0);
  gl.uniform2f(trails.u.u_band, altBand ? altBand[0] / 1000 : -1, altBand && altBand[1] !== Infinity ? altBand[1] / 1000 : 1e6);
  // a diversions or events page draws only its flights
  gl.uniform1i(trails.u.u_only, state.div || state.ev || hideOthers() ? 1 : 0);
  gl.activeTexture(gl.TEXTURE0);
  gl.uniform1i(trails.u.u_sel, 0);
  // every loaded day, each at the current time in its own clock (the previous day's last trails, the next's first)
  for (const d of state.days) {
    if (!d.meta) continue;
    const T = state.T - (d.meta.start - m.start);
    const lo = T - TRAIL_S, hi = T + d.meta.max_seg_s;
    if (hi < 0 || lo > d.meta.end - d.meta.start) continue;
    const [dx0, dy0, dx1, dy1] = d.meta.quant;
    gl.uniform4f(trails.u.u_quant, dx0, dy0, dx1 - dx0, dy1 - dy0);
    gl.uniform1f(trails.u.u_T, T);
    gl.bindTexture(gl.TEXTURE_2D, d.selTex);
    for (const c of d.chunks) {
      if (!c || c.t0 > hi || c.t0 + d.meta.chunk_s < lo) continue;
      gl.uniform1f(trails.u.u_t0, c.t0);
      gl.bindVertexArray(c.vao);
      gl.drawElements(gl.LINE_STRIP, c.count, gl.UNSIGNED_INT, 0);
    }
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
  gl.uniform1f(tone.u.u_exposure, EXPOSURE * (state.colour === "capacity" ? CAPACITY_DIM : 1) * ((x1 - x0) * state.fit / 960) * Math.sqrt(state.zoom));
  gl.uniform1f(tone.u.u_dim, dimOthers() ? BASE_DIM : 1.0);
  gl.uniform1f(tone.u.u_gain, HL_GAIN);
  gl.uniform1i(tone.u.u_mode, COLOURS.indexOf(state.colour));
  // with a filter or a clicked flight, only those keep their altitude (climb, direction) colours: other traffic is the dimmed single colour
  gl.uniform1i(tone.u.u_filter, dimOthers() ? 1 : 0);
  gl.activeTexture(gl.TEXTURE3);
  gl.bindTexture(gl.TEXTURE_2D, altLut);
  gl.uniform1i(tone.u.u_alt, 3);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  drawBasemap(W, H, s);
}

// the playback bar's range, seconds after the day's start: one event's own span on its page (evWindow), else the whole
// day (a partial day's too: the hours not yet released can't be reached)
function timeWindow() {
  const d = state.day;
  if (!d) return [0, 86400];
  const end = d.meta.full_end ?? d.meta.end;
  const w = state.ev && d.ev && evWindow(d.ev, state.ev.code, d.meta.start, end);
  return w ? [Math.floor(w[0]), Math.floor(w[1])] : [0, Math.floor(end - d.meta.start)];
}
// set the bar's range, and mark one event's key moments under it (click: go there, as in the panel)
function setWindow(lo, hi) {
  const slider = $("time");
  slider.min = lo;
  slider.max = hi;
  const d = state.day, ms = state.ev && state.ev.code ? marks(guideMoments(), d.meta.start, lo, hi) : [];
  $("marks").replaceChildren(...ms.map(([f, mo]) => el("button", {
    type: "button", style: `--f: ${f}`, title: labelText(mo, timeText(mo.t * 1000, d.meta.tz, state.dates)),
    onclick: () => pauseAt(mo) })));
}

let last = performance.now();
function frame(now) {
  const dt = Math.min((now - last) / 1000, 0.1);
  last = now;
  resize();
  if (state.meta) {
    const span = state.meta.end - state.meta.start;
    if (state.playing) {
      const was = state.T, stop = divStopT();
      state.T += dt * state.speed;
      if (state.ev && state.guide) {  // guided: stop at the first key moment passed
        const hit = crossed(guideMoments(), state.meta.start + was, state.meta.start + state.T)[0];
        if (hit) pauseAt(hit);
      }
      if (stop !== null && was < stop && state.T >= stop) {  // a diversions page: the last of them has landed
        state.T = stop;
        setPlaying(false);
      }
      if (state.end === "next") {
        if (!advanceDays()) stopAtEnd(span);  // the last day available
      } else if (state.T > span) {
        if (state.end === "stop" || state.meta.partial) stopAtEnd(span);
        else state.T = 0;
      }
    }
    const [lo, hi] = timeWindow();
    state.T = Math.min(Math.max(state.T, lo), hi, state.meta.end - state.meta.start);
    draw();
    drawPath();
    updateCard();
    checkHover(now);
    drawLabels();
    drawGuide();
    overlays();
  }
  checkIdle(now);
  requestAnimationFrame(frame);
}

// ---------------------------------------------------------------- start

(async () => {
  const params = new URLSearchParams(location.search);
  const divPage = location.pathname === "/diversions" || location.pathname.startsWith("/diversions/");
  for (const k of FILTERS) {
    if (params.get(k) && !divPage) $("filters").elements[k].value = params.get(k);
  }
  const linkBand = parseBand(params.get("alt"));
  if (linkBand) {
    $("alt-lo").value = linkBand[0];
    $("alt-hi").value = linkBand[1] === Infinity ? ALT_TOP : linkBand[1];
  }
  if (params.get("others") === "hide") $("others").value = "hide";
  setColour(params.get("colour"));
  const noMap = params.get("map") === "0";
  setMapLayers({
    coast: !noMap && params.get("coast") !== "0", runways: noMap ? "off" : params.get("runways") || "major",
    grid: params.get("grid") === "1",
  });
  setEnd(params.get("end") || (params.get("continuous") === "1" ? "next" : "loop"), false);
  setDates(params.get("dates"), false);
  // without it, the menus fall back to the regions' slugs
  const regions = fetchJSON("/regions.json").then((r) => { REGIONS = r; }, () => {});
  let names = [];
  try {
    // the diversions and events pages' calendar, ‹ › and latest day go by the days with diversions or events
    names = sectionDays(await fetchJSON("/data/index.json", { cache: "no-cache" }), location);
  } catch {
    if (!params.get("data")) fail("No data/index.json: run scripts/export_web.py first.");
  }
  const route = routeName(names, location);
  const name = route.name;
  if (!name) fail("No data to show.");
  if (route.diversions !== undefined) {
    state.div = { day: name, airport: route.diversions, possible: params.get("possible") === "1" };
    document.title = "Diversions · Flight Patterns";
    $("huskorg").querySelector("h1").textContent = "patterns.husk.org / diversions";
    $("toggle-filters").hidden = true;
    $("toggle-diversions").hidden = false;
    $("planes").hidden = true;  // it counts every plane, not the few drawn: a tally of the diversions instead
    $("div-count").hidden = false;
    $("speed").value = "300";  // a cluster lasts an hour or two
    state.speed = 300;
    $("end").closest("label").hidden = true;  // playback stops when the last of them has landed (divStopT)
    setEnd("stop", false);
    togglePanel($("toggle-diversions"), $("diversions"), true);
    // the Filters panel is hidden here, so a band from the link would clip the trails with no way to undo it
    $("alt-lo").value = 0;
    $("alt-hi").value = ALT_TOP;
    altBand = showBand();
  }
  if (route.events !== undefined) {  // the diversions pages' layout, with events' panel and tally
    state.ev = { day: name, code: route.events };
    document.title = "patterns.husk.org/events";
    // the site's front page, and the table of events
    $("huskorg").querySelector("h1").replaceChildren(el("a", { href: "/", textContent: "patterns.husk.org" }), " / ",
      el("a", { href: "/events/", textContent: "events" }));
    $("toggle-filters").hidden = true;
    const tog = $("toggle-diversions");
    Object.assign(tog, { hidden: false, textContent: "Events", title: "Events (E)" });
    $("key-panel").replaceChildren(el("th", {}, el("kbd", { textContent: "E" })), el("td", { textContent: "Events" }));
    $("div-possible").closest("label").hidden = true;
    state.guide = params.get("guide") !== "0";
    $("guide-on").checked = state.guide;
    $("guide-box").hidden = false;
    $("diversions").querySelector(".hint").textContent = "Airline flights to the area that diverted, turned back, " +
      "went around or held for 10 minutes or more, and their onward flights.";
    $("planes").hidden = true;
    $("div-count").replaceChildren(el("span", { id: "ev-tally",
      title: "The event's flights so far, each counted by the first of: diverted, turned back, went around, held; " +
        "and those that diverted or turned back and then flew on" }));
    $("div-count").hidden = false;
    $("speed").value = "300";
    state.speed = 300;
    $("end").closest("label").hidden = true;  // playback stops at the event's end (divStopT)
    setEnd("stop", false);
    togglePanel(tog, $("diversions"), true);
    $("alt-lo").value = 0;
    $("alt-hi").value = ALT_TOP;
    altBand = showBand();
  }
  if (!names.includes(name)) names.push(name);  // ?data= naming a local export the index doesn't list
  state.names = names;
  if (route.unlisted) {  // a day or region with no data: say so, and show the latest instead
    params.delete("flight");
    history.replaceState(null, "", address(route.path, params, location.hash));
  }
  await regions;
  fillMenus();
  showDay(name);
  if (!state.div && !state.ev && (FILTERS.some((k) => params.get(k)) || linkBand)) togglePanel($("toggle-filters"), $("filters"), true);
  resize();
  requestAnimationFrame(frame);
  // start mid-morning, when the sky is filling up; a link with a time (#1435, or the old ?t=1435) opens paused there
  state.T = 5 * 3600;
  linkTime = parseHash().time || parseClock(params.get("t"));
  if (params.has("t")) {
    params.delete("t");
    writeQuery(params);
  }
  autoplay = !linkTime;
  await loadDataset(name, route.rewrite ? "replace" : "keep");
  if (route.unlisted) $("status").textContent = "No data for that day; showing the latest";
  if (autoplay) setPlaying(true);
})().catch((e) => fail(String(e.message || e)));
