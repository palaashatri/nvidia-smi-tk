"""Stopping processes: a polite request first, force only on confirmation."""

from __future__ import annotations

import ctypes
import os
import platform
import signal
import subprocess
from ctypes import wintypes

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87
_STILL_ACTIVE = 259


class IdentityUnknown(OSError):
    """The process could not be inspected, so it may or may not be running."""


def _windows_identity(pid: int) -> str | None:
    """Return the process creation time, read in-process so Tk never waits."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
        ctypes.POINTER(wintypes.FILETIME)
    ] * 4
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == _ERROR_INVALID_PARAMETER:  # no process has this PID
            return None
        raise IdentityUnknown(f"OpenProcess failed (Windows error {error})")
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            raise IdentityUnknown("GetExitCodeProcess failed")
        if exit_code.value != _STILL_ACTIVE:
            return None
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            raise IdentityUnknown("GetProcessTimes failed")
        created = times[0]
        return f"{created.dwHighDateTime}:{created.dwLowDateTime}"
    finally:
        kernel32.CloseHandle(handle)


def process_identity(pid: int) -> str | None:
    """Return a token for the running process, or None once it has gone.

    The token is the start time, so a process that reuses the PID differs.
    Raises IdentityUnknown when that cannot be determined.
    """
    if platform.system() == "Windows":
        return _windows_identity(pid)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stream:
            fields = stream.read().rsplit(")", 1)[1].split()
        state, started = fields[0], fields[19]
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, IndexError) as exc:
        raise IdentityUnknown(f"Could not inspect process {pid}") from exc
    return None if state == "Z" else started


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
            creationflags=0x08000000,
            timeout=10,
        )
        return
    os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
