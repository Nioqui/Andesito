# Changelog

## 0.1.0 (unreleased)

First public release.

- MCP tools `check_comfyui`, `generate_image` and `cancel_generation`, over stdio.
- Your own ComfyUI workflow (custom nodes included): `andesito workflow add`; only the two prompt texts change.
- ComfyUI started on demand (Desktop, portable or manual install) and stopped after 5 idle minutes; an
  externally started ComfyUI is never stopped.
- `andesito init`, `doctor`, `status`, `connect bionic|claude|cursor`, `client-config`, `serve`.
- Status dot in the system tray: `andesito tray`.
- Seed mode, free VRAM after each generation, metadata sidecar next to each image.
- Cancelling: `cancel_generation` in any client; the user's stop in Bionic (`cancel_on_client_stop`).
- Windows installer `install.ps1` (uv); no Python needed beforehand.
- Interactive setup menu: `andesito` alone (or `andesito setup`) in a terminal.
- Environment variables are named `ANDESITO_*`; the earlier `COMFYUI_*` names still work as aliases.
