"""校区教学日示意。每分钟采样路段上的人数和楼前可借车辆数。"""
import heapq
import math
import random
from collections import defaultdict
from itertools import count

from shapely.geometry import LineString, Polygon, Point
from shapely.ops import unary_union
from routing import meters

STUDENTS, BIKES, CAPACITY = 16000, 1000, 22
WALK, BIKE, BUS = 5, 15, 20
STOP_SECONDS, ALIGHT_SECONDS, BOARD_SECONDS = 5, 2, 3


def dwell_seconds(off, on):
    if not (off or on):
        return 0
    return STOP_SECONDS + ALIGHT_SECONDS * off + BOARD_SECONDS * on


def minute(stamp):
    h, m = map(int, stamp.split(":"))
    return 60*h+m


def day_plans(periods, homes, schools, owners, travel):
    rng = random.Random(42)
    residents = [rng.choice(homes) for _ in range(STUDENTS)]
    actions = []
    early = []

    def choose_room(previous=None):
        if previous is None:
            return rng.choice(schools)
        return rng.choice([school for school in schools if school != previous])

    blocks = [(minute(first['start']), minute(last['end']))
              for first, last in zip(periods[::2], periods[1::2])]
    for person, home in enumerate(residents):
        attendance = [rng.random() < .25 for _ in blocks]
        room = None
        for i, (start, end) in enumerate(blocks):
            if not attendance[i]:
                continue
            if room is None:
                room = choose_room()
                walk, ride = travel[home, room]
                expected = (ride if person in owners else walk) + 1
                reserve = rng.triangular(-5, 15, 5)
                if i == 0:
                    early.append((expected + reserve, person, room, rng.random()))
                else:
                    lead = max(6, min(40, expected + reserve))
                    actions.append((start - lead, person, room, rng.random()))
            elif rng.random() < .10:
                room = choose_room(room)
                actions.append((start - rng.uniform(5, 10), person, room, rng.random()))
            # 第四小节结束后，即使下午有课也先返宿。
            if i == 1 or i + 1 == len(blocks) or not attendance[i + 1]:
                actions.append((end + rng.uniform(0, 16), person, home, rng.random()))
                room = None
    # 用三角分布的等概率分位点分配早八出发时间，远途倾向早出发。
    for rank, (_, person, room, pref) in enumerate(sorted(early)):
        quantile = (rank + .5) / len(early)
        tail = math.sqrt(1800 * min(quantile, 1 - quantile))
        lead = tail if quantile < .5 else 60 - tail
        actions.append((blocks[0][0] - lead, person, room, pref))
    if early:
        departures = [t for t, *_ in actions if t < 480]
        assert min(departures) >= 420 and abs(sum(departures) / len(departures) - 450) < 1e-6
    return residents, sorted(actions)


def line_segments(line, roads, stop_nodes):
    if "segments" in line:
        return line["segments"]
    segments = []
    for edge in line["edges"]:
        p = roads[abs(edge)]
        if p["from_node" if edge > 0 else "to_node"] in stop_nodes:
            segments.append([])
        segments[-1].append(edge)
    return segments


def itineraries(lines, lengths):
    direct = {}
    for number, line in enumerate(lines):
        names = line["stops"][:-1]
        for i, origin in enumerate(names):
            distance = 0
            for step in range(1, len(names)):
                distance += lengths[number][(i+step-1) % len(names)]
                target = names[(i+step) % len(names)]
                if origin != target:
                    key = origin, target
                    choice = distance, [(number, i, step)]
                    if key not in direct or choice < direct[key]:
                        direct[key] = choice
    result = dict(direct)
    served = sorted({a for a, _ in direct})
    for a in served:
        for b in served:
            if a == b or (a,b) in direct:
                continue
            result[a,b] = min((direct[a,m][0]+direct[m,b][0], direct[a,m][1]+direct[m,b][1])
                              for m in served if (a,m) in direct and (m,b) in direct)
    return {pair: legs for pair, (_, legs) in result.items()}


