# ruff: noqa: E501
"""Extend the existing fire model across the documented Pingjiang study window."""

import argparse
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import yaml
from build_pingjiang_fire_graph import write_json
from render_pingjiang_fire_decay_site import MINUTES_PER_MODEL_UNIT, render_pages
from run_pingjiang_fire import write_network
from run_pingjiang_fire_source_decay import PROFILES, audit_case
from scipy.sparse import csr_matrix

from urban_fabric.fire_links import exposure_network
from urban_fabric.pois import FIRE
from urban_fabric.rescue import sha256
from urban_fabric.rescue_dynamic import finite_geometry

ROOT = Path(__file__).resolve().parents[1]
CITY = ROOT / "data/suzhou_old_city"
SMALL = ROOT / "outputs/fire_source_decay_20261206_v1/decay-snapshot.json"
OLD_GEOMETRY = CITY / "fire_links/fire_links_20261202_v1/baseline/geometry.npz"
SCENARIO = "fire_decay_pingjiang_window_20261206_v1"
OUT = ROOT / "outputs" / SCENARIO
FRAME_SCENARIO = "fire_decay_pingjiang_frame_20261206_v1"
FRAME_OUT = ROOT / "outputs" / FRAME_SCENARIO
EXPANDED_IDS = OUT / "selected-ids.csv"
EXPANDED_GEOMETRY = OUT / "baseline/geometry.npz"
FIRE_CONFIG = ROOT / "configs/pingjiang-fire-links.yaml"
FACILITY_NOTES = ROOT / "configs/pingjiang-fire-facility-notes.yaml"
AREA = CITY / "rescue_prestudy/rescue_prestudy_20261201_v1/areas.parquet"
BUILDINGS = CITY / "repaired/buildings.parquet"
ROADS = CITY / "roads/street_segments.parquet"
WATER = CITY / "georeferenced/reference_osm_water.parquet"
CITY_WINDOW = CITY / "georeferenced/analysis_window.parquet"
POI_SOURCE = CITY / "osm_pois/source/osm_poi_window.osm"
POI_GEOMETRY = CITY / "osm_pois/source/osm_features_wgs84.parquet"
POI_EXCLUDED = CITY / "osm_pois/excluded.parquet"
POI_ACQUISITION = CITY / "osm_pois/source/acquisition.json"


def display_frame(window):
    return shapely.box(*window.buffer(28).bounds)


def project_area(small, full_frame=False):
    areas = gpd.read_parquet(AREA).set_index("id")
    window = areas.at["original_window", "geometry"]
    buildings = gpd.read_parquet(BUILDINGS).to_crs(areas.crs)
    if full_frame:
        window = display_frame(window)
        # A visible sliver at the frame edge still belongs to the entire source building.
        candidates = buildings.iloc[buildings.sindex.query(window, predicate="intersects")]
        selected = candidates[candidates.intersection(window).area > 0].copy()
        previous_ids = pd.read_csv(EXPANDED_IDS).set_index("id")["target_id"].to_dict()
    else:
        selected = buildings[buildings.representative_point().covered_by(window)].copy()
        previous_ids = {row["source_id"]: row["target_id"] for row in small["scene"]["buildings"]}
    selected = selected.sort_values("id")
    if not set(previous_ids).issubset(selected.id):
        raise ValueError("The expanded window must contain all original study buildings")
    last_extension = max(
        (int(id_[1:]) for id_ in previous_ids.values() if id_.startswith("X")), default=0
    )
    new_sources = selected.loc[~selected.id.isin(previous_ids), "id"]
    new_ids = {source: f"X{i:04d}" for i, source in enumerate(new_sources, last_extension + 1)}
    selected["target_id"] = selected.id.map(previous_ids | new_ids)
    selected = selected.sort_values("target_id").reset_index(drop=True)
    if (
        not selected.id.is_unique
        or not selected.target_id.is_unique
        or not selected.geometry.is_valid.all()
    ):
        raise ValueError("Invalid or duplicate selected buildings")
    if not (np.isfinite(selected.height_extent_m) & (selected.height_extent_m > 0)).all():
        raise ValueError("Missing source heights")
    return selected, buildings, window, areas.at["selection", "geometry"]


