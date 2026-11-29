import numpy as np

from llc_design.dynamics.complementarity import RectifierState
from power_sim.llc_pwl import LLCPWLPlant, _first_falling_root


def _run_open_loop(backend: str = "pwl") -> LLCPWLPlant:
    plant = LLCPWLPlant(backend=backend)
    period_s = 1.0 / 90_000.0
    for edge in range(900):
        plant.advance_to(edge * period_s / 2.0)
        plant.set_bridge(200.0 if edge % 2 == 0 else -200.0)
    plant.advance_to(5e-3)
    return plant


def test_pwl_open_loop_reproduces_reference_startup() -> None:
    plant = _run_open_loop()
    times = np.linspace(0.0, 5e-3, 20_001)
    states, modes, bridges = plant.sample(times)
    tail = states[times >= 5e-3 - 3.0 / 90_000.0, 3]

    assert len(plant.rectifier_events) == 1_710
    assert set(modes) == {
        int(RectifierState.CLAMP_NEG), int(RectifierState.OPEN), int(RectifierState.CLAMP_POS),
    }
    assert set(bridges) == {-200.0, 200.0}
    np.testing.assert_allclose(np.max(states[:, 3]), 35.18, atol=0.03)
    np.testing.assert_allclose(np.mean(tail), 25.98, atol=0.02)
    np.testing.assert_allclose(np.ptp(tail), 0.044, atol=0.002)


def test_same_sign_guard_endpoints_do_not_hide_narrow_crossing() -> None:
    def pulse(time_us: float) -> tuple[float, float, float]:
        return (
            (time_us - 3.030) * (time_us - 3.038),
            2.0 * time_us - 6.068,
            2.0,
        )

    root_us = _first_falling_root(pulse, 10.0, 2.0, 0.0, "narrow pulse")
    np.testing.assert_allclose(root_us, 3.030, atol=1e-10)


def test_sampling_at_latest_bridge_edge_uses_the_committed_inputs() -> None:
    plant = LLCPWLPlant()
    plant.advance_to(2e-6)
    plant.set_bridge(200.0)
    states, modes, bridge = plant.sample([1e-6, 2e-6])
    np.testing.assert_allclose(states, 0.0, atol=1e-12)
    assert list(modes) == [RectifierState.OPEN, RectifierState.CLAMP_POS]
    assert list(bridge) == [0.0, 200.0]
