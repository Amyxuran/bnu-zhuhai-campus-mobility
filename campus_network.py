"""Build the campus igraph network. Run this file to render a standalone diagram."""
import argparse
import json
from math import fsum
from pathlib import Path

import igraph as ig
from shapely.geometry import shape
from shapely.ops import unary_union

from routing import BUS_TURN_NODES, direction, legal_bus_turn, meters


SOURCE = Path(__file__).with_name('校园路网.geojson')


def build_network(source=SOURCE):
    """Return physical road segments and point features, with direction attributes."""
    features = json.loads(Path(source).read_text())['features']
    places = {p['poi_id']: (p, f['geometry']['coordinates']) for f in features
              if 'poi_id' in (p := f['properties'])}
    buildings = {key: p for key, (p, _) in places.items() if p['kind'] in {'dorm', 'classroom'}}
    entrance_to_building = {entrance: key for key, p in buildings.items() for entrance in p['entrance_ids']}
    nodes = {}
    links = []
    for feature in features:
        p = feature['properties']
        if 'edge_id' not in p:
            continue
        coords = feature['geometry']['coordinates']
        endpoints = [entrance_to_building.get(p[field], p[field]) for field in ('from_node', 'to_node')]
        for node, point in zip(endpoints, (coords[0], coords[-1])):
            nodes[node] = (point, 'road', '')
        links.append(dict(p, from_node=endpoints[0], to_node=endpoints[1], coordinates=coords))

    for entrance, key in entrance_to_building.items():
        gate, point = places[entrance]
        if gate['access_m'] == 0 and key not in nodes:
            links.append(dict(kind='access', from_node=key, to_node=gate['road_node'], length_m=0.0))
        nodes[key] = (point, buildings[key]['kind'], buildings[key]['name'])
    for key, (p, point) in places.items():
        if p['kind'] == 'stop':
            nodes[key] = (point, 'stop', p['name'])
            links.append(dict(kind='station_access', from_node=key, to_node=p['road_node'], length_m=p['access_m']))

    footprints = {fid for p in buildings.values() for fid in p['footprint_ids']}
    boundary = unary_union([shape(f['geometry']) for f in features if f['properties']['kind'] == 'boundary'])
    for feature in features:
        p = feature['properties']
        if p['kind'] == 'building' and p['osm'] not in footprints:
            point = shape(feature['geometry']).representative_point()
            if boundary.covers(point):
                nodes[p['osm']] = ((point.x, point.y), 'unlinked_building', p['name'])

    graph = ig.Graph()
    graph.add_vertices(list(nodes))
    graph.vs['label'] = [name for _, _, name in nodes.values()]
    graph.vs['kind'] = [kind for _, kind, _ in nodes.values()]
    graph.vs['lon'] = [coord[0] for coord, _, _ in nodes.values()]
    graph.vs['lat'] = [coord[1] for coord, _, _ in nodes.values()]
    graph.add_edges([(p['from_node'], p['to_node']) for p in links])
    for attr in ('kind', 'from_node', 'to_node', 'length_m', 'edge_id', 'bus_flow', 'source_trace', 'coordinates'):
        graph.es[attr] = [p.get(attr) for p in links]
    graph.es['bike_flow'] = [direction(p, 'bike') if p['kind'] in {'shared', 'cycle'} else 'no' for p in links]
    graph.es['allow_bike'] = [p['kind'] in {'shared', 'cycle'} for p in links]
    graph.es['push_bike'] = [p['kind'] == 'access' or p.get('push_bike', False) for p in links]
    graph.es['original_segments'] = [((edge.index, 1 if graph.vs[edge.source]['name'] == edge['from_node'] else -1),)
                                     for edge in graph.es]
    graph.vs['station'] = [None] * graph.vcount()
    for edge in graph.es.select(kind_eq='station_access'):
        stop = graph.vs.find(name=edge['from_node'])
        graph.vs.find(name=edge['to_node'])['station'] = stop['label']
    graph.es['allow_bus'] = [p['kind'] == 'shared' for p in links]
    return graph


