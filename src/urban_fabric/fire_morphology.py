"""Geometry descriptors and exterior-facade radiation experiments.

Descriptors explain geometry; none is used as an empirical fire multiplier.
All source powers, durations and thresholds are explicitly hypothetical.
"""

import math

import numpy as np
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient


def morphology_metrics(geometry):
    parts = list(geometry.geoms) if geometry.geom_type == "MultiPolygon" else [geometry]
    hull = geometry.convex_hull
    rect = geometry.minimum_rotated_rectangle
    coords = np.asarray(rect.exterior.coords)
    sides = np.linalg.norm(np.diff(coords, axis=0), axis=1)
    holes = [Polygon(r) for p in parts for r in p.interiors]
    # Remove only numerical collinearity; no footprint simplification is performed.
    reflex = 0
    for p in parts:
        v = np.asarray(orient(p, sign=1).exterior.coords)[:-1, :2]
        a = v - np.roll(v, 1, axis=0)
        b = np.roll(v, -1, axis=0) - v
        cross = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
        denom = np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1)
        reflex += int(np.count_nonzero(cross < -1e-6 * denom))
    recess_area = sum(
        Polygon(p.exterior).convex_hull.area - Polygon(p.exterior).area for p in parts
    )
    return dict(
        footprint_area_m2=float(geometry.area),
        perimeter_m=float(geometry.length),
        convexity=float(geometry.area / hull.area),
        concavity=float(1 - geometry.area / hull.area),
        isoperimetric_compactness=float(4 * math.pi * geometry.area / geometry.length**2),
        rectangle_fill=float(geometry.area / rect.area),
        elongation=float(min(sides) / max(sides)),
        reflex_vertices=reflex,
        convex_hull_recess_area_m2=float(recess_area),
        enclosed_ring_count=len(holes),
        enclosed_void_area_m2=float(sum(h.area for h in holes)),
        courtyard_wd=None,
        courtyard_hw=None,
        courtyard_status="no_enclosed_ring_in_source"
        if not holes
        else "geometry_candidate_needs_review",
        evidence_status="geometry_derived",
        real_courtyard_verified=False,
    )


def facade_patches(frame, max_width=4.0, max_height=3.0):
    """Exact vertical rectangular patches; one flat roof sink per building."""
    patches = []
    lookup = []
    for bi, row in enumerate(frame.itertuples()):
        h = float(row.height_extent_m)
        segments = []
        parts = (
            list(row.geometry.geoms) if row.geometry.geom_type == "MultiPolygon" else [row.geometry]
        )
        for part in parts:
            part = orient(part, sign=1)
            for ri, ring in enumerate([part.exterior, *part.interiors]):
                xy = np.asarray(ring.coords)[:, :2]
                for a, b in zip(xy[:-1], xy[1:]):
                    delta = b - a
                    length = float(np.linalg.norm(delta))
                    if length < 1e-7:
                        continue
                    normal = np.array([delta[1], -delta[0]]) / length
                    nx = max(1, math.ceil(length / max_width))
                    nz = max(1, math.ceil(h / max_height))
                    indices = np.zeros((nx, nz), dtype=int)
                    for ix in range(nx):
                        for iz in range(nz):
                            index = len(patches)
                            indices[ix, iz] = index
                            start = a + delta * ix / nx
                            end = a + delta * (ix + 1) / nx
                            patches.append(
                                dict(
                                    index=index,
                                    patch_id=f"{row.target_id}:F{len(segments):03d}:{ix}:{iz}",
                                    building=bi,
                                    target_id=row.target_id,
                                    source_id=row.id,
                                    kind="facade",
                                    boundary_kind="inner_ring" if ri else "outer_ring",
                                    start=start.tolist(),
                                    end=end.tolist(),
                                    z0=h * iz / nz,
                                    z1=h * (iz + 1) / nz,
                                    normal=normal.tolist(),
                                    area_m2=length / nx * h / nz,
                                    center=[*((start + end) / 2).tolist(), h * (iz + 0.5) / nz],
                                )
                            )
                    segments.append(dict(a=a, b=b, delta=delta, length=length, indices=indices))
        p = row.geometry.representative_point()
        roof = len(patches)
        patches.append(
            dict(
                index=roof,
                patch_id=f"{row.target_id}:ROOF",
                building=bi,
                target_id=row.target_id,
                source_id=row.id,
                kind="roof_sink",
                boundary_kind="flat_roof_assumption",
                area_m2=float(row.geometry.area),
                center=[p.x, p.y, h],
                z0=h,
                z1=h,
            )
        )
        lookup.append(dict(segments=segments, height=h, roof=roof))
    return patches, lookup