def spatial_grid(features, buildings):
    # Raster cell centres use the same metric projection as the interactive map.
    step, bandwidth = 4, 12
    paths = {f["properties"]["edge_id"]: LineString([meters(pt) for pt in f["geometry"]["coordinates"]])
             for f in features if "edge_id" in f["properties"]}
    ids_by_building = {f["properties"]["poi_id"]: f["properties"]["footprint_ids"]
                       for f in features if f["properties"]["kind"] in {"dorm", "classroom"}}
    used_ids = {key for keys in ids_by_building.values() for key in keys}
    polygons = defaultdict(list)
    for f in features:
        p = f["properties"]
        if p["kind"] == "building" and p["osm"] in used_ids:
            rings = [[meters(pt) for pt in ring] for ring in f["geometry"]["coordinates"]]
            polygons[p["osm"]].append(Polygon(rings[0], rings[1:]))
    footprints = [unary_union([poly for key in ids_by_building[b] for poly in polygons[key]])
                  for b in buildings]
    bounds = [line.bounds for line in paths.values()] + [poly.bounds for poly in footprints]
    grid_origin = [math.floor((min(b[i] for b in bounds)-3*bandwidth)/step)*step-step for i in (0,1)]
    width, height = [math.ceil((max(b[i+2] for b in bounds)+3*bandwidth-grid_origin[i])/step)+2
                     for i in (0,1)]
    cells = {}
    for edge, line in paths.items():
        intervals = max(1, math.ceil(line.length/2))
        row = []
        for i in range(intervals+1):
            pt = line.interpolate(i/intervals, normalized=True)
            x = round((pt.x-grid_origin[0])/step)
            y = round((pt.y-grid_origin[1])/step)
            row.append(y*width+x)
        cells[edge] = row
    indoor_cells = []
    for poly in footprints:
        xmin, ymin, xmax, ymax = poly.bounds
        xs = range(math.ceil((xmin-grid_origin[0])/step), math.floor((xmax-grid_origin[0])/step)+1)
        ys = range(math.ceil((ymin-grid_origin[1])/step), math.floor((ymax-grid_origin[1])/step)+1)
        row = [y*width+x for y in ys for x in xs
               if poly.covers(Point(grid_origin[0]+x*step, grid_origin[1]+y*step))]
        if not row:
            pt = poly.representative_point()
            row = [round((pt.y-grid_origin[1])/step)*width + round((pt.x-grid_origin[0])/step)]
        indoor_cells.append(row)
    return dict(origin=grid_origin, width=width, height=height, step=step, bandwidth=bandwidth,
                indoor_cells=indoor_cells), cells


def dorm_stock(dorms):
    base, extra = divmod(BIKES, len(dorms))
    bonus = set(random.Random(44).sample(dorms, extra))
    return [base + (dorm in bonus) for dorm in dorms]


def transit_minutes(legs, durations, fleet):
    total = 0
    for line, start, steps in legs:
        row = durations[line]
        dwell = .25
        total += (sum(row) + dwell * len(row)) / (2 * fleet[line])
        total += sum(row[(start + i) % len(row)] + dwell for i in range(steps))
    return total


def choose_mode(draw, walk, bike, shuttle):
    # 广义分钟仅用于选择，实际到达时刻由路段和车辆事件决定。
    weights = [math.exp(-cost / 2.5) for cost in (1.3 * walk, bike + 3, shuttle)]
    target = draw * sum(weights)
    if target < weights[0]:
        return 'walk'
    if target < weights[0] + weights[1]:
        return 'shared'
    return 'bus'


