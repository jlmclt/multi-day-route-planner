"""Run with: python -m unittest discover tests

Nothing here uses the internet; the routing server is a small stand-in running on this computer.
"""
import contextlib
import csv
import io
import itertools
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import unittest
import xml.dom.minidom
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import route_planner as rp

HOUR = 3600
BEND = (0.033, 0.044)


def town(count, seed=1):
    """Random places inside one small region."""
    rng = random.Random(seed)
    return [(40 + rng.random() * 0.4, -80 + rng.random() * 0.5) for _ in range(count)]


class FakeServer:
    """Answers like OSRM: straight-line times, no road to or from the points listed in `cut_off`, and `off_road` metres to a road."""

    def __init__(self, cut_off=(), break_routes=False, off_road=0, table=None, line=None, drop_routes=False):
        outer = self
        self.asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked.append((self.path, self.headers["User-Agent"]))
                points = [tuple(map(float, p.split(",")))[::-1] for p in self.path.split("/driving/")[1].split("?")[0].split(";")]
                if "/table/" in self.path:
                    times = rp.straight_line_times(points)
                    answer = {"code": "Ok", "durations": [[None if a != b and (a in cut_off or b in cut_off) else times[a][b]
                                                           for b in range(len(points))] for a in range(len(points))],
                              "sources": [{"distance": off_road} for _ in points]}
                    answer, status = answer if table is None else table, 200
                elif break_routes:
                    answer, status = {"code": "NoRoute", "message": "Impossible route"}, 400
                else:
                    road = [[lon, lat] for lat, lon in points]
                    road = road[:1] + [BEND[::-1]] + road[1:]             # a real road bends between the stops
                    answer, status = {"code": "Ok", "routes": [{"geometry": {"coordinates": road if line is None else line}}]}, 200
                body = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body) + (500 if drop_routes and "/route/" in self.path else 0)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *problem):
        self.http.shutdown()
        self.http.server_close()


class Typing(unittest.TestCase):
    def test_points_are_latitude_first(self):
        self.assertEqual(rp.parse_point(" 38.5, -77.25 "), (38.5, -77.25))
        for wrong in ("38.5", "north,west", "-120.5,38.5", "nan,1", ""):
            with self.assertRaises(rp.PlanError, msg=wrong):
                rp.parse_point(wrong)

    def test_clock(self):
        self.assertEqual(rp.parse_clock("8:05"), 8 * HOUR + 300)
        for wrong in ("24:00", "8", "08:60", "8:5"):
            with self.assertRaises(rp.PlanError, msg=wrong):
                rp.parse_clock(wrong)
        self.assertEqual(rp.clock(17.5 * HOUR), "17:30")
        self.assertEqual(rp.clock(24.25 * HOUR), "00:15 (+1)")
        self.assertEqual((rp.clock(8 * HOUR + 90), rp.clock(8 * HOUR + 990)), ("08:01", "08:16"))     # a 15-minute visit reads as 15

    def test_a_southern_latitude_is_not_taken_for_an_option(self):
        args = rp.parse_arguments(["stops.csv", "--start", "-33.86,151.21"])
        self.assertEqual(rp.parse_point(args.start), (-33.86, 151.21))


