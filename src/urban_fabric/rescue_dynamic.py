"""Real-source geometry evaluator for bounded, hypothetical footprint alterations."""

import json

import geopandas as gpd
import networkx as nx
import numpy as np
from shapely import distance, wkt
from shapely.geometry import mapping
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .rescue import ROOT, distances, metric, network
from .rescue_search import state_key


def nearest_distances(geometries, obstacles):
    result = np.full(len(geometries), np.inf)
    if not len(obstacles):
        return result
    index, ds = STRtree(obstacles).query_nearest(
        geometries, return_distance=True, all_matches=False
    )
    result[index[0]] = ds
    return result


def finite_geometry(geometry, origin, precision=3):
    """Display coordinates only; scientific calculations use unrounded source geometry."""

    def visit(value):
        if len(value) > 0 and isinstance(value[0], (int, float)):
            return [round(value[0] - origin[0], precision), round(value[1] - origin[1], precision)]
        return [visit(x) for x in value]

    data = mapping(geometry)
    return dict(type=data["type"], coordinates=visit(data["coordinates"]))


def prepare_candidates(buildings, roads, config):
    groups = []
    audit = []
    for building in buildings.sort_values("id").itertuples():
        local = roads.iloc[
            roads.sindex.query(
                building.geometry, predicate="dwithin", distance=max(config["setback_clearance_m"])
            )
        ]
        local = local[~local.bridge.fillna("").isin(["yes", "True", "true", "1"])]
        if not len(local):
            continue
        centreline = unary_union(list(local.geometry))
        variants = []
        reason = ""
        for option, radius in enumerate(config["setback_clearance_m"], 1):
            after = building.geometry.difference(centreline.buffer(radius))
            removed = building.geometry.difference(after)
            if (
                after.is_empty
                or after.geom_type != "Polygon"
                or not after.is_valid
                or removed.area < config["minimum_removed_area_m2"]
                or removed.area > config["maximum_removed_area_m2_per_building"]
                or removed.area / building.geometry.area > config["maximum_removed_fraction"]
            ):
                reason = "both_options_must_retain_one_valid_polygon_and_meet_area_bounds"
                break
            variants.append(
                dict(
                    option=option,
                    clearance_radius_m=radius,
                    after_wkt=after.wkt,
                    removed_wkt=removed.wkt,
                    removed_area_m2=removed.area,
                    retained_area_m2=after.area,
                    retained_fraction=after.area / building.geometry.area,
                    geometry_hash_basis=(
                        "exact source projection; no geometry rounding in evaluation"
                    ),
                )
            )
        audit.append(
            dict(
                building_id=building.id,
                target_id=building.target_id,
                reason=reason
                or (
                    "selected" if len(groups) < config["candidate_buildings"] else "candidate_limit"
                ),
            )
        )
        if reason or len(groups) >= config["candidate_buildings"]:
            continue
        gid = f"B{len(groups) + 1:02d}"
        for variant in variants:
            variant["id"] = gid + "." + str(variant["option"])
        groups.append(
            dict(
                id=gid,
                building_id=building.id,
                target_id=building.target_id,
                source_footprint_review=bool(building.footprint_requires_review),
                source_footprint_wkt=building.geometry.wkt,
                source_height_m=float(building.height_extent_m),
                source_street_ids=sorted(local.id),
                street_names=sorted(set(local.name.dropna())),
                variants=variants,
                evidence_status="hypothetical",
                heritage_status="unknown",
                legal_alterability="unknown",
                structural_feasibility="unknown",
                operation="road_adjacent_setback_or_corner_cut",
                whole_building_deletion=False,
            )
        )
    return groups, audit


