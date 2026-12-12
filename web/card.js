// The words on the selected flight's card, and the time format it shares with the rest of the page.

const formats = new Map();  // making an Intl formatter is slow, and the card asks every frame
function format(tz, zone) {
  const key = tz + zone;
  if (!formats.has(key)) {
    formats.set(key, new Intl.DateTimeFormat("en-US", {
      timeZone: tz, hour: "numeric", minute: "2-digit", timeZoneName: zone ? "short" : undefined,
    }));
  }
  return formats.get(key);
}

// a time of day in the map's zone, as the clock writes it: 2:02 PM, or with ISO dates always UTC, 19:02Z
export function timeText(ms, tz, dates, zone = false) {
  return dates === "iso" ? new Date(ms).toISOString().slice(11, 16) + "Z" : format(tz, zone).format(ms);
}

// between the two minutes shown, so it agrees with them
export function durationText(startMs, endMs) {
  const min = Math.floor(endMs / 60e3) - Math.floor(startMs / 60e3);
  return min < 60 ? `${min}m` : `${Math.floor(min / 60)}h ${min % 60}m`;
}

export function seenText(startMs, endMs, tz, dates) {
  return `Seen ${timeText(startMs, tz, dates)} to ${timeText(endMs, tz, dates, true)}, ${durationText(startMs, endMs)}`;
}

// feet, or null where unknown; the exports hold altitude in steps of 200 ft
export function altText(now, highest) {
  const ft = (a) => `${(Math.round(a / 200) * 200).toLocaleString("en-US")} ft`;
  if (highest === null) return "Altitude unknown";
  return now === null ? `Highest ${ft(highest)}` : `${ft(now)} now, highest ${ft(highest)}`;
}

// a row of the flights table as text: "?" for an airport that wasn't seen, "" for no callsign or type
export function flightInfo(flights, row) {
  const { columns, dicts } = flights;
  const airport = (i) => dicts.airports[i] ?? "?";
  return {
    callsign: columns.callsign?.[row] ?? "", from: airport(columns.origin[row]), to: airport(columns.dest[row]),
    type: dicts.types[columns.type[row]] ?? "",
  };
}
