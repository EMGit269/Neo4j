"""Compute mode-specific road travel from source-based station proxies to building frontages."""

import json
import math
import re
from collections import Counter, defaultdict
from itertools import groupby

import geopandas as gpd
import networkx as nx
import numpy as np
import pandas as pd
import shapely
import yaml
from fire_decay_facility_nodes import facility_id
from run_pingjiang_fire_expanded import BUILDINGS, FRAME_OUT, ROOT, WATER
from shapely.geometry import LineString
from shapely.ops import nearest_points

from urban_fabric.rescue import Obstacles, is_bridge, save_json, sha256, split_streets

ROAD_DIR = ROOT / "data/suzhou_old_city/roads"
CONFIG = ROOT / "configs/pingjiang-fire-travel.yaml"
CONFIGURATION = yaml.safe_load(CONFIG.read_text())
OUT = ROOT / "outputs" / CONFIGURATION["scenario_id"]
CAR_ROADS = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
    "service",
    "road",
}
CAR_ROADS |= {name + "_link" for name in CAR_ROADS}
MAJOR = {"motorway", "trunk", "primary", "secondary", "tertiary"}
MAJOR |= {name + "_link" for name in MAJOR}
YES = {"yes", "designated", "permissive", "official"}
NO = {"no", "private", "customers", "delivery", "destination", "permit", "agricultural", "forestry"}
GATES = {"gate", "lift_gate", "rolling_gate", "swing_gate", "yes", "block", "fence", "toll_booth"}
MOTOR_BARRIERS = {
    "bollard",
    "cycle_barrier",
    "planter",
    "bus_trap",
    "stile",
    "turnstile",
    "kissing_gate",
}
ACCESS = {
    "car": ("motorcar", "motor_vehicle", "vehicle", "access"),
    "motorcycle": ("motorcycle", "motor_vehicle", "vehicle", "access"),
    "foot": ("foot", "access"),
}


def measure(tag):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:m)?", (tag or "").strip())
    return float(match[1]) if match else None


def access(tags, mode, highway):
    keys = ACCESS[mode]
    if any(tags.get(key + ":conditional") for key in keys):
        return False
    value = next((tags[key] for key in keys if key in tags), None)
    if value in NO:
        return False
    if mode == "foot":
        return (
            highway not in {"motorway", "motorway_link", "trunk", "trunk_link", "raceway"}
            or value in YES
        )
    if highway in {"steps", "corridor", "bridleway"}:
        return False
    if mode == "motorcycle" and highway in {"motorway", "motorway_link"}:
        return False
    if highway in CAR_ROADS:
        return True
    return any(tags.get(key) in YES for key in keys[:-1])


def emergency_motorcycle_candidate(tags, rules):
    """Flag pedestrian streets eligible for a geometric emergency scenario."""
    highway = tags["highway"]
    return (
        highway in rules["highways"]
        and tags.get("footway") not in {"sidewalk", "crossing", "traffic_island", "link"}
        and tags.get("highway") != "steps"
        and tags.get("indoor") != "yes"
        and not tags.get("step_count")
        and not tags.get("crossing")
        and tags.get("emergency") not in NO
        and not tags.get("emergency:conditional")
        and not any(
            tags.get(key) in NO or tags.get(key + ":conditional") for key in ACCESS["motorcycle"]
        )
        and access(tags, "foot", highway)
    )


def directions(tags, mode, osm_order):
    if mode == "foot":
        keys = ("oneway:foot", "foot:oneway")
    else:
        keys = tuple("oneway:" + k for k in ACCESS[mode][:-1]) + ("oneway",)
    if any(tags.get(key + ":conditional") for key in keys):
        return ()
    value = next((tags[key] for key in keys if key in tags), None)
    if (
        value is None
        and mode != "foot"
        and (
            tags.get("junction") == "roundabout"
            or tags.get("highway") in {"motorway", "motorway_link"}
        )
    ):
        value = "yes"
    if value in ("yes", "1", "true"):
        return (osm_order,) if osm_order else ()
    if value == "-1":
        return (-osm_order,) if osm_order else ()
    if value in (None, "no", "0", "false"):
        return (1, -1)
    return ()


def barrier_closed(row, mode):
    if row is None:
        return False
    if row.access in NO and not (mode == "foot" and row.foot in YES):
        return True
    if mode == "foot" and row.foot in NO:
        return True
    if row.barrier in GATES and not (mode == "foot" and (row.foot in YES or row.access in YES)):
        return row.access not in YES
    return mode != "foot" and row.barrier in MOTOR_BARRIERS