def calculate_geometry(small, out, full_frame, input_hashes):
    selected, buildings, window, _ = project_area(small, full_frame)
    config = yaml.safe_load(FIRE_CONFIG.read_text())
    params = {**config["geometry"], "sample_seed": config["sample_seed"]}
    reach = params["max_ray_length_m"] + 1
    support = selected.geometry.union_all().buffer(reach)
    context = buildings[buildings.intersects(support)].copy()
    print(
        f"{len(selected)} selected buildings, {len(context) - len(selected)} outside occluders",
        flush=True,
    )
    network = exposure_network(selected, context, params)
    old_count = len(small["scene"]["buildings"])
    assert network["target_ids"][:old_count] == [
        b["target_id"] for b in small["scene"]["buildings"]
    ]
    with np.load(OLD_GEOMETRY) as old:
        overlap = network["coupling"][:old_count, :old_count]
        np.testing.assert_array_equal(overlap, old["coupling"])
    if full_frame:
        previous_ids = pd.read_csv(EXPANDED_IDS)["target_id"].tolist()
        prior_count = len(previous_ids)
        assert network["target_ids"][:prior_count] == previous_ids
        with np.load(EXPANDED_GEOMETRY) as prior:
            np.testing.assert_array_equal(
                network["coupling"][:prior_count, :prior_count], prior["coupling"]
            )
    ray_audit = pd.DataFrame(network["ray_audit"])
    totals = ray_audit[
        [
            "linked_selected_hits",
            "self_occluded",
            "contact_unknown_blocked",
            "context_blocked",
            "ground",
            "escaped_or_range_limit",
        ]
    ].sum(axis=1)
    assert (totals == ray_audit.rays).all()
    assert np.isfinite(network["coupling"]).all() and (network["coupling"] >= 0).all()
    assert (
        not network["coupling"][network["contact_mask"]].any()
        and not np.diag(network["coupling"]).any()
    )
    write_network(out / "baseline", network)
    selected.to_parquet(out / "selected-buildings.parquet", index=False)
    selected[
        [
            "target_id",
            "id",
            "height_extent_m",
            "height_is_survey_verified",
            "footprint_requires_review",
        ]
    ].to_csv(out / "selected-ids.csv", index=False)
    report = {
        "buildings": len(selected),
        "original_buildings": old_count,
        "area_m2": window.area,
        "covers_full_display_frame": full_frame,
        "projected_bounds_m": list(window.bounds),
        "selection_rule": "positive footprint area in display frame"
        if full_frame
        else "footprint representative point within window",
        "wgs84_bounds": gpd.GeoSeries([window], crs=buildings.crs)
        .to_crs(4326)
        .total_bounds.tolist(),
        "crs": buildings.crs.to_wkt(),
        "coverage_from_model_boundary_m": float(
            window.distance(
                gpd.read_parquet(CITY_WINDOW).to_crs(buildings.crs).geometry.iloc[0].boundary
            )
        ),
        "outside_occluders": len(context) - len(selected),
        "rays_per_building": 2 ** params["rays_exponent"],
        "max_ray_length_m": params["max_ray_length_m"],
        "ray_counts_verified": True,
        "original_couplings_exactly_reproduced": True,
        "directed_edges": int(np.count_nonzero(network["coupling"])),
        "contact_review_pairs": len(network["contact_review"]),
        "footprints_requiring_review": int(selected.footprint_requires_review.sum()),
        "verified_heights": int(selected.height_is_survey_verified.sum()),
        "height_range_m": [
            float(selected.height_extent_m.min()),
            float(selected.height_extent_m.max()),
        ],
        "geometry_input_hashes": input_hashes,
    }
    if full_frame:
        report["prior_expanded_couplings_exactly_reproduced"] = prior_count
        report["buildings_crossing_display_frame"] = int((~selected.covered_by(window)).sum())
        report["representative_points_outside_display_frame"] = int(
            (~selected.representative_point().covered_by(window)).sum()
        )
    write_json(out / "geometry-verification.json", report)
    return report


