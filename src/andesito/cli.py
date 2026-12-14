"""`andesito` command line: set up, diagnose, and run the Andesito server."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, TextIO

from andesito import __version__, clients
from andesito.config import LAUNCHERS, ConfigError, Settings, home_dir, load_settings, update_config
from andesito.runtime.launchers import LauncherError, launch_command
from andesito.workflow import Roles, WorkflowError, detect_roles, load_workflow, parse_node_overrides, preflight

SERVER_SCRIPT = "andesito-server"


def run() -> None:
    """Console-script entry point."""
    sys.exit(main())


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None, out: TextIO | None = None,
         legacy_root: Any = "detect") -> int:
    env = os.environ if env is None else env
    out = out or sys.stdout
    parser = _parser()
    args = parser.parse_args(argv)
    if not getattr(args, "handler", None):
        if not _interactive():
            parser.print_help(out)
            return 2
        args.handler = _setup  # `andesito` alone in a terminal opens the setup menu
    context = _Context(env=env, out=out, legacy_root=legacy_root)
    try:
        return args.handler(context, args)
    except (ConfigError, WorkflowError, LauncherError) as exc:
        context.say(f"error: {exc}")
        return 1


class _Context:
    def __init__(self, *, env: Mapping[str, str], out: TextIO, legacy_root: Any) -> None:
        self.env, self.out, self.legacy_root = env, out, legacy_root

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    def settings(self) -> Settings:
        return load_settings(self.env, legacy_root=self.legacy_root)

    @property
    def home(self) -> Path:
        return home_dir(self.env)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="andesito", description="Generate images with your own ComfyUI "
                                     "workflow from any MCP client.")
    parser.add_argument("--version", action="version", version=f"andesito {__version__}")
    commands = parser.add_subparsers(title="commands", metavar="<command>")

    setup = commands.add_parser("setup", help="interactive setup menu (what `andesito` alone opens in a terminal)")
    setup.set_defaults(handler=_setup)

    init = commands.add_parser("init", help="detect ComfyUI, import a workflow and write the config")
    init.add_argument("--workflow", type=Path, help="API-format workflow exported from ComfyUI")
    init.add_argument("--nodes", help="prompt node ids when detection is ambiguous, e.g. positive=11,negative=12")
    init.add_argument("--comfyui-path", type=Path, help="ComfyUI folder (portable or manual install)")
    init.add_argument("--comfyui-python", type=Path, help="python.exe that runs a manual ComfyUI install")
    init.add_argument("--launcher", choices=LAUNCHERS, help="how to start ComfyUI when it is not running")
    init.add_argument("--url", help="ComfyUI address (default http://127.0.0.1:8188)")
    init.set_defaults(handler=_init)

    doctor = commands.add_parser("doctor", help="check that everything needed to generate is in place")
    doctor.add_argument("--start", action="store_true",
                        help="start ComfyUI if it is down, to check installed nodes and models, then stop it")
    doctor.set_defaults(handler=_doctor)

    status = commands.add_parser("status", help="show whether the MCP server and ComfyUI are running")
    status.add_argument("--json", action="store_true", help="machine-readable output")
    status.set_defaults(handler=_status)

    tray = commands.add_parser("tray", help="show a status dot in the system tray, with notifications")
    tray.add_argument("--interval", type=float, default=3.0, help="seconds between checks (default 3)")
    tray.set_defaults(handler=_tray)

    serve = commands.add_parser("serve", help=f"run the MCP server over stdio (same as {SERVER_SCRIPT})")
    serve.set_defaults(handler=_serve)

    connect = commands.add_parser("connect", help="add Andesito to an MCP client's config (backs it up first)")
    connect.add_argument("client", choices=("bionic", "claude", "cursor"))
    connect.set_defaults(handler=_connect)

    client = commands.add_parser("client-config", help="print what to enter in an MCP client")
    client.add_argument("client", choices=("bionic", "claude", "cursor"))
    client.set_defaults(handler=_client_config)

    workflow = commands.add_parser("workflow", help="manage workflows")
    actions = workflow.add_subparsers(title="actions", metavar="<action>")
    add = actions.add_parser("add", help="validate and import an API-format workflow")
    add.add_argument("file", type=Path)
    add.add_argument("--name", help="name to store it under (default: the file name)")
    add.add_argument("--nodes", help="prompt node ids when detection is ambiguous, e.g. positive=11,negative=12")
    add.add_argument("--no-activate", action="store_true", help="import without making it the active workflow")
    add.add_argument("--force", action="store_true", help="replace an imported workflow with the same name")
    add.set_defaults(handler=_workflow_add)
    actions.add_parser("list", help="list imported workflows").set_defaults(handler=_workflow_list)
    use = actions.add_parser("use", help="make an imported workflow the active one")
    use.add_argument("name")
    use.set_defaults(handler=_workflow_use)
    show = actions.add_parser("show", help="show the active workflow and where the prompts go")
    show.set_defaults(handler=_workflow_show)
    workflow.set_defaults(handler=lambda context, args: (workflow.print_help(context.out), 2)[1])
    return parser


# --- setup ----------------------------------------------------------------------------------

def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _setup(context: _Context, args: argparse.Namespace) -> int:
    if not _interactive():
        context.say("error: andesito setup needs an interactive terminal. Use the commands instead "
                    "(see andesito --help).")
        return 1
    from andesito import setup

    try:
        ui = setup.QuestionaryUI()
    except ImportError:
        context.say("error: the setup menu needs questionary. Install it with: pip install questionary")
        return 1
    return setup.run_setup(context, ui)


# --- workflow -------------------------------------------------------------------------------

def _inspect_workflow(path: Path, nodes: str | None) -> tuple[dict[str, Any], Roles]:
    workflow = load_workflow(path)
    try:
        return workflow, detect_roles(workflow, parse_node_overrides(nodes or ""))
    except WorkflowError as exc:
        raise WorkflowError(f"{exc} With this command, pass the ids as --nodes, e.g. --nodes positive=11,negative=12."
                            ) from None


def _describe_roles(context: _Context, roles: Roles) -> None:
    context.say(f"  positive: {roles.positive}")
    context.say(f"  negative: {roles.negative or 'none (this workflow has no negative prompt)'}")
    context.say(f"  output:   {roles.output or 'every node that saves images'}")


def _slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.")
    return slug or "workflow"


def _import_workflow(context: _Context, source: Path, *, name: str | None, nodes: str | None, activate: bool,
                     force: bool) -> dict[str, Any]:
    """Validate, copy into <home>/workflows, and return the config changes (nothing written on failure)."""
    workflow, roles = _inspect_workflow(source, nodes)
    relative = Path("workflows") / f"{_slug(name or source.stem)}.json"
    destination = context.home / relative
    if destination.exists() and not force:
        raise WorkflowError(f"{destination} already exists. Use --force to replace it or --name to pick another name.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(workflow, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    context.say(f"Imported {source} as {destination}")
    _describe_roles(context, roles)
    if not activate:
        return {}
    return {"workflow": str(relative), "workflow_nodes": nodes or None}


def _workflow_add(context: _Context, args: argparse.Namespace) -> int:
    changes = _import_workflow(context, args.file, name=args.name, nodes=args.nodes,
                               activate=not args.no_activate, force=args.force)
    if changes:
        update_config(context.home, **changes)
        context.say("It is now the active workflow.")
    return 0


def _workflow_list(context: _Context, args: argparse.Namespace) -> int:
    settings = context.settings()
    folder = context.home / "workflows"
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not files:
        context.say("No imported workflows. Import one with: andesito workflow add <file.json>")
    for path in files:
        marker = "*" if settings.workflow and Path(settings.workflow) == path else " "
        context.say(f"{marker} {path.stem}")
    if settings.workflow and Path(settings.workflow).parent != folder:
        context.say(f"* (active, outside the workflows folder) {settings.workflow}")
    return 0


def _workflow_use(context: _Context, args: argparse.Namespace) -> int:
    relative = Path("workflows") / f"{_slug(args.name)}.json"
    if not (context.home / relative).is_file():
        available = sorted(p.stem for p in (context.home / "workflows").glob("*.json")) \
            if (context.home / "workflows").is_dir() else []
        context.say(f"error: no imported workflow named {args.name!r}. Available: {', '.join(available) or 'none'}.")
        return 1
    _inspect_workflow(context.home / relative, None)
    update_config(context.home, workflow=str(relative), workflow_nodes=None)
    context.say(f"Active workflow: {relative.stem}")
    return 0


def _workflow_show(context: _Context, args: argparse.Namespace) -> int:
    settings = context.settings()
    if settings.workflow is None:
        context.say("No workflow configured. Import one with: andesito workflow add <file.json>")
        return 1
    workflow, roles = _inspect_workflow(settings.workflow, settings.workflow_nodes)
    context.say(f"Active workflow: {settings.workflow} ({len(workflow)} nodes)")
    _describe_roles(context, roles)
    return 0


# --- init -----------------------------------------------------------------------------------

def _infer_launcher(path: Path) -> str:
    if (path / "python_embeded" / "python.exe").is_file():
        return "portable"
    if (path / "main.py").is_file():
        return "manual"
    raise LauncherError(f"{path} does not look like a ComfyUI folder (no python_embeded\\python.exe and no "
                        "main.py). Pass --launcher explicitly.")


def _init(context: _Context, args: argparse.Namespace) -> int:
    current = context.settings()
    changes: dict[str, Any] = {}
    if args.url:
        changes["comfyui_url"] = args.url
    if args.comfyui_path:
        changes["comfyui_path"] = str(args.comfyui_path)
    if args.comfyui_python:
        changes["comfyui_python"] = str(args.comfyui_python)
    launcher = args.launcher or (_infer_launcher(args.comfyui_path) if args.comfyui_path else None)
    if launcher:
        changes["launcher"] = launcher

    preview = replace(current, launcher=launcher or current.launcher,
                      comfyui_path=args.comfyui_path or current.comfyui_path,
                      comfyui_python=args.comfyui_python or current.comfyui_python)
    command = launch_command(preview, context.env, port=_port(args.url or current.comfyui_url))
    if args.workflow:
        _inspect_workflow(args.workflow, args.nodes)  # validate before writing anything

    if args.workflow:
        changes.update(_import_workflow(context, args.workflow, name=None, nodes=args.nodes, activate=True,
                                        force=True))
    path = update_config(context.home, **changes)
    settings = context.settings()
    context.say(f"Config written: {path}")
    if command:
        context.say(f"ComfyUI will be started when needed (launcher {preview.launcher}) from {command[1]}")
    else:
        context.say("ComfyUI will not be started automatically: keep it running yourself, or rerun init with "
                    "--comfyui-path <ComfyUI folder>.")
    if settings.workflow is None:
        context.say("No workflow yet. Import one with: andesito workflow add <file.json>")
    context.say("Next: run `andesito doctor`, then `andesito client-config bionic|claude|cursor`.")
    return 0


# --- doctor ---------------------------------------------------------------------------------

def get_json(url: str, path: str, timeout: float) -> Any:
    try:
        with urllib.request.urlopen(url + path, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"GET {url}{path} failed: {exc}") from exc


def _port(url: str) -> int:
    return urllib.parse.urlsplit(url).port or 8188


def _doctor(context: _Context, args: argparse.Namespace) -> int:
    failures = 0

    def report(status: str, text: str) -> None:
        nonlocal failures
        failures += status == "fail"
        context.say(f"[{status}] {text}")

    try:
        settings = context.settings()
    except ConfigError as exc:
        report("fail", f"config: {exc}")
        return 1
    report("ok", f"config: {settings.config_path if settings.config_exists else 'no config file, using defaults'}")

    workflow = None
    if settings.workflow is None:
        report("fail", "workflow: No workflow configured. Import one with: andesito workflow add <file.json>")
    else:
        try:
            workflow, roles = _inspect_workflow(settings.workflow, settings.workflow_nodes)
            negative = roles.negative or "none"
            report("ok", f"workflow: {settings.workflow} (positive {roles.positive}, negative {negative})")
        except WorkflowError as exc:
            report("fail", f"workflow: {exc}")

    command = None
    try:
        found = launch_command(settings, context.env, port=_port(settings.comfyui_url))
        command = found
        if found:
            report("ok", f"launcher: {settings.launcher} -> {found[0][0]}")
        else:
            report("info", f"launcher: {settings.launcher}; ComfyUI will not be started automatically")
    except LauncherError as exc:
        report("fail", f"launcher: {exc}")

    url = settings.comfyui_url
    try:
        get_json(url, "/system_stats", settings.http_timeout_seconds)
        reachable = True
        report("ok", f"ComfyUI: running at {url}")
    except RuntimeError:
        reachable = False

    if not reachable and args.start and command:
        from andesito.runtime.manager import ComfyUIStartError, ManagedComfyUI

        manager = ManagedComfyUI(command=command[0], cwd=command[1], log_path=settings.log_dir / "comfyui.log",
                                 is_reachable=lambda: _reachable(url), idle_seconds=1,
                                 startup_timeout=settings.startup_timeout_seconds)
        try:
            with manager.session():
                report("ok", f"ComfyUI: started for this check at {url}")
                _check_installed(report, url, settings, workflow)
        except ComfyUIStartError as exc:
            report("fail", f"ComfyUI: could not start: {exc}")
        finally:
            manager.shutdown("doctor finished")
    elif reachable:
        _check_installed(report, url, settings, workflow)
    elif command:
        report("ok", f"ComfyUI: not running at {url}; it will be started on demand "
                     "(run `andesito doctor --start` to check nodes and models now)")
    else:
        report("fail", f"ComfyUI: not running at {url}, and no launcher can start it. Start ComfyUI or run "
                       "`andesito init --comfyui-path <folder>`.")

    try:
        settings.output_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.output_dir / ".write-test"
        probe.write_text("")
        probe.unlink()
        report("ok", f"outputs: {settings.output_dir}")
    except OSError as exc:
        report("fail", f"outputs: cannot write to {settings.output_dir}: {exc}")

    context.say("All checks passed." if not failures else f"{failures} check(s) failed.")
    return 1 if failures else 0


def _reachable(url: str) -> bool:
    try:
        get_json(url, "/system_stats", 2)
        return True
    except RuntimeError:
        return False


def _check_installed(report: Any, url: str, settings: Settings, workflow: dict[str, Any] | None) -> None:
    if workflow is None:
        return
    try:
        problems = preflight(workflow, get_json(url, "/object_info", max(settings.http_timeout_seconds, 30)))
    except RuntimeError as exc:
        report("fail", f"nodes and models: could not read them from ComfyUI: {exc}")
        return
    if not problems:
        report("ok", "nodes and models: everything the workflow uses is installed")
    for problem in problems:
        report("fail", f"nodes and models: {problem}")


# --- status ---------------------------------------------------------------------------------

def _status(context: _Context, args: argparse.Namespace) -> int:
    from andesito.status import read_states, summarize

    settings = context.settings()
    states = read_states(settings.home / "state")
    comfyui_up = _reachable(settings.comfyui_url)
    color, message = summarize(states, comfyui_up=comfyui_up)
    alive = any(state["state"] == "alive" for state in states)
    if args.json:
        context.say(json.dumps({"color": color, "message": message, "comfyui_up": comfyui_up,
                                "comfyui_url": settings.comfyui_url, "servers": states}, indent=2))
        return 0 if alive else 1
    context.say(f"[{color}] {message}")
    context.say(f"  ComfyUI at {settings.comfyui_url}: {'up' if comfyui_up else 'not answering'}")
    for state in sorted(states, key=lambda item: float(item.get("started_at", 0)), reverse=True)[:5]:
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(state.get("started_at", 0))))
        jobs = len(state.get("jobs") or [])
        context.say(f"  pid {state['pid']}: {state['state']}, started {started}, ComfyUI it manages: "
                    f"{state.get('comfyui', 'stopped')}, running jobs: {jobs}")
    return 0 if alive else 1


def _tray(context: _Context, args: argparse.Namespace) -> int:
    try:
        import PIL  # noqa: F401
        import pystray  # noqa: F401
    except ImportError:
        context.say("error: the tray needs pystray and Pillow. Install them with: "
                    "pip install \"andesito[tray]\" (or: pip install pystray Pillow)")
        return 1
    from andesito import tray
    from andesito.status import pid_alive, read_states, summarize

    settings = context.settings()
    lock = settings.home / "state" / "tray.pid"
    try:
        if pid_alive(int(lock.read_text(encoding="utf-8").strip())):
            context.say("The tray is already running.")
            return 1
    except (OSError, ValueError):
        pass
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(os.getpid()), encoding="utf-8")

    def read_status() -> tuple[str, str]:
        return summarize(read_states(settings.home / "state"), comfyui_up=_reachable(settings.comfyui_url))

    try:
        context.say("Tray running; choose Quit from its menu to close it.")
        tray.run_tray(read_status=read_status, output_dir=settings.output_dir, log_dir=settings.log_dir,
                      interval=args.interval)
    finally:
        try:
            lock.unlink()
        except OSError:
            pass
    return 0


# --- serve and client-config ------------------------------------------------------------------

def _serve(context: _Context, args: argparse.Namespace) -> int:
    from andesito.server import main as serve

    serve()
    return 0


def server_command() -> str:
    name = SERVER_SCRIPT + (".exe" if os.name == "nt" else "")
    candidate = Path(sys.executable).parent / name
    if candidate.is_file():
        return str(candidate)
    return shutil.which(SERVER_SCRIPT) or SERVER_SCRIPT


def _server_entry(context: _Context, client: str) -> clients.ServerEntry:
    settings = context.settings()
    # A custom home folder must reach the server too, or it would read the default one.
    env = {"ANDESITO_HOME": context.env["ANDESITO_HOME"]} if context.env.get("ANDESITO_HOME") else {}
    if client == "bionic":
        # Bionic's request timeout is longer than a generation, so its cancel can only be the user's stop.
        env["ANDESITO_CANCEL_ON_STOP"] = "1"
    return clients.ServerEntry(command=server_command(), env=env, cwd=str(settings.home),
                               timeout_ms=int((settings.generation_timeout_seconds + 100) * 1000))


def _connect(context: _Context, args: argparse.Namespace) -> int:
    name = clients.CLIENT_NAMES[args.client]
    if args.client == "bionic" and clients.bionic_running():
        context.say("Close Bionic first (it keeps its own copy of this file and may overwrite the change), "
                    "then run this again.")
        return 1
    entry = _server_entry(context, args.client)
    try:
        outcome = clients.connect(args.client, entry, env=context.env, backup_dir=context.home / "backups")
    except clients.ClientNotFound as exc:
        context.say(f"error: {exc}")
        return 1
    except clients.UnexpectedFormat as exc:
        context.say(f"error: the {name} config is not in the expected format ({exc}); nothing was changed. "
                    "Add Andesito by hand with these values:")
        _client_config(context, args)
        return 1
    except OSError as exc:
        context.say(f"error: could not update the {name} config: {exc}")
        return 1
    if outcome.action == "unchanged":
        context.say(f"Andesito is already set up in {name} ({outcome.path}).")
        return 0
    context.say(f"{'Added Andesito to' if outcome.action == 'added' else 'Updated Andesito in'} {name}: {outcome.path}")
    if outcome.backup:
        context.say(f"Backup of the previous file: {outcome.backup}")
    context.say(f"Restart {name} (close it completely and open it again) to load Andesito.")
    return 0


def _client_config(context: _Context, args: argparse.Namespace) -> int:
    settings = context.settings()
    entry = _server_entry(context, args.client)
    command, env = entry.command, entry.env
    if args.client == "bionic":
        context.say("LM Studio Bionic: add a stdio MCP server with these values")
        context.say("  Name:                 Andesito")
        context.say(f"  Description:          {clients.DESCRIPTION}")
        context.say(f"  Command:              {command}")
        context.say("  Arguments:            (none)")
        context.say(f"  Working directory:    {settings.home}")
        for index, (key, value) in enumerate(env.items()):
            context.say(f"  {'Environment:' if index == 0 else '':<22}{key} = {value}")
        if "ANDESITO_HOME" not in env:
            context.say(f"  Settings come from {settings.config_path}")
        context.say(f"  Request timeout (ms): {entry.timeout_ms}")
        context.say("Bionic shows the image in chat when the model calls attach_file with the returned path; the "
                    "tool result tells the model to do so.")
        return 0
    entry: dict[str, Any] = {"command": command, "args": []}
    if env:
        entry["env"] = env
    snippet = {"mcpServers": {"andesito": entry}}
    where = {"claude": "Claude Desktop: Settings > Developer > Edit Config (claude_desktop_config.json)",
             "cursor": "Cursor: ~/.cursor/mcp.json (all projects) or .cursor/mcp.json (one project)"}[args.client]
    context.say(f"Add this server to {where}:")
    context.say(json.dumps(snippet, indent=2))
    return 0
