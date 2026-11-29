import math
from itertools import pairwise

import pytest

from power_control_tools.models import DigitalTransferFunction
from power_sim.closed_loop import StepProfile
from power_sim.digital_control import ControllerLimitConfig, LLCFMLUTConfig
from power_sim.llc_pwl_control import (
    FrequencyLoopTiming,
    PWLADCConfig,
    run_frequency_loop,
)


def test_timed_soc_filter_exact_controller_and_delayed_count_load():
    adc = PWLADCConfig((1.25e-6, 0.25e-6, 0.75e-6), 0.06, 17.0, previous_weight=0.25)
    timing = FrequencyLoopTiming(duration_s=80e-6, eoc_delay_s=2e-6, isr_delay_s=2e-6,
                                 pwm_write_delay_s=8e-6)
    controller = DigitalTransferFunction((0.04, -0.02), (1.0, -1.0), 50e3)
    limits = ControllerLimitConfig(-0.1, 0.1)
    lut = LLCFMLUTConfig((0.0, 1.0), (500.0, 700.0), 0.5)
    result = run_frequency_loop(
        StepProfile(28.0, 21e-6, 32.0), StepProfile(2.4), timing=timing, controller=controller,
        modulator=lut, adc=adc, bridge_gain=1.0, initial_state=(0.0, 0.0, 0.0, 27.0),
        controller_limits=limits,
    )
    events = result.events
    triggers = [event for event in events if event.kind == "ADC_TRIGGER"]
    loads = [event for event in events if event.kind == "PWM_LOAD"]
    writes = {event.sample_id: event for event in events if event.kind == "PWM_SHADOW_WRITE"}
    pwm_edges = [event for event in events if event.kind == "PWM_EDGE"]
    assert [trigger.time_s for trigger in triggers] == pytest.approx([0, 20e-6, 40e-6, 60e-6], abs=1e-17)
    assert {event.bridge_v for event in pwm_edges} == {-400.0, 400.0}
    at_tie = [event for event in events if event.time_s == 10e-6 and event.kind != "RECTIFIER"]
    assert [event.kind for event in at_tie] == ["PWM_LOAD", "PWM_EDGE", "PWM_SHADOW_WRITE"]
    assert at_tie[0].sample_id is None
    assert at_tie[0].active_tbprd == at_tie[-1].active_tbprd == 600
    assert at_tie[-1].shadow_tbprd != 600
    assert loads[2].sample_id == 0
    assert loads[2].time_s == 20e-6

    previous_feedback = None
    last_error = last_output = 0.0
    for sample_id, trigger in enumerate(triggers):
        frame = [event for event in events if event.sample_id == sample_id and event.kind != "PWM_LOAD"]
        assert [event.kind for event in frame] == [
            "ADC_TRIGGER", "ADC_SAMPLE", "ADC_SAMPLE", "ADC_SAMPLE", "ADC_EOC", "ISR", "PWM_SHADOW_WRITE",
        ]
        chronological_samples = frame[1:4]
        eoc, isr, write = frame[4:]
        assert [event.soc_index for event in chronological_samples] == [1, 2, 0]
        samples = sorted(chronological_samples, key=lambda event: event.soc_index)
        assert [event.time_s - trigger.time_s for event in samples] == pytest.approx(adc.sample_offsets_s, abs=1e-17)
        codes = tuple(min(4095, math.floor(event.vout_v * adc.sensor_gain * 4096 / 3.3)) for event in samples)
        assert tuple(event.adc_code for event in samples) == codes == eoc.adc_codes == isr.adc_codes
        assert [event.adc_input_v for event in samples] == [event.vout_v * adc.sensor_gain for event in samples]
        assert eoc.time_s == isr.time_s == pytest.approx(trigger.time_s + 2e-6, abs=1e-17)
        unfiltered = sum(codes) / len(codes) * (3.3 / 4096) * adc.calibration_gain
        feedback = unfiltered if previous_feedback is None else 0.75 * unfiltered + 0.25 * previous_feedback
        assert isr.adc_unfiltered_v == pytest.approx(unfiltered, abs=1e-14)
        assert isr.feedback_v == pytest.approx(feedback, abs=1e-14)
        previous_feedback = feedback
        error = isr.reference_v - feedback
        raw = 0.04 * error - 0.02 * last_error + last_output
        output = min(max(raw, -0.1), 0.1)
        assert isr.controller_error_v == pytest.approx(error, abs=1e-14)
        assert isr.controller_raw_output == pytest.approx(raw, abs=1e-14)
        assert isr.controller_saturated == (raw != output)
        assert isr.voltage_u == pytest.approx(output, abs=1e-14)
        last_error, last_output = error, output
        assert write.time_s == pytest.approx(isr.time_s + 8e-6, abs=1e-17)
        assert write.shadow_tbprd == isr.command_tbprd == round(500 + 200 * (0.5 + output))

    period_edges = {event.cycle: event for event in pwm_edges if event.detail == "CTR_PRD"}
    for load, following in pairwise(loads):
        if load.sample_id is not None:
            write = writes[load.sample_id]
            assert write.time_s < load.time_s
            assert write.shadow_tbprd == load.active_tbprd
        assert load.active_frequency_hz == 120e6 / (2 * load.active_tbprd)
        assert following.time_s - load.time_s == pytest.approx(2 * load.active_tbprd / 120e6, abs=1e-17)
        assert period_edges[load.cycle].time_s - load.time_s == pytest.approx(load.active_tbprd / 120e6, abs=1e-17)


