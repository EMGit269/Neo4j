"""Load every single-building ignition scenario into an isolated Neo4j graph."""

import argparse
import hashlib
import json
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from build_pingjiang_fire_graph import graph_driver, write_json
from fire_decay_facility_nodes import facility_id, load_facilities, read_facilities

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/fire_source_decay_20261206_v1"
SCENARIO = "fire_decay_graph_20261206_v1"

RUN_QUERY = """
MATCH (r:FireDecayRun {uid:$uid, scenario_id:$sid})
MATCH (r)-[a:FIRE_DECAY_ACTIVATES]->(b:FireDecayBuilding)
RETURN b.target_id AS target, a.time AS time
ORDER BY time, target
"""

CONTRIBUTION_QUERY = """
MATCH (r:FireDecayRun {uid:$uid, scenario_id:$sid})
MATCH (r)-[a:FIRE_DECAY_ACTIVATES]->(target:FireDecayBuilding)
WHERE target.target_id = $target AND a.time > 0
MATCH (r)-[start:FIRE_DECAY_ACTIVATES]->(source:FireDecayBuilding)
MATCH (source)-[edge:FIRE_DECAY_RADIATES_TO {layout:r.layout}]->(target)
WHERE start.time < a.time
WITH source, a, r, edge, start,
     CASE WHEN source.target_id = r.seed THEN r.initial_strength ELSE r.secondary_strength END AS
     strength
RETURN source.target_id AS source, start.time AS source_time,
       edge.coupling * strength * r.tau * (1 - exp(-(a.time-start.time)/r.tau)) AS dose
ORDER BY dose DESC, source
"""


def load_snapshot(directory=OUT):
    raw = (directory / "decay-snapshot.json").read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def run_uid(layout, material, seed, profile, scenario=SCENARIO):
    return "|".join((scenario, layout, material, seed, profile))


def make_export(snapshot, digest):
    scenario = snapshot.get("scenario_id", SCENARIO)
    buildings = snapshot["scene"]["buildings"]
    ids = [row["target_id"] for row in buildings]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Expected distinct source buildings")
    nodes = [
        dict(
            uid=f"{scenario}|{b['target_id']}",
            target_id=b["target_id"],
            source_id=b["source_id"],
            original_uid=b["original_uid"],
        )
        for b in buildings
    ]
    edges = [
        dict(layout=layout, source=a, target=b, coupling=value)
        for layout, relations in snapshot["scene"]["potential"].items()
        for a, b, value in relations
    ]
    runs = []
    for layout, by_material in snapshot["runs"].items():
        for material, by_seed in by_material.items():
            if set(by_seed) != set(ids):
                raise ValueError("An ignition building is missing")
            for seed, by_profile in by_seed.items():
                if set(by_profile) != set(snapshot["profiles"]):
                    raise ValueError("An exponential profile is missing")
                for profile, times in by_profile.items():
                    curve = snapshot["profiles"][profile]
                    if (
                        curve["type"] != "exponential"
                        or len(times) != len(ids)
                        or times[ids.index(seed)] != 0
                    ):
                        raise ValueError("Inconsistent decay activation sequence")
                    events = [
                        dict(target=target, time=t) for target, t in zip(ids, times) if t >= 0
                    ]
                    runs.append(
                        dict(
                            uid=run_uid(layout, material, seed, profile, scenario),
                            layout=layout,
                            material=material,
                            seed=seed,
                            profile=profile,
                            tau=curve["scale"],
                            horizon=snapshot["horizon"],
                            threshold=snapshot["threshold"],
                            initial_strength=snapshot["initial_strength"],
                            secondary_strength=snapshot["fractions"][material],
                            events=events,
                        )
                    )
    return dict(scenario_id=scenario, source_digest=digest, buildings=nodes, edges=edges, runs=runs)


def write_batch(tx, query, rows, scenario, size=1200):
    for start in range(0, len(rows), size):
        batch = rows[start : start + size]
        written = tx.run(query, sid=scenario, rows=batch).single(strict=True)["written"]
        if written != len(batch):
            raise ValueError("Neo4j could not resolve one or more endpoints")


