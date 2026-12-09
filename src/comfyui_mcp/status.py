"""Shared view of running MCP servers: each server writes a small state file, readers summarize it.

Files are written on events only (start, ComfyUI starting/up/stopped, job submitted/finished,
exit). There is no heartbeat: a reader detects a crashed server because its pid is gone.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("comfyui_mcp.status")
MAX_AGE_SECONDS = 86400.0


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class ServerState:
    """The state file of this server process. Writing never raises: status must not break generation."""

    def __init__(self, folder: Path, *, pid: int, comfyui_url: str, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(folder) / f"server-{pid}.json"
        self._clock = clock
        self._lock = threading.Lock()
        now = clock()
        self._data: dict[str, Any] = {"pid": pid, "status": "running", "started_at": now, "updated_at": now,
                                      "comfyui_url": comfyui_url, "comfyui": "stopped", "jobs": []}
        self._write()

    def update(self, **fields: Any) -> None:
        with self._lock:
            self._data.update(fields, updated_at=self._clock())
            self._write()

    def _write(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + ".tmp")
            temporary.write_text(json.dumps(self._data), encoding="utf-8")
            for attempt in range(5):  # a reader may hold the file open for a moment on Windows
                try:
                    temporary.replace(self.path)
                    return
                except PermissionError:
                    time.sleep(0.02 * (attempt + 1))
            temporary.replace(self.path)
        except OSError as exc:
            logger.warning("Could not write state file %s: %s", self.path, exc)


def read_states(folder: Path) -> list[dict[str, Any]]:
    """Every readable state file, with `state`: alive, exited (clean exit) or crashed (pid gone while running)."""
    folder = Path(folder)
    states = []
    for path in sorted(folder.glob("server-*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = int(data["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if data.get("status") == "exited":
            data["state"] = "exited"
        else:
            data["state"] = "alive" if pid_alive(pid) else "crashed"
        states.append(data)
    return states


def cleanup(folder: Path, *, now: float | None = None, max_age: float = MAX_AGE_SECONDS) -> None:
    now = time.time() if now is None else now
    for state in read_states(folder):
        if state["state"] != "alive" and now - float(state.get("updated_at", 0)) > max_age:
            try:
                (Path(folder) / f"server-{state['pid']}.json").unlink()
            except OSError:
                pass


def summarize(states: list[dict[str, Any]], *, comfyui_up: bool) -> tuple[str, str]:
    """(color, message) with the roadmap meaning: green, yellow, gray, red."""
    alive = [state for state in states if state["state"] == "alive"]
    if not alive:
        if not states:
            return "red", "No MCP server is running (none has run yet)."
        last = max(states, key=lambda state: float(state.get("updated_at", 0)))
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(last.get("updated_at", 0))))
        if last["state"] == "crashed":
            return "red", f"No MCP server is running: the last one (pid {last['pid']}) stopped unexpectedly " \
                          f"after {when}."
        return "red", f"No MCP server is running: the last one (pid {last['pid']}) closed at {when}."
    jobs = sum(len(state.get("jobs") or []) for state in alive)
    if jobs:
        return "yellow", f"{len(alive)} MCP server(s) running; generating ({jobs} job(s))."
    if any(state.get("comfyui") == "starting" for state in alive):
        return "yellow", f"{len(alive)} MCP server(s) running; ComfyUI is starting."
    if comfyui_up:
        return "green", f"{len(alive)} MCP server(s) running; ComfyUI is up."
    return "gray", f"{len(alive)} MCP server(s) running; ComfyUI is stopped (it starts on the next generation)."
