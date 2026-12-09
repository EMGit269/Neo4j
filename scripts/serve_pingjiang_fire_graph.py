"""Serve the whole-building map and parameterized graph queries on loopback."""

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from build_pingjiang_fire_graph import LAYOUTS, MATERIALS, OUT, ROOT, graph_driver, read_run, run_id
from neo4j.exceptions import DriverError, Neo4jError


class FireGraphServer(ThreadingHTTPServer):
    def __init__(self, port, offline=False):
        self.saved_runs = json.loads((OUT / "runs.json").read_text())
        self.assets = {
            "/": (
                "text/html; charset=utf-8",
                (ROOT / "web/pingjiang-fire-building-graph.html").read_bytes(),
            ),
            "/scene.json": ("application/json", (OUT / "scene.json").read_bytes()),
        }
        self.assets["/index.html"] = self.assets["/"]
        self.driver = None
        if not offline:
            try:
                self.driver, self.database = graph_driver()
            except RuntimeError:
                pass
        super().__init__(("127.0.0.1", port), FireGraphHandler)

    def server_close(self):
        super().server_close()
        if self.driver is not None:
            self.driver.close()

    def load_run(self, uid):
        if self.driver is not None:
            try:
                with self.driver.session(database=self.database) as session:
                    run = session.execute_read(read_run, uid)
                if run is not None:
                    return {"source": "neo4j", "run": run}
            except (DriverError, Neo4jError):
                pass
        return {"source": "snapshot", "run": self.saved_runs[uid]}


class FireGraphHandler(BaseHTTPRequestHandler):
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

    def send_json(self, data, status=HTTPStatus.OK):
        self.send_bytes(
            "application/json",
            json.dumps(data, ensure_ascii=False, allow_nan=False).encode(),
            status,
        )

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in self.server.assets:
            self.send_bytes(*self.server.assets[url.path])
            return
        if url.path == "/favicon.ico":
            self.send_bytes("image/x-icon", b"", HTTPStatus.NO_CONTENT)
            return
        if url.path != "/api/run":
            self.send_json({"error": "unknown_route"}, HTTPStatus.NOT_FOUND)
            return
        try:
            values = parse_qs(url.query, max_num_fields=3)
            if set(values) != {"layout", "material", "seed"} or any(
                len(v) != 1 for v in values.values()
            ):
                raise ValueError
            layout, material, seed = (values[key][0] for key in ("layout", "material", "seed"))
            if layout not in LAYOUTS or material not in MATERIALS:
                raise ValueError
            uid = run_id(layout, material, seed)
            if uid not in self.server.saved_runs:
                raise ValueError
        except ValueError:
            self.send_json({"error": "unknown_scenario"}, HTTPStatus.BAD_REQUEST)
            return
        self.send_json(self.server.load_run(uid))

    def log_message(self, format, *args):
        if not self.path.startswith("/api/run?"):
            super().log_message(format, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8776)
    parser.add_argument(
        "--offline", action="store_true", help="Use the validated local scenario snapshot"
    )
    args = parser.parse_args()
    with FireGraphServer(args.port, args.offline) as server:
        print(f"http://127.0.0.1:{args.port}/index.html", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