def simulate_day(model, routes):
    props = [f["properties"] for f in model["features"]]
    roads = {p["edge_id"]:p for p in props if "edge_id" in p}
    by_kind = {k:sorted(p["poi_id"] for p in props if p["kind"]==k)
               for k in ("dorm","classroom")}
    buildings = by_kind["dorm"] + by_kind["classroom"]
    initial = dorm_stock(by_kind['dorm']) + [0] * len(by_kind['classroom'])
    baseline = model["baseline"]
    starts = [minute(p['start']) for p in baseline['academic_schedule']['periods'][::2]]
    owners = set(random.Random(43).sample(range(STUDENTS), round(STUDENTS*.30)))
    service = baseline["shuttle_service"]
    start, end = minute(service["open"]), minute(service["close"])
    stop_nodes = {p["road_node"] for p in props if p["kind"]=="stop"}
    lookup = {(q["origin_id"], q["destination_id"]):q for q in routes}
    def minutes(edges, cycling=False):
        total = 0
        for edge in edges:
            road = roads[abs(edge)]
            ride = cycling and road['kind'] not in ('access', 'walk_link')
            total += road['length_m'] * .06 / (BIKE if ride else WALK)
        return total

    travel = {(a, b): (minutes(q['walk_edges']), minutes(q['bike_edges'], True))
              for (a, b), q in lookup.items() if a in buildings and b in buildings}
    nearby = {a: [b for b in buildings if b != a and travel[a, b][0] <= 200 * .06 / WALK]
              for a in buildings}
    residents, actions = day_plans(baseline['academic_schedule']['periods'], by_kind['dorm'],
                                  by_kind['classroom'], owners, travel)
    grid, cells = spatial_grid(model["features"], buildings)
    result = dict(grid=grid, buildings=buildings, students=STUDENTS, bikes=BIKES, private_bikes=len(owners), capacity=CAPACITY)
    for scheme, lines, vehicles in [("current", model["current_service"]["lines"], (5,2)),
                                    ("planned", model["planned_lines"], (1,6))]:
        segments = [line_segments(l, roads, stop_nodes) for l in lines]
        access = model["current_service"]["access"] if scheme=="current" else None
        result[scheme] = simulate(lines, segments, vehicles, roads, lookup, access, residents,
                                  actions, buildings, initial, start, end, cells, owners, starts, travel, nearby, minutes)
    result['dwell_seconds'] = dict(base=STOP_SECONDS, alight=ALIGHT_SECONDS, board=BOARD_SECONDS)
    return result


