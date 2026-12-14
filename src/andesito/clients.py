"""Write the Andesito entry into an MCP client's config file (`andesito connect`).

Rules for every client: back the file up first, add or update only the Andesito entry and never touch the
user's other servers, and write nothing when the file is not in the expected format.

Bionic keeps its servers in an internal, undocumented LM Studio file (ng-mcp.json); an update may change
its format, which is why an unexpected shape stops the command instead of being guessed at.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

CLIENT_NAMES = {"bionic": "Bionic", "claude": "Claude Desktop", "cursor": "Cursor"}
SERVER_NAME = "Andesito"
SERVER_KEY = "andesito"
DESCRIPTION = "Generates images with your ComfyUI workflow. Returns the image, its path and metadata."
# Launcher names (without .exe) that identify an entry as ours, the old name included.
_OUR_LAUNCHERS = ("andesito-server", "comfyui-image-server")
# Key used by `client-config` before the rename; connect turns it into SERVER_KEY.
_OLD_SERVER_KEY = "comfyui-image"
# Environment variables connect owns: dropped from an entry when the current setup does not need them.
_MANAGED_ENV = ("ANDESITO_HOME", "ANDESITO_CANCEL_ON_STOP")


class ClientNotFound(Exception):
    pass


class UnexpectedFormat(Exception):
    pass


@dataclass(frozen=True)
class ServerEntry:
    command: str
    env: dict[str, str]
    cwd: str
    timeout_ms: int


@dataclass(frozen=True)
class Outcome:
    action: str  # "added", "updated" or "unchanged"
    path: Path
    backup: Path | None


def _user_home(env: Mapping[str, str], platform: str) -> Path:
    if platform == "win32" and env.get("USERPROFILE"):
        return Path(env["USERPROFILE"])
    return Path(env.get("HOME") or Path.home())


def config_path(client: str, env: Mapping[str, str], platform: str = sys.platform) -> Path:
    home = _user_home(env, platform)
    if client == "bionic":
        return home / ".lmstudio" / "apps" / "bionic" / ".internal" / "ng-mcp.json"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if platform == "win32":
        # The Microsoft Store version keeps its AppData inside its package folder.
        packages = Path(env.get("LOCALAPPDATA", "")) / "Packages"
        if env.get("LOCALAPPDATA") and packages.is_dir():
            for package in sorted(packages.glob("Claude_*")):
                store = package / "LocalCache" / "Roaming" / "Claude"
                if store.is_dir():
                    return store / "claude_desktop_config.json"
        return Path(env.get("APPDATA", "")) / "Claude" / "claude_desktop_config.json"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return home / ".config" / "Claude" / "claude_desktop_config.json"


def bionic_running() -> bool:
    if sys.platform != "win32":
        return False
    try:
        listing = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Bionic.exe", "/NH", "/FO", "CSV"],
                                 capture_output=True, text=True, timeout=10,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "bionic.exe" in listing.lower()


def _is_ours(command: Any) -> bool:
    if not isinstance(command, str):
        return False
    name = Path(command.replace("\\", "/")).name.lower()
    return name.removesuffix(".exe") in _OUR_LAUNCHERS


def _merged_env(previous: dict[str, Any], entry: ServerEntry) -> dict[str, Any]:
    kept = {k: v for k, v in previous.items() if k not in _MANAGED_ENV}
    return {**kept, **entry.env}


def _bionic_servers(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get("servers"), list) or not all(
            isinstance(s, dict) and isinstance(s.get("connection", {}), dict) for s in data["servers"]):
        raise UnexpectedFormat('expected an object with a "servers" list of objects with a "connection" object')
    return data["servers"]


def _bionic_is_ours(server: dict[str, Any]) -> bool:
    return _is_ours(server.get("connection", {}).get("command"))


def _merge_bionic(data: Any, entry: ServerEntry) -> Any:
    _bionic_servers(data)
    result = copy.deepcopy(data)
    ours = next((s for s in result["servers"] if _bionic_is_ours(s)), None)
    if ours is None:
        ours = {"id": str(uuid.uuid4()), "name": SERVER_NAME, "description": DESCRIPTION, "enabled": True,
                "connection": {"type": "stdio", "env": {}}}
        result["servers"].append(ours)
    connection = ours.setdefault("connection", {})
    if not isinstance(connection, dict) or not isinstance(connection.get("env", {}), dict):
        raise UnexpectedFormat("the existing Andesito entry has an unexpected shape")
    ours["name"], ours["description"] = SERVER_NAME, DESCRIPTION
    connection.update(type="stdio", command=entry.command, args=[], cwd=entry.cwd, timeoutMs=entry.timeout_ms,
                      env=_merged_env(connection.get("env", {}), entry))
    return result


def _merge_mcp_servers(data: Any, entry: ServerEntry) -> Any:
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise UnexpectedFormat('expected an object whose "mcpServers" is an object')
    result = copy.deepcopy(data)
    servers = result.setdefault("mcpServers", {})
    old = servers.get(_OLD_SERVER_KEY)
    if isinstance(old, dict) and _is_ours(old.get("command")):
        del servers[_OLD_SERVER_KEY]  # the pre-rename entry becomes SERVER_KEY
    previous = servers.get(SERVER_KEY) if isinstance(servers.get(SERVER_KEY), dict) else {}
    server: dict[str, Any] = {**previous, "command": entry.command, "args": []}
    env = _merged_env(previous.get("env", {}), entry) if isinstance(previous.get("env", {}), dict) else entry.env
    if env:
        server["env"] = env
    else:
        server.pop("env", None)  # a stale ANDESITO_HOME was the only variable
    servers[SERVER_KEY] = server
    return result


def is_connected(client: str, env: Mapping[str, str], platform: str = sys.platform) -> bool:
    """Whether the client's MCP config already has an Andesito entry; an unreadable config counts as no."""
    try:
        data = json.loads(config_path(client, env, platform).read_bytes().decode("utf-8-sig"))
        if client == "bionic":
            return any(_bionic_is_ours(server) for server in _bionic_servers(data))
        servers = data.get("mcpServers") or {}
        return any(isinstance(server, dict) and _is_ours(server.get("command")) for server in servers.values())
    except (OSError, ValueError, UnexpectedFormat, AttributeError):
        return False


