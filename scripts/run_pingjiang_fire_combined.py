"""Shortest emergency travel with one motorized leg, one stop and one running leg."""

import argparse
import json
import math
from collections import defaultdict
from itertools import groupby

import geopandas as gpd
import networkx as nx
import pandas as pd
import shapely
import yaml
from run_pingjiang_fire_travel import (
    BUILDINGS,
    ROAD_DIR,
    ROOT,
    WATER,
    access,
    attached,
    load_model,
    node_path_parts,
    prepare_graph,
    sections,
)
from run_pingjiang_fire_travel import (
    CONFIG as BASE_CONFIG,
)
from shapely.geometry import LineString, MultiLineString
from shapely.ops import nearest_points, substring
from shapely.strtree import STRtree

from urban_fabric.rescue import is_bridge, save_json, sha256

CONFIG = ROOT / "configs/pingjiang-fire-combined.yaml"
COMBINED = yaml.safe_load(CONFIG.read_text())
CONFIGURATION = {**yaml.safe_load(BASE_CONFIG.read_text()), **COMBINED}
OUT = ROOT / "outputs" / CONFIGURATION["scenario_id"]
EMERGENCY_CONFIG = CONFIG.with_name("pingjiang-fire-combined-emergency.yaml")
NARROW_CONFIG = CONFIG.with_name("pingjiang-fire-combined-narrow.yaml")
OSM_CONFIG = CONFIG.with_name("pingjiang-fire-combined-osm.yaml")
MOTORIZED = {"car": "car_run", "motorcycle": "motorcycle_run"}


def combined_configuration(
    emergency, screen_frontage=False, narrow_running=False, use_osm_overlap=False
):
    screen_frontage = screen_frontage or narrow_running or use_osm_overlap
    overrides = yaml.safe_load(EMERGENCY_CONFIG.read_text()) if emergency or screen_frontage else {}
    if screen_frontage:
        overrides = {
            **overrides,
            "scenario_id": "fire_combined_pingjiang_frame_20261207_v3",
            "screen_frontage": True,
        }
    if narrow_running:
        overrides.update(yaml.safe_load(NARROW_CONFIG.read_text()))
    if use_osm_overlap:
        overrides.update(yaml.safe_load(OSM_CONFIG.read_text()))
    config = {**CONFIGURATION, **overrides}
    return config, ROOT / "outputs" / config["scenario_id"]


def allowed_stop(part):
    return (
        part["highway"] not in COMBINED["stop_forbidden_highways"]
        and part["junction"] not in {"roundabout", "circular"}
        and not (part["bridge"] or part["tunnel"])
    )


def combine_paths(origin, motor, running, delay):
    """Optimize the motorized arrival arc and the running path jointly."""
    motor_graph, motor_data, _, _ = motor
    run_graph = running[0]
    drive_times, drive_paths = nx.single_source_dijkstra(motor_graph, origin, weight="seconds")

    # The final motorized edge must itself permit stopping at its end.
    # A longer path to a node can be optimal when approaching it on a different edge.
    stops = {}
    for (u, v, key), part in motor_data.items():
        if u not in drive_times or v not in run_graph or not allowed_stop(part):
            continue
        cost = drive_times[u] + part["seconds"] + delay
        if v not in stops or (cost, u, key) < stops[v][:3]:
            stops[v] = (cost, u, key)

    seeded = run_graph.copy()
    start = object()
    seeded.add_node(start)
    for node, (cost, _, _) in stops.items():
        seeded.add_edge(start, node, seconds=cost)
    times, paths = nx.single_source_dijkstra(seeded, start, weight="seconds")
    times.pop(start)
    paths.pop(start)
    return times, paths, stops, drive_paths


def check_layered(origin, motor, running, delay, times):
    """Recompute all scores using a separate two-layer graph and compare node by node."""
    joint = nx.DiGraph()

    def add(source, target, cost):
        previous = joint.get_edge_data(source, target, {}).get("seconds", math.inf)
        if cost < previous:
            joint.add_edge(source, target, seconds=cost)

    for (u, v, _), part in running[1].items():
        add(("run", u), ("run", v), part["seconds"])
    for (u, v, _), part in motor[1].items():
        add(("motor", u), ("motor", v), part["seconds"])
        if v in running[0] and allowed_stop(part):
            add(("motor", u), ("run", v), part["seconds"] + delay)
    expected = {
        node: cost
        for (layer, node), cost in nx.single_source_dijkstra_path_length(
            joint, ("motor", origin), weight="seconds"
        ).items()
        if layer == "run"
    }
    assert set(times) == set(expected)
    error = max((abs(times[node] - cost) for node, cost in expected.items()), default=0.0)
    assert error < 1e-7
    return len(expected), error


