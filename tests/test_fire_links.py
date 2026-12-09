import numpy as np
from shapely.geometry import Polygon, box

from urban_fabric.fire_links import PrismScene, lateral_segments, sample_emission, simulate


def test_cosine_samples_unit_direction_and_outward_normal():
    footprint = box(0, 0, 10, 5)
    origin, direction, area = sample_emission(footprint, 6, 10, 1)
    assert abs(area - 180) < 1e-8
    assert np.allclose(np.sum(direction**2, axis=1), 1)
    assert all(
        not footprint.covers(__import__("shapely.geometry", fromlist=["Point"]).Point(p[:2]))
        for p in origin
    )
    assert np.all((origin[:, 2] > 0) & (origin[:, 2] < 6))
    for s in lateral_segments(footprint, 6):
        assert abs(s["nx"] * s["dx"] + s["ny"] * s["dy"]) < 1e-8


def test_tall_blocker_and_short_blocker_overtopping():
    origins = np.array([[0, 0, 5.0]])
    directions = np.array([[1, 0, 0.0]])
    tall = PrismScene(["blocker", "target"], [box(2, -1, 3, 1), box(5, -1, 6, 1)], [6, 8])
    assert tall.cast(origins, directions, 10)[0].tolist() == [0]
    short = PrismScene(["blocker", "target"], [box(2, -1, 3, 1), box(5, -1, 6, 1)], [3, 8])
    hit, t, limit = short.cast(origins, directions, 10)
    assert hit.tolist() == [1] and abs(t[0] - 5) < 1e-8


def test_descending_ray_can_hit_roof_after_horizontal_entry():
    # At x=2, z=6 is above the 5m prism; it descends through z=5 at x=3.
    scene = PrismScene(["roof"], [box(2, -1, 6, 1)], [5])
    hit, t, _ = scene.cast(np.array([[0, 0, 8.0]]), np.array([[1, 0, -1.0]]) / np.sqrt(2), 20)
    assert hit.tolist() == [0]
    assert abs(t[0] - 3 * np.sqrt(2)) < 1e-8


def test_ground_stops_rays_and_horizon_is_not_infinite():
    scene = PrismScene(["far"], [box(5, -1, 6, 1)], [20])
    origin = np.array([[0, 0, 1.0]])
    assert scene.cast(origin, np.array([[1, 0, -1.0]]) / np.sqrt(2), 20)[0].tolist() == [-1]
    assert scene.cast(np.array([[0, 0, 5.0]]), np.array([[1, 0, 0.0]]), 4)[0].tolist() == [-1]


def test_concave_footprint_does_not_fill_the_courtyard_gap():
    poly = Polygon([(2, -3), (6, -3), (6, 3), (2, 3), (2, 1), (5, 1), (5, -1), (2, -1)])
    scene = PrismScene(["concave"], [poly], [5])
    hit, t, _ = scene.cast(np.array([[0, 0, 2.0]]), np.array([[1, 0, 0.0]]), 10)
    assert hit.tolist() == [0] and abs(t[0] - 5) < 1e-8


def params():
    return dict(
        rounds=8,
        active_lifetime_rounds=2,
        cumulative_exposure_threshold=0.1,
        minimum_exposure_for_display=1e-5,
        forced_seed_emission_fraction=1.0,
    )


def test_no_edges_no_secondary_activation_and_one_round_lag():
    mat = dict(secondary_emitting_fraction=1.0)
    r = simulate(np.zeros((3, 3)), 0, mat, params())
    assert r["final_activated"] == 1
    coupling = np.array([[0, 0.1, 0], [0, 0, 0.1], [0, 0, 0]])
    r = simulate(coupling, 0, mat, params())
    assert r["activation_round"] == [0, 1, 2]
    assert r["frames"][1]["ever_activated"] == 2


def test_multiple_exposures_accumulate_and_keep_all_contributors():
    coupling = np.zeros((4, 4))
    coupling[0, 1] = coupling[0, 2] = 0.1
    coupling[1, 3] = coupling[2, 3] = 0.06
    r = simulate(coupling, 0, dict(secondary_emitting_fraction=1.0), params())
    assert r["activation_round"] == [0, 1, 1, 2]
    event = next(e for e in r["events"] if e["target"] == 3)
    assert {e["source"] for e in event["contributors"]} == {1, 2}
    assert abs(sum(e["share"] for e in event["contributors"]) - 1) < 1e-8


def test_initial_fire_identical_but_secondary_emission_is_assumed():
    coupling = np.array([[0, 0.1, 0], [0, 0, 0.06], [0, 0, 0]])
    wood = simulate(coupling, 0, dict(secondary_emitting_fraction=1.0), params())
    masonry = simulate(coupling, 0, dict(secondary_emitting_fraction=0.25), params())
    assert wood["activation_round"][1] == masonry["activation_round"][1] == 1
    assert wood["activation_round"][2] == 3
    assert masonry["activation_round"][2] == -1


def test_facade_plus_roof_receiving_area_and_contact_exclusion():
    import geopandas as gpd

    from urban_fabric.fire_links import exposure_network

    frame = gpd.GeoDataFrame(
        [
            dict(id="a", target_id="A", height_extent_m=4, geometry=box(0, 0, 2, 2)),
            dict(id="b", target_id="B", height_extent_m=2, geometry=box(3, 0, 5, 2)),
            dict(id="c", target_id="C", height_extent_m=4, geometry=box(0, 2, 2, 4)),
        ],
        crs=3857,
    )
    c = dict(
        rays_exponent=9,
        max_ray_length_m=20,
        contact_review_distance_m=0.05,
        sample_seed=14,
        start_offset_m=1e-5,
    )
    result = exposure_network(frame, frame, c)
    assert np.allclose(result["receiving_areas"], [36, 20, 36])
    assert np.allclose(
        result["coupling"],
        result["F"] * result["lateral_areas"][:, None] / result["receiving_areas"][None, :],
    )
    assert result["contact_mask"][0, 2]
    assert result["coupling"][0, 2] == result["coupling"][2, 0] == 0
    assert result["hit_counts"][0, 1] > 0
    assert result["roof_hit_counts"][0, 1] > 0
    for audit in result["ray_audit"]:
        assert (
            sum(
                audit[k]
                for k in [
                    "linked_selected_hits",
                    "self_occluded",
                    "contact_unknown_blocked",
                    "context_blocked",
                    "ground",
                    "escaped_or_range_limit",
                ]
            )
            == audit["rays"]
        )
