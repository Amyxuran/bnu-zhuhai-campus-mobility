"""重建校区 GeoJSON 和离线地图。运行方法见 README.md。"""
import base64
import gzip
import json
import math
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from shapely import make_valid
from shapely.geometry import LineString, Point, Polygon, box, mapping
from shapely.ops import polygonize, unary_union
from shapely.geometry.polygon import orient

from routing import prepare_routes
from simulation import simulate_day

ROOT = Path(__file__).resolve().parent
ACCESS_KEYS = ("bus", "psv", "motor_vehicle", "vehicle", "access")
ROAD_KEYS = (*ACCESS_KEYS, "bicycle", "oneway:bicycle", "oneway", "oneway:bus", "highway", "service", "junction",
             "surface", "width", "maxwidth", "maxheight", "maxweight", "bridge", "tunnel", "layer")
MODEL_SCALE = (103000, 111000)


def tags(element):
    return {tag.get("k"): tag.get("v") for tag in element.findall("tag")}


def parts(geometry, kind):
    if geometry.is_empty:
        return
    if geometry.geom_type == kind:
        yield geometry
    elif hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from parts(part, kind)


def map_kind(t):
    if "building" in t:
        return "building"
    if t.get("natural") == "water" or t.get("waterway") == "riverbank":
        return "water"
    if t.get("leisure") in {"pitch", "track", "stadium"}:
        return "sport"
    if t.get("landuse") in {"forest", "grass", "meadow", "recreation_ground"} or t.get("natural") in {"wood", "scrub", "grassland"} or t.get("leisure") in {"park", "garden", "golf_course"}:
        return "green"
    return None


