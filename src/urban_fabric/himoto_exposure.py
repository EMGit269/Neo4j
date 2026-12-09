"""Conditional external exposures from Himoto & Tanaka (2008), Fire Safety Journal.

Distances are metres, temperatures kelvin, heat rates kW. Equation references
use the numbering in the authors' journal manuscript (DOI 10.1016/j.firesaf.2007.12.008).
"""

from dataclasses import dataclass
from functools import lru_cache
from math import atan, log, pi, sqrt

import numpy as np
import shapely
from numpy.polynomial.legendre import leggauss
from scipy.optimize import brentq
from scipy.special import ndtr
from shapely.strtree import STRtree

GRAVITY = 9.81
STEFAN_BOLTZMANN = 5.670374419e-11  # kW m^-2 K^-4


@dataclass(frozen=True)
class Wall:
    a: tuple[float, float]
    b: tuple[float, float]
    bottom: float
    top: float

    @property
    def width(self):
        return float(np.linalg.norm(np.subtract(self.b, self.a)))

    @property
    def normal(self):
        dx, dy = np.subtract(self.b, self.a) / self.width
        return np.array([dy, -dx, 0.0])

    @property
    def center(self):
        return np.r_[np.add(self.a, self.b) / 2, (self.bottom + self.top) / 2]

    def opening(self, width, bottom, top):
        if not (0 < width <= self.width and self.bottom <= bottom < top <= self.top):
            raise ValueError("Opening extends outside the supporting wall")
        center = self.center[:2]
        half = np.subtract(self.b, self.a) / self.width * width / 2
        return Wall(tuple(center - half), tuple(center + half), bottom, top)


def level_walls(footprint, height, story_height):
    """Extrude oriented footprint edges, including courtyard walls, into floor bands."""
    footprint = shapely.orient_polygons(footprint)
    levels = np.linspace(0, height, max(1, round(height / story_height)) + 1)
    for part in shapely.get_parts(footprint):
        for ring in (part.exterior, *part.interiors):
            vertices = list(ring.coords)
            for a, b in zip(vertices[:-1], vertices[1:]):
                if a != b:
                    for bottom, top in zip(levels[:-1], levels[1:]):
                        yield Wall(a, b, float(bottom), float(top))


def window_source(
    window, temperature, ambient, cp, discharge, pyrolysis, fuel_fraction, heat_of_fuel
):
    """Eqs. 4, 14 and 27–31, at a specified state with one bidirectional opening.

    Solve the mass balance with zero instantaneous storage and nonzero pyrolysis.
    A uniform pressure offset at the sole opening does not change the balanced
    velocities or the height of the neutral plane.
    """
    rho_hot, rho_ambient = 353 / temperature, 353 / ambient
    pressure_gradient = GRAVITY * (rho_ambient - rho_hot)
    slope = (2 / 3) * discharge * window.width

    def flows(neutral):
        outflow = slope * sqrt(2 * rho_hot * pressure_gradient) * (window.top - neutral) ** 1.5
        inflow = (
            slope * sqrt(2 * rho_ambient * pressure_gradient) * (neutral - window.bottom) ** 1.5
        )
        return outflow, inflow

    def mass_residual(neutral):
        outflow, inflow = flows(neutral)
        return outflow - inflow - pyrolysis

    neutral = brentq(mass_residual, window.bottom, window.top)
    outflow, inflow = flows(neutral)
    q_conv = outflow * cp * (temperature - ambient)
    q_fuel = outflow * heat_of_fuel * fuel_fraction
    q_window = q_conv + q_fuel
    head = window.top - neutral
    u_max = sqrt(2 * pressure_gradient * head / rho_hot)
    q_dimensionless = q_window / (
        rho_ambient * cp * ambient * sqrt(GRAVITY) * window.width * head**1.5
    )
    f_star = u_max**2 / (GRAVITY * window.width) * q_dimensionless ** (-2 / 3)
    offset = 0.21 * f_star * window.width
    length = 2.44 * head
    point = window.center + offset * window.normal
    point[2] = window.top + length / 2
    return {
        "neutral_m": neutral,
        "inflow_kg_s": inflow,
        "outflow_kg_s": outflow,
        "mass_balance_residual_kg_s": mass_residual(neutral),
        "q_convection_kw": q_conv,
        "q_excess_fuel_kw": q_fuel,
        "q_window_kw": q_window,
        "vent_max_speed_m_s": u_max,
        "flame_offset_m": offset,
        "flame_length_m": length,
        "point": point.tolist(),
    }


