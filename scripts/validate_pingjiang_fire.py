"""Independently check saved geometry, cascade timing and compact replay equivalence."""

import json
from datetime import datetime, timezone

import geopandas as gpd
import numpy as np
import pandas as pd
import yaml
from shapely.geometry import Point

from urban_fabric.rescue import ROOT, save_json, sha256


def main():
    c = yaml.safe_load((ROOT / "configs/pingjiang-fire-links.yaml").read_text())
    out = ROOT / "data/suzhou_old_city/fire_links" / c["scenario_id"]
    summary = json.loads((out / "run_summary.json").read_text())
    assert all(sha256(ROOT / path) == h for path, h in summary["source_hashes"].items())
    selected = (
        gpd.read_parquet(out / "selected_buildings.parquet")
        .sort_values("target_id")
        .reset_index(drop=True)
    )
    assert len(selected) == 166 and selected.id.is_unique and selected.target_id.is_unique
    original = gpd.read_parquet(ROOT / "data/suzhou_old_city/repaired/buildings.parquet").set_index(
        "id"
    )
    assert all(
        row.geometry.equals_exact(original.loc[row.id].geometry, 0) for row in selected.itertuples()
    )
    traces = json.loads((out / "simulations.json").read_text())
    compact = json.loads((out / "demo_data.json").read_text())
    checked = 0
    frames_checked = 0
    events_checked = 0
    initial_checks = 0
    network_checks = {}
    for layout in c["layouts"]:
        data = dict(np.load(out / layout / "geometry.npz"))
        F = data["F"]
        G = data["coupling"]
        areas = data["lateral_areas"]
        audit = pd.read_csv(out / layout / "ray_audit.csv")
        columns = [
            "linked_selected_hits",
            "self_occluded",
            "contact_unknown_blocked",
            "context_blocked",
            "ground",
            "escaped_or_range_limit",
        ]
        assert np.all(audit[columns].sum(axis=1) == audit.rays)
        assert np.all(audit.rays == 2 ** c["geometry"]["rays_exponent"])
        assert np.allclose(F, data["hit_counts"] / (2 ** c["geometry"]["rays_exponent"]))
        assert np.allclose(F.sum(axis=1), audit.linked_selected_hits / audit.rays)
        assert np.all(F >= 0) and np.all(F.sum(axis=1) <= 1 + 1e-12)
        assert np.allclose(G, F * areas[:, None] / data["receiving_areas"][None, :])
        assert np.all(data["roof_hit_counts"] <= data["hit_counts"])
        assert not np.any(np.diag(G))
        assert not np.any(G[data["contact_mask"]])
        assert np.isfinite(G).all()
        for mat, profile in c["material_scenarios"].items():
            for source_name, result in traces[layout][mat].items():
                expected = compact["simulations"][layout][mat][source_name]
                activation = np.asarray(result["activation_round"])
                seed = result["seed"]
                n = len(activation)
                assert len(activation) == 166 and activation[seed] == 0
                assert result["time_minutes"] is None
                assert expected["activation_round"] == result["activation_round"]
                for frame in result["frames"]:
                    t = frame["step"]
                    cap = np.where(activation >= 0, activation, t)
                    # Independent closed-form residence-time calculation at each target.
                    duration = np.maximum(
                        0,
                        np.minimum(
                            np.minimum(t, cap[None, :]),
                            activation[:, None] + c["simulation"]["active_lifetime_rounds"],
                        )
                        - activation[:, None],
                    )
                    duration[activation < 0] = 0
                    duration[:, seed] = 0
                    emission = np.full(n, profile["secondary_emitting_fraction"])
                    emission[seed] = c["simulation"]["forced_seed_emission_fraction"]
                    dose = (duration * emission[:, None] * G).sum(axis=0)
                    assert np.allclose(dose, frame["dose"], atol=1e-10)
                    state = np.where(
                        (activation >= 0) & (activation <= t),
                        np.where(t - activation < c["simulation"]["active_lifetime_rounds"], 1, 2),
                        0,
                    )
                    assert state.tolist() == frame["states"]
                    frames_checked += 1
                for event in result["events"]:
                    j = event["target"]
                    t = event["step"]
                    events_checked += 1
                    assert activation[j] == t and t > 0
                    assert event["cumulative_exposure"] + 1e-12 >= result["threshold"]
                    before = result["frames"][t - 1]["dose"][j]
                    assert before + 1e-12 < result["threshold"]
                    assert (
                        abs(
                            sum(v["exposure"] for v in event["contributors"])
                            - event["cumulative_exposure"]
                        )
                        < 1e-8
                    )
                    for contributor in event["contributors"]:
                        i = contributor["source"]
                        assert activation[i] >= 0 and activation[i] < activation[j]
                        assert G[i, j] > 0
                checked += 1
        for source_name in traces[layout]["timber"]:
            a = traces[layout]["timber"][source_name]["frames"][1]
            b = traces[layout]["masonry"][source_name]["frames"][1]
            assert a["states"] == b["states"] and np.allclose(a["dose"], b["dose"])
            initial_checks += 1
        network_checks[layout] = dict(
            emitted_fraction_row_max=float(F.sum(axis=1).max()),
            sampled_source_rays=int(audit.rays.sum()),
            contact_pairs=int(np.triu(data["contact_mask"], 1).sum()),
            energy_sample_categories_conserved=True,
        )
    df = pd.read_csv(out / "all_seed_summary.csv")
    assert len(df) == 664 and set(df.seed) == set(selected.target_id)
    for row in df.itertuples():
        assert traces[row.layout][row.material][row.seed]["final_activated"] == row.final_activated
    sensitivity = pd.read_csv(out / "sensitivity.csv")
    assert all(sensitivity.final_activated.between(1, 166))
    # Range sensitivity reuses the same Sobol source rays: a shorter horizon cannot
    # create a new first-hit selected link which did not exist at the longer horizon.
    short = dict(np.load(out / "short_range/geometry.npz"))
    long = dict(np.load(out / "baseline/geometry.npz"))
    assert np.all(short["hit_counts"] <= long["hit_counts"])
    # Numerical geometry records preserve actual first-hit endpoints and source IDs.
    geometry_examples_checked = 0
    for layout in c["layouts"]:
        variants = gpd.read_parquet(
            out
            / (
                "selected_buildings.parquet"
                if layout == "baseline"
                else "setback_buildings.parquet"
            )
        ).set_index("target_id")
        examples = json.loads((out / layout / "ray_examples.json").read_text())
        for example in examples:
            start = np.array(example["start_xyz_m"])
            end = np.array(example["end_xyz_m"])
            a = variants.loc[example["source"]]
            b = variants.loc[example["target"]]
            assert Point(start[:2]).distance(a.geometry.boundary) < 0.0001
            assert Point(end[:2]).distance(b.geometry) < 0.0001
            assert 0 <= start[2] <= a.height_extent_m
            assert -0.0001 <= end[2] <= b.height_extent_m + 0.0001
            assert np.linalg.norm(end - start) <= c["geometry"]["max_ray_length_m"] + 0.001
            geometry_examples_checked += 1
    result = dict(
        all_checks_passed=True,
        verified_at_utc=datetime.now(timezone.utc).isoformat(),
        source_hashes_unchanged=True,
        source_geometry_unchanged=True,
        selected_ids=166,
        cascades_checked=checked,
        frames_checked=frames_checked,
        activation_events_checked=events_checked,
        initial_source_equality_checks=initial_checks,
        geometry_examples_checked=geometry_examples_checked,
        compact_replay_dose_equivalence=True,
        short_range_first_hits_subset=True,
        network_checks=network_checks,
        actual_materials_verified=False,
        actual_fire_validation=False,
    )
    save_json(out / "validation.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
