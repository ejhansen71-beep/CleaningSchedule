"""Route/assignment search for the cleaning teams.

Rules (all configurable in config.json):
  * Every team leaves the office at day_start and every team must be back by day_end.
  * Teams drive straight from stop to stop: no waiting.  Arriving before "Arrive After",
    starting after "Arrive No Later Than", or finishing after "Depart Before" are
    violations (counted in minutes, weighted by customer type: I > W > A > M).
  * Time In Home in the customer file is for a team of base_team_size people; a larger team
    finishes proportionally faster (time * base / team size).
  * A customer's Team number is a preference: they are scheduled on that team unless that would
    cause a time-window violation (a team change costs less than any window violation).
    A blank Team means any team.
  * Priority types (I and O, same rank) may only go on the teams listed in
    priority_allowed_teams; every team must get work (optional).
  * Within the same rank, the customer with the longer Time In Home takes precedence
    (tiny extra weight per minute in home).
Objective: fewest weighted violation minutes first, then driving time, with a light balance (every team's last customer
finished by finish_target, and the earliest and latest teams as close together as possible),
then the least total driving.  Balancing is deliberately weak next to driving time and is only
applied to teams whose customers are all within balance_radius_miles of the office; a team with
a farther customer keeps its tight geographic route and is left out of the balancing.
"""
import math
import multiprocessing as mp
import random
import time

from travel import _haversine, _load_coords, city_key

BIG = 1_000_000
LOCK = 10_000_000   # a customer whose team is locked on another team
STRICT = 100000    # a minute past a time marked Strict costs this much more than the same minute otherwise (more than LOCK)


def _hm(text):
    h, m = text.split(':')
    return int(h) * 60 + int(m)


