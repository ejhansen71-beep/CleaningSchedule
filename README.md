# CleaningSchedule

Builds tomorrow's routes for the cleaning teams: who goes where, in what order, with start/end
times, travel times and time in each home, honoring each customer's time window.

## Run it
Open Terminal in this folder and run:

    python3 build_schedule.py

There are 6 teams (1-6, listed in `all_teams` in `config.json`). Not all work every day, and each
can have 2 or 3 people on a given day, so it asks:
1. **Which teams are working today** (e.g. 1,2,4,6, or `all`)
2. **Which teams have 3 people** (e.g. 1,4, or 99 to let the program decide) - the rest have 2

and then schedules **tomorrow**. The default is **all teams** (`default_teams` in `config.json`); your last answer for which teams have 3 people is offered as the default.
No questions asked: `python3 build_schedule.py --teams 1,2,4,6 --large 2`
A different day: `--date 2026-11-16`. Longer search: `--seconds 180`.

Results print on screen and are saved in `output/schedule_<date>.md` and `.csv`.
Python 3.9+ only, no extra packages.

## Customer file (`customers.csv`)
Your real `customers.csv` is not stored in git (it has customer names). A sample is in
`customers.example.csv`; copy it to `customers.csv` to start a new copy of this project.

Replace it each time (or point to another with `--customers file.csv`). Columns:
Name, City, Team, Time In Home, Code, Arrive After, Arrive No Later than, Depart before, Type.
* **Code**: one character that fills in the three time windows from the `arrival_codes` table in
  `config.json` (F, 1-5, Z, M, A, N, X, E). Leave the three time columns blank for these.
  Code **C** = custom: put Arrive After, Arrive No Later than and Depart before in the three
  columns right after Code. Times can be `0800` or `08:00`. An unknown code stops the run with an
  error naming the customer. (Old files with no Code column still work.)
* **Strict** (optional last column): `Y` = the customer's Arrive After / Arrive No Later / Depart Before
  times must ALL be met; `A` = arrival times only; `D` = leave-before only. Blank = the usual soft
  rule (weighted by Type). A Strict time is never traded for driving time or balance; if it
  truly can't be met the run prints a WARNING naming the customer and marks the row
  "STRICT TIME NOT MET".
* **Team** (the client's team): `3` = preferred team; `3!` = must be Team 3 (locked). A locked
  customer is never moved to another team. If their team isn't working that day (or can't take
  their Type) they are left off the schedule and listed as NOT SCHEDULED.
* **City**: a short code from `city_abbr.json` (e.g. `jol`), or a full name like `Homer Glen, IL`
  (state optional; defaults to IL). To add a code, add a line to `city_abbr.json`; a new city also
  needs a line in `city_coords.json`.
* **Team**: the client's preferred team. Blank = any team. A customer is put on their preferred team
  unless that would break a time window; the team is changed before any arrival time is, and the
  change is noted in the Notes column. (Type I and O customers still only go on their allowed teams.)
* **Time In Home**: minutes for a **2-person** team. A 3-person team's time is multiplied by 2/3.
* **Type**: I, O, W, A or M. Priority: I and O (same rank) > W > A > M. Between customers of the
  same rank, the one with the longer Time In Home takes precedence.
* You can paste straight from Excel (tab separated) into the file too.

## Rules it follows (change them in `config.json`)
* Office is Shorewood, IL. Every team leaves at 08:00, drives straight from stop to stop (no
  waiting), and must be back by 17:30.
* Arriving before "Arrive After", starting after "Arrive No Later than", or finishing after
  "Depart before" counts as a violation, in minutes, weighted I=8, O=8, W=4, A=2, M=1. It minimizes
  violations first, then total driving time.
* **Regions come first**: towns farther than `balance_radius_miles` (10) from the office are never used
  to even out the workload. All customers in one region (towns within `region_miles`, 8, of each
  other, e.g. Riverside/La Grange or Mokena/New Lenox) are kept on one team (`split_penalty`), and a
  team's outlying stops must be within `cluster_miles` (18) of each other (`cluster_penalty`).
  Driving time is weighted `travel_weight` (3x).
* **Balance (light)**: only Shorewood, Joliet and other towns within 10 miles of the office are
  moved around to even out the teams. Every team is nudged to finish its last customer by
  `finish_target` (16:00) (`over_target_penalty`); the teams that only visit those near towns are
  also evened out against each other (`balance_penalty`).
* **3-person teams**: say which teams have 3 people (`--large 1,4`), or enter `99` to let the program
  decide how many and which (a 3-person crew is only used when it pays for itself:
  `large_team_cost`, up to `max_large_teams`). Ties go to Teams 1, 4, 2, 6, 3, 5 in that order
  (`large_team_preference`). Type I and O (one-time/initial cleans) can only go on Teams 1, 4, 2, 6,
  preferred in that order (`priority_allowed_teams`).
* **No out-and-back detours**: a route should move steadily away from the office and back (for example
  Channahon > Morris > Coal City > Braidwood > Wilmington), never Coal City > Channahon > Braidwood
  (`radial_penalty`).
* Every team that is working today gets work. Type I and O customers can only go on Teams 1, 2, 4 or 6
  (`priority_allowed_teams` in `config.json`).
* Same-city legs are 10 minutes plus the day/rush adjustment.

## Travel times follow the day of the week and time of day
The schedule date's weekday and each team's departure time set the drive time.
* **With a Google Maps API key** (set environment variable `GOOGLE_MAPS_API_KEY`, Routes API
  enabled): uses Google's predicted traffic for that date, hour by hour. Cached in `cache/`.
* **Without a key**: a built-in estimate: typical weekday minutes between cities, plus the day
  adjustment (Friday +10, Thursday +3, weekends -3) and +5 in rush hours (07:00-09:00 and
  15:30-18:30). All of that is in `config.json` under `traffic`.
  New cities need a line in `city_coords.json` (latitude, longitude).
`--estimate` forces the built-in estimate even when a key is set.

## Files
build_schedule.py (run this), solver.py (route search), travel.py (travel times),
config.json, customers.csv, city_abbr.json (city codes), city_coords.json (city locations),
city_travel_minutes.json (typical drive times). No city names are hard-coded in the programs.

This folder is a git repository. Each run's `output/`, `cache/` and `last_run.json` are not tracked.


### Nearby stop between two outlying stops
A nearby town (e.g. Channahon) may start or end a team's southern run, but is penalised heavily when it sits *between* two outlying stops and adds more than `detour_miles` (8) of driving (`detour_penalty` 300 per extra mile in config.json).