def read_links(paths, crs, support, node_geometry):
    raw = gpd.read_parquet(paths["links"]).to_crs(crs)
    roads = raw[raw.intersects(support)].copy().sort_values("id").reset_index(drop=True)
    lines = roads.geometry.to_numpy()
    u = node_geometry.loc[roads.u].to_numpy()
    v = node_geometry.loc[roads.v].to_numpy()
    reverse = shapely.distance(shapely.get_point(lines, 0), u) > 1e-7
    lines[reverse] = shapely.reverse(lines[reverse])
    assert np.max(shapely.distance(shapely.get_point(lines, 0), u)) < 1e-6
    assert np.max(shapely.distance(shapely.get_point(lines, -1), v)) < 1e-6
    roads.geometry = lines
    membership = pd.read_parquet(paths["membership"]).set_index("source_link_id").segment_id
    ways = pd.read_parquet(paths["ways"], columns=["osm_id", "tags_json", "osm_node_ids"])
    ways = {
        str(r.osm_id): (json.loads(r.tags_json), json.loads(r.osm_node_ids))
        for r in ways.itertuples()
    }
    required = {w for r in roads.osm_id for w in json.loads(r)}
    orders = {way: set(zip(ways[way][1], ways[way][1][1:])) for way in required}
    policies = {}
    for road in roads.itertuples():
        uv = tuple(int(node.rsplit(":", 1)[1]) for node in (road.u, road.v))
        alternatives = []
        for way in json.loads(road.osm_id):
            has_forward = uv in orders[way]
            has_reverse = uv[::-1] in orders[way]
            if not (has_forward or has_reverse):
                raise ValueError("OSM source way does not contain the raw link")
            order = int(has_forward) - int(has_reverse)
            alternatives.append((ways[way][0], order))
        assert str(road.id) in membership
        policies[road.id] = (membership[road.id], alternatives)
    return roads, policies


def approach_options(features, key, roads, obstacles, max_gap, prefix):
    """Attach only to source road lines with a clear, direct line to a boundary."""
    attachment = defaultdict(list)
    options = defaultdict(list)
    for row in features.itertuples():
        identity = getattr(row, key)
        for i in roads.sindex.query(row.geometry, predicate="dwithin", distance=max_gap):
            road = roads.iloc[i]
            # A same-plane line entering the object can reflect Rhino/OSM alignment conflict.
            if not road.geometry.relate_pattern(row.geometry, "F********"):
                continue
            road_point, facade = nearest_points(road.geometry, row.geometry.boundary)
            gap = float(road_point.distance(facade))
            leg = LineString([road_point, facade]) if gap > 1e-8 else road_point
            if len(obstacles.water.query(leg, predicate="intersects")):
                continue
            if any(
                not leg.relate_pattern(obstacles.buildings.geometries[j], "F********")
                for j in obstacles.buildings.query(leg, predicate="intersects")
            ):
                continue
            snap_id = f"{prefix}|{identity}|{road.id}"
            attachment[road.id].append((snap_id, road.geometry.project(road_point)))
            options[identity].append(
                dict(snap_id=snap_id, link=road.id, gap_m=gap, road=road_point, boundary=facade)
            )
        options[identity].sort(key=lambda candidate: (candidate["gap_m"], candidate["link"]))
    return options, attachment


def road_width(edge, tags, mode, ignore_building_overlap=False):
    tunnel = tags.get("tunnel", "").lower()
    overhead = tunnel in {"yes", "building_passage", "culvert"}
    clear_building = (
        math.inf if overhead or ignore_building_overlap else edge["building_clearance_m"] * 2
    )
    clear_water = (
        math.inf if overhead or is_bridge(tags.get("bridge")) else edge["water_clearance_m"] * 2
    )
    values = [clear_building, clear_water]
    values.extend(
        value for key in ("width", "est_width") if (value := measure(tags.get(key))) is not None
    )
    if mode != "foot":
        values.extend(
            value
            for key in ("maxwidth", "maxwidth:physical")
            if (value := measure(tags.get(key))) is not None
        )
    return min(values)


def speed(tags, mode, params, width):
    variations = params["speed_by_width_kmh"]
    kmh = max((v for w, v in variations if width + 1e-8 >= w), default=variations[0][1])
    if mode == "foot":
        return params["steps_speed_kmh"] if tags["highway"] == "steps" else kmh
    if tags["highway"] not in MAJOR:
        kmh = min(kmh, params["minor_road_speed_cap_kmh"])
    limit = measure(tags.get("maxspeed"))
    return min(kmh, limit) if limit is not None and limit > 0 else kmh