def simulate_sparse(weights, seed, material, params, tau):
    """Advance to the next continuous threshold crossing using sparse outgoing updates."""
    horizon = params["rounds"]
    threshold = params["cumulative_exposure_threshold"]
    activation = np.full(weights.shape[0], -1.0)
    dose = np.zeros_like(activation)
    rate = np.zeros_like(activation)
    new = np.array([seed])
    now = 0.0
    while len(new):
        activation[new] = now
        for source in new:
            start, end = weights.indptr[source : source + 2]
            strength = (
                params["forced_seed_emission_fraction"]
                if source == seed
                else material["secondary_emitting_fraction"]
            )
            rate[weights.indices[start:end]] += strength * weights.data[start:end]
        pending = activation < 0
        budget = tau * rate
        gap = np.maximum(0, threshold - dose)
        fraction = np.full_like(dose, np.inf)
        np.divide(gap, budget, out=fraction, where=pending & (gap < budget))
        first = fraction.min()
        if not np.isfinite(first):
            break
        delta = -tau * np.log1p(-first)
        if now + delta > horizon:
            break
        dose[pending] += -budget[pending] * np.expm1(-delta / tau)
        rate *= np.exp(-delta / tau)
        now += delta
        tolerance = -np.expm1(-(delta + 1e-10) / tau)
        new = np.flatnonzero(pending & (fraction <= tolerance) & (dose >= threshold - 1e-12))
        if not len(new):
            raise ArithmeticError("No threshold crossing at the next event")
    return activation


def run_cascades(small, selected, matrix, config):
    params = config["simulation"]
    curve = PROFILES["decay"]
    tau = curve["scale"]
    ids = selected.target_id.tolist()
    count = len(ids)
    old_count = len(small["scene"]["buildings"])
    by_material = {}
    summaries = []
    largest_old_error = largest_new_error = 0.0
    audited = 0
    weights = csr_matrix(matrix)
    old_weights = weights[:old_count, :old_count].tocsr()
    sample_seeds = set(range(0, count, 90)) | {ids.index(small["scene"]["default_seed"]), count - 1}
    for label, material in config["material_scenarios"].items():
        output = {}
        for i, building in enumerate(ids):
            if i < old_count:
                previous = np.array(small["runs"]["baseline"][label][building]["decay"])
                old_run = simulate_sparse(old_weights, i, material, params, tau)
                np.testing.assert_allclose(previous, old_run, rtol=0, atol=1e-8)
                largest_old_error = max(
                    largest_old_error, float(np.max(np.abs(previous - old_run)))
                )
            activation = simulate_sparse(weights, i, material, params, tau)
            if i in sample_seeds:
                largest_new_error = max(
                    largest_new_error, audit_case(matrix, activation, i, material, params, curve)
                )
                audited += 1
            activated = activation >= 0
            first = activation[(activation > 0) & activated].min(initial=np.inf)
            minutes = activation * MINUTES_PER_MODEL_UNIT
            output[building] = {"decay": activation.tolist()}
            summaries.append(
                {
                    "material": label,
                    "seed": building,
                    "source_id": selected.at[i, "id"],
                    "first_secondary_minutes": first * MINUTES_PER_MODEL_UNIT
                    if np.isfinite(first)
                    else None,
                    "secondary_at_3_min": int((activated & (minutes <= 3.0)).sum() - 1),
                    "secondary_at_5_min": int((activated & (minutes <= 5.0)).sum() - 1),
                    "secondary_at_8_min": int((activated & (minutes <= 8.0)).sum() - 1),
                    "secondary_at_horizon": int(activated.sum() - 1),
                    "activated_at_horizon": int(activated.sum()),
                }
            )
        by_material[label] = output
        print(f"{label}: {len(output)} ignition runs", flush=True)
    return (
        by_material,
        pd.DataFrame(summaries),
        {
            "runs": count * len(by_material),
            "legacy_runs_reproduced": old_count * len(by_material),
            "maximum_legacy_time_error": largest_old_error,
            "expanded_runs_independently_dose_checked": audited,
            "maximum_expanded_threshold_error": largest_new_error,
        },
    )


def geometry_parts(layer, bounds, kinds):
    """Flatten only map display geometry after clipping to the display frame."""
    clipped = layer.iloc[layer.sindex.query(bounds, predicate="intersects")].intersection(bounds)
    for geom in clipped:
        for part in shapely.get_parts(geom):
            if part.geom_type in kinds and not part.is_empty:
                yield part