def make_line(parts, fallback):
    coords = []
    for part in parts:
        line = list(part["line"].coords)
        if coords:
            assert math.dist(coords[-1], line[0]) < 2e-6
        coords.extend(line if not coords else line[1:])
    return LineString(coords) if coords else fallback


def ordered_ids(parts, field):
    return [value for value, _ in groupby(part[field] for part in parts)]


def solve(stations, station_options, mode, motor, running):
    delay = COMBINED["stop_seconds"][mode]
    _, _, aliases, points = motor
    solutions = []
    for station in stations.itertuples():
        anchor, start = next(attached(station_options[station.key], aliases, points))
        times, paths, stops, drive_paths = combine_paths(start, motor, running, delay)
        checked, error = check_layered(start, motor, running, delay, times)
        solutions.append(
            dict(
                station=station,
                anchor=anchor,
                mode=MOTORIZED[mode],
                delay=delay,
                motor=motor,
                times=times,
                paths=paths,
                stops=stops,
                drive_paths=drive_paths,
                audit=dict(
                    facility_id=station.key,
                    mode=MOTORIZED[mode],
                    stop_candidates=len(stops),
                    checked_running_nodes=checked,
                    maximum_disagreement_seconds=error,
                ),
            )
        )
    return solutions


def connector_flags(building, road, facade, arcs, building_tree, building_ids, water_tree):
    connector = road if road.distance(facade) < 1e-8 else LineString([road, facade])
    checks = []
    if building.geometry.contains(road):
        checks.append("road_touches_or_overlaps_footprint")
    if any(
        building_ids[i] != building.id
        and not connector.relate_pattern(building_tree.geometries[i], "F********")
        for i in building_tree.query(connector, predicate="intersects")
    ):
        checks.append("other_building_intersection")
    if len(water_tree.query(connector, predicate="intersects")):
        checks.append("water_intersection")
    if any(part["bridge"] or part["tunnel"] for _, part in arcs):
        checks.append("grade_difference_unknown")
    return checks


def nearest_clear_frontage(
    building, tree, groups, max_gap, building_tree, building_ids, water_tree
):
    candidates = tree.query(building.geometry, predicate="dwithin", distance=max_gap)
    best = None
    for i in sorted(candidates, key=lambda i: (tree.geometries[i].distance(building.geometry), i)):
        line = tree.geometries[i]
        nearest_facade, nearest_road = nearest_points(building.geometry, line)
        if best and nearest_road.distance(nearest_facade) > best[0]:
            break
        # Other positions on the same street piece can bypass an obstruction at its closest point.
        for road in [
            nearest_road,
            *(
                line.interpolate(fraction, normalized=True)
                for fraction in (0.0, 0.25, 0.5, 0.75, 1.0)
            ),
        ]:
            facade = (
                nearest_facade
                if road == nearest_road
                else nearest_points(building.geometry.boundary, road)[0]
            )
            gap = road.distance(facade)
            if gap > max_gap or (best and gap >= best[0]):
                continue
            arcs = groups[i]
            if not connector_flags(
                building, road, facade, arcs, building_tree, building_ids, water_tree
            ):
                best = (gap, road, facade, arcs)
    return best


