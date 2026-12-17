"""Screen two-line services by expected door-to-door time, then simulate unseen days."""
import json
from itertools import combinations
from statistics import mean
from concurrent.futures import ProcessPoolExecutor
from joint_search import ROOT, paths, start, props, roads, allowed, plan, line, labels, model, routes
from routing import legal_bus_turn
from simulation import itineraries, prepare_day, simulate, line_segments

stations = {p['road_node']: p['name'] for p in props if p['kind'] == 'stop'}
labels.update(stations)
traces = {i: p.get('source_trace') for i, p in roads.items()}


def screen():
    # Aggregate identical station pairs but keep each building's walking alternative.
    demand = {}
    focus = {'丽泽楼A栋', '丽泽楼B栋', '丽泽楼C栋', '励耘楼'}
    for q in routes:
        if q['origin_kind'] != 'dorm' or q['destination_kind'] != 'classroom':
            continue
        if q['board'] == q['alight']:
            continue
        weight = .5 / (4 if q['destination'] in focus else 17) / 55
        saving = (q['walk_m'] - q['walk_in_m'] - q['walk_out_m']) * .012
        if saving > 0:
            demand.setdefault((q['board'], q['alight']), []).append((saving, weight))
    candidates = {}
    lengths = {}
    for i, edges in enumerate(paths):
        if not all(allowed(e) and legal_bus_turn(start(e), edges[j-1], e, traces)
                   for j, e in enumerate(edges)):
            continue
        if len({start(e) for e in edges} & stations.keys()) < 2:
            continue
        candidates[i] = line(i, stations)
        lengths[i] = [sum(roads[abs(e)]['length_m'] for e in leg)
                      for leg in candidates[i]['segments']]
    scores = []
    for pair in combinations(candidates, 2):
        if not plan(pair, (10, 5), set(stations)):
            continue
        distances = [lengths[i] for i in pair]
        rides = itineraries([candidates[i] for i in pair], distances)
        assert len(rides) == 18 * 17
        times = [[m * .003 + .25 for m in row] for row in distances]
        gains = [0.] * 14
        for od, trips in demand.items():
            ride = 0
            waits = [0, 0]
            for index, first, steps in rides[od]:
                row = times[index]
                ride += sum((row + row)[first:first + steps])
                waits[index] += sum(row) / 2
            for k in range(1, 15):
                cost = ride + waits[0] / k + waits[1] / (15-k)
                gains[k-1] += sum((s-cost)*w for s,w in trips if s > cost)
        scores.append((max(gains), pair, gains.index(max(gains))+1))
    print(len(candidates), len(scores), sorted(scores, reverse=True)[:6], flush=True)
    return sorted(scores, reverse=True)


def trial(task):
    seed, cases = task
    _, nodes, context = prepare_day(model, routes, seed)
    result = []
    for pair, k in cases:
        lines = [line(i, stations) for i in pair] if pair and pair != "current" else model['planned_lines']
        access = None
        if pair == 'current':
            lines = model['current_service']['lines']
            access = model['current_service']['access']
        segments = [line_segments(l, roads, nodes) for l in lines]
        run = simulate(lines, segments, (k, 15-k), access=access, **context)
        daily = run['daily']
        metrics = {key: daily[key] for key in ('late','trips','mean_time','mean_wait','p95','peak_queue','home_gap','queued','walk_m')}
        metrics.update(bus=daily['by_mode']['bus']['trips'], departure=run['morning']['mean_departure'])
        result.append(metrics)
    return result


def evaluate(pool, seeds, cases):
    batches = [cases[i:i+3] for i in range(0,len(cases),3)]
    rows = list(pool.map(trial, [(s,b) for s in seeds for b in batches]))
    days = [sum(rows[i:i+len(batches)], []) for i in range(0,len(rows),len(batches))]
    averages = [{key: mean(row[key] for row in group) for key in group[0]} for group in zip(*days)]
    return dict(seeds=list(seeds), cases=cases, days=days, averages=averages)


if __name__ == '__main__':
    scores = screen()
    cases = [(p,k) for _,p,_ in scores[:6] for k in range(1,15)]
    with ProcessPoolExecutor(5) as pool:
        selection = evaluate(pool, [812,822,832], cases)
        rows = selection['averages']
        objectives = ('late','mean_time','p95','home_gap')
        ideal = {key:min(row[key] for row in rows) for key in objectives}
        def losses(i):
            gaps = [rows[i][key]/ideal[key]-1 for key in objectives]
            return max(gaps), sum(gaps)
        balanced = min(range(len(rows)), key=losses)
        fastest = min(range(len(rows)), key=lambda i: rows[i]['late'])
        print(ideal, cases[balanced], rows[balanced], cases[fastest], rows[fastest], flush=True)
        controls = [('current',10), ((),2), cases[balanced], cases[fastest]]
        test = evaluate(pool, range(1102,1202,10), controls)
        print(test['averages'])
    data = dict(count=len(scores), shortlist=scores[:6], selection=selection, balanced=balanced, fastest=fastest,
                test=test, lines={i:line(i,stations) for _,pair,_ in scores[:6] for i in pair})
    (ROOT/'experiments/需求加权搜索.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
