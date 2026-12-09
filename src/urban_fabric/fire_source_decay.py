"""Continuous-time comparison of external source profiles in the existing radiation graph."""

import numpy as np

TIME_TOLERANCE = 1e-10
DOSE_TOLERANCE = 1e-12


def cumulative_source(age, profile, scale):
    """Integral of unit-peak emission since activation, in model-time units."""
    age = np.maximum(age, 0)
    if profile == "box":
        return np.minimum(age, scale)
    if profile == "exponential":
        return -scale * np.expm1(-age / scale)
    raise ValueError(f"Unknown source profile: {profile}")


def simulate_continuous(coupling, seed, material, parameters, profile, scale):
    """Locate threshold crossings and box expiries directly in continuous model time."""
    if profile not in {"box", "exponential"} or not np.isfinite(scale) or scale <= 0:
        raise ValueError("Expected a supported curve with a positive finite scale")
    horizon = parameters["rounds"]
    threshold = parameters["cumulative_exposure_threshold"]
    count = len(coupling)
    strength = np.full(count, material["secondary_emitting_fraction"])
    strength[seed] = parameters["forced_seed_emission_fraction"]
    activation = np.full(count, -1.0)
    activation[seed] = 0.0
    now = 0.0
    dose = np.zeros(count)

    while now < horizon and np.any(activation < 0):
        emitted = activation >= 0
        pending = ~emitted
        age = now - activation[emitted]
        limit = horizon
        if profile == "box":
            remaining = scale - age
            live = remaining > TIME_TOLERANCE
            if np.any(live):
                limit = min(horizon, now + remaining[live].min())
            instantaneous = strength[emitted] * live
        else:
            instantaneous = strength[emitted] * np.exp(-age / scale)

        incoming = np.einsum("i,ij->j", instantaneous, coupling[emitted])
        gap = np.maximum(threshold - dose, 0.0)
        delay = np.full(count, np.inf)
        if profile == "box":
            np.divide(gap, incoming, out=delay, where=pending & (incoming > 0))
        else:
            budget = incoming * scale
            reachable = pending & (gap < budget)
            delay[reachable] = -scale * np.log1p(-gap[reachable] / budget[reachable])

        next_time = min(limit, now + delay.min())
        delta = next_time - now
        integral = cumulative_source(delta, profile, scale)
        dose[pending] += incoming[pending] * integral
        crossing = min(limit, horizon)
        new = pending & (delay <= delta + TIME_TOLERANCE) & (dose >= threshold - DOSE_TOLERANCE)
        if next_time == crossing:
            new |= pending & (dose >= threshold)
        activation[new] = next_time
        if delta <= 0 and not np.any(new):
            raise ArithmeticError("Continuous propagation made no progress")
        now = next_time
    return activation
