"""Behaviour added or fixed after the code audit (issues #10-#35)."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
import types
import unittest
from datetime import datetime
from unittest.mock import patch

import nvidia_smi
import nvml_backend
from config import DEFAULT_CONFIG
from ui import graphs, process_table
from ui.app import UTIL_ALERT_SUSTAIN_SECONDS, GPUMonitorApp
from ui.history import new_series
from ui.process_control import IdentityUnknown, process_identity, stop_process
from ui.theme import DARK_THEME, LIGHT_THEME


def _contrast(first: str, second: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class ThemeContrastTests(unittest.TestCase):
    def test_text_roles_meet_minimum_contrast(self) -> None:
        pairs = [(role, "card_bg") for role in ("ok", "warn", "crit", "na", "fg")]
        pairs += [
            ("accent_text", "bg"),
            ("accent_text", "card_bg"),
            ("muted", "card_bg"),
            ("header_fg", "accent"),
            ("header_muted", "accent"),
            ("button_fg", "button_bg"),
            ("tree_select_fg", "tree_select_bg"),
        ]
        for theme in (LIGHT_THEME, DARK_THEME):
            for text, background in pairs:
                with self.subTest(bg=theme["bg"], text=text, background=background):
                    self.assertGreaterEqual(
                        _contrast(theme[text], theme[background]), 4.5
                    )


class BackendFixTests(unittest.TestCase):
    def test_hangs_and_missing_binaries_are_not_retried(self) -> None:
        for error in (subprocess.TimeoutExpired("x", 5), FileNotFoundError()):
            calls = []

            def fail() -> None:
                calls.append(1)
                raise error

            with self.assertRaises(type(error)):
                nvidia_smi.run_with_retry(fail, delay=0)
            self.assertEqual(len(calls), 1)

    def test_pkexec_gets_time_for_the_password_prompt(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with (
            patch.object(nvidia_smi.platform, "system", return_value="Linux"),
            patch.object(
                nvidia_smi,
                "resolve_trusted_unix_executable",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch.object(nvidia_smi.subprocess, "run", return_value=completed) as run,
        ):
            nvidia_smi.set_power_limit(200.0, min_limit=100.0, max_limit=300.0)

        self.assertEqual(run.call_args.args[0][0], "/usr/bin/pkexec")
        self.assertEqual(
            run.call_args.kwargs["timeout"], nvidia_smi.AUTH_PROMPT_TIMEOUT
        )

    def test_elevation_ignores_path(self) -> None:
        with patch.object(nvidia_smi, "_is_root_controlled", return_value=False):
            with patch.dict(nvidia_smi.os.environ, {"PATH": "/tmp"}):
                self.assertIsNone(
                    nvidia_smi.resolve_trusted_unix_executable("nvidia-smi")
                )

    def test_default_power_limit_parses_or_reports_unavailable(self) -> None:
        with patch.object(
            nvidia_smi.subprocess, "check_output", return_value="320.00\n"
        ):
            self.assertEqual(nvidia_smi.get_default_power_limit(0), 320.0)
        with patch.object(
            nvidia_smi.subprocess, "check_output", return_value="[N/A]\n"
        ):
            self.assertIsNone(nvidia_smi.get_default_power_limit(0))

    def test_process_names_are_shortened_only_for_paths(self) -> None:
        cases = {
            r"C:\Program Files\App\tool.exe": "tool.exe",
            "/usr/bin/python3": "python3",
            "/usr/bin/python3 -m a/b": "python3 -m a/b",
            "worker/0": "worker/0",
            "[Insufficient Permissions]": "[Insufficient Permissions]",
        }
        for full, short in cases.items():
            self.assertEqual(nvidia_smi.display_process_name(full), short)


class ReviewBackendTests(unittest.TestCase):
    def test_failed_default_query_keeps_the_driver_message(self) -> None:
        error = subprocess.CalledProcessError(9, "nvidia-smi", output="driver gone")
        with patch.object(nvidia_smi.subprocess, "check_output", side_effect=error):
            with self.assertRaisesRegex(nvidia_smi.PowerLimitQueryError, "driver gone"):
                nvidia_smi.get_default_power_limit(0)

    def test_fractional_watts_reach_the_command(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with (
            patch.object(nvidia_smi.platform, "system", return_value="Linux"),
            patch.object(
                nvidia_smi,
                "resolve_trusted_unix_executable",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch.object(nvidia_smi.subprocess, "run", return_value=completed) as run,
        ):
            ok, _message = nvidia_smi.set_power_limit(
                100.5, min_limit=100.5, max_limit=300.0
            )
        self.assertTrue(ok)
        self.assertEqual(run.call_args.args[0][-1], "100.5")


@unittest.skipUnless(sys.platform.startswith("linux"), "POSIX permissions")
class TrustedPathTests(unittest.TestCase):
    def _trusted(self, tree: dict, links: dict | None = None) -> bool:
        links = links or {}

        def info(path):
            uid, mode = tree[path]
            return types.SimpleNamespace(st_uid=uid, st_mode=mode)

        def follow(path):
            return info(links.get(path, path))

        with (
            patch.object(nvidia_smi.os, "stat", side_effect=follow),
            patch.object(nvidia_smi.os, "lstat", side_effect=info),
            patch.object(nvidia_smi.os, "readlink", side_effect=links.__getitem__),
            patch.object(
                nvidia_smi.os.path, "realpath", side_effect=lambda p: links.get(p, p)
            ),
        ):
            return nvidia_smi._is_root_controlled("/usr/bin/tool")

    def test_every_directory_and_link_must_be_root_only(self) -> None:
        directory, program, link = 0o040755, 0o100755, 0o120777
        good = {
            "/": (0, directory),
            "/usr": (0, directory),
            "/usr/bin": (0, directory),
            "/usr/bin/tool": (0, program),
        }
        self.assertTrue(self._trusted(good))
        self.assertFalse(self._trusted({**good, "/usr/bin": (0, 0o040775)}))
        self.assertFalse(self._trusted({**good, "/usr": (1000, directory)}))

        linked = {
            **good,
            "/usr/bin/tool": (0, link),
            "/opt": (0, 0o040777),
            "/opt/tool": (0, program),
        }
        links = {"/usr/bin/tool": "/opt/tool"}
        self.assertFalse(self._trusted(linked, links))
        self.assertTrue(self._trusted({**linked, "/opt": (0, directory)}, links))


class ProcessIdentityTests(unittest.TestCase):
    """Runs on Windows CI too, which exercises the ctypes lookup."""

    def test_identity_is_stable_unique_and_gone_after_exit(self) -> None:
        command = [sys.executable, "-c", "import time; time.sleep(30)"]
        first = subprocess.Popen(command)
        time.sleep(0.2)
        second = subprocess.Popen(command)
        try:
            token = process_identity(first.pid)
            self.assertIsNotNone(token)
            self.assertEqual(process_identity(first.pid), token)
            self.assertNotEqual(process_identity(second.pid), token)
        finally:
            for child in (first, second):
                child.kill()
                child.wait(timeout=5)
        self.assertIsNone(process_identity(first.pid))


class FakeNvml:
    NVML_TEMPERATURE_GPU = 0
    NVML_CLOCK_GRAPHICS = 0
    NVML_CLOCK_MEM = 2
    nvmlMemory_v2 = 2

    class NVMLError(Exception):
        pass

    def nvmlDeviceGetCount(self):
        return 1

    def nvmlDeviceGetHandleByIndex(self, index):
        return index

    def nvmlDeviceGetUUID(self, _handle):
        return b"GPU-abc"

    def nvmlDeviceGetName(self, _handle):
        return "NVIDIA Test"

    def nvmlDeviceGetUtilizationRates(self, _handle):
        return types.SimpleNamespace(gpu=42)

    def nvmlDeviceGetMemoryInfo(self, _handle, version=None):
        return types.SimpleNamespace(used=1024**3, total=8 * 1024**3)

    def nvmlDeviceGetTemperature(self, _handle, _sensor):
        return 55

    def nvmlDeviceGetPowerUsage(self, _handle):
        return 120500

    def nvmlDeviceGetPowerManagementLimit(self, _handle):
        return 320000

    def nvmlDeviceGetFanSpeed(self, _handle):
        raise self.NVMLError("not supported")

    def nvmlDeviceGetClockInfo(self, _handle, kind):
        return 1500 if kind == 0 else 7000

    def nvmlDeviceGetComputeRunningProcesses(self, _handle):
        return [types.SimpleNamespace(pid=7, usedGpuMemory=512 * 1024**2)]

    def nvmlDeviceGetGraphicsRunningProcesses(self, _handle):
        return [types.SimpleNamespace(pid=8, usedGpuMemory=None)]

    def nvmlSystemGetProcessName(self, pid):
        return b"/usr/bin/job" if pid == 7 else "C:\\app.exe"


class NvmlReaderTests(unittest.TestCase):
    def test_reader_matches_the_cli_parser_shapes(self) -> None:
        reader = nvml_backend.NvmlReader(FakeNvml())
        with patch.object(nvml_backend.platform, "system", return_value="Linux"):
            gpus, processes = reader.read()
        csv_row = (
            "0, GPU-abc, NVIDIA Test, 42, 1024, 8192, 55, 120.5, 320, N/A, 1500, 7000"
        )
        self.assertEqual(gpus, nvidia_smi.parse_gpu_metrics(csv_row))
        self.assertEqual(
            processes, [{"gpu": "0", "pid": "7", "name": "/usr/bin/job", "mem": "512"}]
        )

    def test_windows_also_lists_graphics_processes(self) -> None:
        reader = nvml_backend.NvmlReader(FakeNvml())
        with patch.object(nvml_backend.platform, "system", return_value="Windows"):
            _gpus, processes = reader.read()
        self.assertEqual([p["mem"] for p in processes], ["512", "N/A"])

    def test_failed_process_query_is_not_reported_as_no_processes(self) -> None:
        class OldDriver(FakeNvml):
            def nvmlDeviceGetComputeRunningProcesses(self, _handle):
                raise self.NVMLError("function not found")

        self.assertIsNone(nvml_backend.NvmlReader(OldDriver()).read())

    def test_failure_asks_for_the_cli_fallback(self) -> None:
        class Broken(FakeNvml):
            def nvmlDeviceGetCount(self):
                raise self.NVMLError("driver reloaded")

        self.assertIsNone(nvml_backend.NvmlReader(Broken()).read())


def _worker_app(**attributes) -> GPUMonitorApp:
    app = GPUMonitorApp.__new__(GPUMonitorApp)
    app.stop_update = False
    app.config = {"refresh_rate": 0}
    app.update_event = threading.Event()
    app.gpu_data_cache = {}
    app._cache_lock = threading.Lock()
    app.update_gui = lambda: None
    app.__dict__.update(attributes)
    return app


class WorkerTests(unittest.TestCase):
    def test_nvml_data_avoids_spawning_the_cli(self) -> None:
        app = _worker_app(_use_nvml=True)

        class Reader:
            def read(self):
                app.stop_update = True
                return [{"index": 0}], []

            def close(self):
                pass

        with (
            patch("ui.app.NvmlReader.create", return_value=Reader()),
            patch("ui.app.get_nvidia_smi_output") as cli,
            patch("ui.app.get_full_output") as full,
        ):
            app.start_background_update()
            app.update_thread.join(timeout=2)

        cli.assert_not_called()
        full.assert_not_called()
        self.assertEqual(app.gpu_data_cache["gpus"], [{"index": 0}])


class AlertTests(unittest.TestCase):
    def _run(self, enabled: bool, times: list[float], utils: list[int]) -> int:
        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.config = {"alert_enabled": True, "alert_util_enabled": enabled}
        app.last_alert_time = {}
        sent = []
        fake = types.SimpleNamespace(notify=lambda **kw: sent.append(kw))
        with (
            patch("ui.app.PLYER_AVAILABLE", True),
            patch("ui.app.notification", fake, create=True),
        ):
            for now, util in zip(times, utils):
                with patch("ui.app.time.time", return_value=now):
                    app.check_alerts([{"index": 0, "utilization": util}])
        return len(sent)

    def test_utilization_alert_is_opt_in_and_must_be_sustained(self) -> None:
        start = 10_000.0
        later = start + UTIL_ALERT_SUSTAIN_SECONDS
        self.assertEqual(self._run(False, [start, later], [99, 99]), 0)
        self.assertEqual(self._run(True, [start], [99]), 0)
        self.assertEqual(self._run(True, [start, later], [99, 99]), 1)
        self.assertEqual(self._run(True, [start, start + 1, later], [99, 10, 99]), 0)


class UtilTimerTests(unittest.TestCase):
    def test_a_gap_in_readings_restarts_the_interval(self) -> None:
        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.config = {"alert_enabled": True, "alert_util_enabled": True}
        app.last_alert_time = {}
        sent = []
        app._notify = lambda *args: sent.append(args)
        busy = [{"index": 0, "utilization": 99}]
        with patch("ui.app.PLYER_AVAILABLE", True):
            for now, gpus in ((0, busy), (60, []), (61, busy)):
                with patch("ui.app.time.time", return_value=10_000 + now):
                    app.check_alerts(gpus)
        self.assertEqual(sent, [])


class GraphSelectionTests(unittest.TestCase):
    def test_selection_follows_the_gpu_when_a_lower_index_appears(self) -> None:
        parent = types.SimpleNamespace(
            gpu_history={"b": {"index": 1, "series": "series-b"}}
        )
        window = graphs.HistoryGraphWindow(parent)
        self.assertEqual(window._selected_series(), "series-b")
        parent.gpu_history["a"] = {"index": 0, "series": "series-a"}
        self.assertEqual(window._selected_series(), "series-b")


class NotificationFailureTests(unittest.TestCase):
    def test_backend_specific_errors_do_not_escape(self) -> None:
        class BackendError(Exception):
            pass

        def fail(**_kwargs: object) -> None:
            raise BackendError("no notification service")

        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.last_alert_time = {}
        fake = types.SimpleNamespace(notify=fail)
        with patch("ui.app.notification", fake, create=True):
            app._notify("temp_0", 10_000.0, "title", "message")
        self.assertIn("temp_0", app.last_alert_time)


class CloseToTrayTests(unittest.TestCase):
    def test_window_hides_only_when_the_tray_icon_is_visible(self) -> None:
        for enabled, visible, hides in (
            (True, True, True),
            (True, False, False),
            (False, True, False),
        ):
            actions = []
            app = GPUMonitorApp.__new__(GPUMonitorApp)
            app.config = {"close_to_tray": enabled}
            app.tray_icon = types.SimpleNamespace(visible=visible)
            app.root = types.SimpleNamespace(withdraw=lambda: actions.append("hide"))
            app.on_closing = lambda: actions.append("quit")
            app.on_window_close()
            self.assertEqual(actions, ["hide" if hides else "quit"])


class HistoryTests(unittest.TestCase):
    def test_every_gpu_gets_its_own_series_and_export_rows(self) -> None:
        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.history_data = new_series()
        app.last_history_timestamp = None
        gpus = [
            {"index": i, "uuid": f"u{i}", "name": f"G{i}", "utilization": 10 * i}
            for i in range(2)
        ]
        app._record_history(datetime(2026, 1, 1, 12, 0, 0), gpus)

        rows = app._history_rows()
        self.assertEqual([r["gpu"] for r in rows], [0, 1])
        self.assertEqual([r["utilization"] for r in rows], [0, 10])
        self.assertIs(app.gpu_history["u0"]["series"], app.history_data)


@unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc and signals")
class ProcessControlTests(unittest.TestCase):
    def test_polite_stop_then_identity_disappears(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertIsNotNone(process_identity(child.pid))
            stop_process(child.pid)
            self.assertEqual(child.wait(timeout=5), -15)
            self.assertIsNone(process_identity(child.pid))
        finally:
            child.kill()

    def test_force_stop_is_not_offered_after_the_pid_changes_owner(self) -> None:
        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.labels = {"status": types.SimpleNamespace(config=lambda **_kw: None)}
        with (
            patch.object(process_table, "process_identity", return_value="new"),
            patch.object(process_table.messagebox, "askyesno") as ask,
            patch.object(process_table, "stop_process") as stop,
        ):
            app._offer_force_stop(123, "job", "old")
        ask.assert_not_called()
        stop.assert_not_called()

    def test_failed_lookup_is_not_reported_as_ended_or_forced(self) -> None:
        messages = []
        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.labels = {
            "status": types.SimpleNamespace(
                config=lambda **kw: messages.append(kw["text"])
            )
        }
        with (
            patch.object(
                process_table, "process_identity", side_effect=IdentityUnknown
            ),
            patch.object(process_table, "stop_process") as stop,
        ):
            app._offer_force_stop(123, "job", "token")
        stop.assert_not_called()
        self.assertIn("Could not confirm", messages[0])

    def test_unknown_identity_is_not_reported_as_ended(self) -> None:
        messages = []
        app = GPUMonitorApp.__new__(GPUMonitorApp)
        app.labels = {
            "status": types.SimpleNamespace(
                config=lambda **kw: messages.append(kw["text"])
            )
        }
        with patch.object(process_table, "stop_process") as stop:
            app._offer_force_stop(123, "job", None)
        stop.assert_not_called()
        self.assertIn("Could not confirm", messages[0])


class RealWindowTests(unittest.TestCase):
    """Run the whole app against canned nvidia-smi output."""

    def setUp(self) -> None:
        import tkinter as tk

        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display is unavailable")
        rows = "\n".join(
            f"{i}, GPU-{i}, Test GPU, 95, 2048, 10240, 83, 100, 100, 40, 1710, 9501"
            for i in range(2)
        )
        self.report = "\n".join(f"line {i}" for i in range(80))
        config = dict(DEFAULT_CONFIG, compact_cards=False)
        self.patches = [
            patch("ui.app.load_config", return_value=config),
            patch("ui.app.save_config"),
            patch("ui.app.setup_tray_icon", return_value=None),
            patch("ui.app.PLYER_AVAILABLE", False),
            patch("ui.app.NvmlReader.create", return_value=None),
            patch("ui.app.get_nvidia_smi_output", return_value=(rows, "")),
            patch("ui.app.get_full_output", return_value=self.report),
        ]
        for item in self.patches:
            item.start()
        self.app = GPUMonitorApp(self.root)
        self.root.geometry("850x650+0+0")
        self.pump(lambda: self.app.gpu_cards)

    def tearDown(self) -> None:
        self.app.on_closing()
        self.app.update_thread.join(timeout=2)
        for item in self.patches:
            item.stop()

    def pump(self, until, timeout: float = 5) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if until():
                return
            time.sleep(0.01)
        self.fail("window did not reach the expected state")

    def test_wheel_over_a_card_scrolls_the_window(self) -> None:
        canvas = self.app.content_canvas
        before = canvas.yview()
        sequence = "<Button-5>"
        self.app.gpu_cards[0]["util"].event_generate(sequence)
        self.root.update()
        self.assertGreater(canvas.yview()[0], before[0])

    def test_power_bar_is_full_at_the_limit_and_marked_critical(self) -> None:
        bar = self.app.gpu_cards[0]["power_bar"]
        self.assertEqual(float(bar["value"]), float(bar["maximum"]))
        self.assertEqual(str(bar["style"]), "Crit.Horizontal.TProgressbar")

    def test_detail_output_keeps_its_scroll_position(self) -> None:
        self.app.toggle_full_output()
        text = self.app.labels["full_output_text"]
        self.app.content_canvas.yview_moveto(1.0)
        self.pump(lambda: text.get("1.0", "end-1c") == self.report)
        text.yview_moveto(0.5)
        self.root.update()
        before = text.yview()
        self.app._update_detail_output(self.report)
        self.assertEqual(text.yview(), before)
        self.app._update_detail_output(self.report + "\nmore")
        self.root.update()
        self.assertAlmostEqual(text.yview()[0], before[0], delta=0.02)

    def test_leaving_the_table_resets_the_hovered_row(self) -> None:
        table = self.app.labels["proc_table"]
        row = table.insert("", "end", values=("0", "1", "x", "1"))
        self.app.hover_row = row
        table.event_generate("<Leave>")
        self.root.update()
        self.assertIsNone(self.app.hover_row)

    def test_theme_toggle_repaints_every_plain_widget(self) -> None:
        self.app.toggle_theme()
        for widget, roles in self.app._themed:
            for option, role in roles.items():
                self.assertEqual(str(widget.cget(option)), DARK_THEME[role])

    def test_compact_cards_take_less_height(self) -> None:
        self.root.update()
        full = self.app.gpu_cards_container.winfo_reqheight()
        self.app.toggle_compact_cards()
        self.root.update()
        self.assertLess(self.app.gpu_cards_container.winfo_reqheight(), full * 0.7)
        self.assertNotEqual(self.app.gpu_cards[0]["util"].cget("text"), "--")

    def test_status_bar_survives_a_short_window(self) -> None:
        self.root.geometry("850x300+0+0")
        self.root.update()
        self.assertTrue(self.app.labels["status"].winfo_ismapped())

    def test_graphs_plot_the_selected_gpu(self) -> None:
        if not graphs._load_matplotlib():
            self.skipTest("matplotlib is not installed")
        self.app.show_graphs()
        window = self.app.graph_window
        self.root.update()
        self.assertEqual(len(window._selector.cget("values")), 2)
        window._selector.current(1)
        self.assertIs(window._selected_series(), window._histories()[1]["series"])


if __name__ == "__main__":
    unittest.main()
