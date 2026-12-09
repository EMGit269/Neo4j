"""Compute first-hit geometry and explicit material-assumption fire-link scenarios."""

import importlib.metadata
import json
import time
from datetime import datetime, timezone

import geopandas as gpd
import numpy as np
import pandas as pd
import yaml
from shapely import wkt

from urban_fabric.fire_links import exposure_network, simulate
from urban_fabric.rescue import ROOT, save_json, sha256
from urban_fabric.rescue_dynamic import finite_geometry


def write_network(directory, result):
    directory.mkdir(exist_ok=True, parents=True)
    np.savez_compressed(
        directory / "geometry.npz",
        **{
            key: result[key]
            for key in [
                "F",
                "coupling",
                "hit_counts",
                "roof_hit_counts",
                "lateral_areas",
                "receiving_areas",
                "contact_mask",
            ]
        },
    )
    pd.DataFrame(result["ray_audit"]).to_csv(directory / "ray_audit.csv", index=False)
    save_json(directory / "contact_review.json", result["contact_review"])
    save_json(directory / "ray_examples.json", result["ray_examples"])
    rows = []
    for i, j in zip(*np.where(result["F"] > 0)):
        rows.append(
            dict(
                source=result["target_ids"][i],
                target=result["target_ids"][j],
                source_id=result["ids"][i],
                target_id=result["ids"][j],
                hits=int(result["hit_counts"][i, j]),
                roof_hits=int(result["roof_hit_counts"][i, j]),
                emitting_view_factor=float(result["F"][i, j]),
                receiving_coupling=float(result["coupling"][i, j]),
                source_lateral_area_m2=float(result["lateral_areas"][i]),
                target_lateral_area_m2=float(result["lateral_areas"][j]),
                target_receiving_envelope_area_m2=float(result["receiving_areas"][j]),
                evidence_status="geometry_derived",
                point_ignition_inferred=False,
            )
        )
    pd.DataFrame(rows).to_csv(directory / "exposure_edges.csv", index=False)


def load_network(directory):
    return dict(np.load(directory / "geometry.npz"))


