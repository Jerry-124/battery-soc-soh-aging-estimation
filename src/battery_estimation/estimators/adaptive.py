"""Excitation-gated resistance tracking for the discharge-positive 2-RC ECM."""

from dataclasses import dataclass, field, replace

import numpy as np

from battery_estimation.estimators.ekf import ExtendedKalmanFilter
from battery_estimation.models.ecm import SecondOrderThevenin


@dataclass
class ResistanceRLS:
    """Scalar forgetting-factor RLS in information form, updated per accepted edge.

    Estimate a common resistance multiplier from y = R0 * multiplier * delta_I.
    Initial information is expressed in A². No forgetting during weak excitation.
    """

    r0_ohm: float
    forgetting: float = 0.97
    min_step_a: float = 0.5
    initial_information: float = 4.0
    lower: float = 0.5
    upper: float = 1.5
    scale: float = field(default=1.0, init=False)
    updates: int = field(default=0, init=False)
    _information: float = field(init=False)

    def __post_init__(self):
        settings = (
            self.r0_ohm,
            self.forgetting,
            self.min_step_a,
            self.initial_information,
            self.lower,
            self.upper,
        )
        if not np.all(np.isfinite(settings)) or min(settings) <= 0:
            raise ValueError("RLS settings must be finite and positive")
        if self.forgetting > 1 or not self.lower < 1 < self.upper:
            raise ValueError("Require forgetting <= 1 and lower < 1 < upper")
        self._information = self.initial_information

    def update(self, delta_i_a: float, ohmic_drop_v: float) -> float:
        if not np.isfinite(delta_i_a) or not np.isfinite(ohmic_drop_v):
            raise ValueError("RLS measurements must be finite")
        if abs(delta_i_a) < self.min_step_a:
            return self.scale
        self._information = self.forgetting * self._information + delta_i_a**2
        residual = ohmic_drop_v / self.r0_ohm - self.scale * delta_i_a
        self.scale = float(
            np.clip(
                self.scale + delta_i_a * residual / self._information,
                self.lower,
                self.upper,
            )
        )
        self.updates += 1
        return self.scale


def run_adaptive_ekf(
    observer: ExtendedKalmanFilter,
    current_a: np.ndarray,
    voltage_v: np.ndarray,
    *,
    forgetting: float = 0.97,
    min_step_a: float = 0.5,
    shared_scale: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    """Run a fresh trajectory, advancing the supplied EKF and its model in place.

    Return posterior states and resistance scales. Scale[k] is learned *after*
    correcting sample k and takes effect at k+1. A shared factor for R0/R1/R2
    is a modeling assumption. Use shared_scale=False to adjust only R0.
    """

    current = np.asarray(current_a, dtype=float)
    voltage = np.asarray(voltage_v, dtype=float)
    if current.ndim != 1 or current.size == 0 or current.shape != voltage.shape:
        raise ValueError("Expected matching, nonempty 1D current and voltage series")
    if not np.isfinite(current).all() or not np.isfinite(voltage).all():
        raise ValueError("Measurements must be finite")
    base = observer.model
    tracker = ResistanceRLS(base.params.r0, forgetting, min_step_a)
    states = np.empty((len(current), 3))
    states[0] = observer.x
    scales = np.ones(len(current))
    for k in range(1, len(current)):
        model = observer.model
        previous = float(current[k - 1])
        delta_i = float(current[k]) - previous
        if abs(delta_i) >= min_step_a:
            # Remove estimated OCV and RC drift across the edge *before*
            # assimilating the new voltage, avoiding feedback of its innovation.
            prior = model.transition(observer.x, previous)
            drift = model.terminal_voltage(prior, 0.0) - model.terminal_voltage(
                observer.x, 0.0
            )
            drop = drift - (voltage[k] - voltage[k - 1])
            tracker.update(delta_i, float(drop))
        states[k] = observer.step(previous, float(voltage[k]), float(current[k]))
        scales[k] = tracker.scale
        if scales[k] != scales[k - 1]:
            params = (
                base.params.aged(1.0, tracker.scale)
                if shared_scale
                else replace(base.params, r0=base.params.r0 * tracker.scale)
            )
            observer.model = SecondOrderThevenin(
                params, base.dt_s, base.ocv_function, base.docv_function
            )
    return states, scales
