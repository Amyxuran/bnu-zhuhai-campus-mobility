"""校区教学日示意。每分钟采样路段上的人数和楼前可借车辆数。"""
import heapq
import math
import random
from collections import defaultdict, deque
from itertools import count
from statistics import NormalDist

from shapely.geometry import LineString, Polygon, Point
from shapely.ops import unary_union
from routing import meters, shortest, path as road_path

STUDENTS, BIKES, CAPACITY = 16000, 1500, 22
WALK, BIKE, BUS = 5, 15, 20
STOP_SECONDS, ALIGHT_SECONDS, BOARD_SECONDS = 30, 0, 0


def dwell_seconds(off, on):
    return STOP_SECONDS if off or on else 0


def minute(stamp):
    h, m = map(int, stamp.split(":"))
    return 60*h+m


def day_plans(periods, homes, schools, focus, seed=42):
    # 离宿记录保存上课时刻和提前余量，生成教学日时统一确定出发时间。
    rng = random.Random(seed)
    residents = [rng.choice(homes) for _ in range(STUDENTS)]
    actions = []
    habits = random.Random(f'departure-{seed}')
    margins = [habits.lognormvariate(math.log(5), .45) for _ in residents]
    noise = NormalDist(0, 1.5)
    lower, upper = noise.cdf(-3), noise.cdf(3)
    normal = NormalDist()

    other = [school for school in schools if school not in focus]

    def choose_room():
        group = focus if rng.random() < .5 else other
        return rng.choice(group)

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
                jitter = noise.inv_cdf(rng.uniform(lower, upper))
                actions.append((start, person, room, rng.random(), margins[person] + jitter))
            elif i == 4:
                # 晚课独立选楼，跨晚饭连课时直接衔接。
                evening_room = choose_room()
                if evening_room != room:
                    room = evening_room
                    actions.append((blocks[i - 1][1], person, room, rng.random(), None))
            # 第四小节结束后，即使下午有课也先返宿。
            if i == 1 or i + 1 == len(blocks) or not attendance[i + 1]:
                delay = 2 * math.exp(.6 * normal.inv_cdf(max(1e-15, rng.random())))
                actions.append((end + min(16, delay), person, home, rng.random(), None))
                room = None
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


def dorm_stock(dorms, total=BIKES, seed=44):
    base, extra = divmod(total, len(dorms))
    bonus = set(random.Random(seed).sample(dorms, extra))
    return [base + (dorm in bonus) for dorm in dorms]


def transit_minutes(legs, durations, fleet, dwell=.25):
    total = 0
    for line, start, steps in legs:
        row = durations[line]
        total += (sum(row) + dwell * len(row)) / (2 * fleet[line])
        total += sum(row[(start + i) % len(row)] + dwell for i in range(steps))
    return total


def choose_mode(draw, walk, bike, shuttle, budget, access_walk=0):
    def walking_cost(t):
        return t + .3 * max(0, t - 5) + .3 * max(0, t - 15)

    costs = (walking_cost(walk), bike, shuttle + walking_cost(access_walk) - access_walk)
    weights = [math.exp(-(cost + 2 * max(0, time - budget)) / 2.5)
               for cost, time in zip(costs, (walk, bike, shuttle))]
    target = draw * sum(weights)
    if target < weights[0]:
        return 'walk'
    if target < weights[0] + weights[1]:
        return 'shared'
    return 'bus'


def parking_at_nodes(roads, buildings, lookup):
    graph = defaultdict(list)
    for edge, road in roads.items():
        a, b = road['from_node'], road['to_node']
        graph[a].append((b, road['length_m'], edge))
        graph[b].append((a, road['length_m'], -edge))
    parking = defaultdict(list)
    for place in buildings:
        first = next(q['walk_edges'][0] for (a, b), q in lookup.items()
                     if a == place and q.get('walk_edges'))
        gate = roads[abs(first)]['from_node' if first > 0 else 'to_node']
        distances, tree = shortest(graph, gate)
        for node, distance in distances.items():
            if distance <= 20:
                parking[node].append((place, [-e for e in reversed(road_path(tree, node))]))
    return parking


