"""断头路原路返回，校名石环路和接入段双向。沿用上轮站位和学生模型。"""
from concurrent.futures import ProcessPoolExecutor
from joint_search import paths, nodes, orient, start, adj, stops, plan, evaluate, allowed

stations = set(stops) | {'14265441060','3097665796','3577355450'}


def return_trip(out):
    assert len(adj[start(-out[-1])]) == 1
    return out + [-e for e in reversed(out)]


branches = {
    '文华': (-20, return_trip(list(range(-307,-300))+[-289,-288]), [-301,-288]),
    '粤华': (-338, return_trip([339,340]), [340]),
    '粤华短': (-338, return_trip([-333]), [-333]),
    '校名石': (662, [-266,609,-630,618,266], [-630]),
    '京华': (662, return_trip([-266,609,610,611,612,613]), [613]),
    '理科': (662, return_trip([-266,-618,-617,-616,-615,-614]), [-616,-614]),
    '教学区': (662, return_trip([-266,-618,-617,-616,-615,619,620,621,622,623,624,625]), [-616,621,625]),
    '西侧': (662, return_trip([-266,-618,-629,-628,-627,-626]), [-626]),
}
variants = {}
for source in [158,221,154,64,124,63,157,219]:
    for name,(anchor,spur,targets) in branches.items():
        if anchor not in paths[source]:
            continue
        route = paths[source].copy()
        j = route.index(anchor)
        route[j:j] = spur
        for a,b in zip(route,route[1:]+route[:1]):
            assert allowed(a) and start(-a)==start(b)
            assert a!=-b or len(adj[start(b)])==1
        variants[source,name] = len(paths)
        paths.append(route)
        nodes.append({start(e) for e in route})
        # Only the new out-and-back sections are exempt from direction conflicts.
        orient.append(orient[source])


def extend(ids,fleet,changes):
    at = stations.copy()
    selected = list(ids)
    for pos,name in changes:
        selected[pos] = variants[ids[pos],name]
        at.update(start(-e) for e in branches[name][2])
    return plan(tuple(selected),fleet,at)


def candidates():
    for source in [158,154,64,124,63]:
        for count in [3,5]:
            ids = (source,221)
            fleet = (count,15-count)
            yield extend(ids,fleet,[])
            for name in branches:
                if (source,name) in variants:
                    yield extend(ids,fleet,[(0,name)])
            if source in [154,158]:
                yield extend(ids,fleet,[(1,'粤华')])
                yield extend(ids,fleet,[(0,'文华'),(1,'粤华')])
    for changes in [[(0,'文华')],[(2,'粤华')],[(0,'文华'),(2,'粤华')]]:
        yield extend((157,220,219),(2,7,6),changes)


if __name__=='__main__':
    with ProcessPoolExecutor(max_workers=7) as pool:
        ranked = evaluate(pool,'折返初筛',[502,512],candidates())
        finalists = [extend((158,221),(k,15-k),[]) for k in (1,3)]
        for name in branches:
            finalists.append(next(c for c in ranked if any(variants.get((s,name)) in c[0] for s in (158,221,154,64,124,63,157,219))))
        finalists.extend(ranked[:3])
        evaluate(pool,'折返复核',range(402,502,10),finalists)
        controls = [extend((64,221),(3,12),[])]
        for source in (64,154):
            for count in (2,4):
                for changes in ([],[(0,'文华')]):
                    controls.append(extend((source,221),(count,15-count),changes))
        evaluate(pool,'折返对照',range(402,502,10),controls)
        evaluate(pool,'折返主路',range(402,502,10),[extend((124,221),(3,12),[]),extend((64,221),(5,10),[])])
