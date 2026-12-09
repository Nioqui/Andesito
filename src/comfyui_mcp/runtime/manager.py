"""On-demand headless ComfyUI process for the MCP server.

If the ComfyUI API is down when a generation starts, launch ComfyUI without a window,
wait until its API answers, and stop it again after an idle period. A ComfyUI that was
already running (e.g. opened from ComfyUI Desktop) is used as-is and never stopped.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

logger = logging.getLogger("comfyui_mcp.process")


class ComfyUIStartError(RuntimeError):
    """ComfyUI is not reachable and could not be started."""


def desktop_command(env: dict[str, str], port: int) -> tuple[list[str], Path] | None:
    """Rebuild the command ComfyUI Desktop uses, minus its UI-only flags, for headless use."""
    local, roaming = env.get("LOCALAPPDATA"), env.get("APPDATA")
    if not local or not roaming:
        return None
    install = Path(local) / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI"
    python = install / "ComfyUI" / ".venv" / "Scripts" / "python.exe"
    if not python.is_file() or not (install / "ComfyUI" / "main.py").is_file():
        return None
    model_paths = _desktop_model_paths(Path(roaming) / "Comfy Desktop", install)
    if model_paths is None:
        return None
    shared = Path(local) / "Comfy-Desktop" / "ComfyUI-Shared"
    command = [str(python), "-s", "ComfyUI\\main.py", "--listen", "127.0.0.1", "--port", str(port),
               "--extra-model-paths-config", str(model_paths),
               "--input-directory", str(shared / "input"), "--output-directory", str(shared / "output")]
    return command, install


def _desktop_model_paths(desktop_data: Path, install: Path) -> Path | None:
    folder = desktop_data / "instance-model-paths"
    try:
        installs = json.loads((desktop_data / "installations.json").read_text(encoding="utf-8"))
        for entry in installs:
            if Path(entry.get("installPath", "")) == install:
                candidate = folder / f"{entry['id']}.yaml"
                if candidate.is_file():
                    return candidate
    except (OSError, ValueError, TypeError, KeyError):
        pass
    candidates = sorted(folder.glob("*.yaml")) if folder.is_dir() else []
    return candidates[0] if len(candidates) == 1 else None


def _start_windowless(command: list[str], cwd: Path, log_path: Path) -> Any:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=flags)
    process.job = _KillOnCloseJob.attach(process)  # type: ignore[attr-defined]
    return process


def _stop_process(process: Any) -> None:
    job = getattr(process, "job", None)
    if job is not None:
        job.terminate()  # ends the whole tree (venv launcher + interpreter)
    else:
        process.kill()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        logger.error("ComfyUI pid=%s did not exit after termination.", process.pid)


class _KillOnCloseJob:
    """Windows Job Object: every process in it dies when the MCP server process ends."""

    def __init__(self, handle: int) -> None:
        self._handle = handle

    @classmethod
    def attach(cls, process: Any) -> "_KillOnCloseJob | None":
        if sys.platform != "win32":
            return None
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.OpenProcess.restype = wintypes.HANDLE

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = kernel32.CreateJobObjectW(None, None)
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        process_handle = kernel32.OpenProcess(0x0101, False, process.pid)  # PROCESS_TERMINATE | SET_QUOTA
        ok = (job and process_handle
              and kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
              and kernel32.AssignProcessToJobObject(job, process_handle))
        if process_handle:
            kernel32.CloseHandle(process_handle)
        if not ok:
            logger.warning("Could not put ComfyUI pid=%s in a kill-on-close job (error %s); it may outlive the "
                           "MCP server if the server is killed.", process.pid, ctypes.get_last_error())
            if job:
                kernel32.CloseHandle(job)
            return None
        return cls(job)

    def terminate(self) -> None:
        import ctypes
        ctypes.WinDLL("kernel32").TerminateJobObject(self._handle, 1)


class ManagedComfyUI:
    """Starts ComfyUI when needed and stops the instance it started after `idle_seconds` unused."""

    def __init__(self, *, command: list[str] | None, cwd: Path | None, log_path: Path,
                 is_reachable: Callable[[], bool], idle_seconds: float, startup_timeout: float,
                 poll_interval: float = 1.0, start_process: Callable[..., Any] = _start_windowless,
                 stop_process: Callable[[Any], None] = _stop_process, unavailable_reason: str | None = None,
                 on_state: Callable[[str], None] | None = None) -> None:
        self.command, self.cwd, self.log_path = command, cwd, log_path
        self.unavailable_reason = unavailable_reason
        self._on_state = on_state  # 'starting', 'running', 'stopped' for a ComfyUI this manager starts
        self._is_reachable, self._idle_seconds = is_reachable, idle_seconds
        self._startup_timeout, self._poll_interval = startup_timeout, poll_interval
        self._start_process, self._stop_process = start_process, stop_process
        self._lock = threading.RLock()
        self._process: Any = None
        self._active = 0
        self._idle_timer: threading.Timer | None = None

    @property
    def autostart(self) -> bool:
        return self.command is not None

    @property
    def owns_process(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    @contextlib.contextmanager
    def session(self) -> Iterator[None]:
        """Hold ComfyUI up for one generation; the idle countdown starts when the last session ends."""
        with self._lock:
            self._cancel_idle_timer()
            self._active += 1
        try:
            self._ensure_running()
            yield
        finally:
            with self._lock:
                self._active -= 1
                if self._active == 0 and self.owns_process:
                    self._idle_timer = threading.Timer(self._idle_seconds, self._stop_if_idle)
                    self._idle_timer.daemon = True
                    self._idle_timer.start()

    def shutdown(self, reason: str) -> None:
        with self._lock:
            self._cancel_idle_timer()
            self._stop_owned(reason)

    def _ensure_running(self) -> None:
        with self._lock:  # one starter at a time; others wait and then see it running
            if self._is_reachable():
                return
            if self._process is not None and self._process.poll() is None:
                self._stop_owned("API stopped answering")
            if self.command is None:
                raise ComfyUIStartError("ComfyUI is not reachable and automatic start is not configured"
                                        + (f": {self.unavailable_reason}" if self.unavailable_reason else ".")
                                        + " Start ComfyUI yourself, or run `comfyui-mcp doctor`.")
            logger.info("ComfyUI is not reachable; starting it headless: %s", " ".join(self.command))
            started = time.monotonic()
            self._notify("starting")
            try:
                self._process = self._start_process(self.command, self.cwd, self.log_path)
            except Exception:
                self._notify("stopped")
                raise
            deadline = started + self._startup_timeout
            while time.monotonic() < deadline:
                code = self._process.poll()
                if code is not None:
                    self._process = None
                    self._notify("stopped")
                    raise ComfyUIStartError(f"ComfyUI exited during startup (exit code {code}). "
                                            f"Last log lines from {self.log_path}:\n{self._log_tail()}")
                if self._is_reachable():
                    logger.info("ComfyUI is up (pid=%s) after %.1fs.", self._process.pid, time.monotonic() - started)
                    self._notify("running")
                    return
                time.sleep(self._poll_interval)
            self._stop_owned("startup timeout")
            raise ComfyUIStartError(f"ComfyUI did not respond within {self._startup_timeout:g}s of starting. "
                                    f"See {self.log_path}.")

    def _stop_if_idle(self) -> None:
        with self._lock:
            if self._active == 0:
                self._stop_owned(f"idle for {self._idle_seconds:g}s")

    def _stop_owned(self, reason: str) -> None:
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            logger.info("Stopping the ComfyUI started by this server (pid=%s): %s.", process.pid, reason)
            self._stop_process(process)
            self._notify("stopped")

    def _notify(self, state: str) -> None:
        if self._on_state is not None:
            try:
                self._on_state(state)
            except Exception as exc:  # status reporting must never break ComfyUI handling
                logger.warning("State callback failed: %r", exc)

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _log_tail(self, lines: int = 15) -> str:
        try:
            return "\n".join(self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        except OSError:
            return "(log unavailable)"
