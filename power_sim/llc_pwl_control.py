"""LLC switching simulation with digital frequency control."""

from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import asdict, astuple, dataclass, fields
from enum import IntEnum
from fractions import Fraction
from heapq import heappop, heappush
from pathlib import Path

import numpy as np

from power_control_tools import (
    ControllerKind,
    DiscretizationMethod,
    design_controller,
    discretize_transfer_function,
)
from power_control_tools.models import DigitalTransferFunction

from .closed_loop import StepProfile
from .digital_control import (
    ControllerLimitConfig,
    DigitalTransferRuntime,
    LLCFMConfig,
    LLCFMLUTConfig,
    LLCFMMode,
    LLCFMRuntime,
    PWMCountMode,
)
from .llc_pwl import LLCParameters, LLCPWLPlant, RectifierState
from .llc_pwl_counter import CounterLoop, CounterSoftStart, default_counter_controller

ADC_LEVELS = 4096
DEFAULT_FM = LLCFMConfig(
    mode=LLCFMMode.FREQUENCY_COMMAND,
    nominal_frequency_hz=90_000.0,
    minimum_frequency_hz=75_000.0,
    maximum_frequency_hz=150_000.0,
)
COUNTER_PWM = LLCFMConfig(
    mode=LLCFMMode.DIRECT_TBPRD,
    nominal_frequency_hz=90_000.0,
    minimum_frequency_hz=75_000.0,
    maximum_frequency_hz=150_000.0,
    tbclk_hz=1.0 / 18.3e-9,
)


@dataclass(frozen=True)
class FrequencyLoopTiming:
    duration_s: float = 0.035
    sample_phase_s: float = 0.0
    eoc_delay_s: float = 0.22e-6
    isr_delay_s: float = 0.30e-6
    adc_span_v: float = 40.0
    deadtime_s: float = 0.0
    pwm_write_delay_s: float = 0.0

    def validate(self, sample_rate_hz: float, adc: PWLADCConfig | None = None) -> None:
        values = (self.duration_s, self.sample_phase_s, self.eoc_delay_s,
                  self.isr_delay_s, self.deadtime_s, self.pwm_write_delay_s, sample_rate_hz)
        if not all(math.isfinite(value) for value in values) or sample_rate_hz <= 0:
            raise ValueError("Timing and sample rate must be finite, and the rate positive")
        sample_period_s = 1.0 / sample_rate_hz
        if self.duration_s <= 0:
            raise ValueError("Duration must be positive")
        if self.deadtime_s < 0 or self.pwm_write_delay_s < 0:
            raise ValueError("Deadtime and PWM write delay must be nonnegative")
        if not 0 <= self.sample_phase_s < sample_period_s:
            raise ValueError("Sample phase must lie within the control period")
        if adc is None:
            if not math.isfinite(self.adc_span_v) or self.adc_span_v <= 0:
                raise ValueError("ADC span must be finite and positive")
            if not 0 < self.eoc_delay_s < self.isr_delay_s < sample_period_s:
                raise ValueError("Timing must satisfy ADC < EOC < ISR < next ADC")
        else:
            adc.validate()
            if not max(adc.sample_offsets_s) < self.eoc_delay_s <= self.isr_delay_s < sample_period_s:
                raise ValueError("Timing must satisfy last SOC < EOC <= ISR < next trigger")


@dataclass(frozen=True)
class PWLADCConfig:
    """SOC aperture-center offsets from trigger, with a static analog sense gain."""

    sample_offsets_s: tuple[float, ...]
    sensor_gain: float
    calibration_gain: float
    previous_weight: float = 0.0
    reference_v: float = 3.3
    bits: int = 12

    def validate(self) -> None:
        if not self.sample_offsets_s or not all(
            math.isfinite(offset) and offset >= 0 for offset in self.sample_offsets_s
        ):
            raise ValueError("ADC requires finite, nonnegative SOC offsets")
        if not all(math.isfinite(value) and value > 0 for value in (
            self.sensor_gain, self.calibration_gain, self.reference_v,
        )):
            raise ValueError("ADC sensor gain, calibration gain and reference must be finite and positive")
        if not 0 <= self.previous_weight < 1:
            raise ValueError("ADC previous weight must be in [0, 1)")
        if type(self.bits) is not int or not 1 <= self.bits <= 53:
            raise ValueError("ADC resolution must be an integer within double-precision code resolution")