def build_scene(
    selected, buildings, window, previous, matrix, roads, water, default_seed, full_frame=False
):
    bounds = window if full_frame else display_frame(window)
    west, south, east, north = bounds.bounds
    origin = [west, south]
    ids = selected.target_id.tolist()
    scene_buildings = []
    for row in selected.itertuples():
        point_geometry = row.geometry.intersection(bounds) if full_frame else row.geometry
        point = point_geometry.representative_point()
        hull = row.geometry.convex_hull
        scene_buildings.append(
            {
                "target_id": row.target_id,
                "source_id": row.id,
                "original_uid": f"suzhou_old_city::Building::{row.id}",
                "height_m": float(row.height_extent_m),
                "height_field_verified": bool(row.height_is_survey_verified),
                "footprint_area_m2": float(row.geometry.area),
                "concavity": float(max(0.0, 1 - row.geometry.area / hull.area)),
                "compactness": float(row.isoperimetric_quotient),
                "elongation": float(row.elongation),
                "courtyard_ratio_status": "unknown",
                "geometry": finite_geometry(row.geometry, origin, 2),
                "positions": {"baseline": [round(point.x - west, 2), round(point.y - south, 2)]},
            }
        )
    context = buildings[~buildings.id.isin(selected.id)]
    scene = {
        "default_seed": default_seed,
        "layout_labels": {"baseline": "来源几何"},
        "potential": {
            "baseline": [[ids[i], ids[j], float(matrix[i, j])] for i, j in zip(*matrix.nonzero())]
        },
        "buildings": scene_buildings,
        "bounds": [0, 0, east - west, north - south],
        "context": [
            {"geometry": finite_geometry(geom, origin, 2)}
            for geom in geometry_parts(context, bounds, {"Polygon"})
        ],
        "roads": [
            {"geometry": finite_geometry(geom, origin, 2)}
            for geom in geometry_parts(roads, bounds, {"LineString"})
        ],
        "water": [
            finite_geometry(geom, origin, 2) for geom in geometry_parts(water, bounds, {"Polygon"})
        ],
    }
    if full_frame:
        if scene["context"]:
            raise ValueError("Every displayed building must be part of the full-frame graph")
        scene["full_display_frame"] = True
    else:
        scene["previous_boundary"] = finite_geometry(previous.boundary, origin, 2)
        scene["study_boundary"] = finite_geometry(window.boundary, origin, 2)
    return scene


