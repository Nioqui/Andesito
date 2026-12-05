# Phase 1: bring your own workflow

Objective: any API-format workflow (custom nodes included) runs without code changes, and every failure names the exact node, type, or file.
Branch: `feat/workflow-roles`. Delivery: ask-on-risk. Runner: `.venv\Scripts\python.exe -m unittest discover -s tests`.

## Specs

- S1. User: "necesito que funcione de manera solida. y que la gente pueda importar nodos especificos sin que de problemas."
- S2. Readable validation errors: when ComfyUI rejects `/prompt` (HTTP 400: `missing_node_type`, `value_not_in_list`, `prompt_no_outputs`, ...), the tool error names the node id, class type, input, and ComfyUI's message instead of "HTTP Error 400: Bad Request".
- S3. Role detection from the graph: positive and negative prompt nodes are found by following the sampler `positive` / `negative` links upstream to the first node with a literal string `text` input. Works for any node pack. Ambiguous or missing detection fails with a message that names the candidates and the override to use. The current workflow resolves to `11` / `12` (no behavior change).
- S4. Overrides (assumption: environment variables until the Phase 2 config file): `COMFYUI_WORKFLOW` selects the workflow file (default: the project's `ComfyUI-Workflows-API.json`); `COMFYUI_WORKFLOW_NODES` such as `positive=11,negative=12,output=16` forces node ids.
- S5. Outputs: images are collected from every node in the history whose images are saved outputs (`type` `output`, not `temp` previews), unless an `output` override is set. The current workflow still returns node `16`. Metadata keeps `save_node_id`.
- S6. Workflow without a negative prompt node: a non-empty `negative_prompt` is rejected with a clear message; an empty one runs.
- S7. UI-format workflow (`nodes` + `links`) is rejected with: how to export with "Export (API)".
- S8. Preflight in `check_comfyui` when ComfyUI is reachable: compare the workflow with `GET /object_info` and report missing node types, values not offered by ComfyUI (models), and absence of an output node. Handles both combo formats (`[[...]]` and `["COMBO", {"options": [...]}]`). Never blocks or starts anything.
- S9. The original workflow file is never modified (sha256 `7171c9b8...4107`).

## Tasks

- [x] T1 S2 inline: summarize HTTP 400 bodies from `/prompt`. RED 2/3 → GREEN, commit 795e939.
- [x] T2 S3,S4,S6,S7 inline: `workflow` package (load, roles, patch) replacing hardcoded `11`/`12`. RED (import) → 14 GREEN; server wiring tests added after the code (passed first run).
- [x] T3 S5 inline: output collection from history. RED 4 errors → GREEN; adds `output_node_ids`, keeps `save_node_id`.
- [x] T4 S8 inline: preflight against `/object_info` in `check_comfyui`. RED 3 errors → GREEN (69 tests). Live: real /object_info (1096 types), project workflow ok; missing model and missing node reported by preflight and by real /prompt 400 summary.
- [x] T5 S1,S9 inline: docs (README, ROADMAP), full suite (69 OK), stdio probe via exe OK, Bionic lifecycle emulator exit 0 no survivors, workflow sha unchanged. Pending: one real generation in Bionic.

Route: inline for all tasks (one writer, sequential dependent changes; no parallel units).
Risk: item 3 for T2/T5 (tool error text and metadata consumed by MCP clients; kept compatible).

## Log

- L1 (2026-12-05) User: "okey, docuente todos estos cambios. porque me gusto todo. necesito que funcione de manera solida. y que la gente pueda importar nodos especificos sin que de problemas. ademas ahora mis cambios, basicamente necesitaria saber cuando se apaga el servidor. una notificacion un puntito verde que se pone rojo o algo asi. documenta todo y planeemos una estructura escalable para el proyecto completo."
- L2 (2026-12-05) User: "si adelante, una cosa. requiere tener comfy ui previamente instalado ?" → Phase 1 authorized.
- L3 Evidence: installed ComfyUI `execution.py` `validate_prompt` already rejects missing node types (`missing_node_type`) and invalid combo values (`value_not_in_list`) with HTTP 400 before running; our `_request_json` drops that body. ROADMAP claim "never after a 10-minute wait" was inaccurate and is corrected.
- L4 (2026-12-05) Closed: T1-T5 done on feat/workflow-roles. Not run: a real image generation with the new code (user to run in Bionic). Next: Phase 2 (config + CLI).
- L5 (2026-12-05) Live Bionic run: prompt eb95c25c completed in ComfyUI (ComfyUI_00013.png) but was never copied to outputs/ and nothing was logged; second prompt ef3f8c61 saved fine (ComfyUI_00014.png). Found: dropped connections (RemoteDisconnected, ConnectionResetError, IncompleteRead) are not URLError, so one drop while polling killed the job (reproduced in a unit test); background failures were swallowed by _job_finished. Fixed: transient handling + job outcome logging (72 tests OK). Root cause of eb95 not proven (no log existed).