def locate_patches(points, lookup):
    """Map true prism hit points to exact facade cells or flat roof sink."""
    points = np.asarray(points)
    result = np.full(len(points), lookup["roof"], dtype=int)
    side = np.flatnonzero(np.abs(points[:, 2] - lookup["height"]) > 1e-6)
    if not len(side):
        return result, 0.0
    segments = lookup["segments"]
    a = np.array([s["a"] for s in segments])
    d = np.array([s["delta"] for s in segments])
    l2 = np.sum(d * d, axis=1)
    p = points[side, :2]
    t = np.clip(np.sum((p[:, None, :] - a) * d, axis=2) / l2, 0, 1)
    nearest = a + t[:, :, None] * d
    dist = np.linalg.norm(p[:, None, :] - nearest, axis=2)
    which = np.argmin(dist, axis=1)
    for k, s in enumerate(segments):
        rows = np.flatnonzero(which == k)
        if not len(rows):
            continue
        nx, nz = s["indices"].shape
        ix = np.clip(np.floor(t[rows, k] * nx).astype(int), 0, nx - 1)
        iz = np.clip(np.floor(points[side[rows], 2] / lookup["height"] * nz).astype(int), 0, nz - 1)
        result[side[rows]] = s["indices"][ix, iz]
    return result, float(np.max(dist[np.arange(len(side)), which]))


def patch_emission(patch, exponent, seed, offset=1e-5):
    from scipy.stats import qmc

    u = qmc.Sobol(d=4, scramble=True, seed=seed).random_base2(exponent)
    a = np.array(patch["start"])
    d = np.array(patch["end"]) - a
    n = np.array(patch["normal"])
    t = d / np.linalg.norm(d)
    xy = a + u[:, 0, None] * d + n * offset
    z = patch["z0"] + u[:, 1] * (patch["z1"] - patch["z0"])
    radial = np.sqrt(u[:, 2])
    angle = 2 * np.pi * u[:, 3]
    direction_xy = np.sqrt(1 - u[:, 2, None]) * n + (radial * np.cos(angle))[:, None] * t
    return np.column_stack([xy, z]), np.column_stack([direction_xy, radial * np.sin(angle)])


def patch_network(frame, context, config, progress=None):
    import pandas as pd
    from scipy import sparse

    from urban_fabric.fire_links import PrismScene

    patches, lookup = facade_patches(frame, config["patch_width_m"], config["patch_height_m"])
    selected_ids = frame.id.tolist()
    static = context[~context.id.isin(selected_ids)]
    rows = pd.concat([frame, static], ignore_index=True)
    scene = PrismScene(rows.id.tolist(), rows.geometry.tolist(), rows.height_extent_m.tolist())
    contact = np.zeros((len(frame), len(frame)), bool)
    contact_review = []
    for i in range(len(frame)):
        for j in range(i + 1, len(frame)):
            gap = frame.iloc[i].geometry.distance(frame.iloc[j].geometry)
            if gap <= config["contact_review_distance_m"]:
                contact[i, j] = contact[j, i] = True
                contact_review.append(
                    dict(
                        a=frame.iloc[i].target_id,
                        b=frame.iloc[j].target_id,
                        gap_m=float(gap),
                        status="shared_wall_unknown_not_transmitted",
                    )
                )
    nrays = 2 ** config["rays_exponent"]
    rr = []
    cc = []
    vv = []
    audits = []
    examples = []
    max_error = 0.0
    for p in patches:
        if p["kind"] != "facade":
            continue
        origins, directions = patch_emission(
            p, config["rays_exponent"], config["sample_seed"] + p["index"], config["start_offset_m"]
        )
        hit, t, limit = scene.cast(origins, directions, config["max_ray_length_m"])
        bi = p["building"]
        valid = (hit >= 0) & (hit < len(frame))
        blocked_contact = np.zeros(nrays, bool)
        blocked_contact[valid] = contact[bi, hit[valid]]
        valid &= ~blocked_contact
        receiver = np.full(nrays, -1, dtype=int)
        endpoints = origins + directions * np.where(np.isfinite(t), t, 0)[:, None]
        for bj in np.unique(hit[valid]):
            indices = np.flatnonzero(valid & (hit == bj))
            mapped, error = locate_patches(endpoints[indices], lookup[bj])
            receiver[indices] = mapped
            max_error = max(max_error, error)
        ids, counts = np.unique(receiver[receiver >= 0], return_counts=True)
        rr.extend([p["index"]] * len(ids))
        cc.extend(ids.tolist())
        vv.extend(counts.tolist())
        self_count = other_count = roof_count = 0
        for q, count in zip(ids, counts):
            target = patches[q]
            if target["kind"] == "roof_sink":
                roof_count += int(count)
            elif target["building"] == bi:
                self_count += int(count)
            else:
                other_count += int(count)
            k = np.flatnonzero(receiver == q)[0]
            examples.append(
                dict(
                    source=int(p["index"]),
                    target=int(q),
                    start=origins[k].tolist(),
                    end=endpoints[k].tolist(),
                    hits=int(count),
                )
            )
        ground = (hit < 0) & (directions[:, 2] < 0) & (limit < config["max_ray_length_m"] - 1e-8)
        audits.append(
            dict(
                patch=int(p["index"]),
                rays=nrays,
                same_building_facade=self_count,
                other_building_facade=other_count,
                roof_sink=roof_count,
                contact_unknown=int(blocked_contact.sum()),
                context_blocked=int((hit >= len(frame)).sum()),
                ground=int(ground.sum()),
                escape_or_range=int(((hit < 0) & ~ground).sum()),
            )
        )
        if progress and len(audits) % 100 == 0:
            progress(
                f"{len(audits)} facade sources / {sum(q['kind'] == 'facade' for q in patches)}"
            )
    shape = (len(patches), len(patches))
    counts = sparse.csr_matrix((vv, (rr, cc)), shape=shape, dtype=np.int32)
    F = counts.astype(float) / nrays
    areas = np.array([p["area_m2"] for p in patches])
    coupling = sparse.diags(areas) @ F @ sparse.diags(1 / areas)
    return dict(
        patches=patches,
        F=F.tocsr(),
        counts=counts,
        coupling=coupling.tocsr(),
        audits=audits,
        ray_examples=examples,
        max_mapping_error_m=max_error,
        contact_review=contact_review,
    )


