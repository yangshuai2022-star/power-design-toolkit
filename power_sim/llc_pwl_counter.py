"""Counter-domain LLC voltage loop with a startup ramp limiter."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math

import numpy as np

from power_control_tools import (
    ControllerKind,
    DiscretizationMethod,
    design_controller,
    discretize_transfer_function,
)
from power_control_tools.models import DigitalTransferFunction

from .digital_control import (
    ControllerLimitConfig,
    DigitalTransferRuntime,
    LLCFMConfig,
    LLCFMMode,
    LLCFMRuntime,
)


CONTROL_RATE_HZ = 50_000.0


@dataclass(frozen=True)
class CounterSoftStart:
    increment: float = 0.001
    ceiling: float = 1.1
    counts_per_unit: float = 400.0

    def validate(self) -> None:
        values = (self.increment, self.ceiling, self.counts_per_unit)
        if not all(math.isfinite(value) and value > 0.0 for value in values):
            raise ValueError("Soft-start increment, ceiling and counts-per-unit must be finite and positive")
        if self.ceiling <= 1.0:
            raise ValueError("Soft-start ceiling must exceed the voltage-loop maximum of 1.0")


@dataclass(frozen=True)
class CounterStep:
    voltage_u: float
    soft_start_u: float
    selected_u: float
    owner: str
    counter_command: float
    tbprd: int


def default_counter_controller() -> DigitalTransferFunction:
    """Return the 50 kHz PI used by the standalone counter-domain example."""
    analog = design_controller(ControllerKind.PI, kp=0.006, ti_s=0.000155)
    return discretize_transfer_function(analog, CONTROL_RATE_HZ, DiscretizationMethod.TUSTIN)


class CounterLoop:
    """Apply ``fmin(voltage_u, soft_start_u)`` before TBPRD quantization."""

    def __init__(
        self,
        config: CounterSoftStart,
        modulator: LLCFMConfig,
        controller: DigitalTransferFunction,
    ) -> None:
        config.validate()
        modulator.validate()
        if not math.isclose(controller.sample_rate_hz, CONTROL_RATE_HZ, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("The counter voltage loop must execute at 50 kHz")
        if modulator.tbprd_max <= modulator.tbprd_min:
            raise ValueError("The frequency range must span at least two TBPRD counts")
        self.config = config
        self.modulator = modulator
        self.controller = controller
        self._maximum_voltage_u = min(
            1.0,
            (modulator.tbprd_max - modulator.tbprd_min) / config.counts_per_unit,
        )
        if self._maximum_voltage_u <= 0.0:
            raise ValueError("The TBPRD range cannot represent a positive voltage-loop command")
        self._controller = DigitalTransferRuntime(
            controller,
            ControllerLimitConfig(0.0, self._maximum_voltage_u),
        )
        self._tbprd_runtime = LLCFMRuntime(replace(modulator, mode=LLCFMMode.DIRECT_TBPRD))
        self._soft_start_u = np.float32(0.0)

    @property
    def initial_tbprd(self) -> int:
        return self.modulator.tbprd_min

    @property
    def soft_start_u(self) -> float:
        return float(self._soft_start_u)

    @property
    def maximum_voltage_u(self) -> float:
        return self._maximum_voltage_u

    def reset(self) -> None:
        self._controller.reset()
        self._soft_start_u = np.float32(0.0)

    def step(self, reference_v: float, feedback_v: float) -> CounterStep:
        if not (math.isfinite(reference_v) and math.isfinite(feedback_v)):
            raise ValueError("Reference and feedback must be finite")
        voltage_u = self._controller.step(float(reference_v) - float(feedback_v)).output
        soft_start_u = float(self._soft_start_u)
        selected_u = min(voltage_u, soft_start_u)
        owner = "VOLTAGE" if voltage_u <= soft_start_u else "SOFT_START"
        if owner == "SOFT_START":
            self._controller.track_limited_output(selected_u)
        counter_command = self.modulator.tbprd_min + self.config.counts_per_unit * selected_u
        mapped = self._tbprd_runtime.map(counter_command)
        assert mapped.tbprd is not None
        self._soft_start_u = np.minimum(
            np.float32(self.config.ceiling),
            self._soft_start_u + np.float32(self.config.increment),
        )
        return CounterStep(
            voltage_u=float(voltage_u),
            soft_start_u=soft_start_u,
            selected_u=float(selected_u),
            owner=owner,
            counter_command=float(counter_command),
            tbprd=mapped.tbprd,
        )


__all__ = [
    "CONTROL_RATE_HZ",
    "CounterSoftStart",
    "CounterStep",
    "CounterLoop",
    "default_counter_controller",
]
