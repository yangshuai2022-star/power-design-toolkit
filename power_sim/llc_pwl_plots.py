"""Four-channel Matplotlib figures from the standalone LLC startup result."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure


_BLUE = "#17658b"
_GREEN = "#27785e"
_ORANGE = "#a64a24"
_PURPLE = "#694581"
_GRID = "#dae3ea"
_MARKER = "#74838e"


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def _series(rows: list[dict[str, str]], name: str) -> np.ndarray:
    return np.fromiter((float(row[name]) for row in rows), dtype=float, count=len(rows))


def _figure(title: str, time_label: str):
    fig = Figure(figsize=(10.5, 8), layout="constrained", facecolor="white")
    FigureCanvasAgg(fig)
    fig.suptitle(title, fontsize=16, fontweight="bold", color="#22323d")
    axes = fig.subplots(4, 1, sharex=True)
    for axis in axes:
        axis.grid(True, color=_GRID, linewidth=0.8)
        axis.set_axisbelow(True)
        axis.spines[["top", "right"]].set_visible(False)
        axis.spines[["left", "bottom"]].set_color(_MARKER)
        axis.tick_params(labelsize=9, colors="#344650")
    axes[-1].set_xlabel(time_label)
    return fig, axes


def _lines(axes, x, channels) -> None:
    for axis, (data, label, color, discrete) in zip(axes, channels):
        if discrete:
            axis.step(x, data, where="post", color=color, linewidth=1.3)
        else:
            axis.plot(x, data, color=color, linewidth=1.2)
        axis.set_ylabel(label)


def _step_markers(axes, steps_ms: list[float]) -> None:
    for axis in axes:
        for step_ms in steps_ms:
            axis.axvline(step_ms, color=_MARKER, linestyle=":", linewidth=1.0)


def write_startup_figures(results_folder: str | Path) -> None:
    folder = Path(results_folder)
    wave = _read_csv(folder / "waveforms.csv")
    events = _read_csv(folder / "events.csv")
    windows = _read_csv(folder / "switching_windows.csv")
    rated = [row for row in windows if row["window"] == "rated"]
    if not rated:
        raise ValueError("The rated switching window is missing")
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    output = folder / "plots"
    output.mkdir(parents=True, exist_ok=True)

    x = _series(wave, "time_s") * 1e3
    vo = _series(wave, "vo_v")
    reference = _series(wave, "reference_v")
    resistance = _series(wave, "load_ohm")
    iout = vo / resistance
    load = 100.0 * summary["load"]["initial"] / resistance
    fsw = _series(wave, "frequency_hz") / 1e3
    steps = [time_s * 1e3 for time_s, _ in summary["load"]["changes"]]

    channels = (
        (vo, "Vo (V)", _BLUE, False),
        (iout, "Load current (A)", _GREEN, False),
        (fsw, "PWM frequency (kHz)", _PURPLE, True),
        (load, "Load setting (%)", _ORANGE, True),
    )
    for title, limits, stem in (
        ("LLC startup and load cycle", (float(x[0]), float(x[-1])), "01_overview"),
        ("Load shedding and full-load recovery", (steps[0] - 1.0, steps[-1] + 6.0), "03_load_transitions"),
    ):
        fig, axes = _figure(title, "Time (ms)")
        _lines(axes, x, channels)
        axes[0].plot(x, reference, "--", color=_ORANGE, linewidth=1, label="Voltage reference")
        axes[0].legend(loc="lower right", frameon=False)
        _step_markers(axes, steps)
        axes[0].set_xlim(*limits)
        if stem.startswith("03"):
            zoom = (x >= limits[0]) & (x <= limits[1])
            axes[0].set_ylim(float(vo[zoom].min()) - 0.10, float(vo[zoom].max()) + 0.10)
            axes[2].set_ylim(float(fsw[zoom].min()) - 0.8, float(fsw[zoom].max()) + 0.8)
        fig.savefig(output / f"{stem}.png", dpi=180)

    isr = [row for row in events if row["kind"] == "ISR"]
    writes = [row for row in events if row["kind"] == "PWM_SHADOW_WRITE"]
    loads = [row for row in events if row["kind"] == "PWM_LOAD"]
    isr_ms = _series(isr, "time_s") * 1e3
    fig, axes = _figure("Soft-start limiter and voltage-loop takeover", "Time (ms)")
    for axis, name, label, color in zip(axes[:3], ("soft_start_u", "voltage_u", "selected_u"),
                                        ("Soft start (pu)", "Voltage PI (pu)", "Selected (pu)"),
                                        (_ORANGE, _GREEN, _BLUE)):
        axis.step(isr_ms, _series(isr, name), where="post", color=color, linewidth=1.25)
        axis.set_ylabel(label)
    axes[3].step(_series(writes, "time_s") * 1e3, _series(writes, "shadow_tbprd"),
                 where="post", color=_PURPLE, alpha=0.8, label="Shadow")
    axes[3].step(_series(loads, "time_s") * 1e3, _series(loads, "active_tbprd"),
                 where="post", color=_BLUE, linewidth=0.85, label="Active")
    axes[3].set_ylabel("TBPRD (counts)")
    axes[3].legend(loc="upper right", ncol=2, frameon=False)
    soft = summary["soft_start"]
    handover = soft["voltage_owner_since_s"] * 1e3
    ceiling = soft["ceiling_first_seen_in_isr_s"] * 1e3
    _step_markers(axes, [handover, *steps, ceiling])
    axes[0].text(handover + 0.35, 0.08, f"PI takes over at {handover:.2f} ms", color=_GREEN)
    axes[0].text(ceiling - 0.30, 1.03, f"Ramp ceiling at {ceiling:.2f} ms", ha="right", color=_ORANGE)
    axes[0].set_xlim(float(x[0]), float(x[-1]))
    fig.savefig(output / "02_control_arbitration.png", dpi=180)

    ts = _series(rated, "time_s")
    microseconds = (ts - ts[0]) * 1e6
    rated_label = f"Time from {ts[0] * 1e3:.3f} ms (µs)"
    ir = _series(rated, "ir_a")
    im = _series(rated, "im_a")
    n = summary["plant"]["turns_ratio"]
    irect = np.maximum(_series(rated, "rectifier_state") * n * (ir - im), 0.0)
    fig, axes = _figure("Resonant waveforms at full load · five switching cycles", rated_label)
    _lines(axes, microseconds, (
        (ir, "Resonant Ir (A)", _BLUE, False),
        (im, "Magnetizing Im (A)", _GREEN, False),
        (_series(rated, "vcr_v"), "Centered VCr (V)", _PURPLE, False),
        (irect, "Rectifier current (A)", _ORANGE, False),
    ))
    axes[0].set_xlim(0, microseconds[-1])
    fig.savefig(output / "04_resonant_rated.png", dpi=180)

    active_load = next(row for row in loads if float(row["time_s"]) >= ts[0])
    dead_ns = summary["timing"]["deadtime_s"] * 1e9
    half_period_us = float(active_load["active_tbprd"]) * summary["pwm_count_s"] * 1e6
    vin = summary["plant"]["vin_v"]
    vsw = _series(rated, "bridge_v") + vin / 2.0
    fig, axes = _figure(f"PWM gate commands and ideal VDS · {dead_ns:.0f} ns deadtime", rated_label)
    _lines(axes, microseconds, (
        (_series(rated, "gate_hi_on"), "Upper gate (norm.)", _BLUE, True),
        (_series(rated, "gate_lo_on"), "Lower gate (norm.)", _GREEN, True),
        (vin - vsw, "Upper ideal VDS (V)", _BLUE, True),
        (vsw, "Lower ideal VDS (V)", _GREEN, True),
    ))
    for axis in axes:
        for start in (0.0, half_period_us):
            axis.axvspan(start, start + dead_ns / 1e3, color="#d99836", alpha=0.22, linewidth=0)
    for axis in axes[:2]:
        axis.set_yticks([0, 1])
        axis.set_ylim(-0.15, 1.22)
    for axis in axes[2:]:
        axis.set_yticks([0, vin / 2.0, vin])
        axis.set_ylim(-0.05 * vin, 1.07 * vin)
    axes[0].annotate(f"{dead_ns:.0f} ns both off", (half_period_us + dead_ns / 2e3, 0.10),
                     xytext=(half_period_us + 1.1, 0.66), color=_ORANGE,
                     arrowprops={"arrowstyle": "->", "color": _ORANGE})
    axes[0].set_xlim(0, 2.0 * half_period_us)
    fig.savefig(output / "05_gates_ideal_vds.png", dpi=180)