def upsert(tx, export):
    scenario_id = export["scenario_id"]
    scenario = tx.run(
        """
        MERGE (s:FireDecayScenario {uid:$sid})
        ON CREATE SET s.source_digest=$digest, s.scenario_id=$sid
        SET s.source_digest=s.source_digest
        RETURN s.source_digest AS digest
    """,
        sid=scenario_id,
        digest=export["source_digest"],
    ).single(strict=True)
    if scenario["digest"] != export["source_digest"]:
        raise ValueError("Scenario UID already belongs to a different snapshot")
    write_batch(
        tx,
        """
        UNWIND $rows AS row
        MATCH (s:FireDecayScenario {uid:$sid}), (original:UrbanEntity:Building
        {uid:row.original_uid})
        MERGE (b:FireDecayBuilding {uid:row.uid})
        SET b += row, b.scenario_id=$sid
        MERGE (s)-[:FIRE_DECAY_INCLUDES]->(b)
        MERGE (b)-[:FIRE_DECAY_REFERENCES]->(original)
        RETURN count(*) AS written
    """,
        export["buildings"],
        scenario_id,
    )
    write_batch(
        tx,
        """
        UNWIND $rows AS row
        MATCH (a:FireDecayBuilding {uid:$sid+'|'+row.source}),
              (b:FireDecayBuilding {uid:$sid+'|'+row.target})
        MERGE (a)-[r:FIRE_DECAY_RADIATES_TO {layout:row.layout}]->(b)
        SET r.coupling=row.coupling
        RETURN count(*) AS written
    """,
        export["edges"],
        scenario_id,
    )
    write_batch(
        tx,
        """
        UNWIND $rows AS row
        MATCH (s:FireDecayScenario {uid:$sid}), (seed:FireDecayBuilding {uid:$sid+'|'+row.seed})
        MERGE (r:FireDecayRun {uid:row.uid}) SET r += row, r.scenario_id=$sid
        MERGE (s)-[:FIRE_DECAY_HAS_RUN]->(r)
        MERGE (r)-[:FIRE_DECAY_STARTS_AT]->(seed)
        RETURN count(*) AS written
    """,
        [{k: v for k, v in run.items() if k != "events"} for run in export["runs"]],
        scenario_id,
    )


def write_events(tx, scenario, runs):
    events = [dict(uid=run["uid"], **event) for run in runs for event in run["events"]]
    write_batch(
        tx,
        """
        UNWIND $rows AS row
        MATCH (r:FireDecayRun {uid:row.uid}), (b:FireDecayBuilding {uid:$sid+'|'+row.target})
        MERGE (r)-[a:FIRE_DECAY_ACTIVATES]->(b) SET a.time=row.time
        RETURN count(*) AS written
    """,
        events,
        scenario,
    )


def verify(tx, export):
    scenario_id = export["scenario_id"]
    buildings = tx.run(
        """
        MATCH (:FireDecayScenario {uid:$sid})-[:FIRE_DECAY_INCLUDES]->(b:FireDecayBuilding)
              -[:FIRE_DECAY_REFERENCES]->(original:UrbanEntity:Building)
        RETURN b.uid AS uid, b.target_id AS target_id, b.source_id AS source_id, original.uid AS
        original_uid
    """,
        sid=scenario_id,
    ).data()
    if sorted(buildings, key=lambda x: x["uid"]) != sorted(
        export["buildings"], key=lambda x: x["uid"]
    ):
        raise ValueError("Building links failed readback")
    edges = tx.run(
        """
        MATCH (a:FireDecayBuilding {scenario_id:$sid})-[r:FIRE_DECAY_RADIATES_TO]->
              (b:FireDecayBuilding {scenario_id:$sid})
        RETURN r.layout AS layout, a.target_id AS source, b.target_id AS target, r.coupling AS
        coupling
    """,
        sid=scenario_id,
    ).data()

    def edge_key(edge):
        return edge["layout"], edge["source"], edge["target"]

    if sorted(edges, key=edge_key) != sorted(export["edges"], key=edge_key):
        raise ValueError("Geometry links failed readback")
    rows = tx.run(
        """
        MATCH (:FireDecayScenario {uid:$sid})-[:FIRE_DECAY_HAS_RUN]->(r:FireDecayRun)
              -[:FIRE_DECAY_STARTS_AT]->(seed:FireDecayBuilding)
        CALL (r) {
            MATCH (r)-[a:FIRE_DECAY_ACTIVATES]->(b:FireDecayBuilding)
            RETURN collect({target:b.target_id,time:a.time}) AS events
        }
        RETURN properties(r) AS run, seed.target_id AS seed, events
    """,
        sid=scenario_id,
    )
    expected = {r["uid"]: r for r in export["runs"]}
    seen = set()
    coverage = dict.fromkeys((b["target_id"] for b in buildings), 0)
    total = 0
    for row in rows:
        run = dict(row["run"])
        scenario = run.pop("scenario_id")
        uid = run["uid"]
        if (
            scenario != scenario_id
            or row["seed"] != run["seed"]
            or uid in seen
            or uid not in expected
        ):
            raise ValueError("Run metadata failed readback")
        run["events"] = sorted(row["events"], key=lambda e: e["target"])
        saved = expected[uid]
        if run != {**saved, "events": sorted(saved["events"], key=lambda e: e["target"])}:
            raise ValueError("Activation events failed readback")
        seen.add(uid)
        coverage[run["seed"]] += 1
        total += len(row["events"])
    if seen != set(expected):
        raise ValueError("Activation events failed readback")
    choices = {(r["layout"], r["material"], r["profile"]) for r in export["runs"]}
    if set(coverage.values()) != {len(choices)}:
        raise ValueError("Expected all scenario combinations for every building")
    return dict(
        buildings=len(buildings),
        ignition_buildings=len(coverage),
        scenarios=len(seen),
        scenarios_per_ignition=len(choices),
        potential_exposure_edges=len(edges),
        activation_edges=total,
    )


