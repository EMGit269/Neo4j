"""Plot one stored fire case and audit Sobol sampling density without changing the graph."""

import json
from pathlib import Path

import geopandas as gpd
import matplotlib
import numpy as np
import pandas as pd
import yaml
from shapely import get_parts
from shapely.geometry import LineString, box

from urban_fabric.fire_links import PrismScene, sample_emission

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.font_manager import fontManager
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle

ROOT = Path(__file__).resolve().parents[1]
CITY = ROOT / "data/suzhou_old_city"
OUT = ROOT / "outputs/fire_ray_density_20261203_v1"
SOURCE = "T147"
SIZES = (4096, 16384, 65536)
RAY_PREFIX = 192


def load_scene():
    config = yaml.safe_load((ROOT / "configs/pingjiang-fire-links.yaml").read_text())
    geometry = config["geometry"]
    path = CITY / "fire_links" / config["scenario_id"]
    selected = (
        gpd.read_parquet(path / "selected_buildings.parquet")
        .sort_values("target_id")
        .reset_index(drop=True)
    )
    extent = selected.geometry.union_all().buffer(geometry["max_ray_length_m"] + 1)
    all_buildings = gpd.read_parquet(CITY / "repaired/buildings.parquet")
    context = all_buildings[all_buildings.intersects(extent)].drop_duplicates("id")
    scene_rows = pd.concat([selected, context[~context.id.isin(selected.id)]], ignore_index=True)
    scene = PrismScene(scene_rows.id, scene_rows.geometry, scene_rows.height_extent_m)
    return config, path, selected, scene_rows, scene


def cast_sample(source, scene, geometry, seed, n_selected, contact):
    origins, directions, area = sample_emission(
        source.geometry,
        float(source.height_extent_m),
        16,
        seed,
        geometry["start_offset_m"],
    )
    hits, distances, stop = scene.cast(origins, directions, geometry["max_ray_length_m"])
    targets = (hits >= 0) & (hits < n_selected) & (hits != source.name)
    targets[targets] = ~contact[hits[targets]]
    ends = origins + directions * np.where(np.isfinite(distances), distances, stop)[:, None]
    return origins, ends, hits, targets, area


def cross_section(axis, origin, endpoint, rows, source_index, target_index, ink):
    start = origin[:2]
    delta = endpoint[:2] - start
    span = np.linalg.norm(delta)
    unit = delta / span
    padding = 7.0
    start_plot = start - unit * padding
    end_plot = endpoint[:2] + unit * padding
    cut = LineString([start_plot, end_plot])
    for index in rows.sindex.query(cut, predicate="intersects"):
        row = rows.iloc[index]
        color = (
            "#bb765e"
            if index == source_index
            else "#6d9aaa"
            if index == target_index
            else "#d9dfda"
        )
        for piece in get_parts(row.geometry.intersection(cut)):
            if piece.geom_type != "LineString" or piece.length < 0.04:
                continue
            values = (np.array(piece.coords) - start) @ unit
            low, high = min(values), max(values)
            axis.add_patch(
                Rectangle(
                    (low, 0),
                    high - low,
                    row.height_extent_m,
                    facecolor=color,
                    edgecolor="#64786e",
                    linewidth=0.75,
                    alpha=0.52,
                )
            )
    axis.annotate(
        "",
        xy=(span, endpoint[2]),
        xytext=(0, origin[2]),
        arrowprops={"arrowstyle": "->", "lw": 2.1, "color": "#126986", "shrinkA": 0, "shrinkB": 0},
    )
    axis.scatter([0, span], [origin[2], endpoint[2]], color=["#ac4b36", "#126986"], s=23, zorder=5)
    axis.annotate(
        "外墙发射点",
        (0, origin[2]),
        xytext=(5, 13),
        textcoords="offset points",
        color=ink,
        fontsize=9,
    )
    axis.annotate(
        "首个命中点",
        (span, endpoint[2]),
        xytext=(-8, 13),
        textcoords="offset points",
        ha="right",
        color=ink,
        fontsize=9,
    )
    axis.set_xlim(-padding, span + padding)
    axis.set_ylim(
        0,
        max(
            float(rows.iloc[source_index].height_extent_m),
            float(rows.iloc[target_index].height_extent_m),
            endpoint[2],
            origin[2],
        )
        + 6,
    )
    axis.set_xlabel("沿射线平面投影的距离（m）")
    axis.set_ylabel("离地高度（m）")
    axis.grid(axis="y", color="#ebefed", linewidth=0.6)
    axis.set_axisbelow(True)


