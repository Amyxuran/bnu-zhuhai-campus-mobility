"""Run from any directory; additions reuse the upstream teaching-day engine.

python tidal/run.py --workers 4
No route search or upstream published outputs are overwritten.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import math
import sys
from collections import Counter, defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from pathlib import Path
from statistics import mean, stdev

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import simulation as sim
from build_map import build

CONFIG = json.loads((HERE / 'config.json').read_text(encoding='utf8'))
TITLES = {
    'current': '现行双线 · 10＋5', 'single': '搜索单线 · 15',
    'dual': '搜索双线 · 5＋10', 'dual_dispatch': '搜索双线＋触发调运',
    'dual_rare16': '搜索双线 · 海华八栋不停',
    'dual_closed_0': '搜索双线 · 丽泽楼暂停',
    'dual_closed_1': '搜索双线 · 励耘楼暂停'
}


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False,
                               separators=(',', ':')), encoding='utf8')


class Dispatch:
    """One truck, on-site loading and explicit in-transit inventory.

    Empty departures are potential unmet bicycle opportunities, not failed rentals.
    Road distance is a logistics-time proxy; no truck-access claim is made.
    """
    def __init__(self, config, closing):
        self.c = config
        self.interval = config['interval_min']
        self.capacity = config['capacity']
        self.closing = closing
        self.needs = deque()
        self.busy = False
        self.location = None

    def note_need(self, t, origin):
        self.needs.append((t, origin))

    def complete(self, place):
        self.busy = False
        self.location = place

    def plan(self, t, stock, index, initial, travel):
        while self.needs and self.needs[0][0] < t - self.c['window_min']:
            self.needs.popleft()
        if self.busy:
            return None
        demand = Counter(place for _, place in self.needs)
        targets = sorted((p for p, n in demand.items()
                          if n >= self.c['minimum_empty_departures']
                          and stock[index[p]] < self.c['destination_stock_below']),
                         key=lambda p: (-demand[p], stock[index[p]], p))
        sources = [p for p, i in index.items()
                   if stock[i] > self.c['source_minimum']
                   and stock[i] - initial[i] >= self.c['source_surplus']]
        def drive(a, b):
            if a is None or a == b:
                return 0
            # Upstream walking time / 5 km/h -> metres -> assumed truck minutes.
            return travel[a, b][0] * sim.WALK / self.c['assumed_kmh']
        for dest in targets:
            eligible = [p for p in sources if p != dest]
            if not eligible:
                continue
            source = min(eligible, key=lambda p: (drive(self.location, p) + drive(p, dest), p))
            pickup_at = t + drive(self.location, source)
            deliver_at = pickup_at + drive(source, dest) + self.c['handling_min']
            if deliver_at >= self.closing:
                continue
            self.busy = True
            return dict(decision_at=t, pickup_at=pickup_at, deliver_at=deliver_at,
                        source=source, dest=dest, truck_from=self.location,
                        source_floor=max(initial[index[source]], self.c['source_minimum']),
                        trigger_count=demand[dest], assumed_route=True)
        return None


def remove_stops(line, closed):
    """Join physical legs over disabled calls, preserving every signed road edge."""
    calls = line['stops'][:-1]
    segments = line['segments']
    kept = [i for i, name in enumerate(calls) if name not in closed]
    if len({calls[i] for i in kept}) < 2:
        raise ValueError('A circular route needs at least two remaining stations')
    joined = []
    for j, start in enumerate(kept):
        end = kept[(j+1) % len(kept)]
        leg, i = [], start
        while True:
            leg.extend(segments[i])
            i = (i+1) % len(calls)
            if i == end:
                break
        joined.append(leg)
    result = dict(line)
    if kept[0]:
        result['phase_edges'] = sum(segments[:kept[0]], [])
    result.update(stops=[calls[i] for i in kept] + [calls[kept[0]]], segments=joined)
    return result


def station_access(lines, context):
    served = sorted({name for line in lines for name in line['stops'][:-1]})
    access = {}
    for place in context['buildings']:
        def distance(name):
            return context['minutes'](context['lookup'][place, '站/'+name]['walk_edges'])
        name = min(served, key=lambda n: (distance(n), n))
        edges = context['lookup'][place, '站/'+name]['walk_edges']
        access[place] = dict(stop=name, edges=edges,
                             metres=sum(context['roads'][abs(e)]['length_m'] for e in edges))
    return access


def scenario(case, model, context, key):
    lines = deepcopy(case['lines'])
    closed = set()
    if key == 'dual_rare16':
        closed.add(CONFIG['rare_stop'])
    elif key.startswith('dual_closed_'):
        closed.add(CONFIG['closed_stops'][int(key[-1])])
    if closed:
        lines = [remove_stops(line, closed) for line in lines]
        access = station_access(lines, context)
    else:
        # Exactly preserve the upstream nearest-stop choices in the control groups.
        access = model['current_service']['access']
    for line in lines:
        assert '国交中心' not in line['stops']
    return lines, access, closed


def summary_trace(result, context):
    trace = result['diagnostics']
    buildings = context['buildings']
    n_dorm = sum(context['initial'][i] > 0 for i in range(len(buildings)))
    assert n_dorm == 55
    times = list(range(context['opening'], context['closing']+1))
    zone = defaultdict(list)
    names = {}
    for place in buildings:
        name = _NAMES[place]
        names[place] = name
        label = next((z for z in ['海华苑', '粤华苑', '京华苑', '燕华苑', '文华苑']
                      if name.startswith(z)), '博士公寓' if '博士' in name else '教学区')
        zone[label if buildings.index(place) < n_dorm else '教学区'].append(buildings.index(place))
    series = []
    for t in times:
        stock = trace['stock'][t]
        series.append(dict(t=t, waiting=trace['waiting'][t],
                           dorm=sum(stock[:n_dorm]), teaching=sum(stock[n_dorm:]),
                           riding=trace['bike_in_transit'][t],
                           truck=trace['truck_stock'][t],
                           empty_dorms=sum(x == 0 for x in stock[:n_dorm]),
                           zones={z: sum(stock[i] for i in ids) for z, ids in zone.items()}))
    empty_minutes = sum(row['empty_dorms'] for row in series[:-1])
    start_empty = next((row['t'] for row in series if row['empty_dorms']), None)
    jobs = [dict(job, source_name=names[job['source']], dest_name=names[job['dest']])
            for job in trace['dispatch']]
    # Every frame includes rented bicycles and loaded bicycles, not just parking stock.
    assert all(row['dorm'] + row['teaching'] + row['riding'] + row['truck'] == sim.BIKES
               for row in series)
    return dict(series=series, dispatch=jobs, stock_order=buildings,
                stock_frames=[trace['stock'][t] for t in times],
                metrics=dict(empty_dorm_minutes=empty_minutes,
                             first_empty=start_empty,
                             max_empty_dorms=max(row['empty_dorms'] for row in series),
                             truck_jobs=sum(not j.get('cancelled') for j in jobs),
                             truck_bikes=sum(j.get('amount', 0) for j in jobs)))


_MODEL = _ROUTES = _CASES = _NAMES = None


def init_worker():
    global _MODEL, _ROUTES, _CASES, _NAMES
    _ROUTES, _MODEL = build()
    _CASES = {k: json.loads((ROOT/f'output/线路/{k}.json').read_text(encoding='utf8'))
              for k in ['current', 'single', 'dual']}
    _NAMES = {f['properties']['poi_id']: f['properties']['name'] for f in _MODEL['features']
              if f['properties'].get('kind') in ('dorm', 'classroom')}


def run_day(seed):
    _, _, context = sim.prepare_day(_MODEL, _ROUTES, seed, record_map=False)
    action_hash = hashlib.sha256(repr(context['actions']).encode()).hexdigest()
    rows = {}
    for key in TITLES:
        case = _CASES[key if key in _CASES else 'dual']
        lines, access, closed = scenario(case, _MODEL, context, key)
        planner = Dispatch(CONFIG['dispatch'], context['closing']) if key == 'dual_dispatch' else None
        result = sim.simulate(lines, [x['segments'] for x in lines], case['fleet'],
                              access=access, record_map=False, diagnostics=True,
                              bike_dispatch=planner, **context)
        trace = summary_trace(result, context)
        rows[key] = dict(seed=seed, action_hash=action_hash, title=TITLES[key],
                         closed=sorted(closed), lines=lines, fleet=case['fleet'],
                         daily=result['daily'], behavior=result['behavior'],
                         service=result['service'], **trace)
    assert len({r['daily']['trips'] for r in rows.values()}) == 1
    if seed != CONFIG['replay_seed']:
        for row in rows.values():
            for field in ['stock_frames','stock_order','series','lines']:
                row.pop(field)
    return rows


def paired(values):
    n = len(values)
    se = stdev(values) / math.sqrt(n) if n > 1 else None
    # 95% Student-t critical values; no normal approximation for small samples.
    critical = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
                7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 19: 2.093, 29: 2.045,
                39: 2.023}
    df = n-1
    t = critical.get(df)
    if t is None and df > 0:
        # Conservatively round down the available degrees of freedom.
        t = critical[max(k for k in critical if k <= min(df, 39))]
    avg = mean(values)
    return dict(n=n, mean=avg, low=avg-t*se if se is not None else None,
                high=avg+t*se if se is not None else None,
                lower_is_better_days=sum(v < 0 for v in values))


def pack_map(model):
    roads, places, stops = [], [], []
    for f in model['features']:
        p = f['properties']
        if 'edge_id' in p:
            roads.append(dict(id=p['edge_id'], a=p['from_node'], b=p['to_node'],
                              length=p['length_m'], xy=f['geometry']['coordinates'], kind=p['kind']))
        elif p.get('kind') == 'stop':
            stops.append(dict(name=p['name'], node=p['road_node'], xy=p['road_position']))
        elif p.get('kind') in ('dorm', 'classroom'):
            places.append(dict(id=p['poi_id'], name=p['name'], kind=p['kind'], xy=f['geometry']['coordinates']))
    return dict(roads=roads, places=places, stops=stops)


def assemble(days, replay, output):
    metrics = ['students', 'late', 'trips', 'mean_time', 'p95', 'mean_wait', 'peak_queue', 'walk_m', 'home_gap']
    summaries = {}
    for key in TITLES:
        summary = {m: mean(d[key]['daily'][m] for d in days) for m in metrics}
        summary.update({m: mean(d[key]['metrics'][m] for d in days)
                        for m in ['empty_dorm_minutes', 'max_empty_dorms', 'truck_jobs', 'truck_bikes']})
        base = 'dual' if key not in ('current', 'single', 'dual') else 'current'
        summary['paired_vs'] = base
        summary['paired_students'] = paired([d[key]['daily']['students']-d[base]['daily']['students'] for d in days])
        summaries[key] = summary
    verified = json.loads((ROOT/'output/验证/汇总.json').read_text(encoding='utf8'))
    payload = dict(schema_version=1, commit=CONFIG['upstream_commit'],
                   seeds=[next(iter(d.values()))['seed'] for d in days],
                   replay_seed=CONFIG['replay_seed'], titles=TITLES, config=CONFIG,
                   summaries=summaries, replay=replay, map=pack_map(_MODEL),
                   upstream_validation=verified,
                   notes=['本页扩展实验复用上游40个验证教学日；示例日42只用于动画。',
                          '站点暂停为全天不乘降、道路照常通过；不是道路封闭或抢修恢复实验。',
                          '各方案共用现行双线倒推的出发计划、课表、车主和初始单车。',
                          '候车曲线来自仿真中的入队与离队事件；单车统计同时包含停放、骑行和调运在途。',
                          '调运仅一辆假设车辆，时速、装卸和通行路线尚无实测依据。',
                          '本页回放库存、排队和调运在途状态，不含逐车定位或连续时间恢复过程。'])
    if len(days) != 40:
        payload['notes'][0] = f'本页复用上游验证日中的{len(days)}个独立配对教学日；示例日42只用于动画。'
    write_json(output/'dashboard_data.json', payload)
    rows = []
    for day in days:
        for key, row in day.items():
            rows.append(dict(case=key, seed=row['seed'], action_hash=row['action_hash'],
                             **{m: row['daily'][m] for m in metrics}, **row['metrics']))
    with (output/'paired_days.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    write_json(output/'paired_days.json', [{k: {a:v for a,v in r.items() if a not in ('series','lines','stock_frames','stock_order')}
                                          for k,r in d.items()} for d in days])
    write_json(output/'summary.json', summaries)
    template = (HERE/'dashboard.template.html').read_text(encoding='utf8')
    source = template.replace('__PAYLOAD__', json.dumps(payload, ensure_ascii=False, allow_nan=False).replace('</','<\\/'))
    (output/'campus_tidal_merged.html').write_text(source, encoding='utf8')
    lines = ['# 校园潮汐与韧性：合并版实验记录', '',
             f"上游固定提交：`{CONFIG['upstream_commit']}`。", '',
             f"本次复用原验证集中的{len(days)}个教学日，种子为{payload['seeds']}。各日所有方案共用出发计划；没有重抽课表。", '',
             '| 方案 | 迟到学生/日 | 相对对照差值 | 95%配对t区间 | 平均通勤/分 | 宿舍空车站点分钟 |',
             '| --- | ---: | ---: | --- | ---: | ---: |']
    for key,s in summaries.items():
        pair=s['paired_students']; interval='无法估计' if pair['low'] is None else f"[{pair['low']:.2f}, {pair['high']:.2f}]"
        lines.append(f"| {TITLES[key]} | {s['students']:.2f} | {pair['mean']:+.2f} | {interval} | {s['mean_time']:.3f} | {s['empty_dorm_minutes']:.1f} |")
    lines += ['', '差值＝本方案减对照。前三组对照为现行双线，其余组对照为搜索双线。负数代表迟到学生减少。', '',
              '宿舍空车站点分钟＝运营时间每分钟库存为零的宿舍数量之和（不含22:30终点采样）。它衡量空车暴露，不等于实际投诉或借车失败。', '',
              '## 调运模型', '',
              '一辆调运车每10分钟检查；近30分钟至少3次非车主从无车建筑出发且当前库存小于3辆，才列为候选补车点。来源须比初始库存多10辆且超过15辆。单次最多20辆；到取车点后按当时库存装车，并保留不少于初始库存或15辆。装车前车辆仍可借；装车后计入调运在途，到达后才能借。', '',
              '装卸合计6分钟，移动距离暂用步行网络最短距离，按15km/h估时；卡车通行权限、出入口、装卸位置和成本未核实。首次任务假设调运车位于首个取车点。该方案为课堂机制实验，不能直接作为运营调度路线。', '',
              '## 时间与停站依据', '',
              '默认完全保留上游：07:00–22:30、步行/骑行/摆渡5/15/20km/h，有乘降才停30秒，预测每站15秒。两者用途不同，不能把预测停时当成实停。', '',
              '图片六段合计257.58秒。体育馆节点、行驶方向和是否含停站未核实，所以原值保存在配置文件，不强行覆盖上游道路或速度。', '',
              '## 使用限制', '', *['- '+n for n in payload['notes']], '',
              '停站暂停不等于道路删除，几何有向边序保持不变，只合并相邻区段并重算最近可用站。海华八栋不停作为独立敏感性情景；主对照保留原方案17站，以便复现和合并。国交中心在所有情景均不乘降。', '',
              '部分站点暂停可能在模型中降低总迟到人数：减少停靠和改变接站/方式选择可抵消绕行损失。这不说明现实应撤站；应同时检查通勤、步行和宿舍均时极差，并补充站点受影响群体调查。', '',
              '本实验复用上游验证日，不能与原40日相加。区间反映同一组假设下不同课表的波动。']
    (output/'实验与合并说明.md').write_text('\n'.join(lines), encoding='utf8')
    print('Generated:', output/'campus_tidal_merged.html', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--days', type=int, default=len(CONFIG['validation_seeds']))
    args=parser.parse_args()
    if args.days < 1 or args.days > len(CONFIG['validation_seeds']):
        parser.error('--days must be between 1 and the number of configured validation seeds')
    seeds = CONFIG['validation_seeds'][:args.days]
    init_worker()
    with ProcessPoolExecutor(max_workers=max(1,min(6,args.workers)), initializer=init_worker) as pool:
        days=[]
        for result in pool.map(run_day, seeds):
            days.append(result)
            print('Paired day', next(iter(result.values()))['seed'], flush=True)
    replay=run_day(CONFIG['replay_seed'])
    assemble(days,replay,ROOT/'output/潮汐韧性')


if __name__ == '__main__':
    main()
