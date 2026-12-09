// Neo4j Browser. Run each parameter command on its own, then choose a query.
:param scenario => 'fire_building_graph_20261203_v1';
:param seed => 'T147';
:param layout => 'baseline';
:param material => 'timber';
:param round => 24;

// Buildings activated through the selected round, with all contributing buildings.
// The optional match retains the forced ignition, including runs with no spread.
MATCH (run:FireGraphRun {uid:$scenario+'|'+$layout+'|'+$material+'|'+$seed})
MATCH (run)-[activation:FIRE_ACTIVATED]->(target:FireGraphBuilding)
WHERE activation.round <= $round
OPTIONAL MATCH (source:FireGraphBuilding)-[contribution:FIRE_THRESHOLD_CONTRIBUTION {run_uid:run.uid}]->(target)
RETURN target.target_id AS building, activation.round AS round,
       activation.exposure AS total_exposure,
       source.target_id AS contributor, contribution.exposure AS exposure,
       contribution.share AS share
ORDER BY round, building, exposure DESC;

// Same scenario as a relationship graph. Includes the initial building when isolated.
MATCH (run:FireGraphRun {uid:$scenario+'|'+$layout+'|'+$material+'|'+$seed})
MATCH (run)-[activation:FIRE_ACTIVATED]->(target:FireGraphBuilding)
WHERE activation.round <= $round
OPTIONAL MATCH (source:FireGraphBuilding)-[contribution:FIRE_THRESHOLD_CONTRIBUTION {run_uid:run.uid}]->(target)
RETURN source, contribution, target;

// Direct geometric exposure from the building, independent of propagation thresholds.
MATCH (source:FireGraphBuilding {uid:$scenario+'|'+$seed})
MATCH (source)-[edge:FIRE_POTENTIAL_EXPOSURE {layout:$layout}]->(target:FireGraphBuilding)
RETURN source.target_id AS source, target.target_id AS target,
       edge.receiving_coupling AS coupling, edge.hits AS sampled_hits
ORDER BY coupling DESC;
