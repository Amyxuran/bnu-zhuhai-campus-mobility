"""运行 python3 scenario_search.py，按相同课表配对筛选和复核。"""
import csv
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean

from build_map import build
from simulation import BIKES, dorm_stock, line_segments, prepare_day, simulate, station_variant


def candidates():
    yield '基线', '现行', None
    for name, value in [('队伍', 'queue'), ('满载提示', 'full'), ('队伍和载客量', True)]:
        yield '信息', name, value
    for i in range(1, 15):
        if i != 10:
            yield '配车', f'橙{i}蓝{15-i}', (i, 15-i)
    for name, node in [('海华15栋', '3097665796'), ('燕华博士公寓方向', '11279219332'),
                       ('丽泽B栋', 'p/330/77.413'), ('海华2栋门口', 'p/117/107.338')]:
        yield '增站', name, {name: node}
    for name, node in [('海华八栋', '3097667076'), ('海华二栋', 'p/117/107.338'),
                       ('丽泽楼', 'p/330/77.413'), ('励教楼', '1822801150')]:
        yield '移站', name, {name: node}
    for name in ['青年公寓', '海华一栋', '元白楼', '海华八栋', '游泳馆']:
        yield '撤站', name, {name: None}
    for name, value in [('全站环', (15,)), ('短环与全站环', (10,5)),
                        ('全站环与蓝线', (10,5)), ('橙线与全站环', (10,5)),
                        ('橙蓝加短环', (8,4,3)), ('橙蓝加全站环', (8,4,3))]:
        yield '线路', name, value
    for metric in ['距站', '步行时间']:
        for shift in [4, 8, 12]:
            yield '摆放', f'{metric}远端多{shift}辆', (metric, shift)
    for total in [1000,1250,1750,2000,2250,2500]:
        yield '数量', f'{total}辆', total


def rings(model, context, stops):
    # 保留国交中心对应道路，越站通过，统一为现行17站。
    result = []
    for line in model['planned_lines']:
        names = line['stops'].copy()
        legs = line_segments(line, context['roads'], stops)
        i = names.index('国交中心')
        names.pop(i)
        legs[i-1].extend(legs.pop(i))
        result.append(dict(name=line['name'], stops=names, segments=legs))
    return result


def run(batch):
    seed, cases = batch
    routes, model = build()
    _, stops, context = prepare_day(model, routes, seed)
    current = model['current_service']
    orange, blue = current['lines']
    short, full = rings(model, context, stops)
    variants = {'全站环':[full], '短环与全站环':[short,full], '全站环与蓝线':[full,blue],
                '橙线与全站环':[orange,full], '橙蓝加短环':[orange,blue,short], '橙蓝加全站环':[orange,blue,full]}
    homes = sorted(set(context['residents']))
    schools = context['buildings'][len(homes):]
    scores = {'距站': [current['access'][h]['metres'] for h in homes],
              '步行时间': [mean(context['travel'][h,s][0] for s in schools) for h in homes]}
    rows = []
    for group, name, value in cases:
        options = context.copy()
        lines, access, fleet = current['lines'], current['access'], (10,5)
        if group == '信息':
            options['informed'] = value
        elif group == '配车':
            fleet = value
        elif group in ('增站','移站','撤站'):
            lines, access, paths = station_variant(model, value)
            options['lookup'] = {**context['lookup'], **paths}
        elif group == '线路':
            lines, fleet = variants[name], value
            assert {s for line in lines for s in line['stops']} == {s for line in current['lines'] for s in line['stops']}
        elif group == '摆放':
            metric, shift = value
            order = sorted(range(len(homes)), key=scores[metric].__getitem__)
            stock = context['initial'].copy()
            for i in range(len(homes)//2):
                stock[order[i]] -= shift
                stock[order[-1-i]] += shift
            assert sum(stock) == BIKES
            options['initial'] = stock
        elif group == '数量':
            options['initial'] = dorm_stock(homes, value, seed+2) + [0]*len(schools)
        result = simulate(lines, [line['segments'] for line in lines], fleet, access=access, **options)
        daily = result['daily']
        if seed == 42 and group == '基线':
            assert daily['late'] == 1349 and daily['trips'] == 20280
        row = dict(seed=seed, group=group, name=name, fleet='+'.join(map(str,fleet)), bikes=sum(options['initial']))
        for key in ('trips','late','late_minutes','mean_time','p95','mean_wait','home_gap','walk_m','peak_queue','queued'):
            row[key] = daily[key]
        rows.append(dict(row, **result['behavior']))
    return rows


def evaluate(pool, seeds, cases, size):
    batches = [(seed,cases[i:i+size]) for seed in seeds for i in range(0,len(cases),size)]
    rows = []
    for batch in pool.map(run,batches):
        rows.extend(batch)
        print(len(rows), batch[-1]['name'], flush=True)
    return rows


if __name__ == '__main__':
    cases = list(candidates())
    with ProcessPoolExecutor(max_workers=6) as pool:
        screening = evaluate(pool, [42,52,62], cases, 8)
        def rank(case):
            subset = [r for r in screening if (r['group'],r['name']) == case[:2]]
            return mean(r['late'] for r in subset), mean(r['mean_time'] for r in subset)
        finalists = []
        for group in dict.fromkeys(c[0] for c in cases):
            ordered = sorted((c for c in cases if c[0]==group), key=rank)
            print(group, [(c[1],round(rank(c)[0],1)) for c in ordered],flush=True)
            finalists.extend(ordered if group in ('信息','数量') else ordered[:2])
        validation = evaluate(pool, [102,112,122,132,142,152], finalists, len(finalists))
    path = Path(__file__).parent/'experiments'/'单因素配对实验.csv'
    with path.open('w',encoding='utf-8-sig',newline='') as file:
        writer = csv.DictWriter(file,fieldnames=['phase',*screening[0]])
        writer.writeheader()
        for phase, rows in [('筛选',screening),('复核',validation)]:
            writer.writerows(dict(phase=phase,**r) for r in rows)
