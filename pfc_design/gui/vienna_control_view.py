"""Three-phase Vienna PFC full design/control workspace (V7)."""
from __future__ import annotations

from pathlib import Path
from dataclasses import fields, is_dataclass, replace

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, Signal, QSize
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from llc_design.control.digital_loop import (
    ControllerKind,
    PIControllerConfig,
    PIFControllerConfig,
    TwoP2ZControllerConfig,
)
from llc_design.control.phase_budget import phase_budget
from llc_design.gui import theme
from llc_design.gui.widgets.bode_cursor import BodeCursorMeasurement, format_frequency
from llc_design.gui.widgets.control_block_diagram import (
    BlockSpec,
    ConnectionSpec,
    ControlBlockDiagram,
)
from llc_design.gui.widgets.sense_schematic import AnalogSenseSchematic
from llc_design.i18n import t
from llc_design.user_messages import show_operation_issue
from pfc_design.control.config import (
    ADCTimingConfig,
    DigitalFilterConfig,
    ExternalSenseConfig,
    LoadModel,
)
from pfc_design.vienna import (
    ViennaControlLabAnalysis,
    ViennaControlLabConfig,
    ViennaFirmwareConfig,
    ViennaLineCycleWaveforms,
    ViennaPowerStageConfig,
    ViennaSwitchingWaveforms,
)
from power_codegen import generate_vienna_control_code

from .bode_panel import PFCBodeCurve, SelectableBodePanel
from .inductor_design import PFCInductorDesignEditor, PFCInductorDesignResultView


