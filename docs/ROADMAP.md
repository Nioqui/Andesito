# Roadmap: Andesito

Goal: turn the local MCP server into a package that anyone can install from the
command line, use with their own ComfyUI workflow (custom nodes included), and
trust to behave predictably. A presentation website comes after the package.

Status legend: `done` = implemented and verified live; `planned` = agreed, not started;
`v2` = after the first public release.

## Where we are (v0.1, done)

| Capability | Status | Evidence |
|---|---|---|
| Two MCP tools: `check_comfyui`, `generate_image(positive_prompt, negative_prompt)` | done | unit tests + live run in LM Studio Bionic |
| Deterministic run: only the two prompt texts change, the workflow file is never modified | done | `prepare_workflow` tests, workflow sha256 unchanged |
| Waits for the exact `prompt_id`, validates the PNG, returns ImageContent + path + metadata | done | unit tests + live run |
| Timeout or client disconnect never cancels a started generation; duplicate calls join the same job | done | unit tests |
| Clean exit when the MCP client closes stdin; no orphan processes | done | Bionic emulator + live Bionic close (exit code 0) |
| Headless ComfyUI started on demand, stopped after 5 min idle or on MCP exit; an externally started ComfyUI is never stopped | done | 13 unit tests + live run (up in 28 s, idle stop verified) |
| Image shown in Bionic chat through `attach_file` (`display_instructions`) | done | live run |

Known limits at v0.1 (Phases 1 and 2 removed all but the fixed seed and Windows-first launchers):
Windows + ComfyUI Desktop only, hardcoded node ids (`11`, `12`, `16`), one fixed workflow, fixed
seed, configuration only through environment variables.

## v1.0: installable for everyone

Phases run in order; each phase ships with its tests and docs.

### Phase 0: restructure without changing behavior (done)

- Move the code into an installable `src/andesito/` package (see [ARCHITECTURE.md](ARCHITECTURE.md)).
- Put the project under git.
- Acceptance: the existing 39 tests pass unchanged in meaning; the Bionic setup keeps working.

### Phase 1: bring your own workflow (custom nodes included) (done)

1. **Any API workflow** — `COMFYUI_WORKFLOW` points to the file. A UI-format workflow (saved
   with "Save" instead of "Export (API)") is rejected with export instructions.
2. **Automatic role detection** — the positive and negative prompt inputs are found by following
   the sampler's `positive` / `negative` links (or a guider's `conditioning`) upstream to the
   first text input, including text fed by a primitive node. Works for any node pack, because it
   uses the graph, not node names. Ambiguous graphs stop with the candidate ids and the override
   to use: `COMFYUI_WORKFLOW_NODES=positive=11,negative=12,output=16`.
3. **Outputs** — images come from every node that saved images (previews are skipped), so custom
   save nodes work; `output=<id>` limits it to one node.
4. **Readable rejections** — ComfyUI itself rejects a prompt with a missing node type or model
   (HTTP 400) before running it; the tool error now names the node, input and value instead of
   "Bad Request".
5. **Pre-flight in `check_comfyui`** (`GET /object_info`): missing node types, values ComfyUI
   does not offer (models, files), and a missing output node, reported without generating.
   Verified live against the installed ComfyUI (1096 node types).

Moved to Phase 2: `andesito workflow add` (needs the config folder) and `doctor`.

### Phase 2: configuration and CLI (done)

- One per-user `config.json` (JSON instead of TOML: Python 3.10 has no TOML reader, and JSON keeps
  the package dependency-free). Environment variables still override it; a source checkout keeps
  its old defaults.
- **ComfyUI launchers**: `auto`, `desktop`, `portable`, `manual` (python + `main.py`), `none`,
  plus `extra_args`.
- Commands: `init`, `doctor [--start]`, `serve`, `client-config bionic|claude|cursor`,
  `workflow add|list|use|show`. `andesito-server` stays the zero-argument server launcher.
- Verified live: `doctor --start` against the installed ComfyUI Desktop, a fresh-user `init`
  in a scratch home, stdio lifecycle for both entry points.
- Moved to Phase 3: `andesito status` (it reads the state file introduced there).

### Phase 3: server status indicator (green / red dot) (done)

State files, `andesito status [--json]` and `andesito tray` (pystray + Pillow as the
optional `tray` extra). Crash detection verified live by killing a server. Still to check by eye:
the icon and the Windows notifications.

Requested: know when the server shuts down, with a notification or a dot that turns from green to red.

- The MCP server writes a small **state file** (pid, ComfyUI state, current job, heartbeat time).
- A separate **tray app** (`andesito tray`) reads it and shows a dot in the Windows tray:

  | Dot | Meaning |
  |---|---|
  | green | MCP server running, ComfyUI up |
  | yellow | ComfyUI starting or generating |
  | gray | MCP server running, ComfyUI stopped (idle shutdown) |
  | red | MCP server not running, or ComfyUI crashed |

- A Windows notification fires on each transition ("ComfyUI stopped after 5 min idle",
  "MCP server closed", "ComfyUI crashed during startup").
