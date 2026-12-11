"""Running-process table: filtering, sorting, tooltips and task control."""

from __future__ import annotations

import subprocess
import tkinter as tk
from tkinter import Menu, messagebox, ttk
from typing import Any, Callable

from nvidia_smi import display_process_name
from ui.process_control import IdentityUnknown, process_identity, stop_process

_COLUMNS = {"GPU": 0, "PID": 1, "Name": 2, "Memory": 3}
GRACE_PERIOD_MS = 3000


class ProcessTableMixin:
    """Process table behaviour for GPUMonitorApp."""

    def _build_process_section(self, parent: Any) -> None:
        container = ttk.Frame(parent, style="MainContainer.TFrame")
        container.pack(fill="both", expand=True, pady=(5, 10))

        header = ttk.Frame(container, style="MainContainer.TFrame")
        header.pack(fill="x", pady=(5, 6))
        self.labels["proc_label"] = ttk.Label(
            header, text="RUNNING PROCESSES", style="Title.TLabel"
        )
        self.labels["proc_label"].pack(side="left", anchor="w")

        filter_box = ttk.Frame(header, style="MainContainer.TFrame")
        filter_box.pack(side="right")
        ttk.Label(filter_box, text="Filter:", font=("Segoe UI", 9)).pack(
            side="left", padx=(0, 5)
        )
        self.filter_entry_var = tk.StringVar()
        self.filter_entry_var.trace_add("write", lambda *args: self.apply_proc_filter())
        ttk.Entry(filter_box, textvariable=self.filter_entry_var, width=18).pack(
            side="left"
        )

        card = ttk.Frame(container, style="Card.TFrame")
        card.pack(fill="both", expand=True)
        inner = ttk.Frame(card, style="Card.TFrame")
        inner.pack(padx=10, pady=10, fill="both", expand=True)

        table = ttk.Treeview(inner, columns=tuple(_COLUMNS), show="headings", height=6)
        self.labels["proc_table"] = table
        scale = self._ui_scale()
        for column, heading, width, anchor in (
            ("GPU", "GPU", 50, "center"),
            ("PID", "PROCESS ID", 90, "center"),
            ("Name", "APPLICATION NAME", 380, "w"),
            ("Memory", "VRAM USAGE", 120, "center"),
        ):
            table.heading(
                column,
                text=heading,
                command=lambda name=column: self.sort_treeview(name),
            )
            table.column(column, width=int(width * scale), anchor=anchor)

        self.proc_context = Menu(inner, tearoff=0)
        self.proc_context.add_command(
            label="Copy PID", command=lambda: self.copy_selected_value(1)
        )
        self.proc_context.add_command(
            label="Copy Name", command=lambda: self.copy_selected_value(2)
        )
        self.proc_context.add_separator()
        self.proc_context.add_command(label="End Task", command=self.end_selected_task)

        scrollbar = ttk.Scrollbar(inner, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        table.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def show_context(event: tk.Event) -> None:
            row = table.identify_row(event.y)
            if row:
                table.selection_set(row)
            try:
                self.proc_context.tk_popup(event.x_root, event.y_root)
            finally:
                self.proc_context.grab_release()

        table.bind("<Motion>", self._on_process_tree_motion)
        table.bind("<Leave>", lambda _event: self._clear_hover())
        table.bind("<Button-3>", show_context)

    def sort_treeview(self, col: str) -> None:
        if self.sort_column == col:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_column = col
            self.sort_reverse = False

        column_index = _COLUMNS.get(col)
        if column_index is None:
            return

        tree = self.labels["proc_table"]
        ordered = self._sort_process_rows(
            list(tree.get_children("")),
            column_index,
            self.sort_reverse,
            lambda item_id: tuple(str(value) for value in tree.item(item_id, "values")),
        )
        for index, item_id in enumerate(ordered):
            tree.move(item_id, "", index)

    @staticmethod
    def _sort_process_rows(
        rows: list[Any],
        column_index: int,
        reverse: bool,
        values_for: Callable[[Any], tuple[str, ...]],
    ) -> list[Any]:
        def sort_key(row: Any) -> tuple[int, Any]:
            value = values_for(row)[column_index]
            try:
                return 0, float(value.split()[0])
            except (ValueError, IndexError):
                return 1, value.casefold()

        return sorted(rows, key=sort_key, reverse=reverse)

    def _selected_row(self) -> tuple[str, tuple[str, str, str, str]] | None:
        """Return (item id, values) with the full process name restored."""
        tree = self.labels["proc_table"]
        selection = tree.selection()
        if not selection:
            return None
        item_id = selection[0]
        values = [str(value) for value in tree.item(item_id, "values")]
        if len(values) < 4:
            return None
        values[2] = getattr(self, "_row_full_names", {}).get(item_id, values[2])
        return item_id, tuple(values)

    def copy_selected_value(self, column_index: int) -> None:
        selected = self._selected_row()
        if selected is None or column_index >= len(selected[1]):
            return
        value = selected[1][column_index]
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.labels["status"].config(text=f"Copied: {value}")

    def end_selected_task(self) -> None:
        selected = self._selected_row()
        if selected is None:
            return
        _gpu, pid_text, name, _memory = selected[1]
        if not messagebox.askyesno("End Task", f"End process {name} (PID {pid_text})?"):
            return
        pid = int(pid_text)
        try:
            identity = process_identity(pid)
        except IdentityUnknown:
            identity = None  # Ask politely, but never offer to force.
        else:
            if identity is None:
                self.labels["status"].config(text=f"Process {pid} already exited")
                return
        try:
            stop_process(pid)
        except subprocess.SubprocessError:
            # Windows refuses to close windowless processes without /F.
            self._offer_force_stop(pid, name, identity)
            return
        except OSError as exc:
            messagebox.showerror("Error", f"Could not end task: {exc}")
            return
        self.labels["status"].config(text=f"Asked process {pid} to exit...")
        self.root.after(
            GRACE_PERIOD_MS, lambda: self._offer_force_stop(pid, name, identity)
        )

    def _still_running(self, pid: int, identity: str | None) -> bool:
        """Report the outcome unless the same process is confirmed alive."""
        try:
            current = None if identity is None else process_identity(pid)
        except IdentityUnknown:
            identity = None
        if identity is None:
            message = f"Could not confirm whether process {pid} exited"
        elif current != identity:
            message = f"Ended process {pid}"
        else:
            return True
        self.labels["status"].config(text=message)
        return False

    def _offer_force_stop(self, pid: int, name: str, identity: str | None) -> None:
        if not self._still_running(pid, identity):
            return
        if not messagebox.askyesno(
            "Force End Task",
            f"{name} (PID {pid}) is still running.\n"
            "Force it to stop? Unsaved work will be lost.",
        ):
            return
        # The process may have exited while the question was open.
        if not self._still_running(pid, identity):
            return
        try:
            stop_process(pid, force=True)
            self.labels["status"].config(text=f"Ended process {pid}")
        except (subprocess.SubprocessError, OSError) as exc:
            messagebox.showerror("Error", f"Could not end task: {exc}")

    def apply_proc_filter(self) -> None:
        """Filter running processes in the treeview based on user search query."""
        self.proc_search_query = self.filter_entry_var.get().strip().lower()
        self.refresh_process_table(self.last_process_list, force=True)

    def refresh_process_table(
        self, processes: list[dict[str, str]], force: bool = False
    ) -> None:
        """Update process treeview with optional filtering and striping."""
        table = self.labels["proc_table"]
        query = self.proc_search_query
        filtered = [
            p
            for p in processes
            if not query
            or query in p.get("name", "").lower()
            or query in p.get("pid", "").lower()
        ]

        selected_key: tuple[str, ...] | None = None
        selection = table.selection()
        if selection:
            selected_values = table.item(selection[0], "values")
            if len(selected_values) >= 3:
                selected_key = tuple(str(value) for value in selected_values[:3])

        # The last element is the full name; only the first four are displayed.
        rows = [
            (
                str(p.get("gpu", "0")),
                str(p.get("pid", "")),
                display_process_name(str(p.get("name", ""))),
                str(p.get("mem", "")),
                str(p.get("name", "")),
            )
            for p in filtered
        ]
        column_index = _COLUMNS.get(self.sort_column) if self.sort_column else None
        if column_index is not None:
            rows = self._sort_process_rows(
                rows, column_index, self.sort_reverse, lambda row: row
            )

        item_ids = list(table.get_children())
        current = [
            tuple(str(value) for value in table.item(item)["values"])
            for item in item_ids
        ]
        if force or current != [row[:4] for row in rows]:
            self.hover_row = None
            self._hide_path_tooltip()
            table.delete(*table.get_children())
            theme = self.current_theme
            table.tag_configure(
                "even", background=theme["tree_bg"], foreground=theme["tree_fg"]
            )
            table.tag_configure(
                "odd", background=theme["tree_alt_bg"], foreground=theme["tree_fg"]
            )
            table.tag_configure(
                "hover", background=theme["hover_bg"], foreground=theme["fg"]
            )
            item_ids = []
            selected_item: str | None = None
            for position, row in enumerate(rows):
                tag = "even" if position % 2 == 0 else "odd"
                item_id = table.insert("", "end", values=row[:4], tags=(tag,))
                item_ids.append(item_id)
                if selected_key == row[:3]:
                    selected_item = item_id
            if selected_item is not None:
                table.selection_set(selected_item)
        self._row_full_names = {item: row[4] for item, row in zip(item_ids, rows)}

    def _on_process_tree_motion(self, event: tk.Event) -> None:
        tree = self.labels["proc_table"]
        row = tree.identify_row(event.y)
        if row == self.hover_row:
            return
        self._clear_hover()
        self.hover_row = row
        if row:
            tags = list(tree.item(row, "tags"))
            if "hover" not in tags:
                tags.append("hover")
            tree.item(row, tags=tags)
            self._show_path_tooltip(event, row)

    def _clear_hover(self) -> None:
        self._hide_path_tooltip()
        if self.hover_row:
            tree = self.labels["proc_table"]
            try:
                tags = [
                    tag for tag in tree.item(self.hover_row, "tags") if tag != "hover"
                ]
                tree.item(self.hover_row, tags=tags)
            except tk.TclError:
                pass
        self.hover_row = None

    def _show_path_tooltip(self, event: tk.Event, row: str) -> None:
        full = getattr(self, "_row_full_names", {}).get(row)
        if not full or not hasattr(event, "x_root"):
            return
        values = self.labels["proc_table"].item(row, "values")
        if full == str(values[2]):
            return
        tooltip = tk.Toplevel(self.labels["proc_table"])
        tooltip.wm_overrideredirect(True)
        tooltip.wm_geometry(f"+{event.x_root + 15}+{event.y_root + 15}")
        tk.Label(
            tooltip,
            text=full,
            background="#1a1a1a",
            foreground="#e8e8e8",
            padx=8,
            pady=4,
        ).pack()
        self._path_tooltip = tooltip

    def _hide_path_tooltip(self) -> None:
        tooltip = getattr(self, "_path_tooltip", None)
        if tooltip is not None:
            self._path_tooltip = None
            try:
                tooltip.destroy()
            except tk.TclError:
                pass
