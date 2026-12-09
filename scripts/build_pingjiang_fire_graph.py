"""Export and load the verified building-level Pingjiang fire cascades."""

import argparse
import hashlib
import json
import math
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import ijson
import pandas as pd
from dotenv import load_dotenv
from neo4j import GraphDatabase
from shapely import wkt
from shapely.geometry import shape

ROOT = Path(__file__).resolve().parents[1]
CITY = ROOT / "data/suzhou_old_city"
SOURCE = CITY / "fire_links/fire_links_20261202_v1"
MORPHOLOGY = CITY / "fire_morphology/fire_morphology_20261203_v1"
SCENARIO = "fire_building_graph_20261203_v1"
OUT = ROOT / "outputs" / SCENARIO
LAYOUTS = ("baseline", "setback")
MATERIALS = ("masonry", "timber")


def write_json(path, value):
    temporary = path.with_name(path.name + ".part")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    )
    temporary.replace(path)


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run_id(layout, material, seed):
    return f"{SCENARIO}|{layout}|{material}|{seed}"


def build_export():
    demo_path = SOURCE / "demo_data.json"
    traces_path = SOURCE / "simulations.json"
    geometry_path = SOURCE / "selected_buildings.parquet"
    morphology_path = MORPHOLOGY / "building_morphology.csv"
    graph_metadata = CITY / "integrated/graph/metadata.json"
    demo = json.loads(demo_path.read_text())
    area_id = json.loads(graph_metadata.read_text())["study_area_id"]
    outlines = gpd.read_parquet(geometry_path).set_index("id").geometry
    morphology = pd.read_csv(morphology_path).set_index("source_id")
    params = demo["config"]["simulation"]
    scene = demo["scene"]
    buildings = {}
    visual_buildings = []
    for building in scene["buildings"]:
        target, source_id = building["target_id"], building["id"]
        metrics = morphology.loc[source_id]
        if metrics.target_id != target:
            raise ValueError(f"Morphology ID mismatch for {target}")
        buildings[target] = {
            "uid": f"{SCENARIO}|{target}",
            "scenario_id": SCENARIO,
            "target_id": target,
            "source_id": source_id,
            "original_uid": f"{area_id}::Building::{source_id}",
            "height_m": building["height_m"],
            "height_field_verified": False,
            "footprint_area_m2": float(metrics.footprint_area_m2),
            "concavity": max(0.0, float(metrics.concavity)),
            "compactness": float(metrics.isoperimetric_compactness),
            "elongation": float(metrics.elongation),
            "courtyard_ratio_status": "unknown",
        }
        positions = {}
        for layout, key in zip(LAYOUTS, ("geometry", "setback_geometry")):
            point = shape(building[key]).representative_point()
            positions[layout] = [point.x, point.y]
        visual_buildings.append({**building, **buildings[target], "positions": positions})
    ids = list(buildings)
    if len(ids) != 166 or len(outlines) != len(ids):
        raise ValueError("Expected the existing 166-building selection")

    potential = {}
    visual_edges = {}
    for layout in LAYOUTS:
        potential[layout] = []
        visual_edges[layout] = []
        for edge in demo["edges"][layout]:
            source, target = edge["source"], edge["target"]
            if (
                source == target
                or buildings[source]["source_id"] != edge["source_id"]
                or buildings[target]["source_id"] != edge["target_id"]
            ):
                raise ValueError("Inconsistent geometry edge endpoints")
            potential[layout].append(
                {
                    "source": source,
                    "target": target,
                    "layout": layout,
                    "scenario_id": SCENARIO,
                    "hits": edge["hits"],
                    "roof_hits": edge["roof_hits"],
                    "emitting_view_factor": edge["emitting_view_factor"],
                    "receiving_coupling": edge["receiving_coupling"],
                    "evidence_status": "geometry_derived",
                }
            )
            visual_edges[layout].append([source, target, edge["receiving_coupling"]])

    runs = {}
    for layout in LAYOUTS:
        possible = {(r["source"], r["target"]) for r in potential[layout]}
        for material in MATERIALS:
            seen = set()
            with traces_path.open("rb") as stream:
                for seed, trace in ijson.kvitems(stream, f"{layout}.{material}", use_float=True):
                    compact = demo["simulations"][layout][material][seed]
                    if ids[trace["seed"]] != seed or any(
                        trace[key] != compact[key] for key in compact
                    ):
                        raise ValueError(
                            f"Inconsistent original trace for {layout}/{material}/{seed}"
                        )
                    seen.add(seed)
                    activation = trace["activation_round"]
                    events = [[seed, 0, 0.0, []]]
                    for event in trace["events"]:
                        target, round_number = ids[event["target"]], event["step"]
                        contributors = []
                        for contribution in event["contributors"]:
                            source_index = contribution["source"]
                            source = ids[source_index]
                            if (source, target) not in possible or not 0 <= activation[
                                source_index
                            ] < round_number:
                                raise ValueError(
                                    f"Invalid contributor {source}->{target} for {seed}"
                                )
                            contributors.append(
                                [source, contribution["exposure"], contribution["share"]]
                            )
                        if not math.isclose(
                            sum(row[1] for row in contributors),
                            event["cumulative_exposure"],
                            abs_tol=1e-10,
                        ):
                            raise ValueError("Contribution sum does not match the saved exposure")
                        events.append(
                            [
                                target,
                                round_number,
                                event["cumulative_exposure"],
                                sorted(contributors),
                            ]
                        )
                    events.sort(key=lambda row: (row[1], row[0]))
                    expected = sorted(
                        ((ids[i], t) for i, t in enumerate(activation) if t >= 0),
                        key=lambda row: (row[1], row[0]),
                    )
                    if [(row[0], row[1]) for row in events] != expected or len(events) != trace[
                        "final_activated"
                    ]:
                        raise ValueError("Incomplete activation trace")
                    uid = run_id(layout, material, seed)
                    runs[uid] = {
                        "uid": uid,
                        "scenario_id": SCENARIO,
                        "layout": layout,
                        "material": material,
                        "seed": seed,
                        "threshold": trace["threshold"],
                        "secondary_emitting_fraction": trace["secondary_emitting_fraction"],
                        "final_activated": trace["final_activated"],
                        "active_at_horizon": trace["active_at_horizon"],
                        "final_exposed_only": trace["final_exposed_only"],
                        "evidence_status": "hypothetical",
                        "events": events,
                    }
            if seen != set(ids):
                raise ValueError(f"Missing or unexpected seeds for {layout}/{material}")

    source_files = [demo_path, traces_path, geometry_path, morphology_path, graph_metadata]
    hashes = {str(path.relative_to(ROOT)): fingerprint(path) for path in source_files}
    counts = {
        "buildings": len(buildings),
        "runs": len(runs),
        "potential_edges": sum(map(len, potential.values())),
        "activation_records": sum(len(run["events"]) for run in runs.values()),
        "contribution_edges": sum(
            len(event[3]) for run in runs.values() for event in run["events"]
        ),
    }
    metadata = {
        "uid": SCENARIO,
        "scenario_id": SCENARIO,
        "source_scenario": demo["config"]["scenario_id"],
        "source_digest": hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
        "rounds": params["rounds"],
        "source_lifetime_rounds": params["active_lifetime_rounds"],
        "description": "Uncalibrated external radiation cascades at whole-building resolution",
    }
    export = dict(
        metadata=metadata,
        counts=counts,
        buildings=buildings,
        potential=potential,
        runs=runs,
        source_hashes=hashes,
    )
    browser = {
        "scenario": SCENARIO,
        "default_seed": demo["default_seed"],
        "bounds": scene["bounds"],
        "source_lifetime": params["active_lifetime_rounds"],
        "initial_source": params["forced_seed_emission_fraction"],
        "rounds": params["rounds"],
        "display_min": params["minimum_exposure_for_display"],
        "buildings": visual_buildings,
        "context": scene["context"],
        "roads": scene["roads"],
        "water": scene["water"],
        "potential": visual_edges,
        "counts": counts,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(OUT / "scene.json", browser)
    write_json(OUT / "runs.json", runs)
    write_json(OUT / "graph-export.json", export)
    return export, outlines


def graph_driver():
    load_dotenv(ROOT / ".env")
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        raise RuntimeError("Missing configured Neo4j credential")
    driver = GraphDatabase.driver(
        os.getenv("NEO4J_URI", "neo4j://localhost:7687"),
        auth=(os.getenv("NEO4J_USERNAME", "neo4j"), password),
        connection_timeout=4,
        max_transaction_retry_time=5,
    )
    return driver, os.getenv("NEO4J_DATABASE", "neo4j")


READ_RUN = """
MATCH (run:FireGraphRun {uid:$uid, scenario_id:$sid})
CALL (run) {
    MATCH (run)-[record:FIRE_ACTIVATED]->(target:FireGraphBuilding)
    CALL (run, target) {
        MATCH (source:FireGraphBuilding)-[edge:FIRE_THRESHOLD_CONTRIBUTION
        {run_uid:run.uid}]->(target)
        WITH source, edge ORDER BY source.target_id
        RETURN collect([source.target_id, edge.exposure, edge.share]) AS contributors
    }
    WITH record, target, contributors ORDER BY record.round, target.target_id
    RETURN collect([target.target_id, record.round, record.exposure, contributors]) AS events
}
RETURN properties(run) AS properties, events
"""


def read_run(tx, uid):
    row = tx.run(READ_RUN, uid=uid, sid=SCENARIO).single()
    return {**row["properties"], "events": row["events"]} if row else None


def batch_query(tx, query, rows, size=1200):
    for start in range(0, len(rows), size):
        batch = rows[start : start + size]
        row = tx.run(query, rows=batch, sid=SCENARIO).single(strict=True)
        if row["written"] != len(batch):
            raise ValueError("Neo4j write lost a relationship endpoint")


def upsert_graph(tx, export, outlines):
    buildings, runs = export["buildings"], export["runs"]
    originals_query = """
    UNWIND $uids AS uid MATCH (n:UrbanEntity:Building {uid:uid})
    RETURN n.uid AS uid, properties(n) AS properties
    """
    original_uids = [row["original_uid"] for row in buildings.values()]

    def originals():
        return {
            row["uid"]: row["properties"] for row in tx.run(originals_query, uids=original_uids)
        }

    before = originals()
    for row in buildings.values():
        live = before.get(row["original_uid"])
        if live is None or not wkt.loads(live["geometry_wkt"]).equals_exact(
            outlines.loc[row["source_id"]], 1e-7
        ):
            raise ValueError("Original building geometry mismatch")

    scenario = tx.run(
        """
        MERGE (n:FireGraphScenario {uid:$sid}) ON CREATE SET n += $props
        SET n.source_digest = n.source_digest
        RETURN n.source_digest AS digest
    """,
        sid=SCENARIO,
        props=export["metadata"],
    ).single(strict=True)
    if scenario["digest"] != export["metadata"]["source_digest"]:
        raise ValueError("Inputs changed for existing scenario identifier")
    batch_query(
        tx,
        """
        UNWIND $rows AS row
        MATCH (scenario:FireGraphScenario {uid:$sid})
        MATCH (original:UrbanEntity:Building {uid:row.original_uid})
        MERGE (building:FireGraphBuilding {uid:row.uid}) SET building += row
        MERGE (scenario)-[:FIRE_INCLUDES]->(building)
        MERGE (building)-[:FIRE_REFERENCES_BUILDING]->(original)
        RETURN count(*) AS written
    """,
        list(buildings.values()),
    )
    batch_query(
        tx,
        """
        UNWIND $rows AS row
        MATCH (a:FireGraphBuilding {uid:$sid+'|'+row.source}), (b:FireGraphBuilding
        {uid:$sid+'|'+row.target})
        MERGE (a)-[r:FIRE_POTENTIAL_EXPOSURE {layout:row.layout}]->(b) SET r += row
        RETURN count(*) AS written
    """,
        [edge for layout in LAYOUTS for edge in export["potential"][layout]],
    )
    batch_query(
        tx,
        """
        UNWIND $rows AS row
        MATCH (n:FireGraphScenario {uid:$sid}), (seed:FireGraphBuilding {uid:$sid+'|'+row.seed})
        MERGE (run:FireGraphRun {uid:row.uid}) SET run += row
        MERGE (n)-[:FIRE_HAS_RUN]->(run)
        MERGE (run)-[:FIRE_STARTS_AT]->(seed)
        RETURN count(*) AS written
    """,
        [{key: value for key, value in run.items() if key != "events"} for run in runs.values()],
    )
    activation, contributions = [], []
    for uid, run in runs.items():
        for target, round_number, exposure, sources in run["events"]:
            activation.append(dict(uid=uid, target=target, round=round_number, exposure=exposure))
            contributions.extend(
                dict(
                    uid=uid,
                    source=source,
                    target=target,
                    round=round_number,
                    exposure=dose,
                    share=share,
                )
                for source, dose, share in sources
            )
    batch_query(
        tx,
        """
        UNWIND $rows AS row
        MATCH (run:FireGraphRun {uid:row.uid}), (target:FireGraphBuilding {uid:$sid+'|'+row.target})
        MERGE (run)-[r:FIRE_ACTIVATED]->(target) SET r.round=row.round, r.exposure=row.exposure
        RETURN count(*) AS written
    """,
        activation,
    )
    batch_query(
        tx,
        """
        UNWIND $rows AS row
        MATCH (source:FireGraphBuilding {uid:$sid+'|'+row.source}), (target:FireGraphBuilding
        {uid:$sid+'|'+row.target})
        MERGE (source)-[r:FIRE_THRESHOLD_CONTRIBUTION {run_uid:row.uid}]->(target)
        SET r.scenario_id=$sid, r.round=row.round, r.exposure=row.exposure, r.share=row.share
        RETURN count(*) AS written
    """,
        contributions,
    )
    if originals() != before:
        raise ValueError("Original properties changed")


def verify_graph(tx, export):
    counts = export["counts"]
    building_rows = tx.run(
        """
        MATCH (:FireGraphScenario {uid:$sid})-[:FIRE_INCLUDES]->(n:FireGraphBuilding)
        MATCH (n)-[:FIRE_REFERENCES_BUILDING]->(original:UrbanEntity:Building)
        RETURN properties(n) AS properties, original.uid AS uid
    """,
        sid=SCENARIO,
    ).data()
    if len(building_rows) != counts["buildings"] or {
        r["properties"]["target_id"] for r in building_rows
    } != set(export["buildings"]):
        raise ValueError("Building readback coverage mismatch")
    for row in building_rows:
        expected = export["buildings"][row["properties"]["target_id"]]
        if row["properties"] != expected or row["uid"] != expected["original_uid"]:
            raise ValueError("Building readback mismatch")
    edges = tx.run(
        """
        MATCH (a:FireGraphBuilding
        {scenario_id:$sid})-[r:FIRE_POTENTIAL_EXPOSURE]->(b:FireGraphBuilding)
        RETURN a.target_id AS source, b.target_id AS target, properties(r) AS properties
    """,
        sid=SCENARIO,
    ).data()
    actual = {
        (row["properties"]["layout"], row["source"], row["target"]): row["properties"]
        for row in edges
    }
    expected = {
        (layout, row["source"], row["target"]): row
        for layout in LAYOUTS
        for row in export["potential"][layout]
    }
    if len(edges) != len(expected) or actual != expected:
        raise ValueError("Potential edge readback mismatch")
    starts = tx.run(
        """
        MATCH (:FireGraphScenario
        {uid:$sid})-[:FIRE_HAS_RUN]->(run:FireGraphRun)-[:FIRE_STARTS_AT]->(seed:FireGraphBuilding)
        RETURN properties(run) AS properties, seed.target_id AS seed
    """,
        sid=SCENARIO,
    ).data()
    actual_runs = {row["properties"]["uid"]: row["properties"] for row in starts}
    if (
        len(starts) != counts["runs"]
        or set(actual_runs) != set(export["runs"])
        or any(row["properties"]["seed"] != row["seed"] for row in starts)
    ):
        raise ValueError("Runs or initial sources missing from graph")
    contributors = defaultdict(list)
    contribution_rows = tx.run(
        """
        MATCH (source:FireGraphBuilding
        {scenario_id:$sid})-[r:FIRE_THRESHOLD_CONTRIBUTION]->(target:FireGraphBuilding)
        RETURN r.run_uid AS uid, source.target_id AS source, target.target_id AS target,
               r.round AS round, r.exposure AS exposure, r.share AS share
    """,
        sid=SCENARIO,
    )
    edge_count = 0
    for row in contribution_rows:
        key = (row["uid"], row["target"], row["round"])
        contributors[key].append([row["source"], row["exposure"], row["share"]])
        edge_count += 1
    activation_rows = tx.run(
        """
        MATCH (:FireGraphScenario {uid:$sid})-[:FIRE_HAS_RUN]->(run:FireGraphRun)
        MATCH (run)-[r:FIRE_ACTIVATED]->(target:FireGraphBuilding)
        RETURN run.uid AS uid, target.target_id AS target, r.round AS round, r.exposure AS exposure
    """,
        sid=SCENARIO,
    )
    actual_events = defaultdict(list)
    for row in activation_rows:
        key = (row["uid"], row["target"], row["round"])
        actual_events[row["uid"]].append(
            [
                row["target"],
                row["round"],
                row["exposure"],
                sorted(contributors.pop(key, [])),
            ]
        )
    if (
        contributors
        or edge_count != counts["contribution_edges"]
        or set(actual_events) != set(actual_runs)
    ):
        raise ValueError("Unexpected or missing cascade edges")
    for uid, expected_run in export["runs"].items():
        events = sorted(actual_events[uid], key=lambda event: (event[1], event[0]))
        if {**actual_runs[uid], "events": events} != expected_run:
            raise ValueError(f"Cascade readback mismatch for {uid}")
    return counts


def import_graph(export, outlines):
    driver, database = graph_driver()
    with driver, driver.session(database=database) as session:
        for label in ("FireGraphScenario", "FireGraphBuilding", "FireGraphRun"):
            session.run(
                f"CREATE CONSTRAINT {label.lower()}_uid IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE n.uid IS UNIQUE"
            ).consume()
        session.run(
            "CREATE INDEX firegraphbuilding_scenario IF NOT EXISTS "
            "FOR (n:FireGraphBuilding) ON (n.scenario_id)"
        ).consume()
        session.run(
            "CREATE INDEX firegraph_contribution_run IF NOT EXISTS "
            "FOR ()-[r:FIRE_THRESHOLD_CONTRIBUTION]-() ON (r.run_uid)"
        ).consume()

        def write_and_check(tx):
            upsert_graph(tx, export, outlines)
            return verify_graph(tx, export)

        session.execute_write(write_and_check)
        counts = session.execute_read(verify_graph, export)
    return {
        **counts,
        "scenario_id": SCENARIO,
        "neo4j_imported": True,
        "original_properties_verified_unchanged": True,
        "all_runs_read_back": True,
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-only", action="store_true")
    mode.add_argument(
        "--verify-only", action="store_true", help="Read back the graph against an existing export"
    )
    args = parser.parse_args()
    if args.verify_only:
        export = json.loads((OUT / "graph-export.json").read_text())
        driver, database = graph_driver()
        with driver, driver.session(database=database) as session:
            counts = session.execute_read(verify_graph, export)
        status = {
            **counts,
            "scenario_id": SCENARIO,
            "neo4j_imported": True,
            "all_runs_read_back": True,
            "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        report_path = OUT / "verification.json"
        previous = json.loads(report_path.read_text()) if report_path.exists() else {}
        write_json(report_path, {**previous, **status})
        print(json.dumps(status, ensure_ascii=False), flush=True)
        return
    export, outlines = build_export()
    print("Validated export", export["counts"], flush=True)
    status = {
        **export["counts"],
        "scenario_id": SCENARIO,
        "neo4j_imported": False,
        "all_runs_read_back": False,
    }
    if not args.export_only:
        try:
            status = import_graph(export, outlines)
        except Exception as exc:
            # Keep credentials, URI and unfiltered driver errors out of logs.
            print(
                "Neo4j import or readback failed:",
                type(exc).__name__,
                getattr(exc, "code", ""),
                flush=True,
            )
            write_json(OUT / "verification.json", status)
            raise SystemExit(1) from None
    write_json(OUT / "verification.json", status)
    print(json.dumps(status, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