def departure_plan(current, roads, stop_nodes, travel, residents, owners, actions, starts):
    """用现行双线形成固定离宿习惯，候选线路仅影响出门后的决策。"""
    lines = current['lines']
    segments = [line_segments(line, roads, stop_nodes) for line in lines]
    lengths = [[sum(roads[abs(e)]['length_m'] for e in leg) for leg in route] for route in segments]
    durations = [[m * .06 / BUS for m in row] for row in lengths]
    rides = {pair: transit_minutes(legs, durations, (10, 5))
             for pair, legs in itineraries(lines, lengths).items()}
    access = current['access']
    plan = []
    for t, person, dest, draw, buffer in actions:
        home = residents[person]
        due = None if dest == home else next(start for start in starts if start >= t)
        if buffer is not None:
            walk, cycling = travel[home, dest]
            expected = cycling
            if person not in owners:
                left, right = access[home], access[dest]
                connection = (left['metres'] + right['metres']) * .06 / WALK
                expected = min(walk, connection + rides.get((left['stop'], right['stop']), math.inf))
            raw = min(60, expected + 1 + buffer)
            lead = 10 + 2.5 * math.log1p(math.exp((raw - 10) / 2.5))
            t = due - min(60, lead)
        plan.append((t, person, dest, draw, due))
    return tuple(plan)


def prepare_day(model, routes, seed=42, record_map=True):
    props = [f["properties"] for f in model["features"]]
    roads = {p["edge_id"]:p for p in props if "edge_id" in p}
    by_kind = {k:sorted(p["poi_id"] for p in props if p["kind"]==k)
               for k in ("dorm","classroom")}
    buildings = by_kind["dorm"] + by_kind["classroom"]
    initial = dorm_stock(by_kind['dorm'], seed=seed+2) + [0] * len(by_kind['classroom'])
    baseline = model["baseline"]
    starts = [minute(p['start']) for p in baseline['academic_schedule']['periods'][::2]]
    owners = set(random.Random(seed+1).sample(range(STUDENTS), round(STUDENTS*.30)))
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
    parking = parking_at_nodes(roads, buildings, lookup)
    focus_names = {"丽泽楼A栋", "丽泽楼B栋", "丽泽楼C栋", "励耘楼"}
    focus = sorted(p["poi_id"] for p in props if p["kind"] == "classroom" and p["name"] in focus_names)
    if len(focus) != len(focus_names):
        raise ValueError("请核对丽泽楼和励耘楼的教学楼点位")
    residents, actions = day_plans(baseline['academic_schedule']['periods'], by_kind['dorm'],
                                  by_kind['classroom'], focus, seed)
    actions = departure_plan(model['current_service'], roads, stop_nodes, travel, residents,
                             owners, actions, starts)
    grid, cells = spatial_grid(model["features"], buildings) if record_map else (None, {})
    context = dict(roads=roads, lookup=lookup, residents=residents, actions=actions,
                   buildings=buildings, initial=initial, opening=start, closing=end,
                   cells=cells, owners=owners, starts=starts, travel=travel,
                   parking=parking, minutes=minutes)
    return grid, stop_nodes, context