class Problem:
    def __init__(self, customers, team_sizes, travel, cfg, large_mode='fixed', large_fixed=(), n_large=0):
        self.customers = customers
        self.team_sizes = team_sizes          # {label: people}
        self.teams = list(team_sizes)
        # Which teams get the larger crew is part of the search (assign['_large']); the number is fixed.
        self.large_mode = large_mode               # 'fixed': exactly large_fixed;  'count': the program picks n_large teams
        self.large_fixed = list(large_fixed)
        self.n_large = n_large
        self.large_size = cfg['large_team_size']
        pref = [str(t) for t in cfg.get('large_team_preference', [])]
        self.large_order = [t for t in pref if t in self.teams] + [t for t in self.teams if t not in pref]
        self.large_rank_pen = cfg.get('large_rank_penalty', 20)
        self.prio_order = [str(t) for t in cfg.get('priority_allowed_teams', [])]
        self.prio_rank_pen = cfg.get('priority_rank_penalty', 10)
        self.travel = travel
        self.office = cfg['office']
        self.day_start = _hm(cfg['day_start'])
        self.day_end = _hm(cfg['day_end'])
        self.base = cfg['base_team_size']
        self.weights = cfg['type_weights']
        self.use_all = cfg['use_all_teams']
        self.pref_pen = cfg.get('team_preference_penalty', 500)
        self.finish_target = _hm(cfg.get('finish_target', '16:00'))
        self.over_pen = cfg.get('over_target_penalty', 30)
        self.bal_pen = cfg.get('balance_penalty', 10)
        # Only towns within balance_radius_miles of the office may be used to balance the workload.
        radius = self.radius = cfg.get('balance_radius_miles', 20)
        coords = _load_coords()
        home = coords.get(city_key(cfg['office']))
        for c in customers:
            xy = coords.get(city_key(c['city']))
            c['far'] = not (home and xy and _haversine(home, xy) <= radius)
        # Regions: customers outside the balance radius are kept together by geography.
        self.travel_w = cfg.get('travel_weight', 1)
        self.cluster_miles = cfg.get('cluster_miles', 18)
        self.cluster_pen = cfg.get('cluster_penalty', 60)
        self.split_pen = cfg.get('split_penalty', 150)
        region = cfg.get('region_miles', 8)
        self.xy = [coords.get(city_key(c['city'])) for c in customers]
        n = len(customers)
        self.dist = {}
        for i in range(n):
            for j in range(i + 1, n):
                a, b = self.xy[i], self.xy[j]
                self.dist[(i, j)] = _haversine(a, b) if a and b else 0.0
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        self.close_pairs = [(i, j) for (i, j), d in self.dist.items()
                            if d <= region and customers[i]['far'] and customers[j]['far']]
        for i, j in self.close_pairs:
            parent[find(i)] = find(j)
        groups = {}
        for i in range(n):
            if customers[i]['far']:
                groups.setdefault(find(i), []).append(i)
        self.groups = [g for g in groups.values() if len(g) > 1]     # regions with several customers
        self.radial_pen = cfg.get('radial_penalty', 12)
        self.detour_miles = cfg.get('detour_miles', 8)          # a nearby stop between two outlying stops may add at most this much driving
        self.detour_pen = cfg.get('detour_penalty', 300)
        self.d0 = [(_haversine(home, xy) if home and xy else 0.0) for xy in
                   (coords.get(city_key(c['city'])) for c in customers)]
        self.memo = {}
        tie = cfg.get('same_rank_tiebreak_per_minute', 0)
        for c in customers:
            c['w'] = self.weights[c['type']] + c['minutes'] * tie
            c['lock'] = bool(c.get('lock') and c.get('pref'))
        self.priority_types = set(cfg.get('priority_types', []))
        allowed = [t for t in self.teams if t in [str(x) for x in cfg.get('priority_allowed_teams', [])]]
        self.priority_warning = None
        if self.priority_types and not allowed:
            self.priority_warning = ("None of the teams working today are in priority_allowed_teams; "
                                     "Type " + "/".join(sorted(self.priority_types)) + " customers may go on any team.")
            allowed = list(self.teams)
        self.priority_teams = allowed
        self.priority_set = set(allowed)

    def apply(self, assign):
        """Set each team's crew size from the assignment's chosen large teams."""
        large = set(assign.get('_large', ()))
        for t in self.teams:
            self.team_sizes[t] = self.large_size if t in large else self.base

    def lock_violations(self, assign):
        """Customers whose locked team (Team column ending in !) isn't the team they got."""
        return [self.customers[i]['name'] for t in self.teams for i in assign[t]
                if self.customers[i]['lock'] and self.customers[i]['pref'] != t]

    def strict_violations(self, assign):
        """Customers marked Strict whose marked time is broken: [(name, what)]."""
        out = []
        self.apply(assign)
        for t in self.teams:
            if not assign[t]:
                continue
            for i, leg, start, end, early, late, over in self.run_team(t, tuple(assign[t]))[3]:
                c = self.customers[i]
                s = c.get('strict', '')
                if s in ('Y', 'A') and (early or late):
                    out.append((c['name'], 'arrival time'))
                if s in ('Y', 'D') and over:
                    out.append((c['name'], 'leave-before time'))
        return out

    def duration(self, cust, team):
        return int(math.floor(cust['minutes'] * self.base / self.team_sizes[team] + 0.5))

    def run_team(self, team, route):
        """Simulate a team's day. Returns (weighted_violation, travel_minutes, back_minute, stops)."""
        key = (team, self.team_sizes[team], route)
        hit = self.memo.get(key)
        if hit is not None:
            return hit
        cur, prev = self.day_start, self.office
        pen = travel = 0
        stops = []
        for i in route:
            c = self.customers[i]
            leg = self.travel.minutes(prev, c['city'], cur)
            travel += leg
            start = cur + leg
            end = start + self.duration(c, team)
            early = max(0, c['after'] - start)
            late = max(0, start - c['late'])
            over = max(0, end - c['depart'])
            w = c['w']
            s = c.get('strict', '')
            pen += (early + late) * w * (STRICT if s in ('Y', 'A') else 1)
            pen += over * w * (STRICT if s in ('Y', 'D') else 1)
            stops.append((i, leg, start, end, early, late, over))
            cur, prev = end, c['city']
        leg = self.travel.minutes(prev, self.office, cur)
        travel += leg
        back = cur + leg
        if back > self.day_end:
            pen += (back - self.day_end) * 100
        res = (pen, travel, back, stops, leg)
        if len(self.memo) < 400000:
            self.memo[key] = res
        return res

    def cost(self, assign):
        total = 0
        finishes = []
        self.apply(assign)
        large = assign.get('_large', ())
        for t in large:                                    # prefer 3-person crews on 1, 4, 2, 6 first
            total += self.large_order.index(t) * self.large_rank_pen
        for team in self.teams:
            route = assign[team]
            if not route:
                if self.use_all:
                    total += BIG
                continue
            pen, travel, _, stops, _ = self.run_team(team, tuple(route))
            total += pen * 1000 + travel * self.travel_w
            if self.prio_order:                            # one-time/initial cleans: prefer 1, 4, 2, 6 in that order
                for i in route:
                    if self.customers[i]['type'] in self.priority_types and team in self.prio_order:
                        total += self.prio_order.index(team) * self.prio_rank_pen
            seq = [0.0] + [self.d0[i] for i in route] + [0.0]      # distance from the office along the route
            excess = sum(abs(seq[k + 1] - seq[k]) for k in range(len(seq) - 1)) - 2 * max(seq)
            if excess > 0:                                 # out-and-back detours (e.g. Coal City > Channahon > Braidwood)
                total += excess * self.radial_pen
            for k in range(1, len(route) - 1):             # a near stop wedged between two outlying stops
                a, n_, b = route[k - 1], route[k], route[k + 1]
                if self.customers[n_]['far'] or not (self.customers[a]['far'] and self.customers[b]['far']):
                    continue
                dab = self.dist[(min(a, b), max(a, b))]
                dd = (self.dist[(min(a, n_), max(a, n_))] + self.dist[(min(n_, b), max(n_, b))]) - dab
                if dd > self.detour_miles:
                    total += (dd - self.detour_miles) * self.detour_pen
            far_ids = sorted(i for i in route if self.customers[i]['far'])
            diam = 0.0
            for x in range(len(far_ids)):                  # a team's outlying stops must be close together
                for y in range(x + 1, len(far_ids)):
                    d = self.dist[(far_ids[x], far_ids[y])]
                    if d > diam:
                        diam = d
            if diam > self.cluster_miles:
                total += (diam - self.cluster_miles) * self.cluster_pen
            last_out = stops[-1][3]
            if last_out > self.finish_target:          # every team should be out by the target; a
                total += (last_out - self.finish_target) * self.over_pen   # far team can only shed its near stops
            if not any(self.customers[i]['far'] for i in route):   # far routes aren't evened out
                finishes.append(last_out)
            for i in route:
                c = self.customers[i]
                pref = c['pref']
                if pref and pref != team:
                    total += LOCK if c['lock'] else self.pref_pen
            if team not in self.priority_set:
                if any(self.customers[i]['type'] in self.priority_types for i in route):
                    total += BIG
        if self.close_pairs:                           # one team per region: a tie-breaker, below driving time
            where = {}
            for team, route in assign.items():
                if team == '_large':
                    continue
                for i in route:
                    where[i] = team
            for i, j in self.close_pairs:
                if where.get(i) != where.get(j):
                    total += self.split_pen
        if len(finishes) > 1:                          # spread the work evenly across teams
            total += (max(finishes) - min(finishes)) * self.bal_pen
        return total


