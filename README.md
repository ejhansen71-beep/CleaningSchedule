# CleaningSchedule

Builds the daily routes for the cleaning teams: who goes where, in what order, with start/end
times, travel times and time in each home, honoring each customer's time window.

**Contents:** [Run it](#1-run-it) · [Customer file](#2-customer-file) · [Rules, strongest first](#3-the-rules-strongest-first) · [Travel times](#4-travel-times) · [Files](#5-files)

---

## 1. Run it

Open Terminal in this folder and run:

    python3 build_schedule.py

It asks two questions, then schedules **tomorrow**:

| Question | Answer | Notes |
|---|---|---|
| Which teams are working? | `1,2,4,6` or `all` | Default is `all` (`default_teams` in `config.json`) |
| Which teams have 3 people? | `1,4` (you pick) **or** `99` (program picks) | With `99` it then asks **how many** teams have 3 |

Skip the questions with flags:

| Goal | Command |
|---|---|
| Name the 3-person teams | `python3 build_schedule.py --teams 1,2,4,6 --large 1,4` |
| Program picks which 2 teams get 3 people | `python3 build_schedule.py --large 99 --large-count 2` |
| A different day | `--date 2026-11-16` |
| A different customer file | `--customers my_week.csv` |
| Longer search | `--seconds 180` |
| Ignore Google, use built-in estimate | `--estimate` |

Results print on screen and are saved to `output/schedule_<date>.md` and `.csv`.
Needs Python 3.9+ only, no extra packages.

---

## 2. Customer file

Default file: `customers.csv` (not stored in git, it has customer names). `customers.example.csv`
is a sample. You can paste straight from Excel (tab separated).

**Columns:** Name, City, Team, Time In Home, Code, Arrive After, Arrive No Later than, Depart before, Type, Strict

| Column | What to enter |
|---|---|
| **City** | A code from `city_abbr.json` (e.g. `jol`) or a full name like `Homer Glen, IL` (state optional, defaults to IL). New code: add a line to `city_abbr.json`. New city: also add a line to `city_coords.json`. |
| **Team** | Blank = any team. `3` = prefers Team 3 (moved only if needed, and noted in the Notes column). `3!` = **must** be Team 3 (see rule 1). |
| **Time In Home** | Minutes for a **2-person** team. A 3-person team's time is multiplied by 2/3. |
| **Code** | One character that fills the three time columns from the `arrival_codes` table in `config.json` (leave those columns blank). Code **`C`** = custom: put Arrive After, Arrive No Later than and Depart Before in the three columns right after Code. Times can be `0800` or `08:00`. An unknown code stops the run and names the customer. |
| **Type** | `I`, `O`, `W`, `A`, `M`. Priority: I = O > W > A > M. Within the same rank, the longer Time In Home goes first. |
| **Strict** | Blank = normal. **Any mark (e.g. `Y`) = everything in that row must be followed, no flexibility:** the Team column is treated as locked (same as `3!`) and Arrive After, Arrive No Later than and Depart Before must all be met. |

---

## 3. The rules, strongest first

Higher rules always beat lower ones. If two rules collide, the one nearer the top wins. Every
number below can be changed in `config.json`.

### Level 1 — Never broken (hard rules)

| # | Rule | Detail |
|---|---|---|
| 1 | **Locked team** | A customer marked `3!`, or any customer with a mark in Strict and a Team, is never moved. If their team isn't working that day (or can't take their Type) they are left off and listed as NOT SCHEDULED. |
| 2 | **Strict rows** | A row marked Strict has its team and all three times followed exactly, and is never traded for driving time, balance or any other rule. If the times truly can't be met, the run prints a WARNING naming the customer and marks the row "STRICT TIME NOT MET". |
| 3 | **Who may do I and O cleans** | Only Teams 1, 4, 2, 6, preferred in that order (`priority_allowed_teams`). |
| 4 | **Every working team gets work** | `use_all_teams` |

### Level 2 — Nearly never broken (heavy penalties)

| # | Rule | Detail |
|---|---|---|
| 5 | **Back by 17:30** | Teams leave 08:00 (`day_start`) and must return by `day_end`. |
| 6 | **Customer time windows** | Arriving before "Arrive After", starting after "Arrive No Later than", or finishing after "Depart before" counts as a violation, in minutes, weighted by Type: I=8, O=8, W=4, A=2, M=1. Windows are minimized before driving time. |

### Level 3 — Geography (keeps routes tight)

| # | Rule | Detail |
|---|---|---|
| 7 | **One team per region** | Outlying towns (farther than `balance_radius_miles`, 10, from the office) within `region_miles` (8) of each other stay on one team, e.g. Riverside/La Grange or Mokena/New Lenox (`split_penalty`). |
| 8 | **Outlying stops stay close** | A team's outlying stops must be within `cluster_miles` (18) of each other (`cluster_penalty`). |
| 9 | **No near stop in the middle of a far run** | A nearby town (e.g. Channahon) may **start or end** the southern run, but not sit between two outlying stops if it adds more than `detour_miles` (8) of driving, e.g. never Coal City > Channahon > Wilmington (`detour_penalty`). |
| 10 | **No out-and-back** | A route moves steadily away from the office and back, e.g. Channahon > Morris > Coal City > Braidwood > Wilmington (`radial_penalty`). |
| 11 | **Less driving** | Driving time is weighted 3x (`travel_weight`). |

### Level 4 — Preferences (bend these first)

| # | Rule | Detail |
|---|---|---|
| 12 | **Preferred team** | A customer stays on their preferred team unless that breaks a rule above (`team_preference_penalty`). Team changes before any arrival time does. |
| 13 | **3-person teams** | A 3-person crew goes first to Teams 1, 4, 2, 6, then 3, 5 (`large_team_preference`). |

### Level 5 — Balance (lightest touch)

| # | Rule | Detail |
|---|---|---|
| 14 | **Finish by 4:00 pm** | Every team is nudged to finish its last customer by `finish_target` (16:00) (`over_target_penalty`). |
| 15 | **Even out the near-town teams** | Only Shorewood, Joliet and other towns within 10 miles of the office are moved around to even out workload (`balance_penalty`). Outlying regions are never spread out to balance. |

**Other:** same-city legs are 10 minutes (`same_city_minutes`) plus the day/rush adjustment below.

---

## 4. Travel times

Drive time depends on the schedule date's weekday and each team's departure time.

* **With a Google Maps API key** (environment variable `GOOGLE_MAPS_API_KEY`, Routes API enabled):
  uses Google's predicted traffic for that date, hour by hour. Cached in `cache/`.
* **Without a key:** built-in estimate = typical weekday minutes between cities
  (`city_travel_minutes.json`) plus a day adjustment (Friday +10, Thursday +3, weekends -3) and
  +5 in rush hours (07:00-09:00 and 15:30-18:30). Settings are under `traffic` in `config.json`.

---

## 5. Files

| File | Purpose |
|---|---|
| `build_schedule.py` | Run this |
| `solver.py` | Route search |
| `travel.py` | Travel times |
| `config.json` | All the settings and rule weights |
| `customers.csv` | Today's customers (not in git) |
| `city_abbr.json` | City codes used in the City column |
| `city_coords.json` | City locations (latitude, longitude) |
| `city_travel_minutes.json` | Typical drive times between cities |

No city names are hard-coded in the programs. This folder is a git repository; each run's
`output/`, `cache/` and `last_run.json` are not tracked.