class ReadingStops(unittest.TestCase):
    def read(self, text, encoding="utf-8"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "stops.csv")
            path.write_bytes(text.encode(encoding))
            return rp.read_stops(path)

    def test_common_spreadsheet_variations(self):
        stops = self.read("Notes,Longitude,Name,Latitude\nx,-77,Café,38\n,,,\ny,-78,,39\n", "utf-8-sig")
        self.assertEqual(stops, [{"name": "Café", "lat": 38, "lon": -77}, {"name": "Stop 2", "lat": 39, "lon": -78}])

    def test_line_breaks_and_control_characters_in_a_name_become_spaces(self):
        self.assertEqual([s["name"] for s in self.read('name,lat,lon,,\n"Town\nhall",1,2,,\nEast\x0bWing\ufffe,1,2\n')], ["Town hall", "East Wing"])

    def test_problems_are_explained(self):
        for text, words in (("name,lat\nA,1\n", "missing: lon"), ("name,lat,lon\nA,1,2\nB,x,2\n", "line 3"),
                            ("name,lat,lon\n", "no stops"), ("", "missing"), ("lat,lon,name\n5\n", "line 2"),
                            ("name,lat,lon\nParis,48,85,2,35\n", "line 2: more columns"),
                            ("name,lat,lon\nStore, 12,38.9,-77.1\n", "line 2: more columns"),
                            ("name,lat,lon,,\nParis,48,85,2,35\n", "line 2: more columns"),
                            ("name,lat,lon,notes\nShop, 42,42.05,42.08,\n", "line 2: more columns"),
                            ("name;lat;lon\nParis;48,85;2,35\n", "semicolons"),
                            ("name,lat,lon,latitude\nA,1,2,3\n", "two columns"),
                            ('lat,lon,name\n38,-77,"Cafe\n39,-78,Park\n', "never closed")):
            with self.assertRaisesRegex(rp.PlanError, words):
                self.read(text)
        with self.assertRaisesRegex(rp.PlanError, "UTF-8"):
            self.read("name,lat,lon\nCafé,1,2\n", "latin-1")


