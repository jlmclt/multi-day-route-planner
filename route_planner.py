#!/usr/bin/env python3
"""Plan a driving trip with many stops over one or more days.

    route-planner stops.csv --days 3 --start "38.8977,-77.0365"

Give it a list of places. It works out which places to visit on which day and in what order, keeping
each day inside the limits you set: hours per day, opening hours, a time to be back, and a different
place to sleep each night. Places that do not fit are listed, not silently lost.

Drive times come from an OSRM server (https://project-osrm.org). The order is found with Google OR-Tools.
"""
import argparse
import csv
import http.client
import itertools
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

PUBLIC_OSRM = "https://router.project-osrm.org"
PUBLIC_OSRM_LIMIT = 100          # most points the public server accepts in one table
USER_AGENT = "multi-day-route-planner/1.1.3"
NO_ROAD = 10_000_000             # seconds; stands for "no road between these two"
MAX_LINK_POINTS = 11             # Google Maps links take a start, an end and up to 9 stops between

# The results page. MapLibre GL JS draws the map; OpenFreeMap serves it, free and without a key.
PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="multi-day-route-planner">
<title>Trip plan</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/maplibre-gl@5.24.2/dist/maplibre-gl.css"
  integrity="sha384-uTttxo/aOKbdE5RlD/SPzSDoDmNvGlUYPjONi2MN/b7c9HPSvW07OIuyP7uL6jxK" crossorigin="anonymous">
<script src="https://cdn.jsdelivr.net/npm/maplibre-gl@5.24.2/dist/maplibre-gl.js"
  integrity="sha384-X6kbdejl82fAIaiA17OIV7LfhWyT6rQvwuUjE6h1+vcrMM+DMjVkzy6lgHDrNksF" crossorigin="anonymous"></script>
