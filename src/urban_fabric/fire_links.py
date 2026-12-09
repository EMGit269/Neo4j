"""3D first-hit lateral-envelope radiation geometry and uncalibrated fire cascades.

Geometric factors are estimated by cosine-weighted quasi-Monte Carlo ray casting.
No empirical material constants, physical ignition time, or fire probability are inferred.
"""

import math

import numpy as np
from scipy.stats import qmc
from shapely import get_coordinates, get_parts, intersection
from shapely.geometry import LineString, MultiPolygon
from shapely.geometry.polygon import orient
from shapely.strtree import STRtree


def lateral_segments(footprint, height):
    """Outward normals for exterior and courtyard boundary segments; actual metre units."""
    parts = list(footprint.geoms) if isinstance(footprint, MultiPolygon) else [footprint]
    segments = []
    for part in parts:
        polygon = orient(part, sign=1.0)
        for ring in [polygon.exterior, *polygon.interiors]:
            coords = list(ring.coords)
            for a, b in zip(coords[:-1], coords[1:]):
                dx, dy = b[0] - a[0], b[1] - a[1]
                length = math.hypot(dx, dy)
                if length < 1e-8:
                    continue
                segments.append(
                    dict(
                        start=a[:2],
                        dx=dx,
                        dy=dy,
                        length=length,
                        nx=dy / length,
                        ny=-dx / length,
                        height=float(height),
                        area_m2=length * height,
                    )
                )
    return segments


def sample_emission(footprint, height, exponent, seed, offset=1e-5):
    segments = lateral_segments(footprint, height)
    areas = np.array([s["area_m2"] for s in segments])
    total = float(areas.sum())
    if total <= 0:
        raise ValueError("Positive lateral envelope area is required")
    samples = qmc.Sobol(d=5, scramble=True, seed=seed).random_base2(exponent)
    cumulative = np.cumsum(areas) / total
    indices = np.searchsorted(cumulative, samples[:, 0], side="right")
    chosen = [segments[i] for i in indices]
    normals = np.array([[s["nx"], s["ny"]] for s in chosen])
    tangents = np.array([[s["dx"] / s["length"], s["dy"] / s["length"]] for s in chosen])
    starts = np.array([s["start"] for s in chosen])
    delta = np.array([[s["dx"], s["dy"]] for s in chosen])
    xy = starts + delta * samples[:, 1, None] + normals * offset
    z = height * samples[:, 2]
    normal_component = np.sqrt(1 - samples[:, 3])
    tangent_component = np.sqrt(samples[:, 3])
    angle = 2 * np.pi * samples[:, 4]
    direction_xy = (
        normal_component[:, None] * normals
        + (tangent_component * np.cos(angle))[:, None] * tangents
    )
    direction_z = tangent_component * np.sin(angle)
    return np.column_stack([xy, z]), np.column_stack([direction_xy, direction_z]), total


