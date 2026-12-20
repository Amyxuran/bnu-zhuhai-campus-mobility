"""校园路网接入、按距离的最短路径和校园地点间的有向 OD 表。"""
import csv
import heapq
from collections import defaultdict

from shapely.geometry import LineString, Point, mapping, shape
from shapely.ops import nearest_points, substring, unary_union
from shapely.strtree import STRtree

TEACHING = {"励耘楼","丽泽楼A栋","丽泽楼B栋","丽泽楼C栋","弘文楼","元白楼","木铎楼",
            "励教楼","金声楼","乐育楼","未来教育大楼","理科综合教学楼","理科楼","大讲堂",
            "东一教学楼","东二教学楼","东三教学楼","西一教学楼","西二教学楼"}


def meters(coord):
    return ((coord[0]-113.52)*103000, (22.36-coord[1])*111000)


def degrees(coord):
    return (113.52+coord[0]/103000, 22.36-coord[1]/111000)


def add_buildings(features, campus):
    points = []
    names = defaultdict(list)
    for f in features:
        p = f["properties"]
        if p["kind"] != "building":
            continue
        name = p["name"]
        poly = shape(f["geometry"])
        loc = poly.representative_point()
        if not campus.covers(loc):
            continue
        if name.startswith(("海华苑","京华苑","粤华苑","燕华苑")) or (name.startswith("文华苑") and name[3:-1].isdigit() and name.endswith("栋")) or name == "博士生公寓":
            kind = "dorm"
        elif name in TEACHING or name in {"图书馆","文华苑图书馆/文华苑7栋"}:
            kind = "classroom"
        else:
            continue
        obj = {"type":"Feature", "geometry":mapping(loc), "properties":{
            "kind":kind, "name":name, "poi_id":p["osm"], "osm":p["osm"]}}
        names[name].append(obj)
    shared = unary_union([LineString([meters(c) for c in f["geometry"]["coordinates"]])
                          for f in features if f["properties"]["kind"] == "shared"])
    outlines = {f["properties"]["osm"]:shape(f["geometry"]) for f in features if f["properties"]["kind"]=="building"}
    for group in names.values():
        def distance_to_road(f):
            exterior = outlines[f["properties"]["osm"]].exterior
            return shared.distance(LineString([meters(c) for c in exterior.coords]))
        chosen = min(group,key=distance_to_road)
        chosen["properties"]["footprint_ids"] = [f["properties"]["osm"] for f in group]
        points.append(chosen)
    features.extend(points)
    return points


def entrance_candidates(buildings, features, mapped):
    footprints = {f["properties"]["osm"]:shape(f["geometry"]) for f in features
                  if f["properties"]["kind"] == "building"}
    stops = {f["properties"]["name"]:f for f in features if f["properties"]["kind"] == "stop"}
    main_roads = unary_union([LineString([meters(c) for c in f["geometry"]["coordinates"]])
                              for f in features if f["properties"]["kind"] == "shared"])
    candidates = []
    for building in buildings:
        p = building["properties"]
        polygon = footprints[p["osm"]]
        centre = polygon.representative_point()
        outline = LineString([meters(c) for c in polygon.exterior.coords])
        centre_xy = Point(meters(centre.coords[0]))

        def side(point):
            dx,dy = point.x-centre_xy.x, point.y-centre_xy.y
            return ("东" if dx>0 else "西") if abs(dx)>abs(dy) else ("南" if dy>0 else "北")

        def candidate(key, label, source, target):
            coord = degrees(target.representative_point().coords[0])
            props = dict(kind="entrance",poi_id=p["poi_id"]+"/"+key,building_id=p["poi_id"],
                         name=p["name"],label=label,source=source)
            candidates.append(({"type":"Feature","properties":props,"geometry":mapping(Point(coord))},target))

        if p["name"] == "励耘楼":
            stop = Point(meters(stops["励耘楼"]["geometry"]["coordinates"]))
            front = nearest_points(outline,stop)[0]
            candidate("front","励耘楼站旁正门","用户确认朝向，点位估计",front)
            continue
        if p["name"] == "弘文楼":
            station = Point(meters(stops["元白楼"]["geometry"]["coordinates"]))
            # Use the station-facing end of the building, with access from the gap.
            corner = nearest_points(outline,station)[0]
            walls = [LineString([a,b]) for a,b in zip(outline.coords,list(outline.coords)[1:])]
            east_wall = min((w for w in walls if w.length>12 and w.distance(corner)<1),
                            key=lambda w:w.interpolate(.5,normalized=True).y)
            candidate("gap","元白楼站侧楼间入口","用户描述通道，门位估计",east_wall.interpolate(.5,normalized=True))
            continue
        doors = mapped.get(p["osm"],[])
        if doors:
            ordered = sorted(doors,key=lambda d:(d[1]!="main",main_roads.distance(Point(meters(d[2]))),d[0]))
            for nid,typ,coord in ordered:
                pt = Point(meters(coord))
                title = {"main":"主入口","secondary":"次入口","yes":"入口"}[typ]
                candidate(nid,side(pt)+"侧"+title,"OSM 标注",pt)
            continue
        if p["kind"] == "dorm":
            candidate("access","宿舍出入口","推估",outline)
            continue

        # Compare facade centres so the entrance is along a wall rather than at a corner.
        walls = [LineString([a,b]) for a,b in zip(outline.coords,list(outline.coords)[1:])]
        midpoints = [w.interpolate(.5,normalized=True) for w in walls if w.length>=5]
        for i,point in enumerate(sorted(midpoints,key=main_roads.distance)):
            candidate("front-"+str(i+1),side(point)+"侧临主干道入口","推估",point)
    return candidates


