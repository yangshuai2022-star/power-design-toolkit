"""Run the 90 kHz half-bridge LLC open-loop benchmark against directed DOP853."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from .llc_pwl import LLCParameters, LLCPWLPlant


FS_HZ = 90_000.0
ADC_SPAN_V = 40.0
ADC_LEVELS = 4096
MAX_STEP_S = 62.5e-9
EVENT_ATOL_S = 1e-12
STATE_ATOL = np.array([1e-4, 1e-3, 1e-4, 1e-4])
STATE_NAMES = ("ir_a", "vcr_ac_v", "im_a", "vo_v")
EVENT_PRIORITY = {"PWM_EDGE": 0, "RECTIFIER": 1, "ADC_SAMPLE": 2, "ADC_EOC": 3, "ISR": 4}


@dataclass(frozen=True)
class _Event:
    time_s: float
    kind: str
    detail: str
    value: float | None = None
    adc_code: int | None = None


@dataclass(frozen=True)
class _Trace:
    events: list[_Event]
    times: np.ndarray
    states: np.ndarray
    modes: np.ndarray
    bridges: np.ndarray
    elapsed_s: float


def _run_backend(params: LLCParameters, backend: str, cycles: int) -> _Trace:
    start = perf_counter()
    plant = LLCPWLPlant(params, backend=backend, max_step_s=MAX_STEP_S)
    period = 1.0 / FS_HZ
    end_s = cycles * period
    events: list[_Event] = []

    for edge in range(2 * cycles):
        time_s = edge * period / 2
        bridge_v = (-1 if edge % 2 else 1) * params.vin_v / 2
        plant.advance_to(time_s)
        plant.set_bridge(bridge_v)
        events.append(_Event(time_s, "PWM_EDGE", "bridge_v", bridge_v))
    plant.advance_to(end_s)
    events.extend(_Event(event.time_s, "RECTIFIER", (
        f"{event.old_mode.name}->{event.new_mode.name}|{event.reason}"
    )) for event in plant.rectifier_events)

    sample_times = (np.arange(cycles) + 0.70) * period
    sample_states, _, _ = plant.sample(sample_times)
    for index, (stamp, state) in enumerate(zip(sample_times, sample_states)):
        time_s, vo = float(stamp), float(state[3])
        code = min(ADC_LEVELS - 1, max(0, int(np.floor(vo * ADC_LEVELS / ADC_SPAN_V))))
        detail = f"sample_{index}"
        events.extend((
            _Event(time_s, "ADC_SAMPLE", detail, vo, code),
            _Event(time_s + 0.22e-6, "ADC_EOC", detail, adc_code=code),
            _Event(time_s + 0.30e-6, "ISR", detail, adc_code=code),
        ))
    events.sort(key=lambda event: (event.time_s, EVENT_PRIORITY[event.kind]))
    times = np.linspace(0.0, end_s, int(np.ceil(end_s / 0.10e-6)) + 1)
    states, modes, bridges = plant.sample(times)
    return _Trace(events, times, states, modes, bridges, perf_counter() - start)


def _near_edge_pair(events: list[_Event]) -> dict:
    index = next(
        i for i, event in enumerate(events)
        if event.kind == "PWM_EDGE" and abs(event.time_s - 672.222222222e-6) < 1e-12
    )
    pwm, natural = events[index:index + 2]
    delta_ns = (natural.time_s - pwm.time_s) * 1e9
    if (natural.kind != "RECTIFIER" or not natural.detail.endswith("|negative_clamp")
            or not 0.09 <= delta_ns <= 0.11):
        raise AssertionError(f"missing natural commutation ~0.101 ns after PWM edge: {pwm}, {natural}")
    return {
        "pwm_time_us": pwm.time_s * 1e6,
        "rectifier_time_us": natural.time_s * 1e6,
        "delta_ns": delta_ns,
    }


def _validate(pwl: _Trace, reference: _Trace, cycles: int) -> dict:
    expected = {"PWM_EDGE": 2 * cycles, "ADC_SAMPLE": cycles, "ADC_EOC": cycles, "ISR": cycles}
    if cycles == 450:
        expected["RECTIFIER"] = 1710
    counts = Counter(event.kind for event in pwl.events)
    if any(counts[kind] != count for kind, count in expected.items()):
        raise AssertionError(f"event counts failed: {dict(counts)}")
    if len(pwl.events) != len(reference.events):
        raise AssertionError(f"different event totals: {len(pwl.events)} vs {len(reference.events)}")
    for index, (a, b) in enumerate(zip(pwl.events, reference.events)):
        if (a.kind, a.detail, a.adc_code) != (b.kind, b.detail, b.adc_code):
            raise AssertionError(f"event type, order or ADC mismatch at {index}: {a} vs {b}")

    max_event_error_s = max(abs(a.time_s - b.time_s) for a, b in zip(pwl.events, reference.events))
    state_delta = np.max(np.abs(pwl.states - reference.states), axis=0)
    if max_event_error_s > EVENT_ATOL_S or np.any(state_delta > STATE_ATOL):
        raise AssertionError(f"event/state tolerance failed: {max_event_error_s} s, {state_delta}")
    near_pair = None
    if cycles >= 61:
        near_pair = {"pwl": _near_edge_pair(pwl.events), "dop853": _near_edge_pair(reference.events)}
    return {
        "event_count": len(pwl.events),
        "event_counts_by_kind": dict(counts),
        "max_event_time_error_ns": max_event_error_s * 1e9,
        "waveform_max_abs_error": dict(zip(STATE_NAMES, state_delta.tolist())),
        "event_time_tolerance_s": EVENT_ATOL_S,
        "waveform_abs_tolerance": dict(zip(STATE_NAMES, STATE_ATOL.tolist())),
        "all_adc_codes_equal": True,
        "near_edge_pair": near_pair,
    }


def _export(output: Path, pwl: _Trace, reference: _Trace) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    with (output / "events.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(("index", "kind", "detail", "pwl_time_us", "reference_time_us",
                         "pwl_minus_reference_ns", "pwl_value", "reference_value",
                         "pwl_adc_code", "reference_adc_code"))
        for index, (a, b) in enumerate(zip(pwl.events, reference.events)):
            writer.writerow((index, a.kind, a.detail, a.time_s * 1e6, b.time_s * 1e6,
                             (a.time_s - b.time_s) * 1e9, a.value, b.value, a.adc_code, b.adc_code))
    np.savetxt(output / "waveforms.csv", np.column_stack((
        pwl.times * 1e6, pwl.states, reference.states, pwl.modes, pwl.bridges,
    )), delimiter=",", comments="", header=",".join((
        "time_us", *STATE_NAMES, *(f"ref_{name}" for name in STATE_NAMES), "rectifier_mode", "bridge_v",
    )))
    fig = Figure(figsize=(10, 8), layout="constrained")
    FigureCanvasAgg(fig)
    axes = fig.subplots(4, 1, sharex=True)
    for index, (axis, label) in enumerate(zip(axes, ("Ir (A)", "VCr (V)", "Im (A)", "Vo (V)"))):
        axis.plot(pwl.times * 1e3, pwl.states[:, index], label="PWL", linewidth=0.8)
        axis.plot(reference.times * 1e3, reference.states[:, index], "--", label="DOP853", linewidth=0.6)
        axis.set_ylabel(label)
        axis.grid(alpha=0.25)
    axes[0].legend()
    axes[-1].set_xlabel("Time (ms)")
    fig.savefig(output / "LLC_OpenLoop_Waveforms.png", dpi=150)


def run_benchmark(output: Path, repeats: int = 1, cycles: int = 450) -> dict:
    if repeats < 1 or cycles < 1:
        raise ValueError("repeats and cycles must be positive")
    params = LLCParameters()
    timings: dict[str, list[float]] = {"pwl": [], "dop853": []}
    for _ in range(repeats):
        pwl = _run_backend(params, "pwl", cycles)
        reference = _run_backend(params, "dop853", cycles)
        check = _validate(pwl, reference, cycles)
        timings["pwl"].append(pwl.elapsed_s)
        timings["dop853"].append(reference.elapsed_s)
    output.mkdir(parents=True, exist_ok=True)
    _export(output, pwl, reference)
    tail = pwl.states[pwl.times >= (cycles - 3) / FS_HZ, 3]
    summary = {
        "model": {**asdict(params), "fs_hz": FS_HZ, "cycles": cycles},
        "strict_max_step_s": MAX_STEP_S,
        "adc": {"scale_v": ADC_SPAN_V, "bits": 12, "sample_phase": 0.70,
                "eoc_delay_s": 0.22e-6, "isr_delay_s": 0.30e-6},
        "timings_s": timings,
        "pwl_speedup_vs_dop853": median(timings["dop853"]) / median(timings["pwl"]),
        "validation": check,
        "waveform_characteristics": {
            "max_vo_v": float(np.max(pwl.states[:, 3])),
            "last_three_cycle_mean_v": float(np.mean(tail)),
            "last_three_cycle_ripple_vpp": float(np.ptp(tail)),
        },
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--cycles", type=int, default=450)
    args = parser.parse_args()
    if args.repeats < 1 or args.cycles < 1:
        parser.error("repeats and cycles must be positive")
    summary = run_benchmark(args.output, args.repeats, args.cycles)
    check = summary["validation"]
    print(f"PASS {check['event_count']} events, max event shift {check['max_event_time_error_ns']:.6g} ns")
    print(f"PWL {median(summary['timings_s']['pwl']):.4f}s, "
          f"DOP853 {median(summary['timings_s']['dop853']):.4f}s, "
          f"{summary['pwl_speedup_vs_dop853']:.2f}x")
    print(f"Evidence: {args.output.resolve()}")


if __name__ == "__main__":
    main()