@dataclass(frozen=True)
class ResistanceProfile:
    initial: float
    changes: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        last_time = -math.inf
        for time_s, _ in self.changes:
            if time_s <= last_time:
                raise ValueError("Load steps must be in strictly increasing time order")
            last_time = time_s

    def events(self) -> tuple[tuple[float, float], ...]:
        return self.changes

    def value_at(self, time_s: float) -> float:
        value = self.initial
        for time, resistance in self.changes:
            if time > time_s:
                break
            value = resistance
        return value


class _Action(IntEnum):
    # At the same timestamp CTR_ZERO loads the shadow value before any new write.
    LOAD_STEP = 0
    REFERENCE_STEP = 1
    PWM_ZERO = 2
    PWM_PERIOD = 3
    GATE_ON = 4
    ADC_TRIGGER = 5
    ADC_SAMPLE = 6
    ADC_EOC = 7
    ISR = 8
    PWM_SHADOW_WRITE = 9


@dataclass(frozen=True)
class _ShadowCommand:
    sample_id: int
    tbprd: int
    frequency_hz: float
    trace: dict[str, float | bool | str | None]


@dataclass(frozen=True)
class LoopEvent:
    time_s: float
    kind: str
    cycle: int
    active_tbprd: int
    shadow_tbprd: int
    active_frequency_hz: float
    bridge_v: float
    load_ohm: float
    sample_id: int | None = None
    adc_code: int | None = None
    vout_v: float | None = None
    feedback_v: float | None = None
    reference_v: float | None = None
    frequency_command_hz: float | None = None
    detail: str = ""
    gate_hi_on: bool = False
    gate_lo_on: bool = False
    voltage_u: float | None = None
    soft_start_u: float | None = None
    selected_u: float | None = None
    control_owner: str = ""
    counter_command: float | None = None
    soc_index: int | None = None
    adc_input_v: float | None = None
    adc_codes: tuple[int, ...] | None = None
    adc_unfiltered_v: float | None = None
    controller_error_v: float | None = None
    controller_raw_output: float | None = None
    controller_saturated: bool | None = None
    command_tbprd: int | None = None
    pcmd: float | None = None
    fm_saturated: bool | None = None


@dataclass(frozen=True)
class FrequencyLoopResult:
    plant: LLCPWLPlant
    events: tuple[LoopEvent, ...]
    reference: StepProfile
    load: StepProfile | ResistanceProfile
    controller: DigitalTransferFunction
    modulator: LLCFMConfig | LLCFMLUTConfig
    soft_start: CounterSoftStart | None
    adc: PWLADCConfig | None = None
    bridge_gain: float = 0.5


def _default_controller() -> DigitalTransferFunction:
    pi = design_controller(ControllerKind.PI, kp=850.0, ti_s=0.0004)
    return discretize_transfer_function(pi, 50_000.0, DiscretizationMethod.TUSTIN)


