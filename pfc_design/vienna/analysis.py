"""Small-signal nested-loop analysis for three-phase Vienna PFC."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import signal

from pfc_design.control.analysis import _margin_screen

from llc_design.control.digital_loop import (
    DigitalTransferFunction,
    PIControllerConfig, PIFControllerConfig,
    StabilityMargins,
    calculate_stability_margins,
)
from pfc_design.control.config import LoadModel
from pfc_design.control.sensing import (
    SenseChainSummary,
    SenseFrequencyResponse,
    sense_frequency_response,
    summarize_sense_chain,
)

from .config import ViennaControlLabConfig

FloatArray = NDArray[np.float64]
ComplexArray = NDArray[np.complex128]


@dataclass(frozen=True)
class ViennaLoopResult:
    name: str
    controller: DigitalTransferFunction
    responses: dict[str, ComplexArray]
    margins: StabilityMargins
    likely_stable: bool
    frequencies_hz: FloatArray
    nyquist_hz: float
    margin_screen: str
    closed_loop_stability: str = "NOT_PROVEN"
    lifted_ratio: int | None = None
    lifted_max_pole_magnitude: float | None = None


@dataclass(frozen=True)
class ViennaControlLabAnalysis:
    config: ViennaControlLabConfig
    frequencies_hz: FloatArray
    current_loop: ViennaLoopResult
    voltage_loop: ViennaLoopResult
    balance_loop: ViennaLoopResult
    current_sense_response: SenseFrequencyResponse
    phase_voltage_sense_response: SenseFrequencyResponse
    split_bus_sense_response: SenseFrequencyResponse
    current_sense_summary: SenseChainSummary
    split_bus_sense_summary: SenseChainSummary
    warnings: tuple[str, ...]
    sensing_frequencies_hz: FloatArray

    def summary_dict(self) -> dict:
        from dataclasses import asdict
        data = {"model": "Vienna ABC averaged loops; auxiliary midpoint gain approximation",
                "closed_loop_stability": "NOT_PROVEN", "warnings": list(self.warnings),
                "requested_band_hz": [self.config.frequency_start_hz, self.config.frequency_stop_hz]}
        for name in ("current", "voltage", "balance"):
            loop = getattr(self, name + "_loop")
            entry = {
                "margin_screen": loop.margin_screen,
                "closed_loop_stability": loop.closed_loop_stability,
                "actual_band_hz": [float(loop.frequencies_hz[0]), float(loop.frequencies_hz[-1])],
                "nyquist_hz_exclusive": loop.nyquist_hz,
                "sample_count": len(loop.frequencies_hz),
                "margins": asdict(loop.margins),
            }
            if name == "voltage":
                entry["lifted_ratio"] = loop.lifted_ratio
                entry["lifted_max_pole_magnitude"] = loop.lifted_max_pole_magnitude
            data[name] = entry
        return data


def _zoh(f: FloatArray, ts: float) -> ComplexArray:
    return np.sinc(f*ts)*np.exp(-1j*math.pi*f*ts)


def _stable(m: StabilityMargins) -> bool:
    pm = m.phase_margin_deg
    gm = m.gain_margin_db
    values = (pm, gm, *m.phase_margins_deg, *m.gain_margins_db)
    return (pm is not None and gm is not None and m.critical_gain_crossover_hz is not None
            and all(value is not None and math.isfinite(value) and value > 0 for value in values))


def _pad_tf(tf: DigitalTransferFunction) -> tuple[FloatArray, FloatArray]:
    b = np.asarray(tf.numerator, dtype=float)
    a = np.asarray(tf.denominator, dtype=float)
    if a[0] != 1.0:
        b = b / a[0]
        a = a / a[0]
    order = max(len(b), len(a))
    if len(b) < order:
        b = np.pad(b, (0, order - len(b)))
    if len(a) < order:
        a = np.pad(a, (0, order - len(a)))
    return b, a


def _df2t_step(b: FloatArray, a: FloatArray, state: FloatArray, x: float) -> tuple[float, FloatArray]:
    y = float(b[0] * x + (state[0] if len(state) else 0.0))
    n = len(state)
    if n == 0:
        return y, state
    nxt = np.empty(n, dtype=float)
    for k in range(n - 1):
        nxt[k] = float(b[k + 1] * x - a[k + 1] * y + state[k + 1])
    nxt[n - 1] = float(b[n] * x - a[n] * y)
    return y, nxt


def _close_discrete_loop(
    a_plant: FloatArray,
    b_plant: FloatArray,
    c_plant: FloatArray,
    controller: DigitalTransferFunction,
    sense_gain: float,
    sense_alpha: float,
    delay_ticks: int,
    ref_scale: float = 1.0,
    ff_gain: float = 0.0,
) -> tuple[FloatArray, FloatArray]:
    b_c, a_c = _pad_tf(controller)
    np_ = len(a_plant)
    nc = len(b_c) - 1
    ns = 1 if sense_alpha < 1.0 else 0
    ic, ish, iq = np_, np_ + nc, np_ + nc + ns
    n = iq + delay_ticks

    def advance(x: FloatArray, ref: float) -> FloatArray:
        y_raw = sense_gain * float(c_plant @ x[:np_])
        if ns:
            y_meas = sense_alpha * y_raw + (1.0 - sense_alpha) * float(x[ish])
            zs = np.array([y_meas], dtype=float)
        else:
            y_meas = y_raw
            zs = np.empty(0, dtype=float)
        err = ref_scale * ref - y_meas
        u_ctrl, zc = _df2t_step(b_c, a_c, x[ic:ish], err)
        cmd = u_ctrl + ff_gain * ref_scale * ref
        applied = float(x[iq]) if delay_ticks else cmd
        nxt = np.empty(n, dtype=float)
        nxt[:np_] = a_plant @ x[:np_] + b_plant * applied
        nxt[ic:ish] = zc
        if ns:
            nxt[ish:iq] = zs
        if delay_ticks:
            nxt[iq:] = np.r_[x[iq + 1 :], cmd]
        return nxt

    eye = np.eye(n, dtype=float)
    ac = np.column_stack([advance(eye[:, j], 0.0) for j in range(n)])
    bc = advance(np.zeros(n, dtype=float), 1.0)
    return ac, bc


def _build_lifted_vienna_voltage_model(
    config: ViennaControlLabConfig,
    fv: FloatArray,
    ci: DigitalTransferFunction,
    cv: DigitalTransferFunction,
    hvdc_total: ComplexArray,
    g0: float,
    slope: float,
) -> tuple[int | None, ComplexArray | None, float | None, str | None]:
    stage, fw = config.power_stage, config.firmware
    ratio_f = fw.current_loop_rate_hz / fw.voltage_loop_rate_hz
    ratio = round(ratio_f)
    if ratio < 1 or not math.isclose(ratio_f, float(ratio), rel_tol=1e-9, abs_tol=1e-9):
        return (
            None,
            None,
            None,
            f"Lifted multirate outer model unavailable: current/voltage rate ratio {ratio_f:.6g} is non-integer (no silent rounding).",
        )
    ts_i = 1.0 / fw.current_loop_rate_hz
    ts_v = 1.0 / fw.voltage_loop_rate_hz
    vrms = stage.phase_rms_v
    irms = g0 * vrms
    ceq = stage.series_bus_capacitance_f
    cv_eq = ceq * stage.bus_voltage_v
    ac = np.array(
        [
            [-stage.phase_series_resistance_ohm / stage.boost_inductance_h, 0.0],
            [3.0 * (vrms - stage.phase_series_resistance_ohm * irms) / cv_eq, -slope / cv_eq],
        ],
        dtype=float,
    )
    bc = np.array(
        [
            [0.5 * stage.bus_voltage_v / stage.boost_inductance_h],
            [-1.5 * irms / ceq],
        ],
        dtype=float,
    )
    ad, bd, _, _, _ = signal.cont2discrete((ac, bc, np.eye(2), np.zeros((2, 1))), ts_i)

    hi_gain = (
        1.0
        if config.phase_current_sense.normalize_to_engineering_units
        else config.phase_current_sense.raw_dc_gain
    )
    hi_alpha = config.phase_current_sense.timing.digital_filter.alpha
    delay_i = round((fw.current_computation_delay_s + fw.pwm_update_delay_s) * fw.current_loop_rate_hz)
    ff_gain = (
        stage.phase_series_resistance_ohm / (0.5 * stage.bus_voltage_v)
        if fw.inductor_voltage_drop_feedforward_enabled
        else 0.0
    )
    fast_a, fast_b = _close_discrete_loop(
        ad,
        bd[:, 0],
        np.array([1.0, 0.0], dtype=float),
        ci,
        hi_gain,
        hi_alpha,
        delay_i,
        ref_scale=vrms,
        ff_gain=ff_gain,
    )
    augmented = np.eye(len(fast_a) + 1, dtype=float)
    augmented[:-1, :-1] = fast_a
    augmented[:-1, -1] = fast_b
    with np.errstate(over="ignore", invalid="ignore"):
        lifted = np.linalg.matrix_power(augmented, ratio)
    if not np.all(np.isfinite(lifted)):
        return ratio, None, None, "Lifted multirate outer model overflowed for this controller/rate ratio."
    lifted_a, lifted_b = lifted[:-1, :-1], lifted[:-1, -1]
    c_out = np.zeros(len(fast_a), dtype=float)
    c_out[1] = 1.0
    z_v = np.exp(2j * math.pi * fv * ts_v)
    eye_l = np.eye(len(lifted_a), dtype=float)
    try:
        lifted_plant = np.asarray(
            [float(c_out @ np.linalg.solve(zi * eye_l - lifted_a, lifted_b)) if False else complex(c_out @ np.linalg.solve(zi * eye_l - lifted_a, lifted_b)) for zi in z_v],
            dtype=complex,
        )
    except np.linalg.LinAlgError:
        return ratio, None, None, "Lifted multirate outer plant matrix is singular on the requested frequency band."

    lifted_open = (
        cv.frequency_response(fv)
        * np.exp(-1j * 2.0 * math.pi * fv * fw.voltage_computation_delay_s)
        * lifted_plant
        * hvdc_total
    )
    hv_gain = (
        1.0
        if config.split_bus_sense.normalize_to_engineering_units
        else config.split_bus_sense.raw_dc_gain
    )
    hv_alpha = config.split_bus_sense.timing.digital_filter.alpha
    delay_v = round(fw.voltage_computation_delay_s * fw.voltage_loop_rate_hz)
    closed_v_a, _ = _close_discrete_loop(
        lifted_a,
        lifted_b,
        c_out,
        cv,
        hv_gain,
        hv_alpha,
        delay_v,
    )
    if not np.all(np.isfinite(closed_v_a)) or not np.all(np.isfinite(lifted_open)):
        return ratio, None, None, "Lifted multirate closed-loop matrix is non-finite."
    max_pole = float(np.max(np.abs(np.linalg.eigvals(closed_v_a))))
    return ratio, lifted_open, max_pole, None


def build_vienna_control_lab_analysis(config: ViennaControlLabConfig) -> ViennaControlLabAnalysis:
    config.validate()
    stage, fw = config.power_stage, config.firmware
    f = config.loop_frequencies_hz("current")
    s = 1j*2*math.pi*f
    hi = sense_frequency_response(config.phase_current_sense, f)


    ci = config.current_controller.transfer_function(); ci_r = ci.frequency_response(f)
    current_plant = (0.5*stage.bus_voltage_v)/(stage.boost_inductance_h*s + stage.phase_series_resistance_ohm)
    pwm_i = _zoh(f, 1/fw.current_loop_rate_hz)*np.exp(-1j*2*math.pi*f*(fw.current_computation_delay_s+fw.pwm_update_delay_s))
    forward_i = ci_r*pwm_i*current_plant
    open_i = forward_i*hi.total
    ti_actual = forward_i/(1+open_i)
    current_responses = {
        "plant_gid": current_plant, "controller_ci": ci_r, "pwm_zoh": pwm_i,
        "sense_hi": hi.total, "sense_hi_analog": hi.calibrated_analog,
        "forward_current": forward_i, "open_current": open_i,
        "closed_current_actual": ti_actual, "sensitivity_current":1/(1+open_i),
    }
    mi = calculate_stability_margins(f, open_i)

    fi = f
    f = config.loop_frequencies_hz("voltage")
    s = 1j*2*math.pi*f
    # Evaluate the same closed-current model (including reference-rate ZOH/delay
    # and optional R/L reference feedforward) on this loop's actual band.
    hi_outer = sense_frequency_response(config.phase_current_sense, f)
    pi_outer = (0.5*stage.bus_voltage_v)/(stage.boost_inductance_h*s + stage.phase_series_resistance_ohm)
    pwm_outer = _zoh(f, 1/fw.current_loop_rate_hz)*np.exp(-s*(fw.current_computation_delay_s+fw.pwm_update_delay_s))
    forward_outer = ci.frequency_response(f)*pwm_outer*pi_outer
    tr = 1.0 / fw.reference_rate_hz
    href = _zoh(f, tr) * np.exp(-s * fw.reference_update_delay_s)
    if fw.inductor_voltage_drop_feedforward_enabled:
        d_ref = (1.0 - np.exp(-s * tr)) / tr
        f_ff = (stage.phase_series_resistance_ohm + stage.boost_inductance_h * d_ref) / (0.5 * stage.bus_voltage_v)
        ff_path = f_ff * pwm_outer * pi_outer
    else:
        ff_path = np.zeros_like(forward_outer)
    ti_actual = href * (forward_outer + ff_path) / (1.0 + forward_outer * hi_outer.total)
    hvdc = sense_frequency_response(config.split_bus_sense, f)
    cv = config.voltage_controller.transfer_function(); cv_r=cv.frequency_response(f)
    ceq = stage.series_bus_capacitance_f
    # Average energy model with copper loss and stored inductor energy.
    # dPconv/dG = 3*Vrms^2*(1-2*R*G0-L*G0*s).
    # The -s term is the boost energy-transfer right-half-plane zero.
    g0 = stage.input_conductance_a_per_v
    slope = (2*stage.output_power_w/stage.bus_voltage_v
             if stage.load_model == LoadModel.RESISTIVE else 0.0)
    gvg = (3*stage.phase_rms_v**2*(1-2*stage.phase_series_resistance_ohm*g0
                                 -stage.boost_inductance_h*g0*s)
           /(stage.bus_voltage_v*ceq*s+slope))
    pwm_v = _zoh(f,1/fw.voltage_loop_rate_hz)*np.exp(-1j*2*math.pi*f*fw.voltage_computation_delay_s)
    forward_v = cv_r*pwm_v*ti_actual*gvg
    open_v = forward_v*hvdc.total
    lifted_ratio, lifted_open_v, lifted_max_pole, lifted_note = _build_lifted_vienna_voltage_model(
        config, f, ci, cv, hvdc.total, g0, slope
    )
    voltage_responses = {
        "controller_cv":cv_r,"voltage_command_hold":pwm_v,"current_closed_for_outer":ti_actual,
        "reference_hold_delay":href,
        "bus_plant_gvg":gvg,"sense_hv":hvdc.total,"forward_voltage":forward_v,
        "open_voltage":open_v,"closed_voltage":forward_v/(1+open_v),
        "sensitivity_voltage":1/(1+open_v),
    }
    if lifted_open_v is not None:
        voltage_responses["lifted_open_voltage"] = lifted_open_v
    mv=calculate_stability_margins(f,open_v)

    fv = f
    f = config.loop_frequencies_hz("balance")
    s = 1j*2*math.pi*f
    hvdc_balance = sense_frequency_response(config.split_bus_sense, f)
    cb=config.balance_controller.transfer_function(); cb_r=cb.frequency_response(f)
    # A positive balance duty offset is defined to drive positive midpoint
    # current and reduce (Vdc+ - Vdc-).  The closed-loop sign is handled by
    # the feedback summing junction; this is the positive plant magnitude.
    inv_c_delta = (1.0/max(stage.upper_bus_capacitance_f,1e-12)
                   + 1.0/max(stage.lower_bus_capacitance_f,1e-12))
    gbal=fw.midpoint_current_gain_a_per_pu*inv_c_delta/s
    pwm_b=_zoh(f,1/fw.balance_loop_rate_hz)
    forward_b=cb_r*pwm_b*gbal
    open_b=forward_b*hvdc_balance.total
    balance_responses={
        "controller_cb":cb_r,"balance_command_hold":pwm_b,"balance_plant":gbal,"sense_balance":hvdc_balance.total,
        "forward_balance":forward_b,"open_balance":open_b,
        "closed_balance":forward_b/(1+open_b),"sensitivity_balance":1/(1+open_b),
    }
    mb=calculate_stability_margins(f,open_b)

    warnings=[
        "Local averaged control model; excludes saturation, DCM and periodic harmonic coupling.",
        "Voltage plant includes inductor-energy RHP zero, copper loss and selected R/CPL load slope.",
        "Midpoint plant is a configured gain approximation; validate against the nonlinear split-bus response.",
    ]
    warnings.extend([
        "Finite-band margin screen only; closed_loop_stability=NOT_PROVEN. All signed crossings are retained.",
        "Bipolar Iabc/Vabc ADC bias and negative-half-cycle availability UNKNOWN; no clipping is modeled.",
        "Outer voltage loop includes reference-rate hold/delay and optional R/L feedforward; line-periodic coupling and saturation/zero-crossing limits remain excluded.",
        "Line-cycle solver shares converter-port energy balance (Pin - Pcu - dEL/dt) and firmware computation/PWM delays; switching replay remains an averaged-workpoint reconstruction, not a diode-reachability or hardware proof.",
    ])
    if lifted_note:
        warnings.append(lifted_note)
    loops = []
    for key, name, ctrl, responses, margins, frequencies in (
        ("current", "ABC phase current", ci, current_responses, mi, fi),
        ("voltage", "DC voltage", cv, voltage_responses, mv, fv),
        ("balance", "Auxiliary midpoint balance", cb, balance_responses, mb, f),
    ):
        typed = getattr(config, key + "_controller")
        screen = _margin_screen(margins, ctrl, intentional_pi_integrator=isinstance(typed, (PIControllerConfig, PIFControllerConfig)))
        extra = (
            {"lifted_ratio": lifted_ratio, "lifted_max_pole_magnitude": lifted_max_pole}
            if key == "voltage"
            else {}
        )
        loops.append(ViennaLoopResult(name, ctrl, responses, margins, screen == "POSITIVE_MARGINS",
                                     frequencies, config.loop_nyquist_hz(key), screen, **extra))
        if screen != "POSITIVE_MARGINS":
            warnings.append(f"Vienna {key} finite-band margin screen: {screen} (not a stability proof).")
        if frequencies[-1] < config.frequency_stop_hz:
            warnings.append(f"Vienna {key} requested Bode range truncated at {frequencies[-1]:.7g} Hz, strictly below all active sampled-block Nyquist limits ({config.loop_nyquist_hz(key):.7g} Hz).")
    from .adc_range import operating_adc_range_warnings
    warnings.extend(operating_adc_range_warnings(config))
    fs = config.sensing_frequencies_hz()
    return ViennaControlLabAnalysis(
        config=config, frequencies_hz=fi,
        current_loop=loops[0], voltage_loop=loops[1], balance_loop=loops[2],
        current_sense_response=sense_frequency_response(config.phase_current_sense, fs),
        phase_voltage_sense_response=sense_frequency_response(config.phase_voltage_sense, fs),
        split_bus_sense_response=sense_frequency_response(config.split_bus_sense, fs),
        current_sense_summary=summarize_sense_chain(config.phase_current_sense),
        split_bus_sense_summary=summarize_sense_chain(config.split_bus_sense),
        warnings=tuple(warnings), sensing_frequencies_hz=fs,
    )


__all__=["ViennaControlLabAnalysis","ViennaLoopResult","build_vienna_control_lab_analysis"]