def simulate_patches(
    coupling,
    patches,
    seed,
    profile,
    parameters,
    threshold_factor=1.0,
    power_mode="fixed_initial_total",
):
    """Synchronous abstract facade activation, roofs only absorb.

    Fixed-initial-total holds the imposed source budget constant across different
    seed patch sizes. Secondary sources retain equal per-area source assumptions.
    This is neither internal building spread nor an ignition-time prediction.
    """
    n = len(patches)
    areas = np.array([p["area_m2"] for p in patches])
    facade = np.array([p["kind"] == "facade" for p in patches])
    activation = np.full(n, -1, int)
    activation[seed] = 0
    dose = np.zeros(n)
    frames = []
    events = []
    threshold = parameters["cumulative_exposure_threshold"] * threshold_factor
    for t in range(parameters["rounds"] + 1):
        active = (activation >= 0) & (t - activation < parameters["active_lifetime_rounds"])
        ever = activation >= 0
        frames.append(
            dict(
                round=t,
                dose=dose.tolist(),
                active=np.flatnonzero(active).tolist(),
                ever_count=int(ever.sum()),
                buildings_reached=len({patches[i]["target_id"] for i in np.flatnonzero(ever)}),
            )
        )
        if t == parameters["rounds"]:
            break
        emission = np.where(active, profile["secondary_emitting_fraction"], 0.0)
        if active[seed]:
            emission[seed] = (
                parameters["initial_reference_area_m2"] / areas[seed]
                if power_mode == "fixed_initial_total"
                else 1.0
            )
        incoming = np.asarray(coupling.T @ emission).ravel()
        dose += np.where(~ever, incoming, 0)
        new = facade & ~ever & (dose >= threshold)
        activation[new] = t + 1
        for j in np.flatnonzero(new):
            contributors = []
            col = coupling[:, j].tocoo()
            for i, value in zip(col.row, col.data):
                if emission[i] * value > 0:
                    contributors.append(dict(source=int(i), increment=float(emission[i] * value)))
            events.append(dict(target=int(j), round=t + 1, contributors=contributors))
    return dict(
        seed=int(seed),
        activation_round=activation.tolist(),
        frames=frames,
        events=events,
        threshold=threshold,
        power_mode=power_mode,
        material_fraction=profile["secondary_emitting_fraction"],
        final_activated=int((activation >= 0).sum()),
        final_buildings=frames[-1]["buildings_reached"],
        activated_facade_area_m2=float(areas[activation >= 0].sum()),
        secondary_facade_area_m2=float(areas[(activation >= 0) & (np.arange(n) != seed)].sum()),
    )