def mode_network(graph, mode):
    """Keep the same vertex IDs and apply the chosen mode's travel directions."""
    if mode == 'walk':
        return graph.copy()
    if mode not in {'bike', 'bus'}:
        raise ValueError(mode)
    arcs, lengths, segments = [], [], []
    for edge in graph.es:
        if not (edge[f'allow_{mode}'] or (mode == 'bike' and edge['push_bike'])):
            continue
        a, b = (graph.vs.find(name=edge[k]).index for k in ('from_node', 'to_node'))
        flow = edge[f'{mode}_flow']
        if flow not in {'reverse', '-1'}:
            arcs.append((a, b))
            segments.append(((edge.index, 1),))
            lengths.append(edge['length_m'])
        if flow not in {'forward', '1', 'yes', 'true'}:
            arcs.append((b, a))
            segments.append(((edge.index, -1),))
            lengths.append(edge['length_m'])
    return ig.Graph(n=graph.vcount(), edges=arcs, directed=True,
                    vertex_attrs={key: graph.vs[key] for key in graph.vertex_attributes()},
                    edge_attrs={'length_m': lengths, 'original_segments': segments})


def _bus_path_graph(graph, original, terminals):
    """Route on incoming edges so that legal turns depend on the approach."""
    traces = {edge['edge_id']: edge['source_trace'] for edge in original.es if edge['allow_bus']}
    first, last = [], []
    for segments in graph.es['original_segments']:
        a, a_sign = segments[0]
        b, b_sign = segments[-1]
        first.append(original.es[a]['edge_id'] * a_sign)
        last.append(original.es[b]['edge_id'] * b_sign)
    count = graph.ecount()
    size = len(terminals)
    starts = list(range(count, count + size))
    ends = list(range(count + size, count + 2 * size))
    arcs, weights = [], []
    lengths = graph.es['length_m']
    for edge in graph.es:
        node = graph.vs[edge.target]['name']
        for following in graph.incident(edge.target, mode='out'):
            if legal_bus_turn(node, last[edge.index], first[following], traces):
                arcs.append((edge.index, following))
                weights.append(lengths[following])
    for name, start, end in zip(terminals, starts, ends):
        vertex = graph.vs.find(name=name).index
        arcs.append((start, end))
        weights.append(0)
        for edge_id in graph.incident(vertex, mode='out'):
            arcs.append((start, edge_id))
            weights.append(lengths[edge_id])
        for edge_id in graph.incident(vertex, mode='in'):
            arcs.append((edge_id, end))
            weights.append(0)
    paths = ig.Graph(n=count + 2 * size, edges=arcs, directed=True, edge_attrs={'length_m': weights})
    return paths, starts, ends


def _shortest_path_edges(graph, original, mode, terminals):
    kept = set()
    if mode == 'bus':
        paths, starts, ends = _bus_path_graph(graph, original, terminals)
        for start in starts:
            for route in paths.get_shortest_paths(start, to=ends, weights='length_m'):
                kept.update(route[1:-1])
    else:
        for i, start in enumerate(terminals):
            targets = terminals if graph.is_directed() else terminals[i + 1:]
            for route in graph.get_shortest_paths(start, to=targets, weights='length_m', output='epath'):
                kept.update(route)
    return graph.subgraph_edges(sorted(kept), delete_vertices=False)


