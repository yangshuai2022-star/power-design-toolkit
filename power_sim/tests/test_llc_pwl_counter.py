from dataclasses import replace

import pytest

from power_sim.digital_control import LLCFMConfig, LLCFMMode
from power_sim.llc_pwl_counter import (
    CONTROL_RATE_HZ,
    CounterLoop,
    CounterSoftStart,
    default_counter_controller,
)


def _modulator() -> LLCFMConfig:
    return LLCFMConfig(
        mode=LLCFMMode.FREQUENCY_COMMAND,
        nominal_frequency_hz=90_000.0,
        minimum_frequency_hz=75_000.0,
        maximum_frequency_hz=150_000.0,
        tbclk_hz=1.0 / 18.3e-9,
    )


def test_soft_start_uses_current_value_then_float32_increment():
    loop = CounterLoop(CounterSoftStart(), _modulator(), default_counter_controller())
    first = loop.step(27.0, 0.0)
    assert first.soft_start_u == 0.0
    assert first.selected_u == 0.0
    assert first.owner == "SOFT_START"
    assert first.tbprd == loop.initial_tbprd
    for _ in range(1099):
        step = loop.step(27.0, 0.0)
    assert step.soft_start_u == pytest.approx(1.098995327949524)
    final = loop.step(27.0, 0.0)
    assert final.soft_start_u == pytest.approx(1.0999953746795654)
    assert loop.soft_start_u == pytest.approx(1.100000023841858)


def test_voltage_loop_wins_once_ramp_exceeds_limited_voltage_command():
    loop = CounterLoop(CounterSoftStart(), _modulator(), default_counter_controller())
    step = None
    for _ in range(1_101):
        step = loop.step(27.0, 26.0)
    assert step is not None
    assert step.voltage_u <= loop.maximum_voltage_u <= 1.0
    assert step.soft_start_u > step.voltage_u
    assert step.owner == "VOLTAGE"
    assert step.selected_u == step.voltage_u


def test_counter_increases_as_selected_command_increases_and_tbprd_is_limited():
    loop = CounterLoop(CounterSoftStart(), _modulator(), default_counter_controller())
    loop._soft_start_u = loop._soft_start_u.dtype.type(0.2)
    low = loop.step(27.0, 26.99)
    loop._soft_start_u = loop._soft_start_u.dtype.type(0.4)
    high = loop.step(27.0, 25.0)
    assert high.counter_command > low.counter_command
    assert high.tbprd >= low.tbprd
    assert loop.modulator.tbprd_min <= high.tbprd <= loop.modulator.tbprd_max


def test_counter_loop_requires_50khz_controller():
    controller = replace(default_counter_controller(), sample_rate_hz=40_000.0)
    with pytest.raises(ValueError, match="50 kHz"):
        CounterLoop(CounterSoftStart(), _modulator(), controller)


def test_default_controller_is_50khz():
    assert default_counter_controller().sample_rate_hz == CONTROL_RATE_HZ
