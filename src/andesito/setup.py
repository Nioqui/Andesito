"""Interactive terminal setup: the same steps as the commands, chosen from a menu instead of typed.

Every step reuses the command's own handler, so the menu and the commands always behave the same.
The prompts go through a small `ui` object (QuestionaryUI in a real terminal), so tests can script them.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Protocol

from andesito import __version__, cli, clients
from andesito.clients import is_connected
from andesito.config import ConfigError, Settings
from andesito.runtime.launchers import LauncherError
from andesito.workflow import WorkflowError

__all__ = ["QuestionaryUI", "is_connected", "run_setup"]

MENU_PROMPT = "What do you want to do?"
_CANCEL = object()  # a step returns it when the user pressed Ctrl+C
_NODES_HINT = " With this command"  # start of the --nodes advice in WorkflowError, which the menu asks for itself


class UI(Protocol):
    """Each prompt returns None when the user cancels it (Ctrl+C)."""

    def select(self, message: str, choices: list[tuple[str, str]], default: str | None = None) -> str | None: ...

    def text(self, message: str, default: str = "") -> str | None: ...

    def path(self, message: str) -> str | None: ...

    def confirm(self, message: str, default: bool = True) -> bool | None: ...


class QuestionaryUI:
    """Arrow-key prompts in the terminal. Extra keyword arguments (input, output) reach every prompt."""

    def __init__(self, **prompt_options: Any) -> None:
        import questionary

        self._q = questionary
        self._options = prompt_options

    def select(self, message: str, choices: list[tuple[str, str]], default: str | None = None) -> str | None:
        options = [self._q.Choice(label, value=value) for value, label in choices]
        initial = next((option for option in options if option.value == default), None)
        return self._q.select(message, choices=options, default=initial, **self._options).ask()

    def text(self, message: str, default: str = "") -> str | None:
        return self._q.text(message, default=default, **self._options).ask()

    def path(self, message: str) -> str | None:
        return self._q.path(message, **self._options).ask()

    def confirm(self, message: str, default: bool = True) -> bool | None:
        return self._q.confirm(message, default=default, **self._options).ask()


def run_setup(context: Any, ui: UI) -> int:
    """Shows the status and the menu until the user exits (0) or cancels (1)."""
    context.say(f"Andesito {__version__}: images from your own ComfyUI workflow")
    while True:
        state = _read_state(context)
        context.say()
        context.say(_status_text(state))
        context.say()
        choice = ui.select(MENU_PROMPT, _menu(state), default=_suggestion(state))
        if choice is None:
            return _cancelled(context)
        if choice == "exit":
            break
        try:
            outcome = _STEPS[choice](context, ui)
        except (ConfigError, WorkflowError, LauncherError) as exc:
            context.say(f"error: {exc}")
            continue
        if outcome is _CANCEL:
            return _cancelled(context)
    state = _read_state(context)
    if state["workflow"] and any(state["clients"].values()):
        context.say("All set. Restart your app if you just connected it, then ask your model for an image.")
    else:
        context.say("Setup closed. Run `andesito` again any time to continue.")
    return 0


def _cancelled(context: Any) -> int:
    context.say("Setup cancelled.")
    return 1


# --- status and menu --------------------------------------------------------------------------

def _read_state(context: Any) -> dict[str, Any]:
    state: dict[str, Any] = {"error": None, "settings": None, "workflow": None, "comfyui_up": False,
                             "imported": _imported(context.home),
                             "clients": {client: is_connected(client, context.env) for client in clients.CLIENT_NAMES}}
    try:
        settings: Settings = context.settings()
    except ConfigError as exc:
        state["error"] = str(exc)
        return state
    state["settings"] = settings
    state["workflow"] = settings.workflow
    state["comfyui_up"] = cli._reachable(settings.comfyui_url)
    return state


def _imported(home: Path) -> list[str]:
    folder = home / "workflows"
    return sorted(path.stem for path in folder.glob("*.json")) if folder.is_dir() else []


def _status_text(state: dict[str, Any]) -> str:
    rows: list[tuple[bool, str, str]] = []
    settings = state["settings"]
    if state["error"]:
        rows.append((False, "Config", f"error: {state['error']}"))
    else:
        rows.append((settings.config_exists, "Config", str(settings.config_path) if settings.config_exists
                     else "not set up yet"))
    workflow = state["workflow"]
    rows.append((workflow is not None, "Workflow", Path(workflow).stem if workflow else "none"))
    if settings is not None:
        rows.append((state["comfyui_up"], "ComfyUI", f"running at {settings.comfyui_url}" if state["comfyui_up"]
                     else f"not running at {settings.comfyui_url}"))
    for client, name in clients.CLIENT_NAMES.items():
        connected = state["clients"][client]
        rows.append((connected, name, "connected" if connected else "not connected"))
    return "\n".join(f"  {'✔' if ok else '·'} {label:<15} {value}" for ok, label, value in rows)


def _menu(state: dict[str, Any]) -> list[tuple[str, str]]:
    entries = [("workflow", "Import a workflow (the .json from ComfyUI's Export (API))")]
    if len(state["imported"]) > 1:
        entries.append(("use", "Choose the active workflow"))
    entries += [
        ("comfyui", "Set the ComfyUI folder (so Andesito can start it when needed)"),
        ("doctor", "Check that everything is ready"),
        ("connect", "Connect to an app (Bionic, Claude Desktop or Cursor)"),
        ("exit", "Exit"),
    ]
    return entries


def _suggestion(state: dict[str, Any]) -> str:
    if not state["workflow"]:
        return "workflow"
    if not any(state["clients"].values()):
        return "connect"
    return "exit"


# --- steps ------------------------------------------------------------------------------------

def _clean_path(raw: str) -> Path | None:
    """Accepts a path typed, dragged or pasted with Windows' "Copy as path" quotes."""
    text = raw.strip().strip('"').strip("'").strip()
    return Path(text).expanduser() if text else None


