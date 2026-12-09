"""Render the independent external-exposure result as a four-panel comparison."""

from pathlib import Path

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.colors as colors
import matplotlib.patheffects as path_effects
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.ticker import MaxNLocator
from shapely.geometry import box


def render_maps(targets, source, bounds, config, audit, out, root):
    font_path = Path("/System/Library/Fonts/Hiragino Sans GB.ttc")
    if font_path.is_file():
        font_manager.fontManager.addfont(font_path)
        matplotlib.rcParams["font.family"] = [
            font_manager.FontProperties(fname=font_path).get_name(),
            "DejaVu Sans",
        ]
        matplotlib.rcParams["font.weight"] = 300
    else:
        matplotlib.rcParams["font.family"] = ["Noto Sans CJK SC", "DejaVu Sans"]
    targets = gpd.GeoDataFrame(targets, geometry="geometry", crs=targets.crs)
    source = gpd.GeoSeries([source.geometry], crs=targets.crs)
    water = gpd.read_parquet(root / config["water"]).to_crs(targets.crs)
    point_x, point_y, _ = audit["flame_point_model_xyz_m"]
    near_bounds = (point_x - 95, point_y - 90, point_x + 95, point_y + 90)
    extent = box(*near_bounds).intersection(box(*bounds))
    nearby = targets.iloc[targets.sindex.query(extent, predicate="intersects")]
    nearby_water = water.iloc[water.sindex.query(extent, predicate="intersects")].clip(extent)
    radiation_peak = audit["radiation_peak_kw_m2_without_shield"]
    speed = config["wind_speeds_m_s"][1]
    speed_label = f"{speed:g}ms"
    wind = next(row for row in audit["wind"] if row["speed_m_s"] == speed)
    panels = [
        (
            "辐射 · 忽略邻栋遮挡",
            "max_total_kw_m2_without_shield",
            r"最大立面热通量 ($\mathrm{kW/m^2}$)",
            "inferno",
            radiation_peak,
        ),
        (
            "辐射 · 计算邻栋遮挡",
            "max_total_kw_m2_with_shield",
            r"最大立面热通量 ($\mathrm{kW/m^2}$)",
            "inferno",
            radiation_peak,
        ),
        (
            f"羽流 · 风速 {speed:g} m/s",
            f"plume_max_floor_delta_k_{speed_label}",
            "层中心最高温升 (K)",
            "plasma",
            wind["maximum_proxy_floor_delta_k"],
        ),
        (
            f"飞火 · 风速 {speed:g} m/s",
            f"firebrand_conditional_landing_mass_{speed_label}",
            "单颗飞火落入轮廓的条件概率 (%)",
            "viridis",
            100 * wind["maximum_single_footprint_landing_mass"],
        ),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(10, 10), layout="constrained")
    fig.set_facecolor("#f7f7f2")
    fig.suptitle("平江 · Himoto 与 Tanaka（2008）外部热作用试算", fontsize=17, weight=600)
    for ax, (title, field, label, cmap, limit) in zip(axes.ravel(), panels):
        ax.set_title(title, fontsize=12, loc="left", pad=8)
        ax.set_facecolor("#f7f7f2")
        if len(nearby_water):
            nearby_water.plot(ax=ax, color="#d4e8ed", linewidth=0)
        nearby.plot(ax=ax, color="#dedfd9", edgecolor="#f7f7f2", linewidth=0.35)
        values = nearby[field].to_numpy()
        if field.startswith("firebrand"):
            values = values * 100
        norm = colors.PowerNorm(0.42, vmin=0, vmax=max(limit, 1e-6))
        visible = np.isfinite(values) & (values > norm.vmax * 0.0001)
        if visible.any():
            nearby.iloc[visible].assign(exposure=values[visible]).plot(
                column="exposure",
                ax=ax,
                cmap=cmap,
                norm=norm,
                edgecolor="#f7f7f2",
                linewidth=0.3,
            )
        source.plot(ax=ax, color="#f7f7f2", edgecolor="#202928", linewidth=1.25)
        ax.scatter(
            [point_x],
            [point_y],
            marker="*",
            s=63,
            c="#148c91",
            edgecolor="white",
            linewidth=0.6,
            zorder=4,
        )
        ax.annotate(
            config["source_target_id"],
            (point_x, point_y),
            xytext=(6, 4),
            textcoords="offset points",
            fontsize=8,
            color="#202928",
            zorder=5,
        )
        left, bottom, right, top = extent.bounds
        ax.set(xlim=(left, right), ylim=(bottom, top), aspect="equal")
        ax.axis("off")
        ax.plot([left + 6, left + 26], [bottom + 8] * 2, color="#202928", linewidth=1.4)
        ax.text(left + 16, bottom + 10, "20 m", ha="center", fontsize=7)
        north = ax.annotate(
            "N",
            xy=(right - 8, top - 5),
            xytext=(right - 8, top - 17),
            ha="center",
            fontsize=8,
            arrowprops={"arrowstyle": "->", "linewidth": 0.9},
        )
        halo = [path_effects.withStroke(linewidth=2.6, foreground="#f7f7f2")]
        north.set_path_effects(halo)
        north.arrow_patch.set_path_effects(halo)
        mappable = matplotlib.cm.ScalarMappable(norm=norm, cmap=cmap)
        bar = fig.colorbar(
            mappable, ax=ax, orientation="horizontal", shrink=0.68, fraction=0.055, pad=0.008
        )
        bar.set_label(label, fontsize=9)
        bar.locator = MaxNLocator(4)
        bar.update_ticks()
        bar.ax.tick_params(labelsize=7)
        bar.outline.set_visible(False)
    fig.supxlabel(
        "星号为假设窗外火焰点。灰色表示零值、极小值或未计算值。\n"
        "图示为局部，数值覆盖全窗口。飞火按单颗飞火的落点计算。",
        fontsize=9,
        color="#394846",
    )
    fig.savefig(out / "exposure-map.png", dpi=170, facecolor=fig.get_facecolor())
    plt.close(fig)