def synthetic_shapes():
    from shapely.geometry import box

    shapes = []

    def add(name, label, geom, family, **kw):
        shapes.append(
            dict(
                name=name,
                label=label,
                geometry=geom,
                family=family,
                height=6.0,
                evidence_status="hypothetical",
                **kw,
            )
        )

    add("square", "方形", box(-10, -10, 10, 10), "shape")
    add("rectangle", "长方形", box(-5, -20, 5, 20), "shape")
    l_shape = box(-12.5, -10, 12.5, 10).difference(box(2.5, 0, 12.5, 10))
    add("l-shape", "L形", l_shape, "shape")
    # Equal solid area 400; U-shaped recess area always 100, outer rectangle area 500.
    for width in [6.0, 10.0, 14.0]:
        depth = 100 / width
        t = (-(width + 2 * depth) + math.sqrt((width + 2 * depth) ** 2 + 3200)) / 4
        outer_width = width + 2 * t
        outer_depth = depth + t
        geom = box(-outer_width / 2, -outer_depth / 2, outer_width / 2, outer_depth / 2).difference(
            box(-width / 2, outer_depth / 2 - depth, width / 2, outer_depth / 2 + 1)
        )
        add(
            f"u-{width:g}",
            f"U形 凹口宽{width:g}m",
            geom,
            "recess",
            recess_width_m=width,
            recess_depth_m=depth,
            recess_depth_width=depth / width,
            courtyard_wd=None,
            courtyard_hw=None,
        )
    # Equal solid area 400 and hole area 100: only inner aspect and matching wall band change.
    for ratio in [0.5, 1.0, 2.0]:
        width = math.sqrt(100 * ratio)
        depth = 100 / width
        t = (-2 * (width + depth) + math.sqrt(4 * (width + depth) ** 2 + 6400)) / 8
        geom = box(-width / 2 - t, -depth / 2 - t, width / 2 + t, depth / 2 + t).difference(
            box(-width / 2, -depth / 2, width / 2, depth / 2)
        )
        add(
            f"court-{ratio:g}",
            f"闭合院落 W/D={ratio:g}",
            geom,
            "courtyard",
            courtyard_wd=ratio,
            courtyard_hw=6 / width,
            courtyard_width_m=width,
            courtyard_depth_m=depth,
        )
    return shapes


def source_candidates(patches, count=8, boundary_kind=None):
    """Predeclared lowest-band facade seeds, equal fractions along lateral area."""
    candidates = [
        p
        for p in patches
        if p["kind"] == "facade"
        and p["z0"] == 0
        and (boundary_kind is None or p["boundary_kind"] == boundary_kind)
    ]
    weights = np.array([p["area_m2"] for p in candidates])
    cumulative = np.cumsum(weights) / weights.sum()
    return list(
        dict.fromkeys(
            candidates[min(np.searchsorted(cumulative, (k + 0.5) / count), len(candidates) - 1)][
                "index"
            ]
            for k in range(count)
        )
    )


def network_statistics(result, frame):
    """Area-weighted redistribution and fixed-total-source receiving coefficients."""
    patches = result["patches"]
    areas = np.array([p["area_m2"] for p in patches])
    out = []
    for bi, row in enumerate(frame.itertuples()):
        src = np.array(
            [p["index"] for p in patches if p["building"] == bi and p["kind"] == "facade"]
        )
        own = np.array(
            [p["index"] for p in patches if p["building"] == bi and p["kind"] == "facade"]
        )
        F = np.asarray(result["F"][src].T @ (areas[src] / areas[src].sum())).ravel()
        # A reference area makes this an area-ratio coefficient, not a heat flux unit.
        exposure = 6 * F / areas
        local = exposure[own]
        weights = areas[own]
        order = np.argsort(local)
        cum = np.cumsum(weights[order]) / weights.sum()
        p95 = float(local[order[min(np.searchsorted(cum, 0.95), len(order) - 1)]])
        out.append(
            dict(
                target_id=row.target_id,
                source_id=row.id,
                facade_patches=len(src),
                total_facade_area_m2=float(areas[src].sum()),
                self_facade_return_fraction=float(F[own].sum()),
                fixed_total_self_peak_coefficient=float(local.max()),
                fixed_total_self_area_p95_coefficient=p95,
                to_selected_fraction=float(F.sum()),
                reference_emitting_area_m2=6.0,
                evidence_status="geometry_derived_with_hypothetical_source",
            )
        )
    return out
