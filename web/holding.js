// The /holding pages: the front page, an airport area, and one area's day. Data from /data/holding/<region>/
// (scripts/holding_web.py), maps from the player's /data/basemap-<region>.json.gz; the arithmetic is in
// holding-lib.js. Every address is this one page (web/_redirects).
import { WINDOW, bars, crop, rank, regular, route, typical } from "/holding-lib.js";

const REGIONS = ["us", "europe"];
const TOP_ROWS = 12;
const SVG = "http://www.w3.org/2000/svg";
const page = document.getElementById("page");
const crumbs = document.getElementById("crumbs");

// --- helpers ------------------------------------------------------------------------------------------------------

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const num = (v) => Math.round(v).toLocaleString("en-GB");
const mins = (v) => (v >= 90 ? `${Math.floor(v / 60)} h ${String(Math.round(v % 60)).padStart(2, "0")} min` : `${Math.round(v)} min`);
const day = (d, opts = { weekday: "short", day: "numeric", month: "short", year: "numeric" }) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", ...opts }).format(new Date(`${d}T12:00:00Z`));
const clock = (t, tz) => new Intl.DateTimeFormat("en-GB", { timeZone: tz, hour: "2-digit", minute: "2-digit",
  hourCycle: "h23" }).format(new Date(t * 1000));
const feet = (lo, hi) => (lo == null ? "" : lo === hi ? `${num(lo)} ft` : `${num(lo)}–${num(hi)} ft`);
const base = (region) => `/data/holding/${region}`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

async function json(url, fresh = false) {
  const r = await fetch(url, fresh ? { cache: "no-cache" } : {});
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
}

// a host that labels .gz files Content-Encoding: gzip has the browser unzip them already (as app.js's fetchGz)
async function gz(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  const buf = await r.arrayBuffer();
  const b = new Uint8Array(buf, 0, Math.min(2, buf.byteLength));
  const raw = b[0] === 0x1f && b[1] === 0x8b
    ? await new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer() : buf;
  return JSON.parse(new TextDecoder().decode(raw));
}

const index = {};
const regionNames = {};
async function load(region) {
  if (!index[region]) index[region] = await json(`${base(region)}/index.json`, true);
  return index[region];
}

function setCrumbs(parts) {
  const links = [`patterns.husk.org`, `<a href="/">flight</a>`, `<a href="/holding">holding</a>`];
  crumbs.innerHTML = [...links, ...parts].join(" / ");
}

function el(name, attrs = {}) {
  const e = document.createElementNS(SVG, name);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}

// --- the front page -----------------------------------------------------------------------------------------------

async function front(only) {
  setCrumbs(only ? [esc(regionNames[only] || only)] : []);
  const html = [`<p class="lede">Where airliners circled before landing, airport by airport. A hold is a full turn
    flown roughly level, in a few minutes and a few kilometres, by a flight on its way somewhere else; the figures
    count the minutes spent circling. <a href="/about#holding">More about the method</a>.</p>`];
  for (const region of only ? [only] : REGIONS) {
    // each region on its own: one missing file shouldn't blank the others
    let ix, latest, dayFile;
    try {
      ix = await load(region);
      latest = ix.days.at(-1);
      dayFile = latest && await json(`${base(region)}/${ix.files[latest]}`);
    } catch {
      dayFile = null;
    }
    if (!dayFile) {
      html.push(`<h2>${esc(regionNames[region] || region)}</h2><p>No holding data yet.</p>`);
      continue;
    }
    const rows = rank(ix, dayFile).slice(0, TOP_ROWS);
    html.push(`<h2>${esc(regionNames[region] || region)}, ${day(latest)}</h2>`);
    html.push(`<table class="rank"><thead><tr><th></th><th>Area</th><th class="n">Held</th><th class="n">Usual</th>
      <th class="n">Flights</th><th class="n">At once</th></tr></thead><tbody>`);
    for (const r of rows) {
      const a = dayFile.areas[r.code];
      const href = `/holding/${region}/${r.code}/${latest}`;
      html.push(`<tr><td class="thumb">${r.image ? `<a href="${href}"><img src="${base(region)}/${r.image}" alt="" loading="lazy"></a>` : ""}</td>
        <td><a href="${href}">${esc(r.name)}</a></td><td class="n">${mins(r.minutes)}</td>
        <td class="n muted">${r.usual == null ? "–" : mins(r.usual)}</td><td class="n">${a.flights}</td>
        <td class="n">${a.peak}</td></tr>`);
    }
    html.push(`</tbody></table>`);
    const regulars = Object.entries(ix.areas).filter(([, a]) => regular(a, ix.days))
      .map(([code, a]) => ({ code, name: a.name, typical: typical(a, ix.days) }))
      .sort((a, b) => b.typical - a.typical || a.name.localeCompare(b.name));
    if (regulars.length) {
      html.push(`<h3>Holds regularly</h3><p class="muted">On at least 7 of the last ${WINDOW} days; a typical day's
        minutes held.</p><ul class="regulars">`);
      for (const r of regulars) {
        html.push(`<li><a href="/holding/${region}/${r.code}">${esc(r.name)}</a> <span class="muted">${mins(r.typical)}</span></li>`);
      }
      html.push(`</ul>`);
    }
  }
  page.innerHTML = html.join("\n");
}

