"""Build the headless command that starts the user's ComfyUI installation."""
from __future__ import annotations

from pathlib import Path
from typing import Mapping

from comfyui_mcp.config import Settings
from comfyui_mcp.runtime.manager import desktop_command

_VENV_PYTHONS = (Path("venv/Scripts/python.exe"), Path(".venv/Scripts/python.exe"),
                 Path("venv/bin/python"), Path(".venv/bin/python"))


class LauncherError(ValueError):
    """The configured launcher cannot start ComfyUI as configured."""


def launch_command(settings: Settings, env: Mapping[str, str], port: int) -> tuple[list[str], Path] | None:
    """(command, working folder) for the configured launcher, or None when ComfyUI is never started."""
    launcher = settings.launcher
    if launcher == "none":
        return None
    if launcher in ("auto", "desktop"):
        found = desktop_command(dict(env), port)
        if found is None:
            if launcher == "auto":
                return None
            raise LauncherError("launcher 'desktop': no ComfyUI Desktop installation found under "
                                "%LOCALAPPDATA%\\Comfy-Desktop. Use launcher 'portable' or 'manual' with comfyui_path.")
        command, cwd = found
    elif launcher == "portable":
        cwd = _folder(settings, launcher)
        python = _require(cwd / "python_embeded" / "python.exe", launcher)
        _require(cwd / "ComfyUI" / "main.py", launcher)
        command = [str(python), "-s", str(Path("ComfyUI") / "main.py"), "--windows-standalone-build",
                   "--listen", "127.0.0.1", "--port", str(port)]
    elif launcher == "manual":
        cwd = _folder(settings, launcher)
        _require(cwd / "main.py", launcher)
        python = settings.comfyui_python or next((cwd / rel for rel in _VENV_PYTHONS if (cwd / rel).is_file()), None)
        if python is None:
            raise LauncherError(f"launcher 'manual': no Python environment found in {cwd} (looked for venv and "
                                ".venv). Set comfyui_python to the python.exe that runs ComfyUI.")
        _require(Path(python), launcher)
        command = [str(python), "main.py", "--listen", "127.0.0.1", "--port", str(port)]
    else:
        raise LauncherError(f"Unknown launcher {launcher!r}.")
    return command + list(settings.extra_args), cwd


def _folder(settings: Settings, launcher: str) -> Path:
    if settings.comfyui_path is None:
        raise LauncherError(f"launcher '{launcher}' needs comfyui_path: the ComfyUI folder to start.")
    return settings.comfyui_path


def _require(path: Path, launcher: str) -> Path:
    if not path.is_file():
        raise LauncherError(f"launcher '{launcher}': {path} not found. Check comfyui_path.")
    return path
