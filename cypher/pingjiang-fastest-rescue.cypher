// X0403 可替换为其他建筑编号。
MATCH (s:FireTravelScenario {uid: 'fire_combined_pingjiang_frame_20261207_v5'})
      -[best:FIRE_TRAVEL_FASTEST_TO]->(b:FireDecayBuilding {target_id: 'X0403'})
MATCH (s)-[:FIRE_TRAVEL_USES_FACILITY]->(f:FireFacilitySource)
      -[route:FIRE_TRAVEL_TO]->(b)
WHERE route.uid = best.route_uid
RETURN b.target_id AS building, f.name AS station, best.mode AS mode,
       best.status AS status, best.rescue_seconds / 60.0 AS rescue_minutes,
       best.reference_road_seconds / 60.0 AS road_reference_minutes,
       best.reference_gap_m AS reference_gap_m, route.uid AS route_uid;
