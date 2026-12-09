"""Run an independent Himoto–Tanaka external-exposure experiment."""

import argparse
import json
import platform
from math import pi
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import yaml
from scipy.integrate import quad
from scipy.special import ndtr
from shapely.affinity import affine_transform
from shapely.geometry import MultiPolygon, box

from urban_fabric.himoto_exposure import (
    STEFAN_BOLTZMANN,
    PrismScene,
    Wall,
    firebrand_distribution,
    firebrand_mass,
    flame_flux,
    level_walls,
    plume_overlap,
    plume_temperature,
    view_factors,
    window_source,
)
from urban_fabric.rescue import sha256

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "configs/pingjiang-fire-himoto.yaml"


def get_source(wall, params):
    opening = wall.opening(
        wall.width * params["opening_width_fraction"],
        params["opening_bottom_m"],
        params["opening_top_m"],
    )
    state = window_source(
        opening,
        params["hot_gas_temperature_k"],
        params["ambient_temperature_k"],
        params["gas_heat_capacity_kj_kg_k"],
        params["opening_discharge_coefficient"],
        params["instantaneous_pyrolysis_kg_s"],
        params["gasified_fuel_mass_fraction"],
        params["fuel_heat_of_combustion_kj_kg"],
    )
    return opening, state


def radiative_exposure(wall, opening, state, receivers, scene, params):
    order = params["view_factor_gauss_order"]
    emissivity = params["effective_receiver_emissivity"]
    wall_clear, wall_visible = view_factors(wall, receivers, scene, order)
    window_clear, window_visible = view_factors(opening, receivers, scene, order)
    centers = np.array([row.center for row in receivers])
    normals = np.array([row.normal for row in receivers])
    flame_open = flame_flux(
        state["point"],
        centers,
        normals,
        state["q_window_kw"],
        params["radiant_fraction"],
        emissivity,
    )
    # §4.1 links the window flame's shielding to the source-wall view, rather
    # than casting a separate segment directly from the displaced flame point.
    flame_no_shield = np.where(wall_clear > 0, flame_open, 0)
    flame_with_shield = np.where(wall_visible > 0, flame_open, 0)
    power = emissivity * STEFAN_BOLTZMANN * params["hot_gas_temperature_k"] ** 4
    return pd.DataFrame(
        {
            "wall_view_factor_without_shield": wall_clear,
            "wall_view_factor_with_shield": wall_visible,
            "gas_view_factor_without_shield": window_clear,
            "gas_view_factor_with_shield": window_visible,
            "gas_kw_m2_without_shield": power * window_clear,
            "gas_kw_m2_with_shield": power * window_visible,
            "flame_kw_m2_without_shield": np.where(np.isnan(wall_clear), np.nan, flame_no_shield),
            "flame_kw_m2_with_shield": np.where(np.isnan(wall_visible), np.nan, flame_with_shield),
            "total_kw_m2_without_shield": power * window_clear
            + np.where(np.isnan(wall_clear), np.nan, flame_no_shield),
            "total_kw_m2_with_shield": power * window_visible
            + np.where(np.isnan(wall_visible), np.nan, flame_with_shield),
        }
    )


def wind_parameters(state, config, speed):
    return (
        speed,
        state["q_window_kw"],
        config["source_room_floor_area_m2"],
        config["gas_heat_capacity_kj_kg_k"],
        config["ambient_temperature_k"],
    )