class PrismScene:
    def __init__(self, ids, footprints, heights):
        self.ids = list(ids)
        self.footprints = np.array(footprints, dtype=object)
        self.heights = np.asarray(heights, dtype=float)
        self.tree = STRtree(self.footprints)
        if np.any(self.heights <= 0):
            raise ValueError("All blocker heights must be positive")

    def cast(self, origins, directions, max_length):
        """First intersection with a ground-to-height prism, including concave plans.

        The horizontal polygon-intersection interval is intersected with the vertical
        slab interval. This catches a ray entering a building ABOVE its roof and then
        descending into the roof before leaving its footprint.
        """
        origins = np.asarray(origins, dtype=float)
        directions = np.asarray(directions, dtype=float)
        n = len(origins)
        limit = np.full(n, float(max_length))
        downward = directions[:, 2] < -1e-12
        limit[downward] = np.minimum(
            limit[downward], -origins[downward, 2] / directions[downward, 2]
        )
        limit = np.maximum(limit, 0)
        endpoints = origins[:, :2] + directions[:, :2] * limit[:, None]
        lines = np.array(
            [LineString([a, b]) for a, b in zip(origins[:, :2], endpoints)], dtype=object
        )
        horizontal_norm2 = np.sum(directions[:, :2] ** 2, axis=1)
        pairs = self.tree.query(lines, predicate="intersects")
        earliest = np.full(n, np.inf)
        hit = np.full(n, -1, dtype=int)
        if pairs.shape[1]:
            intersections = intersection(lines[pairs[0]], self.footprints[pairs[1]])
            parts, part_parent = get_parts(intersections, return_index=True)
            coords, coord_parent = get_coordinates(parts, return_index=True)
            if len(coords):
                ray_for_part = pairs[0, part_parent]
                prism_for_part = pairs[1, part_parent]
                ray_for_coord = ray_for_part[coord_parent]
                t = np.sum(
                    (coords - origins[ray_for_coord, :2]) * directions[ray_for_coord, :2], axis=1
                ) / np.maximum(horizontal_norm2[ray_for_coord], 1e-24)
                lo = np.full(len(parts), np.inf)
                hi = np.full(len(parts), -np.inf)
                np.minimum.at(lo, coord_parent, t)
                np.maximum.at(hi, coord_parent, t)
                dz = directions[ray_for_part, 2]
                z0 = origins[ray_for_part, 2]
                heights = self.heights[prism_for_part]
                vertical_lo = np.full(len(parts), -np.inf)
                vertical_hi = np.full(len(parts), np.inf)
                moving = np.abs(dz) > 1e-12
                t0 = -z0[moving] / dz[moving]
                t1 = (heights[moving] - z0[moving]) / dz[moving]
                vertical_lo[moving] = np.minimum(t0, t1)
                vertical_hi[moving] = np.maximum(t0, t1)
                outside = (~moving) & ((z0 < 0) | (z0 > heights))
                vertical_lo[outside] = np.inf
                enter = np.maximum(np.maximum(lo, vertical_lo), 0)
                leave = np.minimum(np.minimum(hi, vertical_hi), limit[ray_for_part])
                valid = (
                    (enter <= leave - 1e-9)
                    & np.isfinite(enter)
                    & (horizontal_norm2[ray_for_part] > 1e-20)
                )
                indices = np.flatnonzero(valid)
                # Stable deterministic tie break by source scene order, with first time primary.
                ordered = indices[
                    np.lexsort((prism_for_part[indices], enter[indices], ray_for_part[indices]))
                ]
                if len(ordered):
                    first = np.r_[True, np.diff(ray_for_part[ordered]) != 0]
                    take = ordered[first]
                    hit[ray_for_part[take]] = prism_for_part[take]
                    earliest[ray_for_part[take]] = enter[take]
        return hit, earliest, limit


