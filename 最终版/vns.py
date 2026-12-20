"""固定 17 个运营站，分别搜索单线和双线并配对验证。"""

from build_map import build
from collections import defaultdict
from pathlib import Path
import json
from simulation import prepare_day, simulate
from concurrent.futures import ProcessPoolExecutor
from statistics import mean
from collections import Counter
from functools import lru_cache
from routing import legal_bus_turn, write_paths
import random, math, heapq, csv, os

ROOT = Path(__file__).parent
ranges = json.loads((ROOT / "data/扩展道路.json").read_text(encoding="utf8"))
extra = {e for a, b in ranges for e in range(a, b + 1)}
routes, model = build()
current = model["current_service"]
props = [f["properties"] for f in model["features"]]
roads = {p["edge_id"]: p for p in props if "edge_id" in p}
stops = {
    p["road_node"]: p["name"]
    for p in props
    if p["kind"] == "stop" and p["name"] != "国交中心"
}


def start(e):
    return roads[abs(e)]["from_node" if e > 0 else "to_node"]


adj = defaultdict(list)
for e, p in roads.items():
    if e in extra or p["kind"] == "shared":
        for signed in [e, -e]:
            adj[start(signed)].append(signed)


def allowed(e):
    flow = roads[abs(e)].get("bus_flow")
    return flow in (None, "both") or flow == ("forward" if e > 0 else "reverse")


traces = {i: p.get("source_trace") for i, p in roads.items()}
stations = tuple(sorted(stops))
fixed = set(stations)
out = ROOT / "output"


def save(name, value):
    file = out / name
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf8"
    )


def turn(a, b):
    if start(-a) != start(b):
        return False
    if a == -b:
        return (
            allowed(a)
            and allowed(b)
            and not (start(b) == "3097506240" and traces[abs(a)] == "1.3+2.2")
        )
    return legal_bus_turn(start(b), a, b, traces)


@lru_cache(4096)
def valid(path):
    return (
        bool(path)
        and max(Counter(path).values()) <= 2
        and all(
            e in adj[start(e)] and allowed(e) and turn(path[i - 1], e)
            for i, e in enumerate(path)
        )
    )


def nodes(path):
    return tuple(map(start, path))


def cycle(path):
    return 0.003 * sum(roads[abs(e)]["length_m"] for e in path) + 0.25 * len(
        visits(path)
    )


def visits(path):
    return [n for n in nodes(path) if n in fixed]


@lru_cache(None)
def shortest(a, b):
    queue = [(0, (), a)]
    seen = set()
    while queue:
        cost, path, node = heapq.heappop(queue)
        if node == b:
            return path
        if path and path[-1] in seen:
            continue
        if path:
            seen.add(path[-1])
        for edge in adj[node]:
            if allowed(edge) and (not path or turn(path[-1], edge)):
                heapq.heappush(
                    queue,
                    (cost + roads[abs(edge)]["length_m"], path + (edge,), start(-edge)),
                )


def encode(seqs):
    paths = []
    for seq in seqs:
        if len(set(seq)) < 2:
            return
        path = ()
        for a, b in zip(seq, seq[1:] + seq[:1]):
            leg = shortest(a, b)
            if leg is None:
                return
            path += leg
        paths.append(path)
    return structure(paths)


def valid_visits(path):
    # 闭合终点不重复计数。重复站之间必须是原路折返，或经关东桥的单向回程。
    if len(set(path)) != len(path):
        return False
    indices = defaultdict(list)
    for i, node in enumerate(nodes(path)):
        if node in fixed:
            indices[node].append(i)
    for node, positions in indices.items():
        if len(positions) == 1:
            continue
        if len(positions) > 2:
            return False
        i, j = positions
        for leg in (path[i:j], path[j:] + path[:i]):
            names = [stops[n] for n in visits(leg)]
            if len(names) < 2 or leg[0] != -leg[-1]:
                continue
            # 去掉对称的往返路段，剩下的只能是服务青年公寓的单向段。
            left, right = 0, len(leg)
            while left < right and leg[left] == -leg[right - 1]:
                left += 1
                right -= 1
            if left == right and start(leg[left]) in fixed:
                break
            if leg[left:right] == campus_branch:
                break
        else:
            return False
    return True


