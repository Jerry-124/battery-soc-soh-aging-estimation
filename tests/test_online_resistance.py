import numpy as np
import pytest

from battery_estimation.data.synthetic import simulate_dataset
from battery_estimation.estimators import ExtendedKalmanFilter
from battery_estimation.estimators.adaptive import ResistanceRLS, run_adaptive_ekf
from battery_estimation.models import ECMParameters, SecondOrderThevenin


def observer(params):
    return ExtendedKalmanFilter(
        SecondOrderThevenin(params, 1.0),
        np.array([0.78, 0.0, 0.0]),
        np.diag([0.04, 0.002, 0.002]),
        np.diag([2e-7, 2e-6, 2e-6]),
        0.005**2,
    )


def test_excitation_gate_and_bounds():
    rls = ResistanceRLS(0.02)
    assert rls.update(0.1, 0.2) == 1
    assert rls.updates == 0
    assert rls.update(-2.0, -1.0) == rls.upper
    assert rls.update(2.0, -1.0) == rls.lower
    for _ in range(100):
        rls.update(-2.0, -0.048)
    assert rls.scale == pytest.approx(1.2, abs=0.005)


@pytest.mark.parametrize(
    "kwargs",
    [{"r0_ohm": 0}, {"forgetting": 1.01}, {"min_step_a": np.nan}, {"lower": 1.1}],
)
def test_validate_settings(kwargs):
    with pytest.raises(ValueError):
        ResistanceRLS(**{"r0_ohm": 0.02, **kwargs})


def test_flat_current_exactly_matches_fixed_ekf():
    params = ECMParameters()
    i, v = np.ones(15), np.full(15, 3.8)
    states, scales = run_adaptive_ekf(observer(params), i, v)
    np.testing.assert_array_equal(states, observer(params).run(i, v))
    np.testing.assert_array_equal(scales, np.ones_like(i))


def test_causal_updates_and_separate_r0_mode():
    params = ECMParameters()
    data = simulate_dataset(params, 1.0, 300.0, 0.85, 0.003, 0.01, 0.0, 42)
    model = observer(params.aged(1.0, 1.2))
    original = model.model.params
    states, scales = run_adaptive_ekf(
        model, data.current_a, data.voltage_v, shared_scale=False
    )
    assert model.model.params.r1 == original.r1
    assert model.model.params.r0 == pytest.approx(original.r0 * scales[-1])
    assert abs(scales[-1] * 1.2 - 1) < 0.15
    end = 143
    early = run_adaptive_ekf(
        observer(original),
        data.current_a[:end],
        data.voltage_v[:end],
        shared_scale=False,
    )
    np.testing.assert_array_equal(early[0], states[:end])
    np.testing.assert_array_equal(early[1], scales[:end])


def test_nonfinite_data_do_not_partly_advance_observer():
    model = observer(ECMParameters())
    before = model.x.copy()
    with pytest.raises(ValueError):
        run_adaptive_ekf(model, [0.0, 1.0, 0.0], [3.6, 3.5, np.nan])
    np.testing.assert_array_equal(before, model.x)


@pytest.mark.parametrize("rested", [True, False])
def test_resistance_mismatch_recovery(rested):
    def make_filter(params):
        model = observer(params)
        if rested:
            # A rested cell has known zero polarization at the first sample.
            model.p = np.diag([0.04, 0.0, 0.0])
            model.r = 0.002**2
        return model

    truth = ECMParameters()
    data = simulate_dataset(truth, 1.0, 1000.0, 0.85, 0.002, 0.01, 0.0, 73)
    for factor in (0.8, 1.2):
        initial = truth.aged(1.0, factor)
        fixed = make_filter(initial).run(data.current_a, data.voltage_v)
        adaptive, scales = run_adaptive_ekf(
            make_filter(initial), data.current_a, data.voltage_v
        )
        assert abs(factor * scales[-1] - 1) < 0.05

        def mse(states):
            return np.mean((states[300:, 0] - data.true_soc[300:]) ** 2)

        if rested:
            assert mse(adaptive) < mse(fixed)
        else:
            # With uncertain initial polarization, resistance recovery need
            # not reduce SOC error on each trace. Bound both absolute errors.
            assert max(mse(fixed), mse(adaptive)) < 0.01**2