def run_frequency_loop(
    reference: StepProfile,
    load: StepProfile | ResistanceProfile,
    *,
    parameters: LLCParameters = LLCParameters(),
    timing: FrequencyLoopTiming = FrequencyLoopTiming(),
    controller: DigitalTransferFunction | None = None,
    modulator: LLCFMConfig | LLCFMLUTConfig = DEFAULT_FM,
    soft_start: CounterSoftStart | None = None,
    adc: PWLADCConfig | None = None,
    bridge_gain: float = 0.5,
    initial_state: tuple[float, float, float, float] | None = None,
    initial_mode: RectifierState = RectifierState.OPEN,
    controller_limits: ControllerLimitConfig | None = None,
) -> FrequencyLoopResult:
    """Load each PWM command on the next eligible counter-zero event."""
    if controller is None:
        if isinstance(modulator, LLCFMLUTConfig):
            raise ValueError("LUT replay requires the digital controller in PCMD units")
        controller = default_counter_controller() if soft_start is not None else _default_controller()
    timing.validate(controller.sample_rate_hz, adc)
    if bridge_gain not in (0.5, 1.0):
        raise ValueError("Bridge gain must be 0.5 for half bridge or 1.0 for full bridge")
    if not modulator.quantize_tbprd or modulator.count_mode != PWMCountMode.UP_DOWN:
        raise ValueError("PWM requires integer TBPRD and up-down counting")
    if not math.isfinite(modulator.tbclk_hz):
        raise ValueError("PWM clock must be finite")
    fm = LLCFMRuntime(modulator)
    if isinstance(modulator, LLCFMLUTConfig):
        if soft_start is not None:
            raise ValueError("Counter soft-start requires a direct TBPRD modulator")
        limits = controller_limits or ControllerLimitConfig(
            modulator.pcmd[0] - modulator.command_bias_pu, modulator.pcmd[-1] - modulator.command_bias_pu,
        )
        if math.isnan(limits.minimum) or math.isnan(limits.maximum):
            raise ValueError("Controller limits must not be NaN")
        runtime = DigitalTransferRuntime(controller, limits)
        active = fm.map(0.0).tbprd
        assert active is not None
        low_pcmd = modulator.command_bias_pu + limits.minimum
        high_pcmd = modulator.command_bias_pu + limits.maximum
        reachable_values = np.interp((low_pcmd, high_pcmd), modulator.pcmd, modulator.values).tolist()
        reachable_values.extend(value for pcmd, value in zip(modulator.pcmd, modulator.values, strict=True)
                                if low_pcmd < pcmd < high_pcmd)
        raw_minimum_count = (min(reachable_values) if modulator.values_are_tbprd
                             else modulator.tbclk_hz / (2 * max(reachable_values)))
        minimum_count = min(active, max(1, round(raw_minimum_count)))
    else:
        expected_mode = LLCFMMode.FREQUENCY_COMMAND if soft_start is None else LLCFMMode.DIRECT_TBPRD
        if modulator.mode != expected_mode:
            raise ValueError(f"PWM requires {expected_mode.value} mode")
        nominal_hz = modulator.nominal_frequency_hz
        low_hz, high_hz = modulator.minimum_frequency_hz, modulator.maximum_frequency_hz
        if not all(math.isfinite(value) for value in (nominal_hz, low_hz, high_hz)):
            raise ValueError("PWM frequencies must be finite")
        if not low_hz <= nominal_hz <= high_hz:
            raise ValueError("Nominal frequency must lie within the command limits")
        minimum_count = modulator.tbprd_min
        if soft_start is None:
            limits = ControllerLimitConfig(low_hz - nominal_hz, high_hz - nominal_hz)
            runtime = DigitalTransferRuntime(controller, controller_limits or limits)
            active = fm.map(nominal_hz).tbprd
        else:
            if controller_limits is not None:
                raise ValueError("Counter soft-start defines its own controller limits")
            counter_loop = CounterLoop(soft_start, modulator, controller)
            active = counter_loop.initial_tbprd
    tick = 1 / Fraction(str(modulator.tbclk_hz))
    deadtime = Fraction(str(timing.deadtime_s))
    if deadtime >= minimum_count * tick:
        raise ValueError("Deadtime must fit inside the shortest PWM half-period")
    assert active is not None
    shadow = active
    shadow_writer: int | None = None
    conversion: tuple[int, tuple[int, ...]] | None = None
    sampled_codes: dict[int, int] = {}
    previous_feedback: float | None = None
    ref_v = float(reference.initial)
    if not math.isfinite(ref_v):
        raise ValueError("Initial reference must be finite")
    load_ohm = float(load.initial)
    start_state = (0.0, 0.0, 0.0, 0.0) if initial_state is None else initial_state
    plant = LLCPWLPlant(parameters, initial_state=start_state, initial_mode=initial_mode)
    plant.set_load(load_ohm)
    bridge_v = 0.0
    drive = 0
    cycle = -1
    rectifier_index = 0
    events: list[LoopEvent] = []

    # Exact time ordering for digital clocks does not snap physical roots to a tick.
    sample_period = 1 / Fraction(str(controller.sample_rate_hz))
    eoc_delay = Fraction(str(timing.eoc_delay_s))
    isr_delay = Fraction(str(timing.isr_delay_s))
    write_delay = Fraction(str(timing.pwm_write_delay_s))
    end = Fraction(str(timing.duration_s))
    soc_offsets = tuple(Fraction(str(offset)) for offset in adc.sample_offsets_s) if adc else ()
    soc_count = len(soc_offsets) or 1
    adc_levels = (1 << adc.bits) if adc else ADC_LEVELS
    adc_reference_v = adc.reference_v if adc else timing.adc_span_v
    adc_lsb_v = adc_reference_v / adc_levels
    pending: list[tuple[Fraction, _Action, float | tuple[int, int] | _ShadowCommand]] = []

    def schedule(
        time: Fraction,
        action: _Action,
        value: float | tuple[int, int] | _ShadowCommand = 0,
    ) -> None:
        if time < end:
            heappush(pending, (time, action, value))

    def record(time: float, kind: str, **details) -> None:
        events.append(LoopEvent(time, kind, cycle, active, shadow,
                                modulator.tbclk_hz / (2 * active), bridge_v, load_ohm,
                                gate_hi_on=drive > 0, gate_lo_on=drive < 0, **details))

    def set_drive(polarity: int) -> None:
        nonlocal drive, bridge_v
        drive = polarity
        bridge_v = polarity * parameters.vin_v * bridge_gain

    def pwm_edge(stamp: Fraction, polarity: int, label: str) -> None:
        # Match the toolkit's ideal deadtime bridge model while both gates are off.
        set_drive(0 if deadtime else polarity)
        record(float(stamp), "PWM_EDGE", detail=label)
        plant.set_bridge(bridge_v)
        if deadtime:
            schedule(stamp + deadtime, _Action.GATE_ON, polarity)

    def record_rectifier_events() -> None:
        nonlocal rectifier_index
        new_events = plant.rectifier_events[rectifier_index:]
        for event in new_events:
            record(event.time_s, "RECTIFIER", detail=f"{event.old_mode.name}->{event.new_mode.name}|{event.reason}")
        rectifier_index += len(new_events)

    schedule(Fraction(0), _Action.PWM_ZERO)
    sample_phase = Fraction(str(timing.sample_phase_s))
    if adc is None:
        schedule(sample_phase, _Action.ADC_SAMPLE, (0, 0))
    else:
        schedule(sample_phase, _Action.ADC_TRIGGER)
    for time_s, value in reference.events():
        if not (math.isfinite(time_s) and time_s >= 0 and math.isfinite(value)):
            raise ValueError("Invalid reference step")
        schedule(Fraction(str(time_s)), _Action.REFERENCE_STEP, value)
    for time_s, value in load.events():
        if not (math.isfinite(time_s) and time_s >= 0 and math.isfinite(value) and value > 0):
            raise ValueError("Invalid load step")
        schedule(Fraction(str(time_s)), _Action.LOAD_STEP, value)

    while pending:
        stamp, action, value = heappop(pending)
        now = float(stamp)
        plant.advance_to(now)
        record_rectifier_events()
        if action == _Action.PWM_ZERO:
            cycle += 1
            active = shadow
            record(now, "PWM_LOAD", sample_id=shadow_writer)
            shadow_writer = None
            pwm_edge(stamp, 1, "CTR_ZERO")
            schedule(stamp + 2 * active * tick, _Action.PWM_ZERO)
            schedule(stamp + active * tick, _Action.PWM_PERIOD)
        elif action == _Action.PWM_PERIOD:
            pwm_edge(stamp, -1, "CTR_PRD")
        elif action == _Action.GATE_ON:
            set_drive(int(value))
            record(now, "GATE_ON", detail="HIGH" if drive > 0 else "LOW")
            plant.set_bridge(bridge_v)
        elif action == _Action.ADC_TRIGGER:
            sample_id = int(value)
            record(now, action.name, sample_id=sample_id)
            for soc_index, offset in enumerate(soc_offsets):
                schedule(stamp + offset, _Action.ADC_SAMPLE, (sample_id, soc_index))
            schedule(stamp + eoc_delay, _Action.ADC_EOC, sample_id)
            schedule(stamp + isr_delay, _Action.ISR, sample_id)
            schedule(stamp + sample_period, _Action.ADC_TRIGGER, sample_id + 1)
        elif action == _Action.ADC_SAMPLE:
            assert isinstance(value, tuple)
            sample_id, soc_index = value
            vo = float(plant.state[3])
            if adc is None:
                code = min(ADC_LEVELS - 1, max(0, math.floor(vo * ADC_LEVELS / timing.adc_span_v)))
                record(now, action.name, sample_id=sample_id, vout_v=vo, adc_code=code, reference_v=ref_v)
                schedule(stamp + eoc_delay, _Action.ADC_EOC, sample_id)
                schedule(stamp + isr_delay, _Action.ISR, sample_id)
                schedule(stamp + sample_period, _Action.ADC_SAMPLE, (sample_id + 1, 0))
            else:
                adc_input = vo * adc.sensor_gain
                ratio = min(1.0, max(0.0, adc_input / adc_reference_v))
                code = min(adc_levels - 1, math.floor(ratio * adc_levels))
                record(now, action.name, sample_id=sample_id, soc_index=soc_index,
                       vout_v=vo, adc_code=code, adc_input_v=adc_input, reference_v=ref_v)
            sampled_codes[soc_index] = code
        elif action == _Action.ADC_EOC:
            if len(sampled_codes) != soc_count:
                raise RuntimeError("ADC EOC did not receive all SOC samples")
            codes = tuple(sampled_codes[index] for index in range(soc_count))
            sampled_codes.clear()
            conversion = (int(value), codes)
            record(now, action.name, sample_id=conversion[0],
                   adc_code=codes[0] if len(codes) == 1 else None, adc_codes=codes if adc else None)
        elif action == _Action.ISR:
            if conversion is None or conversion[0] != value:
                raise RuntimeError("ISR did not receive the matching completed ADC conversion")
            sample_id, codes = conversion
            conversion = None
            adc_trace = {}
            if adc is None:
                feedback = codes[0] * adc_lsb_v
            else:
                unfiltered = sum(codes) / soc_count * adc_lsb_v * adc.calibration_gain
                feedback = unfiltered if previous_feedback is None else (
                    (1 - adc.previous_weight) * unfiltered + adc.previous_weight * previous_feedback
                )
                previous_feedback = feedback
                adc_trace = {"adc_codes": codes, "adc_unfiltered_v": unfiltered}
            command_trace: dict[str, float | bool | str | None] = {}
            if isinstance(modulator, LLCFMLUTConfig):
                error = ref_v - feedback
                output = runtime.step(error)
                mapped = fm.map(output.output)
                command_tbprd = mapped.tbprd
                command_hz = mapped.frequency_command_hz
                pcmd = min(max(modulator.command_bias_pu + output.output, modulator.pcmd[0]), modulator.pcmd[-1])
                command_trace = {
                    "voltage_u": output.output,
                    "controller_error_v": error,
                    "controller_raw_output": output.raw_output,
                    "controller_saturated": output.saturated,
                    "command_tbprd": command_tbprd,
                    "pcmd": pcmd,
                    "fm_saturated": mapped.saturated,
                    "counter_command": modulator.tbclk_hz / (2 * command_hz),
                }
            elif soft_start is None:
                output = runtime.step(feedback - ref_v)
                command_hz = nominal_hz + output.output
                command_tbprd = fm.map(command_hz).tbprd
            else:
                command = counter_loop.step(ref_v, feedback)
                command_tbprd = command.tbprd
                command_hz = modulator.frequency_from_tbprd(command.counter_command)
                command_trace = {
                    "voltage_u": command.voltage_u,
                    "soft_start_u": command.soft_start_u,
                    "selected_u": command.selected_u,
                    "control_owner": command.owner,
                    "counter_command": command.counter_command,
                }
            assert command_tbprd is not None
            record(now, action.name, sample_id=sample_id, adc_code=codes[0] if len(codes) == 1 else None,
                   feedback_v=feedback, reference_v=ref_v, frequency_command_hz=command_hz,
                   **adc_trace, **command_trace)
            schedule(stamp + write_delay, _Action.PWM_SHADOW_WRITE,
                     _ShadowCommand(sample_id, command_tbprd, command_hz, command_trace))
        elif action == _Action.PWM_SHADOW_WRITE:
            assert isinstance(value, _ShadowCommand)
            shadow = value.tbprd
            shadow_writer = value.sample_id
            record(now, action.name, sample_id=shadow_writer, frequency_command_hz=value.frequency_hz, **value.trace)
        elif action == _Action.LOAD_STEP:
            load_ohm = float(value)
            record(now, action.name)
            plant.set_load(load_ohm)
        elif action == _Action.REFERENCE_STEP:
            ref_v = float(value)
            record(now, action.name, reference_v=ref_v)
        record_rectifier_events()

    plant.advance_to(float(end))
    record_rectifier_events()
    return FrequencyLoopResult(plant, tuple(events), reference, load, controller, modulator, soft_start, adc, bridge_gain)


