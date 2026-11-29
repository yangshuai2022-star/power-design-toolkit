"""Event-located switching model for an ideal half-bridge LLC converter."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

import numpy as np
from scipy.integrate import solve_ivp
from scipy.linalg import expm
from scipy.optimize import brentq


from llc_design.dynamics.complementarity import RectifierState


_US = 1e-6
_STATE_SCALE = np.asarray([10.0, 200.0, 10.0, 25.0])
_ROOT_TOL_US = 1e-11
_GUARD_TOL = 2e-11
_CONTACT_ROUNDOFF = 32 * np.finfo(float).eps
_MIN_SEARCH_US = 2e-8
_CURRENT_TOL_A = 2e-8
_CLAMP_TOL_V = 2e-8


@dataclass(frozen=True)
class LLCParameters:
    vin_v: float = 400.0
    lr_h: float = 25e-6
    cr_f: float = 100e-9
    lm_h: float = 125e-6
    turns_ratio: float = 8.0
    co_f: float = 470e-6
    load_ohm: float = 2.4
    series_ohm: float = 0.20
    rectifier_drop_v: float = 0.60

    def __post_init__(self) -> None:
        positive = (
            self.vin_v, self.lr_h, self.cr_f, self.lm_h, self.turns_ratio,
            self.co_f, self.load_ohm, self.rectifier_drop_v,
        )
        if any(not np.isfinite(value) or value <= 0.0 for value in positive):
            raise ValueError("LLC parameters must be finite and positive")
        if not np.isfinite(self.series_ohm) or self.series_ohm < 0.0:
            raise ValueError("series_ohm must be finite and nonnegative")


@dataclass(frozen=True)
class RectifierEvent:
    time_s: float
    old_mode: RectifierState
    new_mode: RectifierState
    reason: str


@dataclass(frozen=True)
class _Segment:
    left_us: float
    right_us: float
    mode: RectifierState
    bridge_v: float
    evaluate: Callable[[np.ndarray], np.ndarray]


@dataclass(frozen=True)
class _AffineMode:
    matrix: np.ndarray
    guards: np.ndarray
    indices: tuple[int, ...]
    eigenbasis: tuple[np.ndarray, np.ndarray, np.ndarray] | None


@dataclass(frozen=True)
class _Root:
    relative_us: float
    index: int


def _physical_rhs(
    p: LLCParameters, load_ohm: float, mode: RectifierState,
    bridge_v: float, state: np.ndarray,
) -> np.ndarray:
    ir, vcr, im, vo = state
    if mode == RectifierState.OPEN:
        di = (bridge_v - vcr - p.series_ohm * ir) / (p.lr_h + p.lm_h)
        return np.asarray([di, ir / p.cr_f, di, -vo / (p.co_f * load_ohm)])
    sign = float(mode)
    vp = sign * p.turns_ratio * (vo + p.rectifier_drop_v)
    irect = sign * p.turns_ratio * (ir - im)
    return np.asarray([
        (bridge_v - vcr - p.series_ohm * ir - vp) / p.lr_h,
        ir / p.cr_f,
        vp / p.lm_h,
        (irect - vo / load_ohm) / p.co_f,
    ])


def _free_primary_voltage(p: LLCParameters, bridge_v: float, state: np.ndarray) -> float:
    ir, vcr, _, _ = state
    return p.lm_h / (p.lr_h + p.lm_h) * (bridge_v - vcr - p.series_ohm * ir)


def _guard_values(
    p: LLCParameters, mode: RectifierState, bridge_v: float, state: np.ndarray,
) -> tuple[float, ...]:
    ir, _, im, vo = state
    if mode != RectifierState.OPEN:
        return (float(mode) * (ir - im) / _STATE_SCALE[0],)
    vp = _free_primary_voltage(p, bridge_v, state)
    limit = p.turns_ratio * (vo + p.rectifier_drop_v)
    return ((limit - vp) / p.vin_v, (limit + vp) / p.vin_v)


def _choose_mode(
    p: LLCParameters, mode: RectifierState, bridge_v: float, state: np.ndarray,
) -> RectifierState:
    if mode != RectifierState.OPEN:
        forward = float(mode) * (state[0] - state[2])
        if forward > _CURRENT_TOL_A:
            return mode
        if forward < -_CURRENT_TOL_A:
            raise RuntimeError("rectifier branch carried reverse current")
    vp = _free_primary_voltage(p, bridge_v, state)
    limit = p.turns_ratio * (state[3] + p.rectifier_drop_v)
    if vp > limit + _CLAMP_TOL_V:
        return RectifierState.CLAMP_POS
    if vp < -limit - _CLAMP_TOL_V:
        return RectifierState.CLAMP_NEG
    return RectifierState.OPEN


def _compile_affine(
    p: LLCParameters, load_ohm: float, mode: RectifierState, bridge_v: float,
) -> _AffineMode:
    resistance = p.series_ohm
    ratio = p.turns_ratio
    drop = ratio * p.rectifier_drop_v
    if mode == RectifierState.OPEN:
        indices = (0, 1, 3)
        total_l = p.lr_h + p.lm_h
        beta = p.lm_h / total_l
        matrix = np.asarray([
            [-resistance / total_l, -1.0 / total_l, 0.0],
            [1.0 / p.cr_f, 0.0, 0.0],
            [0.0, 0.0, -1.0 / (p.co_f * load_ohm)],
        ])
        forcing = np.asarray([bridge_v / total_l, 0.0, 0.0])
        raw_guards = np.asarray([
            [beta * resistance, beta, ratio, drop - beta * bridge_v],
            [-beta * resistance, -beta, ratio, drop + beta * bridge_v],
        ]) / p.vin_v
    else:
        indices = (0, 1, 2, 3)
        signed_ratio = float(mode) * ratio
        matrix = np.asarray([
            [-resistance / p.lr_h, -1.0 / p.lr_h, 0.0, -signed_ratio / p.lr_h],
            [1.0 / p.cr_f, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, signed_ratio / p.lm_h],
            [signed_ratio / p.co_f, 0.0, -signed_ratio / p.co_f, -1.0 / (p.co_f * load_ohm)],
        ])
        forcing = np.asarray([
            (bridge_v - float(mode) * drop) / p.lr_h,
            0.0,
            float(mode) * drop / p.lm_h,
            0.0,
        ])
        raw_guards = np.asarray([[float(mode), 0.0, -float(mode), 0.0, 0.0]]) / _STATE_SCALE[0]
    scale = _STATE_SCALE[list(indices)]
    augmented = np.zeros((len(indices) + 1, len(indices) + 1))
    augmented[:-1, :-1] = matrix * scale[None, :] / scale[:, None] * _US
    augmented[:-1, -1] = forcing / scale * _US
    guards = raw_guards * np.r_[scale, 1.0]
    basis = None
    try:
        values, vectors = np.linalg.eig(augmented)
        if np.linalg.cond(vectors) <= 1e6:
            basis = (values, vectors, np.linalg.inv(vectors))
    except np.linalg.LinAlgError:
        pass
    return _AffineMode(augmented, guards, indices, basis)


def _first_falling_root(
    evaluate: Callable[[float], tuple[float, float, float]],
    span_us: float, second_bound: float, third_bound: float, description: str,
) -> float | None:
    def search(a: float, b: float, left, right) -> float | None:
        va, da, dda = left
        vb, db, ddb = right
        width = b - a
        curvature_change = third_bound * width
        curvature_lower = max(dda, ddb) - curvature_change
        curvature_upper = min(dda, ddb) + curvature_change
        local_second = min(second_bound, min(abs(dda), abs(ddb)) + curvature_change)
        if (min(va, vb) - local_second * width * width / 8.0 > _GUARD_TOL
                or (curvature_upper < 0.0 and min(va, vb) > 0.0)):
            return None
        lower_slope = max(da, db) - local_second * width
        upper_slope = min(da, db) + local_second * width
        if va >= -_GUARD_TOL and (
            lower_slope > _CONTACT_ROUNDOFF
            or (da >= 0.0 and curvature_lower > 0.0)
        ):
            return None
        if (upper_slope < -_CONTACT_ROUNDOFF
                or (da <= 0.0 and curvature_upper < 0.0)
                or (second_bound == 0.0 and da < 0.0)):
            if vb > 0.0:
                return None
            if va <= 0.0:
                if va < -_GUARD_TOL:
                    raise RuntimeError(f"{description} began outside its valid mode")
                return a
            return float(brentq(lambda t: evaluate(t)[0], a, b, xtol=_ROOT_TOL_US))
        if curvature_lower > 0.0 and da <= 0.0 <= db:
            # A certified minimum separates grazing from an excursion into the invalid mode.
            minimum = brentq(lambda t: evaluate(t)[1], a, b, xtol=_ROOT_TOL_US)
            roundoff = _CONTACT_ROUNDOFF * max(1.0, abs(va), abs(vb))
            if evaluate(minimum)[0] >= -roundoff:
                return None
            if va < -_GUARD_TOL:
                raise RuntimeError(f"{description} began outside its valid mode")
            if va <= 0.0:
                return a
            return float(brentq(lambda t: evaluate(t)[0], a, minimum, xtol=_ROOT_TOL_US))
        if second_bound == 0.0 and da == 0.0 and va >= 0.0:
            return None
        if width <= _MIN_SEARCH_US:
            raise RuntimeError(f"{description} has an unresolved near-contact interval")
        middle = (a + b) / 2.0
        center = evaluate(middle)
        root = search(a, middle, left, center)
        return search(middle, b, center, right) if root is None else root

    start = evaluate(0.0)
    if start[0] < -_GUARD_TOL:
        raise RuntimeError(f"{description} has an invalid starting margin")
    return search(0.0, span_us, start, evaluate(span_us))


class LLCPWLPlant:
    """Stateful LLC plant driven by externally scheduled bridge edges."""

    def __init__(
        self,
        parameters: LLCParameters = LLCParameters(),
        *,
        initial_state: Iterable[float] = (0.0, 0.0, 0.0, 0.0),
        initial_mode: RectifierState = RectifierState.OPEN,
        backend: str = "pwl",
        max_step_s: float = 62.5e-9,
    ) -> None:
        state = np.asarray(tuple(initial_state), dtype=float)
        if state.shape != (4,) or not np.isfinite(state).all():
            raise ValueError("initial_state must contain four finite values")
        mode = RectifierState(initial_mode)
        if state[3] < 0.0:
            raise ValueError("The initial output voltage must be nonnegative")
        if mode == RectifierState.OPEN and state[0] != state[2]:
            raise ValueError("The initial open rectifier requires Ir = Im")
        if mode != RectifierState.OPEN and float(mode) * (state[0] - state[2]) < 0.0:
            raise ValueError("The initial clamped rectifier requires nonnegative rectified current")
        if backend not in {"pwl", "dop853"}:
            raise ValueError("backend must be 'pwl' or 'dop853'")
        if not np.isfinite(max_step_s) or max_step_s <= 0.0:
            raise ValueError("max_step_s must be finite and positive")
        self.parameters = parameters
        self.backend = backend
        self.max_step_s = float(max_step_s)
        self._time_us = 0.0
        self._state = state
        self._mode = mode
        self._bridge_v = 0.0
        self._load_ohm = parameters.load_ohm
        self._segments: list[_Segment] = []
        self._cache: dict[tuple[float, RectifierState, float], _AffineMode] = {}
        self.rectifier_events: list[RectifierEvent] = []

    @property
    def time_s(self) -> float:
        return self._time_us * _US

    @property
    def state(self) -> np.ndarray:
        return self._state.copy()

    @property
    def mode(self) -> RectifierState:
        return self._mode

    @property
    def bridge_v(self) -> float:
        return self._bridge_v

    @property
    def load_ohm(self) -> float:
        return self._load_ohm

    def set_bridge(self, bridge_v: float) -> None:
        if not np.isfinite(bridge_v):
            raise ValueError("bridge_v must be finite")
        self._bridge_v = float(bridge_v)
        self._rejudge("PWM")

    def set_load(self, load_ohm: float) -> None:
        if not np.isfinite(load_ohm) or load_ohm <= 0.0:
            raise ValueError("load_ohm must be finite and positive")
        self._load_ohm = float(load_ohm)
        self._rejudge("LOAD")

    def _rejudge(self, reason: str) -> None:
        target = _choose_mode(self.parameters, self._mode, self._bridge_v, self._state)
        self._change_mode(target, reason)

    def _change_mode(self, target: RectifierState, reason: str) -> None:
        if target == self._mode:
            return
        gap = abs(self._state[0] - self._state[2])
        if gap > _CURRENT_TOL_A:
            raise RuntimeError("rectifier commutation occurred with nonzero secondary current")
        state = self._state.copy()
        common = (
            self.parameters.lr_h * state[0] + self.parameters.lm_h * state[2]
        ) / (self.parameters.lr_h + self.parameters.lm_h)
        state[0] = state[2] = common
        old = self._mode
        self._state = state
        self._mode = target
        self.rectifier_events.append(RectifierEvent(self.time_s, old, target, reason))

    def advance_to(self, time_s: float) -> None:
        if not np.isfinite(time_s) or time_s < self.time_s - 1e-15:
            raise ValueError("time_s must be finite and nondecreasing")
        deadline = float(time_s) / _US
        if deadline <= self._time_us + _ROOT_TOL_US:
            self._time_us = max(self._time_us, deadline)
            return
        for _ in range(256):
            stop, evaluate, root = self._advance_segment(deadline)
            if stop > self._time_us:
                self._segments.append(_Segment(
                    self._time_us, stop, self._mode, self._bridge_v, evaluate,
                ))
                self._state = evaluate(np.asarray([stop]))[0]
            self._time_us = stop
            if root is None:
                return
            if self._mode == RectifierState.OPEN:
                target = (RectifierState.CLAMP_POS, RectifierState.CLAMP_NEG)[root.index]
                reason = ("positive_clamp", "negative_clamp")[root.index]
            else:
                old = self._mode
                target = _choose_mode(
                    self.parameters, RectifierState.OPEN, self._bridge_v, self._state,
                )
                if target == old:
                    raise RuntimeError("current-zero event reselected the same rectifier mode")
                reason = "secondary_current_zero"
            self._change_mode(target, reason)
        raise RuntimeError("too many rectifier transitions before the requested deadline")

    def _advance_segment(
        self, deadline_us: float,
    ) -> tuple[float, Callable[[np.ndarray], np.ndarray], _Root | None]:
        if self.backend == "dop853":
            return self._advance_dop853(deadline_us)
        return self._advance_pwl(deadline_us)

    def _advance_pwl(
        self, deadline_us: float,
    ) -> tuple[float, Callable[[np.ndarray], np.ndarray], _Root | None]:
        key = (self._load_ohm, self._mode, self._bridge_v)
        model = self._cache.get(key)
        if model is None:
            model = _compile_affine(
                self.parameters, self._load_ohm, self._mode, self._bridge_v,
            )
            self._cache[key] = model
        indices = list(model.indices)
        scale = _STATE_SCALE[indices]
        initial = np.r_[self._state[indices] / scale, 1.0]
        start_us = self._time_us
        mode = self._mode
        if model.eigenbasis is None:
            return self._advance_expm(deadline_us, model, initial, scale)
        values, vectors, inverse = model.eigenbasis
        coefficients = inverse @ initial
        modal_states = vectors[:-1, :] * coefficients * scale[:, None]
        modal_guards = (model.guards @ vectors) * coefficients

        def evaluate(absolute_us: np.ndarray) -> np.ndarray:
            elapsed = np.atleast_1d(absolute_us) - start_us
            states = (np.exp(elapsed[:, None] * values) @ modal_states.T).real
            if mode == RectifierState.OPEN:
                return states[:, [0, 1, 0, 2]]
            return states

        def guard_with_bounds(index: int, limit: float):
            guard_row = modal_guards[index]
            terms = np.vstack((guard_row, guard_row * values, guard_row * values**2))

            def guard(relative_us: float) -> tuple[float, float, float]:
                return tuple((terms @ np.exp(values * relative_us)).real)

            growth = np.exp(np.maximum(values.real, 0.0) * limit)
            second = float(np.abs(terms[2]) @ growth) * (1.0 + 1e-12)
            third = float(np.abs(terms[2] * values) @ growth) * (1.0 + 1e-12)
            return guard, second, third

        stop, root = self._affine_stop(deadline_us, len(model.guards), guard_with_bounds)
        return stop, evaluate, root

    def _advance_expm(
        self, deadline_us: float, model: _AffineMode, initial: np.ndarray, scale: np.ndarray,
    ) -> tuple[float, Callable[[np.ndarray], np.ndarray], _Root | None]:
        matrix = model.matrix
        start_us = self._time_us
        mode = self._mode
        p = self.parameters
        weights = (p.lr_h + p.lm_h, p.cr_f, p.co_f) if mode == RectifierState.OPEN else (
            p.lr_h, p.cr_f, p.lm_h, p.co_f,
        )
        energy_scale = scale * np.sqrt(weights)
        homogeneous = matrix[:-1, :-1] * energy_scale[:, None] / energy_scale[None, :]
        log_norm = max(0.0, float(np.linalg.eigvalsh((homogeneous + homogeneous.T) / 2.0)[-1]))
        initial_norm = float(np.linalg.norm(energy_scale * initial[:-1]))
        forcing_norm = float(np.linalg.norm(energy_scale * matrix[:-1, -1]))

        def propagate(elapsed_us: float) -> np.ndarray:
            return expm(matrix * elapsed_us) @ initial

        def evaluate(absolute_us: np.ndarray) -> np.ndarray:
            states = np.stack([propagate(t - start_us)[:-1] for t in np.atleast_1d(absolute_us)]) * scale
            return states[:, [0, 1, 0, 2]] if mode == RectifierState.OPEN else states

        def guard_with_bounds(index: int, limit: float):
            value_row = model.guards[index]
            first_row = value_row @ matrix
            second_row = first_row @ matrix
            rows = np.stack((value_row, first_row, second_row))
            # The energy-scaled logarithmic norm bounds the affine trajectory throughout the search.
            state_bound = np.exp(log_norm * limit) * (initial_norm + limit * forcing_norm)

            def derivative_bound(row: np.ndarray) -> float:
                return float((np.linalg.norm(row[:-1] / energy_scale) * state_bound
                              + abs(row[-1])) * (1.0 + 1e-12))

            def guard(relative_us: float) -> tuple[float, float, float]:
                return tuple(rows @ propagate(relative_us))

            return guard, derivative_bound(second_row), derivative_bound(second_row @ matrix)

        stop, root = self._affine_stop(deadline_us, len(model.guards), guard_with_bounds)
        return stop, evaluate, root

    def _affine_stop(self, deadline_us: float, guard_count: int, guard_with_bounds) -> tuple[float, _Root | None]:
        limit = deadline_us - self._time_us
        earliest: _Root | None = None
        for index in range(guard_count):
            if limit == 0.0:
                break
            guard, second, third = guard_with_bounds(index, limit)
            crossing = _first_falling_root(
                guard, limit, second, third,
                f"{self._mode.name} guard at {self.time_s:.12g} s",
            )
            if crossing is not None and (earliest is None or crossing < earliest.relative_us):
                earliest = _Root(crossing, index)
                limit = crossing
        stop = deadline_us if earliest is None else self._time_us + earliest.relative_us
        return stop, earliest

    def _advance_dop853(
        self, deadline_us: float,
    ) -> tuple[float, Callable[[np.ndarray], np.ndarray], _Root | None]:
        p = self.parameters
        mode = self._mode
        bridge = self._bridge_v
        start_us = self._time_us

        def rhs(_time_us, normalized):
            return _physical_rhs(
                p, self._load_ohm, mode, bridge, normalized * _STATE_SCALE,
            ) * _US / _STATE_SCALE

        events = []
        count = 2 if mode == RectifierState.OPEN else 1
        for index in range(count):
            def event(time_us, normalized, index=index):
                margin = _guard_values(p, mode, bridge, normalized * _STATE_SCALE)[index]
                if time_us == start_us and -_GUARD_TOL <= margin <= _GUARD_TOL:
                    return _GUARD_TOL
                return margin

            event.terminal = True
            event.direction = -1
            events.append(event)
        solution = solve_ivp(
            rhs,
            (start_us, deadline_us),
            self._state / _STATE_SCALE,
            method="DOP853",
            rtol=1e-11,
            atol=1e-13,
            max_step=self.max_step_s / _US,
            events=events,
            dense_output=True,
        )
        if not solution.success:
            raise RuntimeError(solution.message)
        root = next(
            (_Root(float(values[0] - start_us), index)
             for index, values in enumerate(solution.t_events) if len(values)),
            None,
        )

        def evaluate(absolute_us: np.ndarray) -> np.ndarray:
            return solution.sol(np.atleast_1d(absolute_us)).T * _STATE_SCALE

        return float(solution.t[-1]), evaluate, root

    def sample(self, times_s: Iterable[float]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        times = np.asarray(tuple(times_s), dtype=float)
        if times.ndim != 1 or not len(times) or not np.isfinite(times).all():
            raise ValueError("times_s must be a nonempty finite one-dimensional sequence")
        if np.any(np.diff(times) < 0.0) or times[0] < 0.0 or times[-1] > self.time_s + 1e-15:
            raise ValueError("times_s must be sorted within the simulated interval")
        if not self._segments:
            if np.any(times > 1e-15):
                raise ValueError("no simulated segments cover the requested times")
            return (
                np.repeat(self._state[None, :], len(times), axis=0),
                np.full(len(times), int(self._mode), dtype=np.int8),
                np.full(len(times), self._bridge_v),
            )
        times_us = times / _US
        ends = np.asarray([segment.right_us for segment in self._segments])
        indices = np.minimum(np.searchsorted(ends, times_us, side="right"), len(ends) - 1)
        states = np.empty((len(times), 4))
        modes = np.empty(len(times), dtype=np.int8)
        bridges = np.empty(len(times))
        unique, offsets = np.unique(indices, return_index=True)
        stops = [*offsets[1:], len(times)]
        for index, left, right in zip(unique, offsets, stops):
            segment = self._segments[index]
            states[left:right] = segment.evaluate(times_us[left:right])
            modes[left:right] = int(segment.mode)
            bridges[left:right] = segment.bridge_v
        current = times_us >= self._time_us - _ROOT_TOL_US
        states[current] = self._state
        modes[current] = int(self._mode)
        bridges[current] = self._bridge_v
        return states, modes, bridges


__all__ = ["LLCParameters", "LLCPWLPlant", "RectifierEvent"]
