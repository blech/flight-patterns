// The runway switch page: airports, then an airport's switches, then one switch. The choice lives in the
// hash (#SFO, #SFO/2026-11-13T06:10, airport local time) so a switch can be linked to and Back works.
const DATA = JSON.parse(document.getElementById("data").textContent);
const main = document.querySelector("main");
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const airports = DATA.regions.flatMap((r) => r.airports);
const find = (code) => airports.find((a) => a.code === code);
const crumbs = (...parts) => `<nav class="crumbs">${[`<a href="#">Runway switches</a>`, ...parts].join(" › ")}</nav>`;

function home() {
  return DATA.regions.map((r) => `<h2>${esc(r.label)}</h2><ul class="list">` + r.airports.map((a) =>
    `<li><a href="#${esc(a.code)}"><span class="mono">${esc(a.code)}</span><span class="grow">${esc(a.name)}</span>
     <span class="meta">${a.events.length} switch${a.events.length === 1 ? "" : "es"}</span></a></li>`).join("") +
    `</ul>`).join("");
}

function airport(a) {
  return crumbs(`<span class="mono">${esc(a.code)}</span>`) + `<h1>${esc(a.code)} · ${esc(a.name)}</h1>` +
    `<ul class="list">` + a.events.map((e) =>
      `<li><a href="#${esc(a.code)}/${esc(e.id)}"><span class="mono">${esc(e.when)}</span>
       <span class="mono grow">${esc(e.from)} → ${esc(e.to)}</span><span class="meta">${esc(e.changeover)}</span></a></li>`
    ).join("") + `</ul>`;
}

function detail(a, i) {
  const e = a.events[i], prev = a.events[i - 1], next = a.events[i + 1];
  const step = (x, label) => x ? `<a href="#${esc(a.code)}/${esc(x.id)}">${label}</a>` : "";
  const player = e.published === false
    ? `<span class="player off">${esc(e.data)} isn't in the player</span>`
    : `<a class="player" href="${esc(e.url)}">Open in the player at ${esc(e.player_at)} ↗</a>`;
  return crumbs(`<a href="#${esc(a.code)}" class="mono">${esc(a.code)}</a>`, `<span class="mono">${esc(e.when)}</span>`) +
    `<span class="step">${step(prev, "← earlier")}${step(next, "later →")}</span>` +
    `<h1><span class="mono">${esc(a.code)} ${esc(e.from)} → ${esc(e.to)}</span> · ${esc(e.span)}</h1>` +
    `<p class="meta">${esc(e.changeover)} · before <span class="mono">${esc(e.before)}</span>
     · after <span class="mono">${esc(e.after)}</span></p>` +
    `<div class="pair">` + ["before", "after"].map((w, k) =>
      `<figure><img src="${esc(e.stills[k])}" alt="${w}"><figcaption>${w}: ${esc(e.windows[k])}</figcaption></figure>`
    ).join("") + `</div>` + `<p>${player} <span class="meta mono">${esc(e.url)}</span></p>`;
}

function route() {
  const [code, id] = decodeURIComponent(location.hash.slice(1)).split("/");
  const a = code && find(code);
  const i = a && id ? a.events.findIndex((e) => e.id === id) : -1;
  main.innerHTML = i >= 0 ? detail(a, i) : a ? airport(a) : home();
  document.querySelector("header").hidden = !!a;
  document.title = ["Runway switches", a && a.code, i >= 0 && a.events[i].when].filter(Boolean).reverse().join(" · ");
  window.scrollTo(0, 0);
}

// on a switch, ← and → step through the airport's switches
document.addEventListener("keydown", (ev) => {
  const link = document.querySelector(`.step a:${ev.key === "ArrowLeft" ? "first" : "last"}-child`);
  if ((ev.key === "ArrowLeft" || ev.key === "ArrowRight") && link &&
      link.textContent.includes(ev.key === "ArrowLeft" ? "earlier" : "later")) location.hash = link.hash;
});
addEventListener("hashchange", route);
route();
