"""Read the audited OSM facility records used by the expanded fire graph."""

import csv


def facility_id(row):
    return row.get("facility_id") or row["osm_uid"]


def load_facilities(directory):
    path = directory / "fire-facilities.csv"
    if not path.is_file():
        return []
    with path.open(newline="") as stream:
        rows = [
            {
                key: value
                for key, value in row.items()
                if value or key not in {"facility_id", "building_id"}
            }
            for row in csv.DictReader(stream)
        ]
    if len({facility_id(row) for row in rows}) != len(rows):
        raise ValueError("Facility IDs must be unique")
    for row in rows:
        row["intersects_pingjiang_window"] = row["intersects_pingjiang_window"] == "True"
        for field in ("lon", "lat", "straight_line_to_window_m"):
            row[field] = float(row[field])
    return sorted(
        rows,
        key=lambda row: (
            row["facility_type"] != "fire_station",
            row["straight_line_to_window_m"],
            facility_id(row),
        ),
    )


FACILITIES_QUERY = """
MATCH (:FireDecayScenario {uid:$sid, source_digest:$digest})
      -[:FIRE_DECAY_RECORDS_FACILITY]->(facility:FireFacilitySource {scenario_id:$sid})
OPTIONAL MATCH (facility)-[:FIRE_FACILITY_LOCATED_IN_BUILDING]->(building:FireDecayBuilding
{scenario_id:$sid})
RETURN properties(facility) AS facility, collect(building.target_id) AS buildings
"""


def read_facilities(tx, scenario, digest, expected):
    actual = []
    for record in tx.run(FACILITIES_QUERY, sid=scenario, digest=digest):
        facility = record["facility"]
        if facility.pop("uid", None) != f"{scenario}|{facility_id(facility)}":
            return None
        building_id = facility.get("building_id")
        if record["buildings"] != ([building_id] if building_id else []):
            return None
        facility.pop("scenario_id", None)
        actual.append(facility)
    return (
        expected if sorted(actual, key=facility_id) == sorted(expected, key=facility_id) else None
    )