def build():
    with gzip.open(ROOT / "data/campus.osm.gz") as source:
        osm = ET.parse(source).getroot()
    nodes = {n.get("id"): (float(n.get("lon")), float(n.get("lat"))) for n in osm.findall("node")}
    ways = {w.get("id"): w for w in osm.findall("way")}
    refs = {i: [n.get("ref") for n in w.findall("nd")] for i, w in ways.items()}

    frames = json.loads((ROOT / "data/截图标绘.json").read_text())["frames"]
    match = json.loads((ROOT / "data/共用道路匹配.json").read_text())
    special = {link[k] for link in match["links"] for k in ("start", "end")}
    for anchor in match["anchors"]:
        a, b = anchor["start"], anchor["end"]
        row = refs[anchor["way"]]
        i, j = row.index(a), row.index(b)
        assert abs(i-j) == 1
        nodes[anchor["node"]] = tuple(x+(y-x)*anchor["fraction"] for x,y in zip(nodes[a],nodes[b]))
        row.insert(max(i,j),anchor["node"])
    shared = defaultdict(dict)
    for item in match["matches"]:
        for wid, a, b in item["ranges"]:
            row = refs[wid]
            start, end = row.index(a),row.index(b)
            i, j = sorted((start,end))
            flow, basis = item["bus_flow"], item["basis"]
            if wid in item.get("frontage_ways",[]):
                flow,basis = "both","用户确认门前双向，范围按相邻路口估计"
            if start>end and flow!="both":
                flow = "forward" if flow=="reverse" else "reverse"
            special.update([a,b])
            for idx in range(i,j):
                shared[wid][idx] = (item["trace"],flow,basis)

    def polygon_relation(rel):
        rings = {}
        for role in ("outer", "inner"):
            lines = [LineString([nodes[n] for n in refs[m.get("ref")]]) for m in rel.findall("member")
                     if m.get("type") == "way" and m.get("role") == role and m.get("ref") in refs]
            rings[role] = unary_union(list(polygonize(lines)))
        return rings["outer"].difference(rings["inner"])

    relation = osm.find("relation[@id='9227472']")
    campus = polygon_relation(relation)
    west, south, east, north = campus.bounds
    extent = box(west-.0014, south-.001, east+.0014, north+.001)
    features = []

    def add(geom, kind, **props):
        if geom.geom_type == "Polygon":
            geom = orient(geom, sign=1)
        features.append({"type": "Feature", "properties": {"kind": kind, **props}, "geometry": mapping(geom)})

    for polygon in parts(campus, "Polygon"):
        add(polygon, "boundary", name="北京师范大学珠海校区", osm="relation/9227472")

    for rel in osm.findall("relation"):
        t = tags(rel)
        kind = map_kind(t)
        if kind:
            for polygon in parts(polygon_relation(rel).intersection(extent), "Polygon"):
                add(polygon, kind, name=t.get("name", ""), osm="relation/"+rel.get("id"))

    road_uses = Counter(n for i, w in ways.items() if "highway" in tags(w) for n in set(refs[i]))
    barriers = {n.get("id"): tags(n) for n in osm.findall("node") if "barrier" in tags(n)}
    for nid, t in barriers.items():
        pt = Point(nodes[nid])
        if campus.covers(pt):
            add(pt, "barrier", name=t.get("name", ""), osm="node/"+nid,
                barrier=t["barrier"], **{k:t[k] for k in ACCESS_KEYS if k in t})
    for wid, way in ways.items():
        t = tags(way)
        ids = refs[wid]
        coords = [nodes[k] for k in ids]
        kind = map_kind(t)
        props = {"name": t.get("name", ""), "osm": "way/"+wid}
        if wid == "218986589" and t.get("amenity") == "library":
            props["name"] = "图书馆"
        if kind and len(coords) > 3 and ids[0] == ids[-1]:
            shape = make_valid(Polygon(coords))
            for polygon in parts(shape.intersection(extent), "Polygon"):
                add(polygon, kind, **props)
        if "highway" not in t:
            continue
        background = t["highway"] in {"trunk","trunk_link","motorway","construction","proposed"} or t.get("area") == "yes"
        controls = {k:v for k,v in t.items() if k in ROAD_KEYS or ":conditional" in k}
        cuts = [0] + [i for i in range(1,len(ids)-1) if road_uses[ids[i]] > 1 or ids[i] in barriers or ids[i] in special] + [len(ids)-1]
        for i, j in zip(cuts, cuts[1:]):
            line = LineString(coords[i:j+1]).intersection(extent)
            if line.is_empty:
                continue
            trace,flow,basis = shared[wid].get(i,(None,None,None))
            if trace:
                pieces = [("shared", line)]
            elif background:
                pieces = [("outside", line)]
            else:
                pieces = [("cycle", line.intersection(campus)), ("outside", line.difference(campus))]
            for category, geom in pieces:
                for piece in parts(geom, "LineString"):
                    if piece.length < 1e-9:
                        continue
                    # Shapely preserves the source line direction for non-overlapping clips.
                    src = LineString(coords[i:j+1])
                    if src.project(Point(piece.coords[0])) > src.project(Point(piece.coords[-1])) and ids[i] != ids[j]:
                        piece = LineString(list(piece.coords)[::-1])
                    links = {}
                    for key, point in (("from_node",piece.coords[0]), ("to_node",piece.coords[-1])):
                        links[key] = next((nid for nid in (ids[i],ids[j]) if nodes[nid] == point),
                                          f"clip/{wid}/{point[0]:.8f}/{point[1]:.8f}")
                    length = sum(math.hypot((b[0]-a[0])*MODEL_SCALE[0], (b[1]-a[1])*MODEL_SCALE[1])
                                 for a, b in zip(piece.coords, list(piece.coords)[1:]))
                    add(piece, category, source_trace=trace, **({"bus_flow":flow,"bus_basis":basis} if trace else {}), length_m=round(length,2), **props, **controls, **links)

    for frame in frames:
        scale, east0, south0 = frame["fit"]

        def position(x, y):
            return (round(113.52 + (east0 + scale*x)/MODEL_SCALE[0], 8),
                    round(22.36 - (south0 + scale*y)/MODEL_SCALE[1], 8))

        for link in match["links"]:
            if link["frame"] == frame["id"]:
                coords = [nodes[link["start"]], *(position(*p) for p in link["pixels"]), nodes[link["end"]]]
                add(LineString(coords), "shared", source_trace=link["trace"], name="截图补绘",
                    from_node=link["start"], to_node=link["end"], source_id=link["id"],bus_flow=link["bus_flow"],bus_basis="规划方向")
        for name, xy in frame["stops"].items():
            coord = nodes["11279219339"] if name == "理工楼" else position(*xy)
            add(Point(coord), "stop", name=name, frame=frame["id"], pixel=xy)

    entrance_nodes = {n.get("id"):tags(n)["entrance"] for n in osm.findall("node")
                      if tags(n).get("entrance") in {"main","secondary","yes"}
                      and tags(n).get("access") not in {"no","private"}}
    mapped = defaultdict(list)
    for f in features:
        prop = f["properties"]
        if prop["kind"] != "building":
            continue
        typ, key = prop["osm"].split("/")
        members = [key] if typ == "way" else [m.get("ref") for m in osm.find(
            f"relation[@id='{key}']").findall("member[@type='way']")]
        for nid in sorted({n for w in members for n in refs[w] if n in entrance_nodes}):
            mapped[prop["osm"]].append((nid,entrance_nodes[nid],nodes[nid]))
    baseline = json.loads((ROOT / "data/校区建模基准.json").read_text(encoding="utf-8"))
    routes, lines, current = prepare_routes(features, campus, mapped)
    return routes, {"type":"FeatureCollection", "name":"北京师范大学珠海校区双模式交通路网",
            "attribution":"© OpenStreetMap contributors, ODbL 1.0；站点与线迹依据用户提供的享坐车截图估位",
            "planned_lines":lines, "current_service":current, "baseline":baseline,
            "source_bbox":[113.518,22.341,113.550,22.364], "features":features}


