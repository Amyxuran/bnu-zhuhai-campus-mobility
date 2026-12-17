from build_map import build
from collections import defaultdict
from pathlib import Path
import re, json, csv
from simulation import prepare_day, simulate
from concurrent.futures import ProcessPoolExecutor

ROOT = Path(__file__).parent
ranges = json.loads(re.search(r'for\(const \[first,last\] of (\[.*\])\)', (ROOT/'map.template.html').read_text())[1])
extra = {e for a,b in ranges for e in range(a,b+1)}
routes, model = build()
current = model['current_service']
props = [f['properties'] for f in model['features']]
roads = {p['edge_id']:p for p in props if 'edge_id' in p}
stops = {p['road_node']:p['name'] for p in props if p['kind']=='stop' and p['name']!='国交中心'}

def start(e):
    return roads[abs(e)]['from_node' if e>0 else 'to_node']

adj = defaultdict(list)
for e,p in roads.items():
    if e in extra or p['kind']=='shared':
        for signed in [e,-e]:
            adj[start(signed)].append(signed)
from itertools import combinations
from statistics import mean
from simulation import itineraries


def allowed(e):
    flow = roads[abs(e)].get('bus_flow')
    return flow in (None,'both') or flow == ('forward' if e>0 else 'reverse')


def cycles(origin, node, visited, path):
    for e in adj[node]:
        if not allowed(e) or (path and e == -path[-1]):
            continue
        dest = start(-e)
        if dest == origin:
            yield path+[e]
        elif dest not in visited:
            yield from cycles(origin,dest,visited|{dest},path+[e])


def make_line(edges):
    assert all(start(-a)==start(b) and (a!=-b or stops.get(start(b))=='理工楼') for a,b in zip(edges,edges[1:]+edges[:1]))
    names, legs = [], []
    for e in edges:
        if start(e) in stops:
            names.append(stops[start(e)])
            legs.append([])
        legs[-1].append(e)
    return dict(name='→'.join(names),stops=names+[names[0]],segments=legs,edges=edges)


def generate():
    east = [419,420,421,575,426,486,487,239,514,-342,-341,-572,-571,-570,-569,-216,-215,-214,-213,-210,-335,-334,-338,-573,341,342,-514,-239,-487,-486,427,-574]
    found = {}
    for node in stops:
        for path in cycles(node,node,{node},[]):
            if len(set(stops.get(start(e)) for e in path)-{None})<3:
                continue
            variants = [path]
            if 29 in path:
                i = path.index(29)+1
                variants.append(path[:i]+east+path[i:])
            if 64 in path and 662 not in path:
                variants += [p[:p.index(64)]+[144,145,-145,-144]+p[p.index(64):] for p in variants]
            if 662 in path:
                variants += [p[:p.index(662)+1]+[145,-145]+p[p.index(662)+1:] for p in variants]
            for p in variants:
                i = min((j for j,e in enumerate(p) if start(e) in stops),key=lambda j: (p[j]!=-145,abs(p[j])))
                line = make_line(p[i:]+p[:i])
                length = sum(roads[abs(e)]['length_m'] for e in p)
                if length < found.get(line['name'],(1e9,))[0]:
                    found[line['name']] = length,line
    return [l for _,l in sorted(found.values(),key=lambda pair:pair[0])]

lines = generate()


def feasible(ids):
    covered = [set(lines[i]['stops']) for i in ids]
    if len(set.union(*covered))!=17 or any(not a&b for a,b in combinations(covered,2)):
        return False
    used = {e for i in ids for e in lines[i]['edges'] if abs(e) in extra}
    return not any(-e in used for e in used)


def run(batch):
    seed, cases = batch
    _,_,context = prepare_day(model,routes,seed)
    rows=[]
    for ids,fleet in cases:
        selected = [lines[i] for i in ids] if ids else current['lines']
        assert sum(fleet)==15 and (not ids or feasible(ids))
        result = simulate(selected,[l['segments'] for l in selected],fleet,access=current['access'],**context)
        d = result['daily']
        row = dict(seed=seed,ids=ids,fleet=fleet)
        for k in ('trips','late','late_minutes','mean_time','p95','mean_wait','home_gap','peak_queue'):
            row[k]=d[k]
        for k in ('cycle_km','headway_min','peak_headway_min','boarded'):
            row[k]=[round(l[k],3) for l in result['service']]
        rows.append(row)
    return rows


def evaluate(pool,stage,seeds,cases):
    batches=[(s,cases[i:i+5]) for s in seeds for i in range(0,len(cases),5)]
    rows=[]
    for batch in pool.map(run,batches):
        rows.extend(batch)
        print(stage,len(rows),len(cases)*len(seeds),flush=True)
    with (ROOT/'experiments'/f'线路{stage}.csv').open('w',encoding='utf-8-sig',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    def score(case):
        subset=[r for r in rows if (r['ids'],r['fleet'])==case]
        return mean(r['late'] for r in subset),mean(r['mean_time'] for r in subset)
    ranked=sorted(cases,key=score)
    print([(c,score(c)) for c in ranked[:6]],flush=True)
    return ranked


def shortlist():
    # 兼顾不同方向的直达覆盖、线路长度和重复里程。
    import random
    rng=random.Random(218)
    options=[]
    for n in (2,3,4):
        groups=[]
        for ids in combinations(range(len(lines)),n):
            if not feasible(ids):
                continue
            visited=[set(lines[i]['stops']) for i in ids]
            if n>2 and any(a<=b for a,b in combinations(visited,2)):
                continue
            km=sum(sum(roads[abs(e)]['length_m'] for e in lines[i]['edges']) for i in ids)/1000
            direct=len({(a,b) for v in visited for a in v for b in v if a!=b})
            groups.append((km-.035*direct,ids))
        groups.sort()
        print(n,len(groups),flush=True)
        selected=groups[:6]+rng.sample(groups[6:],min(4,len(groups[6:])))
        for _,ids in selected:
            for fleet in {2:[(5,10),(7,8),(10,5)],3:[(3,4,8),(5,5,5)],4:[(3,4,4,4)]}[n]:
                options.append((ids,fleet))
    return options

baseline=((),(10,5))
if __name__=='__main__':
    cases=[baseline,((60,),(15,))]+shortlist()
    with ProcessPoolExecutor(max_workers=6) as pool:
        ranked=evaluate(pool,'初筛',[42,52],cases)
        refined=[baseline,((60,),(15,))]
        for n in (2,3,4):
            best=list(dict.fromkeys(ids for ids,f in ranked if len(ids)==n))[:2]
            for ids in best:
                fleet=next(f for group,f in ranked if group==ids)
                for cuts in combinations(range(2,14),n-1):
                    split=tuple(b-a for a,b in zip((0,)+cuts,cuts+(15,)))
                    if min(split)>=2 and (n==2 or sum(abs(a-b) for a,b in zip(split,fleet))<=2):
                        refined.append((ids,split))
        ranked=evaluate(pool,'配车',[62,72],refined)
        finalists=[baseline,((60,),(15,))]
        for n in (2,3,4):
            finalists.extend([c for c in ranked if len(c[0])==n][:3])
        evaluate(pool,'复核',range(202,282,10),finalists)
