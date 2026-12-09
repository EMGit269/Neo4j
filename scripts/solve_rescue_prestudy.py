"""Build exact-clearance multi-networks and exhaustively solve a bounded candidate set."""

import itertools
import json
import time

import geopandas as gpd
import networkx as nx
import numpy as np
import pandas as pd
import yaml
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points, substring, unary_union

from urban_fabric.rescue import (
    ROOT,
    Obstacles,
    distances,
    grid_detour,
    is_bridge,
    metric,
    network,
    save_json,
    split_streets,
)


def eligible_roads(roads, nodes):
    blocked_nodes = set(
        nodes.loc[
            nodes.access.fillna("").isin(["no", "private"])
            | nodes.foot.fillna("").isin(["no", "private"])
            | ~nodes.barrier.fillna("").isin(["", "kerb"]),
            "id",
        ]
    )
    reasons = []
    for row in roads.itertuples():
        reason = []
        if str(row.access) in {"no", "private"} or str(row.foot) in {"no", "private"}:
            reason.append("source_access_restriction")
        if not row.walk_filter_accepted:
            reason.append("outside_source_walk_filter")
        if row.highway == "steps":
            reason.append("steps_not_validated_in_2d")
        if is_bridge(row.tunnel):
            reason.append("tunnel_3d_not_validated")
        if row.u in blocked_nodes or row.v in blocked_nodes:
            reason.append("source_node_barrier_or_access")
        reasons.append(";".join(reason))
    result = roads.copy()
    result["exclusion_reason"] = reasons
    return result


def create_targets(buildings, roads, obstacles, c):
    targets, attachments = [], {}
    radius = max(c["envelopes_m"]) / 2 + c["safety_margin_m"]
    for row in buildings.itertuples():
        i = roads.sindex.nearest(row.geometry, return_all=True)[1]
        street = roads.iloc[i].sort_values("id").iloc[0]
        facade, roadpoint = nearest_points(row.geometry, street.geometry)
        gap = facade.distance(roadpoint)
        reason = ""
        if gap < c["target_standoff_m"]:
            targetpoint = roadpoint
            reason = "insufficient_standoff_or_source_conflict"
        else:
            q = c["target_standoff_m"] / gap
            targetpoint = Point(
                facade.x + (roadpoint.x - facade.x) * q, facade.y + (roadpoint.y - facade.y) * q
            )
        connector = LineString([targetpoint, roadpoint])
        clearance = min(
            obstacles.distance(obstacles.buildings, connector),
            obstacles.distance(obstacles.water, connector),
        )
        supported = street.geometry.buffer(c["street_support_halfwidth_m"]).covers(
            connector.buffer(radius)
        )
        if gap > c["target_max_road_distance_m"]:
            reason = "no_near_source_road"
        elif not supported:
            reason = reason or "outside_hypothetical_street_mask_unknown_courtyard_not_used"
        elif clearance < min(c["envelopes_m"]) / 2 + c["safety_margin_m"]:
            reason = reason or "known_obstacle_collision"
        aid = f"attach::{row.target_id}"
        attachments.setdefault(street.id, []).append((aid, street.geometry.project(roadpoint)))
        targets.append(
            dict(
                id=row.target_id,
                building_id=row.id,
                block_id=row.block_id,
                street_id=street.id,
                attach_id=aid,
                geometry=targetpoint,
                facade_point_wkt=facade.wkt,
                projection_point_wkt=roadpoint.wkt,
                source_gap_m=gap,
                connection_length_m=connector.length,
                clearance_m=clearance,
                connection_valid=not reason,
                reason=reason,
                connector=connector,
                evidence_status="hypothetical",
                target_semantics="fixed outdoor facade stand-off proxy; not entrance",
            )
        )
    return targets, attachments


