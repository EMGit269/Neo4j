"""Auditable finite building-morphology searches, sharing a geometry evaluator.

Beam, UCT MCTS and NSGA-II are implemented here; exact finite-state CP-SAT scheduling
uses the official OR-Tools package. No trained model, and no claim of legal alteration.
"""

import itertools
import math
import random
import time
from dataclasses import dataclass, field


def state_key(state):
    return "".join(map(str, state))


def objectives(record):
    """All maximized; separate role coverage, then footprint loss, then capped distance."""
    return (
        min(record["F_reachable"], record["M_reachable"]),
        record["F_reachable"] + record["M_reachable"],
        -record["area_cm2"],
        -record["capped_distance_mm"],
    )


def legal_states(n, feasible):
    return [s for s in itertools.product(range(3), repeat=n) if feasible(s)]


def successors(state, feasible):
    # Two alternatives per building; an edit is irreversible within a design branch.
    result = []
    for i, value in enumerate(state):
        if value:
            continue
        for choice in [1, 2]:
            nxt = list(state)
            nxt[i] = choice
            nxt = tuple(nxt)
            if feasible(nxt):
                result.append((f"B{i + 1:02d}.{choice}", nxt))
    return result


def beam_search(n, evaluate, feasible, width=4, depth=3):
    start = time.perf_counter()
    zero = (0,) * n
    beam = [zero]
    hist = [
        dict(step=0, state=state_key(zero), frontier=[state_key(zero)], expanded=[], sequence=[])
    ]
    sequences = {zero: []}
    best = zero
    seen = {zero}
    for level in range(1, depth + 1):
        candidates = {}
        for state in beam:
            for aid, nxt in successors(state, feasible):
                if nxt not in candidates:
                    candidates[nxt] = sequences[state] + [aid]
        if not candidates:
            break
        for state in candidates:
            evaluate(state)
            seen.add(state)
        beam = sorted(
            candidates, key=lambda s: (objectives(evaluate(s)), state_key(s)), reverse=True
        )[:width]
        sequences.update(candidates)
        layer_best = beam[0]
        if objectives(evaluate(layer_best)) > objectives(evaluate(best)):
            best = layer_best
        hist.append(
            dict(
                step=level,
                state=state_key(layer_best),
                incumbent=state_key(best),
                frontier=[state_key(s) for s in beam],
                expanded=[state_key(s) for s in candidates],
                sequence=sequences[layer_best],
            )
        )
    return dict(
        method="beam",
        best=state_key(best),
        sequence=sequences[best],
        history=hist,
        unique_states_requested=len(seen),
        search_wall_seconds=time.perf_counter() - start,
        status="heuristic_no_global_optimality_guarantee",
    )


@dataclass
class SearchNode:
    state: tuple
    parent: int | None
    action: str | None
    children: list = field(default_factory=list)
    untried: list | None = None
    visits: int = 0
    value_sum: float = 0


