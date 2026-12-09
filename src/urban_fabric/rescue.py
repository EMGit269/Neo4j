"""Small, auditable rescue geometry experiment. No claim of legal or actual access."""

import hashlib
import json
from pathlib import Path

import networkx as nx
import numpy as np
from shapely.geometry import LineString, Point
from shapely.ops import substring
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[2]


def save_json(path, obj):
    def default(v):
        if hasattr(v, "item"):
            return v.item()
        if isinstance(v, Path):
            return str(v)
        raise TypeError(type(v).__name__)

    Path(path).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, default=default, allow_nan=False)
    )


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for data in iter(lambda: f.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


class Obstacles:
    def __init__(self, buildings, water):
        self.buildings = STRtree(list(buildings))
        self.water = STRtree(list(water))

    @staticmethod
    def distance(tree, geom):
        i = tree.nearest(geom)
        return float(geom.distance(tree.geometries[i])) if i is not None else float("inf")

    def clear(self, geom, radius, bridge=False):
        # Exact line-to-polygon distance, rather than just sampled point tests.
        return self.distance(self.buildings, geom) >= radius - 1e-8 and (
            bridge or self.distance(self.water, geom) >= radius - 1e-8
        )


def is_bridge(value):
    return str(value).lower() not in {"none", "nan", "", "no", "false", "0"}


def physical_failure(graph, physical_id):
    result = graph.copy()
    result.remove_edges_from(
        [
            (u, v, k)
            for u, v, k, a in graph.edges(keys=True, data=True)
            if physical_id in a.get("physical_ids", [a.get("physical_id")])
        ]
    )
    return result


def split_streets(roads, attachments, obstacles, spacing):
    """Retain source endpoints and parallel edges. Split only along the original line."""
    edges, coordinates = [], {}
    for row in roads.sort_values("id").itertuples():
        line = row.geometry
        if line.geom_type != "LineString" or line.length < 1e-8:
            continue
        stations = {0.0: row.u, round(line.length, 7): row.v}
        count = max(1, int(np.ceil(line.length / spacing)))
        for j in range(1, count):
            d = round(j / count * line.length, 7)
            stations[d] = f"{row.id}::chainage::{d:.7f}"
        for aid, distance in sorted(attachments.get(row.id, [])):
            d = round(min(line.length, max(0, distance)), 7)
            # Attach coincident endpoints to their real OSM identity.
            if d < 1e-6:
                d = 0.0
            elif line.length - d < 1e-6:
                d = round(line.length, 7)
            if d not in stations:
                stations[d] = aid
        keys = sorted(stations)
        for d, nid in stations.items():
            coordinates[nid] = line.interpolate(d)
        for j, (a, b) in enumerate(zip(keys[:-1], keys[1:])):
            geom = substring(line, a, b)
            if geom.length < 1e-8:
                continue
            edges.append(
                dict(
                    id=f"{row.id}::part::{j}",
                    u=stations[a],
                    v=stations[b],
                    physical_id=row.id,
                    physical_ids=[row.id],
                    length_m=geom.length,
                    building_clearance_m=obstacles.distance(obstacles.buildings, geom),
                    water_clearance_m=obstacles.distance(obstacles.water, geom),
                    bridge=is_bridge(row.bridge),
                    geometry=geom,
                    evidence_status="source_recorded",
                )
            )
        for aid, distance in attachments.get(row.id, []):
            nearest = min(keys, key=lambda d: abs(d - distance))
            coordinates[aid] = coordinates[stations[nearest]]
            if aid != stations[nearest]:
                edges.append(
                    dict(
                        id=f"alias::{aid}",
                        u=aid,
                        v=stations[nearest],
                        physical_id=row.id,
                        physical_ids=[row.id],
                        length_m=0.0,
                        building_clearance_m=obstacles.distance(
                            obstacles.buildings, coordinates[aid]
                        ),
                        water_clearance_m=obstacles.distance(obstacles.water, coordinates[aid]),
                        bridge=False,
                        geometry=Point(coordinates[aid]),
                        evidence_status="geometry_derived",
                    )
                )
    return edges, coordinates


def network(edges, diameter, margin, targets=(), actions=(), selected=(), failed=None):
    radius = diameter / 2 + margin
    graph = nx.MultiGraph()
    for edge in edges:
        if edge["building_clearance_m"] + 1e-8 < radius or (
            not edge["bridge"] and edge["water_clearance_m"] + 1e-8 < radius
        ):
            continue
        if failed in edge["physical_ids"]:
            continue
        graph.add_edge(
            edge["u"],
            edge["v"],
            key=edge["id"],
            **{k: v for k, v in edge.items() if k not in {"id", "u", "v"}},
        )
    for target in targets:
        if not target["connection_valid"] or target["clearance_m"] + 1e-8 < radius:
            continue
        if failed == target["street_id"]:
            continue
        graph.add_edge(
            target["id"],
            target["attach_id"],
            key=target["id"],
            length_m=target["connection_length_m"],
            geometry=target["connector"],
            physical_ids=[target["street_id"]],
            physical_id=target["street_id"],
            evidence_status="hypothetical",
        )
    for action in actions:
        if action["id"] not in selected or action["clearance_m"] + 1e-8 < radius:
            continue
        if failed in action["physical_ids"]:
            continue
        graph.add_edge(
            action["u"],
            action["v"],
            key=action["id"],
            length_m=action["length_m"],
            geometry=action["geometry"],
            physical_ids=action["physical_ids"],
            physical_id=action["physical_ids"][0],
            evidence_status="hypothetical",
            action_id=action["id"],
        )
    return graph


def distances(graph, start, target_ids):
    d = (
        nx.single_source_dijkstra_path_length(graph, start, weight="length_m")
        if start in graph
        else {}
    )
    return np.array([d.get(t, np.inf) for t in target_ids])


def metric(d):
    finite = d[np.isfinite(d)]
    return dict(
        reachable=int(len(finite)),
        unreachable=int(len(d) - len(finite)),
        reach_fraction=float(len(finite) / len(d)),
        median_m=float(np.median(finite)) if len(finite) else None,
        p90_m=float(np.percentile(finite, 90)) if len(finite) else None,
        return_median_m=float(2 * np.median(finite)) if len(finite) else None,
    )


def grid_detour(line, obstacles, radius, resolution, lateral, support):
    """Local 8-neighbour A*: every transition tested against exact polygon distances."""
    origin = Point(line.coords[0])
    end = Point(line.coords[-1])
    x0, y0 = origin.x, origin.y

    def point(k):
        return Point(x0 + k[0] * resolution, y0 + k[1] * resolution)

    destination = (round((end.x - x0) / resolution), round((end.y - y0) / resolution))
    corridor = line.buffer(lateral).intersection(support)
    cache = {}

    def valid(k):
        if k not in cache:
            p = point(k)
            cache[k] = corridor.covers(p) and obstacles.clear(p, radius)
        return cache[k]

    import heapq

    queue = [(origin.distance(end), 0, (0, 0))]
    costs, previous = {(0, 0): 0}, {}
    while queue:
        _, cost, u = heapq.heappop(queue)
        if cost > costs[u] + 1e-8:
            continue
        if u == destination:
            trail = [end, point(u)]
            while u in previous:
                u = previous[u]
                trail.append(point(u))
            geom = LineString(list(reversed([p.coords[0] for p in trail])))
            if obstacles.clear(geom, radius) and corridor.covers(geom):
                return geom
            return None
        for dx, dy in [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]:
            v = (u[0] + dx, u[1] + dy)
            if not valid(v):
                continue
            segment = LineString([point(u), point(v)])
            if not corridor.covers(segment) or not obstacles.clear(segment, radius):
                continue
            new = cost + segment.length
            if new < costs.get(v, np.inf):
                costs[v], previous[v] = new, u
                heapq.heappush(queue, (new + point(v).distance(end), new, v))
    return None
