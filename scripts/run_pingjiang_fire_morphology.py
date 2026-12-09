"""Run the independent, auditable 2026-12-03 morphology exposure experiment."""

import hashlib
import importlib.metadata
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import yaml
from scipy import sparse
from shapely.geometry import mapping

from urban_fabric.fire_morphology import (
    morphology_metrics,
    network_statistics,
    patch_network,
    simulate_patches,
    source_candidates,
    synthetic_shapes,
)

ROOT = Path(__file__).resolve().parents[1]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_network(path, r):
    path.mkdir(parents=True, exist_ok=True)
    for key in ["F", "counts", "coupling"]:
        sparse.save_npz(path / f"{key}.npz", r[key])
    save(path / "patches.json", r["patches"])
    save(path / "ray_examples.json", r["ray_examples"])
    save(path / "contact_review.json", r["contact_review"])
    pd.DataFrame(r["audits"]).to_csv(path / "ray_audit.csv", index=False)
    save(
        path / "network_audit.json",
        dict(
            patches=len(r["patches"]),
            facades=len(r["audits"]),
            rays=sum(a["rays"] for a in r["audits"]),
            max_mapping_error_m=r["max_mapping_error_m"],
        ),
    )


def slim_trace(r):
    return {
        k: r[k]
        for k in [
            "seed",
            "activation_round",
            "threshold",
            "power_mode",
            "material_fraction",
            "final_activated",
            "final_buildings",
            "activated_facade_area_m2",
            "secondary_facade_area_m2",
        ]
    }


def demo_network(frame, r, seeds, traces, origin):
    patches = []
    for q in r["patches"]:
        p = dict(q)
        p["center"] = [q["center"][0] - origin[0], q["center"][1] - origin[1], q["center"][2]]
        for key in ["start", "end"]:
            if key in p:
                p[key] = [p[key][0] - origin[0], p[key][1] - origin[1]]
        patches.append(p)
    from shapely.affinity import translate

    buildings = [
        dict(
            id=row.id,
            target_id=row.target_id,
            height=float(row.height_extent_m),
            geometry=mapping(translate(row.geometry, -origin[0], -origin[1])),
        )
        for row in frame.itertuples()
    ]
    coo = r["coupling"].tocoo()
    edges = [[int(i), int(j), float(v)] for i, j, v in zip(coo.row, coo.col, coo.data)]
    examples = []
    for ray in r["ray_examples"]:
        v = dict(ray)
        for key in ["start", "end"]:
            v[key] = [v[key][0] - origin[0], v[key][1] - origin[1], v[key][2]]
        examples.append(v)
    return dict(
        buildings=buildings,
        patches=patches,
        edges=edges,
        seeds=seeds,
        traces=traces,
        ray_examples=examples,
    )


def calculate_cases(name, frame, r, seeds, c, summary, nominal):
    for seed in seeds:
        for material, profile in c["materials"].items():
            for mode in ["fixed_initial_total", "equal_initial_radiosity"]:
                for factor in c["simulation"]["threshold_factors"]:
                    result = simulate_patches(
                        r["coupling"], r["patches"], seed, profile, c["simulation"], factor, mode
                    )
                    summary.append(
                        dict(
                            case=name,
                            seed_patch=seed,
                            seed_building=r["patches"][seed]["target_id"],
                            material=material,
                            power_mode=mode,
                            threshold_factor=factor,
                            activated_patches=result["final_activated"],
                            activated_buildings=result["final_buildings"],
                            activated_facade_area_m2=result["activated_facade_area_m2"],
                            secondary_facade_area_m2=result["secondary_facade_area_m2"],
                            seed_boundary=r["patches"][seed]["boundary_kind"],
                            active_at_horizon=len(result["frames"][-1]["active"]),
                            max_cumulative_unactivated_dose=float(
                                max(result["frames"][-1]["dose"])
                            ),
                            evidence_status="hypothetical",
                        )
                    )
                    if factor == 1 and mode == "fixed_initial_total":
                        nominal[f"{seed}|{material}"] = slim_trace(result)