class PrismScene:
    """Opaque extrusions of the original footprints, with no common roof height."""

    def __init__(self, footprints, heights, source_screen=None):
        self.footprints = np.asarray(footprints)
        self.heights = np.asarray(heights, dtype=float)
        self.tree = STRtree(self.footprints)
        self.screen_indexes = None
        if source_screen is not None:
            self.screen_indexes = self.tree.query(source_screen, predicate="intersects")
            self.screen_tree = STRtree(self.footprints[self.screen_indexes])

    def blocked(self, start, end):
        """Test open sight segments against prism interiors, ignoring boundary grazes."""
        if self.screen_indexes is None:
            return self._blocked(start, end, self.tree)
        # Try the source neighborhood first. Every line that survives is still
        # queried against the full scene, so the neighborhood is not a range cutoff.
        blocked = self._blocked(start, end, self.screen_tree, self.screen_indexes)
        remaining = np.flatnonzero(~blocked)
        blocked[remaining] = self._blocked(start[remaining], end[remaining], self.tree)
        return blocked

    def _blocked(self, start, end, tree, indexes=None):
        blocked = np.zeros(len(start), dtype=bool)
        # Batch the long line queries to bound memory across city-scale scenes.
        for index in range(0, len(start), 512):
            a, b = start[index : index + 512], end[index : index + 512]
            xy = shapely.linestrings(np.stack([a[:, :2], b[:, :2]], axis=1))
            ray, prism = tree.query(xy, predicate="intersects")
            if not len(ray):
                continue
            if indexes is not None:
                prism = indexes[prism]
            base, tip, height = a[ray], b[ray], self.heights[prism]
            valid = np.minimum(base[:, 2], tip[:, 2]) < height
            if not valid.any():
                continue
            ray, prism, base, tip, height = (
                value[valid] for value in (ray, prism, base, tip, height)
            )
            delta = tip - base
            crossing = (base[:, 2] > height) | (tip[:, 2] > height)
            roof_t = np.divide(
                height - base[:, 2], delta[:, 2], out=np.zeros(len(delta)), where=crossing
            )
            first_t = np.where(base[:, 2] > height, roof_t, 0.0)
            last_t = np.where(tip[:, 2] > height, roof_t, 1.0)
            # Move endpoints a numerical tolerance inward to eliminate surface-only hits.
            first_t = np.maximum(first_t, 1e-8)
            last_t = np.minimum(last_t, 1 - 1e-8)
            length = np.linalg.norm(delta[:, :2], axis=1)
            valid = (last_t > first_t) & (length > 1e-8)
            if not valid.any():
                continue
            first = base[valid, :2] + first_t[valid, None] * delta[valid, :2]
            last = base[valid, :2] + last_t[valid, None] * delta[valid, :2]
            segment = shapely.linestrings(np.stack([first, last], axis=1))
            interior = shapely.relate_pattern(segment, self.footprints[prism[valid]], "T********")
            blocked[index + ray[valid][interior]] = True
        return blocked


@lru_cache(maxsize=None)
def unit_quadrature(order):
    points, weights = leggauss(order)
    return (points + 1) / 2, weights / 2


