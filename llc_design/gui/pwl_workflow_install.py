"""Connect the selected LLC design, native PWL model and FRA workspace."""
from __future__ import annotations

import math
import tempfile
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from types import MethodType

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from llc_design.control import pwl_workflow
from llc_design.control.analysis import build_small_signal_analysis
from llc_design.control.digital_loop import (
    DigitalLoopAnalysis,
    PIControllerConfig,
    build_digital_loop_analysis,
)
from llc_design.core.spec import LLCDesignSpec
from llc_design.models.system import LLCSystemAnalyzer
from llc_design.user_messages import show_operation_issue
from power_control_tools.models import DigitalTransferFunction

from .closed_loop_install import _public_controller
from .optimization_install import publish_export_files
from .widgets.waveform_view import WaveformView

_SAMPLE_RATE_HZ = 50_000.0


@dataclass(frozen=True)
class _ScanInput:
    spec: LLCDesignSpec
    stage_revision: int
    digital_revision: int
    bus_v: float


@dataclass(frozen=True)
class _ScanContext:
    inputs: _ScanInput
    loop: DigitalLoopAnalysis
    sweep: pwl_workflow.PWLFRAResult
    baseline: DigitalTransferFunction


class _PWLWaveformView(WaveformView):
    GROUPS = (
        ("闭环控制", ("v_reference", "v_output", "v_feedback", "pcmd", "frequency", "tbprd", "adc_code")),
        ("功率级", ("v_output", "load_current", "v_bridge", "i_resonant", "i_magnetizing", "v_cr", "i_rectified")),
        ("开关时序", ("v_bridge", "gate_hi", "gate_lo", "frequency", "tbprd")),
    )


