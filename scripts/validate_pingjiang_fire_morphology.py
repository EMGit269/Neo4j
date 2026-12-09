"""Independent geometry/accounting and synchronous replay validation."""

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy import sparse
from shapely.geometry import LineString, Point, shape

from urban_fabric.fire_morphology import simulate_patches

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/suzhou_old_city/fire_morphology/fire_morphology_20261203_v1"


def independent_replay(
    k, patches, seed, profile, params, threshold_factor=1, power_mode="fixed_initial_total"
):
    n = len(patches)
    activation = np.full(n, -1, int)
    activation[seed] = 0
    dose = np.zeros(n)
    frames = []
    for t in range(params["rounds"] + 1):
        active = (activation >= 0) & (t - activation < params["active_lifetime_rounds"])
        frames.append((activation.copy(), dose.copy()))
        if t == params["rounds"]:
            break
        source = np.zeros(n)
        source[active] = profile["secondary_emitting_fraction"]
        if active[seed]:
            source[seed] = (
                params["initial_reference_area_m2"] / patches[seed]["area_m2"]
                if power_mode == "fixed_initial_total"
                else 1
            )
        incoming = np.zeros(n)
        coo = k.tocoo()
        np.add.at(incoming, coo.col, source[coo.row] * coo.data)
        for j, p in enumerate(patches):
            if activation[j] < 0:
                dose[j] += incoming[j]
                if (
                    p["kind"] == "facade"
                    and dose[j] >= params["cumulative_exposure_threshold"] * threshold_factor
                ):
                    activation[j] = t + 1
    return activation, dose, frames


