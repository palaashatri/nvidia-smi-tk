# NVIDIA-SMI GUI Monitor

A real-time graphical interface for monitoring NVIDIA GPU status through
`nvidia-smi`, with color-coded metrics, multi-GPU support, process table
filtering and power-limit adjustment. Built with Python and Tkinter, it runs on
Windows and Linux (macOS is not supported: current Macs have no NVIDIA driver).

![Multi-GPU overview](docs/screenshots/multi_gpu_overview.png)

| Process table search & filter | Power limit configuration |
|:---:|:---:|
| ![Process table search and filter](docs/screenshots/process_search_filter.png) | ![Power limit dialog](docs/screenshots/power_limit_dialog.png) |

![Light theme](docs/screenshots/light_mode_overview.png)

## Features

- **Real-time monitoring** with fast, configurable periodic updates
- **Color-coded display** for utilization, memory, temperature and power draw
- **Multi-GPU support**: compact rows or a full card per GPU, plus a combined overview
- **Process monitoring & search** with a live filter, full path on hover, PID/name copying and graceful-then-forced termination
- **Power limit control** per GPU with min/max validation and reset to default (polkit `pkexec` on Linux, UAC elevation on Windows)
- **Laptop & cloud resilience**: defensive parsing of `[N/A]` and `[Not Supported]` fields
- **Full nvidia-smi output** in a collapsible section
- **History graphs** (optional `matplotlib`) kept per GPU
- **NVML support**: read metrics in-process when `nvidia-ml-py` is installed
- **Tray icon and desktop alerts** (optional `pystray`/`pillow` and `plyer`)
- **CSV/JSON history export** using only the standard library
- **Windows and Linux**; the core runs on the Python standard library alone

## Requirements

- NVIDIA GPU with a driver that provides the `nvidia-smi` utility
- Python 3.10 or higher
- Tkinter (usually included with Python)

## Install

```bash
# Optional extras: history graphs, NVML, tray icon, desktop notifications
python -m pip install -r requirements.txt
```

## Run

```bash
python App.py
```

## Usage

The dashboard refreshes every 2-3 seconds and shows each GPU's utilization,
memory, temperature and power draw. Use the process table to search running GPU
processes, adjust power limits per GPU, and export the in-memory history (last
60 samples per GPU) as CSV or JSON from the File menu. Configuration is stored in
`~/.nvidia_smi_tk_config.json`.

## License

MIT. See [LICENSE](LICENSE).
