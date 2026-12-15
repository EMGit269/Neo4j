"""Cross-screen the dated Pingjiang decay graph and the two-station travel scenarios."""

import argparse
import json
from pathlib import Path

import geopandas as gpd
import networkx as nx
import numpy as np
import pandas as pd
import shapely
from render_pingjiang_fire_decay_site import MINUTES_PER_MODEL_UNIT
from run_pingjiang_fire_combined import compare_stations
from shapely.geometry import box

from urban_fabric.fire_source_decay import cumulative_source
from urban_fabric.rescue import ROOT, save_json, sha256

FIRE = "fire_decay_pingjiang_frame_20261206_v1"
TRAVEL = "fire_combined_pingjiang_frame_20261207"
OUTPUT = ROOT / "outputs/fire_joint_screening_20261214_v1"
MATERIALS = ("masonry", "timber")
WINDOWS = (3, 5, 8)
PRIMARY = 5
PERCENTILE = 0.8
CATEGORIES = [
    "波及多且到达慢",
    "波及多、到达较快",
    "其他到达较慢",
    "其他到达较快",
    "波及多、接驳待核",
    "其他接驳待核",
]
PALETTE = ["#b52e3c", "#e99a38", "#38758a", "#d3dcd9", "#8660a2", "#ada9bc"]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def load_fire(directory):
    graph = read_json(directory / "decay-graph-export.json")
    snapshot = read_json(directory / "decay-snapshot.json")
    meta = read_json(directory / "validation.json")
    check(
        snapshot["scenario_id"] == graph["scenario_id"] == meta["scenario_id"] == FIRE,
        "Fire exports belong to different scenarios",
    )
    check(
        graph["source_digest"] == sha256(directory / "decay-snapshot.json"),
        "Snapshot differs from the source of the graph export",
    )
    scene = snapshot["scene"]
    shapes = gpd.read_parquet(directory / "selected-buildings.parquet").set_index("target_id")
    ids = [row["target_id"] for row in scene["buildings"]]
    check(
        shapes.index.is_unique
        and set(ids) == set(shapes.index)
        and len(ids) == len(shapes) == meta["buildings"],
        "Invalid building identities",
    )
    frame = shapes.loc[ids, ["id", "area_m2", "footprint_requires_review"]].rename(
        columns={"id": "source_id", "area_m2": "footprint_m2"}
    )
    frame.index.name = "building_id"
    for rows in (scene["buildings"], graph["buildings"]):
        check(
            len(ids) == len(rows)
            and {b["target_id"]: b["source_id"] for b in rows} == frame.source_id.to_dict(),
            "Source ID mismatch in fire data",
        )
    frame["crosses_frame"] = ~shapes.geometry.covered_by(box(*meta["projected_bounds_m"]))
    network = nx.DiGraph()
    network.add_nodes_from(ids)
    network.add_weighted_edges_from(
        (e["source"], e["target"], e["coupling"]) for e in graph["edges"]
    )
    check(
        network.number_of_edges() == len(graph["edges"]) == meta["directed_edges"]
        and set(network.nodes) == set(ids)
        and not nx.number_of_selfloops(network)
        and all(e["layout"] == "baseline" and e["coupling"] > 0 for e in graph["edges"]),
        "Unexpected edge or duplicate direction",
    )
    nx.set_node_attributes(network, frame.footprint_m2.to_dict(), "area")
    edges = scene["potential"]["baseline"]
    check(
        len(edges) == len(graph["edges"])
        and all(network[u][v]["weight"] == w for u, v, w in edges),
        "Export and snapshot disagree",
    )
    frame["out_degree"] = pd.Series(dict(network.out_degree))
    frame["in_degree"] = pd.Series(dict(network.in_degree))
    reference = pd.read_csv(directory / "decay-summary.csv").set_index(["material", "seed"])
    check(
        reference.index.is_unique and len(reference) == len(graph["runs"]) == 2 * len(ids),
        "Incomplete fire runs",
    )
    early = {mat: {} for mat in MATERIALS}
    saved_events = 0
    # The counterfactual retains the original forced source and switches off secondary emission.
    for minute in WINDOWS:
        integral = cumulative_source(
            minute / MINUTES_PER_MODEL_UNIT, "exponential", snapshot["profiles"]["decay"]["scale"]
        )
        solo = {
            u: {
                v
                for v, attrs in network[u].items()
                if snapshot["initial_strength"] * attrs["weight"] * integral
                >= snapshot["threshold"]
            }
            for u in ids
        }
        frame[f"source_only_{minute}"] = pd.Series({u: len(others) for u, others in solo.items()})
        for mat in MATERIALS:
            scenarios = [run for run in graph["runs"] if run["material"] == mat]
            check(
                len(scenarios) == len(ids) and {run["seed"] for run in scenarios} == set(ids),
                "Missing or duplicate ignition scenarios",
            )
            incoming = dict.fromkeys(ids, 0)
            rows = {}
            for run in scenarios:
                seed = run["seed"]
                check(
                    run["profile"] == "decay"
                    and run["layout"] == "baseline"
                    and run["tau"] == snapshot["profiles"]["decay"]["scale"]
                    and run["threshold"] == snapshot["threshold"]
                    and run["initial_strength"] == snapshot["initial_strength"]
                    and run["secondary_strength"] == snapshot["fractions"][mat],
                    "Incompatible decay parameters",
                )
                if minute == WINDOWS[0]:
                    events = {e["target"]: e["time"] for e in run["events"]}
                    check(
                        len(events) == len(run["events"])
                        and events.pop(seed) == 0
                        and events.keys() <= network.nodes
                        and all(0 < t <= run["horizon"] + 1e-9 for t in events.values()),
                        "Invalid seed or event",
                    )
                    saved_events += len(events) + 1
                    original = reference.loc[(mat, seed)]
                    check(
                        original.source_id == frame.at[seed, "source_id"]
                        and len(events) == original.secondary_at_horizon,
                        "Wrong run summary",
                    )
                    first = min(events.values()) * MINUTES_PER_MODEL_UNIT if events else np.nan
                    check(
                        np.isclose(
                            first,
                            original.first_secondary_minutes,
                            rtol=0,
                            atol=5.1e-7,
                            equal_nan=True,
                        ),
                        "First event mismatch",
                    )
                    early[mat][seed] = sorted(
                        [
                            (target, time * MINUTES_PER_MODEL_UNIT)
                            for target, time in events.items()
                            if time * MINUTES_PER_MODEL_UNIT <= max(WINDOWS)
                        ],
                        key=lambda pair: (pair[1], pair[0]),
                    )
                targets = [u for u, t in early[mat][seed] if t <= minute]
                expected = reference.at[(mat, seed), f"secondary_at_{minute}_min"]
                check(
                    len(targets) == expected and solo[seed].issubset(targets),
                    f"Count or source-only inconsistency for {seed}, {mat}, {minute}",
                )
                for u in targets:
                    incoming[u] += 1
                rows[seed] = {
                    f"{mat}_n{minute}": len(targets),
                    f"{mat}_area{minute}_m2": sum(network.nodes[u]["area"] for u in targets),
                    f"{mat}_extra{minute}": len(targets) - len(solo[seed]),
                }
            frame = frame.join(pd.DataFrame.from_dict(rows, orient="index"), validate="one_to_one")
            frame[f"{mat}_received{minute}"] = pd.Series(incoming)
            check(
                sum(incoming.values()) == frame[f"{mat}_n{minute}"].sum(),
                "Incoming and outgoing event counts disagree",
            )
    frame["first_secondary_min"] = reference.xs("timber").first_secondary_minutes
    np.testing.assert_allclose(
        frame.first_secondary_min,
        reference.xs("masonry").first_secondary_minutes.reindex(ids),
        equal_nan=True,
    )
    for mat in MATERIALS:
        frame[f"{mat}_horizon"] = reference.xs(mat).secondary_at_horizon
    return frame, scene, early, saved_events