def attach_points(features, roads, candidates):
    lines = [LineString([meters(c) for c in f["geometry"]["coordinates"]]) for f in roads]
    tree = STRtree(lines)
    obstacles = [f for f in features if f["properties"]["kind"] in {"water","building"}]
    shapes = [shape(f["geometry"]) for f in obstacles]
    obstacle_tree = STRtree(shapes)
    footprints = {o["properties"]["osm"]:g for o,g in zip(obstacles,shapes)
                  if o["properties"]["kind"] == "building"}
    cuts = defaultdict(dict)
    access_edges = []
    accepted = set()
    for f,target in candidates:
        p = f["properties"]
        if p.get("building_id") in accepted:
            continue
        xy = meters(f["geometry"]["coordinates"])
        loc = Point(xy)
        is_stop = p["kind"] == "stop"
        if is_stop:
            p["poi_id"] = "站/"+p["name"]
        footprint = None if is_stop else footprints[p["building_id"]]
        if is_stop:
            target = loc
        junction = {"理工楼":"11279219339","南曦园":"2281952778","海华三栋":"3097506240","学三食堂":"2038155768","海华一栋":"3097665827"}.get(p["name"]) if is_stop else None
        options = sorted(tree.query(target.buffer(90)), key=lambda i:(lines[i].distance(target),i))
        for i in options:
            road = roads[i]["properties"]
            if is_stop and road["kind"] != "shared":
                continue
            geom = lines[i]
            loc = loc if is_stop else nearest_points(target,geom)[0]
            xy = loc.coords[0]
            offset = geom.project(loc)
            if junction:
                if road["from_node"]==junction:
                    offset=0
                elif road["to_node"]==junction:
                    offset=geom.length
                else:
                    continue
            snap = geom.interpolate(offset)
            connector = LineString([degrees(xy),degrees(snap.coords[0])])
            if loc.distance(snap)>90:
                continue
            if not is_stop and footprint.buffer(-0.0000001).intersects(connector):
                continue
            if not is_stop and any(obstacles[j]["properties"].get("osm") != p["building_id"]
                    and not shapes[j].covers(footprint.representative_point())
                    and connector.intersection(shapes[j]).length>1e-8
                    for j in obstacle_tree.query(connector)):
                continue
            if offset < .1:
                node = road["from_node"]
                offset = 0
            elif geom.length-offset < .1:
                node = road["to_node"]
                offset = geom.length
            else:
                offset = round(offset,3)
                node = f"p/{i}/{offset}"
                cuts[i][offset] = node
            projected = geom.interpolate(offset)
            p.update(road_node=node, access_m=round(loc.distance(projected),3),
                     road_position=degrees(projected.coords[0]))
            if not is_stop:
                accepted.add(p["building_id"])
                features.append(f)
                f["geometry"] = mapping(Point(degrees(xy)))
                if p["access_m"] < .001:
                    break
                access_edges.append({"type":"Feature","geometry":mapping(LineString([degrees(xy),p["road_position"]])),
                    "properties":{"kind":"access","from_node":p["poi_id"],"to_node":node,"name":p["name"]}})
            break
    split = []
    for i,(f,g) in enumerate(zip(roads,lines)):
        p = f["properties"]
        marks = [(0,p["from_node"]),*sorted(cuts[i].items()),(g.length,p["to_node"])]
        for (a,u),(b,v) in zip(marks,marks[1:]):
            if b-a<.001:
                continue
            segment = substring(g,a,b)
            split.append({"type":"Feature","geometry":mapping(LineString([degrees(pt) for pt in segment.coords])),
                          "properties":{**p,"from_node":u,"to_node":v}})
    return split + access_edges