def _export_switching_windows(result: FrequencyLoopResult, output: Path, duration_s: float) -> None:
    off_on = [event for event in result.events if event.kind in ("PWM_EDGE", "GATE_ON")]
    gate_times = np.array([event.time_s for event in off_on])
    gate_values = np.array([(event.bridge_v, event.gate_hi_on, event.gate_lo_on) for event in off_on])
    zero_times = np.array([event.time_s for event in result.events if event.kind == "PWM_LOAD"])
    first_step, second_step = (time_s for time_s, _ in result.load.events())
    windows = (("rated", first_step - 1e-3), ("light", second_step - 0.5e-3),
               ("reloaded", duration_s - 2e-3))
    with (output / "switching_windows.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("window", "time_s", "ir_a", "vcr_v", "im_a", "vo_v", "bridge_v",
                         "rectifier_state", "gate_hi_on", "gate_lo_on"))
        for name, near in windows:
            start_index = int(np.searchsorted(zero_times, near))
            start, stop = zero_times[start_index], zero_times[start_index + 5]
            transitions = gate_times[(gate_times >= start) & (gate_times <= stop)]
            times = np.union1d(np.linspace(start, stop, math.ceil((stop - start) / 20e-9) + 1), transitions)
            states, modes, _ = result.plant.sample(times)
            gates = gate_values[np.searchsorted(gate_times, times, side="right") - 1]
            writer.writerows((name, time_s, *state, bridge, mode, high, low)
                             for time_s, state, mode, (bridge, high, low) in zip(times, states, modes, gates))


