"""Attach routes to the existing facility and building records under a fresh scenario ID."""

import argparse
from datetime import datetime, timezone

import pandas as pd
from build_pingjiang_fire_graph import graph_driver
from run_pingjiang_fire_travel import CONFIGURATION, OUT

from urban_fabric.rescue import save_json, sha256

INSERT = """
UNWIND $rows AS row
MATCH (source:FireDecayScenario {uid:$source})
      -[:FIRE_DECAY_RECORDS_FACILITY]->(facility:FireFacilitySource
      {uid:$source+'|'+row.facility_id})
MATCH (source)-[:FIRE_DECAY_INCLUDES]->(building:FireDecayBuilding
{uid:$source+'|'+row.building_id})
WHERE building.source_id = row.source_id
MERGE (facility)-[r:FIRE_TRAVEL_TO {uid:row.uid}]->(building)
SET r = row
RETURN count(r) AS written
"""
READ = """
MATCH (:FireTravelScenario {uid:$sid})-[:FIRE_TRAVEL_USES_FACILITY]->(f:FireFacilitySource)
      -[r:FIRE_TRAVEL_TO {scenario_id:$sid}]->(b:FireDecayBuilding)
RETURN properties(r) AS route, f.uid AS facility_uid, b.uid AS target_uid, b.source_id AS source_id
"""


def write_routes(tx, sid, source, digest, rows):
    facilities = sorted({row["facility_id"] for row in rows})
    attached = tx.run(
        """
        MATCH (base:FireDecayScenario {uid:$source})
        MERGE (s:FireTravelScenario {uid:$sid})
        SET s.scenario_id=$sid, s.source_fire_scenario_id=$source, s.route_digest=$digest
        MERGE (s)-[:FIRE_TRAVEL_USES_BUILDINGS]->(base)
        WITH base, s
        UNWIND $facilities AS id
        MATCH (base)-[:FIRE_DECAY_RECORDS_FACILITY]->(f:FireFacilitySource {uid:$source+'|'+id})
        MERGE (s)-[:FIRE_TRAVEL_USES_FACILITY]->(f)
        RETURN count(f) AS attached
    """,
        sid=sid,
        source=source,
        digest=digest,
        facilities=facilities,
    ).single(strict=True)["attached"]
    if attached != len(facilities):
        raise ValueError("Scenario source facilities did not resolve")
    for i in range(0, len(rows), 1000):
        batch = rows[i : i + 1000]
        wrote = tx.run(INSERT, rows=batch, source=source).single(strict=True)["written"]
        if wrote != len(batch):
            raise ValueError("Scenario source targets did not resolve exactly once")


def verify_routes(tx, sid, source, expected):
    remaining = {row["uid"]: row for row in expected}
    for record in tx.run(READ, sid=sid):
        actual = record["route"]
        row = remaining.pop(actual["uid"])
        assert actual == row
        assert record["facility_uid"] == f"{source}|{row['facility_id']}"
        assert record["target_uid"] == f"{source}|{row['building_id']}"
        assert record["source_id"] == row["source_id"]
    if remaining:
        raise ValueError(f"{len(remaining)} expected routes were not read")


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
    config, directory = CONFIGURATION, OUT
    if combined:
        from run_pingjiang_fire_combined import combined_configuration

        config, directory = combined_configuration(
            args.emergency_pedestrian, screen_frontage, args.narrow_running, args.osm_overlap
        )
    sid = config["scenario_id"]
    source = config["source_fire_scenario_id"]
    file = directory / "routes.parquet"
    columns = [
        "facility_id",
        "building_id",
        "source_id",
        "mode",
        "status",
        "seconds",
        "route_m",
        "from_road_link",
        "from_gap_m",
        "to_road_link",
        "to_gap_m",
        "segment_ids",
        "source_link_ids",
    ]
    if combined:
        columns.extend(
            [
                "motor_seconds",
                "stop_seconds",
                "run_seconds",
                "motor_m",
                "run_m",
                "stop_node_id",
                "stop_road_link",
                "stop_street_segment",
                "stop_wkt",
                "motor_segment_ids",
                "run_segment_ids",
                "frontage_approach_seconds",
                "to_road_wkt",
                "to_boundary_wkt",
                "to_street_segment",
                "frontage_flags",
                "nearest_inventory_street",
                "nearest_inventory_distance_m",
            ]
        )
    else:
        columns.extend(["min_width_proxy_m", "bridges"])
    if args.emergency_pedestrian or screen_frontage:
        columns.extend(["emergency_pedestrian_m", "emergency_pedestrian_segment_ids"])
    if screen_frontage:
        columns.extend(
            [
                "frontage_status",
                "nearest_inventory_name",
                "nearest_inventory_road_wkt",
                "reference_road_seconds",
                "reference_gap_m",
                "reference_street_segment",
                "reference_frontage_flags",
            ]
        )
    if args.narrow_running:
        columns.extend(["run_narrow_m", "run_width_proxy_min_m"])
    if args.osm_overlap:
        columns.extend(["run_overlap_assumed_m", "run_overlap_source_links"])
    digest = sha256(file)
    rows = []
    for record in pd.read_parquet(file, columns=columns).to_dict("records"):
        row = {
            key: val.tolist() if hasattr(val, "tolist") else val
            for key, val in record.items()
            if not (pd.api.types.is_scalar(val) and pd.isna(val))
        }
        row.update(
            scenario_id=sid, uid=f"{sid}|{row['facility_id']}|{row['mode']}|{row['building_id']}"
        )
        rows.append(row)

    driver, database = graph_driver()
    with driver, driver.session(database=database) as session:
        session.run(
            "CREATE CONSTRAINT fire_travel_scenario_uid IF NOT EXISTS "
            "FOR (s:FireTravelScenario) REQUIRE s.uid IS UNIQUE"
        ).consume()
        session.execute_write(write_routes, sid, source, digest, rows)
        session.execute_read(verify_routes, sid, source, rows)
    save_json(
        directory / "neo4j-verification.json",
        dict(
            scenario_id=sid,
            source_fire_scenario_id=source,
            relationships_verified=len(rows),
            routed_relationships=sum(row["status"] == "routed" for row in rows),
            facility_nodes=len({row["facility_id"] for row in rows}),
            route_digest=digest,
            verified_at_utc=datetime.now(timezone.utc).isoformat(),
        ),
    )
    print(f"Neo4j verified {len(rows)} relationships in {sid}")


if __name__ == "__main__":
    main()