def prepare_graph(edges, policies, raw_nodes, mode, params):
    graph = nx.MultiDiGraph()
    graph_data = {}
    aliases = {}
    attachable_nodes = defaultdict(set)
    emergency = params.get("emergency_pedestrian") if mode == "motorcycle" else None
    overlap_links = params.get("overlap_links", ()) if mode == "foot" else ()
    for edge in edges:
        link = edge["physical_id"]
        segment, alternatives = policies[link]
        if edge["id"].startswith("alias::"):
            aliases[edge["u"]] = edge["v"]
            continue
        if barrier_closed(raw_nodes.get(edge["u"]), mode) or barrier_closed(
            raw_nodes.get(edge["v"]), mode
        ):
            continue
        choices = defaultdict(list)
        for tags, order in alternatives:
            standard_access = access(tags, mode, tags["highway"])
            inferred = (
                not standard_access
                and emergency is not None
                and emergency_motorcycle_candidate(tags, emergency)
            )
            if not (standard_access or inferred):
                continue
            width = road_width(edge, tags, mode)
            keep_source = (
                width + 1e-8 < params["width_m"]
                and link in overlap_links
                and not is_bridge(tags.get("bridge"))
                and not is_bridge(tags.get("tunnel"))
            )
            if keep_source:
                width = road_width(edge, tags, mode, ignore_building_overlap=True)
            if width + 1e-8 < params["width_m"]:
                continue
            kmh = speed(tags, mode, params, width)
            if inferred:
                kmh = min(kmh, emergency["speed_cap_kmh"])
            if keep_source:
                kmh = min(kmh, params["overlap_running_speed_kmh"])
            for sign in directions(tags, mode, order):
                choices[sign].append((kmh, width, inferred, keep_source, tags))
        for sign, candidates in choices.items():
            kmh, width, inferred, keep_source, tags = max(
                candidates,
                key=lambda x: (x[0], not x[3], not x[2], x[1]),
            )
            a, b = (edge["u"], edge["v"]) if sign == 1 else (edge["v"], edge["u"])
            line = edge["geometry"] if sign == 1 else edge["geometry"].reverse()
            key = edge["id"]
            seconds = edge["length_m"] * 3.6 / kmh
            graph.add_edge(a, b, key=key, seconds=seconds)
            graph_data[a, b, key] = dict(
                seconds=seconds,
                length_m=edge["length_m"],
                width_m=width,
                kmh=kmh,
                line=line,
                link=link,
                segment=segment,
                bridge=is_bridge(tags.get("bridge")),
                tunnel=is_bridge(tags.get("tunnel")),
                highway=tags["highway"],
                junction=tags.get("junction"),
                emergency_pedestrian=inferred,
                overlap_assumed=keep_source,
            )
            attachable_nodes[link].update((a, b))
    return graph, graph_data, aliases, attachable_nodes


def attached(candidates, aliases, points):
    for candidate in candidates:
        node = aliases.get(candidate["snap_id"], candidate["snap_id"])
        if node in points[candidate["link"]]:
            yield candidate, node


def node_path_parts(graph, data, path):
    return [
        data[u, v, min(graph[u][v], key=lambda k: (graph[u][v][k]["seconds"], k))]
        for u, v in zip(path, path[1:])
    ]