def direction(p,mode):
    key = "oneway:bus" if mode=="bus" else "oneway:bicycle"
    return p.get(key,p.get("oneway","yes" if p.get("junction")=="roundabout" else "no"))


def graphs(edges):
    networks = {mode:defaultdict(list) for mode in ("walk","bus","bike")}
    for i,e in enumerate(edges,1):
        p = e["properties"]
        length = round(LineString([meters(c) for c in e["geometry"]["coordinates"]]).length,3)
        p.update(edge_id=i,length_m=length,allow_bus=p["kind"]=="shared",allow_bike=p["kind"] in {"shared","cycle"})
        a,b = p["from_node"],p["to_node"]
        for mode, graph in networks.items():
            if mode=="bus" and not p["allow_bus"]:
                continue
            if mode=="bike" and p["kind"]=="walk_link" and not p.get("push_bike"):
                continue
            if mode=="bus":
                way = {"forward":"yes","reverse":"-1","both":"no"}[p["bus_flow"]]
            else:
                way = "no" if mode=="walk" or p["kind"]=="access" else direction(p,mode)
            if way!="-1":
                graph[a].append((b,length,i))
            if way not in {"1","true","yes"}:
                graph[b].append((a,length,-i))
    return networks


def shortest(graph, source):
    dist = {source:0}
    parents = {}
    queue = [(0,source)]
    while queue:
        cost,node = heapq.heappop(queue)
        if cost!=dist[node]:
            continue
        for target,length,edge in graph.get(node,()):
            new = cost+length
            if new<dist.get(target,float("inf")):
                parents[target]=(node,edge)
                dist[target]=new
                heapq.heappush(queue,(new,target))
    return dist,parents


def path(tree, dest):
    edges = []
    while dest in tree:
        dest,edge = tree[dest]
        edges.append(edge)
    return edges[::-1]


BUS_TURN_NODES = {'11279219339', '3097506240'}


def legal_bus_turn(node, previous, edge, traces):
    if edge == -previous and node != '11279219339':
        return False
    if node == '3097506240' and traces.get(abs(previous)) == '1.3+2.2':
        return traces[abs(edge)] == '1.2'
    return True


