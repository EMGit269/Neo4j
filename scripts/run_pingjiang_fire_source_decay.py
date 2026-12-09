"""Compare step expiry with smooth external-source decay for the existing 166 buildings."""

import csv
import hashlib
import json
import time
from pathlib import Path

import numpy as np
from render_pingjiang_fire_decay_site import render_pages

from urban_fabric.fire_links import simulate
from urban_fabric.fire_source_decay import cumulative_source, simulate_continuous

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/suzhou_old_city/fire_links/fire_links_20261202_v1"
GRAPH = ROOT / "outputs/fire_building_graph_20261203_v1"
OUT = ROOT / "outputs/fire_source_decay_20261206_v1"
PROFILES = {
    "box": {"label": "固定时长", "type": "box", "scale": 6.0},
    "decay-fast": {"label": "快衰减", "type": "exponential", "scale": 3.0},
    "decay": {"label": "等累计发射量衰减", "type": "exponential", "scale": 6.0},
    "decay-slow": {"label": "慢衰减", "type": "exponential", "scale": 12.0},
}


def audit_case(matrix, activation, seed, material, params, profile):
    """Re-evaluate every target against the sum of individually integrated sources."""
    times = np.sort(np.unique(activation[activation >= 0]))
    threshold = params["cumulative_exposure_threshold"]
    horizon = params["rounds"]
    strength = np.full(len(activation), material["secondary_emitting_fraction"])
    strength[seed] = params["forced_seed_emission_fraction"]
    check_times = np.r_[times, horizon]
    ages = np.where(activation[:, None] >= 0, check_times - activation[:, None], 0.0)
    source_integrals = (
        cumulative_source(ages, profile["type"], profile["scale"]) * strength[:, None]
    )
    cumulative = source_integrals.T @ matrix
    activated = activation >= 0
    not_source = activated.copy()
    not_source[seed] = False
    observed = cumulative[
        np.searchsorted(check_times, activation[not_source]), np.flatnonzero(not_source)
    ]
    maximum_error = float(np.max(np.abs(observed - threshold), initial=0))
    if maximum_error > 1e-9 or np.any(cumulative[-1, ~activated] >= threshold + 1e-10):
        raise AssertionError("Threshold or horizon validation failed")
    check_before = np.searchsorted(check_times, activation[not_source]) - 1
    if np.any(cumulative[check_before, np.flatnonzero(not_source)] >= threshold + 1e-10):
        raise AssertionError("An activation was missed before its event")
    return maximum_error


def simulate_reference_grid(matrix, seed, material, params, profile, step):
    """Independent uniform-time implementation for a small representative subset."""
    horizon = params["rounds"]
    threshold = params["cumulative_exposure_threshold"]
    activation = np.full(len(matrix), -1.0)
    activation[seed] = 0.0
    strengths = np.full(len(matrix), material["secondary_emitting_fraction"])
    strengths[seed] = params["forced_seed_emission_fraction"]
    dose = np.zeros(len(matrix))
    for index in range(round(horizon / step)):
        time_start = index * step
        time_end = (index + 1) * step
        emitted = activation >= 0
        age = time_start - activation[emitted]
        emission = strengths[emitted] * (
            cumulative_source(age + step, profile["type"], profile["scale"])
            - cumulative_source(age, profile["type"], profile["scale"])
        )
        dose += emission @ matrix[emitted]
        activation[(activation < 0) & (dose >= threshold - 1e-12)] = time_end
    return activation


def records(data, seed_ids, layouts, materials):
    for layout in layouts:
        for material in materials:
            for index, seed in enumerate(seed_ids):
                yield layout, material, index, seed, data[layout][material]