def analytical_checks(config, out):
    # Same building dimensions, openings, clear spacing and wind range as
    # paper Fig. 6 and Table 1. These checks are local, not a reconstruction of Fig. 7.
    source = Wall((0.0, 0.0), (0.0, 8.0), 0.0, 3.0)
    receiver = Wall((4.0, 8.0), (4.0, 0.0), 0.0, 3.0)
    source_building = box(-8, 0, 0, 8)
    target_building = box(4, 0, 12, 8)
    scene = PrismScene([source_building, target_building], [6, 6])
    tall_scene = PrismScene([source_building, target_building, box(1.9, -1, 2.1, 9)], [6, 6, 6])
    opening, state = get_source(source, config)
    assert (opening.width, opening.bottom, opening.top) == (6.0, 0.9, 2.1)
    hot_flow = state["outflow_kg_s"]
    assert abs(state["mass_balance_residual_kg_s"]) < 2e-10
    gradient = 9.81 * (
        353 / config["ambient_temperature_k"] - 353 / config["hot_gas_temperature_k"]
    )
    integrated_flow = quad(
        lambda z: (
            config["opening_discharge_coefficient"]
            * opening.width
            * np.sqrt(
                2 * 353 / config["hot_gas_temperature_k"] * gradient * (z - state["neutral_m"])
            )
        ),
        state["neutral_m"],
        opening.top,
    )[0]
    np.testing.assert_allclose(integrated_flow, hot_flow, rtol=1e-10)

    distance = 4
    flux = flame_flux(
        [0, 0, 1],
        np.array([[distance, 0, 1], [2 * distance, 0, 1], [distance, 0, 1]]),
        np.array([[-1, 0, 0], [-1, 0, 0], [1, 0, 0]]),
        1000,
        0.3,
        1,
    )
    np.testing.assert_allclose(
        flux, [300 / (4 * pi * distance**2), 300 / (4 * pi * (2 * distance) ** 2), 0]
    )

    expected_factor = (
        4
        * quad(
            lambda y: quad(
                lambda z: (8 - y) * (3 - z) * 4**2 / (pi * (4**2 + y * y + z * z) ** 2), 0, 3
            )[0],
            0,
            8,
        )[0]
        / 24
    )
    factors = {}
    for order in [2, 4, 6, 10, 16]:
        value, visible = view_factors(source, [receiver], scene, order)
        np.testing.assert_allclose(value, visible, rtol=1e-8)
        factors[str(order)] = float(value[0])
    np.testing.assert_allclose(factors["16"], expected_factor, rtol=1e-7)
    np.testing.assert_allclose(factors["4"], expected_factor, rtol=0.02)
    screened = radiative_exposure(source, opening, state, [receiver], tall_scene, config).iloc[0]
    clear = radiative_exposure(source, opening, state, [receiver], scene, config).iloc[0]
    assert clear.total_kw_m2_with_shield > 0
    assert screened.total_kw_m2_without_shield == clear.total_kw_m2_with_shield
    assert screened.total_kw_m2_with_shield == 0
    a = np.array([[0.0, 4.0, 1.5], [0.0, 4.0, 4.0]])
    b = np.array([[4.0, 4.0, 1.5], [4.0, 4.0, 4.0]])
    np.testing.assert_array_equal(
        PrismScene([box(1.9, 0, 2.1, 8)], [2]).blocked(a, b), [True, False]
    )

    wind = np.array([1.0, 0.0])
    points = np.array([[8.0, 4, 1.5], [16.0, 4, 1.5], [16.0, 9, 1.5], [-12.0, 4, 1.5]])
    wind_benchmark = []
    for speed in config["wind_speeds_m_s"]:
        args = wind_parameters(state, config, speed)
        upswing, angle = plume_temperature(
            opening.center, points, wind, *args, config["minimum_plume_xi_m"]
        )
        trajectory = np.array([np.cos(angle), 0, np.sin(angle)])
        axial_points = opening.center + np.array([12, 24])[:, None] * trajectory
        test, _ = plume_temperature(
            opening.center, axial_points, wind, *args, config["minimum_plume_xi_m"]
        )
        np.testing.assert_allclose(test[0] / test[1], 2 ** (5 / 3))
        assert upswing[1] > upswing[2] and upswing[-1] == 0
        np.testing.assert_allclose(plume_overlap([test, test]), (2 ** (2 / 3)) * test)
        dist = firebrand_distribution(*args, config["firebrand_density_times_width_kg_m2"])
        x0, x1 = 4.0, 12.0
        rectangle_check = firebrand_mass(box(x0, -4, x1, 4), dist, config["firebrand_gauss_order"])
        cdf_x = ndtr((np.log([x0, x1]) - dist["log_mean"]) / dist["log_sd"])
        cdf_y = ndtr(np.array([-4.0, 4.0]) / dist["sd_cross_m"])
        expected = (cdf_x[1] - cdf_x[0]) * (cdf_y[1] - cdf_y[0])
        np.testing.assert_allclose(rectangle_check, expected, rtol=1e-8)
        assert firebrand_mass(box(-12, -4, -4, 4), dist) == 0
        left, right = box(1, -4, 3, 4), box(8, -4, 12, 4)
        np.testing.assert_allclose(
            firebrand_mass(MultiPolygon([left, right]), dist),
            firebrand_mass(left, dist) + firebrand_mass(right, dist),
            rtol=1e-9,
        )
        with_hole = box(1, -4, 12, 4).difference(box(2, -1, 7, 1))
        np.testing.assert_allclose(
            firebrand_mass(with_hole, dist),
            firebrand_mass(box(1, -4, 12, 4), dist) - firebrand_mass(box(2, -1, 7, 1), dist),
            rtol=1e-9,
        )
        wind_benchmark.append(
            {
                "wind_m_s": speed,
                "plume_angle_degrees": np.degrees(angle),
                "first_target_floor_center_delta_k": upswing[0],
                "firebrand_probability_in_4_to_12_m_downwind_rectangle": rectangle_check,
                "firebrand_probability_error": abs(rectangle_check - expected),
            }
        )
    benchmark = {
        "case": "Local checks using Fire Safety Journal Fig. 6 dimensions",
        "window_state": state,
        "wall_to_wall_view_factor_analytic_quadrature": expected_factor,
        "wall_to_wall_view_factor_by_order": factors,
        "wall_to_wall_view_factor_order4_relative_error": abs(factors["4"] / expected_factor - 1),
        "flame_flux_4m_and_8m_kw_m2": flux[:2].tolist(),
        "radiation_no_opaque_screen": clear.to_dict(),
        "radiation_with_opaque_screen": screened.to_dict(),
        "wind_benchmark": wind_benchmark,
        "all_checks_passed": True,
    }
    (out / "benchmark.json").write_text(json.dumps(benchmark, indent=2, allow_nan=False) + "\n")


