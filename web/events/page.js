// The /events page: a sortable, filterable table of every event, per region (web/events-table.js does the work).
import { areaText, dateText, eventPath, filterRows, hoursText, monthText, months, queryFor, readQuery, sortRows,
  spanText } from "/events-table.js";

const $ = (id) => document.getElementById(id);
const DEFAULTS = { region: "us", month: "", airport: "", show: "diverted", sort: "date", dir: "desc" };
const data = {};          // region -> index.json
let state;

const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids);
  return e;
};
const code = (c) => el("span", { className: "code", textContent: c });

function arrivalsTitle(a) {
  return [[a.diverted, "diverted"], [a.turned_back, "turned back"], [a.go_around, "went around"],
    [a.held, "held 10+ minutes"]].filter(([n]) => n).map(([n, w]) => `${n} ${w}`).join(", ");
}

function render() {
  const doc = data[state.region];
  const all = doc ? doc.events : [];
  const month = $("month");
  month.replaceChildren(el("option", { value: "", textContent: "Any" }),
    ...months(all).map((m) => el("option", { value: m, textContent: monthText(m) })));
  month.value = state.month;
  $("airport").value = state.airport;
  $("show").value = state.show;
  $("region").value = state.region;

  const rows = sortRows(filterRows(all, state), state.sort, state.dir);
  $("events").tBodies[0].replaceChildren(...rows.map((r) => {
    const dep = r.departures.to_short;
    return el("tr", {},
      el("td", {}, el("a", { href: eventPath(state.region, r), textContent: dateText(r.day) })),
      el("td", { title: r.areas.join("; ") }, areaText(r.areas)),
      el("td", {}, ...r.airports.flatMap((c, i) => (i ? [" ", code(c)] : [code(c)]))),
      el("td", { className: "span" }, spanText(r.start, r.end, r.tz)),
      el("td", { className: "num" }, hoursText(r.start, r.end)),
      el("td", { className: "num", title: arrivalsTitle(r.arrivals) }, r.arrivals.total ? String(r.arrivals.total) : "–"),
      el("td", { className: "num", title: dep ? `${dep} fewer than the usual ${r.departures.to_usual}` : "" },
        dep ? `−${dep}` : "–"));
  }));
  for (const th of document.querySelectorAll("th[data-sort]")) {
    const on = th.dataset.sort === state.sort;
    th.setAttribute("aria-sort", on ? (state.dir === "asc" ? "ascending" : "descending") : "none");
  }
  $("count").textContent = doc ? `${rows.length} of ${all.length} events` : "";
  $("status").textContent = doc ? (rows.length ? "" : "No events match.") : "No events for this region yet.";
  history.replaceState(null, "", location.pathname + queryFor(state, DEFAULTS));
}

async function load() {
  const names = await (await fetch("/regions.json")).json();
  const found = await Promise.all(Object.keys(names).map(async (r) => {
    const res = await fetch(`/data/events/${r}/index.json`, { cache: "no-cache" });
    if (!res.ok) return null;
    data[r] = await res.json();
    return r;
  }));
  const regions = found.filter(Boolean);
  $("region").replaceChildren(...regions.map((r) => el("option", { value: r, textContent: names[r].name })));
  state = readQuery(location.search, DEFAULTS);
  if (!data[state.region]) state.region = regions[0] || DEFAULTS.region;
  render();
}

$("region").addEventListener("change", (e) => { state = { ...state, region: e.target.value, month: "" }; render(); });
$("month").addEventListener("change", (e) => { state.month = e.target.value; render(); });
$("show").addEventListener("change", (e) => { state.show = e.target.value; render(); });
$("airport").addEventListener("input", (e) => { state.airport = e.target.value; render(); });
for (const th of document.querySelectorAll("th[data-sort]")) {
  th.tabIndex = 0;
  const pick = () => {
    const k = th.dataset.sort;
    state.dir = state.sort === k && state.dir === "desc" ? "asc" : "desc";
    state.sort = k;
    render();
  };
  th.addEventListener("click", pick);
  th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
}
load();