// --- an area ------------------------------------------------------------------------------------------------------

async function area(region, code) {
  const ix = await load(region);
  const a = ix.areas[code];
  if (!a) return missing(`No holding recorded for ${code.toUpperCase()} in ${regionNames[region] || region}.`);
  setCrumbs([`<a href="/holding/${region}">${esc(regionNames[region] || region)}</a>`, esc(code.toUpperCase())]);
  document.title = `${a.name} holding - Flight Patterns`;
  const days = ix.days;
  const held = days.slice(-WINDOW).filter((d) => a.days[d]).length;
  page.innerHTML = `<h2 class="title">${esc(a.name)}</h2>
    <p class="lede">A typical day: <b>${mins(typical(a, days))}</b> of holding (the median of the last
    ${plural(Math.min(WINDOW, days.length), "day")}), with holds on ${held} of them.</p>
    <h3>Minutes held, day by day</h3><div id="daily" class="chart"></div>
    <h3>Where</h3><div id="spots" class="map"></div><p class="muted" id="spots-note"></p>
    <h3>When</h3><div id="hours" class="chart"></div>
    <h3>Notable days</h3><div id="notable" class="thumbs"></div>`;
  dailyChart(document.getElementById("daily"), region, code, a, days);
  const images = Object.entries(a.images || {}).sort((x, y) => y[0].localeCompare(x[0]));
  document.getElementById("notable").innerHTML = images.length
    ? images.map(([d, img]) => `<a href="/holding/${region}/${code}/${d}"><img src="${base(region)}/${img}" alt=""
      loading="lazy"><span>${day(d)}, ${mins(a.days[d][0])}</span></a>`).join("")
    : `<p class="muted">None yet: a day gets a picture when it is one of the region's five worst against usual, or
      three times its usual and over an hour.</p>`;
  const places = ix.places ? await json(`${base(region)}/${ix.places}`) : { areas: {} };
  const spots = places.areas[code] || [];
  hoursChart(document.getElementById("hours"), spots, a.tz);
  if (spots.length) {
    document.getElementById("spots-note").textContent = `Holding spots over ${day(places.from, { day: "numeric",
      month: "short" })} to ${day(places.to, { day: "numeric", month: "short" })}, sized by their share of the minutes.`;
    await spotsMap(document.getElementById("spots"), region, spots.map((s) => ({ x: s[0], y: s[1], share: s[2],
      lo: s[3], hi: s[4] })), a);
  }
}

