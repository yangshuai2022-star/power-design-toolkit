from dataclasses import replace

import numpy as np
import pytest

from power_sim.closed_loop import StepProfile
from power_sim.llc_pwl_control import DEFAULT_FM, FrequencyLoopTiming, run_frequency_loop


def test_isr_at_counter_zero_writes_for_following_counter_zero():
    timing = FrequencyLoopTiming(duration_s=45e-6, isr_delay_s=10e-6)
    modulator = replace(DEFAULT_FM, nominal_frequency_hz=100_000.0)
    result = run_frequency_loop(StepProfile(27.0), StepProfile(2.4), timing=timing, modulator=modulator)
    ties = [event for event in result.events if event.time_s == 10e-6]
    assert [event.kind for event in ties if event.kind != "RECTIFIER"] == [
        "PWM_LOAD", "PWM_EDGE", "ISR", "PWM_SHADOW_WRITE",
    ]
    load_at_tie, write_at_tie = ties[0], ties[-1]
    assert load_at_tie.active_tbprd == write_at_tie.active_tbprd == 600
    expected = round(120e6 / (2 * write_at_tie.frequency_command_hz))
    assert write_at_tie.shadow_tbprd == expected != 600
    first_load = next(event for event in result.events if event.kind == "PWM_LOAD" and event.sample_id == 0)
    assert first_load.time_s == 20e-6
    assert first_load.active_tbprd == expected


@pytest.mark.parametrize("reference, load", (
    (StepProfile(27.0, 0.015, 28.0), StepProfile(2.4)),
    (StepProfile(27.0), StepProfile(2.4, 0.015, 1.6)),
))
def test_frequency_loop_tracks_step_and_preserves_adc_to_pwm_trace(reference, load):
    timing = FrequencyLoopTiming(duration_s=0.035)
    result = run_frequency_loop(reference, load, timing=timing)
    by_kind = {
        kind: [event for event in result.events if event.kind == kind]
        for kind in ("ADC_SAMPLE", "ADC_EOC", "ISR", "PWM_SHADOW_WRITE", "PWM_LOAD", "PWM_EDGE")
    }
    samples = by_kind["ADC_SAMPLE"]
    assert len(samples) == len(by_kind["ADC_EOC"]) == len(by_kind["ISR"]) == 1750
    for adc, eoc, isr in zip(samples, by_kind["ADC_EOC"], by_kind["ISR"]):
        assert adc.sample_id == eoc.sample_id == isr.sample_id
        assert adc.adc_code == eoc.adc_code == isr.adc_code
        assert adc.adc_code == min(4095, max(0, int(np.floor(adc.vout_v * 4096 / 40.0))))
        assert isr.feedback_v == adc.adc_code * 40.0 / 4096
        assert eoc.time_s - adc.time_s == pytest.approx(timing.eoc_delay_s, abs=1e-16)
        assert isr.time_s - adc.time_s == pytest.approx(timing.isr_delay_s, abs=1e-16)

    shadow_writes = {event.sample_id: event for event in by_kind["PWM_SHADOW_WRITE"]}
    period_edges = {event.cycle: event for event in by_kind["PWM_EDGE"] if event.detail == "CTR_PRD"}
    for active, following in zip(by_kind["PWM_LOAD"], by_kind["PWM_LOAD"][1:]):
        assert following.time_s - active.time_s == pytest.approx(2 * active.active_tbprd / 120e6, abs=1e-16)
        assert period_edges[active.cycle].time_s - active.time_s == pytest.approx(active.active_tbprd / 120e6, abs=1e-16)
        if active.sample_id is not None:
            shadow_write = shadow_writes[active.sample_id]
            assert shadow_write.time_s < active.time_s
            assert shadow_write.shadow_tbprd == active.active_tbprd

    pre_step = result.plant.sample(np.linspace(0.014, 0.015, 1001))[0][:, 3]
    tail = result.plant.sample(np.linspace(0.034, 0.035, 1001))[0][:, 3]
    assert np.mean(pre_step) == pytest.approx(reference.initial, abs=0.1)
    assert np.mean(tail) == pytest.approx(reference.value_at(timing.duration_s), abs=0.05)
    assert np.ptp(tail) < 0.20
    if load.step_time_s is not None:
        immediate = result.plant.sample(np.linspace(0.015, 0.016, 1001))[0][:, 3]
        assert np.min(immediate) < np.mean(pre_step) - 0.2
    assert len({event.active_tbprd for event in by_kind["PWM_LOAD"] if event.time_s > 0.015}) > 1
