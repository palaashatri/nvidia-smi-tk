"""Optional NVML reader (nvidia-ml-py) that avoids spawning nvidia-smi.

Returns the same dictionaries as the parsers in nvidia_smi.py. Every failure is
reported as None so callers can fall back to the CLI.
"""

from __future__ import annotations

import platform
from collections.abc import Callable
from typing import Any

try:
    import pynvml
except ImportError:
    pynvml = None

_MIB = 1024 * 1024


def _text(value: Any) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


class NvmlReader:
    """One NVML session. Create and use it on the worker thread only."""

    def __init__(self, nvml: Any) -> None:
        self.nvml = nvml

    @classmethod
    def create(cls) -> NvmlReader | None:
        if pynvml is None:
            return None
        try:
            pynvml.nvmlInit()
        except Exception:
            # No driver or no NVML library: the CLI will report why.
            return None
        return cls(pynvml)

    def close(self) -> None:
        try:
            self.nvml.nvmlShutdown()
        except Exception:
            pass

    def _optional(self, call: Callable[[], Any]) -> Any:
        """Return None for a metric this board does not support."""
        try:
            return call()
        except self.nvml.NVMLError:
            return None

    def _memory(self, handle: Any) -> tuple[float | None, float | None]:
        nvml = self.nvml
        info = None
        # Version 2 excludes driver-reserved memory, matching nvidia-smi.
        version = getattr(nvml, "nvmlMemory_v2", None)
        if version is not None:
            info = self._optional(
                lambda: nvml.nvmlDeviceGetMemoryInfo(handle, version=version)
            )
        if info is None:
            info = self._optional(lambda: nvml.nvmlDeviceGetMemoryInfo(handle))
        if info is None:
            return None, None
        return float(info.used // _MIB), float(info.total // _MIB)

    def _gpu(self, index: int, handle: Any) -> dict[str, Any]:
        nvml = self.nvml
        optional = self._optional
        utilization = optional(lambda: nvml.nvmlDeviceGetUtilizationRates(handle))
        used, total = self._memory(handle)
        draw = optional(lambda: nvml.nvmlDeviceGetPowerUsage(handle))
        limit = optional(lambda: nvml.nvmlDeviceGetPowerManagementLimit(handle))
        return {
            "index": index,
            "uuid": _text(nvml.nvmlDeviceGetUUID(handle)),
            "name": _text(nvml.nvmlDeviceGetName(handle)),
            "utilization": None if utilization is None else float(utilization.gpu),
            "mem_used": used,
            "mem_total": total,
            "temperature": optional(
                lambda: nvml.nvmlDeviceGetTemperature(handle, nvml.NVML_TEMPERATURE_GPU)
            ),
            "power_draw": None if draw is None else draw / 1000,
            "power_limit": None if limit is None else limit / 1000,
            "fan_speed": optional(lambda: nvml.nvmlDeviceGetFanSpeed(handle)),
            "clock_gpu": optional(
                lambda: nvml.nvmlDeviceGetClockInfo(handle, nvml.NVML_CLOCK_GRAPHICS)
            ),
            "clock_mem": optional(
                lambda: nvml.nvmlDeviceGetClockInfo(handle, nvml.NVML_CLOCK_MEM)
            ),
        }

    def _processes(self, index: int, handle: Any) -> list[dict[str, str]]:
        nvml = self.nvml
        queries = [nvml.nvmlDeviceGetComputeRunningProcesses]
        if platform.system() == "Windows":
            # WDDM's compute-app CLI query also lists graphics processes.
            queries.append(nvml.nvmlDeviceGetGraphicsRunningProcesses)
        found: dict[int, Any] = {}
        for query in queries:
            # A failed query must not look like "no processes": let it raise
            # so that read() falls back to the CLI.
            for process in query(handle):
                if found.get(process.pid) is None:
                    found[process.pid] = process.usedGpuMemory
        rows = []
        for pid, memory in found.items():
            name = self._optional(lambda: nvml.nvmlSystemGetProcessName(pid))
            rows.append(
                {
                    "gpu": str(index),
                    "pid": str(pid),
                    "name": _text(name) if name else "[Unavailable]",
                    "mem": "N/A" if memory is None else str(memory // _MIB),
                }
            )
        return rows

    def read(self) -> tuple[list[dict[str, Any]], list[dict[str, str]]] | None:
        """Return (gpus, processes), or None if the CLI should be used."""
        try:
            gpus: list[dict[str, Any]] = []
            processes: list[dict[str, str]] = []
            for index in range(self.nvml.nvmlDeviceGetCount()):
                handle = self.nvml.nvmlDeviceGetHandleByIndex(index)
                gpus.append(self._gpu(index, handle))
                processes.extend(self._processes(index, handle))
        except Exception:
            return None
        return (gpus, processes) if gpus else None
