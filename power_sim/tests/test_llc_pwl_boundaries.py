from dataclasses import replace
from math import exp, sqrt

import numpy as np
import pytest
from scipy.optimize import brentq

from llc_design.dynamics.complementarity import RectifierState
from power_sim.llc_pwl import LLCParameters, LLCPWLPlant, _first_falling_root


@pytest.mark.parametrize("contact_us", [0.0, 0.37, 1.0])
def test_quadratic_grazing_does_not_switch(contact_us: float) -> None:
    def guard(time_us: float) -> tuple[float, float, float]:
        offset = time_us - contact_us
        return offset**2, 2.0 * offset, 2.0

    assert _first_falling_root(guard, 1.0, 2.0, 0.0, "grazing") is None


@pytest.mark.parametrize("width_ns", [0.01, 0.002])
def test_same_sign_endpoints_preserve_picosecond_crossing(width_ns: float) -> None:
    center_us = 0.37
    half_width_us = 0.5 * width_ns * 1e-3

    def guard(time_us: float) -> tuple[float, float, float]:
        offset = time_us - center_us
        return (offset - half_width_us) * (offset + half_width_us), 2.0 * offset, 2.0

    root_us = _first_falling_root(guard, 1.0, 2.0, 0.0, "narrow crossing")

    assert root_us == pytest.approx(center_us - half_width_us, rel=0.0, abs=1e-10)


def test_small_negative_initial_slope_can_lead_to_crossing() -> None:
    def guard(time_us: float) -> tuple[float, float, float]:
        offset = time_us - 0.04
        return 2e-10 * (offset - 0.03) * (offset + 0.03), 4e-10 * offset, 4e-10

    root_us = _first_falling_root(guard, 1.0, 4e-10, 0.0, "shallow crossing")

    assert root_us == pytest.approx(0.01, rel=0.0, abs=1e-10)


def test_zero_slope_drops_below_guard_at_segment_start() -> None:
    def guard(time_us: float) -> tuple[float, float, float]:
        return -(time_us**2), -2.0 * time_us, -2.0

    assert _first_falling_root(guard, 1.0, 2.0, 0.0, "initial crossing") == 0.0


def test_zero_initial_slope_preserves_crossing_near_segment_start() -> None:
    def guard(time_us: float) -> tuple[float, float, float]:
        return 1e-20 - time_us**2, -2.0 * time_us, -2.0

    root_us = _first_falling_root(guard, 1.0, 2.0, 0.0, "early crossing")

    assert root_us == pytest.approx(1e-10, rel=0.0, abs=1e-11)


def _critical_parameters() -> LLCParameters:
    parameters = LLCParameters()
    total_l = parameters.lr_h + parameters.lm_h
    return replace(parameters, series_ohm=2.0 * sqrt(total_l / parameters.cr_f))


def _critical_open_state(
    p: LLCParameters, initial_state: tuple[float, float, float, float], time_s: float,
) -> np.ndarray:
    current, capacitor, _, output = initial_state
    total_l = p.lr_h + p.lm_h
    alpha = 1.0 / sqrt(total_l * p.cr_f)
    initial_slope = -(p.series_ohm * current + capacitor) / total_l
    linear = initial_slope + alpha * current
    decay = exp(-alpha * time_s)
    ir = (current + linear * time_s) * decay
    slope = (initial_slope - alpha * linear * time_s) * decay
    vcr = -total_l * slope - p.series_ohm * ir
    vo = output * exp(-time_s / (p.co_f * p.load_ohm))
    return np.asarray([ir, vcr, ir, vo])


def test_critically_damped_open_segment_matches_closed_form() -> None:
    parameters = _critical_parameters()
    initial_state = (1.0, 50.0, 1.0, 27.0)
    plant = LLCPWLPlant(parameters, initial_state=initial_state)
    times_s = (0.0, 150e-9, 300e-9)

    plant.advance_to(times_s[-1])
    states, modes, _ = plant.sample(times_s)

    expected = [_critical_open_state(parameters, initial_state, t) for t in times_s]
    np.testing.assert_allclose(states, expected, rtol=0.0, atol=1e-10)
    np.testing.assert_allclose(plant.state, expected[-1], rtol=0.0, atol=1e-10)
    assert np.all(modes == RectifierState.OPEN)
    assert plant.rectifier_events == []