def _initial(p, rng):
    a = {t: [] for t in p.teams}
    a['_large'] = list(p.large_fixed) if p.large_mode == 'fixed' else list(p.large_order[:p.n_large])
    placed = set()
    for g in p.groups:                      # each region starts on a single team
        t = rng.choice(p.teams)
        if any(p.customers[i]['type'] in p.priority_types for i in g) and t not in p.priority_set:
            t = rng.choice(p.priority_teams)
        for i in g:
            c = p.customers[i]
            tt = c['pref'] if c['lock'] and c['pref'] in p.team_sizes else t
            a[tt].append(i)
            placed.add(i)
    for i, c in enumerate(p.customers):
        if i in placed:
            continue
        if c['lock'] and c['pref'] in p.team_sizes:
            a[c['pref']].append(i)
            continue
        if c['pref'] in p.team_sizes and (c['type'] not in p.priority_types or c['pref'] in p.priority_set):
            t = c['pref']
        elif c['type'] in p.priority_types:
            t = rng.choice(p.priority_teams)
        else:
            t = rng.choice(p.teams)
        a[t].append(i)
    for t in p.teams:
        rng.shuffle(a[t])
    return a


def _neighbor(p, a, rng):
    b = {t: list(v) for t, v in a.items()}
    r = rng.random()
    t1 = rng.choice(p.teams)
    if p.large_mode == 'count' and 0 < p.n_large < len(p.teams) and rng.random() < 0.08:   # move a 3-person crew
        big = rng.choice(b['_large'])
        small = rng.choice([t for t in p.teams if t not in b['_large']])
        b['_large'] = [small if t == big else t for t in b['_large']]
        return b
    if p.groups and r < 0.15:                     # move a whole region to one team
        g = rng.choice(p.groups)
        t2 = rng.choice(p.teams)
        for t in p.teams:
            b[t] = [i for i in b[t] if i not in g]
        for i in g:
            c = p.customers[i]
            tt = c['pref'] if c['lock'] and c['pref'] in p.team_sizes else t2
            b[tt].insert(rng.randint(0, len(b[tt])), i)
        return b
    if r < 0.45:                                  # move one customer
        if not b[t1]:
            return None
        k = rng.randrange(len(b[t1]))
        i = b[t1].pop(k)
        c = p.customers[i]
        if c['lock'] and c['pref'] in p.team_sizes:
            t2 = c['pref']
        elif c['pref'] in p.team_sizes and rng.random() < 0.3:
            t2 = c['pref']
        elif c['type'] in p.priority_types:
            t2 = rng.choice(p.priority_teams)
        else:
            t2 = rng.choice(p.teams)
        b[t2].insert(rng.randint(0, len(b[t2])), i)
    elif r < 0.65:                                # swap customers between two teams
        if len(p.teams) < 2:
            return None
        t2 = rng.choice([t for t in p.teams if t != t1])
        if not b[t1] or not b[t2]:
            return None
        x, y = rng.randrange(len(b[t1])), rng.randrange(len(b[t2]))
        b[t1][x], b[t2][y] = b[t2][y], b[t1][x]
    elif r < 0.85:                                # swap stops inside a team
        if len(b[t1]) < 2:
            return None
        x, y = rng.sample(range(len(b[t1])), 2)
        b[t1][x], b[t1][y] = b[t1][y], b[t1][x]
    else:                                         # reverse a stretch of a route
        if len(b[t1]) < 3:
            return None
        x, y = sorted(rng.sample(range(len(b[t1])), 2))
        b[t1][x:y + 1] = reversed(b[t1][x:y + 1])
    return b


