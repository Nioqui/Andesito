# Phase 3: server status (state file, status command, tray)

Objective: the user can always tell whether the MCP server and ComfyUI are up, and notices when they shut down.
Branch: `feat/status`. Delivery: ask-on-risk. Runner: `.venv\Scripts\python.exe -m unittest discover -s tests`.

## Specs

- S1. User: "basicamente necesitaria saber cuando se apaga el servidor. una notificacion un puntito verde que se pone rojo o algo asi."
- S2. Each MCP server process writes `<home>/state/server-<pid>.json` (pid, started_at, comfyui_url, status `running`/`exited`, exit code, running prompt ids, ComfyUI state `starting`/`running`/`stopped` for a ComfyUI it started, updated_at). Written atomically on events only (start, ComfyUI starting/up/stopped, job submitted/finished, exit); no heartbeat thread. A crash is detected by readers because the pid is no longer alive. Files of dead or exited servers older than a day are removed when a server starts.
- S3. `comfyui-mcp status` prints one line per server and an overall color with the roadmap meaning: green (server running, ComfyUI up), yellow (ComfyUI starting or a generation running), gray (server running, ComfyUI stopped), red (no server running, or the last one crashed). It also checks whether ComfyUI answers.
- S4. Tray icon with the dot and Windows notifications (pending decision: dependencies).

## Tasks

- [x] T1 S2 inline: state module (write, read, pid liveness, cleanup). RED (import) → 9 GREEN.
- [x] T2 S2 inline: server and ComfyUI manager report events. RED 4 → GREEN (137 tests); live: real exe through the Bionic close sequence wrote running then exited (code 0) state.
- [x] T3 S3 inline: `status` command + docs. RED 3 → GREEN (140 tests); live: clean close → red 'closed', running → gray, killed → red 'stopped unexpectedly'.
- [x] T4 S4 inline: tray with pystray + Pillow (optional extra). RED → GREEN (148 tests); live: real tray process stays up through a server start and kill, second tray refused. Not verified: the icon and notifications on screen (needs the user's eyes).

Route: inline. Risk: item 4 (state updates from the generation threads and the idle timer thread: guarded by one lock).

## Log

- L1 (2026-12-09) User: "hay que hacer lo que mas se pueda" (continuing after Phases 1-2, merged to main fccb5fd).
- L2 (2026-12-09) User chose "pystray + Pillow (Recommended)" for the tray.