def planned_shuttles(graph, stops, edges):
    """Trace two continuous vehicle circuits, then sell rides only along those circuits."""
    by_id = {f["properties"]["edge_id"]:f["properties"] for f in edges}
    traces = {key: p["source_trace"] for key, p in by_id.items() if p["kind"] == "shared"}
    stop_at = {s["road_node"]:s["name"] for s in stops}
    node_at = {s["name"]:s["road_node"] for s in stops}
    if len(stop_at) != len(stops):
        raise ValueError("两个不同的站点使用了同一停靠节点")
    common = ["海华二栋","理工楼","海华八栋","学三食堂","丽泽楼","木铎楼","元白楼",
              "图书馆","励耘楼","学一食堂","青年公寓","关东桥","学一食堂"]
    plans = [("A","励耘短环线",["国交中心","南曦园","励教楼","游泳馆","海华一栋"]),
             ("B","全站环线",["国交中心","南曦园","励教楼","游泳馆","海华一栋"])]

    def trace_leg(start, previous, dest):
        queue = [(0,start,previous)]
        dist = {(start,previous):0}
        tree = {}
        while queue:
            cost,node,incoming = heapq.heappop(queue)
            state = (node,incoming)
            if cost!=dist[state]:
                continue
            if node==dest:
                return path(tree,state)
            for nxt,length,edge in graph[node]:
                if not legal_bus_turn(node,incoming,edge,traces):
                    continue
                next_state = (nxt,edge)
                if cost+length<dist.get(next_state,float("inf")):
                    dist[next_state]=cost+length
                    tree[next_state]=(state,edge)
                    heapq.heappush(queue,(cost+length,nxt,edge))
        raise ValueError(f"线路无法连续行驶：{start} → {dest}")

    rides, lines = {}, []
    for code,title,back in plans:
        if code == 'A':
            calls = common[1:9] + back + [common[0], '理工楼']
        else:
            calls = common + back + [common[0]]
        circuit = []
        for a,b in zip(calls,calls[1:]):
            circuit.extend(trace_leg(node_at[a],circuit[-1] if circuit else 0,node_at[b]))
        if not legal_bus_turn(node_at[calls[0]],circuit[-1],circuit[0],traces):
            raise ValueError(f"{code} 线首尾无法连续运行")
        visits = []
        for i,edge in enumerate(circuit):
            p=by_id[abs(edge)]
            node = p["from_node"] if edge>0 else p["to_node"]
            if node in stop_at:
                visits.append((i,node))
        length = sum(by_id[abs(k)]["length_m"] for k in circuit)
        lines.append(dict(code=code,name=title,length_m=round(length,3),edges=circuit,
                          stops=[stop_at[n] for _,n in visits]+[calls[0]]))
        doubled = circuit+circuit
        for start_index,(first,origin) in enumerate(visits):
            names=[stop_at[origin]]
            for step in range(1,len(visits)):
                idx=(start_index+step)%len(visits)
                last,dest=visits[idx]
                names.append(stop_at[dest])
                if origin==dest:
                    continue
                ride = doubled[first:last+(len(circuit) if idx<start_index else 0)]
                metres = round(sum(by_id[abs(e)]["length_m"] for e in ride),3)
                if (origin,dest) not in rides or metres<rides[origin,dest][0]:
                    rides[origin,dest]=(metres,ride,names.copy(),code)
    for a in stop_at:
        for b in stop_at:
            if a!=b and (a,b) not in rides:
                raise ValueError(f"缺少直达班线：{stop_at[a]} → {stop_at[b]}")
    return rides,lines