def mcts_search(n, evaluate, feasible, config, seed):
    start = time.perf_counter()
    rng = random.Random(seed)
    zero = (0,) * n
    nodes = [SearchNode(zero, None, None)]
    best = zero
    best_sequence = []
    seen = {zero}
    hist = []

    def utility(record):
        # Mixed-radix lexicographic encoding; no freely weighted social score.
        # All caps and precisions are explicit so higher digits dominate lower ones.
        a, b, negarea, negdist = objectives(record)
        code = ((a * 333 + b) * 800001 + (800000 + negarea)) * 664000001 + (664000000 + negdist)
        bound = ((166 * 333 + 332) * 800001 + 800000) * 664000001 + 664000000
        return code / bound

    def assess(state):
        seen.add(state)
        return evaluate(state)

    for iteration in range(1, config["iterations"] + 1):
        index = 0
        trail = [0]
        sequence = []
        while True:
            node = nodes[index]
            if node.untried is None:
                node.untried = successors(node.state, feasible)
                rng.shuffle(node.untried)
            if node.untried:
                aid, nxt = node.untried.pop()
                child = len(nodes)
                nodes.append(SearchNode(nxt, index, aid))
                node.children.append(child)
                index = child
                trail.append(index)
                sequence.append(aid)
                break
            if not node.children:
                break

            def ucb(j):
                child = nodes[j]
                return child.value_sum / child.visits + config["exploration"] * math.sqrt(
                    math.log(max(1, node.visits)) / child.visits
                )

            index = max(node.children, key=lambda j: (ucb(j), -j))
            trail.append(index)
            sequence.append(nodes[index].action)
        state = nodes[index].state
        assess(state)
        rollout_sequence = list(sequence)
        while True:
            choices = successors(state, feasible)
            if not choices or rng.random() < config["rollout_stop_probability"]:
                break
            aid, state = rng.choice(choices)
            rollout_sequence.append(aid)
            assess(state)
        record = assess(state)
        reward = utility(record)
        for j in trail:
            nodes[j].visits += 1
            nodes[j].value_sum += reward
        if objectives(record) > objectives(assess(best)):
            best = state
            best_sequence = rollout_sequence
        hist.append(
            dict(
                step=iteration,
                state=state_key(state),
                incumbent=state_key(best),
                sequence=rollout_sequence,
                tree_path=trail,
                nodes_created=len(nodes),
                root_visits=nodes[0].visits,
                trail_visits=[nodes[j].visits for j in trail],
                root_branches=[dict(node=j, visits=nodes[j].visits) for j in nodes[0].children],
            )
        )
    return dict(
        method="mcts",
        best=state_key(best),
        sequence=best_sequence,
        history=hist,
        tree=[
            dict(
                id=i,
                state=state_key(v.state),
                parent=v.parent,
                action=v.action,
                visits=v.visits,
                value_mean=v.value_sum / v.visits if v.visits else None,
            )
            for i, v in enumerate(nodes)
        ],
        unique_states_requested=len(seen),
        seed=seed,
        search_wall_seconds=time.perf_counter() - start,
        status="UCT_random_rollout_heuristic_no_global_optimality_guarantee",
    )


def dominates(a, b):
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))


def nondominated_fronts(values):
    domination = [[] for _ in values]
    counts = [0] * len(values)
    first = []
    for i, a in enumerate(values):
        for j, b in enumerate(values):
            if dominates(a, b):
                domination[i].append(j)
            elif dominates(b, a):
                counts[i] += 1
        if counts[i] == 0:
            first.append(i)
    fronts = []
    current = first
    while current:
        fronts.append(current)
        following = []
        for i in current:
            for j in domination[i]:
                counts[j] -= 1
                if counts[j] == 0:
                    following.append(j)
        current = following
    return fronts


def crowding(values, indices):
    distance = {i: 0.0 for i in indices}
    if len(indices) <= 2:
        return {i: float("inf") for i in indices}
    for axis in range(len(values[0])):
        ordered = sorted(indices, key=lambda i: (values[i][axis], i))
        lo, hi = values[ordered[0]][axis], values[ordered[-1]][axis]
        if hi == lo:
            continue
        distance[ordered[0]] = distance[ordered[-1]] = float("inf")
        for p in range(1, len(ordered) - 1):
            distance[ordered[p]] += (
                values[ordered[p + 1]][axis] - values[ordered[p - 1]][axis]
            ) / (hi - lo)
    return distance