def main():
    t0 = time.perf_counter()
    config = ROOT / "configs/pingjiang-fire-morphology.yaml"
    c = yaml.safe_load(config.read_text())
    data = ROOT / "data/suzhou_old_city/fire_morphology" / c["scenario_id"]
    data.mkdir(parents=True, exist_ok=True)
    old = ROOT / "data/suzhou_old_city/fire_links" / c["base_fire_scenario"]
    source = old / "selected_buildings.parquet"
    context_path = ROOT / "data/suzhou_old_city/repaired/buildings.parquet"
    fingerprints = {
        str(p.relative_to(ROOT)): sha(p)
        for p in [
            source,
            context_path,
            config,
            Path(__file__),
            ROOT / "src/urban_fabric/fire_morphology.py",
        ]
    }
    selected = gpd.read_parquet(source).sort_values("target_id").reset_index(drop=True)
    descriptors = pd.DataFrame(
        [
            dict(
                target_id=row.target_id,
                source_id=row.id,
                height_m=float(row.height_extent_m),
                **morphology_metrics(row.geometry),
            )
            for row in selected.itertuples()
        ]
    )
    descriptors.to_csv(data / "building_morphology.csv", index=False)
    focal = str(
        descriptors.sort_values(["concavity", "target_id"], ascending=[False, True])
        .iloc[0]
        .target_id
    )
    center = selected.loc[selected.target_id == focal].geometry.iloc[0].representative_point()
    distance = selected.representative_point().distance(center)
    real = (
        selected.loc[distance.sort_values().index[: c["real_building_count"]]]
        .sort_values("target_id")
        .reset_index(drop=True)
    )
    real.to_parquet(data / "real_selected_buildings.parquet", index=False)
    real[["target_id", "id"]].to_csv(data / "real_selected_ids.csv", index=False)
    allb = gpd.read_parquet(context_path)
    extent = real.geometry.union_all().buffer(c["geometry"]["max_ray_length_m"] + 1)
    context = allb[allb.intersects(extent)].copy()
    context.to_parquet(data / "context_buildings.parquet", index=False)
    print(f"Focal {focal}; local {len(real)}; blockers {len(context)}", flush=True)
    summaries = []
    nominal = {}
    stats = []
    result = patch_network(real, context, c["geometry"], lambda x: print("Real: " + x, flush=True))
    write_network(data / "real", result)
    real_stats = network_statistics(result, real)
    stats.extend(dict(case="real", **s) for s in real_stats)
    seeds = []
    for bi in range(len(real)):
        seeds.extend(source_candidates([p for p in result["patches"] if p["building"] == bi], 4))
    calculate_cases("real", real, result, seeds, c, summaries, nominal)
    origin = [float(real.total_bounds[0] - 12), float(real.total_bounds[1] - 12)]
    demo = dict(
        scenario_id=c["scenario_id"],
        focal=focal,
        config=c,
        real=demo_network(real, result, seeds, nominal, origin),
        morphology=descriptors.to_dict("records"),
        real_stats=real_stats,
        controls=[],
    )
    # Preserve full source/context provenance in data; only clip display context by local extent.
    from shapely.affinity import translate

    demo["real"]["context"] = [
        dict(
            id=row.id,
            height=float(row.height_extent_m),
            geometry=mapping(translate(row.geometry, -origin[0], -origin[1])),
        )
        for row in context[~context.id.isin(real.id)].itertuples()
    ]
    base = ROOT / "data/suzhou_old_city/rescue_prestudy/rescue_prestudy_20261201_v1"
    demo["real"]["water"] = [
        mapping(translate(q, -origin[0], -origin[1]))
        for q in gpd.read_parquet(base / "water.parquet").geometry
        if q.intersects(extent)
    ]
    demo["real"]["roads"] = [
        mapping(translate(q, -origin[0], -origin[1]))
        for q in gpd.read_parquet(base / "roads.parquet").geometry
        if q.intersects(extent)
    ]
    sensitivity = []
    geometry_records = []
    for s in synthetic_shapes():
        print("Control " + s["name"], flush=True)
        frame = gpd.GeoDataFrame(
            [
                dict(
                    id="hypothetical:" + s["name"],
                    target_id=s["name"],
                    height_extent_m=s["height"],
                    geometry=s["geometry"],
                )
            ],
            crs=real.crs,
        )
        gc = {**c["geometry"], **c["controlled_geometry"]}
        r = patch_network(frame, frame, gc)
        write_network(data / "controls" / s["name"], r)
        seedlist = (
            (
                source_candidates(r["patches"], 4, "outer_ring")
                + source_candidates(r["patches"], 4, "inner_ring")
            )
            if s["family"] == "courtyard"
            else source_candidates(r["patches"], 8)
        )
        traces = {}
        calculate_cases(s["name"], frame, r, seedlist, c, summaries, traces)
        st = network_statistics(r, frame)[0]
        stats.append(dict(case=s["name"], **st))
        metrics = {
            **morphology_metrics(s["geometry"]),
            **{k: v for k, v in s.items() if k not in ["geometry"]},
        }
        geometry_records.append(
            dict(
                type="Feature",
                geometry=mapping(s["geometry"]),
                properties={k: v for k, v in metrics.items() if k not in ["geometry"]},
            )
        )
        demo["controls"].append(
            dict(
                name=s["name"],
                label=s["label"],
                family=s["family"],
                metrics=metrics,
                stats=st,
                **demo_network(frame, r, seedlist, traces, [0, 0]),
            )
        )
        if s["name"] in ["u-10", "court-0.5", "court-1", "court-2"]:
            high = {
                **gc,
                "rays_exponent": gc["rays_exponent"] + 1,
                "sample_seed": gc["sample_seed"] + 100000,
            }
            check = patch_network(frame, frame, high)
            write_network(data / "sensitivity" / s["name"], check)
            st2 = network_statistics(check, frame)[0]
            sensitivity.append(
                dict(
                    case=s["name"],
                    base_rays=2 ** gc["rays_exponent"],
                    check_rays=2 ** high["rays_exponent"],
                    base_self_return=st["self_facade_return_fraction"],
                    check_self_return=st2["self_facade_return_fraction"],
                    absolute_difference=st2["self_facade_return_fraction"]
                    - st["self_facade_return_fraction"],
                    base_p95=st["fixed_total_self_area_p95_coefficient"],
                    check_p95=st2["fixed_total_self_area_p95_coefficient"],
                )
            )
    # Independent sampling on the complete real local scene.
    print("Real independent 2048-ray sensitivity", flush=True)
    high_real = patch_network(
        real,
        context,
        {
            **c["geometry"],
            "rays_exponent": 11,
            "sample_seed": c["geometry"]["sample_seed"] + 100000,
        },
    )
    write_network(data / "sensitivity/real", high_real)
    high_stats = network_statistics(high_real, real)
    for st, st2 in zip(real_stats, high_stats):
        sensitivity.append(
            dict(
                case="real:" + st["target_id"],
                base_rays=1024,
                check_rays=2048,
                base_self_return=st["self_facade_return_fraction"],
                check_self_return=st2["self_facade_return_fraction"],
                absolute_difference=st2["self_facade_return_fraction"]
                - st["self_facade_return_fraction"],
                base_p95=st["fixed_total_self_area_p95_coefficient"],
                check_p95=st2["fixed_total_self_area_p95_coefficient"],
            )
        )
    # Patch-size convergence is separate from changing ray sampling.
    resolution = []
    for s in synthetic_shapes():
        if s["name"] not in ["u-10", "court-1"]:
            continue
        print("Patch resolution " + s["name"], flush=True)
        frame = gpd.GeoDataFrame(
            [
                dict(
                    id="hypothetical:" + s["name"],
                    target_id=s["name"],
                    height_extent_m=s["height"],
                    geometry=s["geometry"],
                )
            ],
            crs=real.crs,
        )
        fine = patch_network(
            frame, frame, {**c["geometry"], "patch_width_m": 1.5, "patch_height_m": 1.5}
        )
        write_network(data / "resolution" / s["name"], fine)
        fs = network_statistics(fine, frame)[0]
        coarse = next(x for x in stats if x["case"] == s["name"])
        resolution.append(
            dict(
                case=s["name"],
                coarse_patch_width_m=3.0,
                fine_patch_width_m=1.5,
                coarse_facades=coarse["facade_patches"],
                fine_facades=fs["facade_patches"],
                coarse_self_return=coarse["self_facade_return_fraction"],
                fine_self_return=fs["self_facade_return_fraction"],
                coarse_p95=coarse["fixed_total_self_area_p95_coefficient"],
                fine_p95=fs["fixed_total_self_area_p95_coefficient"],
            )
        )
    pd.DataFrame(resolution).to_csv(data / "patch_resolution_sensitivity.csv", index=False)
    save(
        data / "controlled_shapes.geojson",
        dict(type="FeatureCollection", features=geometry_records),
    )
    table = pd.DataFrame(summaries)
    table.to_csv(data / "scenario_summary.csv", index=False)
    pd.DataFrame(stats).to_csv(data / "geometry_exposure_summary.csv", index=False)
    pd.DataFrame(sensitivity).to_csv(data / "sampling_sensitivity.csv", index=False)
    # Observational association is explicitly descriptive and only within 12 real buildings.
    associations = []
    rs = pd.DataFrame(real_stats).merge(descriptors, on=["target_id", "source_id"])
    from scipy.stats import spearmanr

    for metric in [
        "concavity",
        "isoperimetric_compactness",
        "elongation",
        "height_m",
        "footprint_area_m2",
    ]:
        a = spearmanr(rs[metric], rs["self_facade_return_fraction"])
        associations.append(
            dict(
                metric=metric,
                n=len(rs),
                spearman_rho=None if not np.isfinite(a.statistic) else float(a.statistic),
                causal_effect=False,
                notes="exploratory, geometry and height confounded, no fire likelihood inference",
            )
        )
    save(data / "exploratory_associations.json", associations)
    demo["summary"] = table[table.threshold_factor == 1].to_dict("records")
    save(data / "demo_data.json", demo)
    audit = (
        json.loads((data / "input_audit.json").read_text())
        if (data / "input_audit.json").exists()
        else {}
    )
    audit.update(
        scenario_id=c["scenario_id"],
        run_at_utc=datetime.now(timezone.utc).isoformat(),
        focal=focal,
        buildings=len(selected),
        real_local_buildings=len(real),
        context_blockers=len(context),
        enclosed_rings=int(descriptors.enclosed_ring_count.sum()),
        source_sha256=fingerprints[str(source.relative_to(ROOT))],
        source_crs_wkt=real.crs.to_wkt(),
        source_hashes=fingerprints,
        source_hashes_unchanged=all(sha(ROOT / p) == h for p, h in fingerprints.items()),
        scenarios=len(table),
        controlled_shapes=len(demo["controls"]),
        real_facade_sources=len(result["audits"]),
        no_real_courtyard_ratios_inferred=True,
        no_source_geometry_changed=True,
        neo4j_written=False,
        physical_minutes=None,
        FDS_used=False,
        runtime_seconds=time.perf_counter() - t0,
        stage="computed; independent validation pending",
        packages={
            n: importlib.metadata.version(n)
            for n in ["numpy", "scipy", "shapely", "geopandas", "pandas"]
        },
    )
    save(data / "input_audit.json", audit)
    print(
        json.dumps(
            {
                k: audit[k]
                for k in [
                    "focal",
                    "scenarios",
                    "real_facade_sources",
                    "runtime_seconds",
                    "source_hashes_unchanged",
                ]
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