function dailyChart(box, region, code, a, days) {
  const W = 680, H = 160, pad = 18;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H + pad}`, role: "img", "aria-label": "Minutes held per day" });
  const bs = bars(a, days, W, H - 10);
  const top = Math.max(1, ...days.map((d) => (a.days[d] ? a.days[d][0] : 0)));
  for (const b of bs) {
    const link = el("a", { href: `/holding/${region}/${code}/${b.date}` });
    const title = el("title");
    title.textContent = `${day(b.date)}: ${a.days[b.date] ? mins(a.days[b.date][0]) : "none"}`;
    link.append(title, el("rect", { x: b.x + b.w * 0.1, y: H - Math.max(b.h, 1), width: b.w * 0.8,
      height: Math.max(b.h, 1), class: b.h ? "bar" : "bar zero" }));
    svg.append(link);
  }
  const u = typical(a, days);
  if (u > 0) {
    const y = H - (u / top) * (H - 10);
    svg.append(el("line", { x1: 0, x2: W, y1: y, y2: y, class: "usual" }));
  }
  const first = el("text", { x: 0, y: H + pad - 4, class: "axis" });
  first.textContent = day(days[0], { day: "numeric", month: "short" });
  const lastT = el("text", { x: W, y: H + pad - 4, class: "axis", "text-anchor": "end" });
  lastT.textContent = day(days.at(-1), { day: "numeric", month: "short" });
  const topT = el("text", { x: 2, y: 10, class: "axis" });
  topT.textContent = mins(top);
  svg.append(first, lastT, topT);
  box.append(svg);
}

function hoursChart(box, spots, tz) {
  const hours = Array(24).fill(0);
  for (const s of spots) s[5].forEach((m, h) => (hours[h] += m));
  if (!hours.some((m) => m > 0)) {
    box.innerHTML = `<p class="muted">No holds in the last ${WINDOW} days.</p>`;
    return;
  }
  const W = 680, H = 90, pad = 18, top = Math.max(...hours), w = W / 24;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H + pad}`, role: "img", "aria-label": "Minutes held by hour of day" });
  hours.forEach((m, h) => {
    const bh = (m / top) * (H - 4);
    const r = el("rect", { x: h * w + w * 0.1, y: H - Math.max(bh, 1), width: w * 0.8, height: Math.max(bh, 1),
      class: m ? "bar" : "bar zero" });
    const title = el("title");
    title.textContent = `${String(h).padStart(2, "0")}:00: ${mins(m)} over ${WINDOW} days`;
    r.append(title);
    svg.append(r);
    if (h % 3 === 0) {
      const t = el("text", { x: h * w + w / 2, y: H + pad - 4, class: "axis", "text-anchor": "middle" });
      t.textContent = String(h).padStart(2, "0");
      svg.append(t);
    }
  });
  box.append(svg);
  box.insertAdjacentHTML("beforeend", `<p class="muted">Local time (${esc(tz.replace(/_/g, " "))}), by when each hold
    began, over the last ${WINDOW} days.</p>`);
}

// the region's basemap (coast, state lines, runways, airport codes) cropped round the spots, in projection metres
async function spotsMap(box, region, spots, a) {
  let bm = null;
  try {
    bm = await gz(`/data/basemap-${region}.json.gz`);
  } catch { /* the spots alone */ }
  const pts = spots.map((s) => [s.x, s.y]);
  if (a.x != null) pts.push([a.x, a.y]);
  let [x0, y0, x1, y1] = crop(pts, 0.15, 60000);
  const aspect = 680 / 420;  // widen or heighten to the drawing's shape
  const w = x1 - x0, h = y1 - y0;
  if (w / h < aspect) { const d = (h * aspect - w) / 2; x0 -= d; x1 += d; } else { const d = (w / aspect - h) / 2; y0 -= d; y1 += d; }
  const svg = el("svg", { viewBox: `${x0} ${-y1} ${x1 - x0} ${y1 - y0}`, role: "img",
    "aria-label": `Holding spots near ${a.name}` });
  const inBox = (x, y, m) => x >= x0 - m && x <= x1 + m && y >= y0 - m && y <= y1 + m;
  if (bm) {
    for (const [layer, cls] of [["coast", "coast"], ["states", "states"], ["runways", "runway"]]) {
      const L = bm.layers[layer];
      if (!L || !L.starts.length) continue;
      let d = "";
      const n = L.xy.length / 2;
      L.starts.forEach((s, i) => {
        const e = i + 1 < L.starts.length ? L.starts[i + 1] : n;
        let near = false;
        for (let k = s; k < e && !near; k++) near = inBox(L.xy[2 * k], L.xy[2 * k + 1], (x1 - x0) * 0.2);
        if (!near) return;
        for (let k = s; k < e; k++) d += `${k === s ? "M" : "L"}${L.xy[2 * k]} ${-L.xy[2 * k + 1]}`;
      });
      if (d) svg.append(el("path", { d, class: cls }));
    }
  }
  const r0 = (x1 - x0) / 60;
  for (const s of spots.slice().sort((p, q) => q.share - p.share)) {
    const c = el("circle", { cx: s.x, cy: -s.y, r: r0 * Math.max(0.35, Math.sqrt(s.share) * 2.2), class: "spot" });
    const title = el("title");
    title.textContent = `${Math.round(s.share * 100)}% of the minutes, ${feet(s.lo, s.hi)}`;
    c.append(title);
    svg.append(c);
  }
  if (bm) {
    for (const [code, x, y] of bm.airports) {
      if (!inBox(x, y, 0)) continue;
      const t = el("text", { x: x + r0 * 0.8, y: -y + r0 * 0.4, class: "code", "font-size": r0 * 1.6 });
      t.textContent = code;
      svg.append(el("circle", { cx: x, cy: -y, r: r0 * 0.25, class: "airport" }), t);
    }
  }
  box.append(svg);
}

// --- one area's day -----------------------------------------------------------------------------------------------

