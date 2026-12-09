"""Risk-focused geometry and multi-edge tests for the rescue experiment."""

import geopandas as gpd
import networkx as nx
import numpy as np
from shapely.geometry import LineString, Point, box

from urban_fabric.rescue import (
    Obstacles,
    distances,
    grid_detour,
    network,
    physical_failure,
    split_streets,
)


def edge(id_, u, v, geom, obs, physical="street", bridge=False):
    return dict(
        id=id_,
        u=u,
        v=v,
        geometry=geom,
        physical_id=physical,
        physical_ids=[physical],
        length_m=geom.length,
        building_clearance_m=obs.distance(obs.buildings, geom),
        water_clearance_m=obs.distance(obs.water, geom),
        bridge=bridge,
    )


def test_straight_passes_and_narrow_gap_fails():
    obs = Obstacles([box(-1, 1, 11, 2), box(-1, -2, 11, -1)], [])
    e = edge("e", "a", "b", LineString([(0, 0), (10, 0)]), obs)
    assert network([e], 1.5, 0.1).number_of_edges() == 1
    assert network([e], 2, 0.1).number_of_edges() == 0


def test_bridge_water_exception_does_not_remove_buildings():
    water = [box(4, -4, 6, 4)]
    obs = Obstacles([], water)
    e = edge("bridge", "a", "b", LineString([(0, 0), (10, 0)]), obs, bridge=True)
    assert network([e], 1, 0.1).number_of_edges() == 1
    e["bridge"] = False
    assert network([e], 1, 0.1).number_of_edges() == 0
    obs = Obstacles([box(4, -1, 6, 1)], water)
    assert (
        network(
            [edge("bridge", "a", "b", e["geometry"], obs, bridge=True)], 1, 0.1
        ).number_of_edges()
        == 0
    )


def test_parallel_edges_and_all_splits_close_by_physical_id():
    g = nx.MultiGraph()
    g.add_edge("a", "b", key="p1", length_m=2, physical_ids=["P"])
    g.add_edge("b", "c", key="p2", length_m=2, physical_ids=["P"])
    g.add_edge("a", "b", key="q", length_m=3, physical_ids=["Q"])
    h = physical_failure(g, "P")
    assert h.number_of_edges() == 1
    assert list(h["a"]["b"]) == ["q"]
    assert np.isinf(distances(h, "a", ["c"])[0])


def test_xy_crossing_is_not_connected_without_osm_node():
    obs = Obstacles([], [])
    rows = [
        dict(id="x", u="a", v="b", bridge=None, geometry=LineString([(-3, 0), (3, 0)])),
        dict(id="y", u="c", v="d", bridge=None, geometry=LineString([(0, -3), (0, 3)])),
    ]
    edges, _ = split_streets(gpd.GeoDataFrame(rows, crs=3857), {}, obs, 1)
    g = network(edges, 1, 0.1)
    assert not nx.has_path(g, "a", "c")


def test_whole_segment_collision_catches_between_samples():
    obs = Obstacles([box(4.95, -0.1, 5.05, 0.1)], [])
    assert not obs.clear(LineString([(0, 0), (10, 0)]), 0.1)


def test_local_corner_detour_is_checked_on_transitions():
    obs = Obstacles([box(4, -0.3, 6, 0.3)], [])
    line = LineString([(0, 0), (10, 0)])
    route = grid_detour(line, obs, 0.5, 0.5, 2, line.buffer(3))
    assert route is not None
    assert route.length > 10
    assert obs.clear(route, 0.5)
    closed = grid_detour(line, Obstacles([box(4, -3, 6, 3)], []), 0.5, 0.5, 2, line.buffer(3))
    assert closed is None


def test_attachment_at_real_endpoint_preserves_identity_and_length():
    rows = gpd.GeoDataFrame(
        [dict(id="x", u="a", v="b", bridge=None, geometry=LineString([(0, 0), (10, 0)]))], crs=3857
    )
    edges, coords = split_streets(
        rows, {"x": [("target-attach", 0), ("middle", 3)]}, Obstacles([], []), 2.5
    )
    g = network(edges, 1, 0.1)
    assert nx.shortest_path_length(g, "target-attach", "b", weight="length_m") == 10
    assert sum(e["length_m"] for e in edges) == 10
    assert coords["middle"].equals(Point(3, 0))


def test_coincident_attachment_does_not_bypass_source_endpoint_obstacle():
    rows = gpd.GeoDataFrame(
        [dict(id="x", u="a", v="b", bridge=None, geometry=LineString([(0, 0), (10, 0)]))], crs=3857
    )
    obs = Obstacles([box(-1, -1, 1, 1)], [])
    edges, _ = split_streets(rows, {"x": [("alias", 0)]}, obs, 2)
    graph = network(edges, 1, 0.1)
    assert "alias" not in graph


def test_dynamic_action_changes_distances_and_failure_removes_shared_segment():
    obs = Obstacles([], [])
    edges = [
        edge("ab", "a", "b", LineString([(0, 0), (0, 10)]), obs, "P"),
        edge("bc", "b", "c", LineString([(0, 10), (10, 0)]), obs, "Q"),
    ]
    actions = [
        dict(
            id="A",
            u="a",
            v="c",
            physical_ids=["P"],
            length_m=10,
            clearance_m=2,
            geometry=LineString([(0, 0), (10, 0)]),
        )
    ]
    baseline = network(edges, 1, 0.1)
    changed = network(edges, 1, 0.1, actions=actions, selected=["A"])
    assert distances(changed, "a", ["c"])[0] == 10
    assert distances(baseline, "a", ["c"])[0] > 20
    failed = network(edges, 1, 0.1, actions=actions, selected=["A"], failed="P")
    assert np.isinf(distances(failed, "a", ["c"])[0])


def test_exhaustive_two_site_action_domain_has_independently_expected_optimum():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "rescue_solver",
        __import__("pathlib").Path(__file__).parents[1] / "scripts/solve_rescue_prestudy.py",
    )
    solver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(solver)
    obs = Obstacles([], [])
    edges = [edge("ab", "a", "b", LineString([(0, 0), (10, 0)]), obs, "P")]
    targets = [
        dict(
            id="t",
            attach_id="c",
            street_id="Q",
            connection_valid=True,
            clearance_m=2,
            connection_length_m=1,
            connector=LineString([(20, 0), (21, 0)]),
        )
    ]
    actions = [
        dict(
            id="A",
            u="b",
            v="c",
            physical_ids=["Q"],
            length_m=10,
            area_m2=12,
            clearance_m=2,
            geometry=LineString([(10, 0), (20, 0)]),
        )
    ]
    facilities = [
        dict(id="f1", node_id="a", geometry=Point(0, 0)),
        dict(id="f2", node_id="b", geometry=Point(10, 0)),
    ]
    config = dict(
        max_actions=1,
        facility_pad_radius_m=1,
        safety_margin_m=0.1,
        service_profiles={"F": {"diameter_m": 1}, "M": {"diameter_m": 1.5}},
    )
    rows, count = solver.enumerate_plans(edges, targets, facilities, actions, config)
    assert len(rows) == 4 and count == 4
    zero = solver.choose(rows, dict(length_m=0, area_m2=0))
    improved = solver.choose(rows, dict(length_m=10, area_m2=12))
    assert zero["total_reachable"] == 0
    assert improved["total_reachable"] == 2
    assert improved["action_ids"] == "A"
    assert improved["distance_sum_m"] == 32
