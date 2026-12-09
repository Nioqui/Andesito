"""User settings: environment variable > config.json > default.

The config file lives in the per-user home folder (`COMFYUI_MCP_HOME`, else
%APPDATA%\\comfyui-mcp on Windows, ~/.config/comfyui-mcp elsewhere). JSON keeps the
package free of dependencies on Python 3.10, which has no TOML reader.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

CONFIG_FILE = "config.json"
LAUNCHERS = ("auto", "desktop", "portable", "manual", "none")
LEGACY_WORKFLOW = "ComfyUI-Workflows-API.json"
# A source checkout of this project (src/comfyui_mcp/config.py -> project root).
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]

_NUMBERS = {  # setting -> (environment variable, default)
    "generation_timeout_seconds": ("COMFYUI_TIMEOUT_SECONDS", 1800.0),
    "http_timeout_seconds": ("COMFYUI_HTTP_TIMEOUT_SECONDS", 10.0),
    "result_reuse_seconds": ("COMFYUI_RESULT_REUSE_SECONDS", 3600.0),
    "idle_shutdown_seconds": ("COMFYUI_IDLE_SHUTDOWN_SECONDS", 300.0),
    "startup_timeout_seconds": ("COMFYUI_STARTUP_TIMEOUT_SECONDS", 300.0),
}
_STRINGS = ("comfyui_url", "workflow_nodes", "launcher")
_PATHS = ("workflow", "output_dir", "log_dir", "comfyui_path", "comfyui_python")
_BOOLS = {"free_vram_after_generation": False, "write_metadata": True}
SEED_MODES = ("fixed", "random")
KNOWN_KEYS = frozenset(_STRINGS + _PATHS + tuple(_NUMBERS) + tuple(_BOOLS) + ("extra_args", "seed"))


class ConfigError(ValueError):
    """The configuration file or an environment variable has an invalid value."""


@dataclass(frozen=True)
class Settings:
    home: Path
    config_path: Path
    config_exists: bool
    comfyui_url: str = "http://127.0.0.1:8188"
    workflow: Path | None = None
    workflow_nodes: str = ""
    output_dir: Path = Path("outputs")
    log_dir: Path = Path("logs")
    launcher: str = "auto"
    comfyui_path: Path | None = None
    comfyui_python: Path | None = None
    extra_args: list[str] = field(default_factory=list)
    seed: str = "fixed"
    free_vram_after_generation: bool = False
    write_metadata: bool = True
    generation_timeout_seconds: float = 1800.0
    http_timeout_seconds: float = 10.0
    result_reuse_seconds: float = 3600.0
    idle_shutdown_seconds: float = 300.0
    startup_timeout_seconds: float = 300.0


def home_dir(env: Mapping[str, str] | None = None, *, platform: str = sys.platform) -> Path:
    env = os.environ if env is None else env
    if env.get("COMFYUI_MCP_HOME"):
        return Path(env["COMFYUI_MCP_HOME"])
    if platform == "win32" and env.get("APPDATA"):
        return Path(env["APPDATA"]) / "comfyui-mcp"
    if env.get("XDG_CONFIG_HOME"):
        return Path(env["XDG_CONFIG_HOME"]) / "comfyui-mcp"
    return Path(env.get("HOME") or Path.home()) / ".config" / "comfyui-mcp"


def legacy_checkout_root() -> Path | None:
    """The project folder when running from a source checkout that ships its own workflow."""
    root = _PACKAGE_ROOT
    return root if (root / "pyproject.toml").is_file() and (root / LEGACY_WORKFLOW).is_file() else None


def read_config(home: Path) -> dict[str, Any]:
    path = home / CONFIG_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object.")
    return data


def load_settings(env: Mapping[str, str] | None = None, *, legacy_root: Path | None | str = "detect") -> Settings:
    env = os.environ if env is None else env
    home = home_dir(env)
    if legacy_root == "detect":
        legacy_root = legacy_checkout_root()
    elif legacy_root is not None and not ((Path(legacy_root) / "pyproject.toml").is_file()
                                          and (Path(legacy_root) / LEGACY_WORKFLOW).is_file()):
        legacy_root = None
    data = read_config(home)
    values = _validate(data, home / CONFIG_FILE, home)

    base = Path(legacy_root) if legacy_root is not None else home
    values.setdefault("output_dir", base / "outputs")
    values.setdefault("log_dir", base / "logs")
    if legacy_root is not None:
        values.setdefault("workflow", Path(legacy_root) / LEGACY_WORKFLOW)

    if env.get("COMFYUI_URL"):
        values["comfyui_url"] = env["COMFYUI_URL"]
    if env.get("COMFYUI_WORKFLOW"):
        values["workflow"] = Path(env["COMFYUI_WORKFLOW"])
    if "COMFYUI_WORKFLOW_NODES" in env:
        values["workflow_nodes"] = env["COMFYUI_WORKFLOW_NODES"]
    if env.get("COMFYUI_AUTOSTART", "").strip().lower() in {"0", "false", "no", "off"}:
        values["launcher"] = "none"
    for key, (variable, _) in _NUMBERS.items():
        if env.get(variable):
            values[key] = _positive_number(env[variable], variable)

    if "comfyui_url" in values:
        values["comfyui_url"] = str(values["comfyui_url"]).rstrip("/")
    return Settings(home=home, config_path=home / CONFIG_FILE, config_exists=(home / CONFIG_FILE).is_file(), **values)


def update_config(home: Path, **changes: Any) -> Path:
    """Merge `changes` into config.json (None removes a key); validated before anything is written."""
    data = read_config(home)
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = str(value) if isinstance(value, Path) else value
    path = home / CONFIG_FILE
    _validate(data, path, home)
    home.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def _validate(data: Mapping[str, Any], path: Path, home: Path) -> dict[str, Any]:
    unknown = sorted(set(data) - KNOWN_KEYS)
    if unknown:
        raise ConfigError(f"{path}: unknown setting(s) {', '.join(unknown)}. Valid settings: "
                          f"{', '.join(sorted(KNOWN_KEYS))}.")
    values: dict[str, Any] = {}
    for key in _STRINGS:
        if key in data:
            if not isinstance(data[key], str):
                raise ConfigError(f"{path}: {key} must be a string.")
            values[key] = data[key]
    if "seed" in data:
        if data["seed"] not in SEED_MODES:
            raise ConfigError(f"{path}: seed {data['seed']!r} is not one of {', '.join(SEED_MODES)}.")
        values["seed"] = data["seed"]
    for key in _BOOLS:
        if key in data:
            if not isinstance(data[key], bool):
                raise ConfigError(f"{path}: {key} must be true or false.")
            values[key] = data[key]
    if values.get("launcher", "auto") not in LAUNCHERS:
        raise ConfigError(f"{path}: launcher {values['launcher']!r} is not one of {', '.join(LAUNCHERS)}.")
    for key in _PATHS:
        if key in data:
            if not isinstance(data[key], str) or not data[key].strip():
                raise ConfigError(f"{path}: {key} must be a non-empty path string.")
            candidate = Path(data[key])
            values[key] = candidate if candidate.is_absolute() or candidate.drive else home / candidate
    for key in _NUMBERS:
        if key in data:
            values[key] = _positive_number(data[key], f"{path}: {key}")
    if "extra_args" in data:
        args = data["extra_args"]
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            raise ConfigError(f"{path}: extra_args must be a list of strings, e.g. [\"--lowvram\"].")
        values["extra_args"] = list(args)
    return values


def _positive_number(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must be a number of seconds, not {value!r}.") from None
    if isinstance(value, bool) or not number > 0:
        raise ConfigError(f"{name} must be greater than 0, not {value!r}.")
    return number
