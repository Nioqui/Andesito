# Phase 2: configuration and CLI

Objective: anyone installs the package, runs `comfyui-mcp init`, and gets a working MCP server for their own ComfyUI (Desktop, portable, or manual install) without editing code or env vars.
Branch: `feat/config-cli`. Delivery: ask-on-risk. Runner: `.venv\Scripts\python.exe -m unittest discover -s tests`.

## Specs

- S1. User: "Quiero instalarlo como un cli, por comandos." and "hay que hacer lo que mas se pueda".
- S2. One config file per user. Decision (assumption, documented): JSON (`config.json`), not TOML, because the supported Python 3.10 has no TOML reader and writing it would need two dependencies. Location: `COMFYUI_MCP_HOME` if set, else `%APPDATA%\comfyui-mcp` on Windows, `$XDG_CONFIG_HOME/comfyui-mcp` or `~/.config/comfyui-mcp` elsewhere. Relative paths in the file resolve against its folder.
- S3. Precedence: environment variable > config file > default. Existing variables keep working: `COMFYUI_URL`, `COMFYUI_WORKFLOW`, `COMFYUI_WORKFLOW_NODES`, `COMFYUI_TIMEOUT_SECONDS`, `COMFYUI_HTTP_TIMEOUT_SECONDS`, `COMFYUI_RESULT_REUSE_SECONDS`, `COMFYUI_AUTOSTART` (`0` = launcher `none`), `COMFYUI_IDLE_SHUTDOWN_SECONDS`, `COMFYUI_STARTUP_TIMEOUT_SECONDS`.
- S4. No behavior change for the existing source checkout: when the package runs from a folder that contains `ComfyUI-Workflows-API.json` next to `pyproject.toml`, defaults stay `outputs/`, `logs/` and that workflow there. Otherwise outputs and logs default to the config folder and a workflow must be configured.
- S5. Launchers: `auto` (Desktop when found, otherwise none), `desktop`, `portable` (folder with `python_embeded\python.exe` and `ComfyUI\main.py`), `manual` (folder with `main.py`, Python from `comfyui_python` or the folder's `venv`/`.venv`), `none`. Optional `extra_args`. A misconfigured launcher fails with a message naming the missing file.
- S6. CLI `comfyui-mcp`: `init`, `doctor`, `serve`, `client-config bionic|claude|cursor`, `workflow add|list|show` (plus `workflow use`, added to switch between imported workflows). `comfyui-image-server` keeps starting the server with zero arguments (Bionic configs unchanged).
- S7. `doctor` exits 0 when everything needed to generate is in place, 1 otherwise, and prints one line per check.
- S8. Help text and README/ROADMAP document every command and setting.

## Tasks

- [x] T1 S2,S3,S4 inline: `config` module (Settings, load, save, paths). RED (import) → 16 GREEN.
- [x] T2 S5 inline: launchers. RED (import) → 8 GREEN.
- [x] T3 S3,S4 inline: server reads Settings (no behavior change). RED 4 → GREEN (100 tests); on this machine without config the resolved workflow, outputs, logs, URL, timeouts and Desktop launcher match the previous constants.
- [x] T4 S6,S7 inline: CLI commands. RED (import) → 21 GREEN; live finding: custom COMFYUI_MCP_HOME was not passed to clients → RED → fixed (123 tests). Live: doctor and doctor --start on the real setup (all ok, ComfyUI stopped after); fresh-user init in a scratch home; server reads that home; stdio lifecycle exit 0 for the exe and `python -m comfyui_mcp`.
- [x] T5 S8 inline: README rewritten around the CLI, ROADMAP/ARCHITECTURE updated; 123 tests OK; workflow sha unchanged. Not run: a Bionic generation with Phase 2 code (resolved settings proven identical on this machine).

Route: inline (sequential dependent units; no parallel writer reason).
Risk: item 3 (config format and CLI are new public contracts; existing env vars and launcher kept), item 5 (new console script entry).

## Log

- L1 (2026-12-09) User: "Vuelvo a seguir con el proyecto despues de tiempo.. poneme en contexto y seguimos. hay que hacer lo que mas se pueda"
- L2 Evidence: 2026-12-06 Bionic generation with Phase 1 code finished and saved `outputs/ComfyUI_00015.png` (logged). Phase 1 merged to main (273b0a6).
- L3 (2026-12-09) Closed: T1-T5 done. Decisions: JSON config; added `workflow use`; `status` moved to Phase 3. Next: Phase 3 (state file, status, tray).
