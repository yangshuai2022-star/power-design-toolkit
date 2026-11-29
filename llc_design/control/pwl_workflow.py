"""Connect the designed LLC tank, switching FRA and timed digital verification."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

import numpy as np
from scipy.signal import freqz

from llc_design.core.spec import LLCDesignSpec
from llc_design.core.tank import design_tank
from llc_design.dynamics.waveforms import (
    WaveformBundle,
    WaveformSignal,
    signal_statistics,
)
from power_control_tools.fra.models import FRAMeasurement, FRASourceFormat
from power_control_tools.models import DigitalTransferFunction
from power_sim.closed_loop import StepProfile
from power_sim.digital_control import ControllerLimitConfig, LLCFMLUTConfig
from power_sim.llc_pwl import LLCParameters
from power_sim.llc_pwl_control import (
    FrequencyLoopResult,
    FrequencyLoopTiming,
    LoopEvent,
    PWLADCConfig,
    run_frequency_loop,
)
from power_sim.llc_pwl_fra import PWLSweepResult, sweep_frequency_response

from .digital_loop import DelayEnvelope, DigitalLoopAnalysis, FMLUTMode, PWMCountMode

_CONTROL_RATE_HZ = 50_000.0
_ADC_REFERENCE_V = 3.3
_ADC_BITS = 12


@dataclass(frozen=True)
class PWLFRAResult:
    measurement: FRAMeasurement
    power_stage: PWLSweepResult
    parameters: LLCParameters
    bridge_gain: float
    deadtime_s: float
    reference_v: float
    adc: PWLADCConfig
    eoc_delay_s: float
    isr_delay_s: float
    pwm_write_delay_s: float
    fm: LLCFMLUTConfig
    limits: ControllerLimitConfig

    @property
    def operating_frequency_hz(self) -> float:
        return self.power_stage.operating_frequency_hz

    @property
    def operating_output_v(self) -> float:
        return self.power_stage.operating_output_v


def _control_rate(rate_hz: float) -> None:
    if not math.isclose(rate_hz, _CONTROL_RATE_HZ, rel_tol=0.0, abs_tol=1e-6):
        raise ValueError("LLC Native PWL 当前使用 50 kHz 数字电压环，返回的 H(z) 必须使用同一采样率。")


def scan_design(
    spec: LLCDesignSpec, loop: DigitalLoopAnalysis, *,
    bus_v: float | None = None, frequency_hz: Iterable[float] | None = None,
) -> PWLFRAResult:
    """Sweep frequency-to-output, then reference the response to PCMD and feedback volts."""
    adc_config = loop.adc_sampling
    _control_rate(1.0 / adc_config.control_sample_time_s)
    _control_rate(1.0 / loop.controller.sample_time_s)
    lut = loop.fm_lut
    if (lut.mode != FMLUTMode.PCMD_TO_TBPRD or lut.count_mode != PWMCountMode.UP_DOWN
            or not math.isclose(lut.timer_clock_hz, 120e6, rel_tol=0.0, abs_tol=1e-6)
            or not np.all(np.diff(lut.values) > 0)):
        raise ValueError("Native PWL 需要 120 MHz、up-down 计数和严格递增的 PCMD→TBPRD 表。")
    # Choose the endpoint counts before the sweep so integer loading stays inside Fmin/Fmax.
    half_clock = lut.timer_clock_hz / 2.0
    min_count = math.ceil(max(lut.value(0.0), half_clock / spec.maximum_frequency_hz))
    max_count = math.floor(min(lut.value(1.0), half_clock / spec.minimum_frequency_hz))
    if max_count <= min_count:
        raise ValueError("当前 LLC 的频率范围与 PWM 整数计数范围没有可用交集。")
    fmin, fmax = half_clock / max_count, half_clock / min_count
    tank = design_tank(spec)
    bus = spec.vbus_nom_v if bus_v is None else float(bus_v)
    parameters = LLCParameters(
        vin_v=bus, lr_h=tank.lr_h, cr_f=tank.cr_f, lm_h=tank.lm_h,
        turns_ratio=spec.electrical_turns_ratio, co_f=spec.output_capacitance_f,
        load_ohm=spec.vout_v**2 / spec.pout_w, series_ohm=spec.resonant_cap_esr_ohm,
        rectifier_drop_v=spec.rectifier_equivalent_drop_v,
    )
    analog = loop.analog_sense
    analog.validate()
    adc = PWLADCConfig(
        sample_offsets_s=tuple(map(float, adc_config.sample_offsets_s)),
        sensor_gain=analog.divider_gain * analog.opamp_gain,
        calibration_gain=analog.effective_calibration_gain,
        previous_weight=adc_config.recursive_previous_weight,
        reference_v=_ADC_REFERENCE_V, bits=_ADC_BITS,
    )
    if spec.vout_v * adc.sensor_gain >= adc.reference_v:
        raise ValueError("额定输出电压经分压后达到 ADC 满量程，无法在线性采样区内整定。")
    tones = (np.geomspace(100.0, min(12_000.0, 0.18 * fmin), 25)
             if frequency_hz is None else np.asarray(tuple(frequency_hz), dtype=float))
    tones = np.asarray(tones, dtype=float)
    if (tones.ndim != 1 or tones.size < 2 or not np.all(np.isfinite(tones))
            or tones[0] <= 0 or np.any(np.diff(tones) <= 0) or tones[-1] >= _CONTROL_RATE_HZ / 2):
        raise ValueError("扫频点必须递增，并位于 0 和 25 kHz 之间。")
    nominal = float(np.clip(loop.small_signal.operating_point.switching_frequency_hz, fmin, fmax))
    power_stage = sweep_frequency_response(
        parameters, bus_v=bus, bridge_gain=spec.bridge_gain, deadtime_s=spec.primary_deadtime_s,
        target_v=spec.vout_v, nominal_frequency_hz=nominal,
        frequency_bounds_hz=(fmin, fmax), frequencies_hz=tones,
    )
    bias = float(np.interp(half_clock / power_stage.operating_frequency_hz, lut.values, lut.pcmd))
    lower, upper = np.interp((min_count, max_count), lut.values, lut.pcmd)
    if loop.controller_config is not None:
        lower = max(lower, loop.controller_config.output_min)
        upper = min(upper, loop.controller_config.output_max)
    if not lower < bias < upper:
        raise ValueError("当前 PCMD 限幅无法覆盖该工作点的双向调节。")
    fm = LLCFMLUTConfig(tuple(map(float, lut.pcmd)), tuple(map(float, lut.values)), bias,
                        tbclk_hz=float(lut.timer_clock_hz))
    limits = ControllerLimitConfig(float(lower - bias), float(upper - bias))
    rate = power_stage.frequency_hz
    # The transient samples the aperture centre. Remove the analytic aperture average here.
    adc_response = adc_config.frequency_response(rate) / np.sinc(rate * adc_config.acquisition_time_s)
    command_timing = loop.command_timing
    nominal_timing = command_timing.frequency_response(
        rate, adc=adc_config, switching_frequency_hz=power_stage.operating_frequency_hz,
        envelope=DelayEnvelope.NOMINAL,
    )
    response = (power_stage.response_v_per_hz * lut.local_gain_hz_per_pu(bias)
                * (adc.sensor_gain * adc.calibration_gain) * adc_response * nominal_timing)
    measurement = FRAMeasurement(
        rate, 20 * np.log10(np.maximum(np.abs(response), np.finfo(float).tiny)),
        np.rad2deg(np.unwrap(np.angle(response))), FRASourceFormat.GENERIC, "LLC-PWL-PCMD-to-feedback",
        metadata={
            "kind": "plant", "input": "PCMD perturbation (pu)", "output": "calibrated feedback (V)",
            "vbus_v": bus, "load_ohm": parameters.load_ohm, "control_rate_hz": _CONTROL_RATE_HZ,
            "pwm_zero_wait": "nominal half switching period (FRA approximation)",
            "nominal_count": half_clock / power_stage.operating_frequency_hz,
            "frequency_min_hz": fmin, "frequency_max_hz": fmax,
        },
    )
    return PWLFRAResult(
        measurement, power_stage, parameters, spec.bridge_gain, spec.primary_deadtime_s, spec.vout_v,
        adc, adc_config.eoc_delay_s, adc_config.eoc_delay_s + command_timing.computation_delay_s,
        command_timing.pwm_update_delay_s, fm, limits,
    )


def simulate_design(
    spec: LLCDesignSpec, loop: DigitalLoopAnalysis, sweep: PWLFRAResult,
    controller: DigitalTransferFunction, *, duration_s: float = 0.020, step_time_s: float = 0.010,
    load_fraction: float = 0.10, reference_step_v: float = 0.0,
) -> FrequencyLoopResult:
    """Run the exact returned coefficients on the captured switching plant and clocks."""
    _control_rate(controller.sample_rate_hz)
    _control_rate(1.0 / loop.adc_sampling.control_sample_time_s)
    if not (math.isfinite(duration_s) and 0.0 < step_time_s < duration_s):
        raise ValueError("阶跃时刻必须位于仿真窗口内。")
    if not (math.isfinite(load_fraction) and load_fraction > 0.0):
        raise ValueError("阶跃后的额定负载比例必须大于零。")
    r = sweep.parameters.load_ohm
    vref = spec.vout_v
    if (not math.isfinite(reference_step_v) or vref + reference_step_v <= 0
            or (vref + reference_step_v) * sweep.adc.sensor_gain >= sweep.adc.reference_v):
        raise ValueError("阶跃后的参考电压必须在正电压与 ADC 量程以内。")
    ref = StepProfile(vref, step_time_s if reference_step_v else None, vref + reference_step_v)
    load = StepProfile(r, step_time_s if load_fraction != 1.0 else None, r / load_fraction)
    timing = FrequencyLoopTiming(
        duration_s=duration_s, eoc_delay_s=sweep.eoc_delay_s, isr_delay_s=sweep.isr_delay_s,
        deadtime_s=sweep.deadtime_s, pwm_write_delay_s=sweep.pwm_write_delay_s,
    )
    return run_frequency_loop(
        ref, load, parameters=sweep.parameters, timing=timing,
        controller=replace(controller.normalized(), sample_rate_hz=_CONTROL_RATE_HZ),
        modulator=sweep.fm, adc=sweep.adc, bridge_gain=sweep.bridge_gain,
        initial_state=sweep.power_stage.operating_initial_state,
        initial_mode=sweep.power_stage.operating_initial_mode, controller_limits=sweep.limits,
    )


def workflow_waveforms(result: FrequencyLoopResult) -> WaveformBundle:
    duration = result.plant.time_s
    loads = [row for row in result.events if row.kind == "PWM_LOAD"]
    fsw = float(np.median([row.active_frequency_hz for row in loads]))
    count = min(50_000, max(2, math.ceil(duration * fsw * 30) + 1))
    t = np.linspace(0.0, duration, count)
    x, mode, bridge = result.plant.sample(t)
    samples_per_period = max(4, round((count - 1) / duration / fsw))

    def held(rows, attr, initial=None):
        indices = np.searchsorted([event.time_s for event in rows], t, side="right") - 1
        values = np.asarray([getattr(event, attr) for event in rows], dtype=float)
        values = values[np.maximum(0, indices)]
        if initial is not None:
            values[indices < 0] = initial
        return values

    isr = [row for row in result.events if row.kind == "ISR"]
    adc = [row for row in result.events if row.kind == "ADC_SAMPLE"]
    reference = np.full_like(t, result.reference.initial)
    for change_time, value in result.reference.events():
        reference[t >= change_time] = value
    data = [
        ("v_output", "输出电压", "V", x[:, 3], "output"),
        ("v_reference", "参考电压", "V", reference, "output"),
        ("i_resonant", "谐振电流 Ir", "A", x[:, 0], "tank"),
        ("i_magnetizing", "励磁电流 Im", "A", x[:, 2], "tank"),
        ("v_cr", "中心化谐振电容电压", "V", x[:, 1], "tank"),
        ("i_rectified", "整流电流", "A",
         np.maximum(0, mode.astype(float) * result.plant.parameters.turns_ratio * (x[:, 0] - x[:, 2])), "tank"),
        ("v_bridge", "等效桥压", "V", bridge, "bridge"),
        ("gate_hi", "正向驱动命令", "", held(result.events, "gate_hi_on"), "bridge"),
        ("gate_lo", "负向驱动命令", "", held(result.events, "gate_lo_on"), "bridge"),
        ("frequency", "实际开关频率", "Hz", held(loads, "active_frequency_hz"), "control"),
        ("tbprd", "实际装载 TBPRD", "count", held(loads, "active_tbprd"), "control"),
        ("load_current", "负载电流", "A", x[:, 3] / held(result.events, "load_ohm"), "output"),
    ]
    if isr:
        data.extend([
            ("v_feedback", "采样反馈", "V", held(isr, "feedback_v", 0.0), "output"),
            ("pcmd", "PCMD", "pu", held(isr, "pcmd", result.modulator.command_bias_pu), "control"),
        ])
    if adc:
        data.append(("adc_code", "ADC 原始码", "code", held(adc, "adc_code", 0), "control"))
    signals = {
        key: WaveformSignal(key, label, unit, values, signal_statistics(
            values, samples_per_period=samples_per_period, switching_frequency_hz=fsw), group)
        for key, label, unit, values, group in data
    }
    return WaveformBundle(t, fsw, "LLC Native PWL", signals, warnings=(
        "理想死区桥压和门极命令。未建模器件 VDS、Coss、SR 寄生与输出电容 ESR。",
    ))


def export_workflow(
    sweep: PWLFRAResult, result: FrequencyLoopResult | None, directory: str | Path,
) -> dict[str, Path]:
    output = Path(directory)
    output.mkdir(parents=True, exist_ok=True)
    frequencies = sweep.measurement.frequency_hz
    plant = sweep.measurement.complex_response()
    paths: dict[str, Path] = {}

    def write_response(key: str, values: np.ndarray) -> None:
        path = output / f"{key}.csv"
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(("Frequency (Hz)", "Gain (dB)", "Phase (deg)"))
            writer.writerows(zip(frequencies, 20 * np.log10(np.maximum(np.abs(values), np.finfo(float).tiny)),
                                 np.rad2deg(np.unwrap(np.angle(values))), strict=True))
        paths[key] = path

    write_response("llc_pwl_frequency_to_vo", sweep.power_stage.response_v_per_hz)
    write_response("llc_pwl_plant_for_fra", plant)
    if result is not None:
        fs = result.controller.sample_rate_hz
        _, controller = freqz(result.controller.b, result.controller.a, worN=frequencies, fs=fs)
        write_response("llc_pwl_loop_nominal", plant * controller)
        events = output / "llc_pwl_events.csv"
        columns = [field.name for field in fields(LoopEvent)]
        with events.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows([getattr(event, key) for key in columns] for event in result.events)
        paths["events"] = events
        waveforms = workflow_waveforms(result)
        paths["waveforms"] = output / "llc_pwl_waveforms.csv"
        paths["statistics"] = output / "llc_pwl_waveform_statistics.csv"
        waveforms.to_dataframe().to_csv(paths["waveforms"], index=False)
        waveforms.statistics_dataframe().to_csv(paths["statistics"], index=False)
    metadata = output / "llc_pwl_run.json"
    metadata.write_text(json.dumps({
        "fra": sweep.measurement.metadata,
        "operating_frequency_hz": sweep.operating_frequency_hz,
        "operating_output_v": sweep.operating_output_v,
        "operating_initial_state": sweep.power_stage.operating_initial_state,
        "operating_initial_mode": sweep.power_stage.operating_initial_mode.name,
        "injection_amplitude_hz": sweep.power_stage.injection_amplitude_hz.tolist(),
        "plant": asdict(sweep.parameters), "bridge_gain": sweep.bridge_gain, "deadtime_s": sweep.deadtime_s,
        "adc": asdict(sweep.adc), "eoc_delay_s": sweep.eoc_delay_s, "isr_delay_s": sweep.isr_delay_s,
        "pwm_write_delay_s": sweep.pwm_write_delay_s, "pwm": asdict(sweep.fm),
        "controller_limits": asdict(sweep.limits),
        "controller_b": None if result is None else result.controller.b,
        "controller_a": None if result is None else result.controller.a,
        "scenario": None if result is None else {
            "duration_s": result.plant.time_s, "reference": asdict(result.reference), "load": asdict(result.load),
        },
        "nominal_loop": "PWL-measured plant multiplied by exact H(z), including nominal linear timing",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    paths["metadata"] = metadata
    return paths