def prepare_scene(config):
    selected = (
        gpd.read_parquet(ROOT / config["selected_buildings"])
        .sort_values("target_id")
        .reset_index(drop=True)
    )
    bounds = json.loads((ROOT / config["display_frame"]).read_text())["projected_bounds_m"]
    city = gpd.read_parquet(ROOT / config["obstruction_buildings"])
    if not selected.crs.equals(city.crs) or not all(
        axis.unit_name == "metre" for axis in selected.crs.axis_info
    ):
        raise ValueError("Source geometry and its scene must agree on the original metric CRS")
    if not selected.id.is_unique or not selected.target_id.is_unique:
        raise ValueError("Expected one footprint per source ID and target ID")
    audit = city.set_index("id").loc[selected.id]
    if not shapely.equals_exact(
        audit.geometry.to_numpy(), selected.geometry.to_numpy(), 1e-7
    ).all():
        raise ValueError("Existing window geometries differ from the master models")
    np.testing.assert_array_equal(audit.height_extent_m, selected.height_extent_m)
    source = selected[selected.target_id == config["source_target_id"]].iloc[0]
    origin = source.geometry.representative_point()
    # All straight source–receiver segments are inside this convex extent.
    support = box(*selected.total_bounds).buffer(10)
    context = city.iloc[city.sindex.query(support, predicate="intersects")].copy()
    if (
        not context.geometry.is_valid.all()
        or not (context.height_extent_m.gt(0) & np.isfinite(context.height_extent_m)).all()
    ):
        raise ValueError("The occlusion context contains an invalid footprint or height")
    selected["local_geometry"] = selected.geometry.translate(-origin.x, -origin.y)
    scene = PrismScene(
        context.geometry.translate(-origin.x, -origin.y),
        context.height_extent_m,
        source_screen=shapely.Point(0, 0).buffer(32),
    )
    return selected, origin, bounds, scene


def source_wall(footprint, height, story_height):
    ground_walls = [
        wall for wall in level_walls(footprint, height, story_height) if wall.bottom == 0
    ]
    return max(ground_walls, key=lambda item: item.width)


def check_local_resolution(config, out):
    """Repeat the strongest visible and strongest fully screened cases at higher order."""
    baseline = pd.read_csv(out / "building-exposure.csv")
    screened = baseline[baseline.max_total_kw_m2_with_shield.eq(0)]
    sample = pd.concat(
        [
            baseline.nlargest(5, "max_total_kw_m2_with_shield").assign(sample="highest_visible"),
            screened.nlargest(5, "max_total_kw_m2_without_shield").assign(
                sample="strongest_fully_screened"
            ),
        ]
    )
    selected, _, _, scene = prepare_scene(config)
    story = config["story_height_m"]
    buildings = selected.set_index("target_id")
    source = buildings.loc[config["source_target_id"]]
    wall = source_wall(source.local_geometry, source.height_extent_m, story)
    opening, state = get_source(wall, config)
    order = config["view_factor_gauss_order"] * 2
    checks = []
    for row in sample.itertuples():
        target = buildings.loc[row.target_id]
        receivers = list(level_walls(target.local_geometry, target.height_extent_m, story))
        fine = radiative_exposure(
            wall, opening, state, receivers, scene, {**config, "view_factor_gauss_order": order}
        )
        checks.append(
            {
                "target_id": row.target_id,
                "source_id": row.id,
                "sample": row.sample,
                "baseline_max_with_shield_kw_m2": row.max_total_kw_m2_with_shield,
                "refined_max_with_shield_kw_m2": fine.total_kw_m2_with_shield.max(),
                "baseline_max_without_shield_kw_m2": row.max_total_kw_m2_without_shield,
                "refined_max_without_shield_kw_m2": fine.total_kw_m2_without_shield.max(),
            }
        )
    report = pd.DataFrame(checks)
    report.to_csv(out / "quadrature-check.csv", index=False)
    return report