def simulate(lines, segments, fleet, roads, lookup, access, residents, actions, buildings, initial, opening, closing, cells, owners, starts, travel, parking, minutes, informed=False, record_map=True, fixed_stop_seconds=None, diagnostics=False, bike_dispatch=None):
    if sum(fleet) != 15 or len(fleet) != len(lines) or min(fleet) < 1:
        raise ValueError('各线路须分配正数辆车，合计 15 辆')
    lengths = [[sum(roads[abs(e)]["length_m"] for e in leg) for leg in route] for route in segments]
    dwell = .25 if fixed_stop_seconds is None else fixed_stop_seconds / 60
    choices = itineraries(lines, lengths)
    departures = [[] for _ in fleet]
    counts = [dict(stops=0, full_skips=0, empty_skips=0, seconds=0, boarded=0, alighted=0) for _ in fleet]
    queue_delta = [0] * 1442
    durations = [[metres*.06/BUS for metres in row] for row in lengths]
    events, serial = [], count()
    def schedule(t, priority, kind, data):
        heapq.heappush(events, (t, priority, next(serial), kind, data))
    morning_departures = []
    for t, person, dest, pref, due in actions:
        if due == starts[0] and residents[person] != dest:
            morning_departures.append(t)
        schedule(t, 2, "trip", (person, dest, pref, due))
    active = {}
    behavior = dict(encounters=0, missed_pickups=0, left_queue=0, denied=0)
    times, waits, delays, distances = [], [], [], []
    home_times = defaultdict(list)
    next_stop = {}
    late_students = set()
    by_mode = {mode: dict(trips=0, late=0) for mode in ('walk','shared','private','bus')}
    daily = dict(trips=0, late=0, by_mode=by_mode, within_five=0, over_twenty=0,
                 wait_decisive=0, walk_without_stock=0, transfer_late=0, entry_minute=0,
                 late_by_start={start: 0 for start in starts})
    for line, size in enumerate(fleet):
        cycle = sum(durations[line])
        for vehicle in range(size):
            t = opening - vehicle*cycle/size
            # When the first stop is skipped, keep the original fleet phase.
            t += sum(roads[abs(e)]['length_m'] for e in lines[line].get('phase_edges', ())) * .06 / BUS
            visit = 0
            # 开班时按行驶里程均匀分散，之后只在实际完成停靠后推算下一站。
            while t < opening:
                t += durations[line][visit % len(segments[line])]
                visit += 1
            next_stop[line, vehicle] = (t, visit)
            schedule(t, 3, "arrival", (line, vehicle, visit))

    heat = [defaultdict(lambda:[0]*4) for _ in range(1441)]
    # Columns: walking (including pushing), cycling, passengers on board, stationary people.
    positions = [defaultdict(int) for _ in heat]
    def occupy(t, end, edge, mode, amount=1, moving=False):
        if not record_map:
            return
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
    # Optional extension: no planner means the original event stream is unchanged.
    truck_intervals = [0] * 1442
    dispatch_log = []
    if bike_dispatch is not None:
        schedule(opening, 4, 'dispatch_check', None)
    private_location = {person:residents[person] for person in owners}
    headways = [(sum(row) + dwell * len(row)) / size for row, size in zip(durations, fleet)]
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
    recent_spaces = defaultdict(lambda: deque(maxlen=3))
    terminal_edge = {}
    for q in lookup.values():
        if q["destination_id"] in index and q.get("walk_edges"):
            terminal_edge[q["destination_id"]] = q["walk_edges"][-1]
    def finish(t, person, dest):
        occupy(t, t+1, -terminal_edge[dest], 3)
        schedule(t+1, 0, "arrive", (person, dest))
    def walk_to(t, person, dest, edges):
        for i, edge in enumerate(edges):
            t = move(t, [edge], WALK, 0)
            if person in active:
                active[person]['metres'] += roads[abs(edge)]['length_m']
            node = roads[abs(edge)]['to_node' if edge > 0 else 'from_node']
            if i + 1 < len(edges) and node in parking:
                schedule(t, 2, 'encounter', (person, dest, edges[i+1:], node))
                return
        finish(t, person, dest)

    def forecast(ready, legs, local=None, boarding=False):
        line, stop, _ = legs[0]
        row = durations[line]
        interval = headways[line]
        predictions = []
        for vehicle in range(fleet[line]):
            eta, visit = next_stop[line, vehicle]
            for j in range((stop - visit) % len(row)):
                eta += row[(visit+j) % len(row)] + dwell
            if boarding and eta == ready:
                eta += interval * fleet[line]
            while eta < ready:
                eta += interval * fleet[line]
            predictions.append((eta, vehicle))
        eta, vehicle = min(predictions)
        if eta >= closing:
            return math.inf
        wait = eta - ready
        if local is not None or informed:
            ahead = local if local is not None else len(waiting[line, stop])
            if local is None and informed == 'full':
                ahead = 0
            history = recent_spaces[line, stop]
            # 用一个空车样本平滑近期余座，避免连续满载导致估计为零。
            typical = (CAPACITY + sum(history)) / (1 + len(history))
            first = typical
            if informed and informed != 'queue':
                free = CAPACITY - len(onboard[line, vehicle])
                first = (typical if free else 0) if informed == 'full' else free
            if ahead + 1 > first:
                wait += math.ceil((ahead + 1 - first) / typical) * interval
        return wait + transit_minutes(legs, durations, fleet, dwell) - interval / 2

    def enqueue(t, person, dest, out, legs):
        line, stop, _ = legs[0]
        if t >= closing:
            station = '站/' + lines[line]['stops'][stop]
            finish(move(t, lookup[station, dest]['walk_edges'], WALK, 0), person, dest)
            return
        schedule(t, 2, 'join', (t, person, dest, out, legs))

    def ride(t, person, origin, dest, owner):
        if not owner:
            occupy(t, t+1.5, lookup[origin,dest]['bike_edges'][0], 3)
        returned = move(t if owner else t+1.5, lookup[origin, dest]['bike_edges'], BIKE, 1)
        if owner:
            private_location[person] = None
            private_changes[math.ceil(t)] += 1
        else:
            park(t, origin, -1)
            bike_intervals[math.ceil(t)] += 1
            bike_intervals[math.ceil(returned)] -= 1
        schedule(returned, 0, 'park', (person if owner else None, dest))
        if person in active:
            active[person]['metres'] += sum(roads[abs(e)]['length_m'] for e in lookup[origin,dest]['bike_edges']
                                            if roads[abs(e)]['kind'] in ('access','walk_link'))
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
        remaining = forecast(t, legs, ahead, missed) + minutes(out)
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
            walk_to(t, person, dest, path)
        elif not missed and t + 5 < closing:
            schedule(t + 5, 2, 'review', ticket)

    schedule(closing, 4, "close", None)
    pending = defaultdict(list)
    while events:
        t, _, _, kind, data = heapq.heappop(events)
        if kind == 'dispatch_check':
            job = bike_dispatch.plan(t, stock, index, initial, travel)
            if job is not None:
                schedule(job['pickup_at'], 1, 'dispatch_pickup', job)
            if t + bike_dispatch.interval < closing:
                schedule(t + bike_dispatch.interval, 4, 'dispatch_check', None)
        elif kind == 'dispatch_pickup':
            source, dest = data['source'], data['dest']
            amount = min(bike_dispatch.capacity,
                         max(0, stock[index[source]] - data['source_floor']))
            data['amount'] = amount
            data['stock_at_pickup'] = stock[index[source]]
            if amount:
                park(t, source, -amount)
                truck_intervals[math.ceil(t)] += amount
                schedule(data['deliver_at'], 0, 'dispatch_deliver', data)
            else:
                data['cancelled'] = True
                bike_dispatch.complete(source)
                dispatch_log.append(dict(data))
        elif kind == 'dispatch_deliver':
            park(t, data['dest'], data['amount'])
            truck_intervals[math.ceil(t)] -= data['amount']
            bike_dispatch.complete(data['dest'])
            dispatch_log.append(dict(data))
        elif kind == 'join':
            line, stop, _ = data[-1][0]
            heapq.heappush(waiting[line, stop], data)
            review(t, data)
        elif kind == 'review':
            review(t, data)
        elif kind == 'encounter':
            person, dest, edges, node = data
            best = minutes(edges)
            pickup = None
            for place, approach in parking[node]:
                if place == dest or not stock[index[place]]:
                    continue
                cost = minutes(approach) + 1.5 + travel[place, dest][1]
                if cost < best:
                    best, pickup, access_path = cost, place, approach
            if pickup is None:
                walk_to(t, person, dest, edges)
            else:
                ready = move(t, access_path, WALK, 0)
                if person in active:
                    active[person]['metres'] += minutes(access_path) * WALK / .06
                schedule(ready, 2, 'pickup', (person, pickup, dest))
        elif kind == 'pickup':
            person, pickup, dest = data
            if stock[index[pickup]]:
                behavior['encounters'] += 1
                if person in active and not active[person]['boarded']:
                    active[person]['mode'] = 'shared'
                ride(t, person, pickup, dest, False)
            else:
                behavior['missed_pickups'] += 1
                walk_to(t, person, dest, lookup[pickup, dest]['walk_edges'])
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
                times.append(t - trip['start'])
                home_times[residents[person]].append(times[-1])
                distances.append(trip['metres'])
                if trip['queued']:
                    waits.append(trip['wait'])
                delays.append(max(0, delay))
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
            if bike_dispatch is not None and person not in owners and not stock[index[origin]]:
                bike_dispatch.note_need(t, origin)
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
                if stock[index[origin]]:
                    bike = travel[origin, dest][1] + 1.5
                shuttle = math.inf
                approach_time = minutes(approach)
                if (a, b) in choices and opening <= t + approach_time < closing:
                    shuttle = approach_time + forecast(t + approach_time, choices[a,b]) + minutes(out)
                budget = due - t - 1 if due is not None else math.inf
                mode = choose_mode(pref, walk, bike, shuttle, budget, approach_time + minutes(out))
            if due is not None:
                active[person] = dict(due=due, start=t, queued=mode=="bus", metres=0, mode=mode, wait=0, boarded=False, band=None, transfer=origin != residents[person],
                                      no_stock=stock[index[origin]] == 0)
            if t < 480:
                distance = walk * WALK / .06
                band = '0-500' if distance <= 500 else '500-1000' if distance <= 1000 else '1000+'
                active[person]['band'] = band
            if mode in ('private', 'shared'):
                ride(t, person, origin, dest, owner)
            elif mode == 'walk':
                walk_to(t, person, dest, q['walk_edges'])
            else:
                if person in active:
                    active[person]["metres"] += minutes(approach) * WALK / .06
                enqueue(move(t, approach, WALK, 0), person, dest, out, choices[a,b])
        elif kind == "arrival":
            line, vehicle, visit = data
            i = visit % len(segments[line])
            leg = segments[line][i]
            riders = onboard[line, vehicle]
            off = [r for r in riders if r[0] == visit]
            riders[:] = [r for r in riders if r[0] > visit]
            recent_spaces[line, i].append(CAPACITY - len(riders))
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
                    behavior["denied"] += 1
                    review(t, ticket, missed=True)
            seconds = dwell_seconds(len(off), on) if fixed_stop_seconds is None else fixed_stop_seconds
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
                alight = min(alight, depart)
                occupy(t, alight, leg[0], 2)
                if transfer:
                    enqueue(alight, person, dest, out, transfer)
                else:
                    if person in active:
                        active[person]["metres"] += minutes(out) * WALK / .06
                    finish(move(alight, out, WALK, 0), person, dest)
            assert len(riders) <= CAPACITY
            if riders:
                occupy(t, depart, leg[0], 2, len(riders))
                arrival = move(depart, leg, BUS, 2, len(riders))
            else:
                arrival = depart + durations[line][i]
            if arrival < closing or riders:
                next_stop[line, vehicle] = (arrival, visit + 1)
                schedule(arrival, 3, "arrival", (line, vehicle, visit + 1))
    assert not any(pending.values())
    assert location == residents
    assert len(private_location)==len(owners) and all(place in index for place in private_location.values())
    private_in_transit = []
    travelling_private = 0
    inventory = initial.copy()
    snapshots = []
    indoor_snapshots = []
    peak_outdoor = 0
    travelling_bikes = 0
    trucked = 0
    truck_snapshots = []
    for m, changes in enumerate(stock_changes):
        travelling_private += private_changes[m]
        assert 0 <= travelling_private <= len(owners)
        private_in_transit.append(travelling_private)
        travelling_bikes += bike_intervals[m]
        trucked += truck_intervals[m]
        assert 0 <= trucked <= (bike_dispatch.capacity if bike_dispatch else 0)
        truck_snapshots.append(trucked)
        for i,delta in changes.items():
            inventory[i] += delta
        assert min(inventory)>=0 and sum(inventory)+travelling_bikes+trucked==sum(initial)
        snapshots.append(inventory.copy())
        for i, delta in indoor_changes[m].items():
            indoor[i] += delta
        outdoor = STUDENTS - sum(indoor)
        assert min(indoor) >= 0 and outdoor >= 0
        peak_outdoor = max(peak_outdoor, outdoor)
        indoor_snapshots.append(indoor.copy())
        if record_map:
            assert outdoor == sum(positions[m].values()) == sum(sum(v) for v in heat[m].values()) <= STUDENTS
    assert sum(inventory)==sum(initial) and travelling_private==0 and trucked==0
    service = []
    for k, size in enumerate(fleet):
        row = dict(name=lines[k]['name'], vehicles=size, cycle_km=sum(lengths[k])/1000)
        duration = STOP_SECONDS if fixed_stop_seconds is None else fixed_stop_seconds
        assert counts[k]['seconds'] == counts[k]['stops'] * duration
        if fixed_stop_seconds is not None:
            assert not counts[k]['full_skips'] and not counts[k]['empty_skips']
        passes = sorted(departures[k])
        peak = [t for t in passes if 420 <= t < 480]
        assert counts[k]['boarded'] == counts[k]['alighted']
        row.update(counts[k], headway_min=(passes[-1]-passes[0])/(len(passes)-1),
                   peak_headway_min=(peak[-1]-peak[0])/(len(peak)-1))
        service.append(row)
    from itertools import accumulate
    waiting_counts = list(accumulate(queue_delta))
    set_homes = set(residents)
    morning = dict(modes_by_walk_m=morning_modes, trips=len(morning_departures),
                   mean_departure=sum(morning_departures) / max(1, len(morning_departures)),
                   on_time=sum(indoor_snapshots[480][i] for i,b in enumerate(buildings) if b not in set_homes),
                   peak_waiting=max(waiting_counts[420:481]), waiting_at_8=waiting_counts[480])
    def mean(values):
        return sum(values) / max(1, len(values))

    home_means = [mean(values) for values in home_times.values()]
    assert len(times) == daily['trips'] and 0 < mean(times) < 60
    daily.update(mean_time=mean(times), p95=sorted(times)[math.ceil(.95*len(times))-1],
                 mean_wait=mean(waits), queued=len(waits), walk_m=mean(distances),
                 late_minutes=sum(delays), home_gap=max(home_means)-min(home_means),
                 peak_queue=max(waiting_counts), peak_outdoor=peak_outdoor)
    daily['students'] = len(late_students)
    assert not active and daily['trips'] == sum(d != residents[u] for _, u, d, _, _ in actions)
    assert daily['late_by_start'][480] == morning['trips'] - morning['on_time']
    if diagnostics:
        trace = dict(stock=snapshots, waiting=waiting_counts[:1441],
                     truck_stock=truck_snapshots, dispatch=dispatch_log,
                     bike_in_transit=list(accumulate(bike_intervals[:1441])),
                     initial_stock=initial.copy())
        if not record_map:
            return dict(service=service, behavior=behavior, morning=morning, daily=daily,
                        diagnostics=trace)
    if not record_map:
        return dict(service=service, behavior=behavior, morning=morning, daily=daily)
    return dict(service=service, behavior=behavior, morning=morning, daily=daily, indoor=indoor_snapshots, stock=snapshots, private_in_transit=private_in_transit, positions=[[v for pair in row.items() for v in pair] for row in positions],
                heat=[[[e,*v] for e,v in sorted(row.items())] for row in heat])
