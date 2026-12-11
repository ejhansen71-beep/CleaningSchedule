#!/usr/bin/env python3
"""
step1_customers.py - STEP 1: build customers.csv from the ArrivalTimes route paste.

    ../Customers/ArrivalTimes/input.txt  -->  customers.csv

Fills in from each client line:
    Type          1st letter at the start of the line
    Code          2nd letter at the start of the line
    Last, First   the name
    City          town abbreviation after the first name
    Team          single digit next to the town (preferred team), if any
    Time In Home  the TIH column
It asks which routes in the paste were 3-person teams and converts their TIH
back to the 2-person time that build_schedule.py expects (x 3/2).
    Strict        R = has a preferred team, C = custom time (Code C), Y = both
For Code C customers the three times are filled in from custom_times.csv
(matched on Last, First, City). Times you typed into the old customers.csv for a
new customer are saved to custom_times.csv first. An existing customers.csv is first copied to
customers_<timestamp>.csv.
"""
import argparse
import csv
import datetime as dt
import json
import os
import re
import shutil
import sys
from collections import Counter

import custom_times
from build_schedule import load_city_abbr

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INPUT = os.path.join(HERE, '..', 'Customers', 'ArrivalTimes', 'input.txt')
COLUMNS = ['Last', 'First', 'City', 'Team', 'Time In Home', 'Code', 'Arrive After',
           'Arrive No Later than', 'Depart before', 'Type', 'Strict']

TIME_RE = re.compile(r'\d{1,2}:\d{2}\s*[ap]m', re.IGNORECASE)
TOWN_RE = re.compile(r'[A-Z]{2,4}')
TEAMS_RE = re.compile(r'[1-6](?:,[1-6])*')
ROUTE_RE = re.compile(r'^\s*Route\s+(\S+)', re.IGNORECASE)


def ask_large_routes(routes, answer=None):
    """Which routes were 3-person teams? Re-asks until the answer is valid."""
    while True:
        given = answer is not None
        if not given:
            try:
                answer = input(f"Which routes in the input are 3-person teams? "
                               f"({','.join(routes)}; e.g. 3,5 - Enter for none): ")
            except EOFError:
                sys.exit('\nERROR: no answer given. customers.csv not changed.')
        picked = [x for x in re.split(r'[,\s]+', answer.strip().lower()) if x and x != 'none']
        bad = [x for x in picked if x not in [r.lower() for r in routes]]
        if not bad:
            return {r for r in routes if r.lower() in picked}
        message = f"Not a route in the input: {', '.join(bad)}"
        if given:
            sys.exit(f'ERROR: {message}. customers.csv not changed.')
        print(message)
        answer = None


def load_json(name):
    with open(os.path.join(HERE, name), encoding='utf-8') as f:
        return json.load(f)


def town_and_team(tokens, towns, who):
    """Words after the first name, e.g. ['LPT', '4', 'pref'] -> ('LPT', '4')."""
    known = [t for t in tokens if t.lower() in towns]
    caps = [t for t in tokens if TOWN_RE.fullmatch(t)]
    town = (known or caps or [''])[-1]
    if not town:
        print(f"NOTE: no town found for '{who}'; City left blank.")
    elif not known:
        print(f"NOTE: town '{town}' ({who}) is not in city_abbr.json - add it there.")
    team = next((t for t in tokens if TEAMS_RE.fullmatch(t)), '')
    if ',' in team:
        print(f"NOTE: '{who}' lists teams {team}; used {team[0]}.")
    return town, team[:1]


def strict_flag(team, code):
    """R = route (team) is strict, C = custom time is strict, Y = both."""
    if team and code == 'C':
        return 'Y'
    if team:
        return 'R'
    return 'C' if code == 'C' else ''


def parse_routes(text, towns, codes, types, large=(), factor=1.5):
    """Route paste -> list of customers.csv rows (dicts) in paste order."""
    rows = []
    route = None
    for line in text.splitlines():
        heading = ROUTE_RE.match(line)
        if heading:
            route = heading.group(1)
            continue
        fields = [f.strip() for f in line.split('\t')]
        at = next((i for i, f in enumerate(fields) if TIME_RE.fullmatch(f)), None)
        if at is None:
            continue                      # headers, totals, route lines
        name = next((f for f in fields[:at] if ',' in f and re.search('[A-Za-z]', f)), None)
        if name:
            last, _, rest = name.partition(',')
            words = rest.split()
            last, first, after_first = last.strip(), (words or [''])[0], words[1:]
        else:
            name = fields[1] if len(fields) > 1 and fields[0] else ''
            if not name or TIME_RE.fullmatch(name) or re.fullmatch(r'[\d.%]+', name):
                continue                  # "Return To Office", driver notes
            # "First Last TOWN": everything from the town onward is not the name.
            tokens = name.split()
            cut = next((i for i, t in enumerate(tokens) if i and t.lower() in towns), len(tokens))
            words = [t for t in tokens[:cut] if not TEAMS_RE.fullmatch(t)]
            first = words[0] if len(words) > 1 else ''
            last, after_first = ' '.join(words[1:] or words), tokens[cut:]
            print(f"NOTE: '{name}' has no comma; last name read as '{last}'.")

        city, team = town_and_team(after_first, towns, last)
        prefix = fields[0].upper()
        kind, code = prefix[0:1], prefix[1:2]
        if kind not in types:
            print(f"NOTE: '{last}' has Type '{kind}', which the scheduler does not know.")
        if code != 'C' and code not in codes:
            print(f"NOTE: '{last}' has Code '{code}', which is not in config.json.")
        tih = fields[at + 1] if at + 1 < len(fields) else ''
        if not tih.isdigit():
            print(f"NOTE: no Time In Home found for '{last}'; left blank.")
            tih = ''
        elif route in large:
            tih = str(int(int(tih) * factor + 0.5))
        rows.append({'Last': last, 'First': first, 'City': city, 'Team': team, 'Time In Home': tih,
                     'Code': code, 'Type': kind, 'Strict': strict_flag(team, code)})
    return rows