def nsga2_search(n, evaluate, feasible, config, seed):
    start = time.perf_counter()
    rng = random.Random(seed)
    seen = set()

    def assess(s):
        seen.add(s)
        r = evaluate(s)
        return (
            -min(r["F_reachable"], r["M_reachable"]),
            -(r["F_reachable"] + r["M_reachable"]),
            r["area_cm2"],
            r["capped_distance_mm"],
        )

    def repair(s):
        s = list(s)
        while not feasible(tuple(s)):
            changed = [i for i, v in enumerate(s) if v]
            if not changed:
                raise ValueError("Zero state is infeasible")
            s[rng.choice(changed)] = 0
        return tuple(s)

    population = [(0,) * n]
    while len(population) < config["population"]:
        s = repair(tuple(rng.randrange(3) for _ in range(n)))
        if s not in population:
            population.append(s)
    hist = []
    for generation in range(config["generations"] + 1):
        vals = [assess(s) for s in population]
        fronts = nondominated_fronts(vals)
        rank = {i: r for r, f in enumerate(fronts) for i in f}
        distances = {i: d for f in fronts for i, d in crowding(vals, f).items()}
        best = max(population, key=lambda s: objectives(evaluate(s)))
        hist.append(
            dict(
                step=generation,
                state=state_key(best),
                population=[state_key(s) for s in population],
                pareto=[state_key(population[i]) for i in fronts[0]],
                nondomination_ranks=[rank[i] for i in range(len(population))],
            )
        )
        if generation == config["generations"]:
            break

        def tournament():
            i, j = rng.sample(range(len(population)), 2)
            winner = min([i, j], key=lambda k: (rank[k], -distances[k], rng.random()))
            return population[winner]

        children = []
        attempts = 0
        while len(children) < config["population"] and attempts < config["population"] * 100:
            attempts += 1
            a, b = tournament(), tournament()
            child = list(a)
            if rng.random() < config["crossover_probability"]:
                child = [x if rng.random() < 0.5 else y for x, y in zip(a, b)]
            for i in range(n):
                if rng.random() < 1 / n:
                    child[i] = rng.choice([x for x in range(3) if x != child[i]])
            child = repair(tuple(child))
            if child not in children:
                children.append(child)
        combined = list(dict.fromkeys(population + children))
        vals = [assess(s) for s in combined]
        nextpop = []
        for front in nondominated_fronts(vals):
            if len(nextpop) + len(front) <= config["population"]:
                nextpop.extend(combined[i] for i in front)
            else:
                d = crowding(vals, front)
                nextpop.extend(
                    combined[i]
                    for i in sorted(front, key=lambda i: (-d[i], state_key(combined[i])))[
                        : config["population"] - len(nextpop)
                    ]
                )
                break
        population = nextpop
    pareto = hist[-1]["pareto"]
    return dict(
        method="nsga2",
        best=hist[-1]["state"],
        pareto=pareto,
        history=hist,
        unique_states_requested=len(seen),
        seed=seed,
        search_wall_seconds=time.perf_counter() - start,
        status="NSGA_II_elitist_nondominated_sort_crowding_tournament_uniform_crossover_discrete_mutation",
    )