- Why a separate process: if the dot lived inside the MCP server, it would disappear together
  with the server instead of turning red.
- `andesito status` reads the same state file, so the CLI and the tray never disagree.

### Phase 4: cheap wins (done)

Settings `seed`, `free_vram_after_generation`, `write_metadata` (see README). In random mode only
a running job is joined, so the same prompt later gives a new image.

- **Seed mode**: `seed = "fixed" | "random"` in the config; `fixed` stays the default.
- **Free VRAM after generation**: optional call to ComfyUI `POST /free`
  (`unload_models`, `free_memory`; verified in the installed ComfyUI). Useful when an LLM and
  ComfyUI share the same GPU.
- **Metadata sidecar**: a `.json` next to each PNG with prompts, seed, workflow name and
  `prompt_id`, so any image can be reproduced.

### Phase 5: distribution

- Install as an isolated CLI tool. Decided (2026-12-10): uv plus a one-line installer, published on PyPI.
  ComfyUI's own Python is not usable (Desktop and portable keep it private), and many users have no Python;
  uv downloads one when needed. A packaged `.exe` is left for later: heavy, flagged by antivirus, costly to sign.
  - `install.ps1`: installs uv when missing, then `uv tool install` with the tray extra; rerun to update.
  - PyPI metadata in `pyproject.toml`; `docs/RELEASING.md` is the release checklist; `CHANGELOG.md`.
  - Pending: license choice, PyPI account and first upload.
- (done) `andesito connect bionic|claude|cursor`: writes the Andesito entry into the client's MCP config,
  so nobody copies values by hand (today `andesito client-config` only prints them).
  - Claude Desktop (`claude_desktop_config.json`) and Cursor (`~/.cursor/mcp.json`): documented formats.
  - Bionic: `~/.lmstudio/apps/bionic/.internal/ng-mcp.json`, an internal, undocumented LM Studio file
    that an update may change. Decided (2026-12-09) to write it directly anyway.
  - Rules for all three: back up the file first; add or update only the Andesito entry and never
    touch the user's other servers; if the format is not the expected one, write nothing and print the
    values to copy by hand; finally, ask the user to restart the client.
  - Not used: `~/.lmstudio/mcp.json` and `lmstudio://` links are LM Studio's documented routes, but
    whether Bionic reads them is unverified.
- (done) Release checklist (`docs/RELEASING.md`), changelog, semantic versioning.
- Then: the presentation website.

## v2 (after the first release)

- Live progress (step 12/28) from the ComfyUI websocket as MCP progress notifications.
  Whether Bionic displays them is unverified and must be tested first.
- Display instructions adapted to each MCP client (today they assume Bionic's `attach_file`).
- Several workflow profiles selectable per call.
- Linux and macOS launchers.

### Possible update: interfaces in the chat, driven by Andesito (MCP Apps)

Goal: the client shows the generation (status, progress, final image, open and save) without the model
having to present anything. Small models (Gemma, Qwen) then cannot loop or misplace the image.

Findings (2026-12-10, Bionic 1.2.6+2 on Windows):

| Question | Answer |
|----------|--------|
| Can we change Bionic's source? | No. It is LM Studio's closed product (`"private": true`, `"license": "other"`), shipped as an obfuscated webpack bundle. |
| Does Bionic support MCP Apps? | Not found. No `resourceUri` or `mcp-app` in its bundle; its only `ui://` strings are internal `bionic-ui://settings/...` links. |
| Could we patch the bundle? | Not viable. Every auto-update erases the patch, the obfuscated names change per version, a bad patch can break Bionic, it likely breaks LM Studio's license, and it cannot ship to other users. Dropped. |

Plan, when we take it up:

1. **MCP Apps in Andesito** ([spec](https://modelcontextprotocol.io/extensions/apps)). `generate_image` declares a
   `ui://` resource through `_meta.ui.resourceUri`. Andesito owns the state and the image, not the model.
   Works in every client that supports MCP Apps, and in Bionic once LM Studio adds it, with no rework.
2. **One state source, per operation.** The tray and the interface read the same Andesito state: service state
   (idle / working / error) plus a state per operation id, so two generations never share one status.
3. **Fallback for clients without MCP Apps** (Bionic today): keep the current result (image content plus a plain
   next step) and measure whether the client shows the image content by itself.
4. **Ask LM Studio** for MCP Apps support in Bionic. It is the only route to a native in-chat interface there.

Security rules for any interface: no model text is ever run as interface code, the interface runs sandboxed,
it reaches files only through Andesito, and every action it takes is an explicit, validated Andesito operation.

## Open decisions

| Decision | Options |
|---|---|
| Tray implementation | Decided: `pystray` + `Pillow`, as the optional `tray` extra. |
| Distribution channel | Decided (2026-12-10): PyPI, installed with uv through `install.ps1`. |
| License | Pending: needed before the first PyPI upload. |
| Public name | Decided: Andesito. Package `andesito` (free on PyPI on 2026-12-09), CLI `andesito`, server launcher `andesito-server`; the old launcher `comfyui-image-server` stays as an alias. Home folder `%APPDATA%\andesito`, override `ANDESITO_HOME`. |