def link_facilities(session, scenario, digest, rows):
    session.run(
        "CREATE CONSTRAINT firefacilitysource_uid IF NOT EXISTS "
        "FOR (n:FireFacilitySource) REQUIRE n.uid IS UNIQUE"
    ).consume()

    def write_and_verify(tx):
        entries = [dict(key=facility_id(row), properties=row) for row in rows]
        result = tx.run(
            """
            MATCH (s:FireDecayScenario {uid:$sid, source_digest:$digest})
            UNWIND $rows AS row
            MERGE (facility:FireFacilitySource {uid:$sid+'|'+row.key})
            SET facility += row.properties, facility.scenario_id = $sid
            MERGE (s)-[:FIRE_DECAY_RECORDS_FACILITY]->(facility)
            RETURN count(*) AS written
        """,
            sid=scenario,
            digest=digest,
            rows=entries,
        ).single(strict=True)
        linked_entries = [row for row in entries if row["properties"].get("building_id")]
        if linked_entries:
            links = tx.run(
                """
                MATCH (s:FireDecayScenario {uid:$sid, source_digest:$digest})
                UNWIND $rows AS row
                MATCH (s)-[:FIRE_DECAY_RECORDS_FACILITY]->(facility:FireFacilitySource
                {uid:$sid+'|'+row.key})
                MATCH (s)-[:FIRE_DECAY_INCLUDES]->(building:FireDecayBuilding
                {target_id:row.properties.building_id})
                MERGE (facility)-[:FIRE_FACILITY_LOCATED_IN_BUILDING]->(building)
                RETURN count(*) AS written
            """,
                sid=scenario,
                digest=digest,
                rows=linked_entries,
            ).single(strict=True)
            if links["written"] != len(linked_entries):
                raise ValueError("A facility building ID could not be resolved")
        if result["written"] != len(rows) or read_facilities(tx, scenario, digest, rows) is None:
            raise ValueError("Facility write or readback does not match its source records")

    session.execute_write(write_and_verify)
    if session.execute_read(read_facilities, scenario, digest, rows) is None:
        raise ValueError("Facility readback failed after commit")
    return dict(
        facility_nodes=len(rows),
        facility_scenario_links=len(rows),
        facility_building_links=sum(bool(row.get("building_id")) for row in rows),
        facilities_verified_at_utc=datetime.now(timezone.utc).isoformat(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-only", action="store_true")
    parser.add_argument("--facilities-only", action="store_true")
    parser.add_argument("--directory", type=Path, default=OUT)
    args = parser.parse_args()
    snapshot, digest = load_snapshot(args.directory)
    status_path = args.directory / "neo4j-verification.json"
    facility_rows = load_facilities(args.directory)
    if args.facilities_only:
        if args.export_only or not facility_rows or "scenario_id" not in snapshot:
            parser.error("--facilities-only requires an expanded scenario with audited facilities")
        status = json.loads(status_path.read_text())
        if (
            status["scenario_id"] != snapshot["scenario_id"]
            or status["source_digest"] != digest
            or not status["all_runs_read_back"]
        ):
            parser.error(
                "The expanded Neo4j scenario must pass readback before adding facility records"
            )
        driver, database = graph_driver()
        with driver, driver.session(database=database) as session:
            status.update(link_facilities(session, snapshot["scenario_id"], digest, facility_rows))
        write_json(status_path, status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        return
    export = make_export(snapshot, digest)
    write_json(args.directory / "decay-graph-export.json", export)
    if args.export_only:
        print(f"Exported {len(export['runs'])} decay runs")
        return
    driver, database = graph_driver()
    try:
        with driver, driver.session(database=database) as session:
            for label in ("FireDecayScenario", "FireDecayBuilding", "FireDecayRun"):
                session.run(
                    f"CREATE CONSTRAINT {label.lower()}_uid IF NOT EXISTS "
                    f"FOR (n:{label}) REQUIRE n.uid IS UNIQUE"
                ).consume()
            session.execute_write(upsert, export)
            runs = export["runs"]
            for start in range(0, len(runs), 60):
                session.execute_write(write_events, export["scenario_id"], runs[start : start + 60])
            counts = session.execute_read(partial(verify, export=export))
            if facility_rows:
                counts.update(
                    link_facilities(session, export["scenario_id"], digest, facility_rows)
                )
    except Exception as exc:
        print(
            "Neo4j import or readback failed:",
            type(exc).__name__,
            getattr(exc, "code", ""),
            flush=True,
        )
        raise SystemExit(1) from None
    status = {
        **counts,
        "scenario_id": export["scenario_id"],
        "source_digest": digest,
        "all_runs_read_back": True,
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(status_path, status)
    print(json.dumps(status, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
