# NVIDIA-SMI GUI Monitor

![Multi-GPU overview](docs/screenshots/multi_gpu_overview.png)

![Process table search and filter](docs/screenshots/process_search_filter.png)

## Build / Run / Install

Requires Python 3.10+ with Tkinter, an NVIDIA GPU and a driver that provides `nvidia-smi`.

```bash
# Optional extras (history graphs, NVML, tray icon, desktop notifications)
python -m pip install -r requirements.txt

# Run the app
python App.py
```

## License

MIT. See [LICENSE](LICENSE).