def connect(client: str, entry: ServerEntry, *, env: Mapping[str, str], backup_dir: Path,
            platform: str = sys.platform, now: float | None = None) -> Outcome:
    path = config_path(client, env, platform)
    name = CLIENT_NAMES[client]
    if client == "bionic":
        if not path.is_file():
            raise ClientNotFound(f"{name} was not found (no {path}). Open Bionic once, then try again.")
    elif not path.parent.is_dir():
        raise ClientNotFound(f"{name} was not found (no {path.parent}).")

    existed = path.is_file()
    original = path.read_bytes() if existed else b""
    try:
        text = original.decode("utf-8-sig")  # tolerate the byte order mark some editors add
        data = json.loads(text) if text.strip() else {}
    except UnicodeDecodeError as exc:
        raise UnexpectedFormat(f"it is not UTF-8 text ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise UnexpectedFormat(f"it is not valid JSON ({exc})") from exc
    merged = (_merge_bionic if client == "bionic" else _merge_mcp_servers)(data, entry)
    if existed and merged == data:
        return Outcome("unchanged", path, None)

    backup = None
    if existed:
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        backup = backup_dir / f"{client}-{stamp}-{path.name}"
        counter = 1
        while backup.exists():  # never overwrite an earlier backup
            backup = backup_dir / f"{client}-{stamp}-{counter}-{path.name}"
            counter += 1
        backup.write_bytes(original)
    temporary = path.with_name(path.name + ".andesito-tmp")
    try:
        temporary.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    if client == "bionic":
        was_ours = any(_bionic_is_ours(s) for s in data["servers"])
    else:
        was_ours = any(isinstance(v, dict) and _is_ours(v.get("command"))
                       for v in (data.get("mcpServers") or {}).values())
    return Outcome("updated" if was_ours else "added", path, backup)