class DynamicGeometry:
    def __init__(self, config):
        self.config = config
        self.base = ROOT / "data/suzhou_old_city/rescue_prestudy" / config["base_scenario_id"]
        self.buildings = gpd.read_parquet(self.base / "buildings.parquet")
        self.all_buildings = gpd.read_parquet(
            ROOT / "data/suzhou_old_city/repaired/buildings.parquet"
        )
        self.roads = gpd.read_parquet(self.base / "routing_inventory.parquet")
        self.roads = self.roads[self.roads.exclusion_reason == ""].copy()
        self.water = gpd.read_parquet(self.base / "water.parquet")
        self.edges = gpd.read_parquet(self.base / "calculation_edges.parquet").to_dict("records")
        self.targets = json.loads((self.base / "targets.json").read_text())
        for target in self.targets:
            target["geometry"] = wkt.loads(target["geometry"])
            target["connector"] = wkt.loads(target["connector"])
        self.facilities = gpd.read_parquet(self.base / "facilities.parquet").set_index("id")
        self.area = (
            gpd.read_parquet(self.base / "areas.parquet").set_index("id").loc["selection"].geometry
        )
        self.groups, self.candidate_audit = prepare_candidates(self.buildings, self.roads, config)
        if len(self.groups) != config["candidate_buildings"]:
            raise ValueError(
                f"Expected {config['candidate_buildings']} candidate buildings, "
                f"found {len(self.groups)}"
            )
        self.n = len(self.groups)
        self.cache = {}
        self.graph_recomputations = 0
        self.transition_cache = {}
        self.edge_geometries = np.array([e["geometry"] for e in self.edges], dtype=object)
        self.target_geometries = np.array(
            [
                t["connector"] if t["connector"].length > 1e-8 else t["geometry"]
                for t in self.targets
            ],
            dtype=object,
        )
        all_test_geometries = np.concatenate([self.edge_geometries, self.target_geometries])
        group_ids = {g["building_id"] for g in self.groups}
        static = np.array(
            self.all_buildings.loc[~self.all_buildings.id.isin(group_ids), "geometry"], dtype=object
        )
        self.static_distances = nearest_distances(all_test_geometries, static)
        self.water_distances = nearest_distances(
            all_test_geometries, np.array(self.water.geometry, dtype=object)
        )
        self.group_distances = []
        self.target_standoff = np.zeros((self.n, 3, len(self.targets)))
        source_index = self.all_buildings.set_index("id")
        self.own_facade_distances = np.array(
            [
                t["geometry"].distance(source_index.loc[t["building_id"]].geometry)
                for t in self.targets
            ]
        )
        for group_index, group in enumerate(self.groups):
            geometries = [wkt.loads(group["source_footprint_wkt"])] + [
                wkt.loads(v["after_wkt"]) for v in group["variants"]
            ]
            self.group_distances.append(
                [distance(all_test_geometries, geom) for geom in geometries]
            )
            for option, geom in enumerate(geometries):
                target_index = next(
                    i
                    for i, t in enumerate(self.targets)
                    if t["building_id"] == group["building_id"]
                )
                self.target_standoff[group_index, option, target_index] = self.targets[
                    target_index
                ]["geometry"].distance(geom)
        road_index = self.roads.set_index("id")
        support = []
        for t in self.targets:
            road = road_index.loc[t["street_id"]].geometry
            support.append(
                t["source_gap_m"] <= 25
                and road.buffer(4).covers(self.target_geometries[len(support)].buffer(1.1))
            )
        self.fixed_target_support = np.array(support)
        self.target_ids = [t["id"] for t in self.targets]
        self.zero = (0,) * self.n

    def removed_area(self, state):
        return sum(
            self.groups[i]["variants"][v - 1]["removed_area_m2"] for i, v in enumerate(state) if v
        )

    def feasible(self, state):
        return (
            len(state) == self.n
            and all(v in [0, 1, 2] for v in state)
            and sum(bool(v) for v in state) <= self.config["maximum_changed_buildings"]
            and self.removed_area(state) <= self.config["maximum_total_removed_area_m2"] + 1e-8
        )

    def geometries(self, state):
        changes = {
            g["building_id"]: wkt.loads(g["variants"][state[i] - 1]["after_wkt"])
            for i, g in enumerate(self.groups)
            if state[i]
        }
        return [changes.get(row.id, row.geometry) for row in self.all_buildings.itertuples()]

    def clearance(self, state):
        values = self.static_distances.copy()
        for i, v in enumerate(state):
            values = np.minimum(values, self.group_distances[i][v])
        return values

    def graph(self, state, role, failed=()):
        values = self.clearance(state)
        count = len(self.edges)
        edges = []
        for i, edge in enumerate(self.edges):
            if any(p in failed for p in edge["physical_ids"]):
                continue
            edges.append(
                {
                    **edge,
                    "building_clearance_m": float(values[i]),
                    "water_clearance_m": float(self.water_distances[i]),
                }
            )
        targets = []
        radius = self.config["service_profiles"][role] / 2 + self.config["safety_margin_m"]
        own_distances = self.own_facade_distances.copy()
        for group_index, group in enumerate(self.groups):
            i = next(
                i for i, t in enumerate(self.targets) if t["building_id"] == group["building_id"]
            )
            own_distances[i] = self.target_standoff[group_index, state[group_index], i]
        for i, t in enumerate(self.targets):
            if t["street_id"] in failed:
                continue
            clearance = min(values[count + i], self.water_distances[count + i])
            targets.append(
                {
                    **t,
                    "clearance_m": float(clearance),
                    "connection_valid": bool(
                        self.fixed_target_support[i]
                        and clearance + 1e-8 >= radius
                        and own_distances[i] + 1e-6 >= 1.2
                    ),
                }
            )
        self.graph_recomputations += 1
        return network(
            edges, self.config["service_profiles"][role], self.config["safety_margin_m"], targets
        )

    def evaluate(self, state):
        state = tuple(state)
        if state in self.cache:
            return self.cache[state]
        if not self.feasible(state):
            raise ValueError("Infeasible morphology state")
        record = dict(
            id=state_key(state),
            choices=list(state),
            removed_area_m2=self.removed_area(state),
            area_cm2=round(self.removed_area(state) * 10000),
            changed_buildings=sum(bool(v) for v in state),
            evidence_status="hypothetical",
            target_count=166,
        )
        capsum = 0
        for role in ["F", "M"]:
            graph = self.graph(state, role)
            source = self.facilities.loc[self.config["fixed_facilities"][role]].node_id
            ds = distances(graph, source, self.target_ids)
            record.update({role + "_" + k: v for k, v in metric(ds).items()})
            record[role + "_reachable_ids"] = [
                self.target_ids[i] for i in np.flatnonzero(np.isfinite(ds))
            ]
            record[role + "_distances_m"] = [float(x) if np.isfinite(x) else None for x in ds]
            capsum += np.minimum(ds, self.config["distance_penalty_cap_m"]).sum()
            record[role + "_components"] = nx.number_connected_components(graph)
        record["capped_distance_mm"] = round(capsum * 1000)
        record["minimum_reachable"] = min(record["F_reachable"], record["M_reachable"])
        self.cache[state] = record
        return record

    def construction(self, state, action):
        key = (state, action)
        if key in self.transition_cache:
            return self.transition_cache[key]
        if action is None:
            r = self.evaluate(state)
            result = dict(
                F_reachable=r["F_reachable"],
                M_reachable=r["M_reachable"],
                minimum_reachable=r["minimum_reachable"],
                closed_physical_ids=[],
                hypothesis="idle_stage_no_new_closure",
            )
        else:
            i = int(action[1:3]) - 1
            closed = self.groups[i]["source_street_ids"]
            result = dict(
                closed_physical_ids=closed,
                hypothesis="entire_affected_source_street_closed_before_edit_is_completed",
            )
            for role in ["F", "M"]:
                graph = self.graph(state, role, closed)
                ds = distances(
                    graph,
                    self.facilities.loc[self.config["fixed_facilities"][role]].node_id,
                    self.target_ids,
                )
                result[role + "_reachable"] = int(np.isfinite(ds).sum())
            result["minimum_reachable"] = min(result["F_reachable"], result["M_reachable"])
        self.transition_cache[key] = result
        return result

    def routes(self, state, origin, failed=()):
        result = {}
        for role in ["F", "M"]:
            graph = self.graph(state, role, failed)
            source = self.facilities.loc[self.config["fixed_facilities"][role]].node_id
            _, paths = (
                nx.single_source_dijkstra(graph, source, weight="length_m")
                if source in graph
                else ({}, {})
            )
            used = {}
            for tid in self.target_ids:
                trail = paths.get(tid, [])
                for u, v in zip(trail[:-1], trail[1:]):
                    key, edge = min(graph[u][v].items(), key=lambda x: (x[1]["length_m"], x[0]))
                    if edge["geometry"].length > 1e-8:
                        used[key] = edge["geometry"]
            geom = unary_union(list(used.values())).simplify(0.025)
            result[role] = finite_geometry(geom, origin) if not geom.is_empty else None
        return result