def simulate(lines, segments, fleet, roads, lookup, access, residents, actions, buildings, initial, opening, closing, cells, owners, starts, travel, nearby, minutes):
    lengths = [[sum(roads[abs(e)]["length_m"] for e in leg) for leg in route] for route in segments]
    choices = itineraries(lines, lengths)
    departures = [[] for _ in fleet]
    counts = [dict(stops=0, full_skips=0, empty_skips=0, seconds=0, boarded=0, alighted=0) for _ in fleet]
    queue_delta = [0] * 1442
    durations = [[metres*.06/BUS for metres in row] for row in lengths]
    events, serial = [], count()
    def schedule(t, priority, kind, data):
        heapq.heappush(events, (t, priority, next(serial), kind, data))
    for t, person, dest, pref in actions:
        due = None if dest == residents[person] else next(start for start in starts if start > t)
        schedule(t, 2, "trip", (person, dest, pref, due))
    active = {}
    behavior = dict(remote_pickups=0, missed_pickups=0, left_queue=0)
    late_students = set()
    by_mode = {mode: dict(trips=0, late=0) for mode in ('walk','shared','private','bus')}
    daily = dict(trips=0, late=0, by_mode=by_mode, within_five=0, over_twenty=0,
                 wait_decisive=0, walk_without_stock=0, transfer_late=0, entry_minute=0,
                 late_by_start={start: 0 for start in starts})
    for line, size in enumerate(fleet):
        cycle = sum(durations[line])
        for vehicle in range(size):
            t = opening - vehicle*cycle/size
            visit = 0
            # 开班时按行驶里程均匀分散，之后只在实际完成停靠后推算下一站。
            while t < opening:
                t += durations[line][visit % len(segments[line])]
                visit += 1
            schedule(t, 3, "arrival", (line, vehicle, visit))

    heat = [defaultdict(lambda:[0]*4) for _ in range(1441)]
    # Columns: walking (including pushing), cycling, passengers on board, stationary people.
    positions = [defaultdict(int) for _ in heat]
    def occupy(t, end, edge, mode, amount=1, moving=False):
        row = cells[abs(edge)]
        for m in range(max(0, math.ceil(t)), min(1441, math.ceil(end))):
            heat[m][abs(edge)][mode] += amount
            fraction = (m-t)/(end-t) if moving else 0
            if edge < 0:
                fraction = 1-fraction
            positions[m][row[round(fraction*(len(row)-1))]] += amount
    def move(t, edges, speed, mode, amount=1):
        for e in edges:
            road = roads[abs(e)]
            push = mode==1 and road["kind"] in {"access","walk_link"}
            end = t + road["length_m"]*.06/(WALK if push else speed)
            occupy(t, end, e, 0 if push else mode, amount, moving=True)
            t = end
        return t

    index = {place:i for i,place in enumerate(buildings)}
    stock = initial.copy()
    private_location = {person:residents[person] for person in owners}
    headways = [(sum(row) + .25 * len(row)) / size for row, size in zip(durations, fleet)]
    estimates = {pair: transit_minutes(legs, durations, fleet)
                 for pair, legs in choices.items()}
    morning_modes = {band: dict(walk=0, shared=0, bus=0, private=0)
                     for band in ('0-500', '500-1000', '1000+')}

    private_changes = [0]*1442
    bike_intervals = [0]*1442
    stock_changes = [defaultdict(int) for _ in range(1441)]
    def park(t, place, delta):
        i = index[place]
        stock[i] += delta
        assert stock[i] >= 0
        stock_changes[math.ceil(t)][i] += delta
    indoor = [0]*len(buildings)
    for home in residents:
        indoor[index[home]] += 1
    indoor_changes = [defaultdict(int) for _ in heat]
    location = residents.copy()
    waiting = defaultdict(list)
    onboard = defaultdict(list)
    terminal_edge = {}
    for q in lookup.values():
        if q["destination_id"] in index and q.get("walk_edges"):
            terminal_edge[q["destination_id"]] = q["walk_edges"][-1]
    def finish(t, person, dest):
        occupy(t, t+1, -terminal_edge[dest], 3)
        schedule(t+1, 0, "arrive", (person, dest))
    def enqueue(t, person, dest, out, legs):
        line, stop, _ = legs[0]
        if t >= closing:
            station = '站/' + lines[line]['stops'][stop]
            finish(move(t, lookup[station, dest]['walk_edges'], WALK, 0), person, dest)
            return
        schedule(t, 2, 'join', (t, person, dest, out, legs))

    def ride(t, person, origin, dest, owner):
        returned = move(t, lookup[origin, dest]['bike_edges'], BIKE, 1)
        if owner:
            private_location[person] = None
            private_changes[math.ceil(t)] += 1
        else:
            park(t, origin, -1)
            bike_intervals[math.ceil(t)] += 1
            bike_intervals[math.ceil(returned)] -= 1
        schedule(returned, 0, 'park', (person if owner else None, dest))
        finish(returned, person, dest)

    def record_wait(ready, t, person, edge):
        if person in active:
            active[person]['wait'] += t - ready
        occupy(ready, t, edge, 3)
        queue_delta[math.ceil(ready)] += 1
        queue_delta[math.ceil(t)] -= 1

    def review(t, ticket, missed=False):
        ready, person, dest, out, legs = ticket
        line, stop, _ = legs[0]
        queue = waiting[line, stop]
        if ticket not in queue:
            return
        ahead = sum(other < ticket for other in queue)
        station = '站/' + lines[line]['stops'][stop]
        path = lookup[station, dest]['walk_edges']
        remaining = transit_minutes(legs, durations, fleet) + minutes(out)
        remaining += (3 * ahead / CAPACITY + .5 * missed) * headways[line]
        walk = minutes(path)
        urgent = person in active and t + remaining + 1 > active[person]['due']
        threshold = walk if urgent else walk * 1.15 + 2
        if remaining > threshold:
            queue.remove(ticket)
            heapq.heapify(queue)
            record_wait(ready, t, person, segments[line][stop][0])
            behavior['left_queue'] += 1
            if person in active and not active[person]['boarded']:
                active[person]['mode'] = 'walk'
            finish(move(t, path, WALK, 0), person, dest)
        elif not missed and t + 5 < closing:
            schedule(t + 5, 2, 'review', ticket)

    schedule(closing, 4, "close", None)
    pending = defaultdict(list)
    while events:
        t, _, _, kind, data = heapq.heappop(events)
        if kind == 'join':
            line, stop, _ = data[-1][0]
            heapq.heappush(waiting[line, stop], data)
            review(t, data)
        elif kind == 'review':
            review(t, data)
        elif kind == 'pickup':
            person, pickup, dest = data
            if stock[index[pickup]]:
                behavior['remote_pickups'] += 1
                ride(t, person, pickup, dest, False)
            else:
                behavior['missed_pickups'] += 1
                if person in active:
                    active[person]['mode'] = 'walk'
                finish(move(t, lookup[pickup, dest]['walk_edges'], WALK, 0), person, dest)
        elif kind == 'close':
            for (line, i), queue in waiting.items():
                station = '站/' + lines[line]['stops'][i]
                while queue:
                    ready, person, dest, _, _ = heapq.heappop(queue)
                    record_wait(ready, closing, person, segments[line][i][0])
                    finish(move(closing, lookup[station, dest]['walk_edges'], WALK, 0), person, dest)
        elif kind=="park":
            owner, place = data
            if owner is None:
                park(t, place, 1)
            else:
                assert private_location[owner] is None
                private_location[owner] = place
                private_changes[math.ceil(t)] -= 1
        elif kind=="arrive":
            person, dest = data
            indoor_changes[math.ceil(t)][index[dest]] += 1
            location[person] = dest
            if dest != residents[person]:
                trip = active.pop(person)
                mode = trip['mode']
                if trip['band']:
                    morning_modes[trip['band']][mode] += 1
                delay = t - trip['due']
                daily['trips'] += 1
                by_mode[mode]['trips'] += 1
                if delay > 0:
                    late_students.add(person)
                    daily['late'] += 1
                    by_mode[mode]['late'] += 1
                    daily['late_by_start'][trip['due']] += 1
                    daily['within_five'] += delay <= 5
                    daily['over_twenty'] += delay > 20
                    daily['entry_minute'] += delay <= 1
                    daily['wait_decisive'] += delay <= trip['wait']
                    daily['transfer_late'] += trip['transfer']
                    daily['walk_without_stock'] += mode == 'walk' and trip['no_stock']
            if pending.get(person):
                schedule(t, 2, "trip", pending[person].pop(0))
        elif kind=="trip":
            person, dest, pref, due = data
            origin = location[person]
            if origin is None:
                pending[person].append(data)
                continue
            if origin==dest:
                continue
            q = lookup[origin,dest]
            indoor_changes[math.ceil(t)][index[origin]] -= 1
            location[person] = None
            walk = minutes(q["walk_edges"])
            owner = person in private_location
            if owner:
                assert private_location[person] == origin and q.get("bike_edges")
                mode = 'private'
            else:
                if access is None:
                    a,b = q["board"],q["alight"]
                    approach,out = q["walk_in_edges"],q["walk_out_edges"]
                else:
                    left,right = access[origin],access[dest]
                    a,b = left["stop"],right["stop"]
                    approach,out = left["edges"],[-e for e in right["edges"][::-1]]
                bike = math.inf
                pickup = origin
                if stock[index[origin]]:
                    bike = travel[origin, dest][1]
                else:
                    for place in nearby[origin]:
                        if place == dest or not stock[index[place]]:
                            continue
                        cost = travel[origin, place][0] + travel[place, dest][1]
                        if cost < bike:
                            bike, pickup = cost, place
                shuttle = math.inf
                approach_time = minutes(approach)
                if (a, b) in estimates and opening <= t + approach_time < closing:
                    shuttle = approach_time + estimates[a, b] + minutes(out)
                    line, stop, _ = choices[a, b][0]
                    visible = len(waiting[line, stop])
                    shuttle += 3 * visible * headways[line] / CAPACITY
                mode = choose_mode(pref, walk, bike, shuttle)
            if due is not None:
                active[person] = dict(due=due, mode=mode, wait=0, boarded=False, band=None, transfer=origin != residents[person],
                                      no_stock=stock[index[origin]] == 0)
            if t < 480:
                distance = walk * WALK / .06
                band = '0-500' if distance <= 500 else '500-1000' if distance <= 1000 else '1000+'
                active[person]['band'] = band
            if mode == 'shared' and pickup != origin:
                ready = move(t, lookup[origin, pickup]['walk_edges'], WALK, 0)
                schedule(ready, 2, 'pickup', (person, pickup, dest))
            elif mode in ('private', 'shared'):
                ride(t, person, origin, dest, owner)
            elif mode == 'walk':
                finish(move(t, q['walk_edges'], WALK, 0), person, dest)
            else:
                enqueue(move(t, approach, WALK, 0), person, dest, out, choices[a,b])
        elif kind == "arrival":
            line, vehicle, visit = data
            i = visit % len(segments[line])
            leg = segments[line][i]
            riders = onboard[line, vehicle]
            off = [r for r in riders if r[0] == visit]
            riders[:] = [r for r in riders if r[0] > visit]
            queue = waiting[line, i]
            on = 0
            while t < closing and queue and queue[0][0] <= t and len(riders) < CAPACITY:
                ready, person, dest, out, legs = heapq.heappop(queue)
                record_wait(ready, t, person, leg[0])
                if person in active:
                    active[person]['boarded'] = True
                riders.append((visit + legs[0][2], person, dest, out, legs[1:]))
                on += 1
            if len(riders) == CAPACITY:
                for ticket in sorted(queue):
                    review(t, ticket, missed=True)
            seconds = dwell_seconds(len(off), on)
            depart = t + seconds / 60
            stats = counts[line]
            stats['boarded'] += on
            stats['alighted'] += len(off)
            stats['seconds'] += seconds
            if seconds:
                stats['stops'] += 1
            elif len(riders) == CAPACITY:
                stats['full_skips'] += 1
            else:
                stats['empty_skips'] += 1
            if i == 0 and depart < closing:
                departures[line].append(depart)
            for position, (_, person, dest, out, transfer) in enumerate(off, 1):
                alight = t + (STOP_SECONDS / 2 + position * ALIGHT_SECONDS) / 60
                occupy(t, alight, leg[0], 2)
                if transfer:
                    enqueue(alight, person, dest, out, transfer)
                else:
                    finish(move(alight, out, WALK, 0), person, dest)
            assert len(riders) <= CAPACITY
            if riders:
                occupy(t, depart, leg[0], 2, len(riders))
                arrival = move(depart, leg, BUS, 2, len(riders))
            else:
                arrival = depart + durations[line][i]
            if arrival < closing or riders:
                schedule(arrival, 3, "arrival", (line, vehicle, visit + 1))
    assert not any(pending.values())
    assert location == residents
    assert len(private_location)==len(owners) and all(place in index for place in private_location.values())
    private_in_transit = []
    travelling_private = 0
    inventory = initial.copy()
    snapshots = []
    indoor_snapshots = []
    travelling_bikes = 0
    for m, changes in enumerate(stock_changes):
        travelling_private += private_changes[m]
        assert 0 <= travelling_private <= len(owners)
        private_in_transit.append(travelling_private)
        travelling_bikes += bike_intervals[m]
        for i,delta in changes.items():
            inventory[i] += delta
        assert min(inventory)>=0 and sum(inventory)+travelling_bikes==BIKES
        snapshots.append(inventory.copy())
        for i, delta in indoor_changes[m].items():
            indoor[i] += delta
        assert min(indoor)>=0 and sum(indoor)+sum(positions[m].values())==STUDENTS
        indoor_snapshots.append(indoor.copy())
        assert sum(positions[m].values()) == sum(sum(v) for v in heat[m].values()) <= STUDENTS
    assert sum(inventory)==BIKES and travelling_private==0
    service = []
    for k, size in enumerate(fleet):
        row = dict(name=lines[k]['name'], vehicles=size, cycle_km=sum(lengths[k])/1000)
        times = sorted(departures[k])
        peak = [t for t in times if 420 <= t < 480]
        assert counts[k]['boarded'] == counts[k]['alighted']
        row.update(counts[k], headway_min=(times[-1]-times[0])/(len(times)-1),
                   peak_headway_min=(peak[-1]-peak[0])/(len(peak)-1))
        service.append(row)
    from itertools import accumulate
    waiting_counts = list(accumulate(queue_delta))
    set_homes = set(residents)
    morning = dict(modes_by_walk_m=morning_modes, trips=sum(t < 480 for t, *_ in actions),
                   on_time=sum(indoor_snapshots[480][i] for i,b in enumerate(buildings) if b not in set_homes),
                   peak_waiting=max(waiting_counts[420:481]), waiting_at_8=waiting_counts[480])
    daily['students'] = len(late_students)
    assert not active and daily['trips'] == sum(d != residents[u] for _, u, d, _ in actions)
    assert daily['late_by_start'][480] == morning['trips'] - morning['on_time']
    return dict(service=service, behavior=behavior, morning=morning, daily=daily, indoor=indoor_snapshots, stock=snapshots, private_in_transit=private_in_transit, positions=[[v for pair in row.items() for v in pair] for row in positions],
                heat=[[[e,*v] for e,v in sorted(row.items())] for row in heat])