if __name__ == "__main__":
    routes, model = build()
    from routing import write_paths
    write_paths(ROOT / "校园地点间最短路径.csv", routes)
    write_paths(ROOT / "宿舍到教学楼最短路径.csv",
                (r for r in routes if r["origin_kind"]=="dorm" and r["destination_kind"]=="classroom"))
    content = json.dumps(model, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    (ROOT / "校园路网.geojson").write_text(content, encoding="utf-8")
    day = simulate_day(model, routes)
    report = dict(baseline_version="2026-12-17", fleet=sum(row["vehicles"] for row in day["current"]["service"]), speed_kmh=20,
                  dwell_seconds=day["dwell_seconds"], morning=day["current"]["morning"],
                  current_basis="理工楼同向通过或发车的全天及07:00–08:00平均间隔，含满载通过。",
                  planned_basis="A线理工楼、B线海华二栋同向通过间隔，按实际上下客动态停站。",
                  current=day["current"]["service"], planned=day["planned"]["service"])
    (ROOT / "data/十五车发车间隔估算.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    simulation = json.dumps(day, ensure_ascii=False, separators=(",", ":"))
    template = (ROOT / "map.template.html").read_text(encoding="utf-8")
    study = (ROOT / "experiments/同课表策略对照.json").read_text(encoding="utf-8")
    search = (ROOT / "experiments/需求加权搜索.json").read_text(encoding="utf-8")
    template = template.replace("__STUDY__", study).replace("__SEARCH__", search)
    preview = (ROOT / "figures/全校摆渡车通行路网预览.png").read_bytes()
    template = template.replace("__EXTENSION__", base64.b64encode(preview).decode("ascii"))
    (ROOT / "校园摆渡车地图.html").write_text(template.replace("__SIMULATION__", simulation).replace("__MODEL__", content.replace("<", r"\u003c")).replace("__PATHS__",json.dumps(routes,ensure_ascii=False,separators=(",",":"))), encoding="utf-8")
    print(Counter(f["properties"]["kind"] for f in model["features"]))
