#!/usr/bin/env python3
"""Build the daily cleaning-team schedule.

Usage:
    python3 build_schedule.py                       # asks which teams are working, schedules tomorrow
    python3 build_schedule.py --date 2026-11-16     # a specific day
    python3 build_schedule.py --teams 1,2,4,6 --large 1,4   # no questions asked (--large 99 --large-count 2 = program picks which 2)
    python3 build_schedule.py --customers my_week.csv --seconds 120

See README.md for the customer file format and the travel-time options.
"""
import argparse
import csv
import datetime as dt
import json
import os
import sys
from zoneinfo import ZoneInfo

from solver import Problem, solve
from travel import DAY_NAMES, build_travel

HERE = os.path.dirname(os.path.abspath(__file__))
LAST_RUN = os.path.join(HERE, 'last_run.json')


def hm(text):
    """Accepts 08:00, 0800, 800 (spaces ignored) and returns minutes after midnight."""
    t = text.strip().replace(' ', '').replace(':', '')
    if not t.isdigit() or not 3 <= len(t) <= 4:
        raise ValueError(f"'{text}' is not a time like 0800 or 08:00")
    h, m = int(t[:-2]), int(t[-2:])
    if h > 23 or m > 59:
        raise ValueError(f"'{text}' is not a valid time")
    return h * 60 + m


def fmt(minute):
    return f"{minute // 60:02d}:{minute % 60:02d}"


# ----------------------------------------------------------------------------- input
def load_city_abbr():
    """city_abbr.json maps the short codes used in customers.csv to city names."""
    path = os.path.join(HERE, 'city_abbr.json')
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    return {k.strip().lower(): v.strip() for k, v in data.items() if not k.startswith('_')}


def load_customers(path, cfg):
    with open(path, newline='', encoding='utf-8-sig') as f:
        text = f.read()
    first = text.splitlines()[0]
    delim = '\t' if '\t' in first else ','
    rows = list(csv.reader(text.splitlines(), delimiter=delim))
    header = [h.strip().lower() for h in rows[0]]

    def col(*names):
        for n in names:
            for k, h in enumerate(header):
                if h.startswith(n):
                    return k
        raise SystemExit(f"Customer file is missing a '{names[0]}' column.")

    strict_ix = next((k for k, h in enumerate(header) if h.startswith('strict') or h.startswith('must')), None)
    has_code = any(h == 'code' for h in header)
    if has_code:
        ix = dict(name=col('last', 'name'), city=col('city'), team=col('team'), mins=col('time in home'),
                  code=header.index('code'), type=col('type'))
        codes = {str(k).strip().upper(): v for k, v in cfg['arrival_codes'].items()}
    else:        # older files with the three time columns spelled out
        ix = dict(name=col('last', 'name'), city=col('city'), team=col('team'), mins=col('time in home'),
                  after=col('arrive after'), late=col('arrive no later'), dep=col('depart'), type=col('type'))
    abbr = load_city_abbr()
    customers = []
    for line_no, r in enumerate(rows[1:], 2):
        if not any(x.strip() for x in r):
            continue
        r = list(r) + [''] * (len(header) + 4 - len(r))
        name = r[ix['name']].strip().rstrip(',').strip()
        if 'first' in header and r[header.index('first')].strip():
            name = f"{name}, {r[header.index('first')].strip()}"
        city = r[ix['city']].strip().rstrip(',').strip()
        city = abbr.get(city.split(',')[0].strip().lower(), city)     # abbreviation -> city name
        if ',' not in city:
            city = f"{city.title()}, {cfg['default_state']}"
        team = r[ix['team']].strip()
        lock = team.endswith('!')            # "3!" = must be on team 3
        team = team.rstrip('!').strip()
        if lock and not team:
            raise SystemExit(f"Line {line_no} ({name}): Team '!' needs a team number, like 3!")
        try:
            if has_code:
                code = r[ix['code']].strip().upper()
                if code == 'C':     # custom: the three times follow the Code column
                    k = ix['code']
                    after, late, depart = (hm(r[k + 1]), hm(r[k + 2]), hm(r[k + 3]))
                elif code in codes:
                    after, late, depart = (hm(x) for x in codes[code])
                else:
                    raise SystemExit(f"Line {line_no} ({name}): unknown arrival code '{code}'. "
                                     f"Use C or one of {', '.join(codes)}.")
            else:
                after, late, depart = hm(r[ix['after']]), hm(r[ix['late']]), hm(r[ix['dep']])
        except ValueError as e:
            raise SystemExit(f"Line {line_no} ({name}): {e}")
        # Strict flag: Y = team and times, R = route (team) only, C = times (code) only
        flag = r[strict_ix].strip().upper() if strict_ix is not None else ''
        if flag not in ('', 'Y', 'R', 'C'):
            raise SystemExit(f"Line {line_no} ({name}): Strict '{flag}' must be Y, R, C or blank.")
        if flag == 'R' and not team:
            raise SystemExit(f"Line {line_no} ({name}): Strict 'R' needs a number in the Team column.")
        if flag in ('Y', 'R') and team:
            lock = True
        strict = 'Y' if flag in ('Y', 'C') else ''     # 'strict' = the times must be met
        customers.append(dict(
            strict=strict, lock=lock, name=name, city=city, pref=team if team else None,
            minutes=int(r[ix['mins']]), after=after, late=late,
            depart=depart, type=r[ix['type']].strip().upper()))
    for c in customers:
        if c['type'] not in cfg['type_weights']:
            raise SystemExit(f"{c['name']}: Type '{c['type']}' must be one of {list(cfg['type_weights'])}.")
    return customers


