"""固定出行行为与车辆总数，按道路、站位、配车联合筛选。"""
import csv
import random
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from itertools import combinations
from statistics import mean
from routing import shortest, path
from route_search import (ROOT, roads, adj, start, cycles, allowed, extra, stops, lines,
                          current, props, model, routes, prepare_day, simulate)

old = ((5,23,31,64), (3,2,6,4))
graph = defaultdict(list)
for edge, road in roads.items():
    for e in (edge,-edge):
        graph[start(e)].append((start(-e),road['length_m'],e))
gates = {p['building_id']:p for p in props if p['kind']=='entrance'}

@lru_cache(None)
def walks(node):
    dist, tree = shortest(graph,node)
    result = {}
    for key,g in gates.items():
        dest = g['road_node'] if not g['access_m'] else g['poi_id']
        result[key] = dist[dest], path(tree,dest)
    return result


def canonical(edges):
    i = edges.index(min(edges))
    return tuple(edges[i:]+edges[:i])


paths = [line['edges'] for line in lines]
seen = set(map(canonical,paths))
east = paths[64][paths[64].index(419):paths[64].index(-574)+1]
for origin in sorted(adj):
    for cycle in cycles(origin,origin,{origin},[]):
        if cycle[0]!=min(cycle):
            continue
        variants = [cycle]
        for edge, spur in [(29,east),(662,[145,-145])]:
            if edge in cycle:
                variants += [p[:p.index(edge)+1]+spur+p[p.index(edge)+1:] for p in variants]
        if 64 in cycle and 662 not in cycle:
            variants += [p[:p.index(64)]+[144,145,-145,-144]+p[p.index(64):] for p in variants]
        for p in variants:
            if canonical(p) not in seen:
                paths.append(p)
                seen.add(canonical(p))
nodes = [{start(e) for e in p} for p in paths]
orient = [{e for e in p if abs(e) in extra} for p in paths]
labels = {n:stops.get(n,'新'+str(i)) for i,n in enumerate(sorted(adj))}


def line(i,at):
    p = paths[i]
    visits = [j for j,e in enumerate(p) if start(e) in at]
    legs = [p[a:b] for a,b in zip(visits,visits[1:])]+[p[visits[-1]:]+p[:visits[0]]]
    names = [labels[start(p[j])] for j in visits]
    return dict(name='→'.join(names), stops=names+names[:1],segments=legs)


def plan(ids,fleet,at):
    used = set.union(*(orient[i] for i in ids))
    visits = [nodes[i]&at for i in ids]
    if any(-e in used for e in used) or min(map(len,visits))<2:
        return
    if any(not a&b for a,b in combinations(visits,2)) or set.union(*visits)!=at:
        return
    return ids,fleet,tuple(sorted(at))


def access(at):
    result,lookup = {},{}
    for n in at:
        name = labels[n]
        for key,(d,edges) in walks(n).items():
            lookup['站/'+name,key] = dict(destination_id=key,walk_edges=edges)
            if key not in result or (d,name)<(result[key]['metres'],result[key]['stop']):
                result[key] = dict(stop=name,metres=d,edges=[-e for e in edges[::-1]])
    return result,lookup


def run(batch):
    seed,cases = batch
    _,_,ctx = prepare_day(model,routes,seed)
    rows = []
    for ids,fleet,at in cases:
        selected = [line(i,at) for i in ids] if ids else current['lines']
        nearest,lookup = access(at) if ids else (current['access'],{})
        result = simulate(selected,[l['segments'] for l in selected],fleet,access=nearest,
                          **dict(ctx,lookup={**ctx['lookup'],**lookup}))
        daily = result['daily']
        row = dict(seed=seed,ids=ids,fleet=fleet,stations=at)
        for k in ('trips','late','late_minutes','mean_time','p95','mean_wait','home_gap','peak_queue'):
            row[k]=daily[k]
        for k in ('cycle_km','headway_min','peak_headway_min','boarded'):
            row[k]=[round(l[k],3) for l in result['service']]
        rows.append(row)
    return rows


def evaluate(pool,title,seeds,cases):
    cases = list(dict.fromkeys(filter(None,cases)))
    batches = [(s,cases[i:i+4]) for s in seeds for i in range(0,len(cases),4)]
    print(title,len(cases),flush=True)
    scores = defaultdict(list)
    with (ROOT/'experiments'/f'路站{title}.csv').open('w',encoding='utf-8-sig',newline='') as f:
        for batch in pool.map(run,batches):
            if not scores:
                writer = csv.DictWriter(f,fieldnames=batch[0].keys())
                writer.writeheader()
            writer.writerows(batch)
            f.flush()
            for r in batch:
                scores[r['ids'],r['fleet'],r['stations']].append(r['late'])
    return sorted(cases,key=lambda c:mean(scores[c]))