def _merge_chains(graph, protected):
    directed = graph.is_directed()
    links = graph.get_edgelist()
    next_edge = {}
    anchors = set(protected)
    for vertex in graph.vs:
        node = vertex.index
        if node in anchors:
            continue
        if not directed:
            incident = graph.incident(node)
            if len(incident) == 2 and incident[0] != incident[1]:
                a, b = incident
                next_edge[node, a] = b
                next_edge[node, b] = a
                continue
        else:
            incoming = graph.incident(node, mode='in')
            outgoing = graph.incident(node, mode='out')
            neighbors = set(graph.neighbors(node, mode='all'))
            if node not in neighbors and len(neighbors) == 2:
                onward = {i: [j for j in outgoing if links[i][0] != links[j][1]] for i in incoming}
                if all(len(matches) == 1 for matches in onward.values()):
                    paired = [matches[0] for matches in onward.values()]
                    if sorted(paired) == sorted(outgoing):
                        next_edge.update({(node, i): j for i, j in zip(incoming, paired)})
                        continue
        if graph.degree(node):
            anchors.add(node)

    used, merged = set(), []
    for start in sorted(anchors):
        for edge_id in graph.incident(start, mode='out' if directed else 'all'):
            if edge_id in used:
                continue
            node = start
            segments, lengths = [], []
            while True:
                used.add(edge_id)
                a, b = links[edge_id]
                edge = graph.es[edge_id]
                chain = edge['original_segments']
                segments.extend(chain if node == a else [(i, -sign) for i, sign in reversed(chain)])
                lengths.append(edge['length_m'])
                node = b if node == a else a
                if node in anchors:
                    break
                edge_id = next_edge[node, edge_id]
            merged.append((start, node, fsum(lengths), tuple(segments)))
    if len(used) != graph.ecount():
        raise ValueError('An edge has no path to a retained vertex')

    retained = sorted(anchors)
    indices = {node: i for i, node in enumerate(retained)}
    # igraph orders the endpoints of undirected edges by the vertex index.
    return ig.Graph(n=len(retained), directed=directed,
                    edges=[(indices[a], indices[b]) for a, b, _, _ in merged],
                    vertex_attrs={key: [graph.vs[i][key] for i in retained] for key in graph.vertex_attributes()},
                    edge_attrs={'length_m': [length for _, _, length, _ in merged],
                                'original_segments': [parts if directed or a <= b else
                                                      tuple((i, -sign) for i, sign in reversed(parts))
                                                      for a, b, _, parts in merged]})


def reduce_network(original, mode):
    """Return the compact graph and its OD endpoints, using the original graph as the segment lookup."""
    graph = mode_network(original, mode)
    terminals = []
    for vertex in graph.vs:
        if mode == 'bus' and vertex['station']:
            terminals.append(vertex['name'])
        if mode != 'bus' and (vertex['kind'] in {'dorm', 'classroom'} or
                              (mode == 'walk' and vertex['kind'] == 'stop')):
            terminals.append(vertex['name'])
    pruned = _shortest_path_edges(graph, original, mode, terminals)
    protected = set(terminals)
    if mode == 'bus':
        protected.update(BUS_TURN_NODES)
    compact = _merge_chains(pruned, {v.index for v in pruned.vs if v['name'] in protected})
    return compact, terminals


def terminal_distances(graph, original, mode, terminals):
    """Return weighted distances, applying the existing shuttle turn rules in bus mode."""
    if mode == 'bus':
        graph, starts, ends = _bus_path_graph(graph, original, terminals)
    else:
        starts = ends = terminals
    return graph.distances(starts, ends, weights='length_m')