def load_last():
    try:
        with open(LAST_RUN) as f:
            return json.load(f)
    except Exception:
        return {}


def ask(prompt, default=None):
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or (default or "")


def get_teams(args, cfg):
    """Which teams work today, and which of them have 3 people.
    --large 1,4  = exactly those teams have 3 people;  --large 99 --large-count 2 = the program picks which 2;
    blank/none = nobody has 3."""
    roster = [str(t) for t in cfg['all_teams']]
    last = load_last()
    last_large = last.get('large_text', '')
    interactive = sys.stdin.isatty()
    teams_text, large_text = args.teams, args.large
    if teams_text is None:
        if interactive:
            print(f"Teams: {', '.join(roster)}")
            teams_text = ask("Which teams are working today (comma separated, or 'all')",
                             cfg.get('default_teams', 'all'))
        else:
            teams_text = cfg.get('default_teams', 'all')
    if teams_text.strip().lower() == 'all':
        teams_text = ",".join(roster)
    labels = [t.strip() for t in teams_text.split(',') if t.strip()]
    for t in labels:
        if t not in roster:
            raise SystemExit(f"Team '{t}' isn't one of your teams ({', '.join(roster)}). Edit all_teams in config.json to change the list.")
    if len(set(labels)) != len(labels):
        raise SystemExit("Each team can only be listed once.")
    if large_text is None:
        if interactive:
            large_text = ask(f"Which teams will have {cfg['large_team_size']} people? "
                             f"(e.g. 1,4 - or 99 to let the program pick which; blank = none)",
                             last.get('large_text') or None)
        else:
            large_text = last.get('large_text', '')
    large_text = (large_text or '').strip()
    n_large = 0
    if large_text == '99':
        mode, large = 'count', []
        count_text = args.large_count
        if count_text is None:
            if interactive:
                count_text = ask(f"How many teams will have {cfg['large_team_size']} people", str(last.get('large_count', '')) or None)
            else:
                count_text = str(last.get('large_count', ''))
        try:
            n_large = int(str(count_text).strip())
        except ValueError:
            raise SystemExit(f"With --large 99, also give how many teams have {cfg['large_team_size']} people, "
                             "like --large-count 2.")
        if not 0 <= n_large <= len(labels):
            raise SystemExit(f"{n_large} teams can't have {cfg['large_team_size']} people when only {len(labels)} teams are working.")
    else:
        mode = 'fixed'
        large = [t.strip() for t in large_text.split(',') if t.strip()]
        for t in large:
            if t not in labels:
                raise SystemExit(f"Team {t} is marked as {cfg['large_team_size']} people but isn't working today ({', '.join(labels)}).")
    with open(LAST_RUN, 'w') as f:
        json.dump({'teams': labels, 'large_text': large_text, 'large_count': n_large}, f)
    return {t: cfg['base_team_size'] for t in labels}, mode, large, n_large