def route_all(
    stations, targets, station_options, target_options, graph_pack, mode, core, detailed=False
):
    graph, data, aliases, points = graph_pack
    summary = []
    geometry = []
    station_audit = []
    for station in stations.itertuples():
        origin = next(iter(attached(station_options[station.key], aliases, points)), None)
        distance, paths = (
            nx.single_source_dijkstra(graph, origin[1], weight="seconds") if origin else ({}, {})
        )
        anchor = origin[0] if origin else None
        if detailed:
            station_audit.append(
                dict(
                    facility_id=station.key,
                    facility_name=station.name,
                    mode=mode,
                    status="attached" if anchor else "no_origin_proxy",
                    from_road_link=anchor["link"] if anchor else None,
                    from_gap_m=anchor["gap_m"] if anchor else None,
                    geometry=anchor["road"] if anchor else None,
                    boundary_wkt=anchor["boundary"].wkt if anchor else None,
                )
            )
        for b in targets.itertuples():
            row = dict(
                facility_id=station.key,
                facility_name=station.name,
                mode=mode,
                building_id=b.target_id,
                source_id=b.id,
                status="disconnected",
                seconds=None,
                route_m=None,
                from_road_link=anchor["link"] if anchor else None,
                from_gap_m=anchor["gap_m"] if anchor else None,
                to_road_link=None,
                to_gap_m=None,
                min_width_proxy_m=None,
                segment_ids=[],
                source_link_ids=[],
                bridges=0,
                reaches_outer_context=None,
                to_boundary_wkt=None,
                to_road_wkt=None,
            )
            if station.building_id == b.target_id:
                row.update(
                    status="same_site", seconds=0.0, route_m=0.0, reaches_outer_context=False
                )
            elif not origin:
                row["status"] = "no_origin_proxy"
            elif not target_options[b.target_id]:
                row["status"] = "no_frontage_proxy"
            else:
                candidates = list(attached(target_options[b.target_id], aliases, points))
                destination = next((pair for pair in candidates if pair[1] in distance), None)
                if not candidates:
                    row["status"] = "no_mode_frontage"
                if destination:
                    candidate, end = destination
                    row.update(
                        status="routed",
                        seconds=distance[end],
                        to_road_link=candidate["link"],
                        to_gap_m=candidate["gap_m"],
                    )
                    if detailed:
                        parts = node_path_parts(graph, data, paths[end])
                        meters = sum(part["length_m"] for part in parts)
                        assert math.isclose(
                            sum(part["seconds"] for part in parts), distance[end], abs_tol=1e-7
                        )
                        coords = []
                        for part in parts:
                            line = list(part["line"].coords)
                            if coords:
                                assert math.dist(coords[-1], line[0]) < 2e-6
                            coords.extend(line if not coords else line[1:])
                        geom = LineString(coords) if coords else candidate["road"]
                        row.update(
                            route_m=meters,
                            min_width_proxy_m=min(
                                (part["width_m"] for part in parts), default=None
                            ),
                            segment_ids=[s for s, _ in groupby(part["segment"] for part in parts)],
                            source_link_ids=[s for s, _ in groupby(part["link"] for part in parts)],
                            bridges=len({part["segment"] for part in parts if part["bridge"]}),
                            reaches_outer_context=not core.covers(geom),
                            to_boundary_wkt=candidate["boundary"].wkt,
                            to_road_wkt=candidate["road"].wkt,
                        )
                        assert math.isclose(geom.length, meters, abs_tol=2e-5)
                        geometry.append((row, geom))
            summary.append(row)
    return pd.DataFrame(summary), geometry, station_audit


def sections(frame):
    stats = []
    for (facility, mode), rows in frame.groupby(["facility_id", "mode"], sort=False):
        values = rows.seconds.dropna() / 60
        stats.append(
            dict(
                facility_id=facility,
                facility_name=rows.facility_name.iloc[0],
                mode=mode,
                buildings=len(rows),
                fastest_found=len(values),
                median_min=values.median() if len(values) else None,
                p90_min=values.quantile(0.9) if len(values) else None,
                within_5_min=int((values <= 5).sum()),
                within_8_min=int((values <= 8).sum()),
                **Counter(rows.status),
            )
        )
    return pd.DataFrame(stats)


def load_model(c, config_path=CONFIG):
    paths = dict(
        targets=FRAME_OUT / "selected-buildings.parquet",
        facilities=FRAME_OUT / "fire-facilities.geojson",
        links=ROAD_DIR / "source/physical_links.parquet",
        membership=ROAD_DIR / "source_membership.parquet",
        ways=ROAD_DIR / "source/ways.parquet",
        nodes=ROAD_DIR / "source/nodes.parquet",
        buildings=BUILDINGS,
        water=WATER,
        config=config_path,
    )
    targets = gpd.read_parquet(paths["targets"]).sort_values("target_id").reset_index(drop=True)
    stations = gpd.read_file(paths["facilities"]).to_crs(targets.crs)
    stations = stations[stations.facility_type.ne("fire_hydrant")].copy()
    stations["key"] = stations.apply(facility_id, axis=1)
    stations = stations.sort_values("key")
    assert stations.key.is_unique and targets.target_id.is_unique and targets.id.is_unique
    extent = shapely.box(*pd.concat([targets.geometry, stations.geometry]).total_bounds)
    support = extent.buffer(c["network_buffer_m"])
    core = extent.buffer(c["inner_buffer_m"])
    raw_nodes = gpd.read_parquet(
        paths["nodes"], columns=["osmid", "barrier", "foot", "access", "geometry"]
    ).to_crs(targets.crs)
    raw_nodes["key"] = "osm:node:" + raw_nodes.osmid.astype(str)
    roads, policies = read_links(paths, targets.crs, support, raw_nodes.set_index("key").geometry)
    buildings = gpd.read_parquet(BUILDINGS).to_crs(targets.crs)
    water = gpd.read_parquet(WATER).to_crs(targets.crs)
    nodes = {r.key: r for r in raw_nodes.itertuples(index=False)}
    obstacles = Obstacles(buildings.geometry, water.geometry)
    station_options, street_starts = approach_options(
        stations, "key", roads, obstacles, c["facility_max_gap_m"], "origin"
    )
    target_options, street_ends = approach_options(
        targets, "target_id", roads, obstacles, c["building_max_gap_m"], "target"
    )
    attachments = {
        key: street_starts[key] + street_ends[key] for key in set(street_starts) | set(street_ends)
    }
    edges, coordinates = split_streets(roads, attachments, obstacles, c["road_piece_max_m"])
    print(
        f"{len(roads)} source links, {len(edges)} road pieces and aliases, "
        f"{len(targets)} destinations",
        flush=True,
    )
    return (
        targets,
        stations,
        support,
        core,
        nodes,
        policies,
        station_options,
        target_options,
        edges,
        coordinates,
        paths,
    )