def schedule_cpsat(states, evaluate, feasible, transition_metrics, config):
    """Exact CP-SAT over enumerated geometric states and legal one-edit transitions.

    This finite-state table is valid because all geometry-dependent service metrics
    are recomputed for EVERY state and temporary-closure transition, not a fixed matrix.
    """
    from importlib.metadata import version

    from ortools.sat.python import cp_model

    start = time.perf_counter()
    n = len(states[0])
    lookup = {s: i for i, s in enumerate(states)}
    zero = (0,) * n
    zero_id = lookup[zero]
    records = [evaluate(s) for s in states]
    transitions = []
    transition_lookup = {}
    action_labels = [None] + [f"B{i + 1:02d}.{v}" for i in range(n) for v in [1, 2]]
    for s in states:
        for action, nxt in [(None, s)] + successors(s, feasible):
            r, rr = evaluate(s), evaluate(nxt)
            area = rr["area_cm2"] - r["area_cm2"]
            if area > round(config["maximum_stage_removed_area_m2"] * 10000):
                continue
            construction = transition_metrics(s, action)
            if any(
                construction[k + "_reachable"]
                < records[zero_id][k + "_reachable"]
                - config["maximum_temporary_lost_targets_per_role"]
                for k in ["F", "M"]
            ):
                continue
            row = (
                lookup[s],
                lookup[nxt],
                action_labels.index(action),
                area,
                min(construction["F_reachable"], construction["M_reachable"]),
                construction["F_reachable"] + construction["M_reachable"],
            )
            transitions.append(row)
            transition_lookup[(row[0], row[1])] = dict(
                action=action, construction=construction, stage_removed_area_m2=area / 10000
            )
    model = cp_model.CpModel()
    T = config["stages"]
    sv = [model.new_int_var(0, len(states) - 1, f"state_{t}") for t in range(T + 1)]
    model.add(sv[0] == zero_id)
    mincov = [min(r["F_reachable"], r["M_reachable"]) for r in records]
    totalcov = [r["F_reachable"] + r["M_reachable"] for r in records]
    areas = [r["area_cm2"] for r in records]
    distances = [r["capped_distance_mm"] for r in records]
    mins = []
    totals = []
    construction_mins = []
    construction_totals = []
    for t in range(1, T + 1):
        action = model.new_int_var(0, len(action_labels) - 1, f"action_{t}")
        amount = model.new_int_var(
            0, round(config["maximum_stage_removed_area_m2"] * 10000), f"amount_{t}"
        )
        cm = model.new_int_var(0, 166, f"construction_min_{t}")
        ct = model.new_int_var(0, 332, f"construction_total_{t}")
        model.add_allowed_assignments([sv[t - 1], sv[t], action, amount, cm, ct], transitions)
        construction_mins.append(cm)
        construction_totals.append(ct)
        m = model.new_int_var(0, 166, f"min_{t}")
        total = model.new_int_var(0, 332, f"total_{t}")
        model.add_element(sv[t], mincov, m)
        model.add_element(sv[t], totalcov, total)
        mins.append(m)
        totals.append(total)
    finalarea = model.new_int_var(0, max(areas), "final_area")
    model.add_element(sv[-1], areas, finalarea)
    finaldistance = model.new_int_var(0, max(distances), "final_distance")
    model.add_element(sv[-1], distances, finaldistance)
    levels = [
        ("terminal_min_coverage", mins[-1], True),
        ("terminal_total_coverage", totals[-1], True),
        ("stage_min_coverage_sum", sum(mins), True),
        ("construction_min_coverage_sum", sum(construction_mins), True),
        ("removed_footprint_cm2", finalarea, False),
        ("terminal_capped_distance_mm", finaldistance, False),
    ]
    stages = []
    solver = None
    for name, expression, maximize in levels:
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = config["time_limit_seconds_per_objective"]
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 20261201
        (model.maximize if maximize else model.minimize)(expression)
        status = solver.solve(model)
        info = dict(
            objective=name,
            status=solver.status_name(status),
            wall_seconds=solver.wall_time,
            best_bound=solver.best_objective_bound,
        )
        if status not in [cp_model.OPTIMAL, cp_model.FEASIBLE]:
            return dict(method="cpsat", status=info["status"], levels=stages + [info], history=[])
        value = solver.value(expression)
        info["value"] = value
        stages.append(info)
        if status != cp_model.OPTIMAL:
            break
        model.add(expression == value)
    path = [solver.value(s) for s in sv]
    hist = [dict(step=0, state=state_key(zero), action=None, sequence=[])]
    sequence = []
    for t, (a, b) in enumerate(zip(path[:-1], path[1:]), 1):
        transition = transition_lookup[(a, b)]
        if transition["action"]:
            sequence.append(transition["action"])
        hist.append(dict(step=t, state=state_key(states[b]), sequence=list(sequence), **transition))
    # Independent finite-state dynamic programming over the same full transition DAG.
    by_from = {i: [] for i in range(len(states))}
    for row in transitions:
        by_from[row[0]].append(row)
    dp = {zero_id: ((0, 0), [zero_id])}
    for t in range(T):
        nxt = {}
        for previous, (score, trail) in dp.items():
            for row in by_from[previous]:
                target = row[1]
                newscore = (score[0] + mincov[target], score[1] + row[4])
                if target not in nxt or newscore > nxt[target][0]:
                    nxt[target] = (newscore, trail + [target])
        dp = nxt

    def key(item):
        state, (score, trail) = item
        return (
            mincov[state],
            totalcov[state],
            score[0],
            score[1],
            -areas[state],
            -distances[state],
        )

    independent = max(dp.items(), key=key)
    exact_objective = key(independent)
    cp_objective = (
        mincov[path[-1]],
        totalcov[path[-1]],
        sum(mincov[j] for j in path[1:]),
        sum(
            transition_lookup[(a, b)]["construction"]["minimum_reachable"]
            for a, b in zip(path[:-1], path[1:])
        ),
        -areas[path[-1]],
        -distances[path[-1]],
    )
    all_optimal = all(i["status"] == "OPTIMAL" for i in stages) and len(stages) == len(levels)
    if all_optimal:
        assert cp_objective == exact_objective, (cp_objective, exact_objective)
    return dict(
        method="cpsat",
        best=state_key(states[path[-1]]),
        sequence=sequence,
        history=hist,
        status="OPTIMAL" if all_optimal else "FEASIBLE",
        levels=stages,
        independent_dynamic_program_objective=list(exact_objective),
        cpsat_objective=list(cp_objective),
        independent_dynamic_program_matches=cp_objective == exact_objective,
        allowed_transitions=len(transitions),
        finite_states=len(states),
        ortools_version=version("ortools"),
        search_wall_seconds=time.perf_counter() - start,
        scope=(
            "Only enumerated geometry states and abstract one-action stages; "
            "not verified construction feasibility"
        ),
    )