def load_travel(v5, v3, fire):
    routes = pd.read_parquet(v5 / "routes.parquet")
    check(
        len(routes) == 4 * len(fire)
        and not routes.duplicated(["building_id", "facility_id", "mode"]).any()
        and set(routes["mode"]) == {"car_run", "motorcycle_run"}
        and set(routes.facility_id) == {"building:X0829", "osm:way:1269048032"}
        and routes.building_id.map(fire.source_id).eq(routes.source_id).all(),
        "Incomplete two-station itineraries or inconsistent source IDs",
    )
    best = compare_stations(routes).set_index("building_id").sort_index()
    reference = pd.read_csv(v5 / "fastest-two-stations.csv").set_index("building_id").sort_index()
    pd.testing.assert_frame_equal(best, reference, check_dtype=False, check_exact=False, atol=1e-7)
    detail = [
        "motor_seconds",
        "stop_seconds",
        "run_seconds",
        "run_m",
        "run_overlap_assumed_m",
        "reference_gap_m",
        "reference_frontage_flags",
        "to_gap_m",
        "nearest_inventory_name",
        "stop_node_id",
        "stop_wkt",
        "to_boundary_wkt",
        "to_road_wkt",
        "to_street_segment",
    ]
    best = best.join(
        routes.set_index(["building_id", "facility_id", "mode"])[detail],
        on=["building_id", "facility_id", "mode"],
        validate="one_to_one",
    )
    routed = best.status.isin(["routed", "same_site"])
    check(
        routed.equals(best.seconds.notna())
        and best.loc[~routed].status.eq("needs_frontage_review").all(),
        "Invalid access status",
    )
    np.testing.assert_allclose(
        best.seconds,
        best.motor_seconds + best.stop_seconds + best.run_seconds,
        equal_nan=True,
        atol=1e-7,
    )
    np.testing.assert_allclose(
        best.loc[~routed].reference_road_seconds,
        routes.groupby("building_id").reference_road_seconds.min().loc[~routed],
    )
    check((best.loc[~routed].reference_gap_m >= 0).all(), "Missing reference road distances")
    before = pd.read_csv(v3 / "fastest-two-stations.csv").set_index("building_id")
    check(
        before.index.is_unique and set(before.index) == set(best.index),
        "Different targets in the conservative access scenario",
    )
    best["v3_seconds"] = before.seconds
    best["v3_status"] = before.status
    best["route_endpoint"] = np.where(routed, "建筑外缘代理点", "道路参考点")
    best.loc[best.status == "same_site", "route_endpoint"] = "消防站同址"
    best["running_share"] = best.run_seconds / best.seconds.replace(0, np.nan)
    return fire.join(best, validate="one_to_one")