def map_buildings(targets, running, solutions, frontage_max_m=None):
    """One exact nearest reachable street projection per building, shared by all four runs."""
    common = set.intersection(*(set(solution["times"]) for solution in solutions))
    arc_groups = defaultdict(list)
    for arc, part in running[1].items():
        if arc[0] in common:
            arc_groups[arc[2]].append((arc, part))
    pieces = sorted(arc_groups)
    groups = [arc_groups[piece] for piece in pieces]
    tree = STRtree([arcs[0][1]["line"] for arcs in groups])
    official = (
        gpd.read_parquet(ROAD_DIR / "street_segments.parquet").to_crs(targets.crs).sort_values("id")
    )
    official_tree = STRtree(official.geometry)
    obstacles = gpd.read_parquet(BUILDINGS, columns=["id", "geometry"]).to_crs(targets.crs)
    building_tree = STRtree(obstacles.geometry)
    building_ids = obstacles.id.to_numpy()
    water_tree = STRtree(gpd.read_parquet(WATER).to_crs(targets.crs).geometry)
    mappings = {}
    for building in targets.itertuples():
        options, distances = tree.query_nearest(building.geometry, return_distance=True)
        distance = float(distances[0])
        index = min(options, key=lambda i: (arc_groups[pieces[i]][0][1]["segment"], pieces[i]))
        arcs = groups[index]
        line = arcs[0][1]["line"]
        facade, projection = nearest_points(building.geometry, line)
        connector = LineString([projection, facade]) if distance > 1e-8 else projection
        assert abs(connector.length - distance) < 1e-7
        official_ids, official_distances = official_tree.query_nearest(
            building.geometry, return_distance=True
        )
        nearest_street = official.iloc[min(official_ids)]
        official_id = nearest_street.id
        official_distance = float(official_distances[0])
        assert distance + 1e-7 >= official_distance

        checks = []
        if distance < 1e-8:
            checks.append("road_touches_or_overlaps_footprint")
        if any(
            obstacles.iloc[i].id != building.id
            and not connector.relate_pattern(building_tree.geometries[i], "F********")
            for i in building_tree.query(connector, predicate="intersects")
        ):
            checks.append("other_building_intersection")
        if len(water_tree.query(connector, predicate="intersects")):
            checks.append("water_intersection")
        if any(part["bridge"] or part["tunnel"] for _, part in arcs):
            checks.append("grade_difference_unknown")
        mapping = dict(
            building_id=building.target_id,
            source_id=building.id,
            to_gap_m=distance,
            to_road_link=arcs[0][1]["link"],
            to_street_segment=arcs[0][1]["segment"],
            nearest_inventory_street=official_id,
            nearest_inventory_distance_m=official_distance,
            matches_nearest_inventory=arcs[0][1]["segment"] in set(official.iloc[official_ids].id),
            frontage_flags="|".join(checks),
            to_road_wkt=projection.wkt,
            to_boundary_wkt=facade.wkt,
            projection=projection,
            arcs=arcs,
        )
        if frontage_max_m is not None:
            best = nearest_clear_frontage(
                building, tree, groups, frontage_max_m, building_tree, building_ids, water_tree
            )
            _, official_road = nearest_points(building.geometry, nearest_street.geometry)
            mapping.update(
                nearest_inventory_road_wkt=official_road.wkt,
                nearest_inventory_name=nearest_street["name"],
                reference_projection=projection,
                reference_arcs=arcs,
                reference_gap_m=distance,
                reference_street_segment=mapping["to_street_segment"],
                reference_frontage_flags=mapping["frontage_flags"],
                frontage_status="clear_proxy" if best else "needs_frontage_review",
            )
            if best:
                gap, road, boundary, usable = best
                segment = usable[0][1]["segment"]
                mapping.update(
                    to_gap_m=gap,
                    to_road_link=usable[0][1]["link"],
                    to_street_segment=segment,
                    matches_nearest_inventory=segment in set(official.iloc[official_ids].id),
                    frontage_flags="",
                    to_road_wkt=road.wkt,
                    to_boundary_wkt=boundary.wkt,
                    projection=road,
                    arcs=usable,
                )
            else:
                mapping.update(
                    to_gap_m=None,
                    to_road_link=None,
                    to_street_segment=None,
                    matches_nearest_inventory=False,
                    to_road_wkt=None,
                    to_boundary_wkt=None,
                    projection=None,
                    arcs=None,
                )
        mappings[building.target_id] = mapping
    return mappings


def projection_arrival(times, projection, arcs):
    arrivals = []
    for (u, v, key), part in arcs:
        along = part["line"].project(projection)
        partial_time = part["seconds"] * along / part["length_m"]
        arrivals.append((times[u] + partial_time, u, v, key, along, partial_time, part))
        if part["length_m"] - along < 1e-8 and v in times:
            arrivals.append((times[v], v, v, key, 0.0, 0.0, part))
    return min(arrivals, key=lambda row: row[:4])