def main():
    c = CONFIGURATION
    (
        targets,
        stations,
        _,
        core,
        nodes,
        policies,
        station_options,
        target_options,
        edges,
        _,
        paths,
    ) = load_model(c)

    routes = []
    geometries = []
    origins = []
    sensitivity = []
    validation = {}
    for mode, params in c["modes"].items():
        for width in [params["width_m"], *params["sensitivity_width_m"]]:
            base = width == params["width_m"]
            pack = prepare_graph(edges, policies, nodes, mode, {**params, "width_m": width})
            table, geometry, origin = route_all(
                stations, targets, station_options, target_options, pack, mode, core, base
            )
            result = sections(table).assign(
                width_m=width, baseline=base, directed_arcs=pack[0].number_of_edges()
            )
            sensitivity.append(result)
            if base:
                routes.append(table)
                geometries.extend(geometry)
                origins.extend(origin)
                validation[mode] = dict(
                    nodes=pack[0].number_of_nodes(), directed_arcs=pack[0].number_of_edges()
                )
            print(
                result[
                    ["facility_name", "mode", "width_m", "fastest_found", "median_min"]
                ].to_string(index=False),
                flush=True,
            )
    frame = pd.concat(routes, ignore_index=True)
    assert len(frame) == len(stations) * len(targets) * len(c["modes"])
    assert not frame.duplicated(["facility_id", "mode", "building_id"]).any()
    assert frame.seconds.notna().equals(frame.status.isin(["routed", "same_site"]))
    assert not (frame.seconds.dropna() < 0).any()
    OUT.mkdir(parents=True, exist_ok=True)
    frame["minutes"] = frame.seconds / 60
    frame.to_parquet(OUT / "routes.parquet", index=False)
    frame.assign(
        segment_ids=frame.segment_ids.map(json.dumps),
        source_link_ids=frame.source_link_ids.map(json.dumps),
    ).to_csv(OUT / "routes.csv", index=False, encoding="utf-8-sig")
    sections(frame).to_csv(OUT / "summary.csv", index=False, encoding="utf-8-sig")
    pd.concat(sensitivity).to_csv(OUT / "width-sensitivity.csv", index=False, encoding="utf-8-sig")
    gpd.GeoDataFrame(origins, geometry="geometry", crs=targets.crs).to_parquet(
        OUT / "origins.parquet", index=False
    )
    gpd.GeoDataFrame(
        [r for r, _ in geometries], geometry=[g for _, g in geometries], crs=targets.crs
    ).to_parquet(OUT / "route-lines.parquet", index=False)
    save_json(
        OUT / "validation.json",
        dict(
            scenario_id=c["scenario_id"],
            input_sha256={str(p.relative_to(ROOT)): sha256(p) for p in paths.values()},
            buildings=len(targets),
            facility_ids=stations.key.tolist(),
            routes=len(frame),
            graph=validation,
            raw_links=len(policies),
            road_width_tags=sum(
                any(measure(t.get("width")) is not None for t, _ in options)
                for _, options in policies.values()
            ),
            road_est_width_tags=sum(
                any(measure(t.get("est_width")) is not None for t, _ in options)
                for _, options in policies.values()
            ),
            checked_routed_paths=len(geometries),
            routes_outside_inner_buffer=int(frame.reaches_outer_context.eq(True).sum()),
            verified_dijkstra_weights_and_path_lengths=True,
            location_semantics="unverified roadside proxies",
        ),
    )
    print(OUT, flush=True)


if __name__ == "__main__":
    main()
