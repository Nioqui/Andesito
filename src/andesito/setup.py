"""Interactive terminal setup: the same steps as the commands, chosen from a menu instead of typed.

Every step reuses the command's own handler, so the menu and the commands always behave the same.
The handler's printed lines are captured and shown as short marked lines (success, error, detail...),
without the advice to type other commands. Prompts and output go through a small `ui` object
(QuestionaryUI in a real terminal), so tests can script them.
"""
from __future__ import annotations

import argparse
import io
import re
from pathlib import Path
from typing import Any, Callable, Protocol

from andesito import __version__, cli, clients
from andesito.clients import is_connected
from andesito.config import ConfigError, Settings
from andesito.runtime.launchers import LauncherError, launch_command
from andesito.workflow import WorkflowError

__all__ = ["QuestionaryUI", "box", "is_connected", "run_setup"]

MENU_PROMPT = "What do you want to do?"
_CANCEL = object()  # a step returns it when the user pressed Ctrl+C
_NODES_HINT = " With this command"  # start of the --nodes advice in WorkflowError, which the menu asks for itself

# A choice is (value, label, hint); the hint may be empty.
Choice = tuple[str, str, str]
# A status row is (kind, label, value) with kind "done", "todo" or "error".
Row = tuple[str, str, str]


class UI(Protocol):
    """Each prompt returns None when the user cancels it (Ctrl+C)."""

    def select(self, message: str, choices: list[Choice], default: str | None = None) -> str | None: ...

    def text(self, message: str, default: str = "") -> str | None: ...

    def path(self, message: str) -> str | None: ...

    def confirm(self, message: str, default: bool = True) -> bool | None: ...

    def intro(self, text: str) -> None: ...

    def note(self, title: str, rows: list[Row]) -> None: ...

    def log(self, kind: str, text: str) -> None:
        """kind: success, error, warn, info or detail."""

    def outro(self, text: str) -> None: ...


def box(title: str, lines: list[str]) -> list[str]:
    """A rounded box around the lines, with the title in its top border; every line has the same width."""
    width = max([len(title) + 2, *(len(line) for line in lines)]) + 2
    top = f"╭─ {title} " + "─" * (width - len(title) - 3) + "╮"
    return [top, *(f"│ {line.ljust(width - 2)} │" for line in lines), "╰" + "─" * width + "╯"]


class QuestionaryUI:
    """Arrow-key prompts and colored output. Extra keyword arguments (input, output) reach every prompt."""

    _MARKS = {"done": ("✔", "fg:ansigreen"), "todo": ("○", "fg:ansiyellow"), "error": ("✖", "fg:ansired")}
    _LOG = {"success": ("✔", "fg:ansigreen"), "error": ("✖", "fg:ansired"), "warn": ("▲", "fg:ansiyellow"),
            "info": ("•", "fg:ansicyan")}

    def __init__(self, **prompt_options: Any) -> None:
        import questionary
        from prompt_toolkit import print_formatted_text
        from prompt_toolkit.formatted_text import FormattedText

        self._q = questionary
        self._options = prompt_options
        self._print = lambda *parts: print_formatted_text(FormattedText(list(parts)),
                                                          output=prompt_options.get("output"))

    def select(self, message: str, choices: list[Choice], default: str | None = None) -> str | None:
        options = [self._q.Choice(label, value=value, description=hint or None) for value, label, hint in choices]
        initial = next((option for option in options if option.value == default), None)
        return self._q.select(message, choices=options, default=initial, **self._options).ask()

    def text(self, message: str, default: str = "") -> str | None:
        return self._q.text(message, default=default, **self._options).ask()

    def path(self, message: str) -> str | None:
        return self._q.path(message, **self._options).ask()

    def confirm(self, message: str, default: bool = True) -> bool | None:
        return self._q.confirm(message, default=default, **self._options).ask()

    def intro(self, text: str) -> None:
        self._print(("", "\n"), ("bg:ansicyan fg:ansiblack bold", f" {text} "))

    def note(self, title: str, rows: list[Row]) -> None:
        width = max(len(label) for _, label, _ in rows)
        lines = box(title, [f"  {label.ljust(width)}   {value}" for _, label, value in rows])
        self._print(("", "\n"), ("fg:ansibrightblack", lines[0]))
        for (kind, _, _), line in zip(rows, lines[1:-1]):
            mark, style = self._MARKS[kind]
            # The box line starts with "│   " (border, space, two spaces reserved for the mark).
            self._print(("fg:ansibrightblack", "│ "), (style, mark), ("", line[3:-1]), ("fg:ansibrightblack", "│"))
        self._print(("fg:ansibrightblack", lines[-1]), ("", "\n"))

    def log(self, kind: str, text: str) -> None:
        if kind == "detail":
            self._print(("fg:ansibrightblack", f"    {text}"))
            return
        mark, style = self._LOG[kind]
        self._print((style, f"  {mark} "), ("", text))

    def outro(self, text: str) -> None:
        self._print(("", "\n"), ("fg:ansigreen bold", f"  {text}"), ("", "\n"))