def audit_pois(window, selected, out, scenario):
    crs = selected.crs
    tags_by_id = {}
    for _, item in ET.iterparse(POI_SOURCE, events=("end",)):
        if item.tag not in {"node", "way", "relation"}:
            continue
        tags = {tag.attrib["k"]: tag.attrib["v"] for tag in item.iterfind("tag")}
        if any(tags.get(key) in FIRE for key in ("amenity", "emergency", "building")) or any(
            term in text.lower()
            for key, text in tags.items()
            if key.startswith(("name", "official_name"))
            for term in ("消防", "消火栓", "救火", "fire station", "fire brigade", "fire hydrant")
        ):
            tags_by_id[f"osm:{item.tag}:{item.attrib['id']}"] = tags
        item.clear()
    raw = gpd.read_parquet(POI_GEOMETRY).set_index("osm_uid")
    excluded = gpd.read_parquet(POI_EXCLUDED).set_index("osm_uid")
    if set(tags_by_id) != set(excluded.index[excluded.filter_reason == "fire_facility"]):
        raise ValueError(
            f"Raw and excluded fire candidates require reconciliation: {list(tags_by_id)}"
        )
    source_rows = raw.loc[sorted(tags_by_id)].copy()
    source_rows = source_rows[source_rows.geometry.notna()].to_crs(crs)
    if len(source_rows) != len(tags_by_id):
        raise ValueError("A source facility is missing its original geometry")
    source_date = json.loads(POI_ACQUISITION.read_text())["snapshot_timestamp_utc"]
    rows = []
    for uid, row in source_rows.iterrows():
        tags = tags_by_id[uid]
        point = gpd.GeoSeries([row.geometry.representative_point()], crs=crs).to_crs(4326).iloc[0]
        rows.append(
            {
                "osm_uid": uid,
                "name": tags.get("name", ""),
                "facility_type": tags.get("emergency")
                or tags.get("amenity")
                or tags.get("building"),
                "geometry_type": row.geometry.geom_type,
                "lon": round(point.x, 7),
                "lat": round(point.y, 7),
                "intersects_pingjiang_window": bool(row.geometry.intersects(window)),
                "straight_line_to_window_m": round(row.geometry.distance(window), 1),
                "evidence_status": "source_recorded",
                "operational_status": "unknown",
                "source_snapshot_utc": source_date,
                "tags_json": json.dumps(tags, ensure_ascii=False, sort_keys=True),
                "geometry": row.geometry,
            }
        )
    notes = yaml.safe_load(FACILITY_NOTES.read_text()).get(scenario, {})
    by_id = selected.set_index("target_id")
    for building_id, note in notes.items():
        building = by_id.loc[building_id]
        if building.id != note["source_id"]:
            raise ValueError(f"The building reference for facility {building_id} changed")
        geometry = building.geometry
        point = (
            gpd.GeoSeries([geometry.intersection(window).representative_point()], crs=crs)
            .to_crs(4326)
            .iloc[0]
        )
        rows.append(
            {
                "facility_id": f"building:{building_id}",
                "building_id": building_id,
                "osm_uid": "",
                "name": note["name"],
                "facility_type": note["facility_type"],
                "geometry_type": geometry.geom_type,
                "lon": round(point.x, 7),
                "lat": round(point.y, 7),
                "intersects_pingjiang_window": True,
                "straight_line_to_window_m": 0.0,
                "evidence_status": "user_reported",
                "operational_status": "unknown",
                "source_snapshot_utc": "",
                "tags_json": "{}",
                "geometry": geometry,
            }
        )
    facilities = gpd.GeoDataFrame(rows, crs=crs)
    facilities.drop(columns="geometry").to_csv(out / "fire-facilities.csv", index=False)
    write_json(out / "fire-facilities.geojson", facilities.to_crs(4326).__geo_interface__)
    return facilities


