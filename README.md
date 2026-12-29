# Multi-day route planner

Plan a driving trip with many stops. Give it a list of places and it works out which ones to visit on which day and in what order, then makes a map, a timetable and Google Maps links for each day.

![A four-day trip through Maryland and Virginia: the timetable on the left, each day's route in its own color on the map](docs/map.jpg)

It is for anyone who has to get around a long list of places: surveyors, inspectors, appraisers, sales reps, volunteers, or a family on a road trip.

- **Several days**, each kept inside your limit for driving and visits together
- **A different place to sleep each night**, or the same base every day
- **Opening hours**, so no visit starts too early or runs past closing
- **A time to be back**, for example before dark
- **Nothing silently lost**: stops that do not fit are listed

## Before you plan

**The default routing service receives precise coordinates for every selected stop, including ones that later get skipped, plus every start and overnight location.** The planner excludes optional stops that are already impossible from the local calendar check. Stop names stay out of routing requests. The [public routing service](https://routing.openstreetmap.de/about.html) saves route requests in its server log. For private routes, use a local server such as `--osrm-url http://127.0.0.1:5000` after setting up OSRM with your region's roads. Use `--dry-run` to try the planner without contacting a server or writing files. It still prints private details.

Keep input files, console output and results outside the source folder. The HTML includes names, skipped stops, coordinates, bases and directions. Opening it loads external scripts and map resources. The KML route can reveal where you sleep. Following directions links sends locations to Google Maps. For a limited itinerary, review and share only the numbered file described below.

## Install

Use **Python 3.10 through 3.14**. The current OR-Tools package needs a compatible Python version. If your default is 3.15, use an installed 3.14 interpreter for this project. Open a terminal in the downloaded folder and run

```sh
python3.14 -m venv .venv
. .venv/bin/activate
pip install .
```

On Windows the first two lines are `py -3.14 -m venv .venv` and `.venv\Scripts\activate`. In a new terminal, run the second line again before you use the tool.

## Try the example

```sh
route-planner examples/stops.csv --days 4 \
  --hotels "38.8977,-77.0365; 39.4143,-77.4105; 38.4496,-78.8689; 38.0293,-78.4767; 38.8977,-77.0365" \
  --visit-minutes 60 --hours-per-day 10 --open-hours 09:00-17:00 --back-by 19:00 \
  --out ../trips/plan
```

Then open `../trips/plan.html` in a browser. Use Tab and Enter to choose a stop. Printing the page gives you a timetable without the interactive map.

The planner tries to fit as many visits as possible, then minimize total driving time. With opening hours it also avoids long waits. Twenty minutes saved on the clock count as much as one minute of driving. It may leave days free. Use `--balance-days` to shorten the longest day if you are willing to drive farther. This option gives each minute saved on the longest day the same weight as ten minutes of driving.

## Plan your own trip

Make a CSV file in any spreadsheet program, with the columns `name`, `lat` and `lon`. It has to have commas between the columns, a point in the numbers (48.85, not 48,85) and UTF-8 text; most programs offer "CSV UTF-8". In Google Maps, right-click a place and click the two numbers to copy its latitude and longitude.

```csv
name,lat,lon,open_hours,visit_minutes,required,closed_days
North stop,1.001,2.001,09:00-11:00,30,yes,
South stop,1.002,2.002,,,no,2;4
```

Only the first three columns are required. Blank hours and visit lengths inherit the trip defaults. Each window repeats on days the stop is open. The whole visit must fit both the window and your travel day. Waiting for opening counts against the day. The planner checks each window and visit length before asking for drive times. Allow 0 to 1440 minutes per visit, rounded to the nearest second.

- Set `required` (or `must_visit`) to `yes` to insist on a visit. The default is `no`. If a required visit cannot be scheduled, the planner reports the problem. An optional stop that closes too early appears in the skipped list.
- Use `closed_days` to exclude trip days, starting with day 1. Use a semicolon between entries, such as `2;4`, or quote a comma-separated list in the CSV, such as `"2,4"`. Day numbers beyond the trip have no effect. You can also use `Mon;Tue` or full English weekday names by setting the first day, for example `--first-weekday Sat`.

Choose how each day starts and ends.

- `--start "38.8977,-77.0365"` if every day starts and ends at the same place
- `--hotels "A; B; C"` if you sleep somewhere new each night: first where day 1 starts, then where each day ends. A trip of 2 days needs 3 places. To finish at home, put home last.

| Option | Meaning | If you leave it out |
|---|---|---|
| `--days` | days in the trip | 1 |
| `--first-weekday` | weekday of day 1 for closures | use day numbers only |
| `--balance-days` | also shorten the longest day, possibly adding driving | off |
| `--visit-minutes` | time at each stop | 15 |
| `--hours-per-day` | longest day, driving and visits together | 8 |
| `--leave-at` | when you set off each morning | 08:00 |
| `--open-hours` | visits have to fit inside these hours, such as `09:00-17:00` | any time |
| `--back-by` | latest time to reach the day's end point | no limit |
| `--solve-seconds` | how long to look for a better order; try 60 for a long list | 10 |
| `--share` | also write a numbered itinerary | off |
| `--save-stops` | also save private stop details and status for later | off |
| `--reschedule` | select only missed and skipped stops from a saved list | off |
| `--out` | start of the output file names | `plan` |
| `--dry-run` | try the settings with rough straight-line guesses; writes no files | off |
| `--osrm-url` | use your own routing server | the public one |

## What you get

- `plan.html`: the map and timetable, with a Google Maps link for each day's drive. The timetable also works without a connection.
- `plan.csv`: the visits, one per line, for a spreadsheet
- `plan.kml`: for Google Earth or Google My Maps

On macOS and Linux the planner creates files readable only by their owner. On Windows, use a private folder and check its access settings. Earlier plans are never overwritten. If there is a `plan` already, the new one is called `plan-2`, and so on.

Google Maps takes at most 11 points in one link, so a longer day gets several links. Phone browsers may take fewer.

### Share a schedule

Add `--share` to create `plan.share.csv` alongside the private driver files. It contains only the day, stop number within the day, visit start and visit end. The numbers match the driver’s timetable. Check whether the timing itself is sensitive. Send only this file and choose a neutral filename.

### Plan missed visits

Save a private list with the first run. These examples assume a local OSRM server.

```sh
route-planner ../trips/stops.csv --start "1,2" --out ../trips/plan \
  --osrm-url http://127.0.0.1:5000 --save-stops --share
```

In `../trips/plan.private.csv`, change the status of any visit you missed from `scheduled` to `missed`. Use the day and order columns to distinguish repeated names. Leave `skipped` rows as they are to retry them. The next command excludes `scheduled` and `completed` rows before routing.

```sh
route-planner ../trips/plan.private.csv --reschedule --start "1,2" \
  --out ../trips/retry --osrm-url http://127.0.0.1:5000 --save-stops
```

The private list keeps hours, visit lengths, required stops and closures. Review day numbers on a new trip and pass the new `--first-weekday` for weekday closures. Edit those fields to change them. Set the new trip’s departure, day limits, bases and routing server on the command line. Without `--reschedule`, all input rows are planned.

The map and terminal explain each skipped visit by checking it alone against each day’s bases, hours and road times. If a stop fits alone, try `--solve-seconds 60` first. A short search can miss a workable schedule. Other visits may still need to move. If a drive runs too long, check both the daily limit and return time before extending the day.

## Good to know

- Drive times assume normal roads and no traffic. Leave some slack in cities.
- A time-limited search can miss a shorter route or a feasible visit.
- Opening hours and `--back-by` cannot run past midnight.
- All times are in one time zone. If your trip crosses into another, check the opening hours there yourself.
- A place off the road is taken to the nearest road. If that is more than 1 km away, the tool tells you to check it.
- Drive times come from the public [OSRM](https://project-osrm.org) server, which is meant for light use and takes up to 100 points, counting the places where days start and end. For more, [run your own OSRM server](https://github.com/Project-OSRM/osrm-backend#quick-start) with a higher `--max-table-size` and point `--osrm-url` at it.
- The coordinates of your stops, and of the places where your days start and end, go to the routing server. Names do not. The map page loads its map from OpenFreeMap and its code from jsDelivr.

## Tests

```sh
python -m unittest discover tests
```

## Thanks to

[OSRM](https://project-osrm.org) for drive times, [Google OR-Tools](https://developers.google.com/optimization) for the planning, [MapLibre](https://maplibre.org) and [OpenFreeMap](https://openfreemap.org) for the map, and the [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors for the data behind it all.

## License

[MIT](LICENSE)