class PWLWorkflowView(QWidget):
    def __init__(self, host, fra, show_workspace) -> None:
        super().__init__()
        self.host = host
        self.fra = fra
        self.show_workspace = show_workspace
        self._inputs: _ScanInput | None = None
        self._context: _ScanContext | None = None
        self._result = None
        self._scenario_revision = 0
        self._busy = False
        self._pending = False

        root = QVBoxLayout(self)
        splitter = QSplitter()
        root.addWidget(splitter)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 6, 0)
        self.source_form = QFormLayout()
        self.nominal_bus = QCheckBox("采用当前 LLC 设计的标称母线")
        self.nominal_bus.setChecked(True)
        self.bus_v = self._spin(1.0, 2000.0, host.spec.vbus_nom_v, " V")
        self.source_form.addRow(self.nominal_bus)
        self.source_form.addRow("母线电压", self.bus_v)
        self.source_form.addRow("扫频负载", QLabel("100% 额定负载"))
        self.source_form.addRow("控制采样率", QLabel("50 kHz"))
        layout.addLayout(self.source_form)

        self.scan_button = QPushButton("运行 PWL 扫频并打开 FRA")
        self.fra_button = QPushButton("打开本次扫频的 FRA 工作区")
        layout.addWidget(self.scan_button)
        layout.addWidget(self.fra_button)

        scenario = QFormLayout()
        self.duration_ms = self._spin(0.1, 200.0, 20.0, " ms")
        self.step_ms = self._spin(0.0, 200.0, 10.0, " ms")
        self.load_percent = self._spin(0.001, 100.0, 10.0, " %")
        self.reference_step_v = self._spin(-100.0, 100.0, 0.0, " V")
        scenario.addRow("仿真时长", self.duration_ms)
        scenario.addRow("阶跃时刻", self.step_ms)
        scenario.addRow("阶跃后负载", self.load_percent)
        scenario.addRow("参考电压变化", self.reference_step_v)
        layout.addLayout(scenario)

        self.run_button = QPushButton("用扫频时的控制器运行闭环")
        self.export_button = QPushButton("导出 PWL 数据")
        layout.addWidget(self.run_button)
        layout.addWidget(self.export_button)
        self.status = QLabel("从当前 LLC 设计与数字控制设置开始。")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        layout.addStretch()
        splitter.addWidget(panel)

        self.waveform_view = _PWLWaveformView()
        for button in (self.waveform_view.fast_button, self.waveform_view.harmonic_button,
                       self.waveform_view.detail_button, self.waveform_view.export_button):
            button.hide()
        self.waveform_view.component_label.hide()
        self.waveform_view.vbus.setRange(self.bus_v.minimum(), self.bus_v.maximum())
        self.waveform_view.vbus.setEnabled(False)
        self.waveform_view.load_percent.setEnabled(False)
        splitter.addWidget(self.waveform_view)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 1050])

        self.scan_button.clicked.connect(self.scan)
        self.fra_button.clicked.connect(self.open_fra)
        self.run_button.clicked.connect(self.run_baseline)
        self.export_button.clicked.connect(self.export)
        self.nominal_bus.toggled.connect(self.invalidate_scan)
        self.bus_v.valueChanged.connect(self.invalidate_scan)
        for spin in (self.duration_ms, self.step_ms, self.load_percent, self.reference_step_v):
            spin.valueChanged.connect(self.invalidate_scenario)
        host.digital_loop_view.inputs_changed.connect(self.invalidate_scan)
        fra.linked_plant_return_requested.connect(self.run_from_fra)
        self._update_actions()

    @staticmethod
    def _spin(minimum, maximum, value, suffix) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setDecimals(3)
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        spin.setSuffix(suffix)
        return spin

    def _update_actions(self) -> None:
        has_scan = self._context is not None
        self.scan_button.setEnabled(not self._busy)
        self.fra_button.setEnabled(not self._busy and has_scan)
        self.run_button.setEnabled(not self._busy and has_scan)
        self.export_button.setEnabled(not self._busy and has_scan)
        self.source_form.setRowVisible(self.bus_v, not self.nominal_bus.isChecked())

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        if not busy and self._pending:
            self._pending = False
            context = self._current_context()
            message = "本次任务未生成结果。可查看 LLC 运行日志后重试。"
            self.status.setText(message if context is None else f"{self._scan_summary(context)}\n{message}")
        self._update_actions()

    def invalidate_scan(self, *_args) -> None:
        if self._context is not None:
            self.fra.clear_linked_plant()
        had_scan = self._inputs is not None
        self._inputs = self._context = None
        self._pending = False
        self.invalidate_scenario()
        if had_scan:
            self.status.setText("LLC 设计、数字控制或扫频工况已改变。请重新扫频。")
        self._update_actions()

    def invalidate_scenario(self, *_args) -> None:
        self._scenario_revision += 1
        self._result = None
        if self.waveform_view.bundle is not None:
            self.waveform_view.invalidate()
        if self._context is not None:
            self.status.setText(self._scan_summary(self._context))

    def _inputs_current(self, inputs: _ScanInput) -> bool:
        if (not isValid(self.host) or self.host._closing or self._inputs is not inputs
                or inputs.stage_revision != self.host._power_stage_revision
                or inputs.digital_revision != self.host.digital_loop_view.input_revision):
            return False
        try:
            return self.host._spec_from_widgets() == inputs.spec
        except (TypeError, ValueError):
            return False

    def _current_context(self) -> _ScanContext | None:
        context = self._context
        return context if context is not None and self._inputs_current(context.inputs) else None

    @staticmethod
    def _scan_summary(context: _ScanContext) -> str:
        sweep = context.sweep
        points = sweep.measurement.frequency_hz
        return (f"扫频工况 {context.inputs.bus_v:.6g} V / 额定负载\n"
                f"稳态 Fsw {sweep.operating_frequency_hz / 1000:.6g} kHz | Vout {sweep.operating_output_v:.6g} V\n"
                f"{len(points)} 点，{points[0]:.6g}–{points[-1]:.6g} Hz\n"
                f"基准控制器 {context.baseline.name} | {context.baseline.source}\n"
                "FRA 裕度采用标称时序估计。时域闭环模拟 ADC 采样、ISR、PWM 影子寄存器写入与装载。")

    def _error(self, message: str, parent=None) -> None:
        show_operation_issue(self.host if parent is None else parent, "LLC Native PWL", message, critical=False)

    def _run(self, message, calculate, ready, current) -> None:
        self._pending = True
        self.status.setText(message)
        calculate._llc_digital_request = True
        calculate._llc_waveform_current = current

        def accept(result):
            self._pending = False
            ready(result)

        self.host._run_worker(message, calculate, accept)

    def scan(self) -> None:
        if self._busy:
            return
        try:
            spec = deepcopy(self.host._spec_from_widgets())
            digital = self.host.digital_loop_view
            options = deepcopy(digital._analysis_options())
            small_options = options["small_signal"]
            loop_options = options["loop"]
            exact_local_controller = getattr(digital, "_solution_map_current_controller", None)
            if loop_options["controller_transfer_function"] is None and exact_local_controller is not None:
                controller = exact_local_controller()
                small_options["sample_time_s"] = controller.sample_time_s
                loop_options["controller_config"] = controller
                loop_options["adc_sampling"] = replace(
                    loop_options["adc_sampling"], control_sample_time_s=controller.sample_time_s,
                )
            sample_rate_hz = 1.0 / small_options["sample_time_s"]
            if not math.isclose(sample_rate_hz, _SAMPLE_RATE_HZ, abs_tol=1e-6, rel_tol=0.0):
                raise ValueError(f"PWL 要求控制器 Fs 为 50 kHz，当前为 {sample_rate_hz / 1000:.9g} kHz。")
            bus_v = spec.vbus_nom_v if self.nominal_bus.isChecked() else self.bus_v.value()
            inputs = _ScanInput(spec, self.host._power_stage_revision, digital.input_revision, bus_v)
            if small_options["vbus_v"] != bus_v or small_options["load_fraction"] != 1.0:
                small_options.pop("series_resistance_ohm", None)
            small_options.update(vbus_v=bus_v, load_fraction=1.0)
            system = self.host.system_analysis
        except (TypeError, ValueError) as exc:
            self._error(str(exc))
            return

        self.invalidate_scan()
        self._inputs = inputs

        def calculate():
            analysis = system if system is not None and system.spec == spec else LLCSystemAnalyzer().analyze(spec)
            small = build_small_signal_analysis(spec, system_analysis=analysis, **small_options)
            loop = build_digital_loop_analysis(small, **loop_options)
            controller, _ = _public_controller(None, loop)
            # Canonicalize the fixed clock after validating the µs field's float round-trip.
            controller = replace(controller, sample_rate_hz=_SAMPLE_RATE_HZ)
            sweep = pwl_workflow.scan_design(spec, loop, bus_v=bus_v)
            return _ScanContext(inputs, loop, sweep, controller)

        def ready(context):
            self._context = context
            self.status.setText(self._scan_summary(context))
            self.host._append_log(f"Native PWL FRA ready: {len(context.sweep.measurement.frequency_hz)} points")
            self.open_fra()

        self._run("正在计算 Native PWL 工作点和扫频…", calculate, ready, lambda: self._inputs_current(inputs))

    def open_fra(self) -> None:
        context = self._current_context()
        if context is None:
            self._error("请先按当前 LLC 设计运行 PWL 扫频。")
            return
        try:
            measurement = context.sweep.measurement
            if not self.fra.has_linked_plant(measurement):
                config = context.loop.controller_config
                pi = (config.kp, config.ti_s) if isinstance(config, PIControllerConfig) else None
                self.fra.set_linked_plant(measurement, context.baseline, pi_parameters=pi)
        except (TypeError, ValueError) as exc:
            self._error(str(exc))
            return
        self.show_workspace("fra")

    def run_baseline(self) -> None:
        self._run_closed_loop()

    def run_from_fra(self) -> None:
        self._run_closed_loop(from_fra=True)

    def _run_closed_loop(self, *, from_fra: bool = False) -> None:
        if self._busy:
            self._error("请等待当前 LLC 任务完成。", self.fra if from_fra else None)
            return
        context = self._current_context()
        parent = self.fra if from_fra else self.host
        if context is None:
            self._error("扫频工况已失效，请从 LLC PWL 页重新扫频。", parent)
            return
        measurement = context.sweep.measurement
        controller = self.fra.linked_plant_controller(measurement) if from_fra else context.baseline
        if controller is None or not controller.implementable:
            self._error("请先在同一次 PWL 扫频的 FRA 工况完成有效的 H(z) 计算。", parent)
            return
        if not math.isclose(controller.sample_rate_hz, _SAMPLE_RATE_HZ, abs_tol=1e-6, rel_tol=0.0):
            self._error("回传的 H(z) 采样率必须与 PWL 的 50 kHz 一致。", parent)
            return
        duration = self.duration_ms.value() * 1e-3
        step_time = self.step_ms.value() * 1e-3
        if not 0.0 < step_time < duration:
            self._error("阶跃时刻必须位于仿真开始和结束之间。", parent)
            return
        options = {
            "duration_s": duration,
            "step_time_s": step_time,
            "load_fraction": self.load_percent.value() / 100.0,
            "reference_step_v": self.reference_step_v.value(),
        }
        self.invalidate_scenario()
        scenario_revision = self._scenario_revision

        def current():
            return (self._current_context() is context and self._scenario_revision == scenario_revision
                    and (not from_fra or self.fra.linked_plant_controller(measurement) == controller))

        def calculate():
            result = pwl_workflow.simulate_design(context.inputs.spec, context.loop, context.sweep, controller, **options)
            return result, pwl_workflow.workflow_waveforms(result)

        def ready(payload):
            result, waveforms = payload
            self._result = result
            self.waveform_view.vbus.setValue(context.inputs.bus_v)
            self.waveform_view.load_percent.setValue(100.0)
            self.waveform_view.set_bundle(waveforms)
            self.waveform_view.group_combo.setCurrentIndex(0)
            self.waveform_view.source_label.setText("\n".join((waveforms.model_name, *waveforms.warnings)))
            self.status.setText(f"{self._scan_summary(context)}\n\n时域闭环 {controller.name}\n"
                                f"{options['step_time_s'] * 1e3:g} ms 后负载 {options['load_fraction'] * 100:g}% | "
                                f"ΔVref {options['reference_step_v']:+g} V\n"
                                f"{len(result.events)} 条调度事件，{len(waveforms.time_s)} 个波形采样点")
            self.host._append_log(f"Native PWL exact H(z) closed loop ready: {controller.name}, {len(result.events)} events")

        if from_fra:
            self.show_workspace("llc")
            self.host.tabs.setCurrentWidget(self)
        self._run("正在运行 Native PWL 时序闭环…", calculate, ready, current)

    def export(self) -> None:
        context = self._current_context()
        if self._busy or context is None:
            return
        result = self._result
        scenario_revision = self._scenario_revision

        def current():
            return self._current_context() is context and self._result is result and self._scenario_revision == scenario_revision

        directory = QFileDialog.getExistingDirectory(self, "导出 Native PWL 数据", str(self.host.output_directory))
        if not directory or self._busy or not current():
            return

        def calculate():
            with tempfile.TemporaryDirectory(prefix="llc-pwl-export-") as temporary:
                root = Path(temporary)
                paths = pwl_workflow.export_workflow(context.sweep, result, root)
                return {str(path.relative_to(root)): path.read_bytes() for path in paths.values()}

        def ready(files):
            try:
                publish_export_files(directory, files)
            except (OSError, ValueError) as exc:
                self._error(str(exc))
                return
            self.status.setText(f"{self._scan_summary(context)}\n已导出 {len(files)} 个文件至 {directory}")

        self._run("正在导出 Native PWL 数据…", calculate, ready, current)


def install_pwl_workflow(host, fra, show_workspace) -> PWLWorkflowView:
    if hasattr(host, "pwl_workflow_view"):
        return host.pwl_workflow_view
    view = PWLWorkflowView(host, fra, show_workspace)
    host.pwl_workflow_view = view
    host.tabs.addTab(view, "LLC Native PWL")
    original_set_busy = host._set_busy

    def set_busy(self, busy, message=""):
        original_set_busy(busy, message)
        view.set_busy(busy)

    host._set_busy = MethodType(set_busy, host)
    return view