def render_facilities(facilities, roads, water, window, previous, out):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    city = gpd.read_parquet(CITY_WINDOW).to_crs(facilities.crs)
    domain = city.geometry.iloc[0]
    ordered = facilities.sort_values(
        ["facility_type", "straight_line_to_window_m"], ascending=[False, True]
    )
    fig, axis = plt.subplots(figsize=(8, 7.7), layout="constrained")
    fig.patch.set_facecolor("#f4f4ec")
    city.plot(facecolor="#f4f4ec", edgecolor="#a0ada8", linewidth=1.1, ax=axis)
    gpd.GeoSeries(list(geometry_parts(water, domain, {"Polygon"})), crs=city.crs).plot(
        color="#a9ccd9", ax=axis
    )
    gpd.GeoSeries(list(geometry_parts(roads, domain, {"LineString"})), crs=city.crs).plot(
        color="#c9cfca", linewidth=0.48, ax=axis
    )
    gpd.GeoSeries([window], crs=city.crs).plot(
        facecolor="#73b9a555", edgecolor="#126f68", linewidth=1.45, ax=axis
    )
    previous_note = ""
    if previous is not None:
        gpd.GeoSeries([previous], crs=city.crs).boundary.plot(
            color="#526eaa", linestyle="--", linewidth=1.3, ax=axis
        )
        previous_note = "蓝色虚线为原 166 栋样区。"
    xmin, ymin, xmax, ymax = domain.bounds
    axis.set(xlim=(xmin - 95, xmax + 95), ylim=(ymin - 95, ymax + 95), aspect="equal")
    axis.set_axis_off()
    axis.annotate(
        "N",
        xy=(xmax - 145, ymax - 140),
        xytext=(xmax - 145, ymax - 420),
        ha="center",
        color="#334a48",
        arrowprops={"arrowstyle": "-|>", "color": "#334a48", "linewidth": 1.25},
    )
    axis.plot([xmin + 165, xmin + 665], [ymin + 155, ymin + 155], color="#334a48", linewidth=2)
    axis.text(xmin + 415, ymin + 240, "500 m", ha="center", color="#334a48", fontsize=9)
    table = []
    for i, row in enumerate(ordered.itertuples(), 1):
        point = row.geometry.representative_point()
        station = row.facility_type == "fire_station"
        color = "#a64b34" if station else "#256f95"
        axis.scatter(
            point.x,
            point.y,
            c=color,
            marker="s" if station else "o",
            s=180,
            edgecolors="white",
            linewidths=1.3,
            zorder=5,
        )
        axis.text(
            point.x,
            point.y,
            str(i),
            color="white",
            ha="center",
            va="center",
            fontsize=8,
            weight="bold",
            zorder=6,
        )
        name = escape(row.name or "未命名消火栓")
        if row.osm_uid:
            osm_url = "https://www.openstreetmap.org/" + "/".join(row.osm_uid.split(":")[1:])
            source_link = f'<a href="{osm_url}">{escape(row.osm_uid)}</a>'
        else:
            building_id = escape(row.building_id)
            source_link = f'<a href="graph.html?target={building_id}&amp;facility=building%3A{building_id}">用户补充 · {building_id}</a>'
        table.append(
            f'<tr><td><span class="marker" style="background:{color}">{i}</span></td><td>{name}</td>'
            f"<td>{source_link}</td><td>{row.straight_line_to_window_m:.0f} 米</td></tr>"
        )
    fig.savefig(out / "fire-facilities.png", dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)
    source_summary = "原始 OSM 快照记录 1 处消防救援站、4 处消火栓，均位于分析窗口外。"
    if facilities.evidence_status.eq("user_reported").any():
        source_summary += "窗口内另有用户补充的 X0829 消防站，位置取自建筑轮廓。"
    (out / "fire-facilities.html").write_text(
        """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>苏州古城 · 消防设施 POI</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f4ec;color:#203530;font:15px/1.6 Inter,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}main{max-width:1280px;margin:auto;padding:22px}h1{font-size:clamp(23px,3vw,34px);line-height:1.2;margin:0 0 8px}p{margin:6px 0}.links{display:flex;gap:14px;flex-wrap:wrap;margin:15px 0}a{color:#126f68}.layout{display:grid;grid-template-columns:1.2fr 1fr;gap:18px;align-items:start}figure{margin:0}img{display:block;width:100%;border:1px solid #c5d3c8;border-radius:6px}figcaption,.note{color:#445b53;font-size:13px;margin-top:8px}.panel{background:#fffefa;border:1px solid #c5d3c8;border-radius:6px;padding:12px;overflow:auto}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:7px 5px;border-bottom:1px solid #e2e8de}.marker{display:inline-grid;place-items:center;min-width:19px;height:19px;border-radius:4px;color:#fff;font-weight:650}@media(max-width:850px){.layout{grid-template-columns:1fr}main{padding:14px}}
</style></head><body><main>
<h1>苏州古城消防设施</h1><p>"""
        + source_summary
        + """</p>
<nav class="links"><a href="index.html">返回平江模拟</a><a href="fire-facilities.csv">记录表 CSV</a><a href="fire-facilities.geojson">设施几何 GeoJSON</a></nav>
<div class="layout"><figure><img src="fire-facilities.png" alt="古城消防设施位置与平江模拟窗口，编号对应右侧表格">
<figcaption>红色方形为消防救援站，蓝色圆形为消火栓。绿色为平江分析窗口。"""
        + previous_note
        + """站点编号放在原始面内作为展示位置。</figcaption></figure>
<section class="panel"><table><thead><tr><th>编号</th><th>名称</th><th>来源</th><th>距窗口直线距离</th></tr></thead><tbody>
"""
        + "\n".join(table)
        + """
</tbody></table><p class="note">OSM 记录取自项目保存的 2026-11-23 快照。车辆出入口、值守、供水和可用状态待核。距离量至窗口边界，窗口内记为 0 米。</p></section></div></main></body></html>"""
    )