def exposure_network(selected, context, config, exponent=None, max_length=None):
    """Return first-hit F_source,target and receiving-envelope energy coupling.

    F_ij is the fraction of cosine-emitted lateral rays from i that first hit j.
    g_ij = lateral_A_i / envelope_A_j * F_ij estimates mean side+flat-roof receiving
    irradiation / unit source lateral radiosity. Roofs receive but do not emit here.
    This is NOT a reciprocal total-envelope view-factor matrix. Reciprocity is checked
    separately using lateral-to-lateral hits, with finite sampling error retained.
    """
    exponent = exponent if exponent is not None else config["rays_exponent"]
    max_length = max_length if max_length is not None else config["max_ray_length_m"]
    selected = selected.sort_values("target_id").reset_index(drop=True)
    ids = selected.id.tolist()
    n = len(ids)
    id_to_target = {id_: i for i, id_ in enumerate(ids)}
    context = context.drop_duplicates("id").copy()
    # Replace any selected source geometries by the current independent layout copy.
    static = context[~context.id.isin(ids)]
    import pandas as pd

    scene_rows = pd.concat([selected, static], ignore_index=True)
    scene = PrismScene(
        scene_rows.id.tolist(), scene_rows.geometry.tolist(), scene_rows.height_extent_m.tolist()
    )
    scene_to_selected = np.array([id_to_target.get(id_, -1) for id_ in scene.ids])
    contact = np.zeros((n, n), dtype=bool)
    reviews = []
    for i, row in enumerate(selected.itertuples()):
        candidates = selected.sindex.query(
            row.geometry, predicate="dwithin", distance=config["contact_review_distance_m"]
        )
        for j in candidates:
            if i >= j:
                continue
            other = selected.iloc[j]
            gap = row.geometry.distance(other.geometry)
            overlap = row.geometry.intersection(other.geometry).area
            contact[i, j] = contact[j, i] = True
            reviews.append(
                dict(
                    a=row.target_id,
                    b=other.target_id,
                    a_source_id=row.id,
                    b_source_id=other.id,
                    gap_m=gap,
                    overlap_area_m2=overlap,
                    reason="overlap_source_conflict"
                    if overlap > 1e-8
                    else "touching_or_subresolution_gap",
                    propagation_enabled=False,
                    evidence_status="geometry_derived",
                    shared_wall_fire_resistance="unknown",
                )
            )
    F = np.zeros((n, n))
    areas = np.zeros(n)
    roof_counts = np.zeros((n, n), dtype=int)
    receiving_areas = np.array(
        [
            row.geometry.length * row.height_extent_m + row.geometry.area
            for row in selected.itertuples()
        ]
    )
    counts = np.zeros((n, n), dtype=int)
    ray_audit = []
    examples = []
    for i, row in enumerate(selected.itertuples()):
        origins, directions, area = sample_emission(
            row.geometry,
            float(row.height_extent_m),
            exponent,
            config["sample_seed"] + i,
            config["start_offset_m"],
        )
        areas[i] = area
        hit, t, limits = scene.cast(origins, directions, max_length)
        target = np.full(len(hit), -1, dtype=int)
        valid = hit >= 0
        target[valid] = scene_to_selected[hit[valid]]
        source_hit = target == i
        contact_hit = np.zeros(len(hit), dtype=bool)
        target_indices = np.flatnonzero(target >= 0)
        contact_hit[target_indices] = contact[i, target[target_indices]]
        transmission = (target >= 0) & ~source_hit & ~contact_hit
        counts[i] = np.bincount(target[transmission], minlength=n)
        endpoints_z = origins[:, 2] + directions[:, 2] * np.where(np.isfinite(t), t, 0)
        roof_hit = np.zeros(len(hit), dtype=bool)
        roof_hit[transmission] = (
            np.abs(
                endpoints_z[transmission]
                - selected.height_extent_m.to_numpy()[target[transmission]]
            )
            < 1e-7
        )
        roof_counts[i] = np.bincount(target[roof_hit], minlength=n)
        F[i] = counts[i] / len(hit)
        escape = hit < 0
        to_ground = escape & (directions[:, 2] < 0) & (limits < max_length - 1e-8)
        ray_audit.append(
            dict(
                target_id=row.target_id,
                source_id=row.id,
                rays=len(hit),
                linked_selected_hits=int(transmission.sum()),
                self_occluded=int(source_hit.sum()),
                contact_unknown_blocked=int(contact_hit.sum()),
                context_blocked=int(((hit >= 0) & (target < 0)).sum()),
                ground=int(to_ground.sum()),
                escaped_or_range_limit=int((escape & ~to_ground).sum()),
                lateral_area_m2=area,
            )
        )
        for j in np.flatnonzero(counts[i]):
            samples = np.flatnonzero(transmission & (target == j))[:2]
            for k in samples:
                endpoint = origins[k] + directions[k] * t[k]
                examples.append(
                    dict(
                        source=row.target_id,
                        target=selected.iloc[j].target_id,
                        start_xyz_m=origins[k].tolist(),
                        end_xyz_m=endpoint.tolist(),
                        ray_length_m=float(t[k]),
                        ray_index=int(k),
                    )
                )
        if i % 30 == 0:
            print(f"3D lateral rays {i + 1}/{n}, 2^{exponent}, reach {max_length}m", flush=True)
    coupling = F * areas[:, None] / receiving_areas[None, :]
    np.fill_diagonal(coupling, 0)
    return dict(
        F=F,
        coupling=coupling,
        hit_counts=counts,
        roof_hit_counts=roof_counts,
        lateral_areas=areas,
        receiving_areas=receiving_areas,
        ray_audit=ray_audit,
        contact_review=reviews,
        ray_examples=examples,
        ids=ids,
        target_ids=selected.target_id.tolist(),
        contact_mask=contact,
    )