def main():
    started = time.perf_counter()
    config_path = ROOT / "configs/pingjiang-fire-links.yaml"
    c = yaml.safe_load(config_path.read_text())
    out = ROOT / "data/suzhou_old_city/fire_links" / c["scenario_id"]
    out.mkdir(exist_ok=True, parents=True)
    base = ROOT / "data/suzhou_old_city/rescue_prestudy" / c["base_scenario_id"]
    inputs = [
        base / "buildings.parquet",
        base / "height_parts.parquet",
        base / "roads.parquet",
        base / "water.parquet",
        base / "areas.parquet",
        ROOT / "data/suzhou_old_city/repaired/buildings.parquet",
        config_path,
        ROOT
        / "data/suzhou_old_city/rescue_dynamic"
        / c["dynamic_scenario_id"]
        / "building_actions.json",
    ]
    fingerprints = {str(p.relative_to(ROOT)): sha256(p) for p in inputs}
    buildings = (
        gpd.read_parquet(base / "buildings.parquet").sort_values("target_id").reset_index(drop=True)
    )
    allb = gpd.read_parquet(ROOT / "data/suzhou_old_city/repaired/buildings.parquet")
    area = gpd.read_parquet(base / "areas.parquet").set_index("id").loc["selection"].geometry
    from shapely.ops import unary_union

    source_extent = unary_union(list(buildings.geometry)).buffer(
        c["geometry"]["max_ray_length_m"] + 1
    )
    context = allb[allb.intersects(source_extent)].copy()
    roads = gpd.read_parquet(base / "roads.parquet")
    water = gpd.read_parquet(base / "water.parquet")
    actions = json.loads((inputs[-1]).read_text())
    setback = buildings.copy()
    changes = []
    for i, group in enumerate(actions):
        choice = int(c["layout_choices"][i])
        if not choice:
            continue
        variant = group["variants"][choice - 1]
        mask = setback.id == group["building_id"]
        setback.loc[mask, "geometry"] = wkt.loads(variant["after_wkt"])
        changes.append(
            dict(
                target_id=group["target_id"],
                building_id=group["building_id"],
                before_wkt=group["source_footprint_wkt"],
                after_wkt=variant["after_wkt"],
                removed_area_m2=variant["removed_area_m2"],
                evidence_status="hypothetical",
            )
        )
    save_json(out / "layout_changes.json", changes)
    geometry_config = {**c["geometry"], "sample_seed": c["sample_seed"]}
    networks = {}
    for layout, frame in [("baseline", buildings), ("setback", setback)]:
        directory = out / layout
        result = exposure_network(frame, context, geometry_config)
        write_network(directory, result)
        networks[layout] = result
    # Predefined ignition uses the closest footprint representative point
    # to the original selected-area centroid.
    # Determined before running cascades, never selected by desired spread size.
    seed = int(buildings.representative_point().distance(area.centroid).sort_values().index[0])
    print("Predefined source " + buildings.iloc[seed].target_id, flush=True)
    summaries = []
    simulations = {}
    sensitivity = []
    for layout in networks:
        simulations[layout] = {}
        for material, profile in c["material_scenarios"].items():
            simulations[layout][material] = {}
            for source in range(len(buildings)):
                result = simulate(networks[layout]["coupling"], source, profile, c["simulation"])
                simulations[layout][material][buildings.iloc[source].target_id] = result
                summaries.append(
                    dict(
                        layout=layout,
                        material=material,
                        seed=buildings.iloc[source].target_id,
                        seed_source_id=buildings.iloc[source].id,
                        final_activated=result["final_activated"],
                        final_secondary=result["final_secondary"],
                        final_exposed_only=result["final_exposed_only"],
                        active_at_horizon=result["active_at_horizon"],
                        evidence_status="hypothetical",
                    )
                )
                if layout == "baseline":
                    for factor in c["simulation"]["threshold_factors"]:
                        alt = simulate(
                            networks[layout]["coupling"],
                            source,
                            profile,
                            c["simulation"],
                            factor,
                            False,
                        )
                        sensitivity.append(
                            dict(
                                type="threshold",
                                value=factor,
                                material=material,
                                seed=buildings.iloc[source].target_id,
                                final_activated=alt["final_activated"],
                            )
                        )
    pd.DataFrame(summaries).to_csv(out / "all_seed_summary.csv", index=False)
    for fraction in c["material_fraction_sensitivity_masonry"]:
        for source in range(len(buildings)):
            result = simulate(
                networks["baseline"]["coupling"],
                source,
                {"secondary_emitting_fraction": fraction},
                c["simulation"],
                keep_contributions=False,
            )
            sensitivity.append(
                dict(
                    type="masonry_secondary_emitting_fraction",
                    value=fraction,
                    material="masonry",
                    seed=buildings.iloc[source].target_id,
                    final_activated=result["final_activated"],
                )
            )
    print("Sampling and range sensitivity...", flush=True)
    for label, kwargs in [
        ("coarse", dict(exponent=c["geometry"]["coarse_rays_exponent"])),
        ("short_range", dict(max_length=c["geometry"]["shorter_ray_length_m"])),
    ]:
        directory = out / label
        alt = exposure_network(buildings, context, geometry_config, **kwargs)
        write_network(directory, alt)
        delta = np.abs(alt["coupling"] - networks["baseline"]["coupling"])
        save_json(
            directory / "comparison.json",
            dict(
                mean_abs_coupling_delta=float(delta.mean()),
                max_abs_coupling_delta=float(delta.max()),
                exponent=kwargs.get("exponent", c["geometry"]["rays_exponent"]),
                max_length_m=kwargs.get("max_length", c["geometry"]["max_ray_length_m"]),
            ),
        )
        for material, profile in c["material_scenarios"].items():
            for source in range(len(buildings)):
                result = simulate(
                    alt["coupling"], source, profile, c["simulation"], keep_contributions=False
                )
                sensitivity.append(
                    dict(
                        type=label,
                        value=kwargs.get("exponent", kwargs.get("max_length")),
                        material=material,
                        seed=buildings.iloc[source].target_id,
                        final_activated=result["final_activated"],
                    )
                )
    pd.DataFrame(sensitivity).to_csv(out / "sensitivity.csv", index=False)
    save_json(out / "simulations.json", simulations)
    gpd.GeoDataFrame(buildings, crs=buildings.crs).to_parquet(out / "selected_buildings.parquet")
    setback.to_parquet(out / "setback_buildings.parquet")
    # Source ID registry plus no inference of actual per-building material.
    buildings[
        [
            "id",
            "target_id",
            "height_extent_m",
            "height_is_survey_verified",
            "footprint_requires_review",
        ]
    ].to_csv(out / "selected_ids.csv", index=False)
    xmin, ymin, xmax, ymax = area.buffer(20).bounds
    origin = [xmin, ymin]
    scene = dict(
        origin_projected_m=origin,
        bounds=[0, 0, xmax - xmin, ymax - ymin],
        buildings=[
            dict(
                id=row.id,
                target_id=row.target_id,
                height_m=float(row.height_extent_m),
                height_verified=False,
                geometry=finite_geometry(row.geometry, origin, 2),
                setback_geometry=finite_geometry(setback.loc[i, "geometry"], origin, 2),
                footprint_review=bool(row.footprint_requires_review),
                material_status="hypothetical_scenario_only",
            )
            for i, row in enumerate(buildings.itertuples())
        ],
        context=[
            dict(
                id=row.id,
                height_m=float(row.height_extent_m),
                geometry=finite_geometry(row.geometry, origin, 2),
            )
            for row in context[
                ~context.id.isin(buildings.id) & context.intersects(area.buffer(25))
            ].itertuples()
        ],
        roads=[
            dict(id=row.id, name=row.name, geometry=finite_geometry(row.geometry, origin, 2))
            for row in roads[roads.intersects(area.buffer(20))].itertuples()
        ],
        water=[
            finite_geometry(row.geometry, origin, 2)
            for row in water[water.intersects(area.buffer(20))].itertuples()
        ],
        selection=finite_geometry(area.boundary, origin, 2),
    )
    # Store per-layout links and two actual first-hit ray examples for inspection.
    edges = {}
    contacts = {}
    for layout in networks:
        df = pd.read_csv(out / layout / "exposure_edges.csv")
        rays = json.loads((out / layout / "ray_examples.json").read_text())
        ray_lookup = {}
        for ray in rays:
            key = (ray["source"], ray["target"])
            ray_lookup.setdefault(key, []).append(ray)
        edge_records = []
        for row in df.to_dict("records"):
            row["rays"] = []
            for ray in ray_lookup.get((row["source"], row["target"]), []):
                row["rays"].append(
                    dict(
                        start=[
                            round(ray["start_xyz_m"][0] - origin[0], 3),
                            round(ray["start_xyz_m"][1] - origin[1], 3),
                            round(ray["start_xyz_m"][2], 3),
                        ],
                        end=[
                            round(ray["end_xyz_m"][0] - origin[0], 3),
                            round(ray["end_xyz_m"][1] - origin[1], 3),
                            round(ray["end_xyz_m"][2], 3),
                        ],
                    )
                )
            edge_records.append(row)
        edges[layout] = edge_records
        contacts[layout] = json.loads((out / layout / "contact_review.json").read_text())
    # The browser reconstructs each round's exposure from saved activation times and
    # the same receiving matrix, retaining the complete scientific traces separately.
    compact = {
        layout: {
            mat: {
                seed: {k: v for k, v in result.items() if k not in ["frames", "events"]}
                for seed, result in scenarios.items()
            }
            for mat, scenarios in materials.items()
        }
        for layout, materials in simulations.items()
    }
    payload = dict(
        config=c,
        scene=scene,
        edges=edges,
        contact_review=contacts,
        simulations=compact,
        default_seed=buildings.iloc[seed].target_id,
        default_seed_source_id=buildings.iloc[seed].id,
        all_seed_summary=summaries,
        material_mapping="two_uniform_scenarios_explicitly_authorized_by_user",
    )
    (out / "demo_data.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    )
    assert all(sha256(ROOT / p) == h for p, h in fingerprints.items())
    reciprocity = []
    for layout in networks:
        F_lateral = (networks[layout]["hit_counts"] - networks[layout]["roof_hit_counts"]) / (
            2 ** c["geometry"]["rays_exponent"]
        )
        K = F_lateral * networks[layout]["lateral_areas"][:, None]
        nonzero = (K + K.T) > 0
        reciprocity.append(
            dict(
                layout=layout,
                weighted_reciprocity_relative_absolute_error=float(
                    np.abs(K - K.T)[nonzero].sum() / (K + K.T)[nonzero].sum()
                ),
                max_receiving_coupling_sum=float(networks[layout]["coupling"].sum(axis=0).max()),
                notes=(
                    "Lateral-to-lateral reciprocity only; roofs receive but do not emit. "
                    "Finite sample error not forced to zero."
                ),
            )
        )
    save_json(
        out / "run_summary.json",
        dict(
            scenario_id=c["scenario_id"],
            run_at_utc=datetime.now(timezone.utc).isoformat(),
            default_seed=buildings.iloc[seed].target_id,
            seed_selection=(
                "closest representative point to original selection centroid before cascades"
            ),
            selected_buildings=len(buildings),
            context_blockers=len(context),
            rays_per_source=2 ** c["geometry"]["rays_exponent"],
            layouts=2,
            material_scenarios=2,
            cascades=len(summaries),
            source_hashes=fingerprints,
            source_crs_wkt=buildings.crs.to_wkt(),
            source_hashes_unchanged=True,
            reciprocity=reciprocity,
            runtime_seconds=time.perf_counter() - started,
            packages={
                n: importlib.metadata.version(n)
                for n in ["numpy", "scipy", "shapely", "geopandas", "networkx"]
            },
            no_actual_material_assignments=True,
            neo4j_written=False,
            FDS_used=False,
            physical_minutes=None,
        ),
    )
    table = pd.DataFrame(summaries)
    print(table[table.seed == payload["default_seed"]].to_string(index=False), flush=True)
    print(f"Done: {time.perf_counter() - started:.1f}s", flush=True)


if __name__ == "__main__":
    main()
