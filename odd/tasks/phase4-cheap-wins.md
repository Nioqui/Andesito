# Phase 4: seed mode, VRAM release, metadata sidecar

Objective: the three "cheap wins" approved in the roadmap.
Branch: `feat/cheap-wins`. Delivery: ask-on-risk. Runner: `.venv\Scripts\python.exe -m unittest discover -s tests`.

## Specs

- S1. User approved the roadmap ("me gusto todo") and asked "hay que hacer lo que mas se pueda".
- S2. Seed mode: config `seed` = `fixed` (default, current behavior) | `random`. Random sets every literal integer `seed` / `noise_seed` input to a new value per generation. In random mode, identical calls still join a job that is running (retry safety), but a finished result is not reused, so the same prompt gives a new variation. The result reports the seeds used.
- S3. VRAM release: config `free_vram_after_generation` (default false). After a generation finishes and no other job is running, call ComfyUI `POST /free` with `unload_models` and `free_memory`. A failure is logged and never fails the generation.
- S4. Metadata sidecar: config `write_metadata` (default true) writes `<image>.json` next to each saved image: prompt_id, prompts, seeds, workflow path, prompt inputs, created_at.

## Tasks

- [x] T1 S2 inline: seed mode. RED → GREEN.
- [x] T2 S3 inline: VRAM release. RED → GREEN; live run found ComfyUI answers POST /free with an empty 200 body → RED test → fixed; /free verified live.
- [x] T3 S4 inline: sidecar. RED → GREEN.
- [x] T4 inline: docs; 162 tests OK; live generation (random seed 2280545544907440, ComfyUI_00016.png + .json sidecar, ComfyUI stopped after).

Route: inline. Risk: item 4 (job reuse rule changes in random mode, under the existing jobs lock).

## Log

- L1 (2026-12-09) Continuing "hay que hacer lo que mas se pueda" after Phase 3 (main 53d42bf).
- L2 (2026-12-09) Live: generation OK with random seed and sidecar; /free logged as failed because of empty body; fixed and re-verified.