def draw(graph, output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager, patheffects
    from matplotlib.lines import Line2D

    font = Path('/System/Library/Fonts/STHeiti Light.ttc')
    if font.exists():
        font_manager.fontManager.addfont(font)
        plt.rcParams['font.family'] = font_manager.FontProperties(fname=font).get_name()
    else:
        plt.rcParams['font.family'] = ['Noto Sans CJK SC', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
    background = 'white'
    fig, ax = plt.subplots(figsize=(11, 10), facecolor=background)
    fig.subplots_adjust(left=.02, right=.98, top=.99, bottom=.075)
    fills = {'boundary': '#f8fafb', 'water': '#c9e8f8', 'sport': '#d5e9d8', 'building': '#dce2ea'}
    features = json.loads(SOURCE.read_text())['features']
    campus = unary_union([shape(f['geometry']) for f in features if f['properties']['kind'] == 'boundary'])
    for kind, color in fills.items():
        for feature in features:
            if feature['properties']['kind'] != kind:
                continue
            clipped = shape(feature['geometry']).intersection(campus)
            for polygon in getattr(clipped, 'geoms', [clipped]):
                if polygon.is_empty or polygon.geom_type != 'Polygon':
                    continue
                ax.fill(*zip(*map(meters, polygon.exterior.coords)), facecolor=color, linewidth=.65,
                        edgecolor='#b6c2ca' if kind == 'boundary' else 'white')
    xy = list(map(meters, zip(graph.vs['lon'], graph.vs['lat'])))
    road = {'shared': '#2869a1', 'cycle': '#a5b1c0', 'access': '#77889a'}
    for edge in graph.es:
        kind = edge['kind']
        points = list(map(meters, edge['coordinates'])) if edge['coordinates'] else [xy[i] for i in edge.tuple]
        ax.plot(*zip(*points), color=road.get(kind, road['access']),
                lw=2.4 if kind == 'shared' else .85, solid_capstyle='round',
                linestyle='-' if kind in ('shared', 'cycle') else '--',
                zorder=3 if kind == 'shared' else 2)
    styles = {
        'road': ('o', '#8595a6', 5, '路网节点'),
        'dorm': ('s', '#735690', 36, '宿舍楼'),
        'classroom': ('s', '#295d93', 44, '教学楼'),
        'stop': ('o', '#ffffff', 52, '摆渡车站'),
    }
    for kind, (marker, color, size, _) in styles.items():
        points = [xy[v.index] for v in graph.vs if v['kind'] == kind]
        ax.scatter(*zip(*points), s=size, marker=marker, c=color,
                   linewidths=1.9 if kind == 'stop' else .65,
                   edgecolors=road['shared'] if kind == 'stop' else background, zorder=4)
    labels = {'励耘楼': (7, 7), '图书馆': (8, -11), '弘文楼': (-9, -10), '元白楼': (-7, 10),
              '未来教育大楼': (7, 8), '励教楼': (8, 7), '理工楼': (-7, 8), '南曦园': (7, -9)}
    for name, offset in labels.items():
        matches = [v for v in graph.vs if v['label'] == name and v['kind'] in {'classroom', 'stop'}]
        if matches:
            vertex = min(matches, key=lambda v: v['kind'] != 'classroom')
            ax.annotate(name, xy[vertex.index], xytext=offset, textcoords='offset points',
                        ha='left' if offset[0] > 0 else 'right', va='center', fontsize=11,
                        color='#243d46', zorder=5,
                        path_effects=[patheffects.withStroke(linewidth=3, foreground=background)])
    ax.margins(.025)
    ax.set_aspect('equal')
    ax.invert_yaxis()
    ax.set_axis_off()
    ax.annotate('北', xy=(.08, .94), xytext=(.08, .87), xycoords='axes fraction', ha='center',
                va='center', arrowprops={'arrowstyle': '-|>', 'color': '#243d46'}, color='#243d46')
    xmin, xmax = ax.get_xlim()
    ymin, ymax = ax.get_ylim()
    x0, y0 = xmin + .81*(xmax-xmin), ymin + .055*(ymax-ymin)
    ax.plot([x0, x0+200], [y0, y0], color='#243d46', lw=1.6)
    ax.annotate('200 米', (x0+100, y0), xytext=(0, 6), textcoords='offset points', ha='center', fontsize=9)
    fig.text(.05, .08, '© OpenStreetMap contributors', fontsize=9, color='#627287')
    handles = [Line2D([], [], color=road[k], linewidth=w, label=label) for k, w, label in
               [('shared', 2, '基础摆渡车道'), ('cycle', 1.2, '自行车及步行道路'),
                ('access', 1.2, '步行接入及通道')]]
    handles += [Line2D([], [], color=road['shared'] if kind == 'stop' else color,
                       markerfacecolor=color, marker=marker, linestyle='none', markersize=5.5, label=label)
                for kind, (marker, color, _, label) in styles.items()]
    fig.legend(handles=handles, loc='lower center', bbox_to_anchor=(.5, .012), ncol=7,
               frameon=False, fontsize=9.5, columnspacing=1.1)
    fig.savefig(output, dpi=175, facecolor=background)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='Output PNG path')
    args = parser.parse_args()
    draw(build_network(), args.output)
