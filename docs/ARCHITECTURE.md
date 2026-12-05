# Architecture

Target structure for v1.0. Phase 0 moved the code into `src/comfyui_mcp/` (`server.py`,
`runtime/manager.py`); later phases of the [roadmap](ROADMAP.md) split it into this layout
as each area is touched.

## Principles

- **The core does not know who calls it.** Workflow handling, ComfyUI access, and job
  management are plain Python. The MCP server, the CLI, and the tray app are thin
  entry points on top of the core.
- **Each side effect sits behind one small interface** (HTTP to ComfyUI, starting a process,
  writing state). Tests replace it with a fake; no test needs a GPU or a running ComfyUI.
- **The graph decides, not node names.** Workflow roles are found by following connections,
  so custom node packs work without code changes.
- **Never touch what we did not start.** An external ComfyUI is used as-is, never stopped;
  the user's workflow file is never modified.

## Package layout

```
src/comfyui_mcp/
  __main__.py              # python -m comfyui_mcp → CLI
  config/
    model.py               # typed settings (dataclasses), defaults
    loader.py              # config.toml + environment overrides
    paths.py               # user config, logs, state, outputs folders
  workflow/
    load.py                # read + validate API format, reject UI format with guidance
    roles.py               # detect positive / negative / output nodes from the graph
    patch.py               # copy the workflow and set only the prompt texts (+ seed mode)
    preflight.py           # compare the workflow with /object_info: missing nodes and models
  comfy/
    client.py              # HTTP: /prompt, /history, /view, /object_info, /system_stats, /free
    images.py              # download, PNG validation, atomic save, sidecar metadata
  runtime/
    manager.py             # ManagedComfyUI: start on demand, idle stop, never stop external
    launchers/
      desktop.py           # ComfyUI Desktop (current behavior)
      portable.py
      manual.py            # python + main.py
    winjob.py              # kill-on-close Job Object
  jobs/
    registry.py            # dedupe identical calls, reuse recent results, never cancel
    generate.py            # use case: patch → preflight → submit → wait → save
  status/
    state.py               # state file: write (server) and read (CLI, tray)
    tray.py                # tray dot + notifications (Phase 3)
  mcp/
    server.py              # MCPServer, tool registration
    tools.py               # check_comfyui, generate_image
    results.py             # CallToolResult building (ImageContent + metadata)
    stdio.py               # stdin EOF handling, clean exit
  clients/
    bionic.py              # config snippet + display instructions
    claude.py
    cursor.py
  cli/
    app.py                 # argument parsing, command dispatch
    commands/              # init, doctor, serve, status, tray, client_config, workflow
tests/
  unit/                    # one folder per package above
  integration/             # MCP stdio round trip, lifecycle emulator
  fixtures/workflows/      # API workflows, including custom-node examples
docs/
```

## Dependency direction

```
cli ─┐
mcp ─┼──► jobs ──► workflow
tray ┘      │
            ├──► comfy (client, images)
            ├──► runtime (manager, launchers)
            └──► status (state)
config is read by every layer; nothing imports cli, mcp, or tray.
```

## Status flow (Phase 3)

```
MCP server ── writes every few seconds ──► state.json ◄── reads ── tray app (dot + notifications)
                                               ▲
                                               └──────── reads ── comfyui-mcp status
```

The state file holds the server pid and a heartbeat time. A reader shows red when the pid
is gone or the heartbeat is stale, so a crashed or killed server is detected too.

## Configuration

Precedence, highest first: environment variable → `config.toml` → built-in default.
Existing variables (`COMFYUI_URL`, `COMFYUI_TIMEOUT_SECONDS`, `COMFYUI_AUTOSTART`,
`COMFYUI_IDLE_SHUTDOWN_SECONDS`, `COMFYUI_STARTUP_TIMEOUT_SECONDS`,
`COMFYUI_RESULT_REUSE_SECONDS`) keep working, so current client configs do not break.

## Testing strategy

- Unit tests with fakes for HTTP, process start/stop, clock, and state file.
- Workflow fixtures: the current SD3.5 GGUF workflow plus examples with custom nodes and
  ambiguous graphs, to pin role detection and preflight.
- Integration: a real stdio MCP round trip against a fake ComfyUI HTTP server, and the
  lifecycle emulator (stdin close, no orphans).
- Live checks before a release: one real generation in Bionic, idle stop, restart after idle.