async function areaDay(region, code, date) {
  const ix = await load(region);
  const a = ix.areas[code];
  const name = a ? a.name : code.toUpperCase();
  setCrumbs([`<a href="/holding/${region}">${esc(regionNames[region] || region)}</a>`,
    a ? `<a href="/holding/${region}/${code}">${esc(code.toUpperCase())}</a>` : esc(code.toUpperCase()), date]);
  document.title = `${name}, ${day(date)} - Flight Patterns`;
  if (!ix.files[date]) return missing(`No holding data for ${day(date)} in ${regionNames[region] || region}.`);
  const k = ix.days.indexOf(date);
  const nav = [k > 0 ? `<a href="/holding/${region}/${code}/${ix.days[k - 1]}">‹ ${day(ix.days[k - 1], { day: "numeric", month: "short" })}</a>` : "",
    k + 1 < ix.days.length ? `<a href="/holding/${region}/${code}/${ix.days[k + 1]}">${day(ix.days[k + 1], { day: "numeric", month: "short" })} ›</a>` : ""];
  const d = (await json(`${base(region)}/${ix.files[date]}`)).areas[code];
  const head = `<h2 class="title">${esc(name)}, ${day(date)}</h2><p class="daynav">${nav.join(" ")}</p>`;
  if (!d) {
    page.innerHTML = `${head}<p class="lede">No holding counted here that day.</p>`;
    return;
  }
  const u = d.usual;
  const row = (label, v, uv, fmt) => `<tr><th>${label}</th><td class="n">${fmt(v)}</td>
    <td class="n muted">${uv == null ? "" : `usual ${fmt(uv)}`}</td></tr>`;
  const list = (o) => Object.entries(o).map(([c, n]) => `${esc(c)} ${n}`).join(", ") || "none known";
  page.innerHTML = `${head}
    ${d.image ? `<a class="still" href="${base(region)}/${d.image}"><img src="${base(region)}/${d.image}"
      alt="Holding near ${esc(name)} on ${day(date)}: holding aircraft coloured by altitude, other traffic in grey"></a>
      <p class="muted">Holding aircraft from an hour before the busiest moment, coloured by altitude until they land;
      other traffic in grey.</p>` : ""}
    <table class="figures">
      ${row("Minutes held", d.minutes, u && u.minutes, mins)}
      ${row("Flights that held", d.flights, u && u.flights, (v) => num(v))}
      ${row("Most at once", d.peak, u && u.peak, (v) => num(v))}
      <tr><th>Busiest at</th><td class="n">${clock(d.peak_t, d.tz)}</td><td></td></tr>
      <tr><th>Landed</th><td colspan="2">${list(d.landings)}</td></tr>
      ${Object.keys(d.diverted).length ? `<tr><th>Elsewhere</th><td colspan="2">${list(d.diverted)}</td></tr>` : ""}
    </table>
    <h3>Longest holds</h3>
    <table class="flights"><thead><tr><th>Callsign</th><th>Type</th><th>From</th><th>To</th><th class="n">Held</th>
      <th class="n">Turns</th><th>Altitude</th><th class="n">From</th></tr></thead><tbody>
    ${d.top.map((f) => `<tr><td class="mono"><a href="${esc(f.player)}" title="Open in the player">${esc(f.callsign)}</a></td>
      <td class="mono">${esc(f.type || "")}</td><td class="mono">${esc(f.origin || "?")}</td>
      <td class="mono">${esc(f.dest || "?")}</td><td class="n">${mins(f.minutes)}</td><td class="n">${f.turns}</td>
      <td>${feet(f.alt_min, f.alt_max)}</td><td class="n">${clock(f.t0, d.tz)}</td></tr>`).join("")}
    </tbody></table>
    <p class="muted">Times are local (${esc(d.tz.replace(/_/g, " "))}). A callsign opens the player paused in the
    middle of that hold.</p>`;
}

function missing(text) {
  setCrumbs([]);
  page.innerHTML = `<p class="lede">${esc(text)}</p><p><a href="/holding">All holding</a></p>`;
}

// --- start --------------------------------------------------------------------------------------------------------

async function main() {
  try {
    const regions = await json("/regions.json");
    for (const [k, r] of Object.entries(regions)) regionNames[k] = r.name;
  } catch { /* codes will do */ }
  const { region, code, date } = route(location.pathname);
  try {
    if (region && !REGIONS.includes(region)) missing(`Holding isn't measured for ${region}.`);
    else if (code && date) await areaDay(region, code, date);
    else if (code) await area(region, code);
    else await front(region);
  } catch (e) {
    console.error(e);
    missing("The holding data couldn't be loaded.");
  }
}
main();