def approach_route(solution, running, mapping, coords, support):
    graph, data, _, _ = solution["motor"]
    run_graph, run_data, _, _ = running
    projection = mapping["projection"]
    delay = solution["delay"]
    adjusted_time, node, _, _, along, partial_time, partial = projection_arrival(
        solution["times"],
        projection,
        mapping["arcs"],
    )

    run_path = solution["paths"][node][1:]
    stop = run_path[0]
    _, before_stop, stop_key = solution["stops"][stop]
    finish = data[before_stop, stop, stop_key]
    motor_parts = [*node_path_parts(graph, data, solution["drive_paths"][before_stop]), finish]
    run_parts = node_path_parts(run_graph, run_data, run_path)
    if along > 1e-8:
        run_parts.append(
            {
                **partial,
                "line": substring(partial["line"], 0, along),
                "length_m": along,
                "seconds": partial_time,
            }
        )

    assert allowed_stop(finish)
    motor_line = make_line(motor_parts, coords[stop])
    run_line = make_line(run_parts, projection)
    assert shapely.get_point(motor_line, -1).distance(coords[stop]) < 2e-6
    assert (
        shapely.get_point(run_line, 0).distance(coords[stop])
        if run_parts
        else run_line.distance(coords[stop])
    ) < 2e-6
    assert (
        shapely.get_point(run_line, -1).distance(projection)
        if run_parts
        else run_line.distance(projection)
    ) < 2e-6
    assert support.covers(motor_line) and support.covers(run_line)
    motor_seconds = sum(part["seconds"] for part in motor_parts)
    run_seconds = sum(part["seconds"] for part in run_parts)
    assert abs(motor_seconds + delay + run_seconds - adjusted_time) < 1e-7
    for line, parts in ((motor_line, motor_parts), (run_line, run_parts)):
        assert math.isclose(line.length, sum(part["length_m"] for part in parts), abs_tol=2e-5)
    gap = mapping["to_gap_m"]
    terminal_seconds = gap * 3.6 / COMBINED["running"]["frontage_approach_speed_kmh"]
    result = dict(
        status="routed",
        seconds=adjusted_time + terminal_seconds,
        route_m=motor_line.length + run_line.length + gap,
        motor_seconds=motor_seconds,
        stop_seconds=delay,
        run_seconds=run_seconds + terminal_seconds,
        motor_m=motor_line.length,
        run_m=run_line.length + gap,
        frontage_approach_seconds=terminal_seconds,
        stop_node_id=stop,
        stop_road_link=finish["link"],
        stop_street_segment=finish["segment"],
        stop_wkt=coords[stop].wkt,
        segment_ids=ordered_ids(motor_parts + run_parts, "segment"),
        source_link_ids=ordered_ids(motor_parts + run_parts, "link"),
        motor_segment_ids=ordered_ids(motor_parts, "segment"),
        emergency_pedestrian_m=sum(
            part["length_m"] for part in motor_parts if part["emergency_pedestrian"]
        ),
        emergency_pedestrian_segment_ids=ordered_ids(
            [part for part in motor_parts if part["emergency_pedestrian"]], "segment"
        ),
        run_segment_ids=ordered_ids(run_parts, "segment"),
        run_narrow_m=sum(part["length_m"] for part in run_parts if part["width_m"] < 0.9 - 1e-8),
        run_width_proxy_min_m=min(
            (part["width_m"] for part in run_parts if not part["overlap_assumed"]), default=None
        ),
    )
    overlap_parts = [part for part in run_parts if part["overlap_assumed"]]
    result["run_overlap_assumed_m"] = sum(part["length_m"] for part in overlap_parts)
    result["run_overlap_source_links"] = ordered_ids(overlap_parts, "link")
    geom = MultiLineString([motor_line, run_line]) if run_parts else motor_line
    overlap = MultiLineString([part["line"] for part in overlap_parts]) if overlap_parts else None
    return result, (motor_line, run_line, geom, overlap)


def route_buildings(targets, solutions, running, mappings, coords, support):
    rows, geometries, origins = [], [], []
    for solution in solutions:
        station, anchor, mode = (solution[k] for k in ("station", "anchor", "mode"))
        origins.append(
            dict(
                facility_id=station.key,
                facility_name=station.name,
                mode=mode,
                from_road_link=anchor["link"],
                from_gap_m=anchor["gap_m"],
                geometry=anchor["road"],
                boundary_wkt=anchor["boundary"].wkt,
            )
        )
        for building in targets.itertuples():
            mapping = mappings[building.target_id]
            row = mapping_record(mapping)
            row.update(
                facility_id=station.key,
                facility_name=station.name,
                mode=mode,
                from_road_link=anchor["link"],
                from_gap_m=anchor["gap_m"],
            )
            if "reference_projection" in mapping:
                row["reference_road_seconds"] = projection_arrival(
                    solution["times"],
                    mapping["reference_projection"],
                    mapping["reference_arcs"],
                )[0]
            if station.building_id == building.target_id:
                row.update(
                    status="same_site",
                    seconds=0.0,
                    route_m=0.0,
                    motor_seconds=0.0,
                    stop_seconds=0.0,
                    run_seconds=0.0,
                    motor_m=0.0,
                    run_m=0.0,
                    frontage_approach_seconds=0.0,
                    segment_ids=[],
                    source_link_ids=[],
                    motor_segment_ids=[],
                    run_segment_ids=[],
                    emergency_pedestrian_m=0.0,
                    emergency_pedestrian_segment_ids=[],
                    run_narrow_m=0.0,
                    run_width_proxy_min_m=None,
                    run_overlap_assumed_m=0.0,
                    run_overlap_source_links=[],
                )
            elif mapping["arcs"] is None:
                row.update(
                    status="needs_frontage_review",
                    segment_ids=[],
                    source_link_ids=[],
                    motor_segment_ids=[],
                    run_segment_ids=[],
                    emergency_pedestrian_segment_ids=[],
                    run_overlap_source_links=[],
                )
            else:
                route, (motor_line, run_line, geometry, overlap) = approach_route(
                    solution,
                    running,
                    mapping,
                    coords,
                    support,
                )
                row.update(route)
                geometries.append(
                    dict(
                        facility_id=station.key,
                        mode=mode,
                        building_id=building.target_id,
                        motor=motor_line,
                        run=run_line,
                        geometry=geometry,
                        overlap=overlap,
                    )
                )
            rows.append(row)
    return rows, geometries, origins