def simulate(coupling, seed, material, parameters, threshold_factor=1, keep_contributions=True):
    """Synchronous deterministic exposure accumulation; steps have no physical duration.

    0=unactivated, 1=active assumed source, 2=expired abstract source.
    An activation resulting from step t first emits at step t+1. Cumulative exposures
    retain all contributing sources, not just a shortest-path parent.
    """
    coupling = np.asarray(coupling, float)
    n = len(coupling)
    T = parameters["rounds"]
    activation = np.full(n, -1, dtype=int)
    activation[seed] = 0
    dose = np.zeros(n)
    dose_by_source = np.zeros((n, n))
    frames = []
    events = []
    threshold = parameters["cumulative_exposure_threshold"] * threshold_factor
    for step in range(T + 1):
        active = (activation >= 0) & (step - activation < parameters["active_lifetime_rounds"])
        expired = (activation >= 0) & ~active
        states = np.zeros(n, dtype=int)
        states[active] = 1
        states[expired] = 2
        frames.append(
            dict(
                step=step,
                states=states.tolist(),
                dose=dose.tolist(),
                active=int(active.sum()),
                ever_activated=int((activation >= 0).sum()),
                pre_exposed=int(
                    ((dose > parameters["minimum_exposure_for_display"]) & (activation < 0)).sum()
                ),
                newly_activated=np.flatnonzero(activation == step).tolist(),
            )
        )
        if step == T:
            break
        emission = active.astype(float) * material["secondary_emitting_fraction"]
        # Identical forced initial external fire source in both materials.
        if active[seed]:
            emission[seed] = parameters["forced_seed_emission_fraction"]
        incoming = emission[:, None] * coupling
        susceptible = activation < 0
        dose[susceptible] += incoming[:, susceptible].sum(axis=0)
        dose_by_source[:, susceptible] += incoming[:, susceptible]
        new = np.flatnonzero(susceptible & (dose + 1e-12 >= threshold))
        for target in new:
            contributors = []
            if keep_contributions:
                for source in np.flatnonzero(dose_by_source[:, target] > 1e-12):
                    contributors.append(
                        dict(
                            source=int(source),
                            exposure=float(dose_by_source[source, target]),
                            share=float(dose_by_source[source, target] / dose[target]),
                            active_at_transition=bool(active[source]),
                        )
                    )
                contributors.sort(key=lambda x: (-x["exposure"], x["source"]))
            events.append(
                dict(
                    step=step + 1,
                    target=int(target),
                    cumulative_exposure=float(dose[target]),
                    threshold=threshold,
                    contributors=contributors,
                    interpretation="hypothetical_activation_from_accumulated_geometric_exposure",
                )
            )
        activation[new] = step + 1
    return dict(
        seed=int(seed),
        activation_round=activation.tolist(),
        frames=frames,
        events=events,
        threshold=threshold,
        secondary_emitting_fraction=material["secondary_emitting_fraction"],
        final_activated=int((activation >= 0).sum()),
        final_secondary=int((activation >= 0).sum() - 1),
        final_exposed_only=int(
            ((dose > parameters["minimum_exposure_for_display"]) & (activation < 0)).sum()
        ),
        active_at_horizon=int(frames[-1]["active"]),
        simulation_stopped_at_horizon=T,
        evidence_status="hypothetical",
        time_minutes=None,
    )