# ----------------------------------------------------------------------------- output
def clock(text):
    """'13:05' -> '1:05 pm'."""
    h, m = map(int, text.split(':'))
    return f"{h % 12 or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def screen_report(rows, target, source, total_travel, outside, skipped, color=None):
    """The schedule laid out for the terminal, one block per team."""
    if color is None:
        color = sys.stdout.isatty()

    def paint(text, style):
        return f"\033[{style}m{text}\033[0m" if color else text

    wide = 78
    out = ['=' * wide, paint(f" SCHEDULE  {target:%A %B} {target.day}, {target.year}", '1'),
           f" Travel times: {source}", '=' * wide]
    team = None
    for t, size, stop, name, city, kind, drive, start, end, home, note in rows:
        if t != team:
            team = t
            back = next(r[7] for r in rows if r[0] == t and r[2] == 'Return')
            title = f" TEAM {t}  ({size} people)"
            out += ['', paint(f"{title}{'back ' + clock(back):>{wide - len(title)}}", '1;7'),
                    f"  #  {'Start':<10}{'End':<10}{'Customer':<22}{'City':<15}{'Type':<5}{'Home':>4}{'Drive':>6}"]
        if stop == 'Return':
            out.append(f"     Return to office{drive:>58}")
            continue
        out.append(f"  {stop:<3}{clock(start):<10}{clock(end):<10}{name[:21]:<22}"
                   f"{city.split(',')[0][:14]:<15}{kind:<5}{home:>4}{drive:>6}")
        if note:
            problem = any(w in note for w in ('STRICT', 'min ', 'prefers'))
            out.append('     ' + paint('> ' + note, '1;33' if problem else '2'))
    out += ['', '=' * wide, f" Total driving: {total_travel} minutes"]
    out.append(" Every customer's time window is met." if not outside else
               paint(f" {outside} stop(s) outside a customer's time window - see the > lines.", '1;33'))
    if skipped:
        out.append(paint(' NOT SCHEDULED:', '1;31'))
        out += [paint(f"   {n}  ({why})", '1;31') for n, why in skipped]
    out.append('=' * wide)
    return '\n'.join(out)