def run_setup(context: Any, ui: UI) -> int:
    """Shows the status and the menu until the user exits (0) or cancels (1)."""
    ui.intro(f"Andesito {__version__} · images from your own ComfyUI workflow")
    while True:
        state = _read_state(context)
        ui.note("Status", _status_rows(state))
        choice = ui.select(MENU_PROMPT, _menu(state), default=_suggestion(state))
        if choice is None:
            return _cancelled(ui)
        if choice == "exit":
            break
        try:
            outcome = _STEPS[choice](context, ui)
        except (ConfigError, WorkflowError, LauncherError) as exc:
            ui.log("error", _menu_wording(str(exc)))
            continue
        if outcome is _CANCEL:
            return _cancelled(ui)
    state = _read_state(context)
    if state["workflow"] and any(state["clients"].values()):
        ui.outro("All set. Restart your app if you just connected it, then ask your model for an image.")
    else:
        ui.outro("Setup closed. Run andesito again any time to continue.")
    return 0


def _cancelled(ui: UI) -> int:
    ui.log("warn", "Setup cancelled.")
    return 1


# --- status and menu --------------------------------------------------------------------------

def _read_state(context: Any) -> dict[str, Any]:
    state: dict[str, Any] = {"error": None, "settings": None, "workflow": None, "comfyui_up": False,
                             "can_start": False, "imported": _imported(context.home),
                             "clients": {client: is_connected(client, context.env) for client in clients.CLIENT_NAMES}}
    try:
        settings: Settings = context.settings()
    except ConfigError as exc:
        state["error"] = str(exc)
        return state
    state["settings"] = settings
    state["workflow"] = settings.workflow
    state["comfyui_up"] = cli._reachable(settings.comfyui_url)
    if not state["comfyui_up"]:
        try:
            state["can_start"] = bool(launch_command(settings, context.env, port=cli._port(settings.comfyui_url)))
        except LauncherError:
            pass
    return state


def _imported(home: Path) -> list[str]:
    folder = home / "workflows"
    return sorted(path.stem for path in folder.glob("*.json")) if folder.is_dir() else []


def _status_rows(state: dict[str, Any]) -> list[Row]:
    if state["error"]:
        rows: list[Row] = [("error", "Config", state["error"])]
    else:
        rows = [("done", "Config", "saved") if state["settings"].config_exists else ("todo", "Config", "not set up yet")]
    workflow = state["workflow"]
    rows.append(("done", "Workflow", Path(workflow).stem) if workflow else ("todo", "Workflow", "none"))
    if state["settings"] is not None:
        if state["comfyui_up"]:
            rows.append(("done", "ComfyUI", "running"))
        elif state["can_start"]:
            rows.append(("done", "ComfyUI", "starts by itself when needed"))
        else:
            rows.append(("todo", "ComfyUI", "not running, and Andesito cannot start it"))
    for client, name in clients.CLIENT_NAMES.items():
        rows.append(("done", name, "connected") if state["clients"][client] else ("todo", name, "not connected"))
    return rows


def _menu(state: dict[str, Any]) -> list[Choice]:
    entries: list[Choice] = [("workflow", "Import a workflow", "the .json from ComfyUI's Workflow > Export (API)")]
    if len(state["imported"]) > 1:
        entries.append(("use", "Choose the active workflow", f"{len(state['imported'])} imported"))
    entries += [
        ("comfyui", "Set the ComfyUI folder", "so Andesito can start ComfyUI when it is needed"),
        ("doctor", "Check that everything is ready", "workflow, ComfyUI, nodes, models and output folder"),
        ("connect", "Connect to an app", "Bionic, Claude Desktop or Cursor"),
        ("exit", "Exit", ""),
    ]
    return entries


def _suggestion(state: dict[str, Any]) -> str:
    if not state["workflow"]:
        return "workflow"
    if not any(state["clients"].values()):
        return "connect"
    return "exit"


# --- showing what a command handler printed ---------------------------------------------------