def structure(paths):
    if not all(valid(p) and valid_visits(p) for p in paths):
        return
    sets = [fixed & set(nodes(p)) for p in paths]
    if (
        set.union(*sets) != fixed
        or min(map(len, sets)) < 2
        or not set.intersection(*sets)
    ):
        return
    if sum(math.ceil(cycle(p) / 4) for p in paths) > 15:
        return
    # 固定每圈的起点，避免用首班车相位差重复搜索同一环线。
    result = tuple(
        sorted(
            min(p[i:] + p[:i] for i, x in enumerate(nodes(p)) if x in fixed)
            for p in paths
        )
    )
    if len(set(result)) == len(paths):
        return result


def allocations(paths):
    if len(paths) == 1:
        return [(paths, (15,))]
    a, b = [math.ceil(cycle(p) / 4) for p in paths]
    return [(paths, (n, 15 - n)) for n in range(a, 16 - b)]


def change(paths, k, rng):
    seqs = list(map(visits, paths))
    rng.shuffle(seqs)
    a, b = seqs[0], seqs[-1]
    i, j = rng.randrange(len(a)), rng.randrange(len(b))
    if k == 0:
        a.insert(rng.randrange(len(a)), a.pop(i))
    elif k == 1:
        if rng.random() < 0.5:
            b.insert(j, a[i])
        else:
            a.pop(i)
    elif k == 2:
        if rng.random() < 0.5:
            a[i], b[j] = b[j], a[i]
        else:
            b.insert(j, a.pop(i))
    elif a is b:
        lo, hi = sorted((i, j))
        a[lo : hi + 1] = reversed(a[lo : hi + 1])
    else:
        m, n = rng.randint(2, 6), rng.randint(2, 6)
        a[i : i + m], b[j : j + n] = b[j : j + n], a[i : i + m]
    return encode(seqs)


def line(path, index):
    legs = []
    for e in path:
        if start(e) in fixed:
            legs.append([])
        legs[-1].append(e)
    names = [stops[n] for n in visits(path)]
    return dict(
        code=str(index + 1),
        name=f"{index+1}号线",
        stops=names + names[:1],
        segments=legs,
    )


base = tuple(tuple(sum(x["segments"], [])) for x in current["lines"])
baseline = (base, (10, 5))
# 学一食堂支路首尾共用一段双向道路，内部按现行单向道路返回。
entry, exit_index = [i for i, n in enumerate(nodes(base[0])) if stops.get(n) == "学一食堂"]
campus_branch = base[0][entry + 1:exit_index - 1]


def next_stations(origin):
    # 在首个运营站截断。按进入路段去重，以保留路口的转向限制。
    pending = [e for e in adj[origin] if allowed(e)]
    seen, destinations = set(), set()
    while pending:
        edge = pending.pop()
        if edge in seen:
            continue
        seen.add(edge)
        node = start(-edge)
        if node in fixed:
            if node != origin:
                destinations.add(node)
            continue
        pending.extend(e for e in adj[node] if allowed(e) and turn(edge, e))
    return sorted(destinations)


def starts():
    links = {a: next_stations(a) for a in stations}
    pool = set(base)
    # 接合两条现行线路的前后段，也尝试截取一段并沿最短可行路返回。
    for a in base:
        for b in base:
            for i, u in enumerate(nodes(a)):
                if u not in fixed:
                    continue
                for j, v in enumerate(nodes(b)):
                    if v not in fixed:
                        continue
                    link = shortest(u, v)
                    if link is not None:
                        pool.add(a[:i] + link + b[j:])
                    if a == b and j < i and link is not None:
                        pool.add(a[j:i] + link)
    loops = sorted({min(p[i:] + p[:i] for i, n in enumerate(nodes(p)) if n in fixed)
                    for p in pool if valid(p) and valid_visits(p) and len(set(visits(p))) >= 2})
    singles = [structure([p]) for p in loops]
    pairs = [structure([p, q]) for i, p in enumerate(loops) for q in loops[:i]]
    def order(group):
        return sum(map(cycle, group)), group
    one = sorted(filter(None, singles), key=order)
    two = sorted(filter(None, pairs), key=order)
    save("搜索/站点覆盖.json", dict(next_stops={stops[a]: [stops[b] for b in links[a]] for a in stations},
                                   single=len(one), dual=len(two)))
    return one, two