def main():
    ap = argparse.ArgumentParser(description='Build customers.csv from the route paste.')
    ap.add_argument('--input', default=DEFAULT_INPUT, help='Route paste (default: ArrivalTimes input.txt)')
    ap.add_argument('--three', help='3-person routes, e.g. 3,5 or none (skips the question)')
    ap.add_argument('--output', default=os.path.join(HERE, 'customers.csv'))
    args = ap.parse_args()

    try:
        with open(args.input, encoding='utf-8-sig') as f:
            text = f.read()
    except FileNotFoundError:
        sys.exit(f"ERROR: input file not found: {os.path.normpath(args.input)}")

    cfg = load_json('config.json')
    towns = {k.strip().lower() for k in load_json('city_abbr.json')}
    routes = list(dict.fromkeys(m.group(1) for m in map(ROUTE_RE.match, text.splitlines()) if m))
    large = ask_large_routes(routes, args.three) if routes else set()
    rows = parse_routes(text, towns, cfg['arrival_codes'], cfg['type_weights'], large,
                        cfg['large_team_size'] / cfg['base_team_size'])
    if not rows:
        sys.exit('ERROR: no client rows found. Is it the right paste? customers.csv not changed.')

    added, _ = custom_times.save_from(args.output)
    if added:
        print('Saved new custom times: ' + '; '.join(added))
    stored, abbr = custom_times.load(), load_city_abbr()
    unused = []
    for r in rows:
        values = stored.get(custom_times.key(r['Last'], r['First'], r['City'], abbr))
        if values and r['Code'] == 'C':
            r.update(zip(custom_times.TIMES, values))
        elif values:
            unused.append(f"{r['Last']}, {r['First']} (Code {r['Code']})")

    if os.path.exists(args.output):
        base, ext = os.path.splitext(args.output)
        backup = f"{base}_{dt.datetime.now():%Y%m%d_%H%M%S}{ext}"
        shutil.copyfile(args.output, backup)
        print(f"Old file saved as {os.path.basename(backup)}")

    with open(args.output, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, restval='')
        writer.writeheader()
        writer.writerows(rows)

    print(f"\n  {'#':>2}  {'Customer':<24}{'City':<6}{'Team':<6}{'TIH':<6}{'Code':<6}{'Type':<6}Strict")
    print('  ' + '-' * 66)
    for n, r in enumerate(rows, 1):
        who = f"{r['Last']}, {r['First']}" if r['First'] else r['Last']
        print(f"  {n:>2}  {who[:23]:<24}{r['City']:<6}{r['Team']:<6}{r['Time In Home']:<6}"
              f"{r['Code']:<6}{r['Type']:<6}{r['Strict']}")
        if r.get('Arrive After'):
            print(f"        custom: arrive {r['Arrive After']} to {r['Arrive No Later than']}, "
                  f"leave by {r['Depart before']}")
    print(f"\nWrote {len(rows)} customer(s) to {os.path.basename(args.output)}.")
    if large:
        print('TIH converted to 2-person time for route(s): ' + ', '.join(sorted(large)))
    repeats = [k for k, count in Counter((r['Last'], r['First'], r['City']) for r in rows).items() if count > 1]
    if repeats:
        print('NOTE: listed more than once: ' + '; '.join(f'{k[0]}, {k[1]} ({k[2]})' for k in repeats))
    if unused:
        print('NOTE: saved custom times NOT used (input code is not C): ' + '; '.join(unused))
    custom = [f"{r['Last']}, {r['First']}" for r in rows if r['Code'] == 'C' and not r.get('Arrive After')]
    if custom:
        print('NOTE: no saved times - fill in all three in customers.csv for: ' + '; '.join(custom))
    print('NEXT: add any custom times, check the Strict flags, then run build_schedule.py.')


if __name__ == '__main__':
    main()
