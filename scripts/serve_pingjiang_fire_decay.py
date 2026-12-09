"""Serve the decay map and read-only scenario queries on loopback."""

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from build_pingjiang_fire_decay_graph import (
    CONTRIBUTION_QUERY,
    OUT,
    RUN_QUERY,
    SCENARIO,
    graph_driver,
    load_snapshot,
    run_uid,
)
from fire_decay_facility_nodes import load_facilities, read_facilities
from neo4j.exceptions import DriverError, Neo4jError

TOPOLOGY_QUERY = """
MATCH (:FireDecayScenario {uid:$sid, source_digest:$digest})
RETURN COLLECT {
    MATCH (source:FireDecayBuilding {scenario_id:$sid})
          -[edge:FIRE_DECAY_RADIATES_TO {layout:$layout}]->
          (target:FireDecayBuilding {scenario_id:$sid})
    RETURN [source.target_id, target.target_id, edge.coupling] AS row
    ORDER BY source.target_id, target.target_id
} AS edges
"""


class DecayServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, offline=False, directory=OUT):
        self.directory = directory
        self.snapshot, self.digest = load_snapshot(directory)
        self.scenario = self.snapshot.get("scenario_id", SCENARIO)
        self.facilities = (
            load_facilities(directory) if self.snapshot.get("fire_facilities_page") else []
        )
        self.ids = tuple(row["target_id"] for row in self.snapshot["scene"]["buildings"])
        self.driver = None
        if not offline and self.verified_snapshot():
            try:
                self.driver, self.database = graph_driver()
            except RuntimeError:
                pass
        super().__init__(("127.0.0.1", port), DecayHandler)

    def verified_snapshot(self):
        if "scenario_id" not in self.snapshot:
            return True
        try:
            record = json.loads((self.directory / "neo4j-verification.json").read_text())
            return (
                record["scenario_id"] == self.scenario
                and record["source_digest"] == self.digest
                and record["all_runs_read_back"]
            )
        except (OSError, ValueError, KeyError):
            return False

    def server_close(self):
        super().server_close()
        if self.driver is not None:
            self.driver.close()

    def read_graph(self, query, uid, **params):
        if self.driver is None:
            return None
        try:
            with self.driver.session(database=self.database) as session:

                def read(tx):
                    exists = tx.run(
                        """
                        MATCH (:FireDecayScenario {uid:$sid, source_digest:$digest})
                              -[:FIRE_DECAY_HAS_RUN]->(:FireDecayRun {uid:$uid})
                        RETURN 1 AS found
                    """,
                        sid=self.scenario,
                        digest=self.digest,
                        uid=uid,
                    ).single()
                    if exists is None:
                        return None
                    return tx.run(query, sid=self.scenario, uid=uid, **params).data()

                return session.execute_read(read)
        except (DriverError, Neo4jError):
            return None

    def read_topology(self, layout):
        if self.driver is None:
            return None
        try:
            records, _, _ = self.driver.execute_query(
                TOPOLOGY_QUERY,
                sid=self.scenario,
                digest=self.digest,
                layout=layout,
                database_=self.database,
                routing_="r",
            )
            return records[0]["edges"] if records else None
        except (DriverError, Neo4jError):
            return None

    def read_facility_nodes(self):
        if self.driver is None or not self.facilities:
            return None
        try:
            with self.driver.session(database=self.database) as session:
                return session.execute_read(
                    read_facilities, self.scenario, self.digest, self.facilities
                )
        except (DriverError, Neo4jError):
            return None


