"""Stopping processes: a polite request first, force only on confirmation."""

from __future__ import annotations

import csv
import os
import platform
import signal
import subprocess


def _no_window() -> int:
    return 0x08000000 if platform.system() == "Windows" else 0


def process_identity(pid: int) -> str | None:
    """Return a token for the running process, or None once it has gone.

    Comparing tokens avoids force-killing an unrelated process that reused the PID.
    """
    system = platform.system()
    if system == "Windows":
        try:
            output = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                check=True,
                creationflags=_no_window(),
                timeout=10,
            ).stdout
        except (subprocess.SubprocessError, OSError):
            return None
        for row in csv.reader(output.splitlines()):
            if len(row) > 1 and row[1] == str(pid):
                return row[0]
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stream:
            fields = stream.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    # fields[0] is the state; fields[19] is the start time.
    return None if fields[0] == "Z" else fields[19]


def stop_process(pid: int, force: bool = False) -> None:
    """Ask a process to exit, or kill it when force is True."""
    if platform.system() == "Windows":
        command = ["taskkill", "/PID", str(pid)]
        if force:
            command.append("/F")
        subprocess.run(
            command,
            check=True,
            capture_output=True,
            creationflags=_no_window(),
            timeout=10,
        )
        return
    os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