@lru_cache(2)
def scenario(seed):
    return prepare_day(model, routes, seed, record_map=False)[2]


def evaluate(job):
    (paths, fleet), seed = job
    lines = [line(p, i) for i, p in enumerate(paths)]
    result = simulate(
        lines,
        [x["segments"] for x in lines],
        fleet,
        access=current["access"],
        record_map=False,
        **scenario(seed),
    )
    return dict(seed=seed, **result["daily"], service=result["service"])


def batch(pool, cases, seeds):
    data = {c: [] for c in cases}
    jobs = [(case, seed) for seed in seeds for case in data]
    for (case, seed), row in zip(jobs, pool.map(evaluate, jobs)):
        data[case].append(row)
    return data


def loss(rows):
    return mean(r["students"] for r in rows), mean(r["mean_time"] for r in rows)


def search(pool, count, initial):
    rng = random.Random(23100 + count)
    groups = initial[:15 if count == 1 else 7]
    data = batch(pool, [c for group in groups for c in allocations(group)], [23101])

    def score(case):
        return loss(data[case])

    ranked = sorted(data, key=score)
    leaders = list(dict.fromkeys(c[0] for c in ranked))[:3]
    best = ranked[0]
    history = [dict(step=0, branch=0, move=-1, added=len(data), tested=len(data),
                    best=best, loss=score(best), local=score(best), trial=score(best))]
    for branch, origin in enumerate(leaders, 1):
        incumbent = next(c for c in ranked if c[0] == origin)
        seen = set(groups)
        k = 0
        for step in range(1, 11):
            neighbors = []
            for _ in range(1000):
                paths = change(incumbent[0], k, rng)
                if paths and paths not in seen:
                    seen.add(paths)
                    neighbors.append(paths)
                if len(neighbors) == (12 if count == 1 else 4):
                    break
            cases = [c for group in neighbors for c in allocations(group)]
            fresh = [c for c in cases if c not in data]
            data.update(batch(pool, fresh, [23101]))
            candidate = min(cases, key=score, default=None)
            before = incumbent
            if candidate and score(candidate) < score(incumbent):
                incumbent = candidate
            if score(incumbent) < score(best):
                best = incumbent
            history.append(dict(step=step, branch=branch, move=k, added=len(fresh),
                                tested=len(data), best=best, loss=score(best),
                                parent=before, previous=score(before), accepted=incumbent,
                                local=score(incumbent), trial=score(candidate) if candidate else None,
                                candidates=cases))
            print(count, branch, step, len(data), score(incumbent), score(best), flush=True)
            k = 0 if incumbent != before else (k + 1) % 4
    prefix = f"搜索/{count}线"
    save(prefix + "初筛.json", list(data.items()))
    save(prefix + "迭代.json", history)
    finalists = sorted(data, key=lambda c: loss(data[c]))[:5]
    review = batch(pool, finalists, range(23201, 23206))
    save(prefix + "复评.json", list(review.items()))
    return min(review, key=lambda c: loss(review[c]))


def experiment():
    save("地图/校园路网.geojson", model)
    write_paths(out / "地图/地点间路径.csv", routes)
    groups = starts()
    cases = {"current": baseline}
    with ProcessPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
        for count, key in enumerate(("single", "dual"), 1):
            if groups[count - 1]:
                cases[key] = search(pool, count, groups[count - 1])
            else:
                for suffix in ("初筛", "迭代", "复评"):
                    save(f"搜索/{count}线{suffix}.json", [])
                (out / "线路" / f"{key}.json").unlink(missing_ok=True)
        save("搜索/入选方案.json", cases)
        data = batch(pool, cases.values(), range(24401, 24441))
    results = {key: data[c] for key, c in cases.items()}
    for days in zip(*results.values()):
        assert len({(r["seed"], r["trips"]) for r in days}) == 1
    save("验证/逐日.json", results)
    fields = "seed students late trips mean_time p95 walk_m mean_wait home_gap peak_queue".split()
    with (out / "验证/逐日.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["scheme"] + fields)
        for key, rows in results.items():
            writer.writerows([key] + [r[field] for field in fields] for r in rows)
    print({k: loss(v) for k, v in results.items()}, flush=True)


if __name__ == "__main__":
    experiment()