<style>
  body { margin: 0; display: grid; grid-template-columns: 340px 1fr; height: 100vh; font: 14px/1.45 system-ui, sans-serif; color: #222; }
  #list { overflow-y: auto; padding: 4px 18px 24px; border-right: 1px solid #ddd; }
  section { border-bottom: 1px solid #e5e5e5; padding: 14px 0; }
  h2 { font-size: 16px; margin: 0; }
  h2 label { display: flex; align-items: center; gap: 8px; cursor: pointer; }
  .facts { color: #666; margin: 2px 0 8px; }
  ol { list-style: none; margin: 0 0 8px; padding: 0; }
  li { padding: 3px 0; overflow-wrap: anywhere; }
  .stop { display: flex; align-items: baseline; gap: 10px; width: 100%; border: 0; padding: 5px 0; color: inherit;
    background: none; font: inherit; text-align: left; cursor: pointer; }
  .stop:hover, .stop[aria-current] { background: #e8f2ff; }
  :focus-visible { outline: 2px solid #0b62c4; outline-offset: 2px; }
  #map { position: relative; background: #edf2f6; }
  #notice { position: absolute; z-index: 2; top: 8px; left: 8px; max-width: calc(100% - 90px);
    margin: 0; padding: 10px; color: #223851; background: #fff; }
  footer { padding: 12px 0; color: #555; font-size: 12px; }
  time { color: #666; font-variant-numeric: tabular-nums; white-space: nowrap; }
  a { color: #0b62c4; display: inline-block; margin-right: 12px; }
  .number { box-sizing: border-box; flex: none; width: 24px; height: 24px; border: 2px solid #fff; border-radius: 50%; color: #fff;
    font: bold 12px/20px system-ui, sans-serif; text-align: center; box-shadow: 0 1px 3px #0006; cursor: pointer; }
  @media (max-width: 760px) { body { grid-template: 55vh auto / minmax(0, 1fr); height: auto; } #map { order: -1; } #list { border: 0; } }
  @media print {
    body { display: block; height: auto; font-size: 11pt; }
    #map, #list input, #list section a { display: none; }
    #list { padding: 0; border: 0; overflow: visible; }
    h2, .facts { break-after: avoid; }
    h2 span { color: #111 !important; }
    li { break-inside: avoid; }
    .number { background: none !important; border: 1px solid #555; color: #111; box-shadow: none; }
    .stop { background: none; padding: 0; }
  }
</style>
</head>
<body>
<main id="list" aria-label="Trip plan"></main>
<div id="map"></div>
<script>
const { days, skipped } = __DATA__;
const COLORS = ["#d1495b", "#00798c", "#c77700", "#4a7c59", "#7d4f9e", "#30638e", "#a0522d", "#4d4d4d"];
const make = (tag, props, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const badge = (text, color) => {
  const node = make("span", { className: "number" }, String(text));
  node.style.background = color;
  return node;
};

// With no connection, or in a browser that cannot draw it, there is no map; the timetable below still works.
const notice = make("p", { id: "notice", role: "status" }, "Loading map…");
const unavailable = () => {
  notice.hidden = false;
  notice.textContent = "Map unavailable. You can still use the stop list and timetable.";
};
let map = null;
try {
  const bounds = new maplibregl.LngLatBounds();
  for (const day of days) for (const [lat, lon] of day.line) bounds.extend([lon, lat]);
  for (const stop of skipped) bounds.extend([stop.lon, stop.lat]);
  map = new maplibregl.Map({
    container: "map", style: "https://tiles.openfreemap.org/styles/liberty", bounds, fitBoundsOptions: { padding: 50, maxZoom: 14 },
  });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }));
  map.on("error", unavailable);
  map.on("load", () => { notice.hidden = true; });
} catch {
  map = null;
  unavailable();
}
document.getElementById("map").append(notice);

function stopButton(lat, lon, ...content) {
  const button = make("button", { type: "button", className: "stop" }, ...content);
  button.onclick = (event) => {
    document.querySelector(".stop[aria-current]")?.removeAttribute("aria-current");
    button.setAttribute("aria-current", "true");
    if (!map) return;
    map.flyTo({ center: [lon, lat], zoom: Math.max(map.getZoom(), 11) });
    if (event.detail && matchMedia("(max-width: 760px)").matches) document.getElementById("map").scrollIntoView();
  };
  return button;
}

const pin = (element, lat, lon, text) =>
  map && new maplibregl.Marker({ element }).setLngLat([lon, lat]).setPopup(new maplibregl.Popup({ offset: 16 }).setText(text)).addTo(map);

for (const day of days) {
  const color = COLORS[(day.day - 1) % COLORS.length];
  const pins = [];
  for (const [lat, lon] of [day.start, day.end]) {
    const home = badge("\u2302", "#222");
    pins.push(home);
    pin(home, lat, lon, "A day starts or ends here");
  }
  const shown = make("input", { type: "checkbox", checked: true });
  const rows = day.visits.map((visit, i) => {
    const mark = badge(i + 1, color);
    mark.style.zIndex = 1;                                             // above a hotel at the same spot
    pins.push(mark);
    pin(mark, visit.lat, visit.lon, `Day ${day.day}, stop ${i + 1}: ${visit.name}, ${visit.begin}-${visit.leave}`);
    const button = stopButton(visit.lat, visit.lon, badge(i + 1, color),
      make("time", {}, `${visit.begin}-${visit.leave}`), make("span", { dir: "auto" }, visit.name));
    button.addEventListener("click", () => { if (!shown.checked) shown.click(); });
    return make("li", {}, button);
  });
  shown.onchange = () => {
    for (const node of pins) node.style.display = shown.checked ? "" : "none";
    if (map && map.getLayer(`day${day.day}`)) map.setLayoutProperty(`day${day.day}`, "visibility", shown.checked ? "visible" : "none");
  };
  const title = make("span", {}, `Day ${day.day}`);
  title.style.color = color;
  document.getElementById("list").append(make("section", {},
    make("h2", {}, make("label", {}, shown, title)),
    make("p", { className: "facts" }, `${day.driving} driving, back at ${day.back}` +
      (day.on_roads ? "" : ". The line on the map is straight: the roads could not be loaded.")),
    make("ol", {}, ...rows),
    ...day.links.map((href, i) => make("a", { href, target: "_blank", rel: "noopener" },
      day.links.length > 1 ? `Google Maps, part ${i + 1}` : "Open in Google Maps"))));
  if (map) map.on("load", () => {
    map.addSource(`day${day.day}`, { type: "geojson", data: { type: "Feature", properties: {},
      geometry: { type: "LineString", coordinates: day.line.map(([lat, lon]) => [lon, lat]) } } });
    map.addLayer({ id: `day${day.day}`, type: "line", source: `day${day.day}`,
      layout: { "line-join": "round", "line-cap": "round", visibility: shown.checked ? "visible" : "none" },
      paint: { "line-color": color, "line-width": 4, "line-opacity": 0.8 } });
  });
}
if (skipped.length) {
  document.getElementById("list").append(make("section", {}, make("h2", {}, "Left out"),
    make("ol", {}, ...skipped.map((stop) => make("li", {}, stopButton(stop.lat, stop.lon, `${stop.name}: ${stop.why}. ${stop.advice}`))))));
  for (const stop of skipped) pin(badge("\u2013", "#888"), stop.lat, stop.lon, `Left out: ${stop.name}, ${stop.why}`);
}
document.getElementById("list").append(make("footer", {}, "Routing by OSRM · Road data © ",
  make("a", { href: "https://www.openstreetmap.org/copyright" }, "OpenStreetMap contributors")));
</script>
</body>
</html>
"""


class PlanError(Exception):
    """A problem the person running the tool can fix; shown without a traceback."""


# ---------- reading what the user typed ----------

def parse_point(text):
    """'38.8977, -77.0365' -> (38.8977, -77.0365). Latitude first, as Google Maps copies it."""
    try:
        lat, lon = (float(part) for part in text.split(","))
    except ValueError:
        raise PlanError(f"'{text.strip()}' is not a point. Write it as latitude,longitude, for example 38.8977,-77.0365")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise PlanError(f"'{text.strip()}' is not on the map. Latitude comes first, then longitude")
    return lat, lon


def parse_clock(text):
    """'08:30' -> seconds after midnight."""
    match = re.fullmatch(r"\s*(\d{1,2}):([0-5]\d)\s*", text)
    if not match or int(match[1]) > 23:
        raise PlanError(f"'{text.strip()}' is not a time. Use the 24-hour form, for example 08:30")
    return int(match[1]) * 3600 + int(match[2]) * 60


def clock(seconds):
    """Seconds after midnight -> '08:30'; a time after midnight reads '00:15 (+1)'."""
    minutes = int(seconds // 60)
    next_day = minutes // 1440
    return f"{minutes // 60 % 24:02d}:{minutes % 60:02d}" + (f" (+{next_day})" if next_day else "")


def clock_rounded_up(seconds):
    return clock(math.ceil(seconds / 60) * 60)


def duration(seconds):
    minutes = round(seconds / 60)
    return f"{minutes // 60} h {minutes % 60:02d} min"


def read_stops(path, reschedule=False, include_lines=False):
    """Read a CSV with the columns name, lat and lon. Optionally select only missed and skipped visits."""
    other_names = {"must_visit": "required", "latitude": "lat", "longitude": "lon", "lng": "lon", "long": "lon"}
    try:
        with open(path, newline="", encoding="utf-8-sig") as handle:
            table = csv.reader(handle, strict=True)
            header = [other_names.get(c.strip().lower(), c.strip().lower()) for c in next(table, [])]
            if len(header) == 1 and ";" in header[0]:
                raise PlanError(f"{path} has semicolons between its columns. Save it with commas, and with numbers written 48.85, not 48,85")
            missing = [c for c in ("name", "lat", "lon") if c not in header]
            if missing:
                raise PlanError(f"{path} needs a first row with the columns name, lat and lon (missing: {', '.join(missing)})")
            fields = ["name", "lat", "lon", "open_hours", "visit_minutes", "required", "closed_days"]
            if reschedule:
                if "status" not in header:
                    raise PlanError("--reschedule needs a status column. Use a file created with --save-stops")
                fields.append("status")
            if any(header.count(c) > 1 for c in fields):
                raise PlanError(f"{path} has two columns for the same thing. Use each field only once")
            stops = []
            last_line = table.line_num
            for cells in table:
                line, last_line = last_line + 1, table.line_num
                if not any(cell.strip() for cell in cells):
                    continue
                if len(cells) > len(header) or any(cell.strip() and not column for column, cell in zip(header, cells)):
                    raise PlanError(f"{path}, line {table.line_num}: more columns than the first row names. Put quotes around a name "
                                    "that has a comma in it, and write numbers with a point: 48.85, not 48,85")
                row = dict(zip(header, cells))
                if reschedule:
                    status = row.get("status", "").strip().lower()
                    if status in ("scheduled", "completed"):
                        continue
                    if status not in ("missed", "skipped"):
                        raise PlanError(f"{path}, line {table.line_num}: status must be missed, skipped, scheduled or completed")
                try:
                    lat, lon = parse_point(f"{row.get('lat', '')},{row.get('lon', '')}")
                except PlanError as problem:
                    raise PlanError(f"{path}, line {table.line_num}: {problem}")
                name = " ".join(re.sub("[\x00-\x1f\x7f\ufffe\uffff]", " ", row.get("name", "")).split())     # no line breaks or control characters
                options = {key: row[key].strip() for key in fields[3:] if key != "status" and row.get(key, "").strip()}
                if include_lines:
                    options["line"] = line
                stops.append({"name": name or f"Stop {len(stops) + 1}", "lat": lat, "lon": lon, **options})
    except OSError as problem:
        raise PlanError(f"Could not open {path}: {problem.strerror}")
    except csv.Error as problem:
        raise PlanError(f"{path} could not be read near line {table.line_num}: {problem}. Look for a quote mark that is never closed")
    except UnicodeDecodeError:
        raise PlanError(f"{path} is not saved as UTF-8. In a spreadsheet program choose 'CSV UTF-8' when saving")
    if not stops and reschedule:
        raise PlanError("No missed or skipped stops to reschedule")
    if not stops:
        raise PlanError(f"{path} has no stops in it")
    return stops


def weekday(text):
    for index, name in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")):
        if text.strip().lower() in (name, name[:3]):
            return index
    raise PlanError(f"Unknown weekday '{text}'. Use Mon, Tue, Wed, Thu, Fri, Sat or Sun")


def closed_days(text, count, first):
    """Return zero-based day indices, so the same set can restrict routing and solo checks."""
    closed = set()
    for part in re.split("[;,]", text) if text else ():
        value = part.strip()
        if re.fullmatch("[1-9][0-9]{0,8}", value):
            if int(value) <= count:
                closed.add(int(value) - 1)
        else:
            day = weekday(value)
            if first is None:
                raise PlanError("Weekdays in closed_days require --first-weekday")
            closed.update(range((day - first) % 7, count, 7))
    return sorted(closed)


def stop_limits(stops, args, leave_at, day_seconds):
    """Validate the trip locally and keep effective values for a later reschedule."""
    def window(hours):
        if hours is None:
            return 0, day_seconds
        opening, dash, closing = hours.partition("-")
        if not dash:
            raise PlanError("Write --open-hours or open_hours as HH:MM-HH:MM, for example 09:00-17:00")
        first, last = parse_clock(opening), parse_clock(closing)
        if first >= last:
            raise PlanError("Opening time must be earlier than closing time")
        return max(0, first - leave_at), min(day_seconds, last - leave_at)

    window(args.open_hours)
    first_day = weekday(args.first_weekday) if args.first_weekday is not None else None
    visits, opens, closes, active, excluded = [], [], [], [], []
    for number, stop in enumerate(stops, 1):
        label = f"Stop {number} ({stop['name']}, CSV line {stop['line']})"
        hours = stop.get("open_hours", args.open_hours)
        try:
            first, last = window(hours)
            required = stop.get("required", "no").lower()
            if required not in ("yes", "no", "true", "false", "1", "0"):
                raise PlanError("required must be yes or no")
            stop["required"] = required in ("yes", "true", "1")
            stop["closed"] = closed_days(stop.get("closed_days", ""), args.days, first_day)
            minutes = float(stop.get("visit_minutes", args.visit_minutes))
            if not 0 <= minutes <= 1440:
                raise ValueError
        except ValueError:
            raise PlanError(f"{label}: visit_minutes must be between 0 and 1440")
        except PlanError as problem:
            raise PlanError(f"{label}: {problem}")
        seconds = round(minutes * 60)
        stop.update(open_hours=hours or "", visit_minutes=minutes)
        reason = None
        if last <= first or seconds > last - first:
            reason = "the day and opening hours leave no time for this visit"
            advice = "Adjust departure, opening hours, day length or visit duration."
        elif len(stop["closed"]) == args.days:
            reason = "closed on every trip day"
            advice = "Change the trip days or check closed_days."
        if reason:
            if stop["required"]:
                raise PlanError(f"Required {label}: {reason}. {advice}")
            excluded.append({**stop, "why": reason, "advice": advice})
            continue
        active.append(stop)
        visits.append(seconds)
        opens.append(first)
        closes.append(last)
    for item in excluded:
        print(f"Left out: {item['name']} (CSV line {item['line']}): {item['why']}. {item['advice']}")
    if not active:
        details = [f"{s['name']} (CSV line {s['line']}): {s['why']}" for s in excluded]
        raise PlanError("No eligible visits. " + "; ".join(details))
    return active, excluded, visits, opens, closes


# ---------- drive times ----------

def ask_osrm(url):
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.load(response)
    except urllib.error.HTTPError as problem:
        try:
            detail = json.load(problem)["message"]
        except (ValueError, TypeError, KeyError, OSError, http.client.HTTPException):
            detail = ""
        raise PlanError(f"The routing server answered {problem.code}. {detail}".strip())
    except (OSError, ValueError, http.client.HTTPException) as problem:
        raise PlanError(f"Could not reach the routing server: {getattr(problem, 'reason', problem)}")


def understood(read):
    """Run `read` on a server's answer; anything missing or malformed in it becomes a plain message."""
    try:
        return read()
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise PlanError("The routing server sent an answer this tool does not understand. Is --osrm-url an OSRM server?")


def as_path(points):
    return ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)     # OSRM wants longitude first


def drive_times(points, osrm_url):
    """Seconds by road from every point to every other point, and how many metres each point is from a road."""
    answer = ask_osrm(f"{osrm_url}/table/v1/driving/{as_path(points)}?annotations=duration")

    def seconds(t):
        if t is None:
            return NO_ROAD
        if type(t) not in (int, float) or not 0 <= t < NO_ROAD:
            raise ValueError
        return math.ceil(t)

    def read():
        times = [[seconds(t) for t in row] for row in answer["durations"]]
        if [len(row) for row in times] != [len(points)] * len(points):
            raise ValueError
        return times, [float(place.get("distance", 0)) for place in answer.get("sources", [])]
    return understood(read)


def road_line(points, osrm_url):
    """The road through these points in order, as [(lat, lon), ...] for drawing."""
    answer = ask_osrm(f"{osrm_url}/route/v1/driving/{as_path(points)}?overview=full&geometries=geojson")

    def read():
        line = [(float(lat), float(lon)) for lon, lat in answer["routes"][0]["geometry"]["coordinates"]]
        if len(line) < 2 or not all(abs(lat) <= 90 and abs(lon) <= 180 for lat, lon in line):
            raise ValueError
        return line
    return understood(read)


def straight_line_times(points, kmh=40):
    """A rough stand-in for drive_times that needs no server. Real roads are longer; use it only to try things out."""
    def seconds(a, b):
        lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
        h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
        return math.ceil(2 * 6371 * math.asin(math.sqrt(h)) / kmh * 3600)
    return [[seconds(a, b) for b in points] for a in points]


# ---------- planning ----------

def per_stop(value, count):
    """Accept either the same limit for every visit or a list in input order."""
    return [value] * count if isinstance(value, (int, float)) else value


def plan_days(times, stop_count, bases, day_seconds, visit_seconds, opens=0, closes=None, solve_seconds=10,
              *, balance_days=False, closed=None, required=()):
    """Choose the day and the order for every stop.

    times      seconds between all points: the stops first, then the places where days start and end
    bases      one (start, end) pair of point numbers per day
    opens, closes   opening hours in seconds after setting off; a visit has to fit inside them

    Returns (a list of stop numbers for each day, the stops that did not fit).
    """
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2

    for day, (start, end) in enumerate(bases, 1):
        if times[start][end] >= NO_ROAD:
            raise PlanError(f"Day {day} cannot be driven: no road goes from its start to its end")
        if times[start][end] > day_seconds:
            raise PlanError(f"Day {day} cannot be driven: going from its start to its end takes longer than the day allows")
    visits = per_stop(visit_seconds, stop_count)
    earliest = per_stop(opens, stop_count)
    closing = per_stop(day_seconds if closes is None else closes, stop_count)
    latest = [min(day_seconds, closing[i]) - visits[i] for i in range(stop_count)]
    if any(last < first for first, last in zip(earliest, latest)):
        raise PlanError("The opening hours leave no time for a visit on any day")

    manager = pywrapcp.RoutingIndexManager(len(times), len(bases), [s for s, _ in bases], [e for _, e in bases])
    routing = pywrapcp.RoutingModel(manager)

    # With opening hours, twenty minutes on the clock weigh as much as one minute of driving.
    # A strict tie-breaker would never act: on real roads the two directions of a loop differ by seconds.
    weight = 20 if any(earliest) else 1
    balance = 10 if balance_days else 0
    penalty = day_seconds * (len(bases) * (weight + 1) + balance * weight) + 1
    if penalty * max(1, stop_count) > 2**63 - 1:
        raise PlanError("The trip is too large for the routing solver. Use fewer days or split the stop list.")
    costs = [[weight * t for t in row] for row in times]
    routing.SetArcCostEvaluatorOfAllVehicles(routing.RegisterTransitMatrix(costs))
    for day, (start, end) in enumerate(bases):
        if start != end:
            routing.SetVehicleUsedWhenEmpty(True, day)  # hotel transfers still cost driving time
    elapsed = [[t + visits[i] for t in row] if i < stop_count else row for i, row in enumerate(times)]
    step = routing.RegisterTransitMatrix(elapsed)
    routing.AddDimension(step, max(earliest, default=0), day_seconds, True, "clock")
    time_of_day = routing.GetDimensionOrDie("clock")
    if weight > 1:
        time_of_day.SetSpanCostCoefficientForAllVehicles(1)
    if balance:
        time_of_day.SetGlobalSpanCostCoefficient(balance * weight)
    # Missing a visit costs more than any feasible combination of driving and time.
    for stop in range(stop_count):
        index = manager.NodeToIndex(stop)
        time_of_day.CumulVar(index).SetRange(earliest[stop], latest[stop])
        if closed:
            for day in closed[stop]:
                routing.VehicleVar(index).RemoveValue(day)
        if stop not in required:
            routing.AddDisjunction([index], penalty)

    settings = pywrapcp.DefaultRoutingSearchParameters()
    settings.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    settings.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    settings.time_limit.FromSeconds(solve_seconds)
    solution = routing.SolveWithParameters(settings)
    if solution is None:
        if required:
            raise PlanError("No plan found with all required visits. Check roads, opening hours and closed days, "
                            "add time or try --solve-seconds 60")
        raise PlanError("No plan was found. Try more days, more hours per day or a larger --solve-seconds")

    days = []
    for day in range(len(bases)):
        order, index = [], solution.Value(routing.NextVar(routing.Start(day)))
        while not routing.IsEnd(index):
            order.append(manager.IndexToNode(index))
            index = solution.Value(routing.NextVar(index))
        days.append(order)
    visited = {stop for order in days for stop in order}
    return days, [stop for stop in range(stop_count) if stop not in visited]


def schedule_day(order, times, start, end, visit_seconds, opens=0):
    """Clock times for one day, in seconds after setting off.

    Returns (visits, back, driving); each visit is (stop, arrive, begin, leave), and begin is later than
    arrive when the place is not open yet.
    """
    earliest = per_stop(opens, len(times))
    lengths = per_stop(visit_seconds, len(times))
    visits, now, driving, here = [], 0, 0, start
    for stop in order:
        driving += times[here][stop]
        arrive = now + times[here][stop]
        begin = max(arrive, earliest[stop])
        now = begin + lengths[stop]
        visits.append((stop, arrive, begin, now))
        here = stop
    return visits, now + times[here][end], driving + times[here][end]


def skip_advice(stop, bases, times, day_seconds, visits, opens, closes, closed=()):
    """Check a solo visit from each day's actual bases. A fit is not a guarantee of a free slot."""
    options = []
    for day, (start, end) in enumerate(bases, 1):
        if day - 1 in closed:
            continue
        drive, back = times[start][stop], times[stop][end]
        if max(drive, back) >= NO_ROAD:
            continue
        finish = max(drive, opens[stop]) + visits[stop]
        if finish <= closes[stop] and finish + back <= day_seconds:
            return f"Fits alone on day {day}. Try --solve-seconds 60 first, then move another visit or add a day with those bases."
        options.append((max(0, finish - closes[stop]), finish + back - day_seconds, day))
    if not options:
        return "Check coordinates and road coverage, or try a different overnight base."
    late, extra, day = min(options)
    if extra > 86400:
        return "The drive is unusually long. Check for swapped latitude and longitude, signs and overnight bases."
    if late and closes[stop] < day_seconds:
        return (f"Even alone on day {day}, the visit ends {math.ceil(late / 60)} min after closing. "
                "Try an earlier departure, a closer starting base or a day with later hours.")
    return (f"Even alone on day {day}, allow {math.ceil(extra / 60)} more min including the return. "
            "Check closing time and the return cutoff, or move the overnight base closer.")


# ---------- results ----------

def unused_names(out, share=False, save_stops=False):
    """Names for the result files that are not in use yet: plan, or else plan-2, plan-3 and so on. Nothing is ever overwritten."""
    kinds = ["csv", "kml", "html"]
    if share:
        kinds.append("share.csv")
    if save_stops:
        kinds.append("private.csv")
    for number in itertools.count(1):
        results = {kind: Path(f"{out}{'' if number == 1 else f'-{number}'}.{kind}") for kind in kinds}
        if not any(path.exists() or path.is_symlink() for path in results.values()):
            return results


def google_links(points):
    """Google Maps directions through the points in order; a long day is split into several links."""
    links = []
    for first in range(0, len(points) - 1, MAX_LINK_POINTS - 1):
        part = [f"{lat:.6f},{lon:.6f}" for lat, lon in points[first:first + MAX_LINK_POINTS]]
        link = f"https://www.google.com/maps/dir/?api=1&travelmode=driving&origin={quote(part[0])}&destination={quote(part[-1])}"
        if part[1:-1]:
            link += f"&waypoints={quote('|'.join(part[1:-1]))}"
        links.append(link)
    return links


def create_result(path, flags):
    """Restrict permissions at creation, before writing even the first byte."""
    return os.open(path, flags, 0o600)


def write_csv(path, plan):
    with open(path, "x", opener=create_result, newline="", encoding="utf-8-sig") as handle:      # the BOM lets Excel read accents
        out = csv.writer(handle)
        out.writerow(["day", "order", "name", "arrive", "visit from", "visit until", "lat", "lon"])
        for day in plan:
            for number, visit in enumerate(day["visits"], 1):
                out.writerow([day["day"], number, visit["name"], visit["arrive"], visit["begin"], visit["leave"],
                              visit["lat"], visit["lon"]])


def write_share(path, plan):
    """Only the day, generated stop number and visit times leave the driver’s plan."""
    with open(path, "x", opener=create_result, newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(["day", "stop", "visit from", "visit until"])
        for day in plan:
            for number, visit in enumerate(day["visits"], 1):
                out.writerow([day["day"], number, visit["begin"], visit["leave"]])


def write_private(path, stops, days):
    scheduled = {stop: (day, number) for day, order in enumerate(days, 1) for number, stop in enumerate(order, 1)}
    with open(path, "x", opener=create_result, newline="", encoding="utf-8-sig") as handle:
        out = csv.writer(handle)
        out.writerow(["status", "day", "order", "name", "lat", "lon", "open_hours", "visit_minutes", "closed_days", "required"])
        for i, stop in enumerate(stops):
            out.writerow(["scheduled" if i in scheduled else "skipped", *scheduled.get(i, ("", "")),
                          stop["name"], stop["lat"], stop["lon"], stop["open_hours"], stop["visit_minutes"],
                          stop.get("closed_days", ""), "yes" if stop["required"] else "no"])


def write_kml(path, plan):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
             "<name>Trip plan</name><description>Road data © OpenStreetMap contributors, openstreetmap.org/copyright</description>"]
    for day in plan:
        lines.append(f"<Folder><name>Day {day['day']}</name>")
        for number, visit in enumerate(day["visits"], 1):
            lines.append(f"<Placemark><name>{escape(visit['name'])}</name>"
                         f"<description>Stop {number}, {visit['begin']}-{visit['leave']}</description>"
                         f"<Point><coordinates>{visit['lon']},{visit['lat']}</coordinates></Point></Placemark>")
        road = " ".join(f"{lon},{lat}" for lat, lon in day["line"])
        lines.append(f"<Placemark><name>Day {day['day']} route{'' if day['on_roads'] else ' (straight lines, not the roads)'}</name>"
                     f"<LineString><tessellate>1</tessellate><coordinates>{road}</coordinates></LineString></Placemark></Folder>")
    lines.append("</Document></kml>")
    with open(path, "x", opener=create_result, encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def write_map(path, plan, skipped):
    data = json.dumps({"days": plan, "skipped": skipped}, ensure_ascii=False).replace("<", "\\u003c")   # names cannot end the script
    with open(path, "x", opener=create_result, encoding="utf-8") as handle:
        handle.write(PAGE.replace("__DATA__", data))


# ---------- command line ----------

def parse_arguments(argv):
    parser = argparse.ArgumentParser(prog="route-planner", description="Plan a driving trip with many stops over one or more days.")
    parser.add_argument("stops", help="CSV file with the columns name, lat and lon")
    parser.add_argument("--balance-days", action="store_true", help="also minimize the longest day, even at the cost of extra driving")
    parser.add_argument("--first-weekday", metavar="DAY", help="weekday of trip day 1, for example Mon, for closed_days")
    parser.add_argument("--days", type=int, default=1, help="how many days the trip has (default 1)")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--start", metavar="LAT,LON", help="where every day starts and ends")
    where.add_argument("--hotels", metavar="'LAT,LON; LAT,LON; ...'",
                       help="a different place each night: where day 1 starts, then where each day ends (one more than --days)")
    parser.add_argument("--leave-at", default="08:00", metavar="HH:MM", help="when you set off each morning (default 08:00)")
    parser.add_argument("--hours-per-day", type=float, default=8, help="longest day, driving and visits together (default 8)")
    parser.add_argument("--back-by", metavar="HH:MM", help="be at the end point by this time, for example before dark")
    parser.add_argument("--visit-minutes", type=float, default=15, help="time spent at each stop (default 15)")
    parser.add_argument("--open-hours", metavar="HH:MM-HH:MM", help="visits must fit inside these hours (all times are in one time zone)")
    parser.add_argument("--solve-seconds", type=int, default=10, help="how long to look for a better order (default 10)")
    parser.add_argument("--osrm-url", default=PUBLIC_OSRM, help="routing server to use (default: the public OSRM demo server)")
    parser.add_argument("--out", default="plan", help="start of the output file names (default: plan)")
    parser.add_argument("--share", action="store_true", help="also save a numbered itinerary with only day and visit times")
    parser.add_argument("--save-stops", action="store_true", help="also save private stop details and status for rescheduling")
    parser.add_argument("--reschedule", action="store_true", help="plan only missed and skipped rows from a private stop file")
    parser.add_argument("--dry-run", action="store_true",
                        help="try the settings with straight-line guesses: contacts no server and writes no files")
    # A southern latitude starts with a minus sign, which argparse would take for an option.
    argv = list(sys.argv[1:] if argv is None else argv)
    for i in range(len(argv) - 1, 0, -1):
        if argv[i - 1] in ("--start", "--hotels") and re.match(r"\s*-\d", argv[i]):
            argv[i - 1:i + 1] = [f"{argv[i - 1]}={argv[i]}"]
    return parser.parse_args(argv)


def run(args):
    if args.days < 1 or args.solve_seconds < 1:
        raise PlanError("--days and --solve-seconds have to be at least 1")
    if not 0 < args.hours_per_day <= 24 or not 0 <= args.visit_minutes <= 1440:
        raise PlanError("--hours-per-day has to be between 0 and 24, and --visit-minutes between 0 and 1440")

    all_stops = read_stops(args.stops, args.reschedule, include_lines=True)
    leave_at = parse_clock(args.leave_at)
    day_seconds = round(args.hours_per_day * 3600)
    if args.back_by is not None:
        day_seconds = min(day_seconds, parse_clock(args.back_by) - leave_at)
        if day_seconds <= 0:
            raise PlanError("--back-by has to be later than --leave-at")
    if day_seconds < 1:
        raise PlanError("--hours-per-day must allow at least one second")
    stops, excluded, visit_seconds, opens, closes = stop_limits(all_stops, args, leave_at, day_seconds)

    if args.start is not None:
        places = [parse_point(args.start)]
        bases = [(len(stops), len(stops))] * args.days
    else:
        places = [parse_point(p) for p in args.hotels.split(";") if p.strip()]
        if len(places) != args.days + 1:
            raise PlanError(f"--hotels needs {args.days + 1} places for {args.days} day(s): "
                            f"where day 1 starts, then where each day ends. It has {len(places)}")
        bases = [(len(stops) + d, len(stops) + d + 1) for d in range(args.days)]
    points = [(s["lat"], s["lon"]) for s in stops] + places

    osrm_url = args.osrm_url.rstrip("/")
    if args.dry_run:
        print("Trial run: straight-line guesses, not real drive times.")
        times = straight_line_times(points)
    else:
        if osrm_url == PUBLIC_OSRM and len(points) > PUBLIC_OSRM_LIMIT:
            raise PlanError(f"The public routing server takes up to {PUBLIC_OSRM_LIMIT} points and this trip has {len(points)}. "
                            "Split the list, or run your own server (see the README)")
        service = "the public routing service" if osrm_url == PUBLIC_OSRM else "your selected routing service"
        print(f"Getting drive times for {len(points)} points. Sending exact coordinates for bases and all "
              f"selected stops, even those later skipped, to {service}.", flush=True)
        times, metres_off = drive_times(points, osrm_url)
        ends = [f"{'--start' if args.hotels is None else f'number {i} in --hotels'} ({lat}, {lon})" for i, (lat, lon) in enumerate(places, 1)]
        for name, metres in zip([s["name"] for s in stops] + ends, metres_off):
            if metres > 1000:
                print(f"Check this one: {name} is {metres / 1000:.1f} km from the nearest road.")

    print("Balancing days may add driving time." if args.balance_days else "Minimizing driving time, and long waits where a little more driving avoids them.")
    print(f"Looking for a good order ({args.solve_seconds} s) ...\n")
    required = {i for i, stop in enumerate(stops) if stop["required"]}
    try:
        days, left_out = plan_days(times, len(stops), bases, day_seconds, visit_seconds, opens, closes,
                                   args.solve_seconds, balance_days=args.balance_days,
                                   closed=[s["closed"] for s in stops], required=required)
    except PlanError as problem:
        if required:
            names = ", ".join(f"{s['name']} (CSV line {s['line']})" for s in stops if s["required"])
            raise PlanError(f"{problem}. Required visits: {names}")
        raise

    plan = []
    for number, (order, (start, end)) in enumerate(zip(days, bases), 1):
        visits, back, driving = schedule_day(order, times, start, end, visit_seconds, opens)
        route = [points[start]] + [points[stop] for stop in order] + [points[end]]
        plan.append({
            "day": number, "start": points[start], "end": points[end], "line": route, "on_roads": not (order or start != end),
            "links": google_links(route) if order or start != end else [],
            "driving": duration(driving), "back": clock_rounded_up(leave_at + back),
            "visits": [{**stops[stop], "arrive": clock(leave_at + arrive), "begin": clock(leave_at + begin),
                        "leave": clock(leave_at + leave)} for stop, arrive, begin, leave in visits],
        })
        print(f"Day {number}: {len(order)} stop{'' if len(order) == 1 else 's'}, {plan[-1]['driving']} driving, back at {plan[-1]['back']}")
        for visit in plan[-1]["visits"]:
            wait = f"  (arrive {visit['arrive']} and wait)" if visit["arrive"] != visit["begin"] else ""
            print(f"  {visit['begin']}-{visit['leave']}  {visit['name']}{wait}")
        print()
    no_road = [stop for stop in left_out if all(NO_ROAD in (times[start][stop], times[stop][end]) for i, (start, end) in enumerate(bases)
                                                 if i not in stops[stop]["closed"])]
    too_much = [stop for stop in left_out if stop not in no_road]
    skipped = [{**stops[stop], "why": "no road leads there and back" if stop in no_road else "not scheduled in this search"} for stop in left_out]
    for item, stop in zip(skipped, left_out):
        item["advice"] = skip_advice(stop, bases, times, day_seconds, visit_seconds, opens, closes, item["closed"])
    if no_road:
        print(f"No road leads there and back ({len(no_road)}): {', '.join(stops[stop]['name'] for stop in no_road)}\n")
    if too_much:
        print(f"Not scheduled in this search ({len(too_much)}): {', '.join(stops[stop]['name'] for stop in too_much)}")
    for item in skipped:
        print(f"  {item['name']}: {item['advice']}")
    if args.dry_run:
        return

    for day in (day for day in plan if day["links"]):
        if osrm_url == PUBLIC_OSRM:
            time.sleep(1)                                              # the public server asks for one request a second
        try:
            day["line"], day["on_roads"] = road_line(day["line"], osrm_url), True
        except PlanError as problem:
            print(f"Day {day['day']} is drawn with straight lines. {problem}")
    results = unused_names(args.out, args.share, args.save_stops)
    results["csv"].parent.mkdir(parents=True, exist_ok=True)
    write_csv(results["csv"], plan)
    write_kml(results["kml"], plan)
    write_map(results["html"], plan, skipped + excluded)
    if args.save_stops:
        positions = {stop["line"]: i for i, stop in enumerate(all_stops)}
        original_days = [[positions[stops[i]["line"]] for i in order] for order in days]
        write_private(results["private.csv"], all_stops, original_days)
        print(f"Private stops: {results['private.csv']}")
    if args.share:
        write_share(results["share.csv"], plan)
        print(f"Numbered itinerary: {results['share.csv']}")
    print(f"Map:        {results['html']}\nTimetable:  {results['csv']}\nFor Google Earth or My Maps:  {results['kml']}\n")
    for day in plan:
        for part, link in enumerate(day["links"], 1):
            of = f", part {part} of {len(day['links'])}" if len(day["links"]) > 1 else ""
            print(f"Day {day['day']}{of} in Google Maps:\n  {link}")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")                       # a name the console cannot show must not stop the plan
    try:
        run(parse_arguments(argv))
    except PlanError as problem:
        sys.exit(f"route-planner: {problem}")
    except OSError as problem:                                         # only the result files are left to go wrong here
        sys.exit(f"route-planner: Could not write {problem.filename}: {problem.strerror}. Choose another place with --out")


if __name__ == "__main__":
    main()