# Advice to type a command, reworded for the menu (or dropped when it adds nothing here).
_MENU_WORDING = [
    (re.compile(r"Import one with: andesito workflow add <file\.json>"), "Choose Import a workflow in this menu."),
    (re.compile(r"rerun init with --comfyui-path <ComfyUI folder>"), "choose Set the ComfyUI folder in this menu"),
    (re.compile(r"run `andesito init --comfyui-path <folder>`"), "choose Set the ComfyUI folder in this menu"),
    (re.compile(r" \(run `andesito doctor --start` to check nodes and models now\)"), ""),
    (re.compile(r" Use --force to replace it or --name to pick another name\."), ""),
]
_SUCCESS = ("Imported ", "Added Andesito", "Updated Andesito", "Config written", "Active workflow:",
            "It is now the active workflow", "All checks passed", "Andesito is already set up")
_REPORT = re.compile(r"^\[(ok|fail|info)\] (.*)$")


def _menu_wording(text: str) -> str:
    for pattern, replacement in _MENU_WORDING:
        text = pattern.sub(replacement, text)
    return text


def _show(ui: UI, printed: str) -> None:
    for raw in printed.splitlines():
        if not raw.strip() or raw.startswith("Next: "):
            continue
        line = _menu_wording(raw)
        report = _REPORT.match(line)
        if report:
            ui.log({"ok": "success", "fail": "error", "info": "info"}[report.group(1)], report.group(2))
        elif line.startswith("error: "):
            ui.log("error", line.removeprefix("error: "))
        elif line.startswith("  "):
            ui.log("detail", line.strip())
        elif re.fullmatch(r"\d+ check\(s\) failed\.", line):
            ui.log("warn", line)
        else:
            ui.log("success" if line.startswith(_SUCCESS) else "info", line)


def _run(context: Any, ui: UI, handler: Callable[[Any, argparse.Namespace], int], **args: Any) -> int:
    """Runs a command handler with its output captured, then shows that output as marked lines."""
    printed = io.StringIO()
    quiet = cli._Context(env=context.env, out=printed, legacy_root=context.legacy_root)
    try:
        return handler(quiet, argparse.Namespace(**args))
    finally:
        _show(ui, printed.getvalue())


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
        _run(context, ui, cli._workflow_add, file=path, name=None, nodes=None, no_activate=False, force=force)
        return None
    except WorkflowError as exc:
        if "--nodes" not in str(exc):
            raise
        ui.log("error", str(exc).split(_NODES_HINT)[0])
    nodes = ui.text("Prompt node ids, e.g. positive=11,negative=12 (empty to go back):")
    if nodes is None:
        return _CANCEL
    if nodes.strip():
        _run(context, ui, cli._workflow_add, file=path, name=None, nodes=nodes.strip(), no_activate=False,
             force=force)
    return None


def _choose_workflow(context: Any, ui: UI) -> object | None:
    names = _imported(context.home)
    current = context.settings().workflow
    choice = ui.select("Which workflow?", [(name, name, "") for name in names],
                       default=Path(current).stem if current else None)
    if choice is None:
        return _CANCEL
    _run(context, ui, cli._workflow_use, name=choice)
    return None


def _set_comfyui(context: Any, ui: UI) -> object | None:
    raw = ui.path("ComfyUI folder (portable or manual install):")
    if raw is None:
        return _CANCEL
    path = _clean_path(raw)
    if path is None:
        return None
    _run(context, ui, cli._init, workflow=None, nodes=None, comfyui_path=path, comfyui_python=None, launcher=None,
         url=None)
    return None


def _doctor(context: Any, ui: UI) -> object | None:
    start = ui.confirm("If ComfyUI is not running, start it for the check (to verify nodes and models)?",
                       default=False)
    if start is None:
        return _CANCEL
    if start:
        ui.log("info", "Checking. Starting ComfyUI can take a minute...")
    _run(context, ui, cli._doctor, start=start)
    return None


def _connect(context: Any, ui: UI) -> object | None:
    choices = [(client, name, "connected, will update" if is_connected(client, context.env) else "")
               for client, name in clients.CLIENT_NAMES.items()]
    client = ui.select("Connect to which app?", choices)
    if client is None:
        return _CANCEL
    if client == "bionic":
        while clients.bionic_running():
            ui.log("warn", "Close Bionic first: it keeps its own copy of this file and would overwrite the change.")
            retry = ui.confirm("I closed Bionic. Try again?")
            if retry is None:
                return _CANCEL
            if not retry:
                return None
    _run(context, ui, cli._connect, client=client)
    return None


_STEPS = {"workflow": _import_workflow, "use": _choose_workflow, "comfyui": _set_comfyui, "doctor": _doctor,
          "connect": _connect}