def map_routes(frame, travel, origin):
    """Prepare display polylines. Keep unverified routes at their reference road."""
    paths = {}

    def coords(g):
        return np.round(shapely.get_coordinates(g.simplify(0.1)) - origin, 2).tolist()

    for status, filename in (
        ("routed", "route-lines.parquet"),
        ("needs_frontage_review", "reference-route-lines.parquet"),
    ):
        lines = gpd.read_parquet(travel / filename)
        keys = ["building_id", "facility_id", "mode"]
        rows = frame[frame.status == status].reset_index()
        selected = rows.merge(lines, on=keys, validate="one_to_one", suffixes=("", "_map"))
        check(len(selected) == len(rows), "Missing route geometry")
        for row in selected.itertuples():
            last = row.run.coords[-1]
            check(
                np.allclose(row.motor.coords[-1], row.run.coords[0], atol=1e-5, rtol=0),
                "Disconnected motor and running sections",
            )
            if status == "routed":
                endpoint = shapely.from_wkt(row.to_road_wkt)
                outer = shapely.from_wkt(row.to_boundary_wkt)
                check(
                    np.isclose(row.run.length + row.to_gap_m, row.run_m)
                    and np.isclose(endpoint.distance(outer), row.to_gap_m),
                    "Route length does not match road and frontage lengths",
                )
            else:
                endpoint = row.endpoint
                outer = None
                check(
                    np.isclose(row.seconds_map, row.reference_road_seconds),
                    "Reference road time mismatch",
                )
            check(np.allclose(last, endpoint.coords[0], atol=1e-5, rtol=0), "Endpoint mismatch")
            paths[row.building_id] = {
                "drive": coords(row.motor),
                "run": coords(row.run),
                "gap": [coords(endpoint)[0], coords(outer)[0]] if outer is not None else [],
                "overlap": [coords(g) for g in row.overlap.geoms]
                if row.overlap is not None
                else [],
            }
    check(set(paths) == set(frame.index[frame.status != "same_site"]), "Route set mismatch")
    return paths


