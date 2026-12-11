"""Main Tkinter GUI Application for NVIDIA-SMI GPU Monitor."""

from __future__ import annotations

import ctypes
import platform
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from tkinter import Menu, ttk
from typing import Any

from config import load_config, save_config
from nvidia_smi import (
    get_full_output,
    get_nvidia_smi_output,
    parse_gpu_metrics,
    parse_processes,
)
from nvml_backend import NvmlReader
from ui.cards import GpuCardsMixin
from ui.dialogs import (
    open_alert_settings_dialog,
    open_power_limit_window,
    open_refresh_rate_dialog,
    show_about_dialog,
)
from ui.graphs import HistoryGraphWindow
from ui.history import HistoryMixin, new_series
from ui.process_table import ProcessTableMixin
from ui.theme import DARK_THEME, LIGHT_THEME, create_tooltip
from ui.tray import setup_tray_icon

VERSION = "2.1.0"
# High utilization is normal in bursts; only alert when it persists.
UTIL_ALERT_SUSTAIN_SECONDS = 60
# After NVML fails, use nvidia-smi for this many refreshes before retrying.
NVML_RETRY_CYCLES = 20

try:
    from plyer import notification

    PLYER_AVAILABLE = True
except ImportError:
    PLYER_AVAILABLE = False


