"""W2.1a physics consistency, delay synchronization, and lifted outer-loop tests."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from pfc_design.vienna import (
    build_vienna_control_lab_analysis,
    illustrative_vienna_config,
    simulate_vienna_line_cycle,
    validate_vienna_analysis,
    validate_vienna_line_cycle,
)


def _fast_cfg(**overrides):
    base = replace(
        illustrative_vienna_config(),
        frequency_points=240,
        waveform_line_cycles=4,
        waveform_integration_rate_hz=250e3,
        switching_samples_per_cycle=200,
    )
    return replace(base, **overrides) if overrides else base


def test_line_cycle_converter_power_matches_exact_energy_balance_oracle():
    cfg = _fast_cfg()
    line = simulate_vienna_line_cycle(cfg)
    validate_vienna_line_cycle(line)

    pin = line.signals["input_power_total"]
    p_conv = line.signals["converter_power_total"]
    p_cu = line.signals["copper_loss_power"]
    p_ind = line.signals["inductor_energy_rate"]
    np.testing.assert_allclose(pin - p_cu - p_ind, p_conv, rtol=1e-12, atol=1e-9)

    # Steady-state cycle-average copper loss must match 3*R*I_rms^2 (mean across phases).
    n_cycle = int(round(1.0 / cfg.power_stage.line_frequency_hz / (line.time_s[1] - line.time_s[0])))
    sl = slice(-n_cycle, None)
    irms_sq = sum(i_rms**2 for i_rms in line.metrics.phase_current_rms_a)
    expected_cu = cfg.power_stage.phase_series_resistance_ohm * irms_sq
    assert np.mean(p_cu[sl]) == pytest.approx(expected_cu, rel=1e-2)
    assert np.mean(p_conv[sl]) < np.mean(pin[sl])

    # Increasing series resistance increases steady-state copper drop (Pin - Pconv).
    high_r = simulate_vienna_line_cycle(
        _fast_cfg(power_stage=replace(cfg.power_stage, phase_series_resistance_ohm=0.40))
    )
    assert np.mean(high_r.signals["copper_loss_power"][sl]) > 3.0 * np.mean(p_cu[sl])


def test_line_cycle_delay_queues_lag_control_outputs_after_strobes():
    cfg = replace(
        _fast_cfg(waveform_line_cycles=3, waveform_integration_rate_hz=200e3),
        firmware=replace(
            illustrative_vienna_config().firmware,
            voltage_computation_delay_s=25e-6,
            reference_update_delay_s=20e-6,
            current_computation_delay_s=10e-6,
            pwm_update_delay_s=5e-6,
        ),
    )
    line = simulate_vienna_line_cycle(cfg)
    t = line.time_s

    # First reference strobe with non-zero vb_meas pushes refs_next != 0; ib_ref holds until +20 us.
    r_idx = int(np.flatnonzero((line.signals["reference_update_strobe"] > 0.5) & (np.abs(line.signals["vb_meas"]) > 1e-6))[0])
    t_r = float(t[r_idx])
    r_apply = int(np.flatnonzero(t >= t_r + 20e-6 - 1e-12)[0])
    ref_before = float(line.signals["ib_ref"][r_idx])
    assert np.all(line.signals["ib_ref"][r_idx:r_apply] == ref_before)
    assert line.signals["ib_ref"][r_apply] != ref_before

    # First current strobe with non-zero error pushes pi_next != 0; pi_b holds until +15 us.
    i_err = np.abs(line.signals["ib_ref"] - line.signals["ib_meas"])
    i_idx = int(np.flatnonzero((line.signals["current_update_strobe"] > 0.5) & (i_err > 1e-6))[0])
    t_i = float(t[i_idx])
    i_apply = int(np.flatnonzero(t >= t_i + 15e-6 - 1e-12)[0])
    pi_before = float(line.signals["pi_b"][i_idx])
    assert np.all(line.signals["pi_b"][i_idx:i_apply] == pi_before)
    assert line.signals["pi_b"][i_apply] != pi_before

    # First voltage strobe with non-zero bus error pushes updated gcmd; gcmd holds until +25 us.
    v_err = np.abs(cfg.power_stage.bus_voltage_v - line.signals["vdc_measured"])
    v_idx = int(np.flatnonzero((line.signals["voltage_update_strobe"] > 0.5) & (v_err > 1e-6))[0])
    t_v = float(t[v_idx])
    v_apply = int(np.flatnonzero(t >= t_v + 25e-6 - 1e-12)[0])
    gcmd_before = float(line.signals["gcmd"][v_idx])
    assert np.all(line.signals["gcmd"][v_idx:v_apply] == gcmd_before)
    assert line.signals["gcmd"][v_apply] != gcmd_before

    # Increasing computation/PWM delay degrades current-loop phase margin monotonically.
    base_pm = build_vienna_control_lab_analysis(cfg).current_loop.margins.phase_margin_deg
    slow_cfg = replace(cfg, firmware=replace(cfg.firmware, pwm_update_delay_s=20e-6))
    slow_pm = build_vienna_control_lab_analysis(slow_cfg).current_loop.margins.phase_margin_deg
    assert base_pm is not None and slow_pm is not None
    assert slow_pm < base_pm


def test_outer_loop_feedforward_toggle_and_lifted_multirate_model():
    cfg = _fast_cfg()
    a_ff = build_vienna_control_lab_analysis(cfg)
    validate_vienna_analysis(a_ff)
    assert a_ff.voltage_loop.lifted_ratio == 5
    assert a_ff.voltage_loop.lifted_max_pole_magnitude is not None
    assert 0.0 < a_ff.voltage_loop.lifted_max_pole_magnitude < 1.0
    assert "lifted_open_voltage" in a_ff.voltage_loop.responses
    assert "reference_hold_delay" in a_ff.voltage_loop.responses
    assert a_ff.summary_dict()["voltage"]["lifted_ratio"] == 5

    # Low-frequency lifted response must agree closely with continuous-domain outer loop.
    low = a_ff.voltage_loop.frequencies_hz <= 30.0
    np.testing.assert_allclose(
        a_ff.voltage_loop.responses["lifted_open_voltage"][low],
        a_ff.voltage_loop.responses["open_voltage"][low],
        rtol=2e-2,
    )

    # Disabling R/L feedforward collapses Ti to pure feedback response.
    no_ff_cfg = replace(
        cfg,
        firmware=replace(cfg.firmware, inductor_voltage_drop_feedforward_enabled=False),
    )
    a_noff = build_vienna_control_lab_analysis(no_ff_cfg)
    assert not np.allclose(
        a_ff.voltage_loop.responses["current_closed_for_outer"],
        a_noff.voltage_loop.responses["current_closed_for_outer"],
    )


def test_non_integer_multirate_ratio_marks_lifted_model_unavailable():
    cfg = _fast_cfg()
    non_int_cfg = replace(
        cfg,
        firmware=replace(cfg.firmware, voltage_loop_rate_hz=12.0e3),
        voltage_controller=replace(cfg.voltage_controller, sample_time_s=1.0 / 12.0e3),
        split_bus_sense=replace(
            cfg.split_bus_sense,
            timing=replace(cfg.split_bus_sense.timing, sample_rate_hz=12.0e3),
        ),
    )
    a = build_vienna_control_lab_analysis(non_int_cfg)
    validate_vienna_analysis(a)
    assert a.voltage_loop.lifted_ratio is None
    assert a.voltage_loop.lifted_max_pole_magnitude is None
    assert "lifted_open_voltage" not in a.voltage_loop.responses
    assert any("non-integer" in w for w in a.warnings)
