import math
from itertools import pairwise

import numpy as np

from llc_design.control.analysis import build_small_signal_analysis
from llc_design.control.digital_loop import (
    PIControllerConfig,
    build_digital_loop_analysis,
)
from llc_design.control.pwl_workflow import (
    export_workflow,
    scan_design,
    simulate_design,
)
from llc_design.core.spec import LLCDesignSpec
from power_control_tools.fra.importers import load_fra_file
from power_control_tools.models import DigitalTransferFunction


def test_llc_default_pi_round_trip_with_actual_pwm_load(tmp_path):
    spec = LLCDesignSpec()
    loop = build_digital_loop_analysis(build_small_signal_analysis(spec), controller_config=PIControllerConfig())
    native = loop.controller
    exact = DigitalTransferFunction(tuple(native.numerator), tuple(native.denominator), 1.0 / native.sample_time_s)
    sweep = scan_design(spec, loop, frequency_hz=(500.0, 2000.0, 6000.0))
    result = simulate_design(spec, loop, sweep, exact, duration_s=0.004, step_time_s=0.002)
    assert result.controller.b == exact.b
    assert result.controller.a == exact.a
    assert result.controller.sample_rate_hz == 50_000
    assert abs(sweep.operating_output_v - spec.vout_v) < 1e-5
    assert 99e3 < sweep.operating_frequency_hz < 100e3

    loads = [row for row in result.events if row.kind == "PWM_LOAD"]
    writes = {row.sample_id: row for row in result.events if row.kind == "PWM_SHADOW_WRITE"}
    samples = [row for row in result.events if row.kind == "ADC_SAMPLE"]
    assert len(samples) == 3 * 200
    assert all(row.adc_code == math.floor(row.adc_input_v * 4096 / 3.3) for row in samples)
    assert len({row.active_tbprd for row in loads}) > 4
    for row, following in pairwise(loads):
        if row.sample_id is not None:
            write = writes[row.sample_id]
            assert write.time_s < row.time_s
            assert write.command_tbprd == row.active_tbprd
        assert math.isclose(
            following.time_s - row.time_s, 2.0 * row.active_tbprd / 120e6,
            rel_tol=0.0, abs_tol=1e-18,
        )

    artifacts = export_workflow(sweep, result, tmp_path)
    imported = load_fra_file(artifacts["llc_pwl_plant_for_fra"], "generic")
    np.testing.assert_allclose(imported.complex_response(), sweep.measurement.complex_response())
    assert artifacts["llc_pwl_loop_nominal"].is_file()
