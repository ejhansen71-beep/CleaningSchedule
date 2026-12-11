"""custom_times.csv: the saved times for Code C customers, keyed on Last, First, City.

New customers are added automatically from customers.csv. Existing rows are never
changed by a program - edit custom_times.csv yourself to update a customer.
"""
import csv
import os

from build_schedule import hm, load_city_abbr

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'custom_times.csv')
TIMES = ['Arrive After', 'Arrive No Later than', 'Depart before']
COLUMNS = ['Last', 'First', 'City'] + TIMES


def key(last, first, city, abbr):
    """City codes that mean the same town (e.g. brdw / brwd) match each other."""
    town = city.split(',')[0].strip().lower()
    town = abbr.get(town, town).split(',')[0].strip().lower()
    return last.strip().lower(), first.strip().lower(), town


def read_rows(path):
    with open(path, newline='', encoding='utf-8-sig') as f:
        text = f.read()
    if not text.strip():
        return [], []
    delim = '\t' if '\t' in text.splitlines()[0] else ','
    reader = csv.DictReader(text.splitlines(), delimiter=delim)
    return list(reader), reader.fieldnames


def load():
    """-> {key: [after, no later than, depart before]}. Stops on a bad stored time."""
    if not os.path.exists(PATH):
        return {}
    abbr = load_city_abbr()
    rows, header = read_rows(PATH)
    missing = [c for c in COLUMNS if header and c not in header]
    if missing:
        raise SystemExit(f"custom_times.csv is missing column(s): {', '.join(missing)}")
    stored = {}
    for r in rows:
        values = [(r[c] or '').strip() for c in TIMES]
        if not (r['Last'] or '').strip():
            continue
        try:
            for v in values:
                hm(v)
        except ValueError as e:
            raise SystemExit(f"custom_times.csv, {r['Last']}, {r['First']}: {e}")
        stored[key(r['Last'], r['First'] or '', r['City'] or '', abbr)] = values
    return stored


def save_from(customers_path):
    """Add Code C customers with all three times from a customers file.
    -> (names added, names whose times differ from what is stored)."""
    if not os.path.exists(customers_path):
        return [], []
    rows, _ = read_rows(customers_path)
    abbr, stored = load_city_abbr(), load()
    new, added, differ = [], [], []
    for r in rows:
        r = {(k or '').strip().lower(): (v or '').strip() for k, v in r.items() if k}
        last, first, city = r.get('last', ''), r.get('first', ''), r.get('city', '')
        values = [r.get(c.lower(), '') for c in TIMES]
        if r.get('code', '').upper() != 'C' or not (last and first and city):
            continue
        try:
            minutes = [hm(v) for v in values]
        except ValueError:
            continue                          # not filled in yet
        k = key(last, first, city, abbr)
        if k not in stored:
            stored[k] = values
            new.append(dict(zip(COLUMNS, [last, first, city] + values)))
            added.append(f'{last}, {first}')
        elif [hm(v) for v in stored[k]] != minutes:
            differ.append(f'{last}, {first}')
    if new:
        header = read_rows(PATH)[1] if os.path.exists(PATH) else None
        needs_newline = False
        if header:
            with open(PATH, 'rb') as f:
                needs_newline = not f.read().endswith((b'\n', b'\r'))
        with open(PATH, 'a', newline='', encoding='utf-8') as f:
            if needs_newline:
                f.write('\n')
            writer = csv.DictWriter(f, fieldnames=header or COLUMNS, restval='')
            if not header:
                writer.writeheader()
            writer.writerows(new)
    return added, differ
