# ComfyUI Image Server

A local stdio MCP server exposing only `check_comfyui` and `generate_image`. It runs a ComfyUI API-format workflow (by default this folder's `ComfyUI-Workflows-API.json`) unchanged on disk: the only inputs edited, in memory, are the positive and negative prompt texts.

## Your own workflow

Export it from ComfyUI with Workflow > Export (API) and set `COMFYUI_WORKFLOW` to the file. Custom nodes work as long as they are installed in ComfyUI.

- The prompt inputs are found from the graph: the sampler's `positive` / `negative` links (or a guider's `conditioning`) are followed upstream to the first text input. With the default workflow this resolves to nodes `11` and `12`.
- A workflow without a negative prompt (for example one that zeroes the conditioning) accepts only an empty `negative_prompt`.
- Images are collected from every node that saved images; previews are skipped.
- When the graph is ambiguous, the error lists the candidate nodes. Choose them with `COMFYUI_WORKFLOW_NODES`, for example `positive=11,negative=12.text,output=16` (`negative=none` disables the negative prompt).
- `check_comfyui` reports the detected inputs and, when ComfyUI is running, the node types and model files the workflow needs but ComfyUI does not have. If ComfyUI rejects a prompt anyway, the error names the node, input and value.

## Setup

From this directory, create and populate the isolated environment:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
```

The last command creates `.venv\Scripts\comfyui-image-server.exe`, a zero-argument launcher for `comfyui_mcp.server:main` (editable: it always runs this folder's `src/comfyui_mcp` code). `python -m comfyui_mcp` starts the same server. Use it in MCP clients whose configuration has a single command field and spawn without a shell, such as LM Studio Bionic.

The server uses `COMFYUI_URL` (default `http://127.0.0.1:8188`), `COMFYUI_HTTP_TIMEOUT_SECONDS` (default `10` per API request), and `COMFYUI_TIMEOUT_SECONDS` (default `1800` for a generation). Set them in the MCP entry if your ComfyUI address or timeout differs. It never calls ComfyUI's interrupt/cancel endpoint.

On-demand ComfyUI: when the API is down at the start of a generation, the server starts the ComfyUI Desktop installation headless (no window) and waits for its API. `COMFYUI_AUTOSTART` (default `1`; `0` disables it), `COMFYUI_STARTUP_TIMEOUT_SECONDS` (default `300`), and `COMFYUI_IDLE_SHUTDOWN_SECONDS` (default `300`) control it. ComfyUI output goes to `logs/comfyui.log`.

## Lifecycle

The MCP client starts the process when it connects (stdio; there is no daemon to start by hand) and ends it by closing stdin. On stdin EOF the server stops at once with exit code 0, even while a generation is in flight: it does not wait for it, and it does not cancel it. An external ComfyUI (one the server did not start) finishes the prompt; the image then stays in ComfyUI's own output folder, and the log lists the `prompt_id`s that were still running. A ComfyUI started by the server is stopped after the idle period or when the server exits; an external ComfyUI is never stopped. `check_comfyui` never starts ComfyUI.

stdout carries only MCP messages. Logs go to `logs/server.log` (rotating, 1 MB x 3); only errors are also written to stderr, because a client may pipe stderr without reading it.

## LM Studio Bionic

Bionic keeps its own MCP list (not LM Studio's `mcp.json`) and spawns stdio servers with `shell: false`, using the command field verbatim. Add a new stdio server with:

| Field | Value |
|---|---|
| Command | `C:\Users\Nioqui\Documents\ComfyUI\.venv\Scripts\comfyui-image-server.exe` |
| Working directory | `C:\Users\Nioqui\Documents\ComfyUI` |
| Environment | `COMFYUI_URL` = `http://127.0.0.1:8188`, `COMFYUI_TIMEOUT_SECONDS` = `1800` |

Bionic passes MCP `ImageContent` to the model (it does not render it in chat) and, for privacy, does not render images from local paths or URLs. An image is shown only when the model calls Bionic's `attach_file` tool with the file path and puts the returned markdown in its reply. The text result therefore includes `display_instructions` naming the saved path.

Putting `python.exe -m comfyui_mcp` in the single command field fails ("connection closed"): without a shell, Windows looks for an executable with that whole name.

The server uses stdio transport. `check_comfyui` checks `/system_stats` without generating. `generate_image` accepts `positive_prompt` and optional `negative_prompt`, submits once, polls that exact `prompt_id`, collects the saved images, downloads them, verifies the saved PNG (signature, IHDR, IEND, size on disk) and returns:

- one MCP `ImageContent` block per image (`image/png`, base64, re-read from the saved file), so the client can display it directly;
- one `TextContent` block (and `structuredContent`) with `prompt_id`, `saved_images` paths, `images` (path, bytes, width, height), `save_node_id`, `output_node_ids` and the ComfyUI `image_metadata`.

Failures return `isError: true` with a short summary (node, type, message). Generated files are stored in `outputs/`.

Duplicate protection: a call with the same prompts as a job that is still running joins that job instead of submitting again, and a successful result is reused for `COMFYUI_RESULT_REUSE_SECONDS` (default `3600`), so a client retry after a timeout or disconnect returns the same image. Failed jobs are never reused. Transient API errors while polling `/history` do not abort the wait.

## Project layout

- `src/comfyui_mcp/server.py`: MCP tools, ComfyUI API client, job reuse.
- `src/comfyui_mcp/workflow/`: workflow loading, prompt-input detection, preflight.
- `src/comfyui_mcp/runtime/manager.py`: on-demand headless ComfyUI process.
- `docs/ROADMAP.md`, `docs/ARCHITECTURE.md`: plan and target structure.

## Tests

Run deterministic workflow tests with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Live MCP and ComfyUI generation checks require the local ComfyUI API to be running.