def profiles(roads, buildings, c):
    rows = []
    for road in roads.itertuples():
        n = max(1, int(np.ceil(road.geometry.length / c["profile_spacing_m"])))
        for j in range(n):
            d = (j + 0.5) / n * road.geometry.length
            p = road.geometry.interpolate(d)
            a = road.geometry.interpolate(max(0, d - 0.2))
            b = road.geometry.interpolate(min(road.geometry.length, d + 0.2))
            dx, dy = b.x - a.x, b.y - a.y
            norm = np.hypot(dx, dy)
            if norm < 1e-8:
                continue
            hits = {}
            for side, sign in [("left", 1), ("right", -1)]:
                ray = LineString(
                    [
                        p,
                        Point(
                            p.x - sign * dy / norm * c["profile_half_length_m"],
                            p.y + sign * dx / norm * c["profile_half_length_m"],
                        ),
                    ]
                )
                candidates = buildings.iloc[buildings.sindex.query(ray, predicate="intersects")]
                if len(candidates):
                    ds = candidates.intersection(ray).distance(p)
                    ix = ds.idxmin()
                    hits[side + "_distance_m"] = float(ds.loc[ix])
                    hits[side + "_building_id"] = buildings.loc[ix, "id"]
                else:
                    hits[side + "_distance_m"] = None
                    hits[side + "_building_id"] = None
            both = hits["left_distance_m"] is not None and hits["right_distance_m"] is not None
            junction = len(roads.sindex.query(p, predicate="dwithin", distance=3)) > 1
            width = hits["left_distance_m"] + hits["right_distance_m"] if both else None
            rows.append(
                dict(
                    street_id=road.id,
                    sample=j,
                    chainage_m=d,
                    x=p.x,
                    y=p.y,
                    **hits,
                    facade_gap_m=width,
                    junction_conflict=junction,
                    quality=(
                        "source_conflict"
                        if both and width <= 0.01
                        else "junction_review"
                        if junction
                        else "two_sided"
                        if both
                        else "incomplete_no_infinite_width"
                    ),
                    evidence_status="geometry_derived",
                )
            )
    return pd.DataFrame(rows)


def create_facilities(roads, nodes, area, obstacles, c):
    used = set(roads.u) | set(roads.v)
    candidates = nodes[nodes.id.isin(used) & nodes.intersects(area.buffer(40))].sort_values("id")
    support = unary_union(list(roads.geometry)).buffer(c["street_support_halfwidth_m"])
    feasible = []
    for row in candidates.itertuples():
        pad = row.geometry.buffer(c["facility_pad_radius_m"])
        if obstacles.clear(row.geometry, c["facility_pad_radius_m"] + 0.1) and support.covers(pad):
            feasible.append(row)
    chosen = []
    while feasible and len(chosen) < c["facility_candidates"]:
        if not chosen:
            pick = 0
        else:
            pick = max(
                range(len(feasible)),
                key=lambda i: min(feasible[i].geometry.distance(x.geometry) for x in chosen),
            )
        chosen.append(feasible.pop(pick))
    return [
        dict(
            id=f"F{i + 1:02d}",
            node_id=row.id,
            geometry=row.geometry,
            pad_wkt=row.geometry.buffer(c["facility_pad_radius_m"]).wkt,
            pad_area_m2=row.geometry.buffer(c["facility_pad_radius_m"]).area,
            connection_wkt=LineString([row.geometry, row.geometry]).wkt,
            evidence_status="hypothetical",
            site_permission="unknown",
            vehicle_access="unknown",
            implementation="Temporary geometric operation pad; not a verified fire or 120 station",
        )
        for i, row in enumerate(chosen)
    ]