def wall_samples(a, b, bottom, top, order):
    points, weights = unit_quadrature(order)
    u, v = (axis.ravel() for axis in np.meshgrid(points, points))
    xy = a[:, None] + (b - a)[:, None] * u[None, :, None]
    z = bottom[:, None] + (top - bottom)[:, None] * v[None, :]
    return np.dstack([xy, z]), np.outer(weights, weights).ravel()


def view_factors(emitter, receivers, scene, order):
    """Eq. 25 via tensor Gauss quadrature, with and without opaque shielding."""
    a = np.array([wall.a for wall in receivers])
    b = np.array([wall.b for wall in receivers])
    normals = np.array([wall.normal for wall in receivers])
    bottom = np.array([wall.bottom for wall in receivers])
    top = np.array([wall.top for wall in receivers])
    start, w = wall_samples(
        np.array([emitter.a]),
        np.array([emitter.b]),
        np.array([emitter.bottom]),
        np.array([emitter.top]),
        order,
    )
    start = start[0]
    area = emitter.width * (emitter.top - emitter.bottom)
    open_factor, shielded_factor = np.zeros((2, len(a)))
    for i in range(0, len(a), 384):
        end, rw = wall_samples(
            a[i : i + 384], b[i : i + 384], bottom[i : i + 384], top[i : i + 384], order
        )
        delta = end[:, :, None, :] - start[None, None, :, :]
        distance_sq = np.sum(delta**2, axis=-1)
        dot_source = delta @ emitter.normal
        dot_target = -np.einsum("ijkt,it->ijk", delta, normals[i : i + len(end)])
        relevant = (dot_source > 1e-8) & (dot_target > 1e-8) & (distance_sq > 1e-12)
        weights = area * rw[None, :, None] * w[None, None, :] / pi
        kernel = np.divide(
            dot_source * dot_target * weights,
            distance_sq**2,
            out=np.zeros_like(distance_sq),
            where=relevant,
        )
        open_factor[i : i + len(end)] = kernel.sum(axis=(1, 2))
        target, target_sample, source_sample = np.where(relevant)
        occluded = scene.blocked(start[source_sample], end[target, target_sample])
        kernel[target[occluded], target_sample[occluded], source_sample[occluded]] = 0
        shielded_factor[i : i + len(end)] = kernel.sum(axis=(1, 2))
    # Exact view factors cannot exceed one. A touching or nearly touching
    # source can make low-order quadrature singular. Export NaN there for review.
    unresolved = (open_factor > 1.00001) | (shielded_factor > 1.00001)
    open_factor[unresolved] = np.nan
    shielded_factor[unresolved] = np.nan
    return open_factor, shielded_factor


def flame_flux(
    source_point, target_points, target_normals, q_window_kw, radiant_fraction, emissivity
):
    """Eq. 26. Fig. 3 defines the incidence angle from the receiver normal."""
    delta = np.asarray(source_point) - target_points
    distance = np.linalg.norm(delta, axis=1)
    dot = np.einsum("ij,ij->i", delta, target_normals)
    return np.divide(
        emissivity * radiant_fraction * q_window_kw * np.maximum(dot, 0),
        4 * pi * distance**3,
        out=np.full(len(delta), np.nan),
        where=distance > 1e-6,
    )


def plume_temperature(
    window_center, receiver_centers, wind_xy, wind_speed, q, floor_area, cp, ambient, minimum_xi
):
    """Eqs. 32–35, evaluated at proxy floor centers; exclude the near field."""
    rho = 353 / ambient
    omega = wind_speed / (q / sqrt(floor_area) * GRAVITY / (cp * rho * ambient)) ** (1 / 3)
    angle = atan(0.1 * omega ** (-3 / 4))
    trajectory = np.r_[wind_xy, np.tan(angle)] * np.cos(angle)
    delta = receiver_centers - window_center
    xi = delta @ trajectory
    radial = np.linalg.norm(delta - xi[:, None] * trajectory, axis=1)
    downwind = delta[:, :2] @ wind_xy > 0
    valid = downwind & (xi >= minimum_xi)
    temperature = np.zeros(len(delta))
    temperature[downwind & ~valid] = np.nan
    axial = 24 * (xi[valid] / q ** (2 / 5)) ** (-5 / 3)
    temperature[valid] = axial * np.exp(-((radial[valid] / (0.1 * xi[valid])) ** 2))
    return temperature, angle