def _export(result: FrequencyLoopResult, output: Path, timing: FrequencyLoopTiming) -> dict:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    output.mkdir(parents=True, exist_ok=True)
    times = np.linspace(0.0, timing.duration_s, max(2, round(timing.duration_s * 1e6) + 1))
    states, modes, bridges = result.plant.sample(times)
    refs = np.array([result.reference.value_at(time) for time in times])
    loads = np.array([result.load.value_at(time) for time in times])
    pwm_loads = [event for event in result.events if event.kind == "PWM_LOAD"]
    commands = [event for event in result.events if event.kind == "PWM_SHADOW_WRITE"]
    load_times = np.array([event.time_s for event in pwm_loads])
    active_frequencies = np.array([event.active_frequency_hz for event in pwm_loads])
    active_counters = np.array([event.active_tbprd for event in pwm_loads])
    active_index = np.searchsorted(load_times, times, side="right") - 1
    legacy_format = result.adc is None and isinstance(result.modulator, LLCFMConfig)
    event_fields = fields(LoopEvent)
    if legacy_format:
        event_fields = event_fields[:next(index for index, field in enumerate(event_fields)
                                         if field.name == "soc_index")]
    with (output / "events.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow([field.name for field in event_fields])
        for event in result.events:
            writer.writerow(astuple(event)[:len(event_fields)])
    np.savetxt(output / "waveforms.csv", np.column_stack((
        times, states, refs, loads, bridges, modes, active_frequencies[active_index],
        active_counters[active_index], bridges > 0, bridges < 0,
    )), delimiter=",", comments="", header=(
        "time_s,ir_a,vcr_v,im_a,vo_v,reference_v,load_ohm,bridge_v,rectifier_state,frequency_hz,"
        "active_tbprd,gate_hi_on,gate_lo_on"
    ))

    counter_mode = result.soft_start is not None
    if not counter_mode:
        fig = Figure(figsize=(10, 8), layout="constrained")
        FigureCanvasAgg(fig)
        ax = fig.subplots(4, 1, sharex=True)
        time_ms = times * 1e3
        ax[0].plot(time_ms, states[:, 3], label="Vo", color="#14679e")
        ax[0].plot(time_ms, refs, "--", label="Reference", color="#ab4c34")
        ax[0].set_ylabel("Output (V)")
        disturbances = result.reference.events() + result.load.events()
        if disturbances:
            step_times = [time_s for time_s, _ in disturbances]
            window = (times >= min(step_times) - 1e-3) & (times <= max(step_times) + 6e-3)
            if np.count_nonzero(window) > 1:
                zoom = ax[0].inset_axes([0.54, 0.12, 0.38, 0.55])
                zoom.plot(time_ms[window], states[window, 3], color="#14679e", linewidth=0.9)
                zoom.plot(time_ms[window], refs[window], "--", color="#ab4c34", linewidth=0.8)
                for step_time in step_times:
                    zoom.axvline(step_time * 1e3, color="#65778a", linewidth=0.7, alpha=0.6)
                zoom.tick_params(labelsize=8)
                zoom.grid(alpha=0.2)
        ax[1].plot(time_ms, states[:, 0], label="Ir", color="#14679e", linewidth=0.7)
        ax[1].plot(time_ms, states[:, 2], label="Im", color="#408363", linewidth=0.7)
        ax[1].set_ylabel("Current (A)")
        ax[2].plot(time_ms, states[:, 1], color="#7d5786", linewidth=0.7)
        ax[2].set_ylabel("VCr (V)")
        ax[3].step(load_times * 1e3, active_frequencies / 1e3, where="post", label="Applied frequency")
        ax[3].plot([event.time_s * 1e3 for event in commands],
                   [event.frequency_command_hz / 1e3 for event in commands], "--", label="Command", linewidth=0.7)
        ax[3].set_ylabel("Frequency (kHz)")
        ax[-1].set_xlabel("Time (ms)")
        for axes in ax:
            axes.grid(alpha=0.25)
        ax[0].legend(loc="lower left")
        for axes in (ax[1], ax[3]):
            axes.legend(loc="best")
        fig.savefig(output / "waveforms.png", dpi=150)

    tail = times >= timing.duration_s - min(1e-3, timing.duration_s / 10)
    steady_v = float(np.mean(states[tail, 3]))
    timing_summary = asdict(timing)
    if legacy_format and timing.pwm_write_delay_s == 0:
        timing_summary.pop("pwm_write_delay_s")
    if result.adc is not None:
        timing_summary.pop("adc_span_v")
    summary = {
        "timing": timing_summary,
        "reference": asdict(result.reference),
        "load": asdict(result.load),
        "plant": asdict(result.plant.parameters),
        "controller": asdict(result.controller),
        "modulator": {name: value for name, value in asdict(result.modulator).items()
                      if name != "kfm_hz_per_unit"},
        "events": len(result.events),
        "active_frequency_hz": [float(active_frequencies.min()), float(active_frequencies.max())],
        "pwm_count_s": 1 / result.modulator.tbclk_hz,
        "active_tbprd": [int(active_counters.min()), int(active_counters.max())],
        "peak_vo_v": float(states[:, 3].max()),
        "final_mean_vo_v": steady_v,
        "final_mean_error_v": float(refs[-1] - steady_v),
        "final_vo_ripple_vpp": float(np.ptp(states[tail, 3])),
    }
    if result.adc is not None:
        summary["adc"] = {
            **asdict(result.adc),
            "sense_model": "static_gain_at_aperture_centers",
            "filter_initialization": "first_batch_mean",
        }
    if result.bridge_gain != 0.5:
        summary["bridge_gain"] = result.bridge_gain
    if result.soft_start is not None:
        ceiling = float(np.float32(result.soft_start.ceiling))
        soft_indices = [i for i, event in enumerate(commands) if event.control_owner == "SOFT_START"]
        last_soft = soft_indices[-1] if soft_indices else -1
        handover = commands[last_soft + 1] if last_soft + 1 < len(commands) else None
        summary["soft_start"] = {
            **asdict(result.soft_start),
            "voltage_owner_since_s": handover.time_s if handover else None,
            "ceiling_first_seen_in_isr_s": next((e.time_s for e in commands if e.soft_start_u == ceiling), None),
        }
    load_steps = result.load.events()
    if load_steps:
        vo = states[:, 3]
        before = (times >= load_steps[0][0] - 0.5e-3) & (times < load_steps[0][0])
        summary["pre_first_load_step_mean_vo_v"] = float(np.mean(vo[before])) if before.any() else None
        summary["load_transitions"] = []
        for index, (step_s, resistance) in enumerate(load_steps):
            stop_s = load_steps[index + 1][0] if index + 1 < len(load_steps) else timing.duration_s
            interval = (times >= step_s) & (times < stop_s)
            if interval.any():
                summary["load_transitions"].append({
                    "time_s": step_s, "load_ohm": resistance,
                    "vo_min_v": float(np.min(vo[interval])), "vo_max_v": float(np.max(vo[interval])),
                })
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=("vref", "load", "both", "startup-load"), default="both")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.case == "startup-load":
        timing = FrequencyLoopTiming(duration_s=0.025, deadtime_s=300e-9)
        load = ResistanceProfile(2.4, ((0.010, 24.0), (0.015, 2.4)))
        result = run_frequency_loop(StepProfile(27.0), load, timing=timing,
                                    modulator=COUNTER_PWM, soft_start=CounterSoftStart())
        target = args.output / args.case
        summary = _export(result, target, timing)
        _export_switching_windows(result, target, timing.duration_s)
        from .llc_pwl_plots import write_startup_figures

        write_startup_figures(target)
        print(f"{args.case}: {summary['events']} events, final mean Vo = {summary['final_mean_vo_v']:.4f} V")
        return
    cases = {
        "vref": (StepProfile(27.0, 0.015, 28.0), StepProfile(2.4)),
        "load": (StepProfile(27.0), StepProfile(2.4, 0.015, 1.6)),
    }
    timing = FrequencyLoopTiming()
    for name in cases if args.case == "both" else (args.case,):
        reference, load = cases[name]
        result = run_frequency_loop(reference, load, timing=timing)
        summary = _export(result, args.output / name, timing)
        print(f"{name}: {summary['events']} events, final mean Vo = {summary['final_mean_vo_v']:.4f} V")


if __name__ == "__main__":
    main()