class _ResultTabs(QTabWidget):
    """Keep a hidden candidate canvas from enlarging the active Bode page."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _index: self.updateGeometry())

    def _active_hint(self, minimum):
        page = self.currentWidget()
        if page is None:
            return super().minimumSizeHint() if minimum else super().sizeHint()
        hint = page.minimumSizeHint() if minimum else page.sizeHint()
        hint = hint.expandedTo(page.minimumSize())
        return QSize(max(0, hint.width()) + 4,
                     max(0, hint.height()) + self.tabBar().sizeHint().height() + 4)

    def minimumSizeHint(self):
        return self._active_hint(True)

    def sizeHint(self):
        return self._active_hint(False)


class ViennaControlLabView(QWidget):
    """Interactive Vienna design page.

    Main control remains a DC-voltage outer loop plus three ABC stationary-frame
    current loops.  Split-bus midpoint balance is deliberately shown as an
    auxiliary path, not as a third main PFC loop.
    """

    analysis_requested = Signal(object)
    config_changed = Signal()
    cancel_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.result = None
        self._busy = False
        self._closed = False
        self._loading = False
        self._source_config = None
        self._display_config = None
        self._syncing_cursor = False

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        # Same compact interaction bar as the LLC/TTPL workspaces.  The old
        # Vienna page used a separate 18 px title row plus a second diagram
        # toolbar, wasting vertical space and making Windows look inconsistent.
        diagram_bar = QHBoxLayout()
        diagram_bar.setSpacing(6)
        diagram_title = QLabel("Vienna PFC 双环 / 中点平衡")
        diagram_title.setStyleSheet(f"font-size:15px;font-weight:600;color:{theme.active_theme().text};")
        diagram_bar.addWidget(diagram_title)
        diagram_hint = QLabel("Vdc 外环 + ABC 电流内环 + Midpoint Balance · 点击模块联动参数/Bode")
        diagram_hint.setStyleSheet(f"color:{theme.active_theme().text_muted};")
        diagram_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        diagram_hint.setMinimumWidth(0)
        diagram_bar.addWidget(diagram_hint)
        diagram_bar.addStretch(1)

        self.run_button = QPushButton("运行分析")
        self.run_button.clicked.connect(self._request)
        self.cancel_button = QPushButton("取消计算")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel_analysis)
        self.codegen_button = QPushButton("生成 C99")
        self.codegen_button.setToolTip("生成 Vienna C99/float32 ControlStep + ISR 模板；不生成 BSP")
        self.codegen_button.clicked.connect(self._generate_c99)
        diagram_bar.addWidget(self.run_button)
        diagram_bar.addWidget(self.cancel_button)
        diagram_bar.addWidget(self.codegen_button)

        self.fit_diagram_button = QPushButton("适应")
        self.actual_diagram_button = QPushButton("100%")
        self.zoom_out_button = QPushButton("−"); self.zoom_out_button.setFixedWidth(34)
        self.zoom_in_button = QPushButton("＋"); self.zoom_in_button.setFixedWidth(34)
        self.fullscreen_diagram_button = QPushButton("全屏")
        self.diagram_toggle = QPushButton(t("隐藏框图"))
        self.diagram_toggle.setCheckable(True); self.diagram_toggle.setChecked(True)
        self.inspector_toggle = QPushButton(t("隐藏参数"))
        self.inspector_toggle.setCheckable(True); self.inspector_toggle.setChecked(True)
        for button in (
            self.fit_diagram_button, self.actual_diagram_button, self.zoom_out_button,
            self.zoom_in_button, self.fullscreen_diagram_button, self.diagram_toggle,
            self.inspector_toggle,
        ):
            diagram_bar.addWidget(button)
        root.addLayout(diagram_bar)

        # Feed-forward is a parallel input to the modulator, not a series
        # block in the current-controller path.  Give each input its own port.
        self._diagram_blocks = [
            BlockSpec("vsum", "Σ Vdc", "Vdc* − Vdc", 20, 0, 86, 52),
            BlockSpec("voltage_controller", "Voltage PI / PIF / 2P2Z", "Cv(z) · 10 kHz", 126, 0, 154, 52, "controller"),
            BlockSpec("gcmd", "Gcmd", "conductance", 300, 0, 110, 52, "modulator"),
            BlockSpec("references", "3φ Current Ref", "Gcmd × Vabc", 430, 0, 146, 52, "modulator"),
            BlockSpec("feedforward", "Vabc + R/L FF", "voltage-drop FF", 624, 0, 138, 52, "modulator"),

            BlockSpec("current_controller", "ABC Current PI/PIF/2P2Z", "CiA/B/C · 50 kHz", 430, 110, 174, 52, "controller"),
            BlockSpec("modulator", "Vienna Modulator", "THI; FF − PI − balance", 782, 110, 150, 52, "modulator"),
            BlockSpec("plant", "Vienna Plant", "OUT: Iabc / Vdc±", 952, 110, 138, 52, "plant"),

            BlockSpec("bus_sense", "Vdc± Sense / ADC", "IN: plant Vdc±", 20, 220, 146, 52, "sense"),
            BlockSpec("phase_voltage_sense", "Vabc Sense / ADC", "IN: external grid Vabc", 260, 220, 150, 52, "sense"),
            BlockSpec("current_sense", "Iabc Sense / ADC", "IN: plant Iabc", 624, 220, 150, 52, "sense"),
            BlockSpec("balance", "Midpoint Balance", "ΔVdc → Cbal(z)", 794, 220, 150, 52, "aux"),
        ]
        self._diagram_connections = [
            ConnectionSpec("vsum", "voltage_controller"),
            ConnectionSpec("voltage_controller", "gcmd"),
            ConnectionSpec("gcmd", "references", "Gcmd"),
            ConnectionSpec("references", "current_controller", "Iabc*"),
            ConnectionSpec("current_controller", "modulator", "−Δmabc"),
            ConnectionSpec("modulator", "plant", "mabc"),
            ConnectionSpec("phase_voltage_sense", "references", "Vabc", source_port=("top", 0.5),
                           target_port=("bottom", 0.2), via=((335, 80), (459.2, 80))),
            ConnectionSpec("phase_voltage_sense", "feedforward", "Vabc", source_port=("top", 0.9),
                           target_port=("bottom", 0.8), via=((395, 100), (614, 100), (614, 68), (734.4, 68))),
            ConnectionSpec("references", "feedforward", "Iabc*"),
            ConnectionSpec("feedforward", "modulator", "FF", source_port=("bottom", 0.5),
                           target_port=("top", 0.5), via=((693, 80), (857, 80))),
            ConnectionSpec("current_sense", "current_controller", "Iabc meas", True),
            ConnectionSpec("bus_sense", "vsum", "Vdc meas", True),
            ConnectionSpec("bus_sense", "balance", "ΔVdc", source_port=("bottom", 0.5),
                           target_port=("bottom", 0.5), via=((93, 300), (869, 300))),
            ConnectionSpec("balance", "modulator", "−balance"),
            ConnectionSpec("plant", "current_sense", "Iabc", source_port=("bottom", 0.3),
                           target_port=("bottom", 0.5), via=((993.4, 334), (699, 334))),
            ConnectionSpec("plant", "bus_sense", "Vdc±", source_port=("bottom", 0.7),
                           target_port=("left", 0.5), via=((1048.6, 368), (0, 368), (0, 246))),
        ]
        self.diagram = ControlBlockDiagram()
        self.diagram.setMinimumHeight(150)
        self.diagram.setMaximumHeight(280)
        self.diagram.set_diagram(self._diagram_blocks, self._diagram_connections)
        self.diagram.block_selected.connect(self._diagram_selected)
        root.addWidget(self.diagram)
        self.fit_diagram_button.clicked.connect(self.diagram.fit_to_view)
        self.actual_diagram_button.clicked.connect(self.diagram.actual_size)
        self.zoom_out_button.clicked.connect(self.diagram.zoom_out)
        self.zoom_in_button.clicked.connect(self.diagram.zoom_in)
        self.fullscreen_diagram_button.clicked.connect(self._open_diagram_fullscreen)
        self.diagram_toggle.toggled.connect(self._toggle_diagram)

        self.splitter = QSplitter()
        self.splitter.setChildrenCollapsible(True)
        self.splitter.setHandleWidth(5)
        self.splitter.addWidget(self._build_inputs())
        self.splitter.addWidget(self._build_results())
        self.splitter.setSizes([345, 1200])
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        root.addWidget(self.splitter, 1)
        self.inspector_toggle.toggled.connect(self._toggle_inspector)
        self.input_tabs.currentChanged.connect(self._input_tab_changed)
        for widget in self.input_tabs.findChildren(QDoubleSpinBox):
            widget.valueChanged.connect(self._source_changed)
        for widget in self.input_tabs.findChildren(QComboBox):
            widget.currentIndexChanged.connect(self._source_changed)
        for widget in self.input_tabs.findChildren(QCheckBox):
            widget.toggled.connect(self._source_changed)
        self.codegen_button.setEnabled(False)
        self._update_rate_labels()
        from pfc_design.vienna.workspace_ui import install_workspace
        install_workspace(self)
        self._workflow_layout_state = None
        self._diagram_layout_state = None
        self.tabs.currentChanged.connect(self._result_tab_changed)

    def _result_tab_changed(self, _index: int) -> None:
        """Reserve the work area for candidate controls and plots at laptop sizes."""
        workflow = self.tabs.currentWidget() is self.solution_map_view.parentWidget()
        bode_page = self.tabs.currentWidget() in (self.bi, self.bv, self.bb, self.bs)
        # Stacked waveforms and candidate comparisons need the diagram's
        # vertical space. Restore the user's choice on returning to a Bode page.
        if not bode_page and self._diagram_layout_state is None:
            self._diagram_layout_state = self.diagram_toggle.isChecked()
            self.diagram_toggle.setChecked(False)
        elif bode_page and self._diagram_layout_state is not None:
            visible = self._diagram_layout_state
            self._diagram_layout_state = None
            self.diagram_toggle.setChecked(visible)
        if workflow and self._workflow_layout_state is None:
            self._workflow_layout_state = self.inspector_toggle.isChecked()
            self.inspector_toggle.setChecked(False)
        elif not workflow and self._workflow_layout_state is not None:
            visible = self._workflow_layout_state
            self._workflow_layout_state = None
            self.inspector_toggle.setChecked(visible)
        self.bode_status.setVisible(bode_page)

    def _toggle_diagram(self, visible: bool) -> None:
        self.diagram.setVisible(bool(visible))
        self.diagram_toggle.setText(t("隐藏框图") if visible else t("显示框图"))
        if visible:
            self.diagram.fit_to_view()

    def _toggle_inspector(self, visible: bool) -> None:
        total = max(sum(self.splitter.sizes()), 900)
        if visible:
            width = min(345, max(300, total // 4))
            self.splitter.setSizes([width, max(total - width, 500)])
            self.inspector_toggle.setText("隐藏参数")
        else:
            self.splitter.setSizes([0, total])
            self.inspector_toggle.setText("显示参数")

    def _open_diagram_fullscreen(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Three-Phase Vienna PFC 控制信号链 — 全屏")
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        bar = QHBoxLayout()
        title = QLabel("Vienna：Vdc 外环 + ABC 电流内环 + Midpoint Balance")
        title.setStyleSheet(f"font-size:18px;font-weight:700;color:{theme.active_theme().text_strong};")
        bar.addWidget(title); bar.addStretch(1)
        big = ControlBlockDiagram(dialog)
        for text, slot in (("适应窗口", big.fit_to_view), ("100%", big.actual_size), ("−", big.zoom_out), ("＋", big.zoom_in)):
            button = QPushButton(text); button.clicked.connect(slot); bar.addWidget(button)
        close = QPushButton(t("关闭")); close.clicked.connect(dialog.accept); bar.addWidget(close)
        layout.addLayout(bar)
        big.set_diagram(list(self._diagram_blocks), list(self._diagram_connections))
        if self.diagram.selected_key and big.has_block(self.diagram.selected_key):
            big.select_block(self.diagram.selected_key)
        big.block_selected.connect(
            lambda key: (self.diagram.select_block(key, emit=False), self._diagram_selected(key)))
        layout.addWidget(big, 1)
        dialog.resize(1600, 900)
        dialog.setWindowState(dialog.windowState() | Qt.WindowState.WindowMaximized)
        dialog.exec()

    @staticmethod
    def _spin(lo, hi, dec, val, suffix=""):
        w = QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setDecimals(dec)
        w.setValue(val)
        w.setSuffix(suffix)
        w.setKeyboardTracking(False)
        return w

    def _build_inputs(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        self.input_tabs = QTabWidget()
        self.input_tabs.addTab(self._stage_tab(), "功率级")
        self.input_tabs.addTab(self._control_tab(), "双环 / Balance")
        self.input_tabs.addTab(self._sense_tab(), "8 路采样链")
        self.inductor_editor = PFCInductorDesignEditor(
            "vienna", self._inductor_context, self._apply_inductor_design)
        self._inductor_input_index = self.input_tabs.addTab(self.inductor_editor, "电感设计")
        self.inductor_editor.design_completed.connect(self._inductor_design_ready)
        self.inductor_editor.reference_completed.connect(self._inductor_reference_ready)
        self.inductor_editor.design_invalidated.connect(self._inductor_design_invalidated)
        for widget in (self.vll, self.vdc, self.pout, self.fsw):
            widget.valueChanged.connect(self.inductor_editor.stage_context_changed)
        layout.addWidget(self.input_tabs)
        layout.addStretch(1)
        scroll.setWidget(container)
        scroll.setMinimumWidth(300)
        scroll.setMaximumWidth(430)
        return scroll

    def _stage_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        group = QGroupBox("Three-Phase Vienna Power Stage")
        form = QFormLayout(group)
        self.vll = self._spin(50, 1000, 2, 400, " V")
        self.line_hz = self._spin(40, 70, 2, 50, " Hz")
        self.vdc = self._spin(100, 1500, 2, 700, " V")
        self.pout = self._spin(100, 200000, 1, 10000, " W")
        self.fsw = self._spin(5, 500, 2, 65, " kHz")
        self.lphase = self._spin(1, 10000, 2, 600, " µH")
        self.rphase = self._spin(0, 5000, 2, 80, " mΩ")
        self.cplus = self._spin(1, 100000, 1, 680, " µF")
        self.cminus = self._spin(1, 100000, 1, 680, " µF")
        self.modlim = self._spin(.1, 1, 4, .96)
        self.minpulse = self._spin(0, 100, 4, 0, " µs")
        self.sw_angle = self._spin(0, 360, 2, 30, "°")
        self.mid_init = self._spin(-100, 100, 3, 4, " V")
        self.load = QComboBox()
        self.load.addItem("恒功率后级", LoadModel.CONSTANT_POWER)
        self.load.addItem("电阻负载", LoadModel.RESISTIVE)
        for label, widget in [
            ("输入线电压 RMS", self.vll), ("电网频率", self.line_hz),
            ("总 DC Bus", self.vdc), ("输出功率", self.pout),
            ("开关频率", self.fsw), ("每相 Boost L", self.lphase),
            ("每相串联 R", self.rphase), ("上母线电容", self.cplus),
            ("下母线电容", self.cminus), ("调制度上限", self.modlim),
            ("最小有效脉宽", self.minpulse), ("开关波形相位", self.sw_angle),
            ("初始中点不平衡 ΔV", self.mid_init), ("负载模型", self.load),
        ]:
            form.addRow(label, widget)
        layout.addWidget(group)
        layout.addStretch(1)
        return page

    def _controller_group(self, title, defaults):
        kp0, ti_ms0, outmin, outmax = defaults
        group = QGroupBox(title)
        form = QFormLayout(group)
        kind = QComboBox()
        kind.addItem("PI", ControllerKind.PI)
        kind.addItem("PIF", ControllerKind.PIF)
        kind.addItem("2P2Z", ControllerKind.TWO_P_TWO_Z)
        fields = {
            "kind": kind,
            "kp": self._spin(0, 1e4, 8, kp0),
            "ti": self._spin(.001, 1e5, 5, ti_ms0, " ms"),
            "fc": self._spin(.1, 1e6, 2, 3000, " Hz"),
            "b0": self._spin(-1e6, 1e6, 9, 0), "b1": self._spin(-1e6, 1e6, 9, 0),
            "b2": self._spin(-1e6, 1e6, 9, 0), "a1": self._spin(-10, 10, 9, 0),
            "a2": self._spin(-10, 10, 9, 0), "min": outmin, "max": outmax,
        }
        for label, key in [
            ("类型", "kind"), ("Kp", "kp"), ("Ti", "ti"), ("PIF Fc", "fc"),
            ("b0", "b0"), ("b1", "b1"), ("b2", "b2"),
            ("a1_den", "a1"), ("a2_den", "a2"),
        ]:
            form.addRow(label, fields[key])

        def update():
            k = kind.currentData()
            pi = k in (ControllerKind.PI, ControllerKind.PIF)
            fields["kp"].setEnabled(pi)
            fields["ti"].setEnabled(pi)
            fields["fc"].setEnabled(k == ControllerKind.PIF)
            for key in ("b0", "b1", "b2", "a1", "a2"):
                fields[key].setEnabled(k == ControllerKind.TWO_P_TWO_Z)

        kind.currentIndexChanged.connect(update)
        update()
        return group, fields

    def _control_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        gc, self.cc = self._controller_group("ABC 相电流内环 50 kHz", (.02, .25, -.45, .45))
        gv, self.vc = self._controller_group("DC 总线电压外环 10 kHz", (2e-5, 80, 0, .30))
        gb, self.bc = self._controller_group("DC Midpoint Balance 10 kHz（辅助）", (.001, 20, -.08, .08))
        self._controller_groups = (gc, gv, gb)
        layout.addWidget(gc)
        layout.addWidget(gv)
        layout.addWidget(gb)

        group = QGroupBox("多速率 / Vienna Modulator")
        form = QFormLayout(group)
        self.current_rate = self._spin(.1, 1000, 6, 50, " kHz")
        self.voltage_rate = self._spin(.1, 1000, 6, 10, " kHz")
        self.balance_rate = self._spin(.1, 1000, 6, 10, " kHz")
        self.reference_rate = self._spin(.1, 1000, 6, 25, " kHz")
        for label, widget in (("Current firmware rate", self.current_rate), ("Voltage firmware rate", self.voltage_rate),
                              ("Balance firmware rate", self.balance_rate), ("Reference firmware rate", self.reference_rate)):
            form.addRow(label, widget)
        self.balance_limit = self._spin(.001, .5, 4, .08)
        self.mid_gain = self._spin(.1, 500, 3, 30, " A/pu")
        self.current_delay = self._spin(0, 100, 3, 9, " µs")
        self.third_harmonic = QCheckBox("启用 Third-Harmonic / common-mode injection")
        self.third_harmonic.setChecked(True)
        self.inductor_ff = QCheckBox("启用 R·I + L·dI/dt 电感压降前馈")
        self.inductor_ff.setChecked(True)
        form.addRow("Balance injection limit", self.balance_limit)
        form.addRow("Midpoint local plant gain", self.mid_gain)
        form.addRow("Current compute+PWM delay", self.current_delay)
        form.addRow(self.third_harmonic)
        form.addRow(self.inductor_ff)
        layout.addWidget(group)
        layout.addStretch(1)
        return page

    def _sense_group(self, title, gain, sample_khz, *, source_label, front_label):
        group = QGroupBox(title)
        form = QFormLayout(group)
        schematic = AnalogSenseSchematic(title=f"{title}：硬件与数字采样链")
        schematic.set_labels(
            source=source_label,
            front=front_label,
            amp="Buffer / OpAmp\nGain + GBW",
            rc="External RC\nRout / Cadc",
            adc="ADC S/H\nFilter / Scale",
        )
        form.addRow(schematic)
        fields = {
            "gain": self._spin(1e-9, 1000, 9, gain, " V/unit"),
            "bw": self._spin(.1, 1e5, 2, 1500, " kHz"),
            "r": self._spin(0, 1e7, 2, 220, " Ω"),
            "c": self._spin(0, 1e6, 4, 2, " nF"),
            "sample": self._spin(.1, 1000, 3, sample_khz, " kHz"),
            "alpha": self._spin(.000001, 1, 6, 1),
        }
        for label, key in [
            ("前端增益", "gain"), ("运放带宽", "bw"), ("ADC 串联 R", "r"),
            ("ADC 对地 C", "c"), ("采样率", "sample"), ("数字 LPF α", "alpha"),
        ]:
            form.addRow(label, fields[key])
        return group, fields

    def _sense_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.lock_abc = QCheckBox("锁定 ABC 三相参数（硬件滤波共用；关闭后启用增益/偏置失配诊断）")
        self.lock_abc.setChecked(True)
        layout.addWidget(self.lock_abc)

        gi, self.si = self._sense_group(
            "Ia / Ib / Ic Current Sense", .03, 50,
            source_label="Ia / Ib / Ic", front_label="3 × Current Sensor")
        gv, self.sv = self._sense_group(
            "Va / Vb / Vc Voltage Sense", 1 / 180, 50,
            source_label="Va / Vb / Vc", front_label="3 × HV Divider")
        gb, self.sb = self._sense_group(
            "Vdc+ / Vdc- Split Bus Sense", 1600 / (117000 + 1600), 10,
            source_label="Vdc+ / Vdc-", front_label="2 × HV Divider")
        layout.addWidget(gi)
        layout.addWidget(gv)
        layout.addWidget(gb)

        self.mismatch_group = QGroupBox("通道失配诊断（仅在 ABC 解锁时生效）")
        form = QFormLayout(self.mismatch_group)
        self.i_gain = [self._spin(80, 120, 4, 100, "%") for _ in range(3)]
        self.i_off = [self._spin(-10, 10, 6, 0, " A") for _ in range(3)]
        self.v_gain = [self._spin(80, 120, 4, 100, "%") for _ in range(3)]
        self.v_off = [self._spin(-20, 20, 6, 0, " V") for _ in range(3)]
        self.bus_gain = [self._spin(80, 120, 4, 100, "%") for _ in range(2)]
        self.bus_off = [self._spin(-20, 20, 6, 0, " V") for _ in range(2)]
        for idx, ph in enumerate("ABC"):
            row = QWidget(); r = QHBoxLayout(row); r.setContentsMargins(0, 0, 0, 0)
            r.addWidget(QLabel("Gain")); r.addWidget(self.i_gain[idx]); r.addWidget(QLabel("Offset")); r.addWidget(self.i_off[idx])
            form.addRow(f"I{ph}", row)
        for idx, ph in enumerate("ABC"):
            row = QWidget(); r = QHBoxLayout(row); r.setContentsMargins(0, 0, 0, 0)
            r.addWidget(QLabel("Gain")); r.addWidget(self.v_gain[idx]); r.addWidget(QLabel("Offset")); r.addWidget(self.v_off[idx])
            form.addRow(f"V{ph}", row)
        for idx, name in enumerate(("Vdc+", "Vdc-")):
            row = QWidget(); r = QHBoxLayout(row); r.setContentsMargins(0, 0, 0, 0)
            r.addWidget(QLabel("Gain")); r.addWidget(self.bus_gain[idx]); r.addWidget(QLabel("Offset")); r.addWidget(self.bus_off[idx])
            form.addRow(name, row)
        self.mismatch_group.setEnabled(False)
        self.lock_abc.toggled.connect(lambda checked: self.mismatch_group.setEnabled(not checked))
        layout.addWidget(self.mismatch_group)
        layout.addStretch(1)
        return page

    def _inductor_context(self) -> dict[str, float]:
        return {
            "input_rms_v": self.vll.value(),
            "bus_voltage_v": self.vdc.value(),
            "output_power_w": self.pout.value(),
            "switching_frequency_hz": self.fsw.value() * 1e3,
            "target_inductance_uh": self.lphase.value(),
            "recommended_core_count": 5,
        }

    def _inductor_reference_ready(self, result) -> None:
        self.inductor_result_view.set_reference_result(result)
        self.tabs.setCurrentIndex(self._inductor_result_index)

    def _inductor_design_invalidated(self) -> None:
        if hasattr(self, "inductor_result_view"):
            self.inductor_result_view.clear_result()

    def _inductor_design_ready(self, result) -> None:
        self.inductor_result_view.set_result(result)
        self.tabs.setCurrentIndex(self._inductor_result_index)

    def _apply_inductor_design(self, result) -> None:
        from pfc_design.magnetics import FerriteInductorResult
        from .inductor_design import apply_stage_inductor_values
        if isinstance(result, FerriteInductorResult):
            l_uh = result.inductance_h * 1e6
            r_mohm = (result.copper_loss_w / max(result.phase_current_rms_a ** 2, 1e-18)) * 1e3
            apply_stage_inductor_values(self.lphase, self.rphase, l_uh, r_mohm)
            QMessageBox.information(
                self, "Vienna 相电感参数已应用",
                f"Ferrite Phase L = {self.lphase.value():.3f} µH\n"
                f"Estimated DCR from copper loss = {self.rphase.value():.3f} mΩ\n"
                f"Inductor-self loss = {result.total_inductor_loss_w:.3f} W "
                f"(not converter system loss)\n\n"
                "已写回 Vienna 功率级；建议重新运行完整分析。")
            return
        apply_stage_inductor_values(self.lphase, self.rphase, result.l_full_load_peak_uh, result.rdc_hot_ohm * 1e3)
        QMessageBox.information(
            self, "Vienna 相电感参数已应用",
            f"Phase L = {self.lphase.value():.3f} µH\n"
            f"Phase DCR(@{result.request.copper_temperature_c:.0f}°C) = {self.rphase.value():.3f} mΩ\n\n"
            "已写回 Vienna 功率级；建议重新运行完整分析。")

    def _input_tab_changed(self, index: int) -> None:
        if index == getattr(self, "_inductor_input_index", -1) and hasattr(self, "tabs"):
            self.tabs.setCurrentIndex(self._inductor_result_index)

    def _build_results(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.cursor = QLabel("Bode 光标：主环路默认仅显示系统开环；点击框图环节可聚焦对应传递函数。")
        self.cursor.setWordWrap(True)
        _t = theme.active_theme()
        self.cursor.setStyleSheet(f"QLabel {{padding:5px 7px;border:1px solid {_t.border_card};border-radius:5px;background:{_t.card_bg};color:{_t.text};}}")
        self.budget = QLabel("Phase budget：拖动光标查看当前频率的幅相贡献。")
        self.budget.setWordWrap(True)
        self.budget.setStyleSheet(f"QLabel {{padding:5px 7px;border:1px solid {_t.border_card};border-radius:5px;background:{_t.card_bg_alt};color:{_t.text};}}")
        status_row.addWidget(self.cursor, 1); status_row.addWidget(self.budget, 2)
        # Long cursor/phase-budget evidence must stay reachable without
        # stealing an unbounded number of rows from the actual Bode canvas.
        status_page = QWidget()
        status_page.setLayout(status_row)
        status_row.setContentsMargins(0, 0, 0, 0)
        self.bode_status = QScrollArea()
        self.bode_status.setWidgetResizable(True)
        self.bode_status.setFixedHeight(56)
        self.bode_status.setWidget(status_page)
        layout.addWidget(self.bode_status)

        self.tabs = _ResultTabs()
        self.tabs.setDocumentMode(True)
        self.bi = SelectableBodePanel("Vienna Phase-A Current Loop")
        self.bv = SelectableBodePanel("Vienna DC Voltage Loop")
        self.bb = SelectableBodePanel("Vienna Midpoint Balance Loop")
        self.bs = SelectableBodePanel("Vienna Sensor Chains")
        for bode in (self.bi, self.bv, self.bb, self.bs):
            # Reserve a usable two-axis chart at 720p; the diagram yields its
            # optional height before labels are squeezed out of the canvas.
            bode.canvas.setMinimumHeight(220)
            bode.responsive_layout = True
            bode.figure.set_layout_engine("tight")
            bode.cursor_changed.connect(self._cursor_changed)
        self.tabs.addTab(self.bi, "Current Bode")
        self.tabs.addTab(self.bv, "Vdc Bode")
        self.tabs.addTab(self.bb, "Balance Bode")
        self.tabs.addTab(self.bs, "Sampling Bode")
        self.inductor_result_view = PFCInductorDesignResultView("Vienna PFC Phase Inductor")
        self._inductor_result_index = self.tabs.addTab(self.inductor_result_view, "电感设计")

        self.fac, self.cac = self._figtab("3φ AC Cycle")
        self.fbus, self.cbus = self._figtab("Split Bus / Control")
        self.fsw_fig, self.csw = self._figtab("Switching Workpoint")
        self.fsec, self.csec = self._figtab("Sector Analyzer")
        self.fharm, self.charm = self._figtab("PF / THD")
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.tabs.addTab(self.summary, "Summary")
        from .pll_comparison_view import PLLComparisonView
        self.pll_comparison = PLLComparisonView()
        # Only the parameter sidebar scrolls. A Matplotlib canvas nested inside
        # an outer QScrollArea can crash during native Qt paint on tab switches.
        pll_layout = self.pll_comparison.layout()
        items = []
        while pll_layout.count():
            items.append(pll_layout.takeAt(0))
        pll_parameters = QWidget()
        pll_parameters_layout = QVBoxLayout(pll_parameters)
        for item in items:
            if item.widget() is self.pll_comparison.tabs:
                continue
            if item.widget() is not None:
                pll_parameters_layout.addWidget(item.widget())
            elif item.layout() is not None:
                pll_parameters_layout.addLayout(item.layout())
        pll_scroll = QScrollArea()
        pll_scroll.setWidgetResizable(True)
        pll_scroll.setWidget(pll_parameters)
        pll_splitter = QSplitter()
        pll_splitter.addWidget(pll_scroll)
        pll_splitter.addWidget(self.pll_comparison.tabs)
        pll_splitter.setSizes([350, 650])
        pll_layout.addWidget(pll_splitter)
        self.tabs.addTab(self.pll_comparison, "PLL 对比 / C99")
        from .three_phase_performance_view import ThreePhasePerformanceView
        self.performance = ThreePhasePerformanceView()
        self.tabs.addTab(self.performance, "电流应力 / 器件电感电容损耗")
        layout.addWidget(self.tabs, 1)
        return page

    def _figtab(self, title):
        page = QWidget()
        layout = QVBoxLayout(page)
        fig = Figure(figsize=(11, 8))
        canvas = FigureCanvasQTAgg(fig)
        layout.addWidget(canvas)
        self.tabs.addTab(page, title)
        return fig, canvas

    def _ctrl(self, fields, rate):
        kind = fields["kind"].currentData()
        ts = 1.0 / rate
        if kind == ControllerKind.PI:
            return PIControllerConfig(fields["kp"].value(), fields["ti"].value() * 1e-3, ts, fields["min"], fields["max"])
        if kind == ControllerKind.PIF:
            return PIFControllerConfig(fields["kp"].value(), fields["ti"].value() * 1e-3, fields["fc"].value(), ts, fields["min"], fields["max"])
        return TwoP2ZControllerConfig(
            fields["b0"].value(), fields["b1"].value(), fields["b2"].value(),
            fields["a1"].value(), fields["a2"].value(), ts, fields["min"], fields["max"])

    def _sense(self, title, fields):
        timing = ADCTimingConfig(
            sample_rate_hz=fields["sample"].value() * 1e3,
            adc_clock_hz=60e6,
            acquisition_time_s=300e-9,
            # ADC/SOC belongs to the sensing chain.  Controller computation and
            # PWM-update delays are modelled once in the firmware/PWM block;
            # keeping ADCTiming defaults here would count the same delay twice.
            computation_delay_s=0.0,
            pwm_update_delay_s=0.0,
            digital_filter=DigitalFilterConfig(fields["alpha"].value()),
        )
        return ExternalSenseConfig(
            name=title,
            front_end_gain_v_per_unit=fields["gain"].value(),
            amplifier_bandwidth_hz=fields["bw"].value() * 1e3,
            output_resistance_ohm=fields["r"].value(),
            adc_capacitance_f=fields["c"].value() * 1e-9,
            timing=timing,
        )

    @staticmethod
    def _percent_tuple(fields):
        return tuple(float(w.value()) / 100.0 for w in fields)

    @staticmethod
    def _value_tuple(fields):
        return tuple(float(w.value()) for w in fields)

    def _ui_config(self):
        stage = ViennaPowerStageConfig(
            line_line_rms_v=self.vll.value(), line_frequency_hz=self.line_hz.value(),
            bus_voltage_v=self.vdc.value(), output_power_w=self.pout.value(),
            switching_frequency_hz=self.fsw.value() * 1e3,
            boost_inductance_h=self.lphase.value() * 1e-6,
            phase_series_resistance_ohm=self.rphase.value() * 1e-3,
            upper_bus_capacitance_f=self.cplus.value() * 1e-6,
            lower_bus_capacitance_f=self.cminus.value() * 1e-6,
            load_model=LoadModel(self.load.currentData()), modulation_limit=self.modlim.value(),
            minimum_effective_pulse_s=self.minpulse.value() * 1e-6,
        )
        fw = ViennaFirmwareConfig(
            current_loop_rate_hz=self.current_rate.value()*1e3,
            voltage_loop_rate_hz=self.voltage_rate.value()*1e3,
            balance_loop_rate_hz=self.balance_rate.value()*1e3,
            reference_rate_hz=self.reference_rate.value()*1e3,
            current_computation_delay_s=self.current_delay.value() * 1e-6,
            pwm_update_delay_s=0.0,
            balance_injection_limit=self.balance_limit.value(),
            midpoint_current_gain_a_per_pu=self.mid_gain.value(),
            third_harmonic_injection_enabled=self.third_harmonic.isChecked(),
            inductor_voltage_drop_feedforward_enabled=self.inductor_ff.isChecked(),
        )
        locked = self.lock_abc.isChecked()
        return ViennaControlLabConfig(
            power_stage=stage,
            firmware=fw,
            current_controller=self._ctrl(self.cc, fw.current_loop_rate_hz),
            voltage_controller=self._ctrl(self.vc, fw.voltage_loop_rate_hz),
            balance_controller=self._ctrl(self.bc, fw.balance_loop_rate_hz),
            phase_current_sense=self._sense("Vienna current", self.si),
            phase_voltage_sense=self._sense("Vienna phase voltage", self.sv),
            split_bus_sense=self._sense("Vienna split bus", self.sb),
            switching_line_angle_deg=self.sw_angle.value(),
            initial_midpoint_imbalance_v=self.mid_init.value(),
            phase_current_gain_scale=(1.0, 1.0, 1.0) if locked else self._percent_tuple(self.i_gain),
            phase_current_offset_a=(0.0, 0.0, 0.0) if locked else self._value_tuple(self.i_off),
            phase_voltage_gain_scale=(1.0, 1.0, 1.0) if locked else self._percent_tuple(self.v_gain),
            phase_voltage_offset_v=(0.0, 0.0, 0.0) if locked else self._value_tuple(self.v_off),
            split_bus_gain_scale=(1.0, 1.0) if locked else self._percent_tuple(self.bus_gain),
            split_bus_offset_v=(0.0, 0.0) if locked else self._value_tuple(self.bus_off),
        )

    @staticmethod
    def _merge_display_edits(source, displayed, edited):
        # Preserve exact loaded numbers and all unexposed fields. Only actual
        # widget changes replace authoritative values, including nested models.
        if displayed == edited:
            return source
        if is_dataclass(source) and type(source) is type(displayed) is type(edited):
            return replace(source, **{item.name: ViennaControlLabView._merge_display_edits(
                getattr(source, item.name), getattr(displayed, item.name), getattr(edited, item.name))
                for item in fields(source)})
        return edited

    def _config(self):
        edited = self._ui_config()
        if self._source_config is None:
            return edited
        merged = self._merge_display_edits(self._source_config, self._display_config, edited)
        if (edited.firmware.current_computation_delay_s != self._display_config.firmware.current_computation_delay_s):
            # One visible total owns both hidden delay terms. Editing that
            # total must not retain the old PWM term a second time.
            merged = replace(merged, firmware=replace(merged.firmware,
                current_computation_delay_s=edited.firmware.current_computation_delay_s,
                pwm_update_delay_s=0.0))
        return merged

    def _config_assignments(self, config):
        from pfc_design.vienna.workspace import validate_config
        validate_config(config)
        stage, fw = config.power_stage, config.firmware
        pairs = [(self.vll,stage.line_line_rms_v),(self.line_hz,stage.line_frequency_hz),
                 (self.vdc,stage.bus_voltage_v),(self.pout,stage.output_power_w),
                 (self.fsw,stage.switching_frequency_hz/1e3),(self.lphase,stage.boost_inductance_h*1e6),
                 (self.rphase,stage.phase_series_resistance_ohm*1e3),
                 (self.cplus,stage.upper_bus_capacitance_f*1e6),(self.cminus,stage.lower_bus_capacitance_f*1e6),
                 (self.modlim,stage.modulation_limit),(self.minpulse,stage.minimum_effective_pulse_s*1e6),
                 (self.sw_angle,config.switching_line_angle_deg),(self.mid_init,config.initial_midpoint_imbalance_v),
                 (self.current_rate,fw.current_loop_rate_hz/1e3),(self.voltage_rate,fw.voltage_loop_rate_hz/1e3),
                 (self.balance_rate,fw.balance_loop_rate_hz/1e3),(self.reference_rate,fw.reference_rate_hz/1e3),
                 (self.current_delay,(fw.current_computation_delay_s+fw.pwm_update_delay_s)*1e6),
                 (self.balance_limit,fw.balance_injection_limit),(self.mid_gain,fw.midpoint_current_gain_a_per_pu)]
        for controller, widgets in ((config.current_controller,self.cc),(config.voltage_controller,self.vc),(config.balance_controller,self.bc)):
            if isinstance(controller,(PIControllerConfig,PIFControllerConfig)):
                pairs.extend(((widgets['kp'],controller.kp),(widgets['ti'],controller.ti_s*1e3)))
                if isinstance(controller,PIFControllerConfig):pairs.append((widgets['fc'],controller.lpf_cutoff_hz))
            else:
                pairs.extend((widgets[key],getattr(controller,key if key not in ('a1','a2') else key)) for key in ('b0','b1','b2','a1','a2'))
        for sense, widgets in ((config.phase_current_sense,self.si),(config.phase_voltage_sense,self.sv),(config.split_bus_sense,self.sb)):
            pairs.extend(((widgets['gain'],sense.front_end_gain_v_per_unit),(widgets['bw'],sense.amplifier_bandwidth_hz/1e3),
                          (widgets['r'],sense.output_resistance_ohm),(widgets['c'],sense.adc_capacitance_f*1e9),
                          (widgets['sample'],sense.timing.sample_rate_hz/1e3),(widgets['alpha'],sense.timing.digital_filter.alpha)))
        for widgets,values,scale in ((self.i_gain,config.phase_current_gain_scale,100),(self.i_off,config.phase_current_offset_a,1),
                (self.v_gain,config.phase_voltage_gain_scale,100),(self.v_off,config.phase_voltage_offset_v,1),
                (self.bus_gain,config.split_bus_gain_scale,100),(self.bus_off,config.split_bus_offset_v,1)):
            pairs.extend((widget,value*scale) for widget,value in zip(widgets,values))
        for widget,value in pairs:
            if not widget.minimum() <= value <= widget.maximum():
                raise ValueError(f"Loaded value {value:.17g} lies outside the Vienna editor range [{widget.minimum()}, {widget.maximum()}]")
        return pairs

    def set_config(self, config, *, assignments=None):
        pairs = self._config_assignments(config) if assignments is None else assignments
        self._loading = True
        try:
            for widget,value in pairs:widget.setValue(value)
            self.load.setCurrentIndex(self.load.findData(config.power_stage.load_model))
            for controller,widgets in ((config.current_controller,self.cc),(config.voltage_controller,self.vc),(config.balance_controller,self.bc)):
                kind = ControllerKind.PIF if isinstance(controller,PIFControllerConfig) else ControllerKind.PI if isinstance(controller,PIControllerConfig) else ControllerKind.TWO_P_TWO_Z
                widgets['kind'].setCurrentIndex(widgets['kind'].findData(kind))
                widgets['min']=controller.output_min;widgets['max']=controller.output_max
            self.third_harmonic.setChecked(config.firmware.third_harmonic_injection_enabled)
            self.inductor_ff.setChecked(config.firmware.inductor_voltage_drop_feedforward_enabled)
            locked=(config.phase_current_gain_scale==(1.,1.,1.) and config.phase_voltage_gain_scale==(1.,1.,1.)
                    and config.split_bus_gain_scale==(1.,1.) and not any((*config.phase_current_offset_a,*config.phase_voltage_offset_v,*config.split_bus_offset_v)))
            self.lock_abc.setChecked(locked)
            self._source_config=config
            self._display_config=self._ui_config()
        finally:
            self._loading=False
        self._source_changed()

    def _cancel_analysis(self):
        self.invalidate_result()
        self.cancel_button.setEnabled(False)
        self.cancel_requested.emit()

    def closeEvent(self,event):
        self._closed=True
        self._cancel_analysis()
        super().closeEvent(event)

    def _update_rate_labels(self):
        rates = (self.current_rate.value(), self.voltage_rate.value(), self.balance_rate.value())
        for group, title, rate in zip(self._controller_groups,
                ("ABC 相电流内环", "DC 总线电压外环", "Midpoint 辅助近似"), rates):
            group.setTitle(f"{title} · {rate:g} kHz")
        subtitles = {"current_controller": f"CiA/B/C · {rates[0]:g} kHz",
                     "voltage_controller": f"Cv(z) · {rates[1]:g} kHz",
                     "balance": f"Cbal(z) · {rates[2]:g} kHz"}
        self._diagram_blocks = [replace(block, subtitle=subtitles.get(block.key, block.subtitle))
                                for block in self._diagram_blocks]
        self.diagram.set_diagram(self._diagram_blocks, self._diagram_connections)

    def _source_changed(self, *_):
        if self._loading:
            return
        self.invalidate_result()
        self._update_rate_labels()
        self.config_changed.emit()

    def invalidate_result(self):
        self.result = None
        if hasattr(self,'solution_map_view'):
            self.solution_map_view.invalidate("Vienna inputs changed; run current model before candidate synthesis or Apply.")
            self._candidate_evidence=None
        self.codegen_button.setEnabled(False)
        self.cursor.setText("STALE / 参数已修改：请重新分析。旧结果不可导出或应用。")
        self.budget.setText("Phase budget unavailable until current inputs are analyzed.")
        self.summary.setPlainText("STALE: current inputs have no accepted Vienna analysis.")
        for panel in (self.bi, self.bv, self.bb, self.bs):
            panel.setEnabled(False)
            panel.empty_hint.setText("STALE: historical plot, current result unavailable.")
            panel.empty_hint.show()
        self.performance.setEnabled(False)

    def has_current_result(self) -> bool:
        return not self._closed and self.result is not None and self.result[0].config == self._config()

    def _generate_c99(self):
        if self._busy or not self.has_current_result():
            QMessageBox.information(self, t("C99 代码生成"), t("请先运行 Vienna 完整分析。"))
            return
        snapshot = self.result
        directory = QFileDialog.getExistingDirectory(self, "选择 Vienna C99 输出目录")
        if not directory:
            return
        try:
            if self._busy or self._closed or self.result is not snapshot or not self.has_current_result():
                raise ValueError("Inputs/results changed during directory selection; analyze current inputs again.")
            analysis = snapshot[0]
            from pfc_design.vienna.adc_range import operating_adc_range_warnings
            if operating_adc_range_warnings(analysis.config):
                raise ValueError("ADC_OVERRANGE: configured split-bus signal exceeds Vref; linear analysis omits clipping.")
            result = generate_vienna_control_code(analysis, Path(directory) / "vienna_control_generated")
        except Exception as exc:
            show_operation_issue(self, t("C99 代码生成失败"), str(exc), critical=False)
            return
        QMessageBox.information(
            self, t("C99 代码生成完成"),
            f"已生成：{result.directory}\n\n输出 duty A/B/C 等语义控制命令，不生成 PWM/ADC/GPIO BSP。",
        )

    def _request(self):
        if self._busy or self._closed:
            return
        try:
            config = self._config()
            config.validate()
            self.analysis_requested.emit(config)
        except Exception as exc:
            show_operation_issue(self, t("Vienna 参数错误"), str(exc), critical=False)

    def set_busy(self, busy):
        self._busy = bool(busy)
        self.run_button.setEnabled(not busy and not self._closed)
        self.cancel_button.setEnabled(bool(busy) and not self._closed)
        if hasattr(self,'solution_map_view'):
            if busy:self.solution_map_view.cancel_scan()
            self.solution_map_view.setEnabled(not busy and not self._closed)
            for button in self._workspace_buttons:button.setEnabled(not busy and not self._closed)
        if hasattr(self, "input_tabs"):
            self.input_tabs.setEnabled(not busy)
        if hasattr(self, "codegen_button"):
            self.codegen_button.setEnabled(not busy and self.has_current_result())

    def set_result(self, result):
        analysis, line, switching = result
        if self._closed or analysis.config != self._config():
            self.invalidate_result()
            return False
        self.result = result
        self.cursor.setText("Bode 光标：点击或拖动曲线查看幅相。")
        self.budget.setText("Phase budget：选择环路并移动光标。")
        for panel in (self.bi, self.bv, self.bb, self.bs):
            panel.setEnabled(True)
        self.performance.setEnabled(True)
        self.codegen_button.setEnabled(not self._busy)
        self.performance.set_vienna(analysis.config, line)
        f = analysis.frequencies_hz

        ci = analysis.current_loop.responses
        self.bi.set_curves(f, [
            PFCBodeCurve("plant_gid", "Gid", ci["plant_gid"]),
            PFCBodeCurve("controller_ci", "Ci", ci["controller_ci"]),
            PFCBodeCurve("pwm_zoh", "PWM/ZOH", ci["pwm_zoh"]),
            PFCBodeCurve("sense_hi", "I Sense", ci["sense_hi"]),
            PFCBodeCurve("forward_current", "Current forward", ci["forward_current"]),
            PFCBodeCurve("open_current", "Li Phase-A Open Loop", ci["open_current"], True, True),
            PFCBodeCurve("closed_current_actual", "Ti", ci["closed_current_actual"]),
            PFCBodeCurve("sensitivity_current", "Si", ci["sensitivity_current"]),
        ], margins=analysis.current_loop.margins, open_loop_key="open_current")

        cv = analysis.voltage_loop.responses
        self.bv.set_curves(analysis.voltage_loop.frequencies_hz, [
            PFCBodeCurve("controller_cv", "Cv", cv["controller_cv"]),
            PFCBodeCurve("voltage_command_hold", "Voltage command ZOH/delay", cv["voltage_command_hold"]),
            PFCBodeCurve("current_closed_for_outer", "Closed current", cv["current_closed_for_outer"]),
            PFCBodeCurve("bus_plant_gvg", "Bus plant", cv["bus_plant_gvg"]),
            PFCBodeCurve("sense_hv", "Vdc sense", cv["sense_hv"]),
            PFCBodeCurve("forward_voltage", "Voltage forward", cv["forward_voltage"]),
            PFCBodeCurve("open_voltage", "Vdc Open Loop", cv["open_voltage"], True, True),
            PFCBodeCurve("closed_voltage", "Tv", cv["closed_voltage"]),
            PFCBodeCurve("sensitivity_voltage", "Sv", cv["sensitivity_voltage"]),
        ], margins=analysis.voltage_loop.margins, open_loop_key="open_voltage")

        cb = analysis.balance_loop.responses
        self.bb.set_curves(analysis.balance_loop.frequencies_hz, [
            PFCBodeCurve("controller_cb", "Cbal", cb["controller_cb"]),
            PFCBodeCurve("balance_command_hold", "Balance command ZOH", cb["balance_command_hold"]),
            PFCBodeCurve("balance_plant", "Midpoint plant", cb["balance_plant"]),
            PFCBodeCurve("sense_balance", "Split bus sense", cb["sense_balance"]),
            PFCBodeCurve("forward_balance", "Balance forward", cb["forward_balance"]),
            PFCBodeCurve("open_balance", "Balance Open Loop", cb["open_balance"], True, True),
            PFCBodeCurve("closed_balance", "Tbal", cb["closed_balance"]),
            PFCBodeCurve("sensitivity_balance", "Sbal", cb["sensitivity_balance"]),
        ], margins=analysis.balance_loop.margins, open_loop_key="open_balance")

        self.bs.set_curves(analysis.sensing_frequencies_hz, [
            PFCBodeCurve("current_total", "Iabc total sense", analysis.current_sense_response.total),
            PFCBodeCurve("current_analog", "Iabc analog", analysis.current_sense_response.calibrated_analog),
            PFCBodeCurve("phase_voltage_total", "Vabc total sense", analysis.phase_voltage_sense_response.total),
            PFCBodeCurve("phase_voltage_analog", "Vabc analog", analysis.phase_voltage_sense_response.calibrated_analog),
            PFCBodeCurve("split_bus_total", "Vdc± total sense", analysis.split_bus_sense_response.total),
            PFCBodeCurve("split_bus_analog", "Vdc± analog", analysis.split_bus_sense_response.calibrated_analog),
        ])
        self.bs._set_all(False)

        self._plot_ac(line)
        self._plot_bus(line)
        self._plot_switch(switching)
        self._plot_sector(line)
        self._plot_harm(line)
        self._summary(analysis, line, switching)
        if hasattr(self,'solution_map_view'):
            from pfc_design.vienna.workspace import loop_sources
            self.solution_map_view.set_sources(loop_sources(analysis))
        return True

    def _last(self, line):
        period = 1.0 / self.line_hz.value()
        start_time = float(line.time_s[-1]) - period
        start = int(np.searchsorted(line.time_s, start_time, side="left"))
        t = (line.time_s[start:] - line.time_s[start]) * 1e3
        return t, {k: np.asarray(v)[start:] for k, v in line.signals.items()}

    @staticmethod
    def _style(axes, xlabel):
        for ax in axes:
            ax.grid(True, alpha=.3)
            ax.legend(fontsize=8, ncol=3)
        # These panels share one time axis. Repeating its tick labels on every
        # row wastes the vertical space needed for waveforms at laptop sizes.
        for ax in axes[:-1]:
            ax.tick_params(axis="x", labelbottom=False)
        axes[-1].set_xlabel(xlabel)

    def _plot_ac(self, line):
        t, s = self._last(line)
        f = self.fac; f.clear()
        axes = [f.add_subplot(411)]
        axes += [f.add_subplot(412, sharex=axes[0]), f.add_subplot(413, sharex=axes[0]), f.add_subplot(414, sharex=axes[0])]
        for ph in "abc":
            axes[0].plot(t, s[f"v{ph}"], label=f"V{ph}")
            axes[0].plot(t, s[f"v{ph}_meas"], linestyle=":", alpha=.65, label=f"V{ph} meas")
            axes[1].plot(t, s[f"i{ph}"], label=f"I{ph}")
            axes[1].plot(t, s[f"i{ph}_ref"], linestyle="--", label=f"I{ph} ref")
            axes[2].plot(t, s[f"mod_{ph}"], label=f"m{ph}")
            axes[2].plot(t, s[f"duty_{ph}"], linestyle="--", label=f"D0 {ph}")
        axes[3].plot(t, s["input_power_total"], label="3φ Pin")
        axes[3].axhline(self.pout.value(), linestyle="--", label="Pout")
        axes[0].set_ylabel("V")
        axes[1].set_ylabel("A")
        axes[2].set_ylabel("mod / D0")
        axes[3].set_ylabel("W")
        self._style(axes, "Time in final AC period (ms)")
        f.suptitle("Vienna 完整一个三相 AC 周期：测量 / 参考 / 调制 / 功率")
        f.set_layout_engine("tight"); self.cac.draw_idle()

    def _plot_bus(self, line):
        t, s = self._last(line)
        f = self.fbus; f.clear()
        axes = [f.add_subplot(511)]
        axes += [f.add_subplot(512, sharex=axes[0]), f.add_subplot(513, sharex=axes[0]), f.add_subplot(514, sharex=axes[0]), f.add_subplot(515, sharex=axes[0])]
        axes[0].plot(t, s["vdc"], label="Vdc")
        axes[0].plot(t, s["vdc_plus"], label="Vdc+")
        axes[0].plot(t, s["vdc_minus"], label="Vdc-")
        axes[1].plot(t, s["vdc_delta"], label="Vdc+ - Vdc-")
        axes[2].plot(t, s["gcmd"], label="Gcmd")
        axes[2].plot(t, s["balance_output"], label="Balance out")
        axes[3].plot(t, s["third_harmonic_injection"], label="Third-harmonic/common-mode")
        for ph in "abc":
            axes[3].plot(t, s[f"inductor_ff_{ph}"], alpha=.7, label=f"FF {ph}")
        axes[4].plot(t, s["midpoint_current"], label="Midpoint current")
        axes[4].plot(t, s["bus_series_current"], label="Bus series current")
        self._style(axes, "Time in final AC period (ms)")
        f.suptitle("Vienna Split DC Bus / Voltage Loop / Balance / Feedforward")
        f.set_layout_engine("tight"); self.cbus.draw_idle()

    def _plot_switch(self, sw):
        t = sw.time_s * 1e6
        s = sw.signals
        f = self.fsw_fig; f.clear()
        axes = [f.add_subplot(611)]
        axes += [f.add_subplot(612, sharex=axes[0]), f.add_subplot(613, sharex=axes[0]), f.add_subplot(614, sharex=axes[0]), f.add_subplot(615, sharex=axes[0]), f.add_subplot(616, sharex=axes[0])]
        for ph in "abc":
            axes[0].plot(t, s[f"gate_{ph}"], label=f"Center gate {ph}")
            axes[1].plot(t, s[f"vconv_{ph}"], label=f"Vconv {ph}")
            axes[2].plot(t, s[f"current_{ph}"], label=f"I{ph}")
            axes[3].plot(t, s[f"upper_diode_{ph}"], label=f"D+ {ph}")
            axes[3].plot(t, -s[f"lower_diode_{ph}"], linestyle="--", label=f"D- {ph}")
            axes[5].plot(t, s[f"duty_{ph}"], label=f"D0 {ph}")
        axes[4].plot(t, s["midpoint_current"], label="Imid")
        axes[4].plot(t, s["upper_cap_current"], label="IC+")
        axes[4].plot(t, s["lower_cap_current"], label="IC-")
        axes[0].set_ylabel("Gate")
        axes[1].set_ylabel("V")
        axes[2].set_ylabel("A")
        axes[3].set_ylabel("Diode A")
        axes[4].set_ylabel("Bus A")
        axes[5].set_ylabel("D0")
        self._style(axes, "Time (µs)")
        src = "" if sw.source_time_s is None else f", source t={sw.source_time_s*1e3:.4f} ms"
        f.suptitle(f"Vienna switching derived from AC workpoint @ {sw.line_angle_deg:.2f}°{src}")
        f.set_layout_engine("tight"); self.csw.draw_idle()

    def _plot_sector(self, line):
        t, s = self._last(line)
        f = self.fsec; f.clear()
        axes = [f.add_subplot(311)]
        axes += [f.add_subplot(312, sharex=axes[0]), f.add_subplot(313, sharex=axes[0])]
        axes[0].step(t, s["sector"], where="post", label="Sector")
        axes[0].set_yticks(range(1, 7))
        for ph in "abc":
            axes[1].plot(t, s[f"mod_{ph}"], label=f"m{ph}")
            axes[1].plot(t, s[f"duty_{ph}"], linestyle="--", label=f"D0 {ph}")
        axes[2].plot(t, s["midpoint_current"], label="Imid")
        axes[2].plot(t, np.sign(s["va"]), label="sign Va")
        axes[2].plot(t, np.sign(s["vb"]), label="sign Vb")
        axes[2].plot(t, np.sign(s["vc"]), label="sign Vc")
        self._style(axes, "Time in final AC period (ms)")
        f.suptitle("Vienna Sector / phase polarity / zero-state duty / midpoint current")
        f.set_layout_engine("tight"); self.csec.draw_idle()

    def _plot_harm(self, line):
        f = self.fharm; f.clear()
        ax = f.add_subplot(111)
        m = line.metrics
        orders = np.asarray(m.harmonic_orders, dtype=float)
        width = .24
        ax.bar(orders - width, m.phase_a_harmonic_rms_a, width=width, label="Ia")
        ax.bar(orders, m.phase_b_harmonic_rms_a, width=width, label="Ib")
        ax.bar(orders + width, m.phase_c_harmonic_rms_a, width=width, label="Ic")
        ax.set_xlabel("Harmonic order")
        ax.set_ylabel("RMS current (A)")
        ax.grid(True, axis="y", alpha=.3)
        ax.legend()
        ax.set_title(
            f"PF={m.overall_power_factor:.6f}; THD A/B/C={tuple(round(x,4) for x in m.phase_current_thd_percent)}%; "
            f"unbalance={m.current_unbalance_percent:.4f}%")
        f.set_layout_engine("tight"); self.charm.draw_idle()

    def _summary(self, analysis, line, switching):
        m = line.metrics
        cfg = analysis.config
        self.summary.setPlainText("\n".join([
            "VIENNA PFC V7 SUMMARY",
            "=" * 88,
            f"Vll={cfg.power_stage.line_line_rms_v:.2f} V, Vdc={cfg.power_stage.bus_voltage_v:.2f} V, P={cfg.power_stage.output_power_w:.1f} W",
            "Main control: DC voltage outer loop + three ABC stationary-frame current inner loops",
            "Auxiliary control: split-bus midpoint gain approximation; no dq claim",
            "Finite-band evidence only; closed_loop_stability=NOT_PROVEN",
            *[f"{key}: {getattr(analysis, key+'_loop').margin_screen}; band={getattr(analysis, key+'_loop').frequencies_hz[0]:.7g}..{getattr(analysis, key+'_loop').frequencies_hz[-1]:.7g} Hz; all PM={getattr(analysis, key+'_loop').margins.phase_margins_deg}; all signed GM={getattr(analysis, key+'_loop').margins.gain_margins_db}; phase crossings={getattr(analysis, key+'_loop').margins.phase_crossovers_hz}" for key in ("current", "voltage", "balance")],
            f"Third-harmonic/common-mode injection: {cfg.firmware.third_harmonic_injection_enabled}",
            f"Inductor R/L feedforward: {cfg.firmware.inductor_voltage_drop_feedforward_enabled}",
            "",
            f"Current loop PM={analysis.current_loop.margins.phase_margin_deg}, fc={analysis.current_loop.margins.critical_gain_crossover_hz}",
            f"Voltage loop PM={analysis.voltage_loop.margins.phase_margin_deg}, fc={analysis.voltage_loop.margins.critical_gain_crossover_hz}",
            f"Balance loop PM={analysis.balance_loop.margins.phase_margin_deg}, fc={analysis.balance_loop.margins.critical_gain_crossover_hz}",
            "",
            f"PF overall={m.overall_power_factor:.7f}",
            f"PF phase A/B/C={m.phase_power_factor}",
            f"Displacement A/B/C={m.phase_displacement_factor}",
            f"Distortion A/B/C={m.phase_distortion_factor}",
            f"THD A/B/C={m.phase_current_thd_percent} %",
            f"Current RMS A/B/C={m.phase_current_rms_a} A; unbalance={m.current_unbalance_percent:.5f}%",
            f"Vdc avg={m.bus_voltage_average_v:.4f} V, ripple pp={m.bus_voltage_ripple_pp_v:.4f} V",
            f"Midpoint ΔV avg={m.midpoint_delta_average_v:.5f} V, pp={m.midpoint_delta_pp_v:.5f} V, Imid RMS={m.midpoint_current_rms_a:.5f} A",
            f"Switching reconstruction source time={switching.source_time_s}",
            *( ["", "Warnings:"] + ["- " + w for w in (*analysis.warnings, *line.warnings)] if analysis.warnings or line.warnings else [] ),
        ]))

    def _diagram_selected(self, key):
        if key in {"voltage_controller", "gcmd", "references", "current_controller", "balance", "feedforward", "modulator"}:
            self.input_tabs.setCurrentIndex(1)
        elif key in {"current_sense", "phase_voltage_sense", "bus_sense"}:
            self.input_tabs.setCurrentIndex(2)
        else:
            self.input_tabs.setCurrentIndex(0)

        if key == "current_controller":
            self.tabs.setCurrentWidget(self.bi); self.bi.focus_curve("controller_ci")
        elif key == "current_sense":
            self.tabs.setCurrentWidget(self.bs); self.bs.focus_curve("current_total", keep_open_loop=False)
        elif key == "phase_voltage_sense":
            self.tabs.setCurrentWidget(self.bs); self.bs.focus_curve("phase_voltage_total", keep_open_loop=False)
        elif key == "voltage_controller":
            self.tabs.setCurrentWidget(self.bv); self.bv.focus_curve("controller_cv")
        elif key == "bus_sense":
            self.tabs.setCurrentWidget(self.bs); self.bs.focus_curve("split_bus_total", keep_open_loop=False)
        elif key == "balance":
            self.tabs.setCurrentWidget(self.bb); self.bb.focus_curve("controller_cb")
        elif key == "plant":
            self.tabs.setCurrentWidget(self.bi); self.bi.focus_curve("plant_gid")
        elif key in {"feedforward", "modulator", "references", "gcmd"}:
            # Feed-forward / modulation are nonlinear or common-mode paths and
            # should not be falsely presented as a return-ratio component.
            self.tabs.setCurrentWidget(self.bi); self.bi.show_open_loop_only()

    def _cursor_changed(self, measurement: BodeCursorMeasurement):
        if self._syncing_cursor:
            return
        self._syncing_cursor = True
        try:
            sender = self.sender()
            self.cursor.setText("\n".join([
                f"光标频率：{format_frequency(measurement.frequency_hz)}",
                *[f"{x.label}: Gain={x.gain_db:+.5g} dB, Phase={x.phase_deg:+.6g}°" for x in measurement.values],
            ]))
            if not self.result or sender is self.bs:
                self.budget.setText("Sampling-chain view: no loop phase-margin budget.")
                return
            analysis = self.result[0]
            if sender is self.bi:
                loop = analysis.current_loop
                responses = loop.responses
                labels = {"controller_ci":"Ci", "pwm_zoh":"PWM", "plant_gid":"Plant", "sense_hi":"Sense", "open_current":"Li"}
                keys = list(labels)
            elif sender is self.bv:
                loop = analysis.voltage_loop
                responses = loop.responses
                labels = {"controller_cv":"Cv", "voltage_command_hold":"Command ZOH/delay", "current_closed_for_outer":"Ti (ref ZOH/FF)", "bus_plant_gvg":"Bus", "sense_hv":"Sense", "open_voltage":"Lv"}
                keys = list(labels)
            else:
                loop = analysis.balance_loop
                responses = loop.responses
                labels = {"controller_cb":"Cbal", "balance_command_hold":"Command ZOH", "balance_plant":"Plant", "sense_balance":"Sense", "open_balance":"Lbal"}
                keys = list(labels)
            budget = phase_budget(loop.frequencies_hz, responses, labels, measurement.frequency_hz, keys)
            self.budget.setText(" | ".join(f"{x.label}: {x.gain_db:+.2f}dB/{x.phase_deg:+.2f}°" for x in budget))
        finally:
            self._syncing_cursor = False


__all__ = ["ViennaControlLabView"]
