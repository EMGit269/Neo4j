"""Serve the three verified Pingjiang demonstrations under one local interface."""

import argparse
import json
from http import HTTPStatus
from shutil import copyfile
from urllib.parse import urlparse

from run_pingjiang_fire_combined import combined_configuration
from run_pingjiang_fire_expanded import FRAME_OUT, ROOT
from serve_pingjiang_fire_decay import DecayHandler, DecayServer

WORKSPACE = ROOT / "outputs/pingjiang_fire_workspace_20261207_v1"
_, ROUTES = combined_configuration(False, use_osm_overlap=True)
PAGES = {
    "graph": (
        FRAME_OUT / "graph.html",
        "pingjiang-fire-decay-topology.html",
        '<script type="application/json" id="dataset">',
        "__DECAY_TOPOLOGY_DATA__",
    ),
    "simulation": (
        FRAME_OUT / "index.html",
        "pingjiang-fire-source-decay.html",
        '<script type="application/json" id="fire-source-data">',
        "__FIRE_SOURCE_DATA__",
    ),
    "routes": (
        ROUTES / "index.html",
        "pingjiang-fire-travel.html",
        '<script id="route-data" type="application/json">',
        "__ROUTE_DATA__",
    ),
}


def read_payload(source, dataset):
    _, opening, tail = source.read_text().partition(dataset)
    payload, closing, _ = tail.partition("</script>")
    if not (opening and payload and closing):
        raise ValueError(f"Missing page data in {source}")
    return payload


def fastest_rescue_payload(routes):
    stations = {row[0]: row[1] for row in routes["stations"]}
    summaries = {}
    for building_id, (station, mode, *_) in routes["stationComparison"].items():
        result = routes["results"][station][mode][building_id]
        status, minutes = result[:2]
        summary = dict(status=status, minutes=minutes, station=stations[station], mode=mode)
        if status == "needs_frontage_review":
            summary["minutes"], summary["reference_gap_m"] = result[14:16]
        summaries[building_id] = summary
    return json.dumps(
        summaries, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).replace("<", "\\u003c")


def build_workspace():
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    route_source, _, route_dataset, _ = PAGES["routes"]
    route_payload = read_payload(route_source, route_dataset)
    fastest_rescue = fastest_rescue_payload(json.loads(route_payload))
    for view, (source, template, dataset, token) in PAGES.items():
        payload = route_payload if view == "routes" else read_payload(source, dataset)
        html = (ROOT / "web" / template).read_text()
        if html.count(dataset + token) != 1 or html.count("<body>") != 1:
            raise ValueError(f"Unexpected document structure in {template}")
        html = html.replace(
            "</head>", '<link rel="stylesheet" href="workspace-layout.css">\n</head>', 1
        )
        html = html.replace(
            "<body>", f'<body class="fire-workspace view-{view}" data-view="{view}">', 1
        )
        scripts = f'<script src="workspace-layout.js"></script>\n{dataset}{payload}'
        if view == "graph":
            scripts = (
                '<script id="fastest-rescue" type="application/json">'
                f"{fastest_rescue}</script>\n{scripts}"
            )
        html = html.replace(dataset + token, scripts, 1)
        target = WORKSPACE / f"{view}.html"
        temporary = target.with_suffix(".html.part")
        temporary.write_text(html)
        temporary.replace(target)
    for filename in ("workspace-layout.js", "workspace-layout.css"):
        copyfile(ROOT / "web/pingjiang-fire-workspace" / filename, WORKSPACE / filename)


class WorkspaceHandler(DecayHandler):
    assets = {
        "/": (WORKSPACE / "graph.html", "text/html"),
        "/index.html": (WORKSPACE / "graph.html", "text/html"),
        "/graph.html": (WORKSPACE / "graph.html", "text/html"),
        "/simulation.html": (WORKSPACE / "simulation.html", "text/html"),
        "/routes.html": (WORKSPACE / "routes.html", "text/html"),
        "/workspace-layout.css": (WORKSPACE / "workspace-layout.css", "text/css"),
        "/workspace-layout.js": (WORKSPACE / "workspace-layout.js", "text/javascript"),
        "/routes.csv": (ROUTES / "routes.csv", "text/csv"),
        "/fastest-two-stations.csv": (ROUTES / "fastest-two-stations.csv", "text/csv"),
    }

    def do_GET(self):
        asset = self.assets.get(urlparse(self.path).path)
        if asset is None:
            super().do_GET()
            return
        path, mime = asset
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self.send_json({"error": "asset_unavailable"}, HTTPStatus.NOT_FOUND)
            return
        self.send_bytes(f"{mime}; charset=utf-8", body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    build_workspace()
    if args.build_only:
        print(WORKSPACE)
        return
    with DecayServer(args.port, args.offline, FRAME_OUT) as server:
        server.RequestHandlerClass = WorkspaceHandler
        print(f"http://127.0.0.1:{args.port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