def current_service(stops, edges, places, walking):
    # Each leg is confined to the specified screenshot strokes between junctions.
    graphs_by_trace = defaultdict(lambda: defaultdict(list))
    by_id = {}
    for feature in edges:
        p = feature["properties"]
        if p["kind"] == "shared":
            a, b = p["from_node"], p["to_node"]
            graph = graphs_by_trace[p["source_trace"]]
            graph[a].append((b, p["length_m"], p["edge_id"]))
            graph[b].append((a, p["length_m"], -p["edge_id"]))
            by_id[p["edge_id"]] = p
    nodes = {s["name"]: s["road_node"] for s in stops}
    at = {node: name for name, node in nodes.items()}
    departure = [("1.1", "11279219332"), ("1.2", nodes["海华三栋"]),
                 ("1.4+2.1", nodes["学三食堂"])]
    return_home = [("1.3+2.2", nodes["海华三栋"]), ("1.2", "11279219332"), ("1.1", nodes["理工楼"])]
    east = "3.2+4.1+5.1"
    lake = "3.3+4.2+5.2"
    orange = [(east, "1582763180"), ("5.3", "10314829801"), ("5.5", "3105217105"),
              ("5.6", "3105217084"), ("5.7", "3105217105"), ("5.5", "10314829801"),
              ("5.3", "1582763180"), (east, "1822801278"), (lake, "cut-library"),
              ("5.2", "3105349117"), (lake, "2038156034"), ("4.2", "2038155916"),
              (lake, "2038155996"), ("3.1", nodes["海华一栋"])]
    south = "3.4+4.3+5.9"
    blue = [("3.1", nodes["海华一栋"]), (south, nodes["南曦园"]), (south, nodes["海华一栋"])]
    lines, served = [], set()
    for code, name, branch in [("1", "一号线 · 橙线", orange), ("2", "二号线 · 蓝线", blue)]:
        node = nodes["理工楼"]
        circuit = []
        for trace, end in departure + branch + return_home:
            distances, tree = shortest(graphs_by_trace[trace], node)
            if end not in distances:
                raise ValueError(f"{name} 截图线迹 {trace} 无法从 {node} 接至 {end}")
            circuit.extend(path(tree, end))
            node = end
        calls = []
        for i, edge in enumerate(circuit):
            p = by_id[abs(edge)]
            start = p["from_node"] if edge > 0 else p["to_node"]
            if start in at:
                calls.append((i, at[start]))
        calls.append((len(circuit), "理工楼"))
        names = [station for _, station in calls]
        segments = [circuit[a:b] for (a,_),(b,_) in zip(calls,calls[1:])]
        served.update(names)
        lines.append(dict(code=code, name=name, stops=names, segments=segments))
    access = {}
    for place, node, _ in places:
        if node not in walking:
            continue
        dist, tree = walking[node]
        reachable = [name for name in served if nodes[name] in dist]
        if reachable:
            name = min(reachable, key=lambda s: (dist[nodes[s]], s))
            access[place["poi_id"]] = dict(stop=name, metres=dist[nodes[name]], edges=path(tree, nodes[name]))
    same_stop_walks = {}
    for origin, start, _ in places:
        a = access.get(origin["poi_id"])
        if not a:
            continue
        dist, tree = walking[start]
        same_stop_walks[origin["poi_id"]] = {
            dest["poi_id"]: path(tree, end) for dest, end, _ in places
            if access.get(dest["poi_id"], {}).get("stop") == a["stop"]}
    return dict(lines=lines, access=access, same_stop_walks=same_stop_walks)