class DecayHandler(BaseHTTPRequestHandler):
    def send_bytes(self, mime, body, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, payload, status=HTTPStatus.OK):
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        self.send_bytes("application/json", data, status)

    def do_GET(self):
        url = urlparse(self.path)
        assets = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/graph.html": ("graph.html", "text/html; charset=utf-8"),
            "/decay-summary.csv": ("decay-summary.csv", "text/csv; charset=utf-8"),
            "/fire-facilities.html": ("fire-facilities.html", "text/html; charset=utf-8"),
            "/fire-facilities.png": ("fire-facilities.png", "image/png"),
            "/fire-facilities.csv": ("fire-facilities.csv", "text/csv; charset=utf-8"),
            "/fire-facilities.geojson": ("fire-facilities.geojson", "application/geo+json"),
            "/neo4j-verification.json": ("neo4j-verification.json", "application/json"),
        }
        if url.path in assets:
            name, mime = assets[url.path]
            path = self.server.directory / name
            if path.exists():
                self.send_bytes(mime, path.read_bytes())
            else:
                self.send_json({"error": "asset_unavailable"}, HTTPStatus.NOT_FOUND)
            return
        if url.path == "/favicon.ico":
            self.send_bytes("image/x-icon", b"", HTTPStatus.NO_CONTENT)
            return
        if url.path == "/api/facilities" and not url.query:
            rows = self.server.read_facility_nodes()
            self.send_json(
                {"source": "neo4j", "facilities": rows}
                if rows is not None
                else {"source": "snapshot", "facilities": self.server.facilities}
            )
            return
        if url.path == "/api/topology":
            try:
                params = parse_qs(url.query, strict_parsing=True, max_num_fields=1)
                if set(params) != {"layout"} or len(params["layout"]) != 1:
                    raise ValueError
                layout = params["layout"][0]
                snapshot_edges = self.server.snapshot["scene"]["potential"][layout]
            except (KeyError, ValueError):
                self.send_json({"error": "unknown_layout"}, HTTPStatus.BAD_REQUEST)
                return
            rows = self.server.read_topology(layout)
            self.send_json(
                {"source": "neo4j", "edges": rows}
                if rows is not None
                else {"source": "snapshot", "edges": snapshot_edges}
            )
            return
        if url.path not in {"/api/run", "/api/contributions"}:
            self.send_json({"error": "unknown_route"}, HTTPStatus.NOT_FOUND)
            return
        expected = {"layout", "material", "seed", "profile"}
        if url.path == "/api/contributions":
            expected.add("target")
        try:
            values = parse_qs(url.query, max_num_fields=len(expected), strict_parsing=True)
            if set(values) != expected or any(len(v) != 1 for v in values.values()):
                raise ValueError
            if "target" in expected and values["target"][0] not in self.server.ids:
                raise ValueError
            layout, material, seed, profile = (
                values[key][0] for key in ("layout", "material", "seed", "profile")
            )
            times = self.server.snapshot["runs"][layout][material][seed][profile]
        except (KeyError, ValueError):
            self.send_json({"error": "unknown_scenario"}, HTTPStatus.BAD_REQUEST)
            return

        uid = run_uid(layout, material, seed, profile, self.server.scenario)
        if url.path == "/api/contributions":
            rows = self.server.read_graph(CONTRIBUTION_QUERY, uid, target=values["target"][0])
            if rows is None:
                self.send_json({"error": "graph_unavailable"}, HTTPStatus.SERVICE_UNAVAILABLE)
            else:
                self.send_json({"source": "neo4j", "contributions": rows})
            return
        rows = self.server.read_graph(RUN_QUERY, uid)
        if rows is not None:
            self.send_json({"source": "neo4j", "events": rows})
        else:
            events = sorted(
                (
                    dict(target=id_, time=time)
                    for id_, time in zip(self.server.ids, times)
                    if time >= 0
                ),
                key=lambda row: (row["time"], row["target"]),
            )
            self.send_json({"source": "snapshot", "events": events})

    def log_message(self, format, *args):
        if not self.path.startswith("/api/"):
            super().log_message(format, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--directory", type=Path, default=OUT)
    args = parser.parse_args()
    with DecayServer(args.port, args.offline, args.directory) as server:
        print(f"http://127.0.0.1:{args.port}/index.html", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