class Planning(unittest.TestCase):
    def check(self, times, stops, bases, day, visit, opens=0, closes=None):
        """Plan, then confirm every limit from the timetable itself rather than trusting the solver."""
        days, left_out = rp.plan_days(times, stops, bases, day, visit, opens, closes, solve_seconds=1)
        self.assertEqual(len(days), len(bases))
        self.assertEqual(sorted([s for order in days for s in order] + left_out), list(range(stops)))
        for order, (start, end) in zip(days, bases):
            visits, back, _ = rp.schedule_day(order, times, start, end, visit, opens)
            self.assertLessEqual(back, day)
            for _, arrive, begin, leave in visits:
                self.assertGreaterEqual(begin, max(arrive, opens))
                self.assertLessEqual(leave, day if closes is None else closes)
        return days, left_out

    def test_one_day_matches_trying_every_order(self):
        times = rp.straight_line_times(town(8))
        best = min(sum(times[a][b] for a, b in zip((7, *order), (*order, 7))) for order in itertools.permutations(range(7)))
        days, left_out = self.check(times, 7, [(7, 7)], 24 * HOUR, 0)
        self.assertEqual(left_out, [])
        self.assertEqual(rp.schedule_day(days[0], times, 7, 7, 0)[2], best)

    def test_a_little_more_driving_avoids_a_long_wait(self):
        # Stop 0 opens late. Doing stop 1 first saves 65 minutes of waiting; the loop is a little longer that way round.
        # Twenty minutes of waiting weigh as much as one minute of driving, so up to about 195 seconds are worth it.
        for extra, expected in [(0, [1, 0]), (42, [1, 0]), (180, [1, 0]), (210, [0, 1])]:
            times = [[0, 300, 300], [300 + extra, 0, 300], [300, 300, 0]]
            with self.subTest(extra=extra):
                [order], missed = rp.plan_days(times, 2, [(2, 2)], 8 * HOUR, HOUR, [3 * HOUR, 0], solve_seconds=1)
                self.assertEqual((order, missed), (expected, []))
                _, back, drive = rp.schedule_day(order, times, 2, 2, HOUR, [3 * HOUR, 0])
                self.assertEqual(drive, 900 if expected == [0, 1] else 900 + extra)
                self.assertEqual(back, 4 * HOUR + 300 if expected == [1, 0] else 5 * HOUR + 600)

    def test_a_visit_never_starts_before_opening(self):
        # Ten minutes away and open an hour after setting off: the 45-minute visit has to wait for the doors.
        times = [[0, 600], [600, 0]]
        days, left_out = self.check(times, 1, [(1, 1)], 8 * HOUR, 45 * 60, opens=HOUR, closes=6 * HOUR)
        self.assertEqual((days, left_out), ([[0]], []))
        self.assertEqual(rp.schedule_day([0], times, 1, 1, 45 * 60, HOUR)[0], [(0, 600, HOUR, HOUR + 45 * 60)])
        # Waiting counts towards the day: 60 minutes to opening, 45 inside, 10 back.
        self.assertEqual(self.check(times, 1, [(1, 1)], 115 * 60, 45 * 60, opens=HOUR, closes=6 * HOUR)[1], [])
        self.assertEqual(self.check(times, 1, [(1, 1)], 114 * 60, 45 * 60, opens=HOUR, closes=6 * HOUR)[1], [0])

    def test_a_visit_has_to_end_before_closing(self):
        times = [[0, 600], [600, 0]]
        self.assertEqual(self.check(times, 1, [(1, 1)], 8 * HOUR, HOUR, closes=600 + HOUR)[1], [])
        self.assertEqual(self.check(times, 1, [(1, 1)], 8 * HOUR, HOUR, closes=599 + HOUR)[1], [0])

    def test_different_hotels_with_opening_hours(self):
        times = rp.straight_line_times(town(24 + 4))
        bases = [(24, 25), (25, 26), (26, 27)]
        days, left_out = self.check(times, 24, bases, 10 * HOUR, 20 * 60, opens=HOUR, closes=9 * HOUR)
        self.assertEqual(left_out, [])
        self.assertTrue(all(days))

    def test_each_day_goes_from_its_own_hotel_to_the_next(self):
        # Everything lies on one straight road: hotels at 0, 1 and 2 degrees, three stops after each of the first two.
        times = rp.straight_line_times([(0, x) for x in (0.25, 0.5, 0.75, 1.25, 1.5, 1.75, 0, 1, 2)])
        self.assertEqual(self.check(times, 6, [(6, 7), (7, 8)], 8 * HOUR, 60), ([[0, 1, 2], [3, 4, 5]], []))

    def test_the_day_limit_is_exact(self):
        times = [[0, 600], [600, 0]]
        self.assertEqual(self.check(times, 1, [(1, 1)], 1200 + HOUR, HOUR)[1], [])
        self.assertEqual(self.check(times, 1, [(1, 1)], 1199 + HOUR, HOUR)[1], [0])

    def test_stops_that_do_not_fit_are_reported(self):
        times = rp.straight_line_times(town(21))
        days, left_out = self.check(times, 20, [(20, 20)] * 2, 3 * HOUR, 30 * 60)
        self.assertTrue(left_out)
        self.assertGreaterEqual(len(days[0]) + len(days[1]), 6)

    def test_impossible_settings_are_explained(self):
        times = rp.straight_line_times(town(3))
        with self.assertRaisesRegex(rp.PlanError, "opening hours"):
            rp.plan_days(times, 2, [(2, 2)], 8 * HOUR, 2 * HOUR, opens=HOUR, closes=2 * HOUR)
        with self.assertRaisesRegex(rp.PlanError, "Day 1 cannot be driven: going .* takes longer"):
            rp.plan_days(times, 1, [(1, 2)], 60, 0)
        with self.assertRaisesRegex(rp.PlanError, "Day 1 cannot be driven: no road"):
            rp.plan_days([[0, rp.NO_ROAD], [rp.NO_ROAD, 0]], 0, [(0, 1)], 60, 0)


class Links(unittest.TestCase):
    def test_a_long_day_is_split_without_losing_a_stop(self):
        for count in (2, 11, 12, 21, 22, 40):
            points = [(float(i), 0.0) for i in range(count)]
            legs = []
            for link in rp.google_links(points):
                fields = dict(part.split("=") for part in link.split("?")[1].split("&"))
                between = fields["waypoints"].split("%7C") if "waypoints" in fields else []
                self.assertLessEqual(len(between), 9)
                chain = [fields["origin"], *between, fields["destination"]]
                legs += list(zip(chain, chain[1:]))
            read = lambda point: tuple(map(float, point.split("%2C")))
            self.assertEqual([(read(a), read(b)) for a, b in legs], list(zip(points, points[1:])))


