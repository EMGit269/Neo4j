import geopandas as gpd
import numpy as np
from scipy import sparse
from shapely.geometry import Point, box

from urban_fabric.fire_morphology import (
    facade_patches,
    locate_patches,
    morphology_metrics,
    patch_emission,
    patch_network,
    simulate_patches,
    source_candidates,
    synthetic_shapes,
)


def frame(geom, height=6):
    return gpd.GeoDataFrame(
        [dict(id="test", target_id="TEST", height_extent_m=height, geometry=geom)], crs=3857
    )


def test_metrics_convexity_holes_and_elongation():
    m = morphology_metrics(box(0, 0, 20, 20))
    assert m["concavity"] == 0 and m["elongation"] == 1 and m["courtyard_wd"] is None
    r = box(0, 0, 20, 20).difference(box(5, 5, 15, 15))
    m = morphology_metrics(r)
    assert m["enclosed_ring_count"] == 1 and m["enclosed_void_area_m2"] == 100
    assert m["concavity"] == 0.25 and not m["real_courtyard_verified"]


def test_controlled_shapes_have_equal_area_height_volume_and_validity():
    shapes = synthetic_shapes()
    assert len(shapes) == 9
    for s in shapes:
        assert s["geometry"].is_valid and abs(s["geometry"].area - 400) < 1e-8 and s["height"] == 6
    for s in shapes:
        if s["family"] == "courtyard":
            ring = s["geometry"].interiors[0]
            b = ring.bounds
            assert abs((b[2] - b[0]) / (b[3] - b[1]) - s["courtyard_wd"]) < 1e-8


def test_patch_partition_and_exact_hit_assignment():
    g = box(0, 0, 8, 6)
    p, lookup = facade_patches(frame(g))
    assert abs(sum(q["area_m2"] for q in p if q["kind"] == "facade") - g.length * 6) < 1e-8
    assert all(q["area_m2"] <= 12 + 1e-8 for q in p if q["kind"] == "facade")
    for q in p:
        mapped, error = locate_patches(np.array([q["center"]]), lookup[0])
        assert mapped[0] == q["index"] and error < 1e-8


def test_patch_rays_are_outward_and_unit_length():
    g = box(0, 0, 8, 6)
    p, _ = facade_patches(frame(g))
    q = p[0]
    origins, directions = patch_emission(q, 9, 123)
    assert np.allclose(np.linalg.norm(directions, axis=1), 1)
    assert np.all(directions[:, :2] @ np.array(q["normal"]) > 0)
    assert not any(g.covers(Point(x[:2])) for x in origins)


def config():
    return dict(
        patch_width_m=4.0,
        patch_height_m=3.0,
        rays_exponent=8,
        sample_seed=2,
        max_ray_length_m=60.0,
        start_offset_m=1e-5,
        contact_review_distance_m=0.05,
    )


def test_concave_self_links_are_retained_convex_has_none_and_rays_conserve():
    shape = next(s for s in synthetic_shapes() if s["name"] == "u-10")["geometry"]
    g = frame(shape)
    r = patch_network(g, g, config())
    assert r["F"].sum() > 0 and r["F"].diagonal().sum() == 0
    assert any(a["same_building_facade"] > 0 for a in r["audits"])
    assert r["max_mapping_error_m"] < 1e-6
    for a in r["audits"]:
        assert sum(v for k, v in a.items() if k not in ["patch", "rays"]) == a["rays"]
    g = frame(box(0, 0, 20, 20))
    r = patch_network(g, g, config())
    assert r["F"].sum() == 0


def test_shared_wall_unknown_is_not_transmitted():
    g = gpd.GeoDataFrame(
        [
            dict(id="a", target_id="A", height_extent_m=6, geometry=box(0, 0, 4, 4)),
            dict(id="b", target_id="B", height_extent_m=6, geometry=box(4, 0, 8, 4)),
        ],
        crs=3857,
    )
    r = patch_network(g, g, config())
    assert len(r["contact_review"]) == 1
    assert r["F"].sum() == 0


def test_synchronous_activation_fixed_initial_power_and_roof_sink():
    p = [
        dict(kind="facade", target_id="A", area_m2=3),
        dict(kind="facade", target_id="A", area_m2=6),
        dict(kind="roof_sink", target_id="A", area_m2=6),
    ]
    k = sparse.csr_matrix(np.array([[0, 0.06, 100], [0, 0, 100], [0, 0, 0]]))
    params = dict(
        rounds=4,
        active_lifetime_rounds=2,
        cumulative_exposure_threshold=0.1,
        initial_reference_area_m2=6,
    )
    r = simulate_patches(k, p, 0, dict(secondary_emitting_fraction=1.0), params)
    assert r["activation_round"] == [0, 1, -1] and r["frames"][0]["ever_count"] == 1
    r = simulate_patches(
        k, p, 0, dict(secondary_emitting_fraction=0.25), params, power_mode="fixed_initial_total"
    )
    assert r["activation_round"][1] == 1
    r = simulate_patches(
        k, p, 0, dict(secondary_emitting_fraction=1.0), params, power_mode="equal_initial_radiosity"
    )
    assert r["activation_round"][1] == 2


def test_predeclared_seeds_unique_low_band_facades():
    p, _ = facade_patches(frame(box(0, 0, 20, 20)))
    ids = source_candidates(p, 8)
    assert len(ids) == 8
    assert all(p[i]["z0"] == 0 and p[i]["kind"] == "facade" for i in ids)