def facility_counts(facilities):
    return {
        "fire_facilities_in_raw_poi": int(facilities.evidence_status.eq("source_recorded").sum()),
        "fire_facilities_user_reported": int(facilities.evidence_status.eq("user_reported").sum()),
        "fire_facilities_in_pingjiang": int(facilities.intersects_pingjiang_window.sum()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geometry-only", action="store_true")
    parser.add_argument("--reuse-geometry", action="store_true")
    parser.add_argument("--poi-only", action="store_true")
    parser.add_argument(
        "--full-frame",
        action="store_true",
        help="Use every building visible in the existing map frame",
    )
    args = parser.parse_args()
    out, scenario = (FRAME_OUT, FRAME_SCENARIO) if args.full_frame else (OUT, SCENARIO)
    out.mkdir(parents=True, exist_ok=True)
    small = json.loads(SMALL.read_text())
    geometry_inputs = (BUILDINGS, AREA, FIRE_CONFIG, OLD_GEOMETRY)
    if args.full_frame:
        geometry_inputs += (EXPANDED_IDS, EXPANDED_GEOMETRY)
    hashes = {str(p.relative_to(ROOT)): sha256(p) for p in geometry_inputs}
    if args.poi_only:
        selected, _, window, previous = project_area(small, args.full_frame)
        roads = gpd.read_parquet(ROADS).to_crs(selected.crs)
        water = gpd.read_parquet(WATER).to_crs(selected.crs)
        facilities = audit_pois(window, selected, out, scenario)
        render_facilities(
            facilities, roads, water, window, None if args.full_frame else previous, out
        )
        audit_path = out / "validation.json"
        if audit_path.is_file():
            audit = json.loads(audit_path.read_text())
            audit.update(facility_counts(facilities))
            audit["input_sha256"][str(FACILITY_NOTES.relative_to(ROOT))] = sha256(FACILITY_NOTES)
            write_json(audit_path, audit)
        return
    if args.reuse_geometry:
        report = json.loads((out / "geometry-verification.json").read_text())
        if report["geometry_input_hashes"] not in (
            hashes,
            {Path(p).name: h for p, h in hashes.items()},
        ):
            raise ValueError("Cached geometry inputs changed")
    else:
        report = calculate_geometry(small, out, args.full_frame, hashes)
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "crs"}, ensure_ascii=False
        ),
        flush=True,
    )
    if args.geometry_only:
        return
    selected, buildings, window, previous = project_area(small, args.full_frame)
    roads = gpd.read_parquet(ROADS).to_crs(selected.crs)
    water = gpd.read_parquet(WATER).to_crs(selected.crs)
    facilities = audit_pois(window, selected, out, scenario)
    render_facilities(facilities, roads, water, window, None if args.full_frame else previous, out)
    with np.load(out / "baseline/geometry.npz") as data:
        matrix = data["coupling"]
    config = yaml.safe_load(FIRE_CONFIG.read_text())
    print("Calculating continuous cascades", flush=True)
    by_material, summary, checks = run_cascades(small, selected, matrix, config)
    summary.to_csv(out / "decay-summary.csv", index=False, float_format="%.6f")
    snapshot = {
        "scenario_id": scenario,
        "area_label": "平江全显示窗口" if args.full_frame else "平江扩展区",
        "fire_facilities_page": "fire-facilities.html",
        "scene": build_scene(
            selected,
            buildings,
            window,
            previous,
            matrix,
            roads,
            water,
            small["scene"]["default_seed"],
            args.full_frame,
        ),
        "profiles": {"decay": small["profiles"]["decay"]},
        "runs": {"baseline": by_material},
        **{
            key: small[key]
            for key in ("threshold", "initial_strength", "display_min", "horizon", "fractions")
        },
    }
    snapshot_path = out / "decay-snapshot.json"
    write_json(snapshot_path, snapshot)
    render_pages(snapshot_path.read_text(), out)
    audit = {
        **report,
        **checks,
        **facility_counts(facilities),
        "scenario_id": scenario,
        "completed_utc": datetime.now(timezone.utc).isoformat(),
        "input_sha256": {
            **hashes,
            **{
                str(p.relative_to(ROOT)): sha256(p)
                for p in (
                    ROADS,
                    WATER,
                    CITY_WINDOW,
                    POI_SOURCE,
                    POI_GEOMETRY,
                    POI_EXCLUDED,
                    POI_ACQUISITION,
                    FACILITY_NOTES,
                    SMALL,
                )
            },
        },
    }
    write_json(out / "validation.json", audit)
    print(json.dumps(checks, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
