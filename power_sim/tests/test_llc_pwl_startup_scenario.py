from __future__ import annotations

import numpy as np
import pytest

from power_sim.closed_loop import StepProfile
from power_sim.llc_pwl_control import (
    COUNTER_PWM,
    CounterSoftStart,
    FrequencyLoopTiming,
    ResistanceProfile,
    run_frequency_loop,
)


@pytest.fixture(scope="module")
def startup():
    return run_frequency_loop(
        StepProfile(27.0),
        ResistanceProfile(2.4, ((0.010, 24.0), (0.015, 2.4))),
        timing=FrequencyLoopTiming(duration_s=0.025, deadtime_s=300e-9),
        modulator=COUNTER_PWM,
        soft_start=CounterSoftStart(),
    )


def _events(result, kind):
    return [event for event in result.events if event.kind == kind]


def test_startup_deadtime_and_counter_periods(startup):
    result = startup
    edges = _events(result, "PWM_EDGE")
    gates = _events(result, "GATE_ON")
    loads = _events(result, "PWM_LOAD")
    shadows = _events(result, "PWM_SHADOW_WRITE")

    assert edges
    assert gates
    assert len(edges) == len(gates)
    for edge, following in zip(edges, gates):
        assert not edge.gate_hi_on and not edge.gate_lo_on
        assert following.time_s - edge.time_s == pytest.approx(300e-9, abs=1e-15)
        assert following.gate_hi_on != following.gate_lo_on
        assert following.gate_hi_on == (edge.detail == "CTR_ZERO")

    for previous, current in zip(loads, loads[1:]):
        assert current.time_s - previous.time_s == pytest.approx(
            2.0 * previous.active_tbprd * 18.3e-9, abs=2e-15
        )
    load_by_sample = {event.sample_id: event for event in loads if event.sample_id is not None}
    for shadow in shadows:
        if shadow.sample_id in load_by_sample:
            assert shadow.time_s < load_by_sample[shadow.sample_id].time_s
            assert load_by_sample[shadow.sample_id].active_tbprd == shadow.shadow_tbprd


def test_soft_start_increment_min_selector_and_adc_timing(startup):
    result = startup
    samples = _events(result, "ADC_SAMPLE")
    eocs = _events(result, "ADC_EOC")
    isrs = _events(result, "ISR")
    assert len(samples) == len(eocs) == len(isrs) == 1250
    for index, (sample, eoc, isr) in enumerate(zip(samples, eocs, isrs)):
        assert sample.time_s == pytest.approx(index / 50_000.0, abs=1e-15)
        assert sample.adc_code == eoc.adc_code == isr.adc_code
        assert sample.adc_code == min(4095, max(0, int(np.floor(sample.vout_v * 4096.0 / 40.0))))
        assert eoc.time_s - sample.time_s == pytest.approx(0.22e-6, abs=1e-15)
        assert isr.time_s - sample.time_s == pytest.approx(0.30e-6, abs=1e-15)

    first = isrs[0]
    second = isrs[1]
    assert first.soft_start_u == pytest.approx(0.0, abs=1e-12)
    assert second.soft_start_u == pytest.approx(0.001, abs=1e-9)
    for event in isrs:
        assert event.selected_u == pytest.approx(min(event.voltage_u, event.soft_start_u), abs=1e-12)
        assert event.control_owner == ("VOLTAGE" if event.voltage_u <= event.soft_start_u else "SOFT_START")

    reached = [event for event in isrs if event.soft_start_u >= 1.1 - 1e-6]
    assert reached
    assert reached[0].time_s == pytest.approx(1101 / 50_000.0 + 0.30e-6, abs=1e-15)
    assert all(event.control_owner == "VOLTAGE" for event in reached)


def test_full_load_startup_and_load_recovery_are_recorded(startup):
    result = startup
    loads = _events(result, "LOAD_STEP")
    assert [event.time_s for event in loads] == pytest.approx([0.010, 0.015], abs=1e-15)
    assert [event.load_ohm for event in loads] == [24.0, 2.4]
    times = np.linspace(0.009, 0.010, 1001)
    before_drop = result.plant.sample(times)[0][:, 3]
    assert np.max(np.abs(before_drop - 27.0)) < 0.25
    transient_times = np.linspace(0.010, 0.015, 2001)
    transient = result.plant.sample(transient_times)[0][:, 3]
    recovery_times = np.linspace(0.020, 0.025, 2001)
    recovery = result.plant.sample(recovery_times)[0][:, 3]
    assert float(np.max(transient)) > float(np.mean(before_drop)) + 0.25
    assert abs(float(np.mean(recovery)) - 27.0) < 0.25