def _polish(p, a, cost):
    """Greedy improvement: apply any single move/swap that lowers the cost."""
    improved = True
    while improved:
        improved = False
        for t1 in p.teams:
            for x in range(len(a[t1])):
                i = a[t1][x]
                for t2 in p.teams:
                    for pos in range(len(a[t2]) + 1):
                        if t1 == t2 and pos in (x, x + 1):
                            continue
                        b = {t: list(v) for t, v in a.items()}
                        b[t1].pop(x)
                        pos2 = pos - 1 if (t1 == t2 and pos > x) else pos
                        b[t2].insert(pos2, i)
                        c2 = p.cost(b)
                        if c2 < cost:
                            a, cost, improved = b, c2, True
                            break
                    if improved:
                        break
                if improved:
                    break
            if improved:
                break
    return a, cost


def _worker(args):
    problem, seed, seconds, iters = args
    rng = random.Random(seed)
    deadline = time.time() + seconds
    best, best_cost = None, float('inf')
    while time.time() < deadline:
        a = _initial(problem, rng)
        cur = problem.cost(a)
        for it in range(iters):
            temp = 3000 * (1 - it / iters) + 1
            b = _neighbor(problem, a, rng)
            if b is None:
                continue
            c2 = problem.cost(b)
            if c2 < cur or rng.random() < math.exp((cur - c2) / temp):
                a, cur = b, c2
                if cur < best_cost:
                    best, best_cost = {t: list(v) for t, v in a.items()}, cur
        if len(problem.memo) > 350000:
            problem.memo.clear()
    best, best_cost = _polish(problem, best, best_cost)
    return best_cost, best


def solve(problem, seconds=90, workers=None, seed=1000):
    workers = workers or max(1, (mp.cpu_count() or 2) - 1)
    problem.memo.clear()
    jobs = [(problem, seed + k, seconds, 15000) for k in range(workers)]
    if workers == 1:
        results = [_worker(jobs[0])]
    else:
        with mp.Pool(workers) as pool:
            results = pool.map(_worker, jobs)
    results.sort(key=lambda r: r[0])
    cost, best = results[0]
    return cost, best
