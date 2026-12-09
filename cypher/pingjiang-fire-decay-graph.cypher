// Run each parameter command separately in Neo4j Browser.
// Any building inside the selection can be the single initial ignition.
:param seed => 'T147';
:param layout => 'baseline';
:param material => 'timber';
:param curve => 'decay';
:param observation => 24.0;
:param target => 'T074';

// Query 1. Find each building activated by the observation time.
MATCH (run:FireDecayRun {
  uid:'fire_decay_graph_20261206_v1|'+$layout+'|'+$material+'|'+$seed+'|'+$curve
})
MATCH (run)-[activation:FIRE_DECAY_ACTIVATES]->(building:FireDecayBuilding)
WHERE activation.time <= $observation
RETURN building.target_id AS building, activation.time AS time
ORDER BY time, building;

// Query 2. Show the propagation subgraph of this ignition and parameter combination.
// The relationship identifies direct geometry. Contribution integrates prior emission
// through the target's activation time for this specific simulation.
MATCH (run:FireDecayRun {
  uid:'fire_decay_graph_20261206_v1|'+$layout+'|'+$material+'|'+$seed+'|'+$curve
})
MATCH (run)-[a:FIRE_DECAY_ACTIVATES]->(target:FireDecayBuilding)
WHERE a.time <= $observation
OPTIONAL MATCH (run)-[start:FIRE_DECAY_ACTIVATES]->(source:FireDecayBuilding)
               -[edge:FIRE_DECAY_RADIATES_TO]->(target)
WHERE start.time < a.time AND edge.layout = run.layout
WITH run, source, start, edge, target, a, CASE WHEN source.target_id = run.seed
  THEN run.initial_strength ELSE run.secondary_strength END AS strength
RETURN source, edge, target, a.time AS activation_time,
       edge.coupling * strength * run.tau * (1-exp(-(a.time-start.time)/run.tau)) AS contribution
ORDER BY activation_time, contribution DESC;

// Query 3. Read the cumulative exposure sources of one target at its activation.
MATCH (run:FireDecayRun {
  uid:'fire_decay_graph_20261206_v1|'+$layout+'|'+$material+'|'+$seed+'|'+$curve
})
MATCH (run)-[a:FIRE_DECAY_ACTIVATES]->(target:FireDecayBuilding {target_id:$target})
MATCH (run)-[start:FIRE_DECAY_ACTIVATES]->(source:FireDecayBuilding)
      -[edge:FIRE_DECAY_RADIATES_TO]->(target)
WHERE start.time < a.time AND edge.layout = run.layout
WITH run, source, a, edge, start, CASE WHEN source.target_id = run.seed
  THEN run.initial_strength ELSE run.secondary_strength END AS strength
RETURN source.target_id AS source, start.time AS source_time, a.time AS target_time,
       edge.coupling * strength * run.tau * (1-exp(-(a.time-start.time)/run.tau)) AS contribution
ORDER BY contribution DESC, source;