def render(scene_rows, source, sample, count_cube, target, sample_index):
    origins, ends, hits, is_target, _ = sample
    p = source.geometry.representative_point()
    limit = box(p.x - 41, p.y - 41, p.x + 41, p.y + 41)
    ink, blue, muted = "#263c40", "#126986", "#58706f"
    available = {font.name for font in fontManager.ttflist}
    plt.rcParams["font.family"] = next(
        (
            name
            for name in ("PingFang SC", "Microsoft YaHei", "Arial Unicode MS", "Heiti SC")
            if name in available
        ),
        "DejaVu Sans",
    )
    plt.rcParams.update(
        {
            "axes.unicode_minus": False,
            "text.color": ink,
            "axes.labelcolor": ink,
            "xtick.color": muted,
            "ytick.color": muted,
            "axes.edgecolor": "#d6dfdb",
        }
    )
    fig = plt.figure(figsize=(12.8, 8), dpi=155, facecolor="#ffffff", layout="constrained")
    grid = fig.add_gridspec(2, 2, width_ratios=[1, 1.06], height_ratios=[1.48, 1.0])
    plan = fig.add_subplot(grid[0, 0])
    section = fig.add_subplot(grid[0, 1])
    sensitivity = fig.add_subplot(grid[1, :])
    fig.suptitle(
        "平江 T147  ·  外部辐射射线与采样密度", x=0.035, ha="left", fontsize=20, fontweight="bold"
    )

    clip = scene_rows[scene_rows.intersects(limit)]
    clip.drop(index=[source.name, target], errors="ignore").plot(
        ax=plan, color="#e9eeea", edgecolor="#a7b5ae", linewidth=0.6
    )
    scene_rows.loc[[target]].plot(ax=plan, color="#cfe3e8", edgecolor="#4b8798", linewidth=1.0)
    scene_rows.loc[[source.name]].plot(ax=plan, color="#e9b8a6", edgecolor="#ac4b36", linewidth=1.1)
    points = np.stack([origins[:RAY_PREFIX, :2], ends[:RAY_PREFIX, :2]], axis=1)
    shown_hits = is_target[:RAY_PREFIX]
    plan.add_collection(
        LineCollection(points[~shown_hits], colors="#829691", alpha=0.26, linewidths=0.55, zorder=3)
    )
    plan.add_collection(
        LineCollection(points[shown_hits], colors=blue, alpha=0.61, linewidths=0.7, zorder=4)
    )
    plan.plot(
        [origins[sample_index, 0], ends[sample_index, 0]],
        [origins[sample_index, 1], ends[sample_index, 1]],
        color="#055466",
        lw=2.2,
        zorder=6,
    )
    plan.scatter(
        [origins[sample_index, 0], ends[sample_index, 0]],
        [origins[sample_index, 1], ends[sample_index, 1]],
        c=["#ac4b36", blue],
        s=15,
        zorder=7,
    )
    for index in [source.name, target]:
        row = scene_rows.iloc[index]
        location = row.geometry.representative_point()
        plan.text(
            location.x,
            location.y + 2,
            row.target_id,
            color=ink,
            fontsize=10,
            fontweight="bold",
            ha="center",
            zorder=8,
            bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.74, "pad": 0.7},
        )
    plan.set_xlim(limit.bounds[0], limit.bounds[2])
    plan.set_ylim(limit.bounds[1], limit.bounds[3])
    plan.set_aspect("equal")
    plan.set_xticks([])
    plan.set_yticks([])
    x, y = limit.bounds[0] + 4, limit.bounds[1] + 4
    plan.plot([x, x + 10], [y, y], color=ink, lw=1.7, zorder=8)
    plan.text(x + 5, y + 1.4, "10 m", ha="center", fontsize=8, zorder=8)
    plan.legend(
        handles=[
            Line2D([], [], color=blue, label="首击选区内其他建筑并计入"),
            Line2D([], [], color="#829691", label="其余终点"),
        ],
        loc="upper right",
        framealpha=0.91,
        facecolor="white",
        edgecolor="none",
        fontsize=8,
    )
    plan.set_title(
        f"A  平面投影 · 原计算的前 {RAY_PREFIX} 条（局部）", loc="left", fontsize=12, pad=7
    )

    target_name = scene_rows.iloc[target].target_id
    cross_section(
        section, origins[sample_index], ends[sample_index], scene_rows, source.name, target, ink
    )
    section.set_title(
        f"B  加粗射线的垂直剖面 · T147 → {target_name}", loc="left", fontsize=12, pad=7
    )
    length = np.linalg.norm(ends[sample_index] - origins[sample_index])
    section.text(
        0.98,
        0.96,
        f"射线长度 {length:.1f} m",
        transform=section.transAxes,
        ha="right",
        va="top",
        fontsize=9,
        color=muted,
    )

    fractions = count_cube / np.array(SIZES)[None, :, None] * 100
    overall = fractions.sum(axis=2)
    point_to_target = fractions[:, :, target]
    ticks = np.arange(len(SIZES))
    for values, color, label in [
        (overall, blue, "计入选区其他楼栋的总比例"),
        (point_to_target, "#a85438", f"首击 {target_name} 的比例"),
    ]:
        sensitivity.fill_between(
            ticks, values.min(axis=0), values.max(axis=0), alpha=0.15, color=color
        )
        sensitivity.plot(ticks, values[0], "o-", lw=1.9, color=color, label=label, markersize=5)
        for x, value in zip(ticks, values[0]):
            sensitivity.annotate(
                f"{value:.2f}%",
                (x, value),
                xytext=(0, 9),
                textcoords="offset points",
                ha="center",
                fontsize=9,
                color=color,
            )
    sensitivity.set_xlim(-0.22, 2.22)
    sensitivity.set_ylim(0, overall.max() * 1.21)
    sensitivity.set_xticks(ticks, [f"{n:,}" for n in SIZES])
    sensitivity.set_xlabel("同一栋源建筑的发射样本数")
    sensitivity.set_ylabel("占该源全部样本（%）")
    sensitivity.set_title(
        "C  采样加密 · 实线为原序列，阴影为 4 次扰动采样的范围", loc="left", fontsize=12, pad=7
    )
    sensitivity.grid(axis="y", color="#ebefed", linewidth=0.6)
    sensitivity.legend(loc="lower right", frameon=False, fontsize=9)
    fig.savefig(OUT / "pingjiang-radiation-rays.png", facecolor="white", dpi=155)
    plt.close(fig)