def pingjiang_snapshot(config, out):
    selected, origin, bounds, scene = prepare_scene(config)
    story = config["story_height_m"]
    source = selected[selected.target_id == config["source_target_id"]].iloc[0]
    wall = source_wall(source.local_geometry, source.height_extent_m, story)
    opening, state = get_source(wall, config)
    flame_xy = shapely.Point(state["point"][:2])
    possible = scene.tree.query(flame_xy, predicate="within")
    if np.any(scene.heights[possible] > state["point"][2]):
        raise ValueError("The assumed flame point lies inside a modeled prism")
    targets = selected[selected.target_id != source.target_id]
    receivers, receiver_ids = [], []
    for row in targets.itertuples():
        sides = list(level_walls(row.local_geometry, row.height_extent_m, story))
        receivers.extend(sides)
        receiver_ids.extend([row.target_id] * len(sides))
    print(f"{len(targets)} target buildings, {len(receivers)} facade rectangles", flush=True)
    wall_flux = radiative_exposure(wall, opening, state, receivers, scene, config)
    wall_flux.insert(0, "target_id", receiver_ids)
    wall_flux.insert(1, "source_building_id", source.id)
    wall_flux.insert(
        2, "target_building_id", wall_flux.target_id.map(targets.set_index("target_id").id)
    )
    wall_flux[["center_x_m", "center_y_m", "center_z_m"]] = np.array(
        [w.center for w in receivers]
    ) + [origin.x, origin.y, 0]
    wall_flux["wall_width_m"] = [w.width for w in receivers]
    wall_flux["wall_bottom_m"] = [w.bottom for w in receivers]
    wall_flux["wall_top_m"] = [w.top for w in receivers]
    wall_flux["wall_normal_x"] = [w.normal[0] for w in receivers]
    wall_flux["wall_normal_y"] = [w.normal[1] for w in receivers]
    wall_flux.to_csv(
        out / "wall-radiation.csv.gz", index=False, compression={"method": "gzip", "mtime": 0}
    )

    groups = wall_flux.groupby("target_id", sort=False)
    aggregate = groups[
        [
            "total_kw_m2_without_shield",
            "total_kw_m2_with_shield",
            "gas_kw_m2_with_shield",
            "flame_kw_m2_with_shield",
        ]
    ].max()
    aggregate.columns = ["max_" + column for column in aggregate.columns]
    totals = wall_flux[["total_kw_m2_with_shield", "total_kw_m2_without_shield"]]
    wall_flux["unresolved_radiation"] = totals.isna().any(axis=1)
    aggregate["unresolved_facade_count"] = groups.unresolved_radiation.sum()
    differences = aggregate.max_total_kw_m2_without_shield - aggregate.max_total_kw_m2_with_shield
    assert differences.dropna().ge(-1e-10).all()
    assert len(aggregate) == len(targets)
    wind = np.array(config["wind_to_xy"])
    np.testing.assert_allclose(np.linalg.norm(wind), 1)
    floor_counts = np.maximum(1, np.rint(targets.height_extent_m.to_numpy() / story).astype(int))
    xy = np.array([geom.representative_point().coords[0] for geom in targets.local_geometry])
    floor_points, floor_ids = [], []
    for (x, y), height, levels, target_id in zip(
        xy, targets.height_extent_m, floor_counts, targets.target_id
    ):
        floor_points.extend((x, y, (index + 0.5) * height / levels) for index in range(levels))
        floor_ids.extend([target_id] * levels)
    floor_points = np.array(floor_points)
    wind_polygons = [
        affine_transform(geom, [wind[0], wind[1], -wind[1], wind[0], 0, 0])
        for geom in targets.local_geometry
    ]
    wind_summary = []
    for speed in config["wind_speeds_m_s"]:
        args = wind_parameters(state, config, speed)
        plume, angle = plume_temperature(
            opening.center, floor_points, wind, *args, config["minimum_plume_xi_m"]
        )
        plume_frame = pd.DataFrame(
            {"target_id": floor_ids, "delta_k": plume, "omitted": ~np.isfinite(plume)}
        )
        plume_max = plume_frame.groupby("target_id").delta_k.max()
        omitted = plume_frame.groupby("target_id").omitted.sum()
        dist = firebrand_distribution(*args, config["firebrand_density_times_width_kg_m2"])
        masses = [
            firebrand_mass(geom, dist, config["firebrand_gauss_order"]) for geom in wind_polygons
        ]
        assert all(0 <= mass <= 1 for mass in masses)
        label = f"{speed:g}ms"
        aggregate[f"plume_max_floor_delta_k_{label}"] = plume_max
        aggregate[f"plume_nearfield_floor_count_{label}"] = omitted
        aggregate[f"firebrand_conditional_landing_mass_{label}"] = masses
        wind_summary.append(
            {
                "speed_m_s": speed,
                "plume_angle_deg": np.degrees(angle),
                "maximum_proxy_floor_delta_k": float(plume_max.max()),
                "plume_excluded_proxy_floors": int(omitted.sum()),
                "maximum_single_footprint_landing_mass": max(masses),
                **dist,
            }
        )
    targets = targets.set_index("target_id").join(aggregate).reset_index()
    targets.drop(columns=["geometry", "local_geometry"]).loc[
        :,
        [
            "target_id",
            "id",
            "height_extent_m",
            "footprint_requires_review",
            *aggregate.columns,
        ],
    ].to_csv(out / "building-exposure.csv", index=False)

    audit = {
        "scenario_id": config["scenario_id"],
        "source_building": source.target_id,
        "source_building_id": source.id,
        "source_window_center_model_xyz_m": (opening.center + [origin.x, origin.y, 0]).tolist(),
        "flame_point_model_xyz_m": (np.array(state["point"]) + [origin.x, origin.y, 0]).tolist(),
        "source_window_width_m": opening.width,
        "source_wall_width_m": wall.width,
        "source_footprint_requires_review": bool(source.footprint_requires_review),
        "source_window_state": state,
        "selected_buildings": len(selected),
        "target_buildings": len(targets),
        "occluder_buildings": len(scene.heights),
        "targets_footprint_requires_review": int(targets.footprint_requires_review.sum()),
        "target_height_range_m": [
            float(targets.height_extent_m.min()),
            float(targets.height_extent_m.max()),
        ],
        "target_heights_field_verified": int(targets.height_is_survey_verified.sum()),
        "crs": selected.crs.name,
        "facade_rectangles": len(receivers),
        "facade_rectangles_unresolved": int(wall_flux.unresolved_radiation.sum()),
        "qualified_buildings_with_positive_radiation": int(
            aggregate.max_total_kw_m2_with_shield.gt(0).sum()
        ),
        "radiation_positive_without_shield": int(
            aggregate.max_total_kw_m2_without_shield.gt(0).sum()
        ),
        "radiation_positive_without_shield_and_zero_with_shield": int(
            (
                aggregate.max_total_kw_m2_without_shield.gt(0)
                & aggregate.max_total_kw_m2_with_shield.eq(0)
            ).sum()
        ),
        "building_maximum_radiation_reduced_by_shield": int(differences.gt(1e-10).sum()),
        "radiation_peak_kw_m2_with_shield": float(aggregate.max_total_kw_m2_with_shield.max()),
        "radiation_peak_kw_m2_without_shield": float(
            aggregate.max_total_kw_m2_without_shield.max()
        ),
        "wind": wind_summary,
    }
    return targets, source, bounds, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text())
    out = args.out or ROOT / "outputs" / config["scenario_id"]
    out.mkdir(parents=True, exist_ok=True)
    analytical_checks(config, out)
    print("Analytical checks passed", flush=True)
    targets, source, bounds, audit = pingjiang_snapshot(config, out)
    audit["input_sha256"] = {
        config[key]: sha256(ROOT / config[key])
        for key in ["selected_buildings", "obstruction_buildings", "display_frame", "water"]
    }
    audit["config_sha256"] = sha256(args.config)
    audit["environment"] = {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "shapely": shapely.__version__,
        "geopandas": gpd.__version__,
    }
    (out / "audit.json").write_text(json.dumps(audit, indent=2, allow_nan=False) + "\n")

    check_local_resolution(config, out)
    from render_pingjiang_fire_himoto import render_maps

    render_maps(targets, source, bounds, config, audit, out, ROOT)
    print(f"Results written to {out}")


if __name__ == "__main__":
    main()