def _import_workflow(context: Any, ui: UI) -> object | None:
    raw = ui.path("Workflow file (.json exported with ComfyUI's Export (API)):")
    if raw is None:
        return _CANCEL
    path = _clean_path(raw)
    if path is None:
        return None
    force = False
    name = cli._slug(path.stem)
    if (context.home / "workflows" / f"{name}.json").exists():
        replace = ui.confirm(f"A workflow named {name} is already imported. Replace it?", default=False)
        if replace is None:
            return _CANCEL
        if not replace:
            return None
        force = True
    try:
        cli._workflow_add(context, _args(file=path, name=None, nodes=None, no_activate=False, force=force))
        return None
    except WorkflowError as exc:
        if "--nodes" not in str(exc):
            raise
        context.say(f"error: {str(exc).split(_NODES_HINT)[0]}")
    nodes = ui.text("Prompt node ids, e.g. positive=11,negative=12 (empty to go back):")
    if nodes is None:
        return _CANCEL
    if nodes.strip():
        cli._workflow_add(context, _args(file=path, name=None, nodes=nodes.strip(), no_activate=False, force=force))
    return None


def _choose_workflow(context: Any, ui: UI) -> object | None:
    names = _imported(context.home)
    current = context.settings().workflow
    choice = ui.select("Which workflow?", [(name, name) for name in names],
                       default=Path(current).stem if current else None)
    if choice is None:
        return _CANCEL
    cli._workflow_use(context, _args(name=choice))
    return None


def _set_comfyui(context: Any, ui: UI) -> object | None:
    raw = ui.path("ComfyUI folder (portable or manual install):")
    if raw is None:
        return _CANCEL
    path = _clean_path(raw)
    if path is None:
        return None
    cli._init(context, _args(workflow=None, nodes=None, comfyui_path=path, comfyui_python=None, launcher=None,
                             url=None))
    return None


def _doctor(context: Any, ui: UI) -> object | None:
    start = ui.confirm("If ComfyUI is not running, start it for the check (to verify nodes and models)?",
                       default=False)
    if start is None:
        return _CANCEL
    cli._doctor(context, _args(start=start))
    return None


def _connect(context: Any, ui: UI) -> object | None:
    choices = [(client, f"{name} (connected, will update)" if is_connected(client, context.env) else name)
               for client, name in clients.CLIENT_NAMES.items()]
    client = ui.select("Connect to which app?", choices)
    if client is None:
        return _CANCEL
    if client == "bionic":
        while clients.bionic_running():
            context.say("Close Bionic first: it keeps its own copy of this file and would overwrite the change.")
            retry = ui.confirm("I closed Bionic. Try again?")
            if retry is None:
                return _CANCEL
            if not retry:
                return None
    cli._connect(context, _args(client=client))
    return None


def _args(**values: Any) -> argparse.Namespace:
    return argparse.Namespace(**values)


_STEPS = {"workflow": _import_workflow, "use": _choose_workflow, "comfyui": _set_comfyui, "doctor": _doctor,
          "connect": _connect}