def create_actions(roads, edges, coords, obstacles, c, area):
    actions, rejected = [], []
    radius = min(c["envelopes_m"]) / 2 + c["safety_margin_m"]
    local = roads[roads.intersects(area.buffer(20))]
    support = unary_union(list(local.geometry)).buffer(c["street_support_halfwidth_m"] - radius)
    for street in local.sort_values("id").itertuples():
        if is_bridge(street.bridge):
            continue  # No speculative bridge widening or new river crossing.
        parts = [
            e for e in edges if e["physical_id"] == street.id and not e["id"].startswith("alias")
        ]
        flags = [
            e["building_clearance_m"] < radius or e["water_clearance_m"] < radius for e in parts
        ]
        groups = []
        for j, bad in enumerate(flags):
            if bad and (j == 0 or not flags[j - 1]):
                groups.append([j, j])
            elif bad:
                groups[-1][1] = j
        for start, end in groups:
            # Expand to clear source-network attachment points on either side.
            if start == 0 or end == len(parts) - 1:
                rejected.append(
                    dict(
                        street_id=street.id,
                        reason="collision_at_source_endpoint_no_clear_anchor",
                        blocked_part_ids=[e["id"] for e in parts[start : end + 1]],
                        source_geometry_wkt=street.geometry.wkt,
                    )
                )
                continue
            u, v = parts[start - 1]["u"], parts[end + 1]["v"]
            a = street.geometry.project(coords[u])
            b = street.geometry.project(coords[v])
            before = substring(street.geometry, min(a, b), max(a, b))
            if before.length > c["action_max_length_m"]:
                rejected.append(
                    dict(
                        street_id=street.id,
                        reason="over_length_limit",
                        length_m=before.length,
                        before_wkt=before.wkt,
                    )
                )
                continue
            detour = grid_detour(
                before, obstacles, radius, c["action_grid_m"], c["action_local_buffer_m"], support
            )
            if detour is None:
                rejected.append(
                    dict(
                        street_id=street.id,
                        reason="no_collision_free_local_detour",
                        before_wkt=before.wkt,
                    )
                )
                continue
            if Point(detour.coords[0]).distance(coords[u]) > 0.01:
                detour = LineString(list(reversed(detour.coords)))
            clearance = min(
                obstacles.distance(obstacles.buildings, detour),
                obstacles.distance(obstacles.water, detour),
            )
            corridor = detour.buffer(radius)
            assert obstacles.clear(detour, radius)
            actions.append(
                dict(
                    id=f"A{len(actions) + 1:02d}",
                    u=u,
                    v=v,
                    physical_ids=[street.id],
                    street_id=street.id,
                    before_wkt=before.wkt,
                    geometry=detour,
                    corridor_wkt=corridor.wkt,
                    area_m2=corridor.area,
                    length_m=detour.length,
                    before_length_m=before.length,
                    clearance_m=clearance,
                    design_diameter_m=min(c["envelopes_m"]),
                    evidence_status="hypothetical",
                    depends_on=[],
                    mutually_exclusive=[],
                    implementation_conditions=(
                        "Survey walls, road edge, ownership, heritage and operational width "
                        "before any intervention; no building removal"
                    ),
                    action_type="local_street_alignment_hypothesis",
                )
            )
            print(
                f"Action {actions[-1]['id']} {detour.length:.1f}m / clearance {clearance:.2f}m",
                flush=True,
            )
            if len(actions) >= c["action_candidates"]:
                return actions, rejected
    return actions, rejected


def enumerate_plans(edges, targets, facilities, actions, c, *, profiles_override=None):
    target_ids = [t["id"] for t in targets]
    profiles_ = profiles_override or c["service_profiles"]
    rows = []
    subsets = [
        combo
        for k in range(c["max_actions"] + 1)
        for combo in itertools.combinations([a["id"] for a in actions], k)
    ]
    action_dict = {a["id"]: a for a in actions}
    graphs_computed = 0
    for selected in subsets:
        length = sum(action_dict[x]["length_m"] for x in selected)
        area = sum(
            action_dict[x]["area_m2"] for x in selected
        )  # Separate action footprints, no double-count discount.
        ds = {}
        for role, profile in profiles_.items():
            g = network(
                edges, profile["diameter_m"], c["safety_margin_m"], targets, actions, selected
            )
            ds[role] = {f["id"]: distances(g, f["node_id"], target_ids) for f in facilities}
            graphs_computed += 1
        for f, m in itertools.permutations(facilities, 2):
            if f["geometry"].distance(m["geometry"]) < 2 * c["facility_pad_radius_m"]:
                continue
            df, dm = ds["F"][f["id"]], ds["M"][m["id"]]
            nf, nm = np.isfinite(df).sum(), np.isfinite(dm).sum()
            total = float(df[np.isfinite(df)].sum() + dm[np.isfinite(dm)].sum())
            rows.append(
                dict(
                    action_ids="|".join(selected),
                    F=f["id"],
                    M=m["id"],
                    F_reachable=int(nf),
                    M_reachable=int(nm),
                    min_reachable=int(min(nf, nm)),
                    total_reachable=int(nf + nm),
                    length_m=length,
                    area_m2=area,
                    distance_sum_m=total,
                    facility_count=2,
                    score=[
                        int(min(nf, nm)),
                        int(nf + nm),
                        -round(length * 1000),
                        -round(total * 1000),
                    ],
                )
            )
    return rows, graphs_computed