def additions(ids,at):
    available = set.union(*(nodes[i] for i in ids))-at
    nearest = access(sorted(at))[0]
    def gain(n):
        return sum(max(0,nearest[k]['metres']-d) for k,(d,_) in walks(n).items())
    return sorted(sorted(available),key=gain,reverse=True)


base = ((),(10,5),tuple(sorted(stops)))
prior = plan(*old,set(stops))

def screen():
    yield base
    yield prior
    for n in stops:
        yield plan(*old,set(stops)-{n})
    for n in additions(old[0],set(stops))[:25]:
        yield plan(*old,set(stops)|{n})
        near = min(stops,key=shortest(graph,n)[0].get)
        yield plan(*old,(set(stops)-{near})|{n})
    rng = random.Random(453)
    for i in range(len(paths)):
        for ids,fleet in [old,((46,51),(13,2)),((16,41,56),(4,7,4)),((60,),(15,))]:
            options = []
            for j in range(len(ids)):
                group = ids[:j]+(i,)+ids[j+1:]
                if len(set(group))!=len(group):
                    continue
                at = set(stops)&set.union(*(nodes[k] for k in group))
                if len(at)<12:
                    continue
                added = additions(group,at)
                at.update([n for n in added if n in nodes[i]][:2])
                at.update(added[:rng.randrange(5)])
                candidate = plan(group,fleet,at)
                if candidate:
                    options.append(candidate)
            if options:
                yield rng.choice(options)
                break

@lru_cache(None)
def distances(n):
    return shortest(graph,n)[0]


def spaced(ids,at,count):
    at = set(at)
    for n in additions(ids,at):
        if min(distances(n)[s] for s in at)>=95:
            at.add(n)
            count -= 1
            if not count:
                break
    return at


def refine(ranked):
    yield base
    yield prior
    yield from ranked[:10]
    rng = random.Random(984)
    for ids,fleet in [old,((60,),(15,)),((16,41,56),(4,7,4)),((46,51),(13,2))]:
        for count in [1,3,5]:
            yield plan(ids,fleet,spaced(ids,stops,count))
    for ids,fleet,at in [prior]+[c for c in ranked if c[0] and set(stops)<=set(c[2])][:5]+ranked[:4]:
        anchor = set(stops)&set.union(*(nodes[i] for i in ids))
        new = spaced(ids,anchor,3)
        yield plan(ids,fleet,new)
        for j in range(4):
            split = list(fleet)
            if len(ids)>1:
                a,b = rng.sample(range(len(ids)),2)
                if split[a]>1:
                    split[a]-=1
                    split[b]+=1
            yield plan(ids,tuple(split),new)
    # Draw whole networks independently of the previous four routes.
    for size in range(1,6):
        found = set()
        for _ in range(10000):
            ids = tuple(rng.sample(range(len(paths)),size))
            at = set(stops)&set.union(*(nodes[i] for i in ids))
            if len(at)<16 or ids in found:
                continue
            cuts = sorted(rng.sample(range(1,15),size-1))
            fleet = tuple(b-a for a,b in zip([0]+cuts,cuts+[15]))
            if not plan(ids,fleet,at):
                continue
            found.add(ids)
            yield plan(ids,fleet,spaced(ids,at,rng.randint(1,4)))
            if len(found)>=10:
                break


def finalists(ranked):
    yield base
    yield prior
    yield from ranked[:3]
    yield from [c for c in ranked if c[0] and set(stops)<=set(c[2])][:4]
    for size in range(1,6):
        yield next((c for c in ranked if len(c[0])==size),None)
    yield plan(*old,{'3097665796'}|set(stops))

if __name__=='__main__':
    with ProcessPoolExecutor(max_workers=7) as pool:
        ranked = evaluate(pool,'初筛',[302],screen())
        ranked = evaluate(pool,'配车',[312,322],refine(ranked))
        evaluate(pool,'复核',range(402,502,10),finalists(ranked))
        ids = (158,221)
        at = {'14265441060','3097665796','3577355450'}|set(stops)
        cases = [plan(ids,(k,15-k),at) for k in range(1,15)]
        ranked = evaluate(pool,'双线分配',[312,322],cases)
        controls = [plan(ids,ranked[0][1],set(stops)),plan(*old,at)]
        evaluate(pool,'双线验证',range(402,502,10),ranked[:2]+controls)