def test_adc_clips_at_maximum_code_with_full_scale_span():
    adc = PWLADCConfig((0.0,), sensor_gain=1.0, calibration_gain=2.0, bits=12)
    result = run_frequency_loop(
        StepProfile(27.0), StepProfile(2.4), adc=adc,
        initial_state=(0.0, 0.0, 0.0, 10.0), timing=FrequencyLoopTiming(duration_s=1e-6),
    )
    sample = next(event for event in result.events if event.kind == "ADC_SAMPLE")
    isr = next(event for event in result.events if event.kind == "ISR")
    assert sample.adc_input_v == 10.0
    assert sample.adc_code == 4095
    assert isr.feedback_v == 4095 * 3.3 * 2 / 4096


@pytest.mark.parametrize("eoc", (0.5e-6, 1e-6))
def test_adc_timing_requires_eoc_after_last_aperture(eoc):
    adc = PWLADCConfig((0.0, 1e-6), 0.1, 10.0)
    with pytest.raises(ValueError, match="last SOC"):
        FrequencyLoopTiming(eoc_delay_s=eoc, isr_delay_s=2e-6).validate(50e3, adc)


def test_lut_deadtime_fits_reachable_counts_and_initial_count():
    timing = FrequencyLoopTiming(duration_s=8e-6, deadtime_s=3e-6)
    controller = DigitalTransferFunction((0.001,), (1.0,), 50e3)
    limits = ControllerLimitConfig(-0.1, 0.1)
    restricted_lut = LLCFMLUTConfig((0.0, 0.5, 1.0), (100.0, 600.0, 150.0), 0.5)
    result = run_frequency_loop(
        StepProfile(27.0), StepProfile(2.4), timing=timing, controller=controller,
        modulator=restricted_lut, controller_limits=limits,
    )
    assert result.events[0].active_tbprd == 600

    fast_bias_lut = LLCFMLUTConfig((0.0, 1.0), (100.0, 600.0), 0.05)
    with pytest.raises(ValueError, match="shortest PWM half-period"):
        run_frequency_loop(
            StepProfile(27.0), StepProfile(2.4), timing=timing, controller=controller,
            modulator=fast_bias_lut, controller_limits=ControllerLimitConfig(0.6, 0.8),
        )
