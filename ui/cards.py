"""Per-GPU metric cards and the multi-GPU summary."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

from nvidia_smi import (
    color_for_percent,
    color_for_power,
    color_for_temp,
    format_memory,
    format_power,
)
from ui.dialogs import open_power_limit_window
from ui.theme import bar_style, create_tooltip, severity_color

_METRICS = (
    ("util", "GPU UTILIZATION", "Percentage of GPU compute being used"),
    ("mem", "MEMORY USAGE", "VRAM used out of total available"),
    ("temp", "TEMPERATURE", "GPU core temperature in Celsius"),
    ("power", "POWER DRAW", "Current power consumption vs limit"),
)
_DETAILS = (
    ("fan", "FAN SPEED", "Fan speed as a percentage of maximum"),
    ("clock_gpu", "GPU CLOCK", "Core processing frequency"),
    ("clock_mem", "MEMORY CLOCK", "VRAM operating frequency"),
)
_SUMMARY = (
    ("combined_util", "AVG UTILIZATION", "Average compute utilization of all GPUs"),
    ("combined_mem", "TOTAL VRAM", "Combined VRAM allocated across all GPUs"),
    ("combined_temp", "PEAK TEMP", "Highest core temperature among GPUs"),
    ("combined_power", "TOTAL POWER", "Aggregate power draw of all GPUs"),
)


class GpuCardsMixin:
    """Card construction and refresh for GPUMonitorApp."""

    def _metric_column(
        self, parent: Any, index: int, title: str, tooltip: str
    ) -> tuple[ttk.Frame, ttk.Label]:
        column = ttk.Frame(parent, style="Card.TFrame")
        column.pack(
            side="left", fill="both", expand=True, padx=(0 if index == 0 else 6, 0)
        )
        label = ttk.Label(column, text=title, style="Metric.TLabel")
        label.pack(anchor="w")
        create_tooltip(label, tooltip)
        value = ttk.Label(column, text="--", style="Value.TLabel")
        value.pack(anchor="w", pady=(2, 0))
        return column, value

    def _card_power_button(self, parent: Any, gpu_index: int) -> None:
        theme = self.current_theme
        tk.Button(
            parent,
            text="Power Limit",
            bg=theme["card_bg"],
            fg=theme["accent_text"],
            font=("Segoe UI", 8),
            relief="flat",
            borderwidth=1,
            cursor="hand2",
            command=lambda: open_power_limit_window(self, initial_gpu_index=gpu_index),
        ).pack(side="right")

    def create_gpu_metric_card(
        self, parent: ttk.Frame, gpu_index: int, gpu_name: str, show_header: bool = True
    ) -> dict[str, Any]:
        """Create a dedicated UI card displaying metrics for an individual GPU."""
        card = ttk.Frame(parent, style="Card.TFrame")
        card.pack(fill="x", pady=(0, 8))
        widgets: dict[str, Any] = {"frame": card}

        if show_header:
            header = ttk.Frame(card, style="Card.TFrame")
            header.pack(fill="x", padx=15, pady=(10, 4))
            ttk.Label(
                header,
                text=f"GPU {gpu_index}: {gpu_name}",
                font=("Segoe UI", 10, "bold"),
                style="Header.TLabel",
            ).pack(side="left")
            self._card_power_button(header, gpu_index)

        inner = ttk.Frame(card, style="Card.TFrame")
        inner.pack(padx=12, pady=(4, 12), fill="x")
        row = ttk.Frame(inner, style="Card.TFrame")
        row.pack(fill="x")
        for position, (key, title, tooltip) in enumerate(_METRICS):
            column, widgets[key] = self._metric_column(row, position, title, tooltip)
            bar = ttk.Progressbar(
                column,
                style="Ok.Horizontal.TProgressbar",
                mode="determinate",
                maximum=100,
            )
            bar.pack(fill="x", pady=(4, 0))
            widgets[f"{key}_bar"] = bar

        details = ttk.Frame(inner, style="Card.TFrame")
        details.pack(fill="x", pady=(8, 0))
        for position, (key, title, tooltip) in enumerate(_DETAILS):
            _column, widgets[key] = self._metric_column(
                details, position, title, tooltip
            )
        return widgets

    def create_compact_gpu_row(
        self, parent: ttk.Frame, gpu_index: int, gpu_name: str
    ) -> dict[str, Any]:
        """One line per GPU, so the process table stays on screen."""
        card = ttk.Frame(parent, style="Card.TFrame")
        card.pack(fill="x", pady=(0, 4))
        header = ttk.Frame(card, style="Card.TFrame")
        header.pack(fill="x", padx=15, pady=(6, 0))
        ttk.Label(
            header, text=f"GPU {gpu_index}: {gpu_name}", style="Header.TLabel"
        ).pack(side="left")
        self._card_power_button(header, gpu_index)
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", padx=15, pady=(0, 6))
        widgets: dict[str, Any] = {"frame": card}
        # A uniform grid keeps the columns aligned from one GPU to the next.
        for position, (key, title, tooltip) in enumerate(_METRICS):
            row.columnconfigure(position, weight=1, uniform="metric")
            caption = ttk.Label(row, text=title, style="Metric.TLabel")
            caption.grid(row=0, column=position, sticky="w")
            create_tooltip(caption, tooltip)
            widgets[key] = ttk.Label(row, text="--", style="Value.TLabel")
            widgets[key].grid(row=1, column=position, sticky="w")
        return widgets

    def create_combined_summary_card(self, parent: ttk.Frame) -> dict[str, Any]:
        """Create a summary overview banner for multi-GPU systems."""
        card = ttk.Frame(parent, style="Card.TFrame")
        card.pack(fill="x", pady=(0, 10))
        header = ttk.Frame(card, style="Card.TFrame")
        header.pack(fill="x", padx=15, pady=(8, 4))
        ttk.Label(
            header,
            text="COMBINED OVERVIEW",
            font=("Segoe UI", 10, "bold"),
            style="Header.TLabel",
        ).pack(side="left")
        inner = ttk.Frame(card, style="Card.TFrame")
        inner.pack(padx=12, pady=(4, 10), fill="x")
        widgets: dict[str, Any] = {"frame": card}
        for position, (key, title, tooltip) in enumerate(_SUMMARY):
            _column, widgets[key] = self._metric_column(inner, position, title, tooltip)
        return widgets

    def rebuild_gpu_cards(self) -> None:
        """Reconstruct GPU metric cards when GPUs or the layout change."""
        for child in self.gpu_cards_container.winfo_children():
            child.destroy()
        self.gpu_cards.clear()
        for key, *_rest in (*_METRICS, *_DETAILS):
            self.labels.pop(key, None)
            self.labels.pop(f"{key}_bar", None)

        self.combined_widgets = {}
        gpus = self.current_gpus
        if not gpus:
            return
        multiple = len(gpus) > 1
        compact = multiple and self.config.get("compact_cards", True)
        if multiple:
            self.combined_widgets = self.create_combined_summary_card(
                self.gpu_cards_container
            )
        for gpu in gpus:
            index = gpu.get("index", 0)
            name = gpu.get("name", f"GPU {index}")
            if compact:
                widgets = self.create_compact_gpu_row(
                    self.gpu_cards_container, index, name
                )
            else:
                widgets = self.create_gpu_metric_card(
                    self.gpu_cards_container,
                    gpu_index=index,
                    gpu_name=name,
                    show_header=multiple,
                )
            self.gpu_cards[index] = widgets

        # Keep aliases pointed at the first currently detected GPU card.
        for key, widget in next(iter(self.gpu_cards.values()), {}).items():
            if key != "frame":
                self.labels[key] = widget

    def _show_metric(
        self,
        widgets: dict[str, Any],
        key: str,
        text: str,
        severity: str,
        percent: float,
    ) -> None:
        widgets[key].config(
            text=text, foreground=severity_color(self.current_theme, severity)
        )
        bar = widgets.get(f"{key}_bar")
        if bar is not None:
            bar["value"] = max(0, min(100, percent))
            bar["style"] = bar_style(severity)

    def _update_gpu_card(self, widgets: dict[str, Any], gpu: dict[str, Any]) -> None:
        util = gpu.get("utilization")
        self._show_metric(
            widgets,
            "util",
            "N/A" if util is None else f"{util:.1f}%",
            color_for_percent(util),
            util or 0,
        )
        used = gpu.get("mem_used")
        text, percent = format_memory(used, gpu.get("mem_total"))
        severity = color_for_percent(None if text == "N/A" else percent)
        self._show_metric(widgets, "mem", text, severity, percent)
        temp = gpu.get("temperature")
        self._show_metric(
            widgets,
            "temp",
            "N/A" if temp is None else f"{temp}°C",
            color_for_temp(temp),
            temp or 0,
        )
        draw, limit = gpu.get("power_draw"), gpu.get("power_limit")
        text, percent = format_power(draw, limit)
        self._show_metric(widgets, "power", text, color_for_power(draw, limit), percent)

        # Fan and clocks carry no warning state, so they stay neutral.
        theme = self.current_theme
        for key, value, unit in (
            ("fan", gpu.get("fan_speed"), "%"),
            ("clock_gpu", gpu.get("clock_gpu"), " MHz"),
            ("clock_mem", gpu.get("clock_mem"), " MHz"),
        ):
            if key in widgets:
                widgets[key].config(
                    text="N/A" if value is None else f"{value:.0f}{unit}",
                    foreground=theme["na"] if value is None else theme["fg"],
                )

    def _update_summary(self, gpus: list[dict[str, Any]]) -> None:
        widgets = getattr(self, "combined_widgets", None)
        if len(gpus) < 2 or not widgets:
            return
        theme = self.current_theme

        def known(key: str) -> list[float]:
            return [gpu[key] for gpu in gpus if gpu.get(key) is not None]

        def show(key: str, text: str, severity: str) -> None:
            widgets[key].config(text=text, foreground=severity_color(theme, severity))

        utils = known("utilization")
        average = sum(utils) / len(utils) if utils else None
        show(
            "combined_util",
            "N/A" if average is None else f"{average:.1f}%",
            color_for_percent(average),
        )
        text, percent = format_memory(sum(known("mem_used")), sum(known("mem_total")))
        show("combined_mem", text, color_for_percent(percent))
        temps = known("temperature")
        peak = max(temps) if temps else None
        show(
            "combined_temp",
            "N/A" if peak is None else f"{peak}°C",
            color_for_temp(peak),
        )
        draws, caps = known("power_draw"), known("power_limit")
        draw = sum(draws) if draws else None
        cap = sum(caps) if caps else None
        text, _percent = format_power(draw, cap)
        show("combined_power", text, color_for_power(draw, cap))