def classify(frame, minute, q):
    cuts = {}
    for mat in MATERIALS:
        series = frame[f"{mat}_n{minute}"]
        cuts[mat] = int(np.ceil(series.quantile(q)))
    slow_seconds = frame.seconds.quantile(q)
    masonry = frame[f"masonry_n{minute}"].ge(cuts["masonry"])
    timber = frame[f"timber_n{minute}"].ge(cuts["timber"])
    high = masonry & timber
    slow = frame.seconds.ge(slow_seconds)
    unknown = frame.seconds.isna()
    group = pd.Series(
        np.select([unknown & high, unknown, high & slow, high, slow], [4, 5, 0, 1, 2], default=3),
        index=frame.index,
    )
    stats = dict(
        minute=minute,
        percentile=q,
        masonry_cut=cuts["masonry"],
        timber_cut=cuts["timber"],
        travel_cut_seconds=slow_seconds,
        high_masonry=int(masonry.sum()),
        high_timber=int(timber.sum()),
        both_fire=int(high.sum()),
        slow=int(slow.sum()),
        both_and_slow=int((group == 0).sum()),
        one_material_and_slow=int(((masonry ^ timber) & slow).sum()),
        both_and_unknown=int((group == 4).sum()),
        masonry_and_slow=int((masonry & slow).sum()),
        timber_and_slow=int((timber & slow).sum()),
    )
    return group, stats


def screen(frame):
    sensitivity = []
    for minute in WINDOWS:
        for q in (0.75, PERCENTILE, 0.85, 0.90):
            group, stats = classify(frame, minute, q)
            sensitivity.append(stats)
            if q == PERCENTILE:
                frame[f"class_{minute}"] = group
            if q == 0.90 and minute == PRIMARY:
                frame["p90_joint_5"] = group.eq(0)
                frame["p90_both_networks_5"] = group.eq(0) & frame.v3_seconds.ge(
                    stats["travel_cut_seconds"]
                )
    main = next(
        row for row in sensitivity if row["minute"] == PRIMARY and row["percentile"] == PERCENTILE
    )
    frame["class_name"] = frame.class_5.map(dict(enumerate(CATEGORIES)))
    frame["windows_selected"] = frame[[f"class_{w}" for w in WINDOWS]].eq(0).sum(axis=1)
    frame["v3_slow_fixed_cut"] = frame.v3_seconds.ge(main["travel_cut_seconds"]).astype("boolean")
    frame.loc[frame.v3_seconds.isna(), "v3_slow_fixed_cut"] = pd.NA
    frame["both_networks_all_windows"] = frame.windows_selected.eq(
        len(WINDOWS)
    ) & frame.v3_slow_fixed_cut.fillna(False)
    frame["material_sensitive_5"] = frame.masonry_n5.ge(main["masonry_cut"]) ^ frame.timber_n5.ge(
        main["timber_cut"]
    )
    return pd.DataFrame(sensitivity), main


def blocks(frame, path):
    if not path.is_file():
        return None
    relation = pd.read_parquet(path)
    primary = relation.loc[relation.primary_assignment].set_index("object_id")
    check(primary.index.is_unique, "Ambiguous primary assignment")
    frame["block_id"] = frame.source_id.map(primary.block_id)
    grouping = frame.assign(
        complete=frame.seconds.notna(),
        joint=frame.class_5.eq(0),
        fire_review=frame.class_5.eq(4),
        all_windows=frame.windows_selected.eq(3),
    )
    return (
        grouping.groupby("block_id", dropna=False)
        .agg(
            buildings=("source_id", "size"),
            complete=("complete", "sum"),
            joint=("joint", "sum"),
            fire_review=("fire_review", "sum"),
            all_windows=("all_windows", "sum"),
            both_networks=("both_networks_all_windows", "sum"),
        )
        .sort_values(["joint", "buildings"], ascending=False)
    )


def describe(frame):
    correlations = {}
    for mat in MATERIALS:
        early = frame[f"{mat}_n5"]
        correlations[mat] = {
            "early_vs_travel": early.corr(frame.seconds, method="spearman"),
            "early_vs_out_degree": early.corr(frame.out_degree, method="spearman"),
            "early_vs_affected_footprint": early.corr(frame[f"{mat}_area5_m2"], method="spearman"),
            "five_minute_events": early.sum(),
            "additional_events_with_secondary_emission": frame[f"{mat}_extra5"].sum(),
        }
    return correlations