def prepare_routes(features, campus, mapped):
    buildings = add_buildings(features,campus)
    stops = [f for f in features if f["properties"]["kind"]=="stop"]
    roads = [f for f in features if f["properties"]["kind"] in {"shared","cycle"}]
    candidates = entrance_candidates(buildings,features,mapped)
    edges = attach_points(features,roads,candidates+[(stop,None) for stop in stops])
    gates = defaultdict(list)
    for f,_ in candidates:
        gate = f["properties"]
        if "road_node" in gate:
            gates[gate["building_id"]].append(gate)
    for f in buildings:
        p = f["properties"]
        p["entrance_ids"] = [g["poi_id"] for g in gates[p["poi_id"]]]
    hongwen = next(f for f,_ in candidates if f["properties"]["name"]=="弘文楼" and "road_node" in f["properties"])
    yuanbai = next(f for f in stops if f["properties"]["name"]=="元白楼")
    gate,station = hongwen["properties"],yuanbai["properties"]
    # Digitised approach around the station-facing corner. Internal vertices are estimates.
    coords = [station["road_position"],[113.533483,22.354190],[113.533397,22.354282],hongwen["geometry"]["coordinates"]]
    corridor = LineString(coords)
    if any(corridor.intersection(shape(f["geometry"]).buffer(-1e-8)).length>1e-8 for f in features
           if f["properties"]["kind"] in {"building","water"}):
        raise ValueError("弘文楼步行通道穿过建筑或水域")
    # Replace the automatic straight connector with the same physical access on foot.
    for edge in edges:
        p = edge["properties"]
        if p["kind"]=="access" and p["from_node"]==gate["poi_id"]:
            edge["geometry"]=mapping(LineString(list(corridor.coords)[::-1]))
            p.update(kind="walk_link",name="弘文楼楼间步行通道",source="用户描述，走向估计",
                     to_node=station["road_node"],push_bike=True)
            gate.update(road_node=station["road_node"],road_position=station["road_position"],
                        access_m=round(LineString([meters(c) for c in corridor.coords]).length,3))
            break
    else:
        raise ValueError("未找到可替换的弘文楼接入段")
    features[:] = [f for f in features if f["properties"]["kind"] not in {"shared","cycle"}]+edges
    net = graphs(edges)
    stops = [s["properties"] for s in stops if "road_node" in s["properties"]]
    places = []
    for f in buildings:
        p = f["properties"]
        gate = next(iter(gates[p["poi_id"]]), None)
        node = None if gate is None else gate["road_node"] if gate["access_m"]==0 else gate["poi_id"]
        places.append((p, node, gate))
    places.extend((stop, stop["road_node"], None) for stop in stops)
    walking = {node:shortest(net["walk"],node) for _,node,_ in places if node is not None}
    rides,lines = planned_shuttles(net["bus"],stops,edges)
    nearest = {node:min((s for s in stops if s["road_node"] in dist),
                        key=lambda s:(dist[s["road_node"]],s["name"]),default=None)
               for node,(dist,_) in walking.items()}
    routes = []
    for origin,start,start_gate in places:
        if start is None:
            bike_dist,bike_tree,first,first_tree = {},{},{},{}
        else:
            bike_dist,bike_tree = shortest(net["bike"],start)
            first,first_tree = walking[start]
        for dest,end,end_gate in places:
            if origin["poi_id"]==dest["poi_id"]:
                continue
            entry = dict(origin=origin["name"], destination=dest["name"],origin_kind=origin["kind"],
                         destination_kind=dest["kind"],origin_id=origin["poi_id"],destination_id=dest["poi_id"],
                         origin_gate=start_gate["poi_id"] if start_gate else "",
                         origin_gate_source=start_gate["source"] if start_gate else "")
            gate_id = end_gate["poi_id"] if end_gate else ""
            label = end_gate["label"] if end_gate else ""
            source = end_gate["source"] if end_gate else ""
            if end in first:
                entry.update(walk_m=round(first[end],3),walk_edges=path(first_tree,end))
            if end in bike_dist:
                entry.update(bike_m=round(bike_dist[end],3),bike_edges=path(bike_tree,end),
                             bike_gate=gate_id,bike_gate_label=label,bike_gate_source=source)
            last,last_tree = walking.get(end, ({},{}))
            board,alight = nearest.get(start),nearest.get(end)
            entry["bus_status"] = "接站步行不可达"
            if board and alight:
                a,b = board["road_node"],alight["road_node"]
                entry.update(board=board["name"],alight=alight["name"],bus_gate=gate_id,
                             bus_gate_label=label,bus_gate_source=source,walk_in_m=round(first[a],3),
                             walk_out_m=round(last[b],3),walk_in_edges=path(first_tree,a),
                             walk_out_edges=[-e for e in path(last_tree,b)[::-1]])
                if a==b:
                    entry.update(bus_status="同站，无需乘车",ride_m=0,ride_edges=[],via_stops=[board["name"]],
                                 direct_walk_m=round(first[end],3),direct_walk_edges=path(first_tree,end),
                                 total_m=round(first[end],3))
                elif (a,b) in rides:
                    ride,ride_edges,names,line = rides[a,b]
                    entry.update(bus_status="可乘车",line=line,ride_m=round(ride,3),ride_edges=ride_edges,
                                 via_stops=names,total_m=round(first[a]+ride+last[b],3))
                else:
                    entry["bus_status"]="最近两站当前方向不可达"
            routes.append(entry)
    return routes,lines,current_service(stops, edges, places, walking)


def write_paths(file, rows):
    fields = ("origin","destination","origin_kind","destination_kind","origin_id","destination_id","origin_gate","origin_gate_source","bike_gate","bike_gate_label","bike_gate_source","bus_gate","bus_gate_label","bus_gate_source","walk_m","walk_edges","bike_m","bike_edges","bus_status","line","via_stops","direct_walk_m","direct_walk_edges","board","alight",
              "walk_in_m","ride_m","walk_out_m","total_m","walk_in_edges","ride_edges","walk_out_edges")
    with open(file,"w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k:" ".join(map(str,v)) if isinstance(v,list) else v for k,v in row.items()})
