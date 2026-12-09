"""Reproduce the full-window direct rays and test a flat water reflection."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import yaml
from build_pingjiang_fire_graph import write_json
from run_pingjiang_fire_expanded import (
    BUILDINGS,
    FIRE_CONFIG,
    FRAME_OUT,
    MINUTES_PER_MODEL_UNIT,
    ROOT,
    WATER,
    simulate_sparse,
)
from run_pingjiang_fire_source_decay import PROFILES, audit_case
from scipy.integrate import trapezoid
from scipy.sparse import csr_matrix

from urban_fabric.fire_links import PrismScene, sample_emission
from urban_fabric.rescue import sha256

OUT = ROOT / "outputs/fire_water_pingjiang_frame_20261206_v1"
OPTICS = ROOT / "datasets/references/water-nk-hale-querry-1973.yml"
TEMPERATURES = (800, 1000, 1200)
MINUTE_MARKS = (3, 5, 8, 43.2)
MINUTE_COLUMNS = ("3_min", "5_min", "8_min", "horizon")


def water_reflectance():
    """Planck-weighted Fresnel power reflectance from air onto liquid water."""
    table = yaml.safe_load(OPTICS.read_text())["DATA"][0]["data"]
    data = np.asarray([line.split() for line in table.splitlines()], dtype=float)
    wavelength = np.geomspace(data[0, 0], data[-1, 0], 4096)
    log_wavelength = np.log(wavelength)
    log_source = np.log(data[:, 0])
    n = np.interp(log_wavelength, log_source, data[:, 1])
    k = np.exp(np.interp(log_wavelength, log_source, np.log(data[:, 2])))
    index_squared = (n + 1j * k) ** 2
    cosine = np.linspace(0, 1, 2049)
    u = cosine[:, None]
    q = np.sqrt(index_squared + u**2 - 1)
    r_s = (u - q) / (u + q)
    r_p = (index_squared * u - q) / (index_squared * u + q)
    reflectance = (np.abs(r_s) ** 2 + np.abs(r_p) ** 2) / 2
    normal_reflectance = np.abs((1 - n - 1j * k) / (1 + n + 1j * k)) ** 2
    np.testing.assert_allclose(reflectance[-1], normal_reflectance, atol=1e-14, rtol=0)
    np.testing.assert_allclose(reflectance[0], 1.0, atol=1e-14, rtol=0)
    reflectance[0] = 1.0
    spectra = {}
    max_transmission_at_1cm = {}
    # A 1 cm column is an illustration, not a measurement of the canal.
    depth_m = 0.01
    attenuation = np.exp(-4 * np.pi * q.imag * depth_m / (wavelength * 1e-6))
    transmitted_at_depth = (1 - reflectance) * attenuation
    for temperature in TEMPERATURES:
        planck = wavelength**-5 / np.expm1(14387.76877 / (wavelength * temperature))
        spectrum_total = trapezoid(planck, wavelength)
        spectra[temperature] = trapezoid(reflectance * planck, wavelength, axis=1) / spectrum_total
        transmission = trapezoid(transmitted_at_depth * planck, wavelength, axis=1) / spectrum_total
        max_transmission_at_1cm[temperature] = float(transmission.max())
        assert np.all((spectra[temperature] >= 0) & (spectra[temperature] <= 1))
    return cosine, spectra, max_transmission_at_1cm


def trace_water(selected, config, baseline, cosine, spectra):
    max_length = config["geometry"]["max_ray_length_m"]
    rays_exponent = config["geometry"]["rays_exponent"]
    ray_count = 2**rays_exponent
    count = len(selected)
    support = selected.geometry.union_all().buffer(max_length + 1)
    city = gpd.read_parquet(BUILDINGS).to_crs(selected.crs)
    context = city[city.intersects(support) & ~city.id.isin(selected.id)].drop_duplicates("id")
    prisms = pd.concat([selected, context], ignore_index=True)
    scene = PrismScene(prisms.id, prisms.geometry, prisms.height_extent_m)
    water_rows = gpd.read_parquet(WATER).to_crs(selected.crs)
    water_rows = water_rows[water_rows.intersects(support)]
    water = water_rows.geometry.union_all()
    shapely.prepare(water)

    reflected = np.zeros((len(TEMPERATURES), count, count))
    reflected_counts = np.zeros((count, count), dtype=int)
    audits = []
    for i, row in enumerate(selected.itertuples()):
        origins, directions, area = sample_emission(
            row.geometry,
            row.height_extent_m,
            rays_exponent,
            config["sample_seed"] + i,
            config["geometry"]["start_offset_m"],
        )
        hit, _, limits = scene.cast(origins, directions, max_length)
        eligible = (hit >= 0) & (hit < count) & (hit != i)
        direct = hit[eligible]
        direct = direct[~baseline["contact_mask"][i, direct]]
        np.testing.assert_array_equal(
            np.bincount(direct, minlength=count), baseline["hit_counts"][i]
        )
        np.testing.assert_equal(area, baseline["lateral_areas"][i])

        to_ground = (hit < 0) & (directions[:, 2] < 0) & (limits < max_length - 1e-8)
        ground = np.flatnonzero(to_ground)
        ground_xy = origins[ground, :2] + directions[ground, :2] * limits[ground, None]
        wet = shapely.intersects_xy(water, ground_xy[:, 0], ground_xy[:, 1])
        wet_origins = np.column_stack([ground_xy[wet], np.zeros(wet.sum())])
        wet_directions = directions[ground[wet]].copy()
        wet_directions[:, 2] *= -1
        remaining = max_length - limits[ground[wet]]
        bounced, distances, _ = scene.cast(wet_origins, wet_directions, max_length)
        in_range = distances <= remaining - 1e-9
        candidates = np.flatnonzero((bounced >= 0) & (bounced < count) & (bounced != i) & in_range)
        accepted = candidates[~baseline["contact_mask"][i, bounced[candidates]]]
        targets = bounced[accepted]
        reflected_counts[i] = np.bincount(targets, minlength=count)
        audit = {
            "target_id": row.target_id,
            "source_id": row.id,
            "emitted": ray_count,
            "ground_hits": len(ground),
            "water_hits": len(wet_origins),
            "reflected_target_hits": len(accepted),
        }
        for t, (temperature, curve) in enumerate(spectra.items()):
            weights = np.interp(wet_directions[:, 2], cosine, curve)
            reflected[t, i] = (
                np.bincount(targets, weights=weights[accepted], minlength=count) / ray_count
            )
            audit[f"absorbed_weight_{temperature}k"] = float((1 - weights).sum())
            audit[f"reflected_weight_{temperature}k"] = float(weights.sum())
            audit[f"target_weight_{temperature}k"] = float(weights[accepted].sum())
            np.testing.assert_allclose(
                audit[f"absorbed_weight_{temperature}k"]
                + audit[f"reflected_weight_{temperature}k"],
                len(weights),
                atol=1e-10,
                rtol=0,
            )
        assert np.all(baseline["F"][i].sum() + reflected[:, i].sum(axis=1) <= 1 + 1e-12)
        audits.append(audit)
        if (i + 1) % 100 == 0 or i + 1 == count:
            print(f"Water ray replay {i + 1}/{count}", flush=True)
    return reflected, reflected_counts, pd.DataFrame(audits), len(water_rows)


def compare_cascades(ids, baseline, reflected, previous, config, audits):
    params = config["simulation"]
    profile = PROFILES["decay"]
    tau = profile["scale"]
    scale = MINUTES_PER_MODEL_UNIT
    direct_graph = csr_matrix(baseline)
    variants = [baseline + matrix for matrix in reflected]
    variant_graphs = [csr_matrix(matrix) for matrix in variants]
    sample_seeds = set(range(0, len(ids), 180)) | {
        ids.index(previous["scene"]["default_seed"]),
        int(audits.water_hits.idxmax()),
    }
    summaries = []
    max_replay_error = max_dose_error = 0.0
    for label, material in config["material_scenarios"].items():
        for i, seed in enumerate(ids):
            base = np.asarray(previous["runs"]["baseline"][label][seed]["decay"])
            replay = simulate_sparse(direct_graph, i, material, params, tau)
            np.testing.assert_allclose(base, replay, atol=1e-8, rtol=0)
            max_replay_error = max(max_replay_error, float(np.abs(replay - base).max()))
            initial = replay >= 0
            base_counts = [
                int(np.sum(initial & (replay * scale <= cutoff + 1e-10))) - 1
                for cutoff in MINUTE_MARKS
            ]
            for temperature, matrix, graph in zip(TEMPERATURES, variants, variant_graphs):
                activation = simulate_sparse(graph, i, material, params, tau)
                current = activation >= 0
                if not np.all(current[initial]) or np.any(
                    activation[initial] > replay[initial] + 1e-8
                ):
                    raise AssertionError("Positive reflection must not delay a threshold crossing")
                if i in sample_seeds:
                    max_dose_error = max(
                        max_dose_error, audit_case(matrix, activation, i, material, params, profile)
                    )
                counts = [
                    int(np.sum(current & (activation * scale <= cutoff + 1e-10))) - 1
                    for cutoff in MINUTE_MARKS
                ]
                earlier = (replay[initial] - activation[initial]) * scale
                record = {
                    "material": label,
                    "seed": seed,
                    "temperature_k": temperature,
                    "new_by_horizon": int((current & ~initial).sum()),
                    "earlier_thresholds": int((earlier > 1e-8).sum()),
                    "max_advance_minutes": float(max(0, earlier.max())),
                }
                for checkpoint, base_count, variant_count in zip(
                    MINUTE_COLUMNS, base_counts, counts
                ):
                    record[f"baseline_{checkpoint}"] = base_count
                    record[f"reflection_{checkpoint}"] = variant_count
                summaries.append(record)
        print(
            f"Cascade comparison: {label} ({len(ids)} seeds × {len(TEMPERATURES)} temperatures)",
            flush=True,
        )
    verification = {
        "baseline_cascades_replayed": len(ids) * len(config["material_scenarios"]),
        "baseline_max_time_replay_error_model_units": max_replay_error,
        "reflection_cascades_dose_checked": len(sample_seeds)
        * len(variant_graphs)
        * len(config["material_scenarios"]),
        "reflection_max_threshold_error": max_dose_error,
    }
    return pd.DataFrame(summaries), verification


def main():
    config = yaml.safe_load(FIRE_CONFIG.read_text())
    building_path = FRAME_OUT / "selected-buildings.parquet"
    geometry_path = FRAME_OUT / "baseline/geometry.npz"
    snapshot_path = FRAME_OUT / "decay-snapshot.json"
    selected = gpd.read_parquet(building_path).sort_values("target_id").reset_index(drop=True)
    previous = json.loads(snapshot_path.read_text())
    ids = selected.target_id.tolist()
    assert ids == [row["target_id"] for row in previous["scene"]["buildings"]]
    assert selected.id.tolist() == [row["source_id"] for row in previous["scene"]["buildings"]]
    assert np.isclose(MINUTE_MARKS[-1], config["simulation"]["rounds"] * MINUTES_PER_MODEL_UNIT)
    with np.load(geometry_path) as data:
        base = dict(data)
    cosine, spectra, transmission = water_reflectance()
    reflected, hit_counts, audits, water_feature_count = trace_water(
        selected, config, base, cosine, spectra
    )
    factor = base["lateral_areas"][:, None] / base["receiving_areas"][None, :]
    added = reflected * factor
    summaries, verification = compare_cascades(
        ids, base["coupling"], added, previous, config, audits
    )

    OUT.mkdir(parents=True, exist_ok=True)
    audits.to_csv(OUT / "ray-audit.csv", index=False)
    summaries.to_csv(OUT / "seed-comparison.csv", index=False)
    angles = np.arange(0.0, 91.0)
    optics = pd.DataFrame({"angle_from_normal_deg": angles})
    for temperature, curve in spectra.items():
        optics[f"absorptance_{temperature}k"] = 1 - np.interp(
            np.cos(np.deg2rad(angles)), cosine, curve
        )
    optics.to_csv(OUT / "water-absorptance.csv", index=False)

    i, j = np.nonzero(hit_counts)
    ids_array = np.asarray(ids)
    edges = pd.DataFrame(
        {
            "source": ids_array[i],
            "target": ids_array[j],
            "reflected_ray_count": hit_counts[i, j],
            "direct_coupling": base["coupling"][i, j],
        }
    )
    for t, temperature in enumerate(TEMPERATURES):
        edges[f"additional_coupling_{temperature}k"] = added[t, i, j]
    edges.to_csv(OUT / "reflected-edges.csv", index=False)
    published_audit = pd.read_csv(FRAME_OUT / "baseline/ray_audit.csv")
    np.testing.assert_array_equal(audits.target_id, published_audit.target_id)
    np.testing.assert_array_equal(audits.ground_hits, published_audit.ground)
    write_json(
        OUT / "validation.json",
        {
            "scenario_id": OUT.name,
            "baseline_scenario_id": previous["scenario_id"],
            "building_count": len(ids),
            "water_feature_count_in_support": water_feature_count,
            "direct_ray_counts_exact": True,
            "ground_ray_counts_exact": True,
            **verification,
            "temperature_k": list(TEMPERATURES),
            "geometry_config": config["geometry"],
            "max_unabsorbed_fraction_at_illustrative_1cm_depth": transmission,
            "optical_data_url": "https://refractiveindex.info/database/data/main/H2O/nk/Hale.yml",
            "optical_data_doi": "10.1364/AO.12.000555",
            "water_surface_z_m_hypothetical": 0,
            "specular_bounces": 1,
            "seconds_per_model_unit": MINUTES_PER_MODEL_UNIT * 60,
            "input_sha256": {
                str(p.relative_to(ROOT)): sha256(p)
                for p in (
                    OPTICS,
                    WATER,
                    BUILDINGS,
                    FIRE_CONFIG,
                    building_path,
                    geometry_path,
                    snapshot_path,
                    FRAME_OUT / "baseline/ray_audit.csv",
                )
            },
        },
    )
    print(OUT, flush=True)


if __name__ == "__main__":
    main()