def write_reference_lines(frame, solutions, running, mappings, coords, support, crs, out):
    pending = frame[frame.status.eq("needs_frontage_review")]
    if pending.empty:
        return
    by_origin = {(solution["station"].key, solution["mode"]): solution for solution in solutions}
    records = []
    for row in pending.itertuples():
        mapping = mappings[row.building_id]
        assert mapping["arcs"] is None
        endpoint = mapping["reference_projection"]
        route, (motor, run, geometry, overlap) = approach_route(
            by_origin[row.facility_id, row.mode],
            running,
            {"projection": endpoint, "arcs": mapping["reference_arcs"], "to_gap_m": 0.0},
            coords,
            support,
        )
        assert math.isclose(route["seconds"], row.reference_road_seconds, rel_tol=0.0, abs_tol=1e-7)
        assert math.isclose(
            mapping["reference_gap_m"], row.reference_gap_m, rel_tol=0.0, abs_tol=1e-7
        )
        assert mapping["reference_street_segment"] == row.reference_street_segment
        records.append(
            dict(
                building_id=row.building_id,
                facility_id=row.facility_id,
                mode=row.mode,
                seconds=route["seconds"],
                motor_seconds=route["motor_seconds"],
                stop_seconds=route["stop_seconds"],
                run_seconds=route["run_seconds"],
                stop_wkt=route["stop_wkt"],
                endpoint=endpoint,
                motor=motor,
                run=run,
                overlap=overlap,
                geometry=geometry,
            )
        )
    shapes = gpd.GeoDataFrame(records, geometry="geometry", crs=crs)
    for column in ("endpoint", "motor", "run", "overlap"):
        shapes[column] = gpd.GeoSeries(shapes[column], crs=crs)
    file = out / "reference-route-lines.parquet"
    temporary = file.with_suffix(".parquet.part")
    shapes.to_parquet(temporary, index=False)
    temporary.replace(file)
    print(f"Verified {len(shapes)} routes to road reference points.", flush=True)


def mapping_record(mapping):
    return {
        key: val
        for key, val in mapping.items()
        if key not in {"arcs", "projection", "reference_arcs", "reference_projection"}
    }


def csv_table(frame, path):
    for column in (
        "segment_ids",
        "source_link_ids",
        "motor_segment_ids",
        "run_segment_ids",
        "emergency_pedestrian_segment_ids",
        "run_overlap_source_links",
    ):
        if column in frame:
            frame = frame.assign(**{column: frame[column].map(json.dumps)})
    frame.to_csv(path, index=False, encoding="utf-8-sig")


def compare_stations(frame):
    order = ["seconds", "mode", "facility_id"]
    if "reference_road_seconds" in frame:
        order.insert(1, "reference_road_seconds")
    ordered = frame.sort_values(order)
    best_by_station = ordered.drop_duplicates(["facility_id", "building_id"])
    assert best_by_station.groupby("building_id").size().eq(2).all()
    columns = ["facility_id", "facility_name", "mode", "seconds", "minutes", "status"]
    if "reference_road_seconds" in frame:
        columns.append("reference_road_seconds")
    first = best_by_station.drop_duplicates("building_id").set_index("building_id")[columns]
    second = best_by_station[best_by_station.duplicated("building_id")].set_index("building_id")[
        columns
    ]
    comparison = first.join(second.add_prefix("other_"), validate="one_to_one")
    comparison["difference_seconds"] = comparison.other_seconds - comparison.seconds
    comparison["stations_tied"] = comparison.difference_seconds.le(1e-8)
    comparison = comparison.reset_index().sort_values("building_id")
    pd.testing.assert_series_equal(
        comparison.set_index("building_id").seconds, frame.groupby("building_id").seconds.min()
    )
    return comparison