def _critical_grazing_initial_state(
    p: LLCParameters,
) -> tuple[tuple[float, float, float, float], float]:
    total_l = p.lr_h + p.lm_h
    alpha = 1.0 / sqrt(total_l * p.cr_f)
    gamma = 1.0 / (p.co_f * p.load_ohm)
    output_v = 4.0

    def relative_slope(time_s: float) -> float:
        vo = output_v * exp(-gamma * time_s)
        return 1.0 / time_s - alpha + gamma * vo / (vo + p.rectifier_drop_v)

    contact_s = brentq(relative_slope, 1.0 / alpha, 1.0 / (alpha - gamma), xtol=1e-20)
    limit_v = p.turns_ratio * (output_v * exp(-gamma * contact_s) + p.rectifier_drop_v)
    current = limit_v * (total_l / p.lm_h) * p.cr_f * exp(alpha * contact_s) / contact_s
    initial_state = (current, -current * p.series_ohm, current, output_v)
    return initial_state, contact_s


def test_critically_damped_rectifier_grazing_remains_open() -> None:
    p = _critical_parameters()
    initial_state, contact_s = _critical_grazing_initial_state(p)
    plant = LLCPWLPlant(p, initial_state=initial_state)

    plant.advance_to(1.2 * contact_s)

    states, modes, _ = plant.sample([contact_s])
    ir, vcr, _, vo = states[0]
    total_l = p.lr_h + p.lm_h
    primary_voltage = (p.lm_h / total_l) * (-vcr - p.series_ohm * ir)
    np.testing.assert_allclose(
        primary_voltage, -p.turns_ratio * (vo + p.rectifier_drop_v), rtol=0.0, atol=1e-10,
    )
    assert modes[0] == RectifierState.OPEN
    assert plant.mode == RectifierState.OPEN
    assert plant.rectifier_events == []


def test_critically_damped_near_grazing_pulse_turns_on_and_off() -> None:
    p = _critical_parameters()
    (ir, vcr, im, vo), contact_s = _critical_grazing_initial_state(p)
    plant = LLCPWLPlant(p, initial_state=(ir, vcr, im, vo - 1e-7))

    plant.advance_to(1.2 * contact_s)

    entry, release = plant.rectifier_events
    assert (entry.old_mode, entry.new_mode) == (RectifierState.OPEN, RectifierState.CLAMP_NEG)
    assert (release.old_mode, release.new_mode) == (RectifierState.CLAMP_NEG, RectifierState.OPEN)
    assert (entry.reason, release.reason) == ("negative_clamp", "secondary_current_zero")
    # Reference times and midpoint current come from high-precision affine propagation.
    np.testing.assert_allclose(
        [entry.time_s, release.time_s], [3.8837663579058516e-6, 3.886194597056374e-6],
        rtol=0.0, atol=5e-14,
    )
    states, modes, _ = plant.sample([0.5 * (entry.time_s + release.time_s)])
    assert modes[0] == RectifierState.CLAMP_NEG
    assert states[0, 2] - states[0, 0] == pytest.approx(3.48016e-11, rel=0.0, abs=1e-14)
    assert plant.mode == RectifierState.OPEN


def test_critically_damped_open_segment_locates_rectifier_transition() -> None:
    p = _critical_parameters()
    initial_state = (8.0, -8.0 * p.series_ohm, 8.0, 4.0)
    plant = LLCPWLPlant(p, initial_state=initial_state)
    deadline_s = 700e-9

    def negative_clamp_margin(time_s: float) -> float:
        ir, vcr, _, vo = _critical_open_state(p, initial_state, time_s)
        primary_voltage = p.lm_h / (p.lr_h + p.lm_h) * (-vcr - p.series_ohm * ir)
        return p.turns_ratio * (vo + p.rectifier_drop_v) + primary_voltage

    expected_s = brentq(negative_clamp_margin, 0.0, deadline_s, xtol=1e-19)
    plant.advance_to(deadline_s)

    (event,) = plant.rectifier_events
    assert event.old_mode == RectifierState.OPEN
    assert event.new_mode == RectifierState.CLAMP_NEG
    assert event.reason == "negative_clamp"
    assert event.time_s == pytest.approx(expected_s, rel=0.0, abs=1e-15)
    states, _, _ = plant.sample([event.time_s])
    expected_state = _critical_open_state(p, initial_state, event.time_s)
    np.testing.assert_allclose(states[0], expected_state, rtol=0.0, atol=1e-10)
    assert plant.mode == RectifierState.CLAMP_NEG
    assert plant.state[0] < plant.state[2]
