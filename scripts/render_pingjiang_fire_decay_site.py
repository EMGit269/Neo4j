"""Render the existing decay snapshot as an interactive map and a topology-only graph."""

import argparse
import json
from pathlib import Path

import networkx as nx
from fire_decay_facility_nodes import load_facilities

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/fire_source_decay_20261206_v1"
MINUTES_PER_MODEL_UNIT = 1.8  # Peak-to-half heat flux in NIST TN 2235, Fig. 135(a).


def replace_page(directory, filename, template_name, token, payload):
    template = (ROOT / "web" / template_name).read_text()
    if template.count(token) != 1:
        raise ValueError(f"Expected exactly one {token} in {template_name}")
    target = directory / filename
    temporary = target.with_suffix(".html.part")
    temporary.write_text(template.replace(token, payload.replace("</", "<\\/")))
    temporary.replace(target)


def render_pages(snapshot_text, directory=OUT):
    snapshot = json.loads(snapshot_text)
    render_graph(snapshot, directory)
    page_data = {**snapshot, "minutes_per_model_unit": MINUTES_PER_MODEL_UNIT}
    if snapshot.get("fire_facilities_page"):
        page_data["fire_facilities"] = load_facilities(directory)
    map_data = json.dumps(page_data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    replace_page(
        directory,
        "index.html",
        "pingjiang-fire-source-decay.html",
        "__FIRE_SOURCE_DATA__",
        map_data,
    )


def render_graph(snapshot, directory=OUT):
    page_data = {**snapshot, "minutes_per_model_unit": MINUTES_PER_MODEL_UNIT}
    if snapshot.get("fire_facilities_page"):
        page_data["fire_facilities"] = load_facilities(directory)
    original_scene = snapshot["scene"]
    graph = nx.Graph()
    graph.add_nodes_from(row["target_id"] for row in original_scene["buildings"])
    for edges in original_scene["potential"].values():
        for source, target, coefficient in edges:
            current = graph.get_edge_data(source, target, {}).get("weight", 0)
            graph.add_edge(source, target, weight=max(current, coefficient**0.6))
    positions = nx.spring_layout(graph, seed=36, iterations=400, threshold=1e-6)
    building_fields = (
        "target_id",
        "source_id",
        "original_uid",
        "height_m",
        "height_field_verified",
        "footprint_area_m2",
        "concavity",
        "compactness",
        "elongation",
        "courtyard_ratio_status",
    )
    graph_scene = {
        "default_seed": original_scene["default_seed"],
        "potential": original_scene["potential"],
        "positions": {
            key: [round(float(x), 6) for x in coords] for key, coords in positions.items()
        },
        "buildings": [
            {key: row.get(key) for key in building_fields} for row in original_scene["buildings"]
        ],
    }
    if "layout_labels" in original_scene:
        graph_scene["layout_labels"] = original_scene["layout_labels"]
    topology = json.dumps(
        {**page_data, "scene": graph_scene},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    replace_page(
        directory,
        "graph.html",
        "pingjiang-fire-decay-topology.html",
        "__DECAY_TOPOLOGY_DATA__",
        topology,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=OUT)
    parser.add_argument("--graph-only", action="store_true")
    args = parser.parse_args()
    snapshot_text = (args.directory / "decay-snapshot.json").read_text()
    if args.graph_only:
        render_graph(json.loads(snapshot_text), args.directory)
    else:
        render_pages(snapshot_text, args.directory)
    print(args.directory / "graph.html")