def compare_emergency(frame, candidates, out, crs):
    baseline = pd.read_parquet(OUT / "routes.parquet")
    keys = ["facility_id", "mode", "building_id"]
    old = baseline.set_index(keys).sort_index()
    new = frame.set_index(keys).sort_index()
    assert new.index.equals(old.index)
    for column in ("from_road_link", "to_road_wkt", "to_gap_m"):
        pd.testing.assert_series_equal(new[column], old[column])
    savings = old.seconds - new.seconds
    assert savings.min() > -1e-8
    assert savings[new.index.get_level_values("mode") == "car_run"].abs().max() < 1e-8
    comparison = frame.set_index(keys)[["facility_name", "minutes", "emergency_pedestrian_m"]]
    comparison["baseline_minutes"] = baseline.set_index(keys).minutes
    comparison["saved_seconds"] = savings
    comparison.reset_index().to_csv(
        out / "baseline-comparison.csv", index=False, encoding="utf-8-sig"
    )
    gpd.GeoDataFrame(candidates, geometry="geometry", crs=crs).to_parquet(
        out / "emergency-street-pieces.parquet", index=False
    )
    return {
        "added_street_pieces": len(candidates),
        "added_street_segments": len({row["street_segment_id"] for row in candidates}),
    }


def road_building_overlaps(edges, policies, crs):
    footprints = gpd.read_parquet(BUILDINGS, columns=["id", "geometry"]).to_crs(crs)
    names = (
        gpd.read_parquet(ROAD_DIR / "street_segments.parquet", columns=["id", "name", "geometry"])
        .set_index("id")
        .name
    )
    conflicts = []
    for edge in edges:
        if edge["geometry"].geom_type != "LineString" or edge["building_clearance_m"] > 0:
            continue
        segment, source = policies[edge["physical_id"]]
        ground = any(
            access(tags, "foot", tags["highway"])
            and not is_bridge(tags.get("bridge"))
            and not is_bridge(tags.get("tunnel"))
            for tags, _ in source
        )
        if not ground:
            continue
        indices = footprints.sindex.query(edge["geometry"], predicate="intersects")
        hits = footprints.iloc[indices]
        overlap = edge["geometry"].intersection(hits.geometry.union_all())
        if overlap.length <= 1e-6:
            continue
        section = [part for part in shapely.get_parts(overlap) if part.geom_type == "LineString"]
        overlap = MultiLineString(section) if len(section) > 1 else section[0]
        conflicts.append(
            dict(
                street_segment_id=segment,
                street_name=names[segment],
                source_link_id=edge["physical_id"],
                piece_id=edge["id"],
                overlap_length_m=overlap.length,
                building_source_ids=sorted(hits.id.tolist()),
                geometry=overlap,
            )
        )
    return gpd.GeoDataFrame(conflicts, geometry="geometry", crs=crs)


def audit_running_continuity(edges, policies, raw_nodes, running, frame, out, crs):
    standard = prepare_graph(edges, policies, raw_nodes, "foot", COMBINED["running"])[1]
    narrow = running[1]
    assert standard.keys() <= narrow.keys()
    assert all(
        math.isclose(part["seconds"], narrow[key]["seconds"]) for key, part in standard.items()
    )
    new_pieces = {}
    for arc in sorted(narrow.keys() - standard.keys()):
        source, target, piece_id = arc
        part = narrow[arc]
        assert 0.50 - 1e-8 <= part["width_m"] < 0.90
        new_pieces.setdefault(
            piece_id,
            dict(
                piece_id=piece_id,
                from_node=source,
                to_node=target,
                street_segment_id=part["segment"],
                source_link_id=part["link"],
                highway=part["highway"],
                width_proxy_m=part["width_m"],
                length_m=part["length_m"],
                bridge=part["bridge"],
                tunnel=part["tunnel"],
                geometry=part["line"],
            ),
        )
    gpd.GeoDataFrame(list(new_pieces.values()), geometry="geometry", crs=crs).to_parquet(
        out / "narrow-running-pieces.parquet",
        index=False,
    )
    conflicts = road_building_overlaps(edges, policies, crs)
    conflicts.to_parquet(out / "road-building-overlaps.parquet", index=False)
    baseline_config, baseline_dir = combined_configuration(False, True)
    baseline_path = baseline_dir / "routes.parquet"
    keys = ["facility_id", "mode", "building_id"]
    baseline = pd.read_parquet(baseline_path).set_index(keys)
    columns = ["status", "seconds", "to_street_segment", "to_gap_m"]
    comparison = frame.set_index(keys)[[*columns, "run_narrow_m", "run_width_proxy_min_m"]]
    comparison = comparison.join(baseline[columns].add_prefix("baseline_"), validate="one_to_one")
    comparison["route_restored"] = comparison.seconds.notna() & comparison.baseline_seconds.isna()
    assert not (comparison.seconds.isna() & comparison.baseline_seconds.notna()).any()
    comparison.reset_index().to_csv(
        out / "connectivity-comparison.csv", index=False, encoding="utf-8-sig"
    )
    return {
        "baseline_scenario_id": baseline_config["scenario_id"],
        "baseline_routes_sha256": sha256(baseline_path),
        "retained_standard_running_arcs": len(standard),
        "added_directed_running_arcs": len(narrow) - len(standard),
        "added_running_pieces": len(new_pieces),
        "buildings_with_restored_route": int(
            comparison.groupby("building_id").route_restored.any().sum()
        ),
        "overlap_street_segments": conflicts.street_segment_id.nunique(),
        "overlap_street_pieces": len(conflicts),
    }


