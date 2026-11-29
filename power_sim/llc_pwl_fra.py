"""Measure the frequency-to-output response of the event-driven LLC plant."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import pairwise

import numpy as np
from scipy.optimize import brentq, root

from llc_design.dynamics.complementarity import RectifierState

from .llc_pwl import LLCParameters, LLCPWLPlant

_NODES, _WEIGHTS = np.polynomial.legendre.leggauss(8)
_NODES = (_NODES + 1.0) / 2.0
_WEIGHTS = _WEIGHTS / 2.0
_MAX_SWITCHING_FRACTION = 0.2
_BATCH_CYCLES = 256


@dataclass(frozen=True)
class PWLSweepResult:
    operating_frequency_hz: float
    operating_output_v: float
    frequency_hz: np.ndarray
    response_v_per_hz: np.ndarray
    operating_initial_state: tuple[float, ...]
    operating_initial_mode: RectifierState
    injection_amplitude_hz: np.ndarray


@dataclass(frozen=True)
class _OperatingPoint:
    frequency_hz: float
    output_v: float
    state: np.ndarray
    mode: RectifierState


@dataclass(frozen=True)
class _Drive:
    parameters: LLCParameters
    peak_v: float
    deadtime_s: float

    def plant(self, state: Iterable[float], mode: RectifierState) -> LLCPWLPlant:
        return LLCPWLPlant(self.parameters, initial_state=state, initial_mode=mode)

    def cycle(self, plant: LLCPWLPlant, start: float, frequency: float) -> float:
        half_period = 0.5 / frequency
        middle, stop = start + half_period, start + 2.0 * half_period
        for edge, end, voltage in ((start, middle, self.peak_v), (middle, stop, -self.peak_v)):
            if self.deadtime_s:
                plant.set_bridge(0.0)
                plant.advance_to(edge + self.deadtime_s)
            plant.set_bridge(voltage)
            plant.advance_to(end)
        return stop

    def cycle_means(self, plant: LLCPWLPlant, left: np.ndarray, right: np.ndarray) -> np.ndarray:
        half = left + (right - left) / 2.0
        events = np.array([event.time_s for event in plant.rectifier_events])
        edges = np.unique(np.concatenate((left, right, half, left + self.deadtime_s,
                                          half + self.deadtime_s, events)))
        edges = edges[(edges >= left[0]) & (edges <= right[-1])]
        width = np.diff(edges)
        times = edges[:-1, None] + width[:, None] * _NODES
        voltage = plant.sample(times.ravel())[0][:, 3].reshape(times.shape)
        areas = width * (voltage @ _WEIGHTS)
        index = np.searchsorted(right, edges[:-1], side="right")
        return np.bincount(index, weights=areas, minlength=len(left)) / (right - left)


def _periodic_point(drive: _Drive, frequency: float, seed: _OperatingPoint) -> _OperatingPoint:
    p = drive.parameters
    v_scale = max(seed.output_v, 1.0)
    i_scale = max(drive.peak_v * np.sqrt(p.cr_f / p.lr_h), 1.0)
    state_scale = np.array([i_scale, drive.peak_v, i_scale, v_scale])
    state, mode = seed.state, seed.mode

    for block in (12, 36, 120, 360, 720):
        plant = drive.plant(state, mode)
        time = 0.0
        for _ in range(block):
            state, mode = plant.state, plant.mode
            begin = time
            time = drive.cycle(plant, time, frequency)
            residual = np.max(np.abs(plant.state - state) / state_scale)
            if plant.mode == mode and residual <= 2e-10:
                output = drive.cycle_means(plant, np.array([begin]), np.array([time]))[0]
                return _OperatingPoint(frequency, float(output), state, mode)
        state, mode = plant.state, plant.mode

        # Remove the slow output-capacitor transient with a periodic shooting solve.
        indices = [0, 1, 3] if mode == RectifierState.OPEN else [0, 1, 2, 3]
        scale = state_scale[indices]

        def state_from(vector: np.ndarray, scale=scale, mode=mode) -> np.ndarray:
            scaled = vector * scale
            return scaled[[0, 1, 0, 2]] if mode == RectifierState.OPEN else scaled

        def state_error(vector: np.ndarray, mode=mode, indices=indices, scale=scale) -> np.ndarray:
            test = drive.plant(state_from(vector), mode)
            drive.cycle(test, 0.0, frequency)
            return test.state[indices] / scale - vector

        try:
            solution = root(state_error, state[indices] / scale, options={"maxfev": 32})
            candidate = state_from(solution.x)
            check = drive.plant(candidate, mode)
            end = drive.cycle(check, 0.0, frequency)
            error = np.max(np.abs(check.state - candidate) / state_scale)
            if check.mode == mode and error <= 2e-10:
                output = drive.cycle_means(check, np.array([0.0]), np.array([end]))[0]
                return _OperatingPoint(frequency, float(output), candidate, mode)
        except (ValueError, RuntimeError):
            pass

    raise ValueError(f"PWL steady-state orbit did not converge at {frequency:.6g} Hz")


def _find_operating_point(
    drive: _Drive, nominal: float, lower: float, upper: float, target: float,
) -> _OperatingPoint:
    cache: dict[float, _OperatingPoint] = {}
    failures: dict[float, str] = {}
    initial = _OperatingPoint(nominal, target, np.array([0.0, 0.0, 0.0, target]), RectifierState.OPEN)
    voltage_tol = max(target * 1e-6, 1e-6)

    def calculate(frequency: float) -> _OperatingPoint:
        if frequency in failures:
            raise ValueError(failures[frequency])
        if frequency not in cache:
            nearby = min(cache.values(), default=initial,
                         key=lambda point: abs(point.frequency_hz - frequency))
            try:
                cache[frequency] = _periodic_point(drive, frequency, nearby)
            except (ValueError, RuntimeError) as exc:
                failures[frequency] = str(exc)
                raise ValueError(str(exc)) from exc
        return cache[frequency]

    def error(frequency: float) -> float:
        return calculate(frequency).output_v - target

    def descending(frequency: float) -> bool:
        step = max(frequency * 0.001, 0.1)
        left, right = max(lower, frequency - step), min(upper, frequency + step)
        try:
            center = calculate(frequency).output_v
            return (left == frequency or calculate(left).output_v > center + voltage_tol * 0.05) and (
                right == frequency or calculate(right).output_v < center - voltage_tol * 0.05
            )
        except ValueError:
            return False

    distances = np.geomspace(0.02, 1.0, 8) * nominal
    candidates = np.unique(np.clip(np.r_[nominal, nominal - distances, nominal + distances,
                                         lower, upper], lower, upper))
    tried_brackets = set()
    for trial_grid in (candidates, np.linspace(lower, upper, 25)):
        for frequency in sorted(trial_grid, key=lambda f: abs(f - nominal)):
            try:
                difference = error(frequency)
            except ValueError:
                continue
            if abs(difference) <= voltage_tol and descending(frequency):
                return calculate(frequency)

            ordered = sorted(cache)
            brackets = ((a, b) for a, b in pairwise(ordered) if error(a) > 0 > error(b))
            for a, b in sorted(brackets, key=lambda pair: max(abs(f - nominal) for f in pair)):
                if (a, b) in tried_brackets:
                    continue
                tried_brackets.add((a, b))
                try:
                    crossing = brentq(error, a, b, xtol=1e-4)
                except ValueError:
                    continue
                if abs(error(crossing)) <= voltage_tol and descending(crossing):
                    return calculate(crossing)

    if cache:
        outputs = [point.output_v for point in cache.values()]
        detail = f"steady-state samples span {min(outputs):.5g}–{max(outputs):.5g} V"
    else:
        detail = next(iter(failures.values()))
    raise ValueError(f"No descending PWL operating point for {target:.6g} V in "
                     f"{lower:.6g}–{upper:.6g} Hz ({detail})")


@dataclass(frozen=True)
class _Capture:
    output_phasor: complex
    input_phasor: complex
    harmonic_ratio: float
    residual_ratio: float


def _capture_tone(
    drive: _Drive, orbit: _OperatingPoint, tone: float, amplitude: float,
    settle_periods: int, measure_periods: int,
) -> tuple[_Capture, _Capture]:
    state, mode = orbit.state, orbit.mode
    elapsed = 0.0
    omega = 2.0 * np.pi * tone
    begin = settle_periods / tone
    split = (settle_periods + measure_periods) / tone
    stop = (settle_periods + 2 * measure_periods) / tone
    times: list[np.ndarray] = []
    means: list[np.ndarray] = []
    widths: list[np.ndarray] = []
    input_integral = np.zeros(2, dtype=complex)
    while elapsed < stop:
        plant = drive.plant(state, mode)
        intervals = []
        local = 0.0
        for _ in range(_BATCH_CYCLES):
            start = elapsed + local
            delta = amplitude * np.sin(omega * start)
            end = drive.cycle(plant, local, orbit.frequency_hz + delta)
            intervals.append((local, end, delta))
            local = end
            if elapsed + end >= stop:
                break
        left, right, deltas = np.asarray(intervals).T
        keep = (elapsed + left >= begin) & (elapsed + right <= stop)
        if np.any(keep):
            times.append(elapsed + (left[keep] + right[keep]) / 2.0)
            means.append(drive.cycle_means(plant, left[keep], right[keep]) - orbit.output_v)
            widths.append(right[keep] - left[keep])
        for i, (window_left, window_right) in enumerate(((begin, split), (split, stop))):
            a = np.maximum(elapsed + left, window_left)
            b = np.minimum(elapsed + right, window_right)
            overlap = b > a
            a, b = a[overlap], b[overlap]
            weighted_phase = (np.exp(-1j * omega * a) - np.exp(-1j * omega * b)) / (1j * omega)
            input_integral[i] += np.dot(deltas[overlap], weighted_phase)
        state, mode = plant.state, plant.mode
        elapsed += local

    times_all = np.concatenate(times)
    means_all = np.concatenate(means)
    weights_all = np.sqrt(np.concatenate(widths))
    captures = []
    for i, keep in enumerate((times_all < split, times_all >= split)):
        phase = omega * times_all[keep]
        basis = np.column_stack((np.ones(len(phase)), np.cos(phase), np.sin(phase),
                                 np.cos(2 * phase), np.sin(2 * phase)))
        weights = weights_all[keep]
        output = means_all[keep]
        coeff, _, rank, _ = np.linalg.lstsq(weights[:, None] * basis, weights * output, rcond=None)
        fundamental = complex(coeff[1], -coeff[2])
        input_phasor = 2.0 * input_integral[i] * tone / measure_periods
        if rank != 5 or abs(fundamental) < 1e-11 * orbit.output_v or abs(input_phasor) < amplitude / 2:
            raise ValueError(f"PWL sweep has insufficient signal at {tone:.6g} Hz")
        residual = np.linalg.norm(weights * (output - basis @ coeff)) / np.linalg.norm(weights)
        captures.append(_Capture(fundamental, complex(input_phasor),
                                 float(np.hypot(coeff[3], coeff[4]) / abs(fundamental)),
                                 float(residual / abs(fundamental))))
    return captures[0], captures[1]


def _measure_tone(drive: _Drive, orbit: _OperatingPoint, tone: float, amplitude: float) -> tuple[complex, float]:
    settling = max(2, int(np.ceil(6 * drive.parameters.co_f * drive.parameters.load_ohm * tone)))
    for _ in range(3):
        for attempt in range(4):
            first, last = _capture_tone(drive, orbit, tone, amplitude, settling * 2**attempt, 2)
            if (abs(first.output_phasor - last.output_phasor) <= 0.005 * abs(last.output_phasor)
                    and max(first.residual_ratio, last.residual_ratio) <= 0.005):
                break
        else:
            raise ValueError(f"PWL sweep response did not settle at {tone:.6g} Hz")
        if max(first.harmonic_ratio, last.harmonic_ratio) <= 0.015:
            return ((first.output_phasor + last.output_phasor) / (first.input_phasor + last.input_phasor),
                    amplitude)
        amplitude *= 0.5
    raise ValueError(f"PWL sweep response at {tone:.6g} Hz exceeded the small-signal distortion limit")


def sweep_frequency_response(
    parameters: LLCParameters, *, bus_v: float, bridge_gain: float, deadtime_s: float,
    target_v: float, nominal_frequency_hz: float, frequency_bounds_hz: tuple[float, float],
    frequencies_hz: Iterable[float],
) -> PWLSweepResult:
    """Find a descending DC point and measure Vo per Hz of held switching-frequency command.

    A sinusoidal frequency command is latched once per switching cycle. Both bridge
    polarities use the same half-period, with zero voltage during each deadtime.
    Each tone starts from the same periodic state. The output is the switching-cycle
    mean at the cycle midpoint, and the input phasor includes the zero-order hold.
    """
    lower, upper = frequency_bounds_hz
    frequencies = np.asarray(tuple(frequencies_hz), dtype=float)
    scalars = (bus_v, bridge_gain, deadtime_s, target_v, nominal_frequency_hz, lower, upper)
    if not np.isfinite(scalars).all() or bus_v <= 0 or target_v <= 0:
        raise ValueError("PWL sweep voltages and frequencies must be finite, and voltages positive")
    if not 0 < lower <= nominal_frequency_hz <= upper or lower == upper:
        raise ValueError("PWL sweep requires positive frequency bounds containing the nominal frequency")
    if bridge_gain not in (0.5, 1.0) or not 0 <= deadtime_s < 0.5 / upper:
        raise ValueError("PWL sweep requires a half- or full-bridge and deadtime below the shortest half-period")
    if (frequencies.ndim != 1 or not len(frequencies) or not np.isfinite(frequencies).all()
            or np.any(frequencies <= 0) or np.any(np.diff(frequencies) <= 0)):
        raise ValueError("PWL sweep tones must be finite, positive and in strictly increasing order")

    drive = _Drive(replace(parameters, vin_v=bus_v), bus_v * bridge_gain, deadtime_s)
    orbit = _find_operating_point(drive, nominal_frequency_hz, lower, upper, target_v)
    amplitude = min(orbit.frequency_hz * 0.00025, (orbit.frequency_hz - lower) / 2,
                    (upper - orbit.frequency_hz) / 2)
    if amplitude < orbit.frequency_hz * 1e-8:
        raise ValueError("PWL operating frequency has insufficient headroom for sine injection")
    max_tone = _MAX_SWITCHING_FRACTION * (orbit.frequency_hz - amplitude)
    if frequencies[-1] > max_tone:
        raise ValueError(f"PWL sweep tones must not exceed {max_tone:.6g} Hz at this operating point")

    captures = [_measure_tone(drive, orbit, tone, amplitude) for tone in frequencies]
    response, amplitudes = zip(*captures)
    return PWLSweepResult(orbit.frequency_hz, orbit.output_v, frequencies, np.asarray(response),
                          tuple(map(float, orbit.state)), orbit.mode, np.asarray(amplitudes))


__all__ = ["PWLSweepResult", "sweep_frequency_response"]