class WholeRun(unittest.TestCase):
    def run_tool(self, rows, *options, **server):
        with tempfile.TemporaryDirectory() as folder, FakeServer(**server) as osrm:
            path = Path(folder, "stops.csv")
            path.write_text("name,lat,lon\n" + "\n".join(rows) + "\n", encoding="utf-8")
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown):
                rp.main([str(path), "--osrm-url", osrm.url + "/", "--solve-seconds", "1", "--out", f"{folder}/trip/plan", *options])
            files = {f.suffix: f.read_text(encoding="utf-8-sig") for f in Path(folder, "trip").glob("*")}
            return shown.getvalue(), files, osrm.asked

    def test_files_and_unreachable_stop(self):
        rows = ['"</script><b>&, ""A"""', "0,0"], ["B", "0.05,0.05"], ["Island", "0.1,0.1"]
        shown, files, asked = self.run_tool([",".join(r) for r in rows], "--days", "2", "--start", "0.02,0.02", cut_off=(2,))
        odd = '</script><b>&, "A"'
        self.assertIn("No road leads there and back (1): Island", shown)
        self.assertNotIn("Not scheduled in this search", shown)
        self.assertEqual(sorted(files), [".csv", ".html", ".kml"])
        rows = list(csv.DictReader(io.StringIO(files[".csv"])))
        self.assertEqual({row["name"]: (row["lat"], row["lon"]) for row in rows}, {odd: ("0.0", "0.0"), "B": ("0.05", "0.05")})
        self.assertEqual(files[".html"].count("</script>"), 2)          # the name did not end the script early
        data = json.loads(files[".html"].split("const { days, skipped } = ")[1].split(";\nconst COLORS")[0])
        self.assertEqual(sorted(v["name"] for day in data["days"] for v in day["visits"]), sorted([odd, "B"]))
        self.assertEqual([(s["name"], s["why"]) for s in data["skipped"]], [("Island", "no road leads there and back")])
        self.assertTrue(all(day["on_roads"] for day in data["days"]))
        kml = xml.dom.minidom.parseString(files[".kml"])
        self.assertIn(odd, [n.firstChild.data for n in kml.getElementsByTagName("name")])
        roads = [[tuple(map(float, xy.split(",")))[::-1] for xy in line.getElementsByTagName("coordinates")[0].firstChild.data.split()]
                 for line in kml.getElementsByTagName("LineString")]
        self.assertEqual(roads, [[tuple(point) for point in day["line"]] for day in data["days"]])
        for day, road in zip(data["days"], roads):
            stops = [(v["lat"], v["lon"]) for v in day["visits"]]
            self.assertEqual(road, [(0.02, 0.02), BEND, *stops, (0.02, 0.02)] if stops else [(0.02, 0.02)] * 2)
        self.assertTrue(all(agent == rp.USER_AGENT for _, agent in asked))

    def test_back_by_is_kept(self):
        visit = ["--start", "0,0", "--leave-at", "08:00", "--visit-minutes", "60", "--dry-run"]
        self.assertIn("back at 09:34", self.run_tool(["A,0,0.1"], *visit)[0])                         # really 09:33:22
        self.assertIn("Day 1: 1 stop,", self.run_tool(["A,0,0.1"], *visit, "--back-by", "09:34")[0])
        self.assertIn("Not scheduled in this search (1): A", self.run_tool(["A,0,0.1"], *visit, "--back-by", "09:33")[0])

    def test_a_point_far_from_any_road_is_pointed_out(self):
        self.assertIn("Check this one: A is 5.2 km from the nearest road", self.run_tool(["A,0,0.1"], "--start", "0,0", off_road=5200)[0])
        self.assertNotIn("Check this one", self.run_tool(["A,0,0.1"], "--start", "0,0", off_road=40)[0])
        self.assertIn("Check this one: number 2 in --hotels (0.0, 0.2)", self.run_tool(["A,0,0.1"], "--hotels", "0,0;0,0.2", off_road=5200)[0])

    def test_a_strange_answer_from_the_server_is_explained(self):
        for table in ({"code": "NoTable"}, {"durations": [[0]]}, {"durations": [[0, -60], [300, 0]]}, {"durations": [[0, "x"], [1, 0]]}, {"durations": [[0, False], [False, 0]]}, {"durations": [[0, -0.2], [1, 0]]}, []):
            with self.assertRaisesRegex(SystemExit, "does not understand"):
                self.run_tool(["A,0,0.1"], "--start", "0,0", table=table)

    def test_a_stop_you_could_reach_but_not_leave(self):
        shown = self.run_tool(["A,0,0.1"], "--start", "0,0", table={"durations": [[0, None], [60, 0]]})[0]
        self.assertIn("No road leads there and back (1): A", shown)
        self.assertNotIn("Not scheduled in this search", shown)

    def test_an_address_that_is_no_server(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "stops.csv")
            path.write_text("name,lat,lon\nA,1,1\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, "Could not reach the routing server"):
                rp.main([str(path), "--start", "1,1", "--osrm-url", "osrm.local", "--out", f"{folder}/plan"])

    def test_nothing_is_ever_overwritten(self):
        with tempfile.TemporaryDirectory() as folder, FakeServer() as osrm:
            stops, edited = Path(folder, "plan.csv"), Path(folder, "plan-2.kml")          # the list itself is called plan.csv
            stops.write_text("name,lat,lon\nA,0,0.1\n", encoding="utf-8")
            edited.write_text("my own notes", encoding="utf-8")
            command = [str(stops), "--start", "0,0", "--osrm-url", osrm.url, "--solve-seconds", "1", "--out", f"{folder}/plan"]
            for number in (3, 4):                                       # plan and plan-2 are taken, each by one file
                before = {f.name: f.read_bytes() for f in Path(folder).iterdir()}
                shown = io.StringIO()
                with contextlib.redirect_stdout(shown):
                    rp.main(command)
                after = {f.name: f.read_bytes() for f in Path(folder).iterdir()}
                self.assertEqual({name: after[name] for name in before}, before)
                self.assertEqual(sorted(set(after) - set(before)), [f"plan-{number}.csv", f"plan-{number}.html", f"plan-{number}.kml"])
                self.assertIn(f"plan-{number}.html", shown.getvalue())

    def test_straight_lines_when_the_road_cannot_be_drawn(self):
        for odd in ({"break_routes": True}, {"line": []}, {"line": [[10, 120], [20, 130]]}, {"line": [["N/A & closed", 1], [2, 3]]}):
            shown, files, _ = self.run_tool(["A,0,0"], "--start", "0.02,0.02", **odd)
            self.assertIn("Day 1 is drawn with straight lines. The routing server", shown)
            data = json.loads(files[".html"].split("const { days, skipped } = ")[1].split(";\nconst COLORS")[0])
            self.assertEqual((data["days"][0]["line"], data["days"][0]["on_roads"]), ([[0.02, 0.02], [0, 0], [0.02, 0.02]], False))
            names = [n.firstChild.data for n in xml.dom.minidom.parseString(files[".kml"]).getElementsByTagName("name")]
            self.assertIn("Day 1 route (straight lines, not the roads)", names)     # whoever opens the file later has to know

    def test_a_trial_run_contacts_nobody_and_writes_nothing(self):
        shown, files, asked = self.run_tool(["A,0,0", "B,0.1,0.1"], "--start", "0.02,0.02", "--dry-run")
        self.assertIn("straight-line guesses", shown)
        self.assertEqual((files, asked), ({}, []))

    def test_a_folder_that_takes_no_new_files(self):
        with tempfile.TemporaryDirectory() as folder, FakeServer() as osrm:
            path, trip = Path(folder, "stops.csv"), Path(folder, "trip")
            path.write_text("name,lat,lon\nA,0,0.1\n", encoding="utf-8")
            trip.mkdir(mode=0o555)
            # Directory mode bits do not deny writes on Windows or to privileged users.
            denied = contextlib.nullcontext()
            if os.access(trip, os.W_OK):
                error = PermissionError(13, "Permission denied", str(trip / "plan.csv"))
                denied = patch.object(rp, "create_result", side_effect=error)
            with denied, contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(
                    SystemExit, "Could not write .*plan.csv.*Choose another place"):
                rp.main([str(path), "--start", "0,0", "--osrm-url", osrm.url, "--solve-seconds", "1", "--out", f"{trip}/plan"])

    def test_a_connection_that_drops_still_gives_a_plan(self):
        shown, files, _ = self.run_tool(["A,0,0"], "--start", "0.02,0.02", drop_routes=True)
        self.assertIn("Day 1 is drawn with straight lines. Could not reach the routing server", shown)
        self.assertEqual(sorted(files), [".csv", ".html", ".kml"])

    def test_a_name_the_console_cannot_show(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "stops.csv")
            path.write_text("name,lat,lon\nŁódź,51.7592,19.456\n", encoding="utf-8")
            done = subprocess.run([sys.executable, "-W", "ignore", rp.__file__, str(path), "--start", "51.75,19.45", "--dry-run", "--solve-seconds", "1"],
                                  capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252"})
            self.assertEqual((done.returncode, b"?\xf3d?" in done.stdout), (0, True), done.stderr)

    def test_mistakes_end_with_a_plain_message(self):
        for options, words in ((["--start", "0,0", "--days", "0"], "at least 1"),
                               (["--hotels", "0,0; 1,1", "--days", "3"], "needs 4 places"),
                               (["--start", "0,0", "--open-hours", "9"], "HH:MM-HH:MM"),
                               (["--start", ""], "is not a point"), (["--start", "0,0", "--back-by", ""], "is not a time"),
                               (["--start", "0,0", "--back-by", "07:00"], "later than --leave-at")):
            with self.assertRaisesRegex(SystemExit, words):
                self.run_tool(["A,0,0"], *options)

    def test_too_many_points_for_the_public_server(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "stops.csv")
            path.write_text("name,lat,lon\n" + "A,1,1\n" * 100, encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "up to 100 points and this trip has 101"):
                rp.main([str(path), "--start", "1,1"])


class TripOptions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "input.csv"
        self.prefix = self.root / "trip"
        self.header = "name,lat,lon,open_hours,visit_minutes\n"
        self.path.write_text(self.header + "First,1,2,,\n", encoding="utf-8")

    def run_trip(self, *options):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rp.main([str(self.path), "--start", "1.001,2.001", "--solve-seconds", "1",
                     "--out", str(self.prefix), *options])
        return output.getvalue()

    def test_invalid_settings_never_reach_routing(self):
        with patch.object(rp, "ask_osrm") as ask:
            for options in (["--open-hours", "19:00-17:00"], ["--open-hours", "10:00-10:00"],
                            ["--open-hours", "06:00-08:10"], ["--visit-minutes", "481"],
                            ["--back-by", "08:10"], ["--hours-per-day", "0.00001"],
                            ["--open-hours", "17:00-18:00"], ["--visit-minutes", "nan"],
                            ["--reschedule"]):
                with self.subTest(options=options), self.assertRaises(SystemExit):
                    self.run_trip(*options)
            for values in ("19:00-17:00,1", "25:00-26:00,1", ",nan",
                           ",-1", ",inf", ",1441", ",bogus"):
                self.path.write_text(self.header + f"A,1,2,,\nB,2,3,{values}\n", encoding="utf-8")
                with self.subTest(values=values), self.assertRaisesRegex(SystemExit, "Stop 2"):
                    self.run_trip()
            ask.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_closed_or_too_long_visits_stay_out_of_requests(self):
        self.path.write_text(self.header.strip() + ",status\nDone,1.04,2,,,completed\n\n"
                             "Early,1.02,2,06:00-08:00,0,missed\nShort,1.03,2,09:00-09:01,2,skipped\n"
                             "Long,1.05,2,,481,missed\nOK,1,2,,,missed\n", encoding="utf-8")
        with FakeServer() as server:
            text = self.run_trip("--osrm-url", server.url, "--reschedule", "--save-stops", "--share")
            self.assertTrue(server.asked)
            for url, _ in server.asked:
                for coordinate in ("1.020000", "1.030000", "1.040000", "1.050000"):
                    self.assertNotIn(coordinate, url)
        self.assertIn("Early (CSV line 4)", text)
        self.assertIn("Short (CSV line 5)", text)
        self.assertIn("Long (CSV line 6)", text)
        with self.prefix.with_suffix(".private.csv").open(encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([row["status"] for row in rows], ["skipped"] * 3 + ["scheduled"])
        if os.name == "posix":
            files = list(self.root.glob("trip.*"))
            self.assertEqual(len(files), 5)
            for path in files:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600, path.name)

    def test_all_unavailable_and_invalid_options_are_local(self):
        with patch.object(rp, "ask_osrm") as ask:
            for fields in ("08:00-08:10,20,,", ",,1,", ",,Mon,", ",,0,", ",,1,yes", ",,,maybe"):
                self.path.write_text(self.header.strip() + ",closed_days,required\n"
                                     f"Unavailable,1,2,{fields}\n", encoding="utf-8")
                with self.subTest(fields=fields), self.assertRaisesRegex(SystemExit, "Unavailable.*line 2"):
                    self.run_trip()
            ask.assert_not_called()

    def test_required_and_closed_days_are_respected_and_saved(self):
        self.path.write_text("name,lat,lon,closed_days,must_visit\nA,1,2,Monday;2,yes\nB,1,2,3,no\n",
                             encoding="utf-8")
        with FakeServer() as server:
            self.run_trip("--osrm-url", server.url, "--days", "3", "--first-weekday", "Mon", "--save-stops")
        with self.prefix.with_suffix(".private.csv").open(encoding="utf-8-sig") as handle:
            a, b = csv.DictReader(handle)
        self.assertEqual((a["day"], a["closed_days"], a["required"]), ("3", "Monday;2", "yes"))
        self.assertIn(b["day"], ("1", "2"))
        self.assertEqual(rp.closed_days("tue;3", 10, 0), [1, 2, 8])

    def test_quoted_list_of_closed_days(self):
        self.path.write_text('name,lat,lon,closed_days\nA,1,2,"1, 2"\n', encoding="utf-8")
        self.assertEqual(rp.closed_days(rp.read_stops(self.path)[0]["closed_days"], 4, None), [0, 1])
        self.assertEqual(rp.closed_days("Tue,3;4", 10, 0), [1, 2, 3, 8])

    def test_required_conflict_is_explicit(self):
        self.path.write_text("name,lat,lon,required\nA,1,2,true\nB,1,2,1\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "required visits.*A .*B "):
            self.run_trip("--dry-run", "--visit-minutes", "31", "--hours-per-day", "1")

    def test_balance_is_optional_and_driving_includes_empty_transfers(self):
        times = [[0, 10, 100], [10, 0, 100], [100, 100, 0]]
        for balance in (False, True):
            days, omitted = rp.plan_days(times, 2, [(2, 2)] * 2, 1000, 100,
                                         solve_seconds=1, balance_days=balance)
            self.assertEqual(omitted, [])
            self.assertEqual(sum(map(bool, days)), 2 if balance else 1)
        # Day 1 transfers 200s anyway, so a 200s visit detour there is free.
        times = [[0, 100, 100, 100], [100, 0, 200, 200], [100, 200, 0, 0], [100, 200, 0, 0]]
        days, _ = rp.plan_days(times, 1, [(1, 2), (2, 3)], 1000, 100, solve_seconds=1)
        self.assertEqual(days, [[0], []])

    def test_solo_fit_and_implausible_distance_advice(self):
        times = [[0, 10], [10, 0]]
        advice = rp.skip_advice(0, [(1, 1)] * 2, times, 600, [30], [0], [600], [0])
        self.assertIn("day 2", advice)
        self.assertIn("--solve-seconds 60", advice)
        times[0][1] = 100000
        self.assertIn("swapped latitude", rp.skip_advice(0, [(1, 1)], times, 600, [30], [0], [600]))

    def test_different_waits_and_lengths_at_exact_limits(self):
        times = [[0, 60, 60], [60, 0, 60], [60, 60, 0]]
        lengths, opens, closes = [120, 300], [1200, 120], [1320, 420]
        days, omitted = rp.plan_days(times, 2, [(2, 2)], 1380, lengths, opens, closes, 1)
        self.assertEqual((days, omitted), ([[1, 0]], []))
        self.assertEqual(rp.schedule_day(days[0], times, 2, 2, lengths, opens),
                         ([(1, 60, 120, 420), (0, 480, 1200, 1320)], 1380, 180))
        self.assertEqual(rp.plan_days(times, 2, [(2, 2)], 1379, lengths, opens, closes, 1), ([[1]], [0]))

    def test_advice_uses_actual_bases_and_time_limits(self):
        times = [[0, 600, 60], [600, 0, 0], [60, 0, 0]]
        def advice(day, close, bases=((1, 1),)):
            return rp.skip_advice(0, bases, times, day, [300], [0], [close])
        self.assertIn("day 2", advice(600, 600, [(1, 1), (2, 2)]))
        self.assertIn("5 min after closing", advice(1800, 600))
        self.assertIn("10 more min", advice(900, 900))
        times[0][1] = rp.NO_ROAD
        self.assertIn("road coverage", advice(1800, 1800))

    def test_share_and_reschedule(self):
        self.path.write_text(self.header + "HiddenA,1,2,08:10-08:15,5\nHiddenB,1.01,2,,\nHiddenC,1.02,2,,\n",
                             encoding="utf-8")
        for extension in ("share", "private"):
            self.prefix.with_suffix(f".{extension}.csv").write_text("preserve", encoding="utf-8")
        with FakeServer(cut_off=(2,)) as server:
            text = self.run_trip("--osrm-url", server.url, "--share", "--save-stops",
                                 "--visit-minutes", "20", "--open-hours", "09:00-12:00")
        self.assertIn("road coverage", text)
        self.assertIn("road coverage", (self.root / "trip-2.html").read_text(encoding="utf-8"))
        for extension in ("share", "private"):
            self.assertEqual(self.prefix.with_suffix(f".{extension}.csv").read_text(encoding="utf-8"), "preserve")
        self.assertEqual((self.root / "trip-2.share.csv").read_text(encoding="utf-8").splitlines(),
                         ["day,stop,visit from,visit until", "1,1,08:10,08:15", "1,2,09:00,09:20"])
        self.path = self.root / "trip-2.private.csv"
        with self.path.open(encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([r["status"] for r in rows], ["scheduled", "scheduled", "skipped"])
        self.assertEqual([r["open_hours"] for r in rows], ["08:10-08:15", "09:00-12:00", "09:00-12:00"])
        rows[0]["status"] = "missed"
        with self.path.open("w", encoding="utf-8", newline="") as handle:
            out = csv.DictWriter(handle, fieldnames=list(rows[0]))
            out.writeheader()
            out.writerows(rows)
        with FakeServer() as server:
            text = self.run_trip("--osrm-url", server.url, "--reschedule")
            self.assertNotIn("1.010000", server.asked[0][0])
        self.assertIn("08:10-08:15  HiddenA", text)
        self.assertIn("09:00-09:20  HiddenC", text)
        self.assertNotIn("HiddenB", text)

    def test_reschedule_rejects_ambiguous_or_empty_selection(self):
        for status in ("unknown", "", "completed", "scheduled"):
            self.path.write_text(f"name,lat,lon,status\nA,1,2,{status}\n", encoding="utf-8")
            with self.subTest(status=status), patch.object(rp, "ask_osrm") as ask, self.assertRaises(SystemExit):
                try:
                    self.run_trip("--reschedule")
                finally:
                    ask.assert_not_called()

    def test_preview_with_exports_still_writes_nothing(self):
        with patch.object(rp, "ask_osrm") as ask:
            self.run_trip("--dry-run", "--share", "--save-stops")
            ask.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
