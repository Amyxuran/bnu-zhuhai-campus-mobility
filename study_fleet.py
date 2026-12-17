"""按同一批课表对比信息、线路和配车，供结果页复核。"""
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from route_search import model, routes
from simulation import BIKES, line_segments, prepare_day, simulate


def distance_stock(context):
    homes = context['buildings'][:55]
    schools = context['buildings'][55:]
    focus = {'丽泽楼A栋','丽泽楼B栋','丽泽楼C栋','励耘楼'}
    weights = {f['properties']['poi_id']: .5 / (4 if f['properties']['name'] in focus else 17)
               for f in model['features'] if f['properties']['kind'] == 'classroom'}
    walking = [sum(context['travel'][home, school][0] * weights[school] for school in schools)
               for home in homes]
    quotas = [BIKES * t / sum(walking) for t in walking]
    counts = list(map(int, quotas))
    order = sorted(range(len(homes)), key=lambda i: quotas[i]-counts[i], reverse=True)
    for i in order[:BIKES-sum(counts)]:
        counts[i] += 1
    return counts + [0]*len(schools)


def trial(seed):
    _, nodes, context = prepare_day(model, routes, seed)
    current = model['current_service']
    cases = [
        (current['lines'], current['access'], (10, 5), False),
        (current['lines'], current['access'], (10, 5), True),
        (model['planned_lines'], None, (10, 5), False),
        (model['planned_lines'], None, (2, 13), False),
        (current['lines'], current['access'], (10, 5), 'queue'),
        (current['lines'], current['access'], (10, 5), False),
    ]
    measures = ('trips', 'late', 'mean_time', 'p95', 'peak_queue', 'home_gap', 'mean_wait')
    rows = []
    for index, (lines, access, fleet, informed) in enumerate(cases):
        if index == 5:
            context['initial'] = distance_stock(context)
        segments = [line_segments(line, context['roads'], nodes) for line in lines]
        run = simulate(lines, segments, fleet, access=access, informed=informed, **context)
        rows.append({key: run['daily'][key] for key in measures})
    return rows


if __name__ == '__main__':
    seeds = range(1102, 1202, 10)
    with ProcessPoolExecutor(4) as pool:
        results = dict(zip(seeds, pool.map(trial, seeds)))
    output = Path(__file__).parent / 'experiments/同课表策略对照.json'
    output.write_text(json.dumps(results, indent=2) + '\n', encoding='utf-8')