def plume_overlap(rises):
    """Eq. 36, superimpose temperature rises from independent plumes."""
    return np.sum(np.asarray(rises) ** 1.5, axis=0) ** (2 / 3)


def firebrand_distribution(wind_speed, q, floor_area, cp, ambient, density_times_width):
    """Eqs. 39–40, including conversion of alongwind moments to log space."""
    d = sqrt(floor_area)
    rho = 353 / ambient
    b_star = (
        wind_speed
        / sqrt(GRAVITY * d)
        * (density_times_width / (rho * d)) ** (-3 / 4)
        * sqrt(q / (rho * cp * ambient * sqrt(GRAVITY) * d**2.5))
    )
    mean_x = 0.47 * d * b_star ** (2 / 3)
    sd_x = 0.88 * d * b_star ** (1 / 3)
    log_variance = np.log1p((sd_x / mean_x) ** 2)
    return {
        "b_star": b_star,
        "mean_along_m": mean_x,
        "sd_along_m": sd_x,
        "log_mean": log(mean_x) - log_variance / 2,
        "log_sd": sqrt(log_variance),
        "sd_cross_m": 0.92 * d,
    }


def firebrand_mass(footprint_in_wind_frame, distribution, order=10):
    """Integrate Eq. 38 over one footprint via vertical sections in log-distance."""
    mean, sd = distribution["log_mean"], distribution["log_sd"]
    cross = distribution["sd_cross_m"]
    x_min, y_min, x_max, y_max = footprint_in_wind_frame.bounds
    if x_max <= 0:
        return 0.0
    # The omitted 10-sigma normal tails are less than 2e-23 total probability.
    coords = shapely.get_coordinates(footprint_in_wind_frame)
    log_nodes = np.log(coords[coords[:, 0] > 0, 0])
    left = max(log(x_min) if x_min > 0 else -np.inf, mean - 10 * sd)
    right = min(log(x_max), mean + 10 * sd)
    if left >= right:
        return 0.0
    edges = np.unique(np.r_[left, log_nodes[(log_nodes > left) & (log_nodes < right)], right])
    q, w = unit_quadrature(order)
    widths = np.diff(edges)
    values = edges[:-1, None] + widths[:, None] * q
    log_x = values.ravel()
    x = np.exp(log_x)
    lines = shapely.linestrings(
        np.stack(
            [
                np.column_stack((x, np.full(len(x), y_min - 1))),
                np.column_stack((x, np.full(len(x), y_max + 1))),
            ],
            axis=1,
        )
    )
    clips = shapely.intersection(lines, footprint_in_wind_frame)
    pieces, indices = shapely.get_parts(clips, return_index=True)
    pieces, part_indexes = shapely.get_parts(pieces, return_index=True)
    indices = indices[part_indexes]
    # Gaps of multipart buildings can give empty intersections. Point touches
    # have zero crosswind length and contribute no probability.
    valid = (~shapely.is_empty(pieces)) & (shapely.get_type_id(pieces) == 1)
    pieces, indices = pieces[valid], indices[valid]
    bounds = shapely.bounds(pieces)
    probability_y = np.bincount(
        indices, weights=ndtr(bounds[:, 3] / cross) - ndtr(bounds[:, 1] / cross), minlength=len(x)
    )
    density = np.exp(-0.5 * ((log_x - mean) / sd) ** 2) / (sd * sqrt(2 * pi))
    return float(np.sum((widths[:, None] * w).ravel() * density * probability_y))
