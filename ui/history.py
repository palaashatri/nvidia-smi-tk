"""Per-GPU metric history and CSV/JSON export."""

from __future__ import annotations

import csv
import json
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox
from typing import Any

HISTORY_SIZE = 60
SERIES_KEYS = ("time", "utilization", "temperature", "power", "memory")


def new_series() -> dict[str, deque]:
    return {key: deque(maxlen=HISTORY_SIZE) for key in SERIES_KEYS}


class HistoryMixin:
    """History recording and export for GPUMonitorApp.

    history_data is the series of the first GPU seen; gpu_history holds every
    GPU's series, keyed by UUID.
    """

    def _record_history(self, timestamp: datetime, gpus: list[dict[str, Any]]) -> bool:
        """Append one sample per GPU, preserving unsupported values as gaps."""
        if timestamp == self.last_history_timestamp:
            return False
        histories = self.__dict__.setdefault("gpu_history", {})
        for gpu in gpus:
            key = gpu.get("uuid") or str(gpu.get("index", 0))
            entry = histories.get(key)
            if entry is None:
                series = self.history_data if not histories else new_series()
                entry = histories[key] = {"series": series}
            entry["index"] = gpu.get("index", 0)
            entry["name"] = gpu.get("name", "")

            used, total = gpu.get("mem_used"), gpu.get("mem_total")
            series = entry["series"]
            series["time"].append(timestamp.strftime("%H:%M:%S"))
            series["utilization"].append(gpu.get("utilization"))
            series["temperature"].append(gpu.get("temperature"))
            series["power"].append(gpu.get("power_draw"))
            series["memory"].append(
                used / total * 100
                if used is not None and total is not None and total > 0
                else None
            )
        self.last_history_timestamp = timestamp
        return True

    def _history_rows(self) -> list[dict[str, Any]]:
        rows = []
        for entry in sorted(
            getattr(self, "gpu_history", {}).values(), key=lambda item: item["index"]
        ):
            series = entry["series"]
            for values in zip(*(series[key] for key in SERIES_KEYS)):
                sample = dict(zip(SERIES_KEYS, values))
                rows.append(
                    {
                        "timestamp": sample.pop("time"),
                        "gpu": entry["index"],
                        "gpu_name": entry["name"],
                        **sample,
                    }
                )
        return rows

    def export_csv(self) -> None:
        filename = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV files", "*.csv")]
        )
        if not filename:
            return
        try:
            with open(filename, "w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(
                    [
                        "Timestamp",
                        "GPU",
                        "GPU Name",
                        "Utilization (%)",
                        "Temperature (C)",
                        "Power (W)",
                        "Memory (%)",
                    ]
                )
                writer.writerows(row.values() for row in self._history_rows())
            messagebox.showinfo("Success", f"Data exported to {filename}")
        except OSError:
            messagebox.showerror("Error", "Failed to export CSV.")

    def export_json(self) -> None:
        filename = filedialog.asksaveasfilename(
            defaultextension=".json", filetypes=[("JSON files", "*.json")]
        )
        if not filename:
            return
        try:
            data = {
                "export_time": datetime.now().isoformat(),
                "gpu_name": self.labels["gpu"].cget("text"),
                "data": self._history_rows(),
            }
            with open(filename, "w", encoding="utf-8") as stream:
                json.dump(data, stream, indent=2)
            messagebox.showinfo("Success", f"Data exported to {filename}")
        except OSError:
            messagebox.showerror("Error", "Failed to export JSON.")
