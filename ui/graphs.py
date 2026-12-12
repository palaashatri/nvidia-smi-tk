"""Historical metrics graphing window using Matplotlib (optional dependency)."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from ui.theme import DARK_THEME, LIGHT_THEME

# Loaded on first use: importing matplotlib noticeably slows startup.
MATPLOTLIB_AVAILABLE: bool | None = None
FigureCanvasTkAgg: Any = None
Figure: Any = None


def _load_matplotlib() -> bool:
    global MATPLOTLIB_AVAILABLE, FigureCanvasTkAgg, Figure
    if MATPLOTLIB_AVAILABLE is None:
        try:
            import matplotlib

            matplotlib.use("TkAgg")
            from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg as canvas
            from matplotlib.figure import Figure as figure

            FigureCanvasTkAgg, Figure = canvas, figure
            MATPLOTLIB_AVAILABLE = True
        except (ImportError, OSError, RuntimeError, ValueError):
            MATPLOTLIB_AVAILABLE = False
    return MATPLOTLIB_AVAILABLE


class HistoryGraphWindow:
    """Toplevel window for plotting real-time GPU history graphs."""

    def __init__(self, parent_app: Any) -> None:
        self.parent = parent_app
        self.window: tk.Toplevel | None = None
        self._after_id: str | None = None
        self._selector: Any = None
        # The chosen GPU is remembered by history key, not by list position.
        self._selected_key: str | None = None
        self._shown_keys: list[str] = []

    def _keys(self) -> list[str]:
        histories = getattr(self.parent, "gpu_history", {})
        return sorted(histories, key=lambda key: histories[key]["index"])

    def _current_key(self) -> str | None:
        if self._selector is not None:
            position = self._selector.current()
            if 0 <= position < len(self._shown_keys):
                return self._shown_keys[position]
        return self._selected_key

    def _histories(self) -> list[dict[str, Any]]:
        histories = getattr(self.parent, "gpu_history", {})
        return sorted(histories.values(), key=lambda entry: entry["index"])

    def _selected_series(self) -> dict[str, Any]:
        keys = self._keys()
        if not keys:
            return self.parent.history_data
        key = self._current_key()
        self._selected_key = key if key in keys else keys[0]
        return self.parent.gpu_history[self._selected_key]["series"]

    def _sync_selector(self, before: Any) -> None:
        """Offer a GPU chooser once more than one GPU has history."""
        entries = self._histories()
        if len(entries) < 2:
            return
        key = self._current_key()
        if self._selector is None:
            self._selector = ttk.Combobox(self.window, state="readonly", width=45)
            self._selector.pack(before=before, padx=10, pady=6)
            self._shown_keys = []
        keys = self._keys()
        if keys != self._shown_keys:
            self._shown_keys = keys
            self._selector.configure(
                values=[f"GPU {e['index']}: {e['name']}" for e in entries]
            )
            self._selector.current(keys.index(key) if key in keys else 0)

    def show(self) -> None:
        if not _load_matplotlib():
            messagebox.showwarning(
                "Matplotlib Not Available",
                "Install matplotlib to view graphs:\npip install matplotlib",
            )
            return

        if self.window and tk.Toplevel.winfo_exists(self.window):
            self.window.lift()
            return

        self.window = tk.Toplevel(self.parent.root)
        self.window.title("GPU History Graphs")
        self.window.geometry("1000x700")
        self._selector = None
        self._selected_key = None

        theme = DARK_THEME if self.parent.config["dark_mode"] else LIGHT_THEME
        if hasattr(self.window, "configure"):
            self.window.configure(bg=theme["bg"])
        fig = Figure(figsize=(10, 7), dpi=100)
        fig.patch.set_facecolor(theme["bg"])
        axes = [fig.add_subplot(2, 2, position) for position in range(1, 5)]
        plots = (
            ("utilization", "GPU Utilization", "Utilization (%)", theme["accent"]),
            ("temperature", "Temperature", "Temperature (°C)", "#d79b00"),
            ("power", "Power Draw", "Power (W)", theme["accent"]),
            ("memory", "Memory Usage", "Memory (%)", "#5a8f00"),
        )

        canvas = FigureCanvasTkAgg(fig, master=self.window)
        canvas.draw()
        widget = canvas.get_tk_widget()
        widget.pack(fill=tk.BOTH, expand=True)

        lines: list[Any] = []
        drawn: Any = None

        def create_lines() -> None:
            for ax, (_key, title, ylabel, color) in zip(axes, plots):
                ax.set_facecolor(theme["card_bg"])
                ax.grid(True, alpha=0.25, color=theme["muted"])
                ax.set_title(title, color=theme["fg"])
                ax.set_ylabel(ylabel, color=theme["fg"])
                ax.tick_params(colors=theme["fg"])
                for spine in ax.spines.values():
                    spine.set_edgecolor(theme["card_border"])
                lines.append(ax.plot([], [], color=color, linewidth=2)[0])

        def update_graphs() -> None:
            nonlocal drawn
            self._after_id = None
            if not self.window or not tk.Toplevel.winfo_exists(self.window):
                return

            self._sync_selector(widget)
            series = self._selected_series()
            count = len(series["time"])
            state = (id(series), count, series["time"][-1] if count else None)
            if count and state != drawn:
                first = not lines
                if first:
                    create_lines()
                for ax, line, plot in zip(axes, lines, plots):
                    values = [math.nan if v is None else v for v in series[plot[0]]]
                    line.set_data(range(count), values)
                    ax.relim()
                    ax.autoscale_view()
                if first:
                    fig.tight_layout()
                canvas.draw_idle()
                drawn = state

            self._after_id = self.parent.root.after(1000, update_graphs)

        update_graphs()

        def on_close() -> None:
            if self._after_id is not None:
                try:
                    self.parent.root.after_cancel(self._after_id)
                except tk.TclError:
                    pass
                self._after_id = None
            if self.window:
                self.window.destroy()
                self.window = None

        self.window.protocol("WM_DELETE_WINDOW", on_close)