def main():
    OUT.mkdir(exist_ok=True, parents=True)
    config, path, selected, rows, scene = load_scene()
    stored = np.load(path / "baseline/geometry.npz")
    source = selected.loc[selected.target_id.eq(SOURCE)].iloc[0]
    geometry = config["geometry"]
    seed = config["sample_seed"] + source.name
    counts = []
    for rep in range(4):
        sample = cast_sample(
            source,
            scene,
            geometry,
            seed + rep * 100_000,
            len(selected),
            stored["contact_mask"][source.name],
        )
        if rep == 0:
            original = sample
        _, _, hits, is_target, _ = sample
        counts.append(
            [np.bincount(hits[:n][is_target[:n]], minlength=len(selected)) for n in SIZES]
        )
    counts = np.asarray(counts)
    if not np.array_equal(counts[0, 0], stored["hit_counts"][source.name]):
        raise ValueError("Original 4096-ray hit row does not match the existing scenario.")
    first_counts = counts[0, 0]
    target = int(np.argmax(first_counts))
    sample_index = int(
        np.flatnonzero(original[3][:RAY_PREFIX] & (original[2][:RAY_PREFIX] == target))[0]
    )
    render(rows, source, original, counts, target, sample_index)
    fractions = counts / np.array(SIZES)[None, :, None]
    totals = fractions.sum(axis=2)
    reference = fractions[:, -1].mean(axis=0)
    largest_difference = int(np.argmax(np.abs(fractions[0, 0] - reference)))
    small = (first_counts > 0) & (first_counts <= 2)
    new = (first_counts == 0) & (counts[0, -1] > 0)
    stats = {
        "layout": "baseline",
        "source": SOURCE,
        "source_seed": int(seed),
        "seed_step": 100_000,
        "scene_prisms": len(rows),
        "counts_match_saved_baseline": True,
        "drawn_ray_prefix": RAY_PREFIX,
        "highlighted_ray": {
            "ray_index": sample_index,
            "target": selected.iloc[target].target_id,
            "origin_xyz_m": original[0][sample_index].tolist(),
            "hit_xyz_m": original[1][sample_index].tolist(),
        },
        "sizes": SIZES,
        "original_sequence_total_hits": counts[0].sum(axis=1).tolist(),
        "original_sequence_largest_target_hits": counts[0, :, target].tolist(),
        "largest_target": selected.iloc[target].target_id,
        "total_fraction_four_scrambles": totals.tolist(),
        "largest_target_fraction_four_scrambles": fractions[:, :, target].tolist(),
        "baseline_edges_with_one_or_two_hits": int(small.sum()),
        "targets_detected_along_original_sequence": np.count_nonzero(counts[0], axis=1).tolist(),
        "new_targets_at_65536_along_original_sequence": int(new.sum()),
        "max_individual_target_baseline_minus_mean_65536_abs_pp": float(
            abs(fractions[0, 0, largest_difference] - reference[largest_difference]) * 100
        ),
        "max_individual_target_id": selected.iloc[largest_difference].target_id,
    }
    (OUT / "sampling-audit.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False))
    print(json.dumps(stats, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
