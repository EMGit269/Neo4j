"""Build the standalone station-to-building route map."""

import argparse
import json

import geopandas as gpd
import pandas as pd
import shapely
from run_pingjiang_fire_expanded import FRAME_OUT, ROOT, WATER
from run_pingjiang_fire_travel import OUT, ROAD_DIR

from urban_fabric.rescue_dynamic import finite_geometry


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--combined", action="store_true")
    group.add_argument("--emergency-pedestrian", action="store_true")
    group.add_argument("--screen-frontage", action="store_true")
    group.add_argument("--narrow-running", action="store_true")
    group.add_argument("--osm-overlap", action="store_true")
    args = parser.parse_args()
    screen_frontage = args.screen_frontage or args.narrow_running or args.osm_overlap
    combined = args.combined or args.emergency_pedestrian or screen_frontage
    directory = OUT
    if combined:
        from run_pingjiang_fire_combined import combined_configuration, compare_stations

        _, directory = combined_configuration(
            args.emergency_pedestrian, screen_frontage, args.narrow_running, args.osm_overlap
        )
    targets = gpd.read_parquet(FRAME_OUT / "selected-buildings.parquet")
    states = pd.read_parquet(directory / "routes.parquet")
    lines = gpd.read_parquet(directory / "route-lines.parquet")
    origins = gpd.read_parquet(directory / "origins.parquet")
    stations = list(
        states[["facility_id", "facility_name"]]
        .drop_duplicates()
        .itertuples(index=False, name=None)
    )
    station_points = gpd.read_file(FRAME_OUT / "fire-facilities.geojson").to_crs(targets.crs)
    station_points = station_points[station_points.facility_type.eq("fire_station")]
    station_points["key"] = station_points.facility_id.fillna(station_points.osm_uid)
    view = shapely.box(*pd.concat([targets.geometry, station_points.geometry]).total_bounds).buffer(
        70
    )
    support = view.buffer(1350)
    west, south, east, north = view.bounds
    origin = (west, south)

    def display(geometry):
        return finite_geometry(geometry, origin, 1)["coordinates"]

    def polygons(geometry):
        return [
            display(part) for part in shapely.get_parts(geometry) if part.geom_type == "Polygon"
        ]

    def optional_point(wkt):
        return display(shapely.from_wkt(wkt)) if pd.notna(wkt) and wkt else None

    roads = gpd.read_parquet(ROAD_DIR / "street_segments.parquet").to_crs(targets.crs).clip(support)
    water = gpd.read_parquet(WATER).to_crs(targets.crs).clip(support)
    route_geo = lines.set_index(["facility_id", "mode", "building_id"])
    route_rows = {}

    def draw_line(geometry):
        return display(geometry.simplify(0.25)) if geometry.geom_type == "LineString" else None

    for row in states.itertuples():
        key = (row.facility_id, row.mode, row.building_id)
        line = route_geo.loc[key] if key in route_geo.index else None
        visual = draw_line(line["motor" if combined else "geometry"]) if line is not None else None
        value = [
            row.status,
            (row.minutes if combined else round(row.minutes, 3)) if pd.notna(row.minutes) else None,
            round(row.route_m, 1) if pd.notna(row.route_m) else None,
            visual,
            optional_point(row.to_road_wkt),
            optional_point(row.to_boundary_wkt),
        ]
        if combined:
            value.extend(
                [
                    draw_line(line["run"]) if line is not None else None,
                    optional_point(row.stop_wkt) if pd.notna(row.stop_wkt) else None,
                    *(
                        None if pd.isna(value) else round(value, 1)
                        for value in (
                            row.motor_seconds,
                            row.stop_seconds,
                            row.run_seconds,
                            row.to_gap_m,
                        )
                    ),
                    row.frontage_flags,
                    None
                    if pd.isna(getattr(row, "emergency_pedestrian_m", 0.0))
                    else round(getattr(row, "emergency_pedestrian_m", 0.0), 1),
                ]
            )
        if screen_frontage:
            value.extend([round(row.reference_road_seconds / 60, 3), round(row.reference_gap_m, 1)])
        if args.narrow_running:
            value.extend(
                [
                    round(row.run_narrow_m, 1) if pd.notna(row.run_narrow_m) else None,
                    round(row.run_width_proxy_min_m, 2)
                    if pd.notna(row.run_width_proxy_min_m)
                    else None,
                ]
            )
        if args.osm_overlap:
            overlay = line["overlap"] if line is not None else None
            overlay_lines = (
                [draw_line(part) for part in shapely.get_parts(overlay)] if overlay else []
            )
            value.extend(
                [
                    None,
                    None,
                    overlay_lines,
                    round(row.run_overlap_assumed_m, 1)
                    if pd.notna(row.run_overlap_assumed_m)
                    else None,
                ]
            )
        route_rows.setdefault(row.facility_id, {}).setdefault(row.mode, {})[row.building_id] = value
    payload = {
        "combined": combined,
        "bounds": [east - west, north - south],
        "buildings": [[r.target_id, polygons(r.geometry)] for r in targets.itertuples()],
        "water": [poly for g in water.geometry for poly in polygons(g)],
        "roads": [
            display(line.simplify(0.35))
            for g in roads.geometry
            for line in shapely.get_parts(g)
            if line.geom_type == "LineString"
        ],
        "stations": [
            [
                key,
                name,
                display(station_points.set_index("key").geometry.loc[key].representative_point()),
            ]
            for key, name in stations
        ],
        "origins": {
            facility: {
                r.mode: [display(r.geometry), optional_point(r.boundary_wkt)]
                for r in origins[origins.facility_id.eq(facility)].itertuples()
                if r.geometry is not None
            }
            for facility, _ in stations
        },
        "results": route_rows,
    }
    page = (ROOT / "web/pingjiang-fire-travel.html").read_text()
    if combined:
        comparison = compare_stations(states)
        assert comparison.building_id.is_unique and set(comparison.building_id) == set(
            targets.target_id
        )
        payload["stationComparison"] = {
            r.building_id: [
                r.facility_id,
                r.mode,
                r.other_facility_id,
                r.other_mode,
                r.difference_seconds if pd.notna(r.difference_seconds) else None,
                r.stations_tied,
            ]
            for r in comparison.itertuples()
        }
        page = page.replace("平江消防站到达时间", "平江消防组合到达时间")
    if args.emergency_pedestrian or screen_frontage:
        pieces = gpd.read_parquet(directory / "emergency-street-pieces.parquet")
        payload["motorcycleCandidates"] = [draw_line(geom) for geom in pieces.geometry]
        page = page.replace("平江消防组合到达时间", "平江消防组合到达时间 · 步行巷应急情景")
    if screen_frontage:
        mappings = states.drop_duplicates("building_id")
        payload["nearestRoad"] = {
            r.building_id: [
                r.nearest_inventory_name if pd.notna(r.nearest_inventory_name) else "未命名道路",
                round(r.nearest_inventory_distance_m, 1),
                optional_point(r.nearest_inventory_road_wkt),
            ]
            for r in mappings.itertuples()
        }
        page = page.replace(
            "平江消防组合到达时间 · 步行巷应急情景", "平江消防组合到达时间 · 接驳复核"
        )
        reference_file = directory / "reference-route-lines.parquet"
        if reference_file.is_file():
            saved = states[states.status.eq("needs_frontage_review")].set_index(
                ["facility_id", "mode", "building_id"]
            )
            references = gpd.read_parquet(reference_file).set_index(saved.index.names)
            assert references.index.is_unique and set(references.index) == set(saved.index)
            pd.testing.assert_series_equal(
                references.seconds,
                saved.loc[references.index].reference_road_seconds,
                check_names=False,
                atol=1e-7,
                rtol=0.0,
            )
            reference_routes = {}
            for (facility, mode, building), line in references.iterrows():
                reference_routes.setdefault(facility, {}).setdefault(mode, {})[building] = {
                    "motor": draw_line(line.motor),
                    "run": draw_line(line.run),
                    "stop": optional_point(line.stop_wkt),
                    "endpoint": display(line.endpoint),
                    "overlaps": [draw_line(part) for part in shapely.get_parts(line.overlap)]
                    if line.overlap is not None
                    else [],
                }
            payload["referenceRoutes"] = reference_routes
    if args.narrow_running:
        pieces = gpd.read_parquet(directory / "narrow-running-pieces.parquet")
        payload["narrowRunningPieces"] = [draw_line(geom) for geom in pieces.geometry]
        page = page.replace(
            "平江消防组合到达时间 · 接驳复核", "平江消防组合到达时间 · 路网连通性检验"
        )
    if args.narrow_running or args.osm_overlap:
        conflicts = gpd.read_parquet(directory / "road-building-overlaps.parquet")
        payload["roadBuildingOverlaps"] = [
            draw_line(part) for geom in conflicts.geometry for part in shapely.get_parts(geom)
        ]
    if args.osm_overlap:
        payload["osmOverlapScenario"] = True
        page = page.replace(
            "平江消防组合到达时间 · 接驳复核", "平江消防组合到达时间 · OSM 路网优先"
        )
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).replace("<", "\\u003c")
    temporary = directory / "index.html.part"
    temporary.write_text(page.replace("__ROUTE_DATA__", encoded))
    temporary.replace(directory / "index.html")


if __name__ == "__main__":
    main()