def describe(problem, assign, travel_source, target):
    p = problem
    p.apply(assign)
    lines_md = []
    rows_csv = []
    notes_total = 0
    moved = 0
    total_travel = 0
    finishes = []
    day = DAY_NAMES[target.weekday()]
    head = (f"# Schedule for {day} {target.strftime('%B')} {target.day}, {target.year}\n\n"
            f"Travel times: {travel_source}. Teams leave {fmt(p.day_start)}, no waiting between stops, "
            f"back by {fmt(p.day_end)}.\n")
    big = [t for t in p.teams if p.team_sizes[t] == p.large_size]
    if big:
        how = ' (chosen by the program)' if p.large_mode == 'count' else ''
        head += f"\n{p.large_size}-person teams{how}: {', '.join('Team ' + t for t in big)}.\n"
    lines_md.append(head)
    lines_md.append("| Team (people) | Stop | Travel | Start–End | Time in home | Customer | Notes |")
    lines_md.append("|---|---|---|---|---|---|---|")
    for t in p.teams:
        route = tuple(assign[t])
        label = f"**Team {t}** ({p.team_sizes[t]})"
        if not route:
            lines_md.append(f"| {label} | – | | | | no customers | |")
            continue
        pen, travel, back, stops, ret = p.run_team(t, route)
        total_travel += travel
        for n, (i, leg, start, end, early, late, over) in enumerate(stops, 1):
            c = p.customers[i]
            notes = []
            if early:
                notes.append(f"arrives {early} min before 'Arrive after'")
            if late:
                notes.append(f"{late} min after 'Arrive no later than'")
            if over:
                notes.append(f"{over} min past 'Depart before'")
            sm = c.get('strict', '')
            if (sm in ('Y', 'A') and (early or late)) or (sm in ('Y', 'D') and over):
                notes.insert(0, "STRICT TIME NOT MET")
            if notes:
                notes_total += 1
            team_locked = c['lock'] and c['pref'] == t
            if sm:     # Strict times: show what has to be met
                what = f"Team {t} and time locked" if team_locked else "Time locked"
                notes.append(f"{what}: arrive {clock(fmt(c['after']))} to {clock(fmt(c['late']))}, "
                             f"leave by {clock(fmt(c['depart']))}")
            elif team_locked:
                notes.append(f"Team {t} locked")
            if c['pref'] and c['pref'] != t:
                moved += 1
                if c['pref'] in p.team_sizes:
                    notes.insert(0, f"prefers Team {c['pref']}; moved to Team {t}")
                else:
                    notes.insert(0, f"prefers Team {c['pref']} (not working today)")
            who = f"{c['name']} ({c['city'].split(',')[0]}, {c['type']})"
            note = "; ".join(notes)
            lines_md.append(f"| {label if n == 1 else ''} | {n} | {leg} | {fmt(start)}–{fmt(end)} | "
                            f"{end - start} | {who} | {('**' + note + '**') if note else ''} |")
            rows_csv.append([t, p.team_sizes[t], n, c['name'], c['city'], c['type'], leg,
                             fmt(start), fmt(end), end - start, note])
        flag = "" if back <= p.day_end else " **after cutoff**"
        last_out = stops[-1][3]
        finishes.append((t, last_out, any(p.customers[i]['far'] for i in route)))
        lines_md.append(f"| | Return | {ret} | back {fmt(back)}{flag} | | | |")
        rows_csv.append([t, p.team_sizes[t], 'Return', '', p.office, '', ret, fmt(back), '', '', ''])
    if finishes:
        target = p.finish_target
        bal = [(t, f) for t, f, far in finishes if not far]
        lines_md.append("\nLast customer finished: " + ", ".join(
            f"Team {t} {fmt(f)}{' (outlying region)' if far else ''}" for t, f, far in finishes) + ".")
        if len(bal) > 1:
            lines_md.append(f"Balanced teams (only towns within {p.radius:g} miles of the office): "
                            f"spread {max(f for _, f in bal) - min(f for _, f in bal)} min"
                            + (f"; after {fmt(target)}: " + ", ".join(t for t, f in bal if f > target) if any(f > target for _, f in bal) else "")
                            + ". Teams with an outlying region keep their route.")
    lines_md.append(f"\nTotal driving: {total_travel} minutes. "
                    + ("Every customer's time window is met." if notes_total == 0
                       else f"{notes_total} stop(s) outside a customer window (bold above)."))
    if moved:
        lines_md.append(f"{moved} customer(s) are not on their preferred team (see the Notes column).")
    return "\n".join(lines_md) + "\n", rows_csv, total_travel, notes_total


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--customers', default=os.path.join(HERE, 'customers.csv'))
    ap.add_argument('--config', default=os.path.join(HERE, 'config.json'))
    ap.add_argument('--date', help='YYYY-MM-DD. Default: tomorrow.')
    ap.add_argument('--teams', help='Team numbers/names, e.g. 1,2,3,6')
    ap.add_argument('--large', help='Which teams have 3 people, e.g. 1,4 - or 99 to let the program pick which.')
    ap.add_argument('--large-count', dest='large_count', help='With --large 99: how many teams have 3 people, e.g. 2.')
    ap.add_argument('--seconds', type=int, help='How long to search (default from config.json).')
    ap.add_argument('--estimate', action='store_true', help='Skip Google and use the built-in travel estimate.')
    ap.add_argument('--workers', type=int, help='CPU processes to use (default: all but one).')
    args = ap.parse_args()

    with open(args.config) as f:
        cfg = json.load(f)
    tz = ZoneInfo(cfg['timezone'])
    target = dt.date.fromisoformat(args.date) if args.date else (dt.datetime.now(tz).date() + dt.timedelta(days=1))

    customers = load_customers(args.customers, cfg)
    import custom_times
    added, differ = custom_times.save_from(args.customers)
    if added:
        print('Saved new custom times: ' + '; '.join(added))
    if differ:
        print('NOTE: using the times in the customers file, which differ from custom_times.csv, for: '
              + '; '.join(differ) + '. Edit custom_times.csv to change them for good.')
    team_sizes, large_mode, large_fixed, n_large = get_teams(args, cfg)
    # A customer locked to a team (Team column like "3!") is never moved: if that team isn't
    # working that day, or can't take their Type, they are left off the schedule and listed.
    skipped = []
    keep = []
    allowed = {str(x) for x in cfg.get('priority_allowed_teams', [])}
    for c in customers:
        if c['lock'] and c['pref'] not in team_sizes:
            skipped.append((c['name'], f"locked to Team {c['pref']}, which is not working"))
        elif c['lock'] and c['type'] in cfg.get('priority_types', []) and c['pref'] not in allowed:
            skipped.append((c['name'], f"Type {c['type']} cannot go on locked Team {c['pref']}"))
        else:
            keep.append(c)
    customers = keep

    cities = [cfg['office']] + sorted({c['city'] for c in customers if c['city'] != cfg['office']})
    travel, source = build_travel(cities, cfg, target, force_estimate=args.estimate)
    print(f"\nScheduling {len(customers)} customers on {len(team_sizes)} teams for "
          f"{DAY_NAMES[target.weekday()]} {target} ({source}).")

    problem = Problem(customers, team_sizes, travel, cfg, large_mode=large_mode, large_fixed=large_fixed, n_large=n_large)
    if problem.priority_warning:
        print("Note: " + problem.priority_warning)
    seconds = args.seconds or cfg['search_seconds']
    print(f"Searching for the best routes ({seconds} seconds)...")
    cost, assign = solve(problem, seconds=seconds, workers=args.workers)
    for attempt in range(1, 4):                  # times marked Strict must be met: keep searching if not
        broken = problem.strict_violations(assign)
        if not broken and not problem.lock_violations(assign):
            break
        print(f"Search {attempt}: {len(broken)} Strict time(s) not met yet; searching again...")
        cost2, assign2 = solve(problem, seconds=seconds, workers=args.workers, seed=1000 + 100 * attempt)
        if cost2 < cost:
            cost, assign = cost2, assign2
    wrong = problem.lock_violations(assign)
    if wrong:
        print("WARNING - these customers are locked to a team but could not be put on it: " + ", ".join(wrong))
    broken = problem.strict_violations(assign)
    if broken:
        print("WARNING - these Strict times could NOT be met: "
              + "; ".join(f"{n} ({w})" for n, w in broken)
              + ". Try fewer customers on that team, more teams, or change the times.")
    if cost >= 1_000_000:
        print("Could not satisfy the basic rules (every team used / Type I and O on their allowed teams). Check the team setup.")

    md, rows, total_travel, outside = describe(problem, assign, source, target)
    if skipped:
        md += "\n**NOT SCHEDULED (locked team):** " + "; ".join(f"{n} ({why})" for n, why in skipped) + "\n"
    print("\n" + screen_report(rows, target, source, total_travel, outside, skipped))

    out_dir = os.path.join(HERE, 'output')
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, f"schedule_{target.isoformat()}")
    with open(base + '.md', 'w', encoding='utf-8') as f:
        f.write(md)
    with open(base + '.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['Team', 'Team size', 'Stop', 'Customer', 'City', 'Type', 'Travel min', 'Start',
                    'End', 'Time in home', 'Notes'])
        w.writerows(rows)
    print(f"Saved {base}.md and {base}.csv")


if __name__ == '__main__':
    main()
