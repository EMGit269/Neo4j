"""Materialize the fastest station and mode per building in the OSM-priority scenario."""

from datetime import datetime, timezone

import pandas as pd
from build_pingjiang_fire_graph import graph_driver
from run_pingjiang_fire_combined import combined_configuration, compare_stations

from urban_fabric.rescue import save_json, sha256

SOURCE_ROUTES = """
MATCH (s:FireTravelScenario {uid:$sid, route_digest:$digest})
      -[:FIRE_TRAVEL_USES_FACILITY]->(f:FireFacilitySource)
      -[r:FIRE_TRAVEL_TO {scenario_id:$sid}]->(b:FireDecayBuilding {scenario_id:$buildings})
RETURN b.target_id AS building_id, b.source_id AS source_id, r.facility_id AS facility_id, f.name
AS facility_name,
       r.mode AS mode, r.status AS status, r.seconds AS seconds,
       r.reference_road_seconds AS reference_road_seconds, r.reference_gap_m AS reference_gap_m
"""

UPSERT = """
MATCH (s:FireTravelScenario {uid:$sid, route_digest:$digest})
UNWIND $rows AS row
MATCH (s)-[:FIRE_TRAVEL_USES_FACILITY]->(f:FireFacilitySource {uid:row.facility_uid})
      -[choice:FIRE_TRAVEL_TO {uid:row.route_uid, scenario_id:$sid}]->
      (b:FireDecayBuilding {uid:row.building_uid})
WHERE b.source_id = row.source_id
MERGE (s)-[r:FIRE_TRAVEL_FASTEST_TO {uid:row.uid}]->(b)
SET r = row
RETURN count(r) AS written
"""

READBACK = """
MATCH (s:FireTravelScenario {uid:$sid, route_digest:$digest})
      -[r:FIRE_TRAVEL_FASTEST_TO]->(b:FireDecayBuilding)
MATCH (s)-[:FIRE_TRAVEL_USES_FACILITY]->(f:FireFacilitySource)
      -[choice:FIRE_TRAVEL_TO {scenario_id:$sid}]->(b)
WHERE choice.uid = r.route_uid
RETURN properties(r) AS summary, b.uid AS building_uid, f.uid AS facility_uid, b.source_id AS
source_id
"""

ROUTE_COLUMNS = [
    "building_id",
    "source_id",
    "facility_id",
    "facility_name",
    "mode",
    "status",
    "seconds",
    "reference_road_seconds",
    "reference_gap_m",
]
ROUTE_KEY = ["building_id", "facility_id", "mode"]


def build_summaries(routes, sid, buildings):
    results = compare_stations(routes.assign(minutes=routes.seconds / 60))
    selected = results[ROUTE_KEY].merge(routes, on=ROUTE_KEY, validate="one_to_one")
    summaries = []
    for row in selected.itertuples(index=False):
        complete = row.status in {"routed", "same_site"}
        assert complete == pd.notna(row.seconds)
        summary = dict(
            uid=f"{sid}|fastest|{row.building_id}",
            scenario_id=sid,
            building_id=row.building_id,
            building_uid=f"{buildings}|{row.building_id}",
            source_id=row.source_id,
            facility_id=row.facility_id,
            facility_uid=f"{buildings}|{row.facility_id}",
            mode=row.mode,
            route_uid=f"{sid}|{row.facility_id}|{row.mode}|{row.building_id}",
            status=row.status,
        )
        if complete:
            summary["rescue_seconds"] = row.seconds
        else:
            assert row.status == "needs_frontage_review"
            assert pd.notna(row.reference_road_seconds) and pd.notna(row.reference_gap_m)
            summary.update(
                reference_road_seconds=row.reference_road_seconds,
                reference_gap_m=row.reference_gap_m,
            )
        summaries.append(summary)
    return summaries


def verify_summaries(tx, sid, digest, summaries):
    expected = {row["uid"]: row for row in summaries}
    for record in tx.run(READBACK, sid=sid, digest=digest):
        actual = record["summary"]
        row = expected.pop(actual["uid"])
        assert actual == row
        assert all(record[key] == row[key] for key in ("building_uid", "facility_uid", "source_id"))
    assert not expected
    counts = (
        tx.run(
            """
        MATCH (:FireTravelScenario {uid:$sid})-[r:FIRE_TRAVEL_FASTEST_TO]->()
        RETURN count(r) AS summaries, count(r.rescue_seconds) AS to_building,
               count(r.reference_road_seconds) AS to_road
    """,
            sid=sid,
        )
        .single(strict=True)
        .data()
    )
    assert counts["summaries"] == len(summaries) == counts["to_building"] + counts["to_road"]
    return counts


def import_summaries(tx, sid, buildings, digest, routes, summaries):
    stored = pd.DataFrame(
        tx.run(SOURCE_ROUTES, sid=sid, digest=digest, buildings=buildings).data(),
        columns=ROUTE_COLUMNS,
    )
    pd.testing.assert_frame_equal(
        stored.sort_values(ROUTE_KEY).reset_index(drop=True),
        routes.sort_values(ROUTE_KEY).reset_index(drop=True),
    )
    for start in range(0, len(summaries), 500):
        batch = summaries[start : start + 500]
        result = tx.run(UPSERT, sid=sid, digest=digest, rows=batch).single(strict=True)
        assert result["written"] == len(batch)
    verify_summaries(tx, sid, digest, summaries)


def main():
    config, out = combined_configuration(False, use_osm_overlap=True)
    sid, buildings = config["scenario_id"], config["source_fire_scenario_id"]
    route_path = out / "routes.parquet"
    digest = sha256(route_path)
    routes = pd.read_parquet(route_path, columns=ROUTE_COLUMNS)
    assert not routes.duplicated(ROUTE_KEY).any()
    assert routes.groupby("building_id").size().eq(4).all()
    summaries = build_summaries(routes, sid, buildings)

    driver, database = graph_driver()
    with driver, driver.session(database=database) as session:
        session.execute_write(import_summaries, sid, buildings, digest, routes, summaries)
        counts = session.execute_read(verify_summaries, sid, digest, summaries)
    save_json(
        out / "neo4j-fastest-rescue-verification.json",
        dict(
            **counts,
            scenario_id=sid,
            source_fire_scenario_id=buildings,
            source_routes_verified=len(routes),
            route_digest=digest,
            verified_at_utc=datetime.now(timezone.utc).isoformat(),
        ),
    )
    print(counts)


if __name__ == "__main__":
    main()