def main():
    started = time.monotonic()
    demo_path = DATA / "demo_data.json"
    graph_scene = GRAPH / "scene.json"
    demo = json.loads(demo_path.read_text())
    scene = json.loads(graph_scene.read_text())
    seed_ids = [b["target_id"] for b in scene["buildings"]]
    if seed_ids != [b["target_id"] for b in demo["scene"]["buildings"]]:
        raise ValueError("The geometry ordering must match the source calculations")
    params = demo["config"]["simulation"]
    layouts = tuple(demo["config"]["layouts"])
    materials = demo["config"]["material_scenarios"]
    geometry_inputs = {layout: DATA / layout / "geometry.npz" for layout in layouts}
    matrices = {layout: np.load(path)["coupling"] for layout, path in geometry_inputs.items()}
    for layout, matrix in matrices.items():
        edges = scene["potential"][layout]
        source_index = {target_id: i for i, target_id in enumerate(seed_ids)}
        reconstructed = np.zeros(matrix.shape)
        for edge in edges:
            start, end, value = edge
            i, j = source_index[start], source_index[end]
            reconstructed[i, j] = value
            edge[2] = float(matrix[i, j])
        np.testing.assert_allclose(matrix, reconstructed, rtol=0, atol=1e-15)
        np.testing.assert_array_equal(matrix > 0, reconstructed > 0)
    results = {layout: {m: {} for m in materials} for layout in layouts}
    csv_rows = []
    max_error = 0.0
    grid_checks = []
    legacy_checked = 0
    for layout, material, index, seed, subgroup in records(results, seed_ids, layouts, materials):
        matrix = matrices[layout]
        settings = materials[material]
        original = demo["simulations"][layout][material][seed]
        # Verify the original fixed-round snapshots against the original executable.
        legacy = simulate(matrix, index, settings, params, keep_contributions=False)
        if legacy["activation_round"] != original["activation_round"]:
            raise AssertionError(
                "Original simulation does not reproduce the saved activation rounds"
            )
        legacy_checked += 1
        curves = {"legacy": original["activation_round"]}
        outcomes = {}
        for profile_id, profile in PROFILES.items():
            activation = simulate_continuous(
                matrix, index, settings, params, profile["type"], profile["scale"]
            )
            max_error = max(
                max_error, audit_case(matrix, activation, index, settings, params, profile)
            )
            curves[profile_id] = activation.tolist()
            outcomes[profile_id] = int((activation >= 0).sum())
            if seed in ("T001", "T147", "T166") and layout == "baseline":
                reference = simulate_reference_grid(matrix, index, settings, params, profile, 0.01)
                if np.any((reference >= 0) & ((activation < 0) | (activation > reference + 1e-8))):
                    raise AssertionError("A continuous crossing later than the fine-grid reference")
                shared = (reference >= 0) & (activation >= 0)
                grid_checks.append(
                    {
                        "seed": seed,
                        "material": material,
                        "profile": profile_id,
                        "step": 0.01,
                        "continuous_count": outcomes[profile_id],
                        "grid_count": int((reference >= 0).sum()),
                        "max_shared_time_difference": float(
                            np.max(reference[shared] - activation[shared], initial=0)
                        ),
                    }
                )
        # Match the existing discrete result with a test of the continuous 6-unit comparison.
        old = np.asarray(original["activation_round"])
        box_time = np.asarray(curves["box"])
        if np.any((old >= 0) & ((box_time < 0) | (box_time > old + 1e-8))):
            raise AssertionError(
                "Continuous box cannot activate later than the rounded calculation"
            )
        subgroup[seed] = curves
        csv_rows.append(
            dict(
                layout=layout,
                material=material,
                seed=seed,
                legacy=original["final_activated"],
                **outcomes,
                decay_minus_box=outcomes["decay"] - outcomes["box"],
            )
        )
    OUT.mkdir(exist_ok=True, parents=True)
    with (OUT / "scenario-summary.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=csv_rows[0].keys())
        writer.writeheader()
        writer.writerows(csv_rows)
    profiles = {
        key: {
            **p,
            "integrated_to_infinity": p["scale"],
            "half_life": p["scale"] * np.log(2) if p["type"] == "exponential" else None,
        }
        for key, p in PROFILES.items()
    }
    decay_profiles = {
        key: value for key, value in profiles.items() if value["type"] == "exponential"
    }
    decay_runs = {
        layout: {
            material: {
                seed: {key: curves[key] for key in decay_profiles} for seed, curves in group.items()
            }
            for material, group in by_material.items()
        }
        for layout, by_material in results.items()
    }
    visual = {
        "scene": scene,
        "profiles": decay_profiles,
        "runs": decay_runs,
        "threshold": params["cumulative_exposure_threshold"],
        "initial_strength": params["forced_seed_emission_fraction"],
        "display_min": params["minimum_exposure_for_display"],
        "horizon": params["rounds"],
        "fractions": {key: row["secondary_emitting_fraction"] for key, row in materials.items()},
    }
    # Keep the reproducible comparison tables and publish a decay-only payload.
    visual["scene"] = {key: value for key, value in scene.items() if key != "source_lifetime"}
    snapshot = json.dumps(visual, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    (OUT / "decay-snapshot.json").write_text(snapshot)
    with (OUT / "decay-summary.csv").open("w", newline="") as stream:
        fields = ["layout", "material", "seed", *decay_profiles]
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(csv_rows)
    render_pages(snapshot, OUT)
    inputs = [demo_path, graph_scene, *geometry_inputs.values()]
    validation = {
        "building_count": len(seed_ids),
        "matched_comparisons": len(csv_rows),
        "continuous_runs_verified": len(csv_rows) * len(PROFILES),
        "legacy_runs_reproduced": legacy_checked,
        "largest_threshold_residual": max_error,
        "reference_grid_checks": grid_checks,
        "source_metadata": {
            str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs
        },
        "runtime_seconds": time.monotonic() - started,
    }
    (OUT / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=2))
    print(
        json.dumps(
            {key: value for key, value in validation.items() if key != "reference_grid_checks"},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
