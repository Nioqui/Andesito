<div align="center">

# Andesito

**Generate images with your own ComfyUI workflow, straight from your AI chat.**

Ask for a picture in LM Studio Bionic, Claude Desktop or Cursor. Andesito runs it on your ComfyUI, on your GPU, with your workflow.

`Windows` · `MCP server` · `ComfyUI` · `MIT`

</div>

---

## What it does

You write *"generate a dachshund in a park"* in your chat. The model calls Andesito, and Andesito:

1. **Starts ComfyUI** in the background if it is not running (no window, no clicks).
2. **Runs your workflow**: your models, your LoRAs, your custom nodes. Only the prompt text changes.
3. **Returns the image** to the chat, saved on your disk with its prompt and seed.
4. **Stops ComfyUI** after 5 idle minutes, to give your GPU back. A ComfyUI you opened yourself is never stopped.

## How it works

```mermaid
flowchart LR
    U([You]) -->|"generate a dachshund in a park"| C["AI chat<br/>Bionic · Claude · Cursor"]
    C -->|generate_image| A[Andesito]
    A -->|starts if needed,<br/>sends your workflow| F[ComfyUI]
    F -->|PNG| A
    A -->|image + path| C
    T[Tray dot] -.->|shows the state| A
```

Andesito is an [MCP](https://modelcontextprotocol.io) server: the standard way AI apps call local tools. It gives the model three tools:

| Tool | What it does |
|---|---|
| `generate_image` | Generates the image from a positive (and optional negative) prompt and returns it. |
| `check_comfyui` | Says whether ComfyUI, the workflow, its nodes and models are ready. |
| `cancel_generation` | Cancels the generation in progress. |

The model only writes the prompt. Everything else is fixed by your workflow, so results are predictable.

## Installation

### Before you start

- **Windows.** Linux and macOS are not supported yet.
- **ComfyUI installed and working**: Desktop, portable, or a manual install. Andesito does not install it.
- **An MCP client**: LM Studio Bionic, Claude Desktop or Cursor.
- **No Python needed.** The installer uses [uv](https://docs.astral.sh/uv/), which downloads its own Python when your PC has none.

### Step 1. Install Andesito

Open **PowerShell** (Start menu, type *PowerShell*) and paste:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Nioqui/Andesito/main/install.ps1 | iex"
```

It ends with `Andesito is installed: andesito 0.1.0`. Run the same line later to update.

> Until Andesito is on PyPI, install it from GitHub instead (needs [Git](https://git-scm.com/)): first run
> `$env:ANDESITO_INSTALL_SOURCE = "git+https://github.com/Nioqui/Andesito"`, then the line above, in the same window.

### Step 2. Export your workflow from ComfyUI

Open your workflow in ComfyUI and use **Workflow > Export (API)**. Save the `.json` file somewhere you can find it.

The API export matters: a workflow saved with plain *Save* is rejected, and Andesito tells you so.

### Step 3. Set up Andesito

Run `andesito` with no command. A menu shows what is set up and walks you through the rest with the arrow keys: import the workflow, set the ComfyUI folder, check that everything is ready, and connect your app. Steps 4 and 5 below are the same actions as commands, for scripts or if you prefer typing them.

```powershell
andesito
```

Or, without the menu:

```powershell
andesito init --workflow "C:\path\to\my-workflow.json"
```

`init` checks the workflow, finds where the prompts go, detects your ComfyUI and saves the configuration. If something is off, it writes nothing and tells you what to fix.

### Step 4. Check that everything is ready

```powershell
andesito doctor --start
```

You get one `[ok]` or `[fail]` line per check. `--start` also starts ComfyUI to confirm that your nodes and models are installed, then stops it again.

### Step 5. Connect your AI app

Close the app first, then run the line for it:

```powershell
andesito connect bionic     # LM Studio Bionic
andesito connect claude     # Claude Desktop
andesito connect cursor     # Cursor
```

`connect` backs up the app's config, adds Andesito, and leaves your other servers alone. Open the app again.

### Step 6. Ask for an image

In a new chat: *"generate a dachshund in a park"*. The first image takes longer while ComfyUI starts and loads the model.

Optional: run `andesito tray` for a status dot next to the clock: green ready, yellow working, gray ComfyUI stopped, red server off.

### Updating and uninstalling

| To | Run |
|---|---|
| Update | the Step 1 line again, or `uv tool upgrade andesito` |
| Uninstall | `uv tool uninstall andesito` (your settings stay in `%APPDATA%\andesito`) |

### From source (development)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -e ".[tray]"
```

Then use `.\.venv\Scripts\andesito.exe` in place of `andesito`.

Formerly `comfyui-image-server` / `comfyui-mcp`: the old `comfyui-image-server` launcher still works as an alias, so existing client configs keep running.

## Reference

### Commands

| Command | What it does |
|---|---|
| `andesito` / `andesito setup` | Interactive setup menu: status, import or choose a workflow, set the ComfyUI folder, check, connect an app. Each entry runs the same code as its command. Needs a terminal; with output redirected, `andesito` alone prints the help instead. |
| `andesito init [--workflow FILE] [--comfyui-path DIR] [--launcher L] [--url URL] [--nodes SPEC]` | Validates and imports the workflow, detects how to start ComfyUI, writes the config. Nothing is written if a check fails. |
| `andesito doctor [--start]` | Checks config, workflow, launcher, ComfyUI, installed nodes and models, output folder. `--start` starts ComfyUI for the check and stops it afterwards. |
| `andesito connect bionic\|claude\|cursor` | Writes the Andesito entry into that client's MCP config. Backs the file up first (to `backups/` in the home folder), adds or updates only the Andesito entry, leaves other servers alone, and writes nothing if the file is not in the expected format. Bionic must be closed. Running it again changes nothing. |
| `andesito client-config bionic\|claude\|cursor` | Prints the exact entry for that client, to enter it by hand. |
| `andesito status [--json]` | Shows whether an MCP server and ComfyUI are running, as a color: green (server up, ComfyUI up), yellow (ComfyUI starting or generating), gray (server up, ComfyUI stopped), red (no server running; says whether the last one closed or stopped unexpectedly). Exits 1 when no server is running. |
| `andesito workflow add FILE [--name N] [--nodes SPEC] [--no-activate] [--force]` | Imports another workflow (validated first) and makes it active. |
| `andesito workflow list` / `use NAME` / `show` | Lists imported workflows, switches the active one, shows where the prompts go. |
| `andesito tray [--interval S]` | Shows the same color as a dot in the system tray and a notification on every change (for example "MCP server stopped"). Its menu opens the images and logs folders. The installer includes it; from source it needs the `tray` extra: `pip install -e ".[tray]"`. Only one tray runs at a time. Notifications only appear when Windows notifications are on (Settings > System > Notifications). |
| `andesito serve` | Runs the MCP server over stdio. MCP clients use `andesito-server` instead: the same server with zero arguments. |

### Your own workflow

Export it from ComfyUI with **Workflow > Export (API)**. A workflow saved with "Save" (UI format) is rejected with that instruction. Custom nodes work as long as they are installed in ComfyUI.

- **Prompt inputs are found from the graph:** the sampler's `positive` / `negative` links (or a guider's `conditioning`) are followed upstream to the first text input, including text fed by a primitive node. No node names are involved.
- **No negative prompt:** a workflow that has none (for example one that zeroes the conditioning) accepts only an empty `negative_prompt`.
- **Outputs:** images are collected from every node that saved images; previews are skipped.
- **Ambiguous graphs** stop with the candidate node ids. Choose them with `--nodes`, for example `positive=11,negative=12.text,output=16` (`negative=none` disables the negative prompt).
- **Missing nodes or models** are reported by `doctor` and `check_comfyui` before generating. If ComfyUI rejects a prompt anyway, the error names the node, input and value.

The workflow file is only read; the prompts are set on an in-memory copy.

### Configuration

Settings live in `config.json` in the home folder: `%APPDATA%\andesito` on Windows, `~/.config/andesito` elsewhere, or `ANDESITO_HOME` when set. Imported workflows go to its `workflows\` folder; relative paths in the file resolve against it. Precedence: environment variable > `config.json` > default.

| Setting | Environment variable | Default |
|---|---|---|
| `comfyui_url` | `ANDESITO_COMFYUI_URL` | `http://127.0.0.1:8188` |
| `workflow` | `ANDESITO_WORKFLOW` | none (set by `init` / `workflow add`) |
| `workflow_nodes` | `ANDESITO_WORKFLOW_NODES` | empty: detect from the graph |
| `launcher`: `auto`, `desktop`, `portable`, `manual`, `none` | `ANDESITO_AUTOSTART=0` forces `none` | `auto` (ComfyUI Desktop when found) |
| `comfyui_path`, `comfyui_python` | | none |
| `extra_args` (list, e.g. `["--lowvram"]`) | | `[]` |
| `output_dir`, `log_dir` | | `outputs`, `logs` in the home folder |
| `generation_timeout_seconds` | `ANDESITO_GENERATION_TIMEOUT_SECONDS` | `1800` |
| `http_timeout_seconds` | `ANDESITO_HTTP_TIMEOUT_SECONDS` | `10` |
| `result_reuse_seconds` | `ANDESITO_RESULT_REUSE_SECONDS` | `3600` |
| `idle_shutdown_seconds` | `ANDESITO_IDLE_SHUTDOWN_SECONDS` | `300` |
| `startup_timeout_seconds` | `ANDESITO_STARTUP_TIMEOUT_SECONDS` | `300` |
| `seed`: `fixed` or `random` | | `fixed`: the workflow's seeds, so the same prompt gives the same image |
| `free_vram_after_generation` | | `false`; `true` asks ComfyUI to unload its models after each generation (useful when an LLM shares the GPU; the next generation loads them again) |
| `write_metadata` | | `true`: writes `<image>.json` next to each image with prompts, seeds, workflow and `prompt_id` |
| `cancel_on_client_stop` | `ANDESITO_CANCEL_ON_STOP` (`1`/`0`) | `false`: a client cancel of `generate_image` does not cancel the job, because clients that time out send the same cancel as a user's stop. `andesito connect bionic` sets `ANDESITO_CANCEL_ON_STOP=1` in Bionic's entry |

The variables' earlier names (`COMFYUI_URL`, `COMFYUI_WORKFLOW`, `COMFYUI_WORKFLOW_NODES`, `COMFYUI_AUTOSTART`, `COMFYUI_TIMEOUT_SECONDS`, `COMFYUI_HTTP_TIMEOUT_SECONDS`, `COMFYUI_RESULT_REUSE_SECONDS`, `COMFYUI_IDLE_SHUTDOWN_SECONDS`, `COMFYUI_STARTUP_TIMEOUT_SECONDS`) still work. When both names are set, the `ANDESITO_` one wins.

Unknown keys and invalid values are errors (to catch typos); the server still starts and its tools report the problem.

**Source checkout:** when the package runs from this folder (it contains `pyproject.toml` and `ComfyUI-Workflows-API.json`) and no other value is configured, the defaults are this folder's workflow, `outputs\` and `logs\`.

#### Launchers

| Launcher | Starts | Needs |
|---|---|---|
| `desktop` | ComfyUI Desktop's installation, headless | ComfyUI Desktop installed |
| `portable` | `python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build` | `comfyui_path` = the portable folder |
| `manual` | `<python> main.py` | `comfyui_path` = folder with `main.py`; Python from `comfyui_python` or its `venv` / `.venv` |
| `none` | nothing: ComfyUI must already be running | |

`init --comfyui-path DIR` picks `portable` or `manual` from the folder contents.

### How it behaves

- **ComfyUI on demand.** When the API is down at the start of a generation, the configured launcher starts ComfyUI without a window and waits for its API. A ComfyUI started this way stops after `idle_shutdown_seconds` without use, or when the server exits. A ComfyUI that was already running is used as-is and never stopped. `check_comfyui` never starts ComfyUI. ComfyUI output goes to `comfyui.log` in the log folder.
- **Lifecycle.** The MCP client starts the server when it connects and ends it by closing stdin. The server then exits at once (code 0) without cancelling a generation in progress; the log lists the `prompt_id`s still running.
- **Duplicate protection.** A call with the same prompts as a running job joins it; a successful result is reused for `result_reuse_seconds`, so a client retry after a timeout returns the same image. With `seed: random`, only a running job is joined: the same prompt later gives a new variation. Failed jobs are never reused. Dropped connections while waiting are retried; every finished or failed job is logged.
- **Cancelling.** `cancel_generation` cancels the generation in progress, in any client. With `cancel_on_client_stop` on (Bionic, through `andesito connect bionic`), a client cancel of a `generate_image` call (the MCP `notifications/cancelled`, sent for example when the user stops the response) cancels the job too, unless another call waits on the same job. Off by default: clients that time out (the TypeScript MCP SDK default is 60 s) send the same cancel, and a long generation would be cancelled by itself. Cancelling removes the prompt from ComfyUI's queue and interrupts it only when it is the one running, so a prompt queued in ComfyUI by hand is never touched. A client disconnect never cancels. `server.log` shows whether a client sent the cancel: "Cancelling generation (the client stopped the request)" or "The client stopped the request; the generation continues".
- **Result.** A short text block first with the saved path, the prompt used and the next step (`attach_file` once), then one `ImageContent` block per image (`image/png`) plus a JSON text block (and `structuredContent`) with `prompt_id`, `saved_images`, `images` (path, bytes, width, height), `save_node_id`, `output_node_ids`, `seeds`, `metadata_files`, `image_metadata` and `display_instructions`. PNGs are verified (signature, IHDR, IEND, size on disk). Failures return `isError: true` with a short summary.
- **State.** Each server writes `state\server-<pid>.json` in the home folder when something changes (start, ComfyUI starting/up/stopped, job started/finished, exit). There is no polling: a server that was killed is detected because its process is gone. Files of finished servers older than a day are removed.
- **Logs.** `server.log` in the log folder (rotating, 1 MB x 3). stdout carries only MCP messages; only errors also go to stderr.

### LM Studio Bionic

Close Bionic and run `andesito connect bionic`, or enter the values from `andesito client-config bionic` by hand. Notes:

- `connect` edits `~/.lmstudio/apps/bionic/.internal/ng-mcp.json`, an internal LM Studio file with no documented format. If an update changes it, `connect` stops without writing and prints the values to enter by hand.

- Bionic keeps its own MCP list and starts stdio servers without a shell, using the command field verbatim. Use the `andesito-server.exe` path; `python.exe -m andesito` in that single field fails with "connection closed".
- Bionic passes `ImageContent` to the model but does not render it, and does not render images from local paths. An image appears in the chat when the model calls Bionic's `attach_file` tool with the saved path and puts the returned markdown in its reply; `display_instructions` tells the model to do so.

### Project layout

| Path | Contents |
|---|---|
| `src/andesito/server.py` | MCP tools, ComfyUI API client, job reuse |
| `src/andesito/cli.py` | `andesito` commands |
| `src/andesito/setup.py` | interactive setup menu (runs the command handlers) |
| `src/andesito/config.py` | settings and `config.json` |
| `src/andesito/workflow/` | workflow loading, prompt-input detection, preflight |
| `src/andesito/runtime/` | launchers and the on-demand ComfyUI process |
| `docs/ROADMAP.md`, `docs/ARCHITECTURE.md` | plan and target structure |

### Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The suite needs no GPU and no running ComfyUI. Live checks: `andesito doctor --start`, and one generation from an MCP client.

## License

MIT. See [LICENSE](LICENSE).