def main():
    audit = json.loads((DATA / "input_audit.json").read_text())
    demo = json.loads((DATA / "demo_data.json").read_text())
    params = demo["config"]["simulation"]
    source = (
        ROOT / "data/suzhou_old_city/fire_links/fire_links_20261202_v1/selected_buildings.parquet"
    )
    assert hashlib.sha256(source.read_bytes()).hexdigest() == audit["source_sha256"]
    original = gpd.read_parquet(source).set_index("id")
    real = gpd.read_parquet(DATA / "real_selected_buildings.parquet")
    assert real.id.is_unique and all(
        row.geometry.equals_exact(original.loc[row.id].geometry, 0) for row in real.itertuples()
    )
    metrics = pd.read_csv(DATA / "building_morphology.csv")
    assert len(metrics) == 166 and metrics.target_id.is_unique
    assert (
        metrics.courtyard_wd.isna().all()
        and metrics.courtyard_hw.isna().all()
        and metrics.enclosed_ring_count.sum() == 0
    )
    patch_count = ray_count = link_count = trace_count = frame_count = sample_check = 0
    conservation = []
    max_mapping_error = 0.0
    cases = [("real", demo["real"])] + [(q["name"], q) for q in demo["controls"]]
    abs_checks = []
    for name, d in cases:
        path = DATA / "real" if name == "real" else DATA / "controls" / name
        patches = json.loads((path / "patches.json").read_text())
        f = sparse.load_npz(path / "F.npz")
        counts = sparse.load_npz(path / "counts.npz")
        k = sparse.load_npz(path / "coupling.npz")
        a = np.array([p["area_m2"] for p in patches])
        roof = np.array([p["kind"] == "roof_sink" for p in patches])
        nrays = 2 ** (
            demo["config"]["geometry"]["rays_exponent"]
            if name == "real"
            else demo["config"]["controlled_geometry"]["rays_exponent"]
        )
        assert (
            np.isfinite(k.data).all()
            and np.all(k.data >= 0)
            and np.allclose(f.data, counts.data / nrays)
        )
        expected = sparse.diags(a) @ f @ sparse.diags(1 / a)
        diff = expected - k
        assert diff.nnz == 0 or np.max(np.abs(diff.data)) < 1e-12
        assert (
            f[roof].nnz == 0
            and not np.any(f.diagonal())
            and np.max(np.asarray(f.sum(axis=1))) <= 1 + 1e-10
        )
        rows = pd.read_csv(path / "ray_audit.csv")
        categories = [x for x in rows.columns if x not in ["patch", "rays"]]
        assert (rows[categories].sum(axis=1) == rows.rays).all()
        assert int(
            rows[["same_building_facade", "other_building_facade", "roof_sink"]].sum().sum()
        ) == int(counts.sum())
        net_audit = json.loads((path / "network_audit.json").read_text())
        max_mapping_error = max(max_mapping_error, net_audit["max_mapping_error_m"])
        assert net_audit["max_mapping_error_m"] < 1e-5
        geoms = {i: shape(b["geometry"]) for i, b in enumerate(d["buildings"])}
        for bi, b in enumerate(d["buildings"]):
            gp = geoms[bi]
            total = sum(
                p["area_m2"] for p in patches if p["building"] == bi and p["kind"] == "facade"
            )
            assert abs(total - gp.length * b["height"]) < 1e-5
        # Every saved exact hit must lie on its named facade plane or roof.
        rays = json.loads((path / "ray_examples.json").read_text())
        for ray in rays:
            q = patches[ray["target"]]
            endpoint = np.array(ray["end"])
            sample_check += 1
            if q["kind"] == "facade":
                assert q["z0"] - 1e-6 <= endpoint[2] <= q["z1"] + 1e-6
                assert LineString([q["start"], q["end"]]).distance(Point(endpoint[:2])) < 1e-5
            else:
                assert abs(endpoint[2] - q["z0"]) < 1e-6
        for record in d["traces"].values():
            material = next(
                m
                for m, p in demo["config"]["materials"].items()
                if p["secondary_emitting_fraction"] == record["material_fraction"]
            )
            profile = demo["config"]["materials"][material]
            activation, dose, frames = independent_replay(
                k, patches, record["seed"], profile, params
            )
            assert (
                activation.tolist() == record["activation_round"]
                and int((activation >= 0).sum()) == record["final_activated"]
            )
            # Check the compressed UI dose reconstruction for every frame.
            for t, (_, actual_dose) in enumerate(frames):
                cumulative = np.zeros(len(patches))
                coo = k.tocoo()
                for i, j, value in zip(coo.row, coo.col, coo.data):
                    start = record["activation_round"][i]
                    if start < 0:
                        continue
                    end = (
                        t
                        if record["activation_round"][j] < 0
                        else min(t, record["activation_round"][j])
                    )
                    steps = max(0, min(end - start, params["active_lifetime_rounds"]))
                    source_power = (
                        params["initial_reference_area_m2"] / patches[i]["area_m2"]
                        if i == record["seed"]
                        else profile["secondary_emitting_fraction"]
                    )
                    cumulative[j] += steps * source_power * value
                assert np.allclose(cumulative, actual_dose, atol=1e-10)
                frame_count += 1
            assert np.all(np.asarray(record["activation_round"])[roof] == -1)
            trace_count += 1
        # Direct same-building links are explicitly ablated on exactly the same network.
        coo = k.tocoo()
        keep = np.array(
            [patches[i]["building"] != patches[j]["building"] for i, j in zip(coo.row, coo.col)],
            dtype=bool,
        )
        ablated = sparse.csr_matrix((coo.data[keep], (coo.row[keep], coo.col[keep])), shape=k.shape)
        for seed in d["seeds"]:
            for material, profile in demo["config"]["materials"].items():
                r = simulate_patches(ablated, patches, seed, profile, params)
                ref = d["traces"][f"{seed}|{material}"]
                abs_checks.append(
                    dict(
                        case=name,
                        seed_patch=seed,
                        material=material,
                        with_same_building=ref["final_activated"],
                        without_same_building=r["final_activated"],
                        difference=ref["final_activated"] - r["final_activated"],
                        with_buildings=ref["final_buildings"],
                        without_buildings=r["final_buildings"],
                    )
                )
        patch_count += len(patches)
        ray_count += int(rows.rays.sum())
        link_count += f.nnz
        conservation.append(
            dict(case=name, rays=int(rows.rays.sum()), facade_sources=len(rows), links=f.nnz)
        )
    table = pd.read_csv(DATA / "scenario_summary.csv")
    assert (
        len(table) == audit["scenarios"]
        and not table.duplicated(
            ["case", "seed_patch", "material", "power_mode", "threshold_factor"]
        ).any()
    )
    # Validate EVERY parameter scenario independently, not just nominal browser traces.
    for name, group in table.groupby("case"):
        path = DATA / "real" if name == "real" else DATA / "controls" / name
        patches = json.loads((path / "patches.json").read_text())
        k = sparse.load_npz(path / "coupling.npz")
        for row in group.itertuples():
            activation, _, _ = independent_replay(
                k,
                patches,
                row.seed_patch,
                demo["config"]["materials"][row.material],
                params,
                row.threshold_factor,
                row.power_mode,
            )
            assert int((activation >= 0).sum()) == row.activated_patches
            assert (
                len({patches[i]["target_id"] for i in np.flatnonzero(activation >= 0)})
                == row.activated_buildings
            )
            area = sum(patches[i]["area_m2"] for i in np.flatnonzero(activation >= 0))
            assert abs(area - row.activated_facade_area_m2) < 1e-7
            assert (
                abs(area - patches[row.seed_patch]["area_m2"] - row.secondary_facade_area_m2) < 1e-7
            )
    # All independently resampled and finer-grid networks must also conserve rays.
    sensitivity_rays = 0
    sensitivity_networks = 0
    for subdir in ["sensitivity", "resolution"]:
        for path in sorted((DATA / subdir).iterdir()):
            f = sparse.load_npz(path / "F.npz")
            k = sparse.load_npz(path / "coupling.npz")
            counts = sparse.load_npz(path / "counts.npz")
            patches = json.loads((path / "patches.json").read_text())
            a = np.array([p["area_m2"] for p in patches])
            rows = pd.read_csv(path / "ray_audit.csv")
            categories = [x for x in rows.columns if x not in ["patch", "rays"]]
            assert (rows[categories].sum(axis=1) == rows.rays).all()
            assert int(
                rows[["same_building_facade", "other_building_facade", "roof_sink"]].sum().sum()
            ) == int(counts.sum())
            assert np.isfinite(k.data).all() and np.all(k.data >= 0)
            nrays = int(rows.rays.iloc[0])
            assert np.allclose(f.data, counts.data / nrays)
            diff = sparse.diags(a) @ f @ sparse.diags(1 / a) - k
            assert not diff.nnz or np.max(np.abs(diff.data)) < 1e-12
            sensitivity_rays += int(rows.rays.sum())
            sensitivity_networks += 1
    controls = json.loads((DATA / "controlled_shapes.geojson").read_text())
    for feature in controls["features"]:
        assert abs(shape(feature["geometry"]).area - 400) < 1e-8
    for name in ["square", "rectangle"]:
        f = sparse.load_npz(DATA / "controls" / name / "F.npz")
        assert f.nnz == 0
    assert sparse.load_npz(DATA / "controls/u-10/F.npz").nnz > 0
    ab = pd.DataFrame(abs_checks)
    ab.to_csv(DATA / "same_building_ablation.csv", index=False)
    result = dict(
        status="passed",
        source_geometry_unchanged=True,
        source_ids_checked=len(real),
        morphology_rows_checked=len(metrics),
        patches_checked=patch_count,
        nominal_rays_checked=ray_count,
        geometry_links_checked=link_count,
        ray_examples_checked=sample_check,
        max_facade_assignment_error_m=max_mapping_error,
        nominal_traces_independently_replayed=trace_count,
        ui_frames_checked=frame_count,
        all_parameter_scenarios_checked=len(table),
        ablation_scenarios=len(ab),
        equal_area_controls_checked=9,
        ray_conservation=conservation,
        sensitivity_networks_checked=sensitivity_networks,
        sensitivity_rays_checked=sensitivity_rays,
        all_activated_area_metrics_checked=True,
        real_courtyard_ratios_left_unknown=True,
        physical_validation=False,
    )
    (DATA / "validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    audit["stage"] = "independent numerical validation passed; physical calibration not performed"
    (DATA / "input_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