def choose(rows, budget, fixed=None, no_actions=False, strict=False):
    eligible = [
        r
        for r in rows
        if r["length_m"] <= budget["length_m"] + 1e-8
        and r["area_m2"] <= budget["area_m2"] + 1e-8
        and (not fixed or (r["F"], r["M"]) == fixed)
        and (not no_actions or not r["action_ids"])
        and (not strict or not r["action_ids"])
    ]
    if not eligible:
        return None
    return max(eligible, key=lambda r: (r["score"], r["F"], r["M"], r["action_ids"]))


def main():
    started = time.perf_counter()
    c = yaml.safe_load((ROOT / "configs/pingjiang-rescue-prestudy.yaml").read_text())
    out = ROOT / "data/suzhou_old_city/rescue_prestudy" / c["scenario_id"]
    b = gpd.read_parquet(out / "buildings.parquet")
    roads = gpd.read_parquet(out / "roads.parquet")
    nodes = gpd.read_parquet(out / "nodes.parquet")
    allb = gpd.read_parquet(ROOT / "data/suzhou_old_city/repaired/buildings.parquet")
    water = gpd.read_parquet(
        ROOT / "data/suzhou_old_city/georeferenced/reference_osm_water.parquet"
    )
    area = gpd.read_parquet(out / "areas.parquet").set_index("id").loc["selection"].geometry
    obs = Obstacles(allb.geometry, water.geometry)
    inventory = eligible_roads(roads, nodes)
    inventory.to_parquet(out / "routing_inventory.parquet")
    eligible = inventory[inventory.exclusion_reason == ""].copy()
    targets, attachments = create_targets(b, eligible, obs, c)
    edges, coords = split_streets(eligible, attachments, obs, c["edge_spacing_m"])
    # Explicit source node barriers cannot be bypassed by off-centre proposals.
    print(
        f"{len(edges)} calculation edges; "
        f"{sum(t['connection_valid'] for t in targets)}/{len(targets)} "
        f"fixed target connections valid",
        flush=True,
    )
    facilities = create_facilities(eligible, nodes, area, obs, c)
    assert len(facilities) >= 2
    profiles(inventory[inventory.intersects(area)], allb, c).to_csv(
        out / "profiles.csv", index=False
    )
    actions, rejected = create_actions(eligible, edges, coords, obs, c, area)
    for name, records in [("targets", targets), ("facilities", facilities), ("actions", actions)]:
        serial = []
        for rec in records:
            serial.append({k: (v.wkt if hasattr(v, "wkt") else v) for k, v in rec.items()})
        save_json(out / f"{name}.json", serial)
        frame = [{k: v for k, v in rec.items() if k != "connector"} for rec in records]
        if frame:
            gpd.GeoDataFrame(frame, geometry="geometry", crs=b.crs).to_parquet(
                out / f"{name}.parquet"
            )
    save_json(out / "action_rejections.json", rejected)
    gpd.GeoDataFrame(edges, geometry="geometry", crs=b.crs).to_parquet(
        out / "calculation_edges.parquet"
    )
    save_json(out / "node_coordinates.json", {k: list(v.coords[0]) for k, v in coords.items()})
    print(
        f"Complete enumeration: {len(facilities)} sites, {len(actions)} actions, "
        f"at most {c['max_actions']} actions per plan",
        flush=True,
    )
    rows, n_graphs = enumerate_plans(edges, targets, facilities, actions, c)
    pd.DataFrame([{k: v for k, v in r.items() if k != "score"} for r in rows]).to_csv(
        out / "complete_enumeration.csv", index=False
    )
    reference = (facilities[0]["id"], facilities[1]["id"])
    plans = []
    for credibility in ["source_supported_only", "hypothetical_local_adjustments"]:
        for index, budget in enumerate(c["resource_budgets"]):
            for label in ["R", "S1", "S2", "S3"]:
                row = choose(
                    rows,
                    budget,
                    fixed=reference if label in {"R", "S2"} else None,
                    no_actions=label in {"R", "S1"},
                    strict=credibility == "source_supported_only",
                )
                if row:
                    plans.append(
                        dict(
                            **row,
                            plan_id=f"{credibility}::B{index}::{label}",
                            scheme=label,
                            credibility=credibility,
                            budget_index=index,
                            budget=budget,
                            status="exhaustive_optimum_within_candidate_set"
                            if label != "R"
                            else "fixed_hypothetical_reference",
                            evidence_status="hypothetical",
                        )
                    )
    save_json(out / "plans.json", plans)
    nominal = [
        p
        for p in plans
        if p["credibility"] == "hypothetical_local_adjustments"
        and p["budget_index"] == len(c["resource_budgets"]) - 1
    ]
    evaluation = []
    path_rows = []
    distance_records = []
    for plan in plans:
        selected = plan["action_ids"].split("|") if plan["action_ids"] else []
        for role, profile in c["service_profiles"].items():
            graph = network(
                edges, profile["diameter_m"], c["safety_margin_m"], targets, actions, selected
            )
            facility = next(f for f in facilities if f["id"] == plan[role])
            d = distances(graph, facility["node_id"], [t["id"] for t in targets])
            evaluation.append(
                dict(
                    plan_id=plan["plan_id"],
                    scheme=plan["scheme"],
                    role=role,
                    **metric(d),
                    diameter_m=profile["diameter_m"],
                    budget_index=plan["budget_index"],
                    credibility=plan["credibility"],
                    actual_length_m=plan["length_m"],
                    actual_area_m2=plan["area_m2"],
                    facility_count=2,
                )
            )
            if plan in nominal:
                lengths, paths = (
                    nx.single_source_dijkstra(graph, facility["node_id"], weight="length_m")
                    if facility["node_id"] in graph
                    else ({}, {})
                )
                for target in targets:
                    distance_records.append(
                        dict(
                            scheme=plan["scheme"],
                            role=role,
                            target_id=target["id"],
                            building_id=target["building_id"],
                            distance_m=lengths.get(target["id"]),
                            reachable=target["id"] in paths,
                        )
                    )
                    if target["id"] not in paths:
                        continue
                    route = paths[target["id"]]
                    segments = []
                    ids = []
                    physical = []
                    for u, v in zip(route[:-1], route[1:]):
                        key, a = min(graph[u][v].items(), key=lambda kv: (kv[1]["length_m"], kv[0]))
                        if a["geometry"].geom_type == "LineString" and a["geometry"].length > 1e-8:
                            segments.append(a["geometry"])
                        ids.append(key)
                        physical.extend(a["physical_ids"])
                    if segments:
                        path_rows.append(
                            dict(
                                scheme=plan["scheme"],
                                role=role,
                                target_id=target["id"],
                                facility_id=facility["id"],
                                length_m=lengths[target["id"]],
                                edge_ids=ids,
                                physical_ids=sorted(set(physical)),
                                geometry=unary_union(segments),
                                evidence_status="hypothetical",
                            )
                        )
    pd.DataFrame(evaluation).to_csv(out / "metrics.csv", index=False)
    pd.DataFrame(distance_records).to_csv(out / "target_distances.csv", index=False)
    if path_rows:
        gpd.GeoDataFrame(path_rows, geometry="geometry", crs=b.crs).to_parquet(
            out / "paths.parquet"
        )
    # Geometry-only S0: no fabricated existing facility coverage.
    geom_sensitivity = []
    for diameter in c["envelopes_m"]:
        g = network(edges, diameter, c["safety_margin_m"], targets)
        geom_sensitivity.append(
            dict(
                diameter_m=diameter,
                nodes=g.number_of_nodes(),
                edges=g.number_of_edges(),
                connected_components=nx.number_connected_components(g),
                attached_targets=sum(t["id"] in g for t in targets),
                actual_service_rate=None,
            )
        )
    save_json(out / "S0_geometry.json", geom_sensitivity)
    # Every relevant physical segment is removed together, including detour edges along it.
    failures = []
    physical_set = set(eligible.loc[eligible.intersects(area.buffer(40)), "id"])
    for row in path_rows:
        physical_set.update(row["physical_ids"])
    physical = sorted(physical_set)
    for plan in nominal:
        selected = plan["action_ids"].split("|") if plan["action_ids"] else []
        for role, profile in c["service_profiles"].items():
            facility = next(f for f in facilities if f["id"] == plan[role])
            baseline_graph = network(
                edges, profile["diameter_m"], c["safety_margin_m"], targets, actions, selected
            )
            baseline = distances(baseline_graph, facility["node_id"], [t["id"] for t in targets])
            for failed in physical:
                g = network(
                    edges,
                    profile["diameter_m"],
                    c["safety_margin_m"],
                    targets,
                    actions,
                    selected,
                    failed=failed,
                )
                d = distances(g, facility["node_id"], [t["id"] for t in targets])
                lost = [targets[i] for i in np.flatnonzero(np.isfinite(baseline) & ~np.isfinite(d))]
                both = np.isfinite(baseline) & np.isfinite(d)
                longer = [
                    targets[i]["id"]
                    for i in np.flatnonzero(
                        both & (np.where(both, d, 0) > np.where(both, baseline, 0) + 1e-6)
                    )
                ]
                failures.append(
                    dict(
                        scheme=plan["scheme"],
                        role=role,
                        failed_physical_id=failed,
                        **metric(d),
                        lost_target_ids_json=json.dumps([t["id"] for t in lost]),
                        lost_building_ids_json=json.dumps([t["building_id"] for t in lost]),
                        longer_path_target_ids_json=json.dumps(longer),
                        evidence_status="hypothetical",
                    )
                )
    pd.DataFrame(failures).to_csv(out / "physical_failures.csv", index=False)
    # Minimum service sweeps keep the two roles explicit; no claim of an assumed synergy.
    constraints = []
    for minimum_f, minimum_m in itertools.product([0, 10, 20, 40, 80, 120], repeat=2):
        feasible = [
            r for r in rows if r["F_reachable"] >= minimum_f and r["M_reachable"] >= minimum_m
        ]
        best = choose(feasible, c["resource_budgets"][-1])
        constraints.append(
            dict(
                minimum_F=minimum_f,
                minimum_M=minimum_m,
                status="optimal" if best else "infeasible",
                plan=best,
            )
        )
    save_json(out / "minimum_service_sweep.json", constraints)
    # Exhaustive evaluation is the optimizer and its proof domain, not CP-SAT.
    save_json(
        out / "solver.json",
        dict(
            algorithm="complete_enumeration_network_recomputation",
            ortools_used=False,
            reason="Small bounded problem directly enumerated; no OR-Tools dependency required",
            domain_plans=len(rows),
            networks_recomputed=n_graphs,
            facility_candidates=len(facilities),
            action_candidates=len(actions),
            max_actions=c["max_actions"],
            reference_sites=reference,
            integer_tie_precision_m=0.001,
            objective=[
                "maximize min(F_reachable,M_reachable)",
                "maximize F_reachable+M_reachable",
                "minimize action length at 1mm tie precision",
                "minimize sum of finite approach distances at 1mm tie precision",
            ],
            unreachability_rule=(
                "All 166 targets kept; distance minimization only after role coverage objectives"
            ),
            geometry_time_s=time.perf_counter() - started,
            optimality_scope=(
                "Only declared candidate set and action-count/resource bounds; "
                "no global urban-design optimum"
            ),
        ),
    )
    print(
        pd.DataFrame(evaluation)
        .query("credibility=='hypothetical_local_adjustments' and budget_index==3")[
            ["scheme", "role", "reachable", "median_m", "p90_m", "actual_length_m"]
        ]
        .to_string(index=False),
        flush=True,
    )
    print(f"Done in {time.perf_counter() - started:.1f}s", flush=True)


if __name__ == "__main__":
    main()
