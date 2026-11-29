import numpy as np
import pytest

from llc_design.core.spec import LLCDesignSpec
from llc_design.core.tank import design_tank
from llc_design.dynamics.complementarity import RectifierState
from power_sim.llc_pwl import LLCParameters
from power_sim.llc_pwl_fra import sweep_frequency_response


def test_half_bridge_sweep_matches_small_signal_reference() -> None:
    sweep = sweep_frequency_response(
        LLCParameters(), bus_v=400.0, bridge_gain=0.5, deadtime_s=300e-9,
        target_v=26.99244129520949, nominal_frequency_hz=90_000.0,
        frequency_bounds_hz=(75_000.0, 150_000.0), frequencies_hz=[500.0, 5700.0, 10_000.0],
    )
    assert sweep.operating_frequency_hz == pytest.approx(85_116.52452, abs=0.1)
    assert sweep.operating_output_v == pytest.approx(26.99244129520949, abs=1e-5)
    assert sweep.operating_initial_mode == RectifierState.OPEN
    # Independently obtained from the Jacobian of the periodic switching-cycle map.
    reference = [-2.384968e-4 + 4.03057e-6j, 2.236016e-4 + 1.674659e-3j,
                 1.111352e-4 + 2.69591e-6j]
    np.testing.assert_allclose(sweep.response_v_per_hz, reference, rtol=0.006, atol=0)


def test_default_full_bridge_sweep_captures_conducting_edge_and_high_tone() -> None:
    spec = LLCDesignSpec()
    tank = design_tank(spec)
    sweep = sweep_frequency_response(
        LLCParameters(
            vin_v=spec.vbus_nom_v, lr_h=tank.lr_h, cr_f=tank.cr_f, lm_h=tank.lm_h,
            turns_ratio=spec.electrical_turns_ratio, co_f=spec.output_capacitance_f,
            load_ohm=spec.vout_v**2 / spec.pout_w, series_ohm=spec.resonant_cap_esr_ohm,
            rectifier_drop_v=spec.rectifier_equivalent_drop_v,
        ),
        bus_v=spec.vbus_nom_v, bridge_gain=spec.bridge_gain, deadtime_s=spec.primary_deadtime_s,
        target_v=spec.vout_v, nominal_frequency_hz=spec.resonant_frequency_hz,
        frequency_bounds_hz=(spec.minimum_frequency_hz, spec.maximum_frequency_hz),
        frequencies_hz=[10_800.0],
    )
    assert sweep.operating_frequency_hz == pytest.approx(99_561.356, abs=0.2)
    assert sweep.operating_initial_mode == RectifierState.CLAMP_NEG
    assert sweep.operating_initial_state[0] < sweep.operating_initial_state[2]
    assert sweep.response_v_per_hz[0] == pytest.approx(4.41e-5 - 9.1e-6j, rel=0.01)


def test_sweep_rejects_unreachable_voltage() -> None:
    with pytest.raises(ValueError, match="No descending PWL operating point"):
        sweep_frequency_response(
            LLCParameters(), bus_v=400.0, bridge_gain=0.5, deadtime_s=300e-9,
            target_v=90.0, nominal_frequency_hz=90_000.0,
            frequency_bounds_hz=(75_000.0, 150_000.0), frequencies_hz=[500.0],
        )