class GPUMonitorApp(GpuCardsMixin, ProcessTableMixin, HistoryMixin):
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.config = load_config()
        self.labels: dict[str, Any] = {}
        self.gpu_cards: dict[int, dict[str, Any]] = {}
        self.current_gpus: list[dict[str, Any]] = []
        self.sort_column: str | None = None
        self.sort_reverse = False
        self.graph_window: HistoryGraphWindow | None = None
        self.last_process_list: list[dict[str, str]] = []
        self.hover_row: str | None = None
        self.proc_search_query = ""
        self.tray_icon: Any = None
        self.last_alert_time: dict[str, float] = {}
        self.current_gpu_identity: tuple[tuple[Any, Any, Any], ...] = ()
        self.last_history_timestamp: datetime | None = None

        self.history_data = new_series()
        self.gpu_history: dict[str, dict[str, Any]] = {}
        self._use_nvml = True
        self._detail_visible = False
        self._full_output_due = False

        self.gpu_data_cache: dict[str, Any] = {}
        self._cache_lock = threading.Lock()
        self._snapshot_refresh_generation = 0
        self._manual_refresh_generation = 0
        self._manual_refresh_pending = False
        self._gui_after_id: str | None = None
        self.tray_event_queue: queue.Queue[str] = queue.Queue()
        self._tray_event_after_id: str | None = None
        self.stop_update = False
        self.update_event = threading.Event()
        self.update_thread: threading.Thread | None = None

        self.root.title(f"NVIDIA-SMI GPU Monitor v{VERSION}")
        self.root.geometry(
            f"{self.config['window_width']}x{self.config['window_height']}"
            f"{self.config['window_x']:+d}{self.config['window_y']:+d}"
        )

        self.setup_menu()
        self.apply_theme()
        self.init_gui()
        self.setup_keyboard_shortcuts()

        if self.config.get("always_on_top", False):
            self.root.attributes("-topmost", True)

        self.root.protocol("WM_DELETE_WINDOW", self.on_window_close)
        self._tray_event_after_id = self.root.after(50, self._poll_tray_events)
        self.start_background_update()
        self.tray_icon = setup_tray_icon(self)

    def setup_menu(self) -> None:
        menubar = Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = Menu(menubar, tearoff=0)
        menubar.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="Export to CSV", command=self.export_csv)
        file_menu.add_command(label="Export to JSON", command=self.export_json)
        file_menu.add_separator()
        file_menu.add_command(
            label="Exit", command=self.on_closing, accelerator="Ctrl+Q"
        )

        view_menu = Menu(menubar, tearoff=0)
        menubar.add_cascade(label="View", menu=view_menu)
        view_menu.add_command(
            label="Toggle Dark Mode",
            command=self.toggle_theme,
            accelerator="Ctrl+D",
        )
        self.always_on_top_var: tk.BooleanVar = tk.BooleanVar(
            value=self.config.get("always_on_top", False)
        )
        view_menu.add_checkbutton(
            label="Always on Top",
            command=self.toggle_always_on_top,
            variable=self.always_on_top_var,
        )
        self.compact_var = tk.BooleanVar(value=self.config.get("compact_cards", True))
        view_menu.add_checkbutton(
            label="Compact Multi-GPU Cards",
            command=self.toggle_compact_cards,
            variable=self.compact_var,
        )
        self.close_to_tray_var = tk.BooleanVar(
            value=self.config.get("close_to_tray", False)
        )
        view_menu.add_checkbutton(
            label="Close to Tray",
            command=self.toggle_close_to_tray,
            variable=self.close_to_tray_var,
        )
        view_menu.add_command(
            label="Refresh", command=self.manual_refresh, accelerator="F5"
        )
        view_menu.add_command(
            label="Show Graphs", command=self.show_graphs, accelerator="Ctrl+G"
        )

        settings_menu = Menu(menubar, tearoff=0)
        menubar.add_cascade(label="Settings", menu=settings_menu)
        settings_menu.add_command(
            label="Adjust Refresh Rate", command=lambda: open_refresh_rate_dialog(self)
        )
        settings_menu.add_command(
            label="Alert Settings", command=lambda: open_alert_settings_dialog(self)
        )
        settings_menu.add_command(
            label="Power Limit", command=lambda: open_power_limit_window(self)
        )

        help_menu = Menu(menubar, tearoff=0)
        menubar.add_cascade(label="Help", menu=help_menu)
        help_menu.add_command(
            label="About",
            command=lambda: show_about_dialog(VERSION, self.labels["gpu"].cget("text")),
        )

    def setup_keyboard_shortcuts(self) -> None:
        self.root.bind("<F5>", lambda _e: self.manual_refresh())
        self.root.bind("<Control-q>", lambda _e: self.on_closing())
        self.root.bind("<Control-d>", lambda _e: self.toggle_theme())
        self.root.bind("<Control-g>", lambda _e: self.show_graphs())

    def apply_theme(self) -> None:
        self.current_theme = DARK_THEME if self.config["dark_mode"] else LIGHT_THEME
        theme = self.current_theme
        self.root.configure(bg=theme["bg"])
        self._repaint_themed_widgets()

        style = ttk.Style()
        style.theme_use("clam")

        style.configure(
            ".",
            background=theme["bg"],
            foreground=theme["fg"],
            borderwidth=0,
            relief="flat",
        )
        style.configure("TFrame", background=theme["bg"])
        style.configure("TLabel", background=theme["bg"], foreground=theme["fg"])
        style.configure(
            "Title.TLabel",
            background=theme["bg"],
            foreground=theme["accent_text"],
            font=("Segoe UI", 12, "bold"),
        )
        style.configure(
            "Subtitle.TLabel",
            background=theme["bg"],
            foreground=theme["muted"],
            font=("Segoe UI", 9),
        )
        style.configure(
            "Header.TLabel",
            background=theme["card_bg"],
            foreground=theme["fg"],
            font=("Segoe UI", 11, "bold"),
        )
        style.configure(
            "Metric.TLabel",
            background=theme["card_bg"],
            foreground=theme["muted"],
            font=("Segoe UI", 9),
        )
        style.configure(
            "Value.TLabel",
            background=theme["card_bg"],
            foreground=theme["fg"],
            font=("Segoe UI Semibold", 11),
        )
        style.configure(
            "Accent.TButton",
            background=theme["button_bg"],
            foreground=theme["button_fg"],
            borderwidth=0,
            relief="flat",
            padding=(16, 6),
            font=("Segoe UI Semibold", 9),
        )
        style.map(
            "Accent.TButton",
            background=[
                ("active", theme["button_hover"]),
                ("pressed", theme["button_hover"]),
            ],
            relief=[("pressed", "flat")],
        )
        style.configure(
            "TButton",
            background=theme["card_bg"],
            foreground=theme["fg"],
            borderwidth=1,
            relief="flat",
            padding=(10, 5),
        )
        style.map(
            "TButton",
            background=[
                ("active", theme["hover_bg"]),
                ("pressed", theme["select_bg"]),
            ],
            foreground=[("active", theme["fg"])],
        )
        style.configure(
            "Treeview",
            bordercolor=theme["card_border"],
            lightcolor=theme["card_border"],
            darkcolor=theme["card_border"],
            background=theme["tree_bg"],
            foreground=theme["tree_fg"],
            fieldbackground=theme["tree_bg"],
            borderwidth=0,
            relief="flat",
            rowheight=self._row_height(),
        )
        style.configure(
            "Treeview.Heading",
            background=theme["card_bg"],
            foreground=theme["accent_text"],
            borderwidth=0,
            relief="flat",
            font=("Segoe UI Semibold", 9),
        )
        style.map(
            "Treeview.Heading",
            background=[("active", theme["hover_bg"])],
            relief=[("active", "flat")],
        )
        style.map(
            "Treeview",
            background=[("selected", theme["tree_select_bg"])],
            foreground=[("selected", theme["tree_select_fg"])],
        )
        style.configure(
            "Card.TFrame",
            background=theme["card_bg"],
            relief="flat",
            borderwidth=1,
            bordercolor=theme["card_border"],
        )
        style.configure(
            "Separator.TFrame",
            background=theme["separator"],
            relief="flat",
        )
        for prefix, key in (("Ok", "accent"), ("Warn", "warn"), ("Crit", "crit")):
            style.configure(
                f"{prefix}.Horizontal.TProgressbar",
                background=theme[key],
                troughcolor=theme["card_bg"],
                bordercolor=theme["card_border"],
                lightcolor=theme[key],
                darkcolor=theme[key],
                thickness=6,
            )
        for name in ("TEntry", "TCombobox"):
            style.configure(
                name,
                fieldbackground=theme["text_bg"],
                foreground=theme["text_fg"],
                insertcolor=theme["text_fg"],
                arrowcolor=theme["text_fg"],
                background=theme["card_bg"],
                bordercolor=theme["card_border"],
                lightcolor=theme["card_border"],
                darkcolor=theme["card_border"],
            )
        style.configure(
            "TScrollbar",
            background=theme["card_bg"],
            troughcolor=theme["bg"],
            bordercolor=theme["card_border"],
            lightcolor=theme["card_bg"],
            darkcolor=theme["card_bg"],
            arrowcolor=theme["muted"],
        )
        style.map(
            "TEntry",
            fieldbackground=[("disabled", theme["card_bg"])],
            foreground=[("disabled", theme["muted"])],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", theme["text_bg"])],
            foreground=[("readonly", theme["text_fg"])],
            selectbackground=[("readonly", theme["text_bg"])],
            selectforeground=[("readonly", theme["text_fg"])],
        )
        style.map("TScrollbar", background=[("disabled", theme["card_bg"])])
        style.map("TCheckbutton", background=[("active", theme["hover_bg"])])
        # The combobox drop-down list is a plain Tk listbox.
        self.root.option_add("*TCombobox*Listbox.background", theme["text_bg"])
        self.root.option_add("*TCombobox*Listbox.foreground", theme["text_fg"])
        style.configure("MainContainer.TFrame", background=theme["bg"])

    def _ui_scale(self) -> float:
        """Pixels per 96-DPI pixel, for sizes that fonts do not scale."""
        try:
            return max(1.0, self.root.winfo_fpixels("1i") / 96)
        except (AttributeError, tk.TclError):
            return 1.0

    def _row_height(self) -> int:
        try:
            line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        except tk.TclError:
            line = 16
        return max(26, line + 8)

    def _paint(self, widget: Any, **roles: str) -> Any:
        """Colour a plain Tk widget by theme role and remember it for toggles."""
        widget.configure(
            **{option: self.current_theme[role] for option, role in roles.items()}
        )
        self.__dict__.setdefault("_themed", []).append((widget, roles))
        return widget

    def _repaint_themed_widgets(self) -> None:
        for widget, roles in getattr(self, "_themed", []):
            widget.configure(
                **{option: self.current_theme[role] for option, role in roles.items()}
            )

    def toggle_theme(self) -> None:
        self.config["dark_mode"] = not self.config["dark_mode"]
        save_config(self.config)
        self.apply_theme()
        self._redraw_cards()
        self.refresh_process_table(self.last_process_list, force=True)

    def _redraw_cards(self) -> None:
        """Rebuild the cards and refill them from the last sample."""
        self.rebuild_gpu_cards()
        for gpu in self.current_gpus:
            widgets = self.gpu_cards.get(gpu["index"])
            if widgets:
                self._update_gpu_card(widgets, gpu)
        self._update_summary(self.current_gpus)

    def toggle_compact_cards(self) -> None:
        self.config["compact_cards"] = not self.config.get("compact_cards", True)
        self.compact_var.set(self.config["compact_cards"])
        save_config(self.config)
        self._redraw_cards()

    def toggle_close_to_tray(self) -> None:
        self.config["close_to_tray"] = not self.config.get("close_to_tray", False)
        self.close_to_tray_var.set(self.config["close_to_tray"])
        save_config(self.config)

    def on_window_close(self) -> None:
        """Hide to the tray only when there is a visible icon to restore from."""
        if (
            self.config.get("close_to_tray")
            and getattr(self.tray_icon, "visible", False) is True
        ):
            self.root.withdraw()
            return
        self.on_closing()

    def toggle_always_on_top(self) -> None:
        self.config["always_on_top"] = not self.config.get("always_on_top", False)
        if hasattr(self, "always_on_top_var"):
            self.always_on_top_var.set(self.config["always_on_top"])
        self.root.attributes("-topmost", self.config["always_on_top"])
        save_config(self.config)

    def show_graphs(self) -> None:
        if not self.graph_window:
            self.graph_window = HistoryGraphWindow(self)
        self.graph_window.show()

    def init_gui(self) -> None:
        self._build_header()
        self._build_toolbar()
        # Pack the status bar first so a short window cannot squeeze it out.
        self._build_status_bar()
        self._build_content()
        self.gpu_cards_container = ttk.Frame(
            self.cards_parent_frame, style="MainContainer.TFrame"
        )
        self.gpu_cards_container.pack(fill="x", pady=(0, 10))
        self._build_process_section(self.cards_parent_frame)
        self._build_detail_panel()

    def _build_header(self) -> None:
        header = self._paint(tk.Frame(self.root), bg="accent")
        header.pack(fill="x")
        content = self._paint(tk.Frame(header), bg="accent")
        content.pack(side="left", padx=20, pady=12)
        self._paint(
            tk.Label(content, text="NVIDIA GPU MONITOR", font=("Segoe UI", 8, "bold")),
            bg="accent",
            fg="header_muted",
        ).pack(anchor="w")

        # Start with Detecting GPU... (never blocks the main thread on startup)
        self.labels["gpu"] = self._paint(
            tk.Label(content, text="Detecting GPU...", font=("Segoe UI", 16, "bold")),
            bg="accent",
            fg="header_fg",
        )
        self.labels["gpu"].pack(anchor="w", pady=(2, 0))

        buttons = self._paint(tk.Frame(header), bg="accent")
        buttons.pack(side="right", padx=20, pady=12)
        self._paint(
            tk.Button(
                buttons,
                text="Power Settings",
                font=("Segoe UI Semibold", 9),
                relief="flat",
                borderwidth=1,
                highlightthickness=0,
                padx=16,
                pady=6,
                cursor="hand2",
                command=lambda: open_power_limit_window(self),
            ),
            bg="button_bg",
            fg="button_fg",
        ).pack()
        self._paint(tk.Frame(self.root, height=3), bg="header_gradient_end").pack(
            fill="x"
        )

    def _build_toolbar(self) -> None:
        toolbar = self._paint(tk.Frame(self.root), bg="bg")
        toolbar.pack(fill="x")
        inner = self._paint(tk.Frame(toolbar), bg="bg")
        inner.pack(side="left", padx=15, pady=6)
        for text, command, tooltip in (
            ("Refresh", self.manual_refresh, "Refresh now (F5)"),
            ("Graphs", self.show_graphs, "Open graphs (Ctrl+G)"),
            ("Theme", self.toggle_theme, "Toggle theme (Ctrl+D)"),
        ):
            button = self._paint(
                tk.Button(
                    inner,
                    text=text,
                    font=("Segoe UI", 8),
                    relief="flat",
                    borderwidth=1,
                    highlightthickness=0,
                    padx=12,
                    pady=3,
                    cursor="hand2",
                    command=command,
                ),
                bg="card_bg",
                fg="accent_text",
                activebackground="hover_bg",
                activeforeground="accent_text",
            )
            button.pack(side="left", padx=4)
            create_tooltip(button, tooltip)

    def _build_content(self) -> None:
        """Place GPU cards and process details inside a scrollable canvas."""
        shell = self._paint(tk.Frame(self.root), bg="bg")
        shell.pack(fill="both", expand=True, padx=20, pady=(10, 0))
        self.content_canvas = self._paint(
            tk.Canvas(shell, highlightthickness=0, yscrollincrement=24), bg="bg"
        )
        self.content_canvas.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(
            shell, orient="vertical", command=self.content_canvas.yview
        )
        scrollbar.pack(side="right", fill="y")
        self.content_canvas.configure(yscrollcommand=scrollbar.set)

        self.cards_parent_frame = ttk.Frame(
            self.content_canvas, style="MainContainer.TFrame"
        )
        self._cards_window = self.content_canvas.create_window(
            (0, 0), window=self.cards_parent_frame, anchor="nw"
        )
        self.cards_parent_frame.bind("<Configure>", self._update_content_scrollregion)
        self.content_canvas.bind("<Configure>", self._resize_content_window)
        # Child widgets cover the canvas, so listen application-wide.
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind_all(sequence, self._scroll_content, add="+")

    def _build_detail_panel(self) -> None:
        """Collapsible full nvidia-smi output."""
        self.labels["show_btn"] = ttk.Button(
            self.cards_parent_frame,
            text="Show Detailed Output",
            command=self.toggle_full_output,
        )
        self.labels["show_btn"].pack(pady=(4, 6))
        self.labels["full_output_frame"] = ttk.Frame(
            self.cards_parent_frame, style="Card.TFrame"
        )
        inner = ttk.Frame(self.labels["full_output_frame"], style="Card.TFrame")
        inner.pack(padx=10, pady=10, fill="both", expand=True)
        text = tk.Text(
            inner,
            height=10,
            width=90,
            font=("Consolas", 9),
            wrap="none",
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
            state="disabled",
        )
        self.labels["full_output_text"] = self._paint(text, bg="text_bg", fg="text_fg")
        text.pack(fill="both", expand=True)

    def toggle_full_output(self) -> None:
        frame = self.labels["full_output_frame"]
        if self._detail_visible:
            self._detail_visible = False
            frame.pack_forget()
            self.labels["show_btn"].config(text="Show Detailed Output")
            return
        self._detail_visible = True
        self._full_output_due = True
        frame.pack(fill="both", expand=True, pady=(5, 5))
        self.labels["show_btn"].config(text="Hide Detailed Output")
        self.manual_refresh()

    def _build_status_bar(self) -> None:
        bar = self._paint(tk.Frame(self.root), bg="accent_light")
        bar.pack(side="bottom", fill="x")
        self.labels["status"] = self._paint(
            tk.Label(
                bar, text="Initializing system...", font=("Segoe UI", 8), anchor="w"
            ),
            bg="accent_light",
            fg="fg",
        )
        self.labels["status"].pack(side="left", fill="x", expand=True, padx=20, pady=6)

    def _update_content_scrollregion(self, _event: tk.Event | None = None) -> None:
        self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))

    def _resize_content_window(self, event: tk.Event) -> None:
        self.content_canvas.itemconfigure(self._cards_window, width=event.width)

    def _scroll_content(self, event: tk.Event) -> str | None:
        widget = event.widget
        # Dialogs and other windows keep their own wheel behaviour.
        if not str(widget).startswith(str(self.content_canvas)):
            return None
        scrollable = (
            self.labels.get("proc_table"),
            self.labels.get("full_output_text"),
        )
        if widget in scrollable and widget.yview() != (0.0, 1.0):
            return None
        if self.content_canvas.yview() != (0.0, 1.0):
            up = getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0
            self.content_canvas.yview_scroll(-1 if up else 1, "units")
        return "break"

    def check_alerts(self, gpus: list[dict[str, Any]]) -> None:
        """Check all GPUs against configured alert thresholds."""
        if not self.config.get("alert_enabled", True) or not PLYER_AVAILABLE:
            self._reset_util_timers()
            return

        now = time.time()
        alert_temp = self.config.get("alert_temp", 80)
        alert_util = self.config.get("alert_util", 90)
        high_since = self.__dict__.setdefault("_util_high_since", {})
        for missing in set(high_since) - {gpu.get("index", 0) for gpu in gpus}:
            del high_since[missing]

        for gpu in gpus:
            idx = gpu.get("index", 0)
            temp = gpu.get("temperature")
            if temp is not None and temp >= alert_temp:
                self._notify(
                    f"temp_{idx}",
                    now,
                    f"GPU {idx} Temperature Alert",
                    f"GPU {idx} is {temp}°C (threshold: {alert_temp}°C)",
                )

            util = gpu.get("utilization")
            if util is None or util < alert_util:
                high_since.pop(idx, None)
                continue
            started = high_since.setdefault(idx, now)
            if (
                self.config.get("alert_util_enabled", False)
                and now - started >= UTIL_ALERT_SUSTAIN_SECONDS
            ):
                self._notify(
                    f"util_{idx}",
                    now,
                    f"GPU {idx} Utilization Alert",
                    f"GPU {idx} has been at or above {alert_util}% for "
                    f"{UTIL_ALERT_SUSTAIN_SECONDS} seconds",
                )

    def _reset_util_timers(self) -> None:
        """A gap in readings ends any sustained-utilization interval."""
        self.__dict__.pop("_util_high_since", None)

    def _notify(self, key: str, now: float, title: str, message: str) -> None:
        """Send one desktop notification per key every five minutes."""
        if now - self.last_alert_time.get(key, 0) <= 300:
            return
        try:
            notification.notify(
                title=title,
                message=message,
                app_name="NVIDIA-SMI Monitor",
                timeout=5,
            )
        except Exception:
            # Backends raise their own types (for example DBusException); a
            # failed notification must not stop the refresh loop.
            pass
        self.last_alert_time[key] = now

    def _publish_gpu_data_snapshot(self, snapshot: dict[str, Any]) -> None:
        """Atomically publish a complete cache snapshot from the worker."""
        with self._cache_lock:
            updated = dict(self.gpu_data_cache)
            if "error" in snapshot:
                updated["error"] = snapshot["error"]
            else:
                updated.pop("error", None)
            updated.update(snapshot)
            self.gpu_data_cache = updated
            if "_refresh_generation" in snapshot:
                self._snapshot_refresh_generation = snapshot["_refresh_generation"]

    def _read_gpu_data_snapshot(self) -> dict[str, Any]:
        """Return one consistent copy of the latest worker snapshot."""
        with self._cache_lock:
            snapshot = dict(self.gpu_data_cache)
            snapshot["_refresh_generation"] = getattr(
                self, "_snapshot_refresh_generation", 0
            )
            return snapshot

    def _schedule_gui_update(self, delay_ms: int, *, replace: bool = False) -> None:
        """Keep exactly one scheduled GUI refresh on Tk's main thread."""
        if self.stop_update:
            return

        callback_id = getattr(self, "_gui_after_id", None)
        if callback_id is not None:
            if not replace:
                return
            try:
                self.root.after_cancel(callback_id)
            except tk.TclError:
                pass

        self._gui_after_id = self.root.after(delay_ms, self._run_scheduled_gui_update)

    def _run_scheduled_gui_update(self) -> None:
        self._gui_after_id = None
        self.update_gui()

    def start_background_update(self) -> None:
        """Start single background worker thread to query nvidia-smi."""
        self.stop_update = False

        def background_worker() -> None:
            full_output_counter = 0
            reader: NvmlReader | None = None
            nvml_wait = 0
            while not self.stop_update:
                with self._cache_lock:
                    refresh_generation = getattr(self, "_manual_refresh_generation", 0)
                try:
                    data = None
                    if getattr(self, "_use_nvml", False):
                        if reader is None and nvml_wait == 0:
                            reader = NvmlReader.create()
                            nvml_wait = NVML_RETRY_CYCLES
                        elif reader is None:
                            nvml_wait -= 1
                        if reader is not None:
                            data = reader.read()
                            if data is None:
                                reader.close()
                                reader = None
                    if data is None:
                        gpu_output, proc_output = get_nvidia_smi_output()
                        gpus, processes = None, None
                    else:
                        gpu_output, proc_output = "", ""
                        gpus, processes = data
                    snapshot: dict[str, Any] = {
                        "gpu_output": gpu_output,
                        "proc_output": proc_output,
                        "gpus": gpus,
                        "processes": processes,
                        "timestamp": datetime.now(),
                        "_refresh_generation": refresh_generation,
                    }

                    if getattr(self, "_detail_visible", False):
                        if getattr(self, "_full_output_due", False):
                            self._full_output_due = False
                            full_output_counter = 0
                        if full_output_counter == 0:
                            snapshot["full_output"] = get_full_output(timeout=5)
                        full_output_counter = (full_output_counter + 1) % 5
                    self._publish_gpu_data_snapshot(snapshot)
                except (subprocess.SubprocessError, OSError, ValueError) as exc:
                    self._publish_gpu_data_snapshot(
                        {
                            "error": str(exc),
                            "_refresh_generation": refresh_generation,
                        }
                    )

                # Sleep in increments or wait for manual refresh event
                wait_sec = self.config["refresh_rate"] / 1000
                self.update_event.wait(timeout=wait_sec)
                self.update_event.clear()
            if reader is not None:
                reader.close()

        self.update_thread = threading.Thread(target=background_worker, daemon=True)
        self.update_thread.start()
        self.update_gui()

    def manual_refresh(self) -> None:
        """Trigger immediate background fetch without spawning duplicate loops."""
        self.labels["status"].config(text="Refreshing metrics...")
        with self._cache_lock:
            self._manual_refresh_generation = (
                getattr(self, "_manual_refresh_generation", 0) + 1
            )
        self._manual_refresh_pending = True
        self.update_event.set()
        self._schedule_gui_update(50, replace=True)

    def update_gui(self) -> None:
        """Main thread GUI refresh function."""
        if self.stop_update:
            return

        data_snapshot = self._read_gpu_data_snapshot()
        if getattr(self, "_manual_refresh_pending", False):
            refresh_generation = data_snapshot.get("_refresh_generation", 0)
            if refresh_generation < self._manual_refresh_generation:
                self._schedule_gui_update(100)
                return
            self._manual_refresh_pending = False

        if "error" in data_snapshot:
            self._reset_util_timers()
            self.labels["gpu"].config(text=f"Error: {data_snapshot['error']}")
            self._schedule_gui_update(3000)
            return

        if "gpu_output" not in data_snapshot:
            self._schedule_gui_update(300)
            return

        timestamp = data_snapshot.get("timestamp", datetime.now())
        gpus = data_snapshot.get("gpus")
        if gpus is None:
            gpu_output = data_snapshot.get("gpu_output", "")
            if gpu_output.startswith("Error"):
                self._reset_util_timers()
                self.labels["gpu"].config(text=gpu_output)
                self.labels["status"].config(
                    text=f"Error at {timestamp.strftime('%H:%M:%S')}"
                )
                self._schedule_gui_update(3000)
                return
            gpus = parse_gpu_metrics(gpu_output)
            uuid_to_index = {
                g["uuid"]: g["index"] for g in gpus if g.get("uuid") is not None
            }
            processes = parse_processes(
                data_snapshot.get("proc_output", ""), uuid_to_index=uuid_to_index
            )
        else:
            processes = data_snapshot.get("processes") or []
        if not gpus:
            processes = []
        self.last_process_list = processes
        self._sync_header_and_cards(gpus)

        time_str = timestamp.strftime("%H:%M:%S")
        if not gpus:
            self._reset_util_timers()
            self.refresh_process_table(processes)
            self.labels["status"].config(
                text=f"No NVIDIA GPUs detected · Last checked {time_str}"
            )
            self._schedule_gui_update(self.config["refresh_rate"])
            return

        for gpu in gpus:
            widgets = self.gpu_cards.get(gpu["index"])
            if widgets:
                self._update_gpu_card(widgets, gpu)
        self._update_summary(gpus)
        self._record_history(timestamp, gpus)
        self.check_alerts(gpus)
        self.refresh_process_table(processes)
        self._update_detail_output(data_snapshot.get("full_output"))

        rate_sec = self.config["refresh_rate"] / 1000
        self.labels["status"].config(
            text=f"Last updated {time_str} · Refresh rate {rate_sec:.1f}s"
        )
        self._update_tray_title(gpus)
        self._schedule_gui_update(self.config["refresh_rate"])

    def _sync_header_and_cards(self, gpus: list[dict[str, Any]]) -> None:
        if not gpus:
            self.labels["gpu"].config(text="No NVIDIA GPUs detected")
        elif len(gpus) == 1:
            self.labels["gpu"].config(text=gpus[0]["name"])
        else:
            self.labels["gpu"].config(text=f"{gpus[0]['name']} (+{len(gpus) - 1} more)")

        identity = tuple(
            (gpu.get("index"), gpu.get("name"), gpu.get("uuid")) for gpu in gpus
        )
        identity_changed = identity != self.current_gpu_identity
        indices_changed = set(self.gpu_cards) != {gpu["index"] for gpu in gpus}
        self.current_gpus = [dict(gpu) for gpu in gpus]
        self.current_gpu_identity = identity
        if identity_changed or indices_changed:
            self.rebuild_gpu_cards()

    def _update_detail_output(self, output: str | None) -> None:
        """Replace the full output only when it changed, keeping the scroll."""
        widget = self.labels.get("full_output_text")
        if widget is None or output is None or not widget.winfo_viewable():
            return
        if widget.get("1.0", "end-1c") == output:
            return
        vertical, horizontal = widget.yview()[0], widget.xview()[0]
        widget.config(state="normal")
        widget.delete("1.0", tk.END)
        widget.insert("1.0", output)
        widget.config(state="disabled")
        widget.yview_moveto(vertical)
        widget.xview_moveto(horizontal)

    def _update_tray_title(self, gpus: list[dict[str, Any]]) -> None:
        if not self.tray_icon:
            return
        peak_u = max((g.get("utilization") or 0) for g in gpus)
        peak_t = max((g.get("temperature") or 0) for g in gpus)
        title = f"GPU: {peak_u:.0f}% | Temp: {peak_t}°C"
        if getattr(self.tray_icon, "title", None) != title:
            self.tray_icon.title = title

    def _poll_tray_events(self) -> None:
        """Apply tray requests on Tk's main thread."""
        self._tray_event_after_id = None
        if self.stop_update:
            return

        while True:
            try:
                event = self.tray_event_queue.get_nowait()
            except queue.Empty:
                break
            if event == "show":
                self.root.deiconify()
                self.root.lift()
            elif event == "quit":
                self.on_closing()
                return

        if not self.stop_update:
            self._tray_event_after_id = self.root.after(50, self._poll_tray_events)

    def on_closing(self) -> None:
        if self.stop_update:
            return
        self.stop_update = True
        self.update_event.set()
        if self._gui_after_id is not None:
            try:
                self.root.after_cancel(self._gui_after_id)
            except tk.TclError:
                pass
            self._gui_after_id = None
        if self._tray_event_after_id is not None:
            try:
                self.root.after_cancel(self._tray_event_after_id)
            except tk.TclError:
                pass
            self._tray_event_after_id = None

        geometry = self.root.geometry()
        match = re.match(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)$", geometry)
        if match:
            self.config["window_width"] = int(match.group(1))
            self.config["window_height"] = int(match.group(2))
            self.config["window_x"] = int(match.group(3))
            self.config["window_y"] = int(match.group(4))

        save_config(self.config)

        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except (OSError, RuntimeError, AttributeError):
                pass

        self.root.quit()
        self.root.destroy()


def enable_dpi_awareness() -> None:
    """Stop Windows from bitmap-stretching the window on scaled displays."""
    if platform.system() != "Windows":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def main() -> None:
    enable_dpi_awareness()
    root = tk.Tk()
    _app = GPUMonitorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