def payload(frame, scene, early, sensitivity, paths):
    values = frame.reset_index().to_json(orient="records", force_ascii=False, double_precision=9)
    buildings = json.loads(values)
    for row, shape in zip(buildings, scene["buildings"], strict=True):
        uid = row["building_id"]
        check(uid == shape["target_id"], "Invalid building order on map")
        row["geometry"] = shape["geometry"]
        row["point"] = shape["positions"]["baseline"]
        row["events"] = {mat: early[mat][uid] for mat in MATERIALS}
        row["route"] = paths.get(uid)
    return {
        "buildings": buildings,
        "water": scene["water"],
        "roads": scene["roads"],
        "bounds": scene["bounds"],
        "colors": PALETTE,
        "labels": CATEGORIES,
        "cuts": {
            str(r.minute): r._asdict()
            for r in sensitivity.itertuples(index=False)
            if r.percentile == PERCENTILE
        },
    }


def csv(frame, path, index=True):
    frame.to_csv(path, index=index, encoding="utf-8-sig", float_format="%.9g")


def inspection_list(frame):
    """Compact field sheet for the primary intersection and unresolved frontage cases."""
    rows = frame.loc[frame.class_5.isin([0, 4])].copy()
    rows = rows.sort_values(
        [
            "class_5",
            "both_networks_all_windows",
            "p90_both_networks_5",
            "windows_selected",
            "seconds",
            "masonry_n5",
            "timber_n5",
        ],
        ascending=[True, False, False, False, False, False, False],
    )
    flags = rows.reference_frontage_flags.fillna("")

    def notes(row):
        checks = []
        if row.footprint_requires_review:
            checks.append("建筑轮廓待核")
        if row.crosses_frame:
            checks.append("跨研究边界")
        if row.run_overlap_assumed_m > 0:
            checks.append("核查道路与建筑叠压")
        if pd.isna(row.seconds):
            checks.append("核实入口和末段")
            for bit, name in [
                ("other_building", "穿其他建筑"),
                ("water", "触水"),
                ("grade", "高差待核"),
            ]:
                if bit in flags[row.name]:
                    checks.append(name)
            if row.reference_gap_m > 35:
                checks.append("参考点距楼超过35米")
        return "、".join(checks) or "核实下车点和实际入口"

    return pd.DataFrame(
        {
            "建筑编号": rows.index,
            "5模型分钟分类": rows.class_name,
            "三时窗两路网均入选": rows.both_networks_all_windows.map({True: "是", False: ""}),
            "5模型分钟两路网均达第90百分位": rows.p90_both_networks_5.map({True: "是", False: ""}),
            "全砖混波及栋数": rows.masonry_n5,
            "全木结构波及栋数": rows.timber_n5,
            "全木结构次生源增量": rows.timber_extra5,
            "最快到楼秒数": rows.seconds.round(2),
            "对照路网到楼秒数": rows.v3_seconds.round(2),
            "最快组合起点": rows.facility_name,
            "终点": rows.route_endpoint,
            "到楼跑步米数含接驳": rows.run_m.round(1),
            "待核建筑仅到道路秒数": rows.reference_road_seconds.where(rows.seconds.isna()).round(2),
            "待核建筑参考点距楼米数": rows.reference_gap_m.where(rows.seconds.isna()).round(1),
            "踏勘提示": rows.apply(notes, axis=1),
            "模拟下车点编号": rows.stop_node_id,
            "原始建筑ID": rows.source_id,
        }
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=ROOT, help="Project with dated exports")
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()
    out = args.out.resolve()
    base = args.data_root.resolve()
    fire = base / "outputs" / FIRE
    travel = base / "outputs" / f"{TRAVEL}_v5"
    alternate = base / "outputs" / f"{TRAVEL}_v3"
    block_file = base / "data/suzhou_old_city/integrated/building_block_relations.parquet"
    files = [
        fire / "decay-graph-export.json",
        fire / "decay-snapshot.json",
        fire / "decay-summary.csv",
        fire / "selected-buildings.parquet",
        fire / "validation.json",
        travel / "routes.parquet",
        travel / "fastest-two-stations.csv",
        alternate / "fastest-two-stations.csv",
        travel / "route-lines.parquet",
        travel / "reference-route-lines.parquet",
    ]
    if block_file.exists():
        files.append(block_file)
    fingerprints = {str(p.relative_to(base)): sha256(p) for p in files}
    fire_data, scene, early, events = load_fire(fire)
    frame = load_travel(travel, alternate, fire_data)
    origin = read_json(fire / "validation.json")["projected_bounds_m"][:2]
    paths = map_routes(frame, travel, origin)
    sensitivity, main_cut = screen(frame)
    block_table = blocks(frame, block_file)
    focus = frame.loc[frame.class_5.eq(0)].sort_values(
        ["both_networks_all_windows", "windows_selected", "seconds"], ascending=False, kind="stable"
    )
    review = frame[frame.class_5.eq(4)].sort_values(
        ["masonry_n5", "timber_n5"], ascending=False, kind="stable"
    )
    stops = (
        focus.groupby("stop_node_id")
        .agg(
            joint=("source_id", "size"),
            all_tests=("both_networks_all_windows", "sum"),
            median_run_m=("run_m", "median"),
            median_seconds=("seconds", "median"),
            proxy_wkt=("stop_wkt", "first"),
            buildings=("source_id", lambda ids: "|".join(sorted(ids.index))),
        )
        .sort_values("joint", ascending=False)
    )
    check(stops.joint.sum() == len(focus), "Missing stop proxies")
    check(
        len(frame) == 1406
        and frame.index.is_unique
        and frame.source_id.is_unique
        and frame.class_5.between(0, 5).all(),
        "Incorrect membership",
    )
    check(
        frame.loc[frame.class_5.ge(4), "seconds"].isna().all()
        and frame.loc[frame.class_5.lt(4), "seconds"].notna().all(),
        "Reference road and building times mixed",
    )
    stats = describe(frame)
    audit = {
        "dataset": FIRE,
        "travel": travel.name,
        "alternative": alternate.name,
        "provenance": "Dated graph export and route tables, offline",
        "inputs_sha256": fingerprints,
        "buildings": len(frame),
        "directed_edges": frame.out_degree.sum(),
        "runs": len(frame) * 2,
        "activation_records_including_seed": events,
        "minutes_per_model_unit": MINUTES_PER_MODEL_UNIT,
        "primary": main_cut,
        "travel_status": frame.status.value_counts().to_dict(),
        "group_counts": frame.class_name.value_counts().to_dict(),
        "graph": stats,
        "all_three_windows": focus.windows_selected.eq(3).sum(),
        "both_networks_all_windows": focus.both_networks_all_windows.sum(),
        "also_p90_both_networks_at_five": focus.index[
            focus.both_networks_all_windows & focus.p90_both_networks_5
        ].tolist(),
        "overlap_flagged_in_joint": focus.run_overlap_assumed_m.gt(0).sum(),
        "v3_no_connection_in_joint": focus.v3_seconds.isna().sum(),
        "v3_also_slow_in_joint": focus.v3_slow_fixed_cut.sum(),
        "map_routes": len(paths),
        "joint_stop_proxies": len(stops),
        "checks": [
            "source ID match across geometry, graph, summaries and four routes",
            "snapshot SHA-256 and directed weights",
            "all 2812 run counts at 3, 5, 8 and horizon",
            "source-only target subset and event conservation",
            "station comparison recomputed",
            "travel leg sums and reference time minima",
            "unknown frontage excluded from arrival times",
            "route geometry connections, approach length and road endpoints",
        ],
    }
    check(
        all(sha256(base / name) == digest for name, digest in fingerprints.items()),
        "Input changed during analysis",
    )
    out.mkdir(parents=True, exist_ok=True)
    save_json(out / "audit.json", audit)
    csv(frame, out / "buildings.csv")
    csv(focus, out / "joint-priority.csv")
    csv(stops, out / "transfer-points.csv")
    csv(focus[focus.both_networks_all_windows], out / "consistent-cases.csv")
    csv(frame[frame.material_sensitive_5 & frame.class_5.eq(2)], out / "one-material-slow.csv")
    csv(review, out / "frontage-review.csv")
    csv(inspection_list(frame), out / "inspection.csv", index=False)
    csv(sensitivity, out / "sensitivity.csv", index=False)
    if block_table is not None:
        csv(block_table, out / "blocks.csv")
    print((out / "audit.json").read_text())
    template = ROOT / "web/pingjiang-fire-screening.html"
    page = template.read_text()
    data = payload(frame, scene, early, sensitivity, paths)
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    check(page.count("__SCREENING_DATA__") == 1, "Invalid page template")
    (out / "index.html").write_text(
        page.replace("__SCREENING_DATA__", encoded.replace("</", "<\\/"))
    )
    print("Written to", out)


if __name__ == "__main__":
    main()