def main():
    parser = argparse.ArgumentParser()
    tasks = parser.add_mutually_exclusive_group()
    tasks.add_argument(
        "--compare-only",
        action="store_true",
        help="Compare stations using the saved route records.",
    )
    tasks.add_argument(
        "--reference-lines-only",
        action="store_true",
        help="Reconstruct reference linework and verify it against the saved times.",
    )
    scenarios = parser.add_mutually_exclusive_group()
    scenarios.add_argument("--emergency-pedestrian", action="store_true")
    scenarios.add_argument("--screen-frontage", action="store_true")
    scenarios.add_argument("--narrow-running", action="store_true")
    scenarios.add_argument("--osm-overlap", action="store_true")
    args = parser.parse_args()
    screen_frontage = args.screen_frontage or args.narrow_running or args.osm_overlap
    c, out = combined_configuration(
        args.emergency_pedestrian, screen_frontage, args.narrow_running, args.osm_overlap
    )
    if args.compare_only:
        csv_table(
            compare_stations(pd.read_parquet(out / "routes.parquet")),
            out / "fastest-two-stations.csv",
        )
        return
    if args.reference_lines_only and not screen_frontage:
        parser.error("--reference-lines-only requires a frontage screening scenario")
    (
        targets,
        stations,
        support,
        _,
        raw_nodes,
        policies,
        station_options,
        _,
        edges,
        coords,
        files,
    ) = load_model(c, CONFIG)
    running_params = c["running"]
    if args.osm_overlap:
        conflicts = road_building_overlaps(edges, policies, targets.crs)
        running_params = {
            **running_params,
            "overlap_links": set(conflicts.source_link_id),
            "overlap_running_speed_kmh": c["overlap_running_speed_kmh"],
        }
    running = prepare_graph(edges, policies, raw_nodes, "foot", running_params)
    solutions = []
    candidates = {}
    for mode in MOTORIZED:
        params = c["modes"][mode]
        if "emergency_pedestrian" in c and mode == "motorcycle":
            params = {**params, "emergency_pedestrian": c["emergency_pedestrian"]}
        motor = prepare_graph(edges, policies, raw_nodes, mode, params)
        for (_, _, key), part in motor[1].items():
            if part["emergency_pedestrian"]:
                candidates.setdefault(
                    key,
                    dict(
                        piece_id=key,
                        street_segment_id=part["segment"],
                        source_link_id=part["link"],
                        highway=part["highway"],
                        width_proxy_m=part["width_m"],
                        speed_kmh=part["kmh"],
                        geometry=part["line"],
                    ),
                )
        solutions.extend(solve(stations, station_options, mode, motor, running))
    mappings = map_buildings(
        targets, running, solutions, c["building_max_gap_m"] if screen_frontage else None
    )
    if args.reference_lines_only:
        frame = pd.read_parquet(out / "routes.parquet")
        write_reference_lines(
            frame, solutions, running, mappings, coords, support, targets.crs, out
        )
        return
    rows, geometries, origins = route_buildings(
        targets, solutions, running, mappings, coords, support
    )
    frame = pd.DataFrame(rows)
    assert len(frame) == len(targets) * len(stations) * len(MOTORIZED)
    assert not frame.duplicated(["facility_id", "mode", "building_id"]).any()
    assert frame.seconds.notna().equals(frame.status.isin(["routed", "same_site"]))
    timed = frame[frame.seconds.notna()]
    assert (
        timed.seconds - timed[["motor_seconds", "run_seconds", "stop_seconds"]].sum(axis=1)
    ).abs().max() < 1e-7
    frame["minutes"] = frame.seconds / 60
    best = frame.sort_values(["seconds", "mode"], na_position="last").drop_duplicates(
        ["facility_id", "building_id"]
    )
    best = best[
        [
            "facility_id",
            "facility_name",
            "building_id",
            "source_id",
            "status",
            "mode",
            "seconds",
            "minutes",
        ]
    ]
    summary = sections(pd.concat([frame, best.assign(mode="best")], ignore_index=True))

    out.mkdir(parents=True, exist_ok=True)
    extra = {}
    if args.emergency_pedestrian:
        extra = compare_emergency(frame, list(candidates.values()), out, targets.crs)
        files.update(emergency=EMERGENCY_CONFIG, comparison=OUT / "routes.parquet")
    if screen_frontage:
        write_reference_lines(
            frame, solutions, running, mappings, coords, support, targets.crs, out
        )
        gpd.GeoDataFrame(
            list(candidates.values()), geometry="geometry", crs=targets.crs
        ).to_parquet(
            out / "emergency-street-pieces.parquet",
            index=False,
        )
        files["emergency"] = EMERGENCY_CONFIG
        assert frame["reference_road_seconds"].notna().all()
        assert frame[frame.status.eq("routed")].frontage_flags.eq("").all()
        extra = dict(
            screened_frontages=sum(x["arcs"] is not None for x in mappings.values()),
            frontage_search_radius_m=c["building_max_gap_m"],
        )
    if args.narrow_running:
        files["narrow_running"] = NARROW_CONFIG
        extra.update(
            audit_running_continuity(edges, policies, raw_nodes, running, frame, out, targets.crs)
        )
    if args.osm_overlap:
        conflicts.to_parquet(out / "road-building-overlaps.parquet", index=False)
        files["osm_overlap"] = OSM_CONFIG
        standard = prepare_graph(edges, policies, raw_nodes, "foot", c["running"])[1]
        assert standard.keys() <= running[1].keys()
        assert all(
            math.isclose(part["seconds"], running[1][key]["seconds"])
            for key, part in standard.items()
        )
        added = [part for key, part in running[1].items() if key not in standard]
        assert all(
            part["overlap_assumed"] and part["link"] in running_params["overlap_links"]
            for part in added
        )
        extra.update(
            added_running_arcs=len(added),
            added_raw_links=len({part["link"] for part in added}),
            buildings_with_any_route_using_overlap=int(
                frame.loc[frame.run_overlap_assumed_m.gt(0), "building_id"].nunique()
            ),
            overlap_running_speed_kmh=c["overlap_running_speed_kmh"],
        )
    frame.to_parquet(out / "routes.parquet", index=False)
    csv_table(frame, out / "routes.csv")
    csv_table(best, out / "fastest-by-station.csv")
    csv_table(compare_stations(frame), out / "fastest-two-stations.csv")
    csv_table(summary, out / "summary.csv")
    csv_table(
        pd.DataFrame([mapping_record(row) for row in mappings.values()]), out / "nearest-street.csv"
    )
    gpd.GeoDataFrame(origins, geometry="geometry", crs=targets.crs).to_parquet(
        out / "origins.parquet", index=False
    )
    shapes = gpd.GeoDataFrame(geometries, geometry="geometry", crs=targets.crs)
    for column in ("motor", "run", "overlap"):
        shapes[column] = gpd.GeoSeries(shapes[column], crs=targets.crs)
    shapes.to_parquet(out / "route-lines.parquet", index=False)
    save_json(
        out / "validation.json",
        dict(
            scenario_id=c["scenario_id"],
            targets=len(targets),
            facilities=stations.key.tolist(),
            route_rows=len(frame),
            verified_route_geometries=len(shapes),
            minimum_distance_to_network_extent_m=shapes.distance(support.boundary).min(),
            graph_checks=[x["audit"] for x in solutions],
            parameters={key: c[key] for key in (*COMBINED, "emergency_pedestrian") if key in c},
            **extra,
            all_buildings_timed=bool(frame.seconds.notna().all()),
            mapped_buildings=len(mappings),
            building_connections_with_flags=sum(
                bool(x["frontage_flags"]) for x in mappings.values()
            ),
            inputs={
                str(path.relative_to(ROOT)): sha256(path)
                for path in [*files.values(), BASE_CONFIG, ROAD_DIR / "street_segments.parquet"]
            },
        ),
    )
    print(summary.to_string(index=False), flush=True)
    print(out, flush=True)


if __name__ == "__main__":
    main()
