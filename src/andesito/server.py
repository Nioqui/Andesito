from __future__ import annotations

import asyncio
import base64
import http.client
import copy
import io
import json
import logging
import logging.handlers
import os
import sys
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Any

import anyio
from pydantic import Field
from mcp.server import MCPServer
from mcp.server.stdio import stdio_server
from mcp_types import CallToolResult, ImageContent, TextContent

from andesito.config import CONFIG_FILE, ConfigError, Settings, home_dir, load_settings
from andesito.runtime.launchers import LauncherError, launch_command
from andesito.runtime.manager import ManagedComfyUI
from andesito.status import ServerState, cleanup
from andesito.workflow import (Roles, WorkflowError, apply_prompts, current_seeds, detect_roles,
                                  parse_node_overrides, preflight, randomize_seeds, validate_api_workflow)
from andesito.workflow import load_workflow as load_workflow_file


def _load_settings() -> tuple[Settings, str | None]:
    """Settings, plus the configuration error to report through the tools (the server still starts)."""
    try:
        return load_settings(), None
    except ConfigError as exc:
        home = home_dir()
        return Settings(home=home, config_path=home / CONFIG_FILE, config_exists=True,
                        output_dir=home / "outputs", log_dir=home / "logs"), str(exc)


SETTINGS, SETTINGS_ERROR = _load_settings()
WORKFLOW_PATH = SETTINGS.workflow
# Optional node ids when the graph is ambiguous, e.g. "positive=11,negative=12,output=16".
WORKFLOW_NODES = SETTINGS.workflow_nodes
OUTPUT_DIR = SETTINGS.output_dir
COMFYUI_URL = SETTINGS.comfyui_url
HTTP_TIMEOUT_SECONDS = SETTINGS.http_timeout_seconds
GENERATION_TIMEOUT_SECONDS = SETTINGS.generation_timeout_seconds
POLL_INTERVAL_SECONDS = 1.0
# A finished result stays reusable for this long, so a client retry after an MCP
# timeout or disconnect returns the same image instead of generating again.
RESULT_REUSE_SECONDS = SETTINGS.result_reuse_seconds
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Headless ComfyUI on demand: started when the API is down, stopped after this idle time.
IDLE_SHUTDOWN_SECONDS = SETTINGS.idle_shutdown_seconds
STARTUP_TIMEOUT_SECONDS = SETTINGS.startup_timeout_seconds
# "fixed" keeps the workflow's seeds (same prompt, same image); "random" draws new ones per generation.
SEED_MODE = SETTINGS.seed
FREE_VRAM_AFTER_GENERATION = SETTINGS.free_vram_after_generation
WRITE_METADATA = SETTINGS.write_metadata
# Whether a client cancel of generate_image (the user's stop) cancels the job; see config._BOOLS.
CANCEL_ON_CLIENT_STOP = SETTINGS.cancel_on_client_stop

LOG_PATH = SETTINGS.log_dir / "server.log"


def _configure_logging() -> None:
    """Log to a project file; only errors reach stderr.

    stdout carries MCP protocol messages only. MCP clients may pipe stderr without
    draining it, so verbose stderr logging could eventually block the server.
    """
    formatter = logging.Formatter("%(asctime)s %(process)d %(levelname)s %(name)s %(message)s")
    handlers: list[logging.Handler] = []
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3,
                                                             encoding="utf-8"))
    except OSError:
        pass  # logging must never prevent the server from starting
    errors = logging.StreamHandler(sys.stderr)
    errors.setLevel(logging.ERROR)
    handlers.append(errors)
    for handler in handlers:
        handler.setFormatter(formatter)
    # force=True: importing the MCP SDK already installs a root stderr handler.
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)


logger = logging.getLogger("andesito")
server = MCPServer("Andesito")
executor = ThreadPoolExecutor(thread_name_prefix="comfyui-generation")
# (positive_prompt, negative_prompt) -> (future, finished_at or None)
_jobs: dict[tuple[str, str], tuple[Future[dict[str, Any]], float | None]] = {}
_jobs_lock = threading.Lock()
# prompt_ids submitted to ComfyUI whose result this process is still waiting for
_pending_prompt_ids: set[str] = set()
_pending_lock = threading.Lock()
# Set when the client disconnects: its in-flight calls are cancelled then, but that is not a user's stop.
_shutting_down = threading.Event()
_job_local = threading.local()  # the _JobControl of the job running on this worker thread


class GenerationCancelled(RuntimeError):
    """The generation was cancelled on request and ComfyUI was told to drop it."""


class _JobControl:
    """Cancellation handle shared by a job's worker thread and the tool calls waiting on it.

    Attached to the job's Future as `_andesito_control`.
    """

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.prompt_id: str | None = None
        self.waiters = 0

    def cancel(self) -> str | None:
        """Mark the job cancelled; returns its prompt_id when it already reached ComfyUI."""
        with self.lock:
            self.cancelled.set()
            return self.prompt_id

    def bind(self, prompt_id: str) -> bool:
        """Record the submitted prompt_id; True when a cancel arrived before it."""
        with self.lock:
            self.prompt_id = prompt_id
            return self.cancelled.is_set()

    def leave(self) -> int:
        with self.lock:
            self.waiters -= 1
            return self.waiters


def _in_background(function: Any, *args: Any) -> None:
    threading.Thread(target=function, args=args, daemon=True, name="comfyui-cancel").start()


def _drop_from_comfyui(prompt_id: str) -> None:
    """Remove the prompt from ComfyUI's queue and, when it is the one running, interrupt it."""
    try:
        _request_json("/queue", method="POST", payload={"delete": [prompt_id]})
        queue = _request_json("/queue")
        running = queue.get("queue_running", []) if isinstance(queue, dict) else []
        # Interrupt only when ours is the running prompt: an older ComfyUI ignores prompt_id and would
        # interrupt whatever runs, including a prompt the user queued in ComfyUI itself.
        if any(isinstance(item, (list, tuple)) and len(item) > 1 and item[1] == prompt_id for item in running):
            _request_json("/interrupt", method="POST", payload={"prompt_id": prompt_id})
    except RuntimeError as exc:
        logger.warning("Could not cancel prompt_id=%s in ComfyUI: %s", prompt_id, exc)


def _cancel_job(control: _JobControl, reason: str) -> str | None:
    prompt_id = control.cancel()
    logger.info("Cancelling generation (%s): %s.", reason,
                f"prompt_id={prompt_id}" if prompt_id else "it had not reached ComfyUI yet")
    if prompt_id:
        _drop_from_comfyui(prompt_id)
    return prompt_id


def _current_control() -> _JobControl | None:
    return getattr(_job_local, "control", None)


def _run_job(positive_prompt: str, negative_prompt: str, control: _JobControl) -> dict[str, Any]:
    _job_local.control = control
    try:
        return _execute_generation(positive_prompt, negative_prompt)
    finally:
        _job_local.control = None

# State file read by `andesito status` (and the tray): written on events, never polled.
STATE_DIR = SETTINGS.home / "state"
_state: ServerState | None = None


def _report(**fields: Any) -> None:
    if _state is not None:
        _state.update(**fields)


def _state_jobs() -> list[str]:
    with _pending_lock:
        return sorted(_pending_prompt_ids)


def load_workflow() -> dict[str, Any]:
    if SETTINGS_ERROR:
        raise WorkflowError(f"Configuration error: {SETTINGS_ERROR}")
    if WORKFLOW_PATH is None:
        raise WorkflowError("No workflow configured. Run `andesito init --workflow <file>` or set "
                            "ANDESITO_WORKFLOW to an API-format workflow exported from ComfyUI.")
    return load_workflow_file(WORKFLOW_PATH)


def workflow_roles(workflow: dict[str, Any]) -> Roles:
    return detect_roles(workflow, parse_node_overrides(WORKFLOW_NODES))


def prepare_workflow(workflow: dict[str, Any], positive_prompt: str, negative_prompt: str = "") -> dict[str, Any]:
    return apply_prompts(workflow, workflow_roles(workflow), positive_prompt, negative_prompt)


def collect_output_images(history: dict[str, Any], output_node: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    """Saved images from the finished prompt: every saving node, or only `output_node` when set.

    Previews (type "temp") are skipped, so any custom save node works without configuration.
    """
    outputs = history.get("outputs", {})
    outputs = outputs if isinstance(outputs, dict) else {}
    found: list[tuple[str, dict[str, Any]]] = []
    for node_id, node_output in outputs.items():
        if output_node is not None and node_id != output_node:
            continue
        images = node_output.get("images") if isinstance(node_output, dict) else None
        for image in images if isinstance(images, list) else []:
            if isinstance(image, dict) and image.get("filename") and image.get("type", "output") != "temp":
                found.append((node_id, image))
    if not found:
        where = f"output node {output_node}" if output_node is not None else "any node"
        raise RuntimeError(f"Completed execution has no saved images from {where} (previews are not saved); "
                           "the workflow needs a node that saves images.")
    return found


def validate_png(data: bytes) -> tuple[int, int]:
    """Check PNG signature, IHDR header and IEND trailer; return (width, height)."""
    if len(data) < 45 or not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        raise RuntimeError("Image data is not a valid PNG (bad signature or header).")
    width, height = struct.unpack(">II", data[16:24])
    if width == 0 or height == 0:
        raise RuntimeError("PNG header reports zero dimensions.")
    if data[-12:-4] != b"\x00\x00\x00\x00IEND":
        raise RuntimeError("PNG is truncated (missing IEND trailer).")
    return width, height


def _request_json(path: str, *, method: str = "GET", payload: dict[str, Any] | None = None) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(COMFYUI_URL + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body.strip() else None  # e.g. POST /free answers 200 with no body
    except urllib.error.HTTPError as exc:
        rejection = _summarize_prompt_rejection(exc) if exc.code == 400 else None
        if rejection:
            raise RuntimeError(f"ComfyUI rejected the workflow before running it: {rejection}") from exc
        raise RuntimeError(f"ComfyUI API request {method} {path} failed: {exc}") from exc
    # OSError and HTTPException cover dropped connections (RemoteDisconnected, ConnectionResetError,
    # IncompleteRead), which urllib does not wrap in URLError; callers treat RuntimeError as transient.
    except (urllib.error.URLError, OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise RuntimeError(f"ComfyUI API request {method} {path} failed: {exc}") from exc


def _summarize_prompt_rejection(error: urllib.error.HTTPError) -> str | None:
    """Turn ComfyUI's validation body ({error, node_errors}) into one readable line per problem."""
    try:
        body = json.loads(error.read().decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    problems: list[str] = []
    for node_id, node_error in (body.get("node_errors") or {}).items():
        if not isinstance(node_error, dict):
            continue
        for item in node_error.get("errors") or []:
            if isinstance(item, dict):
                detail = f": {item['details']}" if item.get("details") else ""
                problems.append(f"node {node_id} ({node_error.get('class_type', '?')}) {item.get('message', 'invalid')}{detail}")
    top = body.get("error")
    if isinstance(top, dict) and (not problems or top.get("type") != "prompt_outputs_failed_validation"):
        extra = top.get("extra_info") if isinstance(top.get("extra_info"), dict) else {}
        where = f"node {extra['node_id']} ({extra.get('class_type')}): " if extra.get("node_id") else ""
        problems.insert(0, f"{where}{top.get('message', 'invalid prompt')}")
    return "; ".join(problems) or None


def _download_image(metadata: dict[str, Any], prompt_id: str) -> Path:
    filename = Path(str(metadata["filename"])).name
    if not filename or filename in {".", ".."}:
        raise RuntimeError("ComfyUI returned an invalid image filename.")
    params = urllib.parse.urlencode({
        "filename": metadata["filename"],
        "subfolder": metadata.get("subfolder", ""),
        "type": metadata.get("type", "output"),
    })
    request = urllib.request.Request(f"{COMFYUI_URL}/view?{params}")
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            image_data = response.read()
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"Could not retrieve ComfyUI image {filename}: {exc}") from exc
    if not image_data:
        raise RuntimeError(f"ComfyUI returned an empty image for {filename}.")
    if filename.lower().endswith(".png"):
        validate_png(image_data)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    destination = OUTPUT_DIR / filename
    if destination.exists():
        destination = OUTPUT_DIR / f"{prompt_id}_{filename}"
    temporary = destination.with_name(destination.name + ".part")
    try:
        temporary.write_bytes(image_data)
        temporary.replace(destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    if not destination.is_file() or destination.stat().st_size != len(image_data):
        raise RuntimeError(f"Saved image verification failed for {destination}.")
    return destination


def _summarize_failures(failures: list[Any]) -> str:
    """Keep node, type and message only; ComfyUI also sends tensors and tracebacks."""
    parts = []
    for message in failures:
        detail = message[1] if len(message) > 1 and isinstance(message[1], dict) else {}
        text = str(detail.get("exception_message", "")).strip().splitlines()
        parts.append(f"node {detail.get('node_id', '?')} ({detail.get('node_type', '?')}) "
                     f"{detail.get('exception_type', 'error')}: {text[0][:300] if text else 'no message'}")
    return "; ".join(parts) or "execution reported status error"


def _api_reachable() -> bool:
    try:
        with urllib.request.urlopen(COMFYUI_URL + "/system_stats", timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _build_comfy_manager() -> ManagedComfyUI:
    reason = None
    try:
        found = launch_command(SETTINGS, os.environ, port=urllib.parse.urlsplit(COMFYUI_URL).port or 8188)
    except LauncherError as exc:
        found, reason = None, str(exc)
    if found is None and reason is None:
        reason = ("launcher is 'none'" if SETTINGS.launcher == "none"
                  else "no ComfyUI installation was detected (set launcher and comfyui_path)")
    command, cwd = found if found else (None, None)
    return ManagedComfyUI(command=command, cwd=cwd, log_path=SETTINGS.log_dir / "comfyui.log",
                          is_reachable=_api_reachable, idle_seconds=IDLE_SHUTDOWN_SECONDS,
                          startup_timeout=STARTUP_TIMEOUT_SECONDS, unavailable_reason=reason,
                          on_state=lambda state: _report(comfyui=state))


comfy = _build_comfy_manager()


def _execute_generation(positive_prompt: str, negative_prompt: str) -> dict[str, Any]:
    workflow = load_workflow()
    roles = workflow_roles(workflow)
    prepared = apply_prompts(workflow, roles, positive_prompt, negative_prompt)
    if SEED_MODE == "random":
        prepared, seeds = randomize_seeds(prepared)
    else:
        seeds = current_seeds(prepared)
    try:
        with comfy.session():  # starts ComfyUI if needed; idle countdown begins when this ends
            result = _submit_and_wait(prepared, roles.output)
    finally:
        if FREE_VRAM_AFTER_GENERATION:
            _free_vram()
    result["seeds"] = seeds
    result["metadata_files"] = _write_sidecars(result, positive_prompt, negative_prompt, roles) \
        if WRITE_METADATA else []
    return result


def _free_vram() -> None:
    """Ask ComfyUI to unload models (POST /free) once no generation of ours is running."""
    if _state_jobs():
        return
    try:
        _request_json("/free", method="POST", payload={"unload_models": True, "free_memory": True})
        logger.info("Asked ComfyUI to unload models and free memory.")
    except RuntimeError as exc:
        logger.warning("Could not free ComfyUI memory: %s", exc)


def _write_sidecars(result: dict[str, Any], positive_prompt: str, negative_prompt: str, roles: Roles) -> list[str]:
    """Write <image>.json next to each saved image so the result can be reproduced; never fails the job."""
    record = {"prompt_id": result.get("prompt_id"), "positive_prompt": positive_prompt,
              "negative_prompt": negative_prompt, "seeds": result.get("seeds"), "workflow": str(WORKFLOW_PATH),
              "prompt_inputs": {"positive": str(roles.positive),
                                "negative": str(roles.negative) if roles.negative else None},
              "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    written = []
    for image in result.get("saved_images", []):
        sidecar = Path(image).with_name(Path(image).name + ".json")
        try:
            sidecar.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            written.append(str(sidecar))
        except OSError as exc:
            logger.warning("Could not write metadata file %s: %s", sidecar, exc)
    return written


def _submit_and_wait(workflow: dict[str, Any], output_node: str | None = None) -> dict[str, Any]:
    control = _current_control()
    if control is not None and control.cancelled.is_set():
        raise GenerationCancelled("The generation was cancelled before it reached ComfyUI.")
    submitted = _request_json("/prompt", method="POST", payload={"prompt": workflow, "client_id": str(uuid.uuid4())})
    prompt_id = submitted.get("prompt_id") if isinstance(submitted, dict) else None
    if not isinstance(prompt_id, str) or not prompt_id:
        raise RuntimeError(f"ComfyUI did not return a prompt_id: {submitted!r}")
    logger.info("Submitted ComfyUI prompt_id=%s", prompt_id)
    with _pending_lock:
        _pending_prompt_ids.add(prompt_id)
    _report(jobs=_state_jobs())
    try:
        if control is not None and control.bind(prompt_id):
            _drop_from_comfyui(prompt_id)  # cancelled while it was being submitted
            raise GenerationCancelled(f"The generation (prompt_id={prompt_id}) was cancelled.")
        return _wait_and_collect(prompt_id, output_node)
    finally:
        with _pending_lock:
            _pending_prompt_ids.discard(prompt_id)
        _report(jobs=_state_jobs())


def _wait_and_collect(prompt_id: str, output_node: str | None = None) -> dict[str, Any]:
    deadline = time.monotonic() + GENERATION_TIMEOUT_SECONDS
    history: dict[str, Any] | None = None
    control = _current_control()

    def pause() -> None:
        if control is None:
            time.sleep(POLL_INTERVAL_SECONDS)
        elif control.cancelled.wait(POLL_INTERVAL_SECONDS):
            raise GenerationCancelled(f"The generation (prompt_id={prompt_id}) was cancelled.")

    while time.monotonic() < deadline:
        try:
            result = _request_json("/history/" + urllib.parse.quote(prompt_id, safe=""))
        except RuntimeError as exc:
            # Transient API failure: keep waiting for this prompt_id; never resubmit.
            logger.warning("History poll for prompt_id=%s failed, retrying: %s", prompt_id, exc)
            pause()
            continue
        history = result.get(prompt_id) if isinstance(result, dict) else None
        if isinstance(history, dict):
            status = history.get("status", {})
            messages = status.get("messages", []) if isinstance(status, dict) else []
            failures = [message for message in messages if isinstance(message, (list, tuple)) and message and message[0] == "execution_error"]
            if failures or (isinstance(status, dict) and status.get("status_str") == "error"):
                raise RuntimeError(f"ComfyUI execution failed for prompt_id={prompt_id}: {_summarize_failures(failures)}")
            if isinstance(status, dict) and status.get("completed"):
                break
        pause()
    else:
        raise TimeoutError(f"ComfyUI prompt_id={prompt_id} did not complete within {GENERATION_TIMEOUT_SECONDS:g} seconds; generation was not cancelled.")
    assert history is not None
    found = collect_output_images(history, output_node)
    images = [image for _, image in found]
    saved = [_download_image(image, prompt_id) for image in images]
    node_ids = list(dict.fromkeys(node_id for node_id, _ in found))
    return {"success": True, "prompt_id": prompt_id, "saved_images": [str(path) for path in saved],
            "save_node_id": node_ids[0], "output_node_ids": node_ids, "image_metadata": images}


@server.tool()
def check_comfyui() -> dict[str, Any]:
    """Check whether the configured local ComfyUI API is reachable; never generates an image.

    It takes no arguments: pass an empty object. Example arguments: {}
    """
    try:
        info = _request_json("/system_stats")
    except Exception as exc:
        logger.warning("ComfyUI health check failed: %s", exc)
        result = {"reachable": False, "url": COMFYUI_URL, "error": str(exc), "autostart": comfy.autostart}
        if comfy.autostart:
            result["message"] = "ComfyUI is not running; generate_image will start it automatically."
        else:
            result["message"] = f"ComfyUI is not running and will not be started: {comfy.unavailable_reason}."
        result["workflow"] = _workflow_report(check_installed=False)
        return result
    return {"reachable": True, "url": COMFYUI_URL, "system_stats": info,
            "workflow": _workflow_report(check_installed=True)}


def _workflow_report(*, check_installed: bool) -> dict[str, Any]:
    """Where the prompts go and, when ComfyUI is up, what it is missing to run the workflow."""
    report: dict[str, Any] = {"path": str(WORKFLOW_PATH)}
    try:
        workflow = load_workflow()
        roles = workflow_roles(workflow)
    except WorkflowError as exc:
        return {**report, "ok": False, "problems": [str(exc)]}
    report.update(positive=str(roles.positive), negative=str(roles.negative) if roles.negative else None,
                  output=roles.output)
    if not check_installed:
        return {**report, "ok": True, "problems": [], "note": "Installed nodes and models are checked when ComfyUI is running."}
    try:
        problems = preflight(workflow, _request_json("/object_info"))
    except RuntimeError as exc:
        return {**report, "ok": None, "problems": [f"Could not read installed nodes from ComfyUI: {exc}"]}
    return {**report, "ok": not problems, "problems": problems}


def _job_finished(key: tuple[str, str], future: Future[dict[str, Any]]) -> None:
    error = future.exception()
    if error is None:
        result = future.result()
        logger.info("Generation finished: prompt_id=%s saved %s", result.get("prompt_id"), result.get("saved_images"))
    elif isinstance(error, GenerationCancelled):
        logger.info("Generation cancelled: %s", error)
    else:
        # Logged here too: when the client stopped waiting, nobody else reports it.
        logger.error("Generation failed: %s", error)
    with _jobs_lock:
        if _jobs.get(key, (None,))[0] is not future:
            return
        if error is not None:
            del _jobs[key]  # failures are never reused; a retry submits again
        else:
            _jobs[key] = (future, time.monotonic())


def _submit_or_join(positive_prompt: str, negative_prompt: str) -> Future[dict[str, Any]]:
    """Return the in-flight or recently finished job for these prompts, or start exactly one."""
    key = (positive_prompt, negative_prompt)
    now = time.monotonic()
    with _jobs_lock:
        for stale in [k for k, (_, done_at) in _jobs.items() if done_at is not None and now - done_at > RESULT_REUSE_SECONDS]:
            del _jobs[stale]
        existing = _jobs.get(key)
        if existing is not None and SEED_MODE == "random" and existing[1] is not None:
            existing = None  # random seeds: same prompt, new image; only a running job is joined
        control = getattr(existing[0], "_andesito_control", None) if existing is not None else None
        if control is not None and control.cancelled.is_set():
            existing = None  # cancelled but not finished yet: joining it would only return the cancellation
        if existing is not None:
            logger.info("Reusing existing generation job for identical prompts.")
            return existing[0]
        control = _JobControl()
        future = executor.submit(_run_job, positive_prompt, negative_prompt, control)
        future._andesito_control = control  # type: ignore[attr-defined]
        _jobs[key] = (future, None)
    future.add_done_callback(lambda done: _job_finished(key, done))
    return future


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"success": False, "error": message}))],
                          is_error=True)


def _success_result(result: dict[str, Any], positive_prompt: str = "") -> CallToolResult:
    content: list[Any] = []
    images = []
    for saved in result["saved_images"]:
        path = Path(saved)
        data = path.read_bytes()  # re-read from disk: proves the saved file is what we return
        width, height = validate_png(data) if path.suffix.lower() == ".png" else (None, None)
        content.append(ImageContent(type="image", data=base64.b64encode(data).decode("ascii"), mime_type="image/png"
                                    if path.suffix.lower() == ".png" else f"image/{path.suffix.lstrip('.').lower()}"))
        images.append({"path": str(path), "bytes": len(data), "width": width, "height": height})
    paths = ", ".join(image["path"] for image in images)
    # Some clients (LM Studio Bionic) never render tool images or local paths in chat;
    # they only render markdown returned by their own attach_file tool.
    metadata = {
        "display_instructions": f"To show the image to the user, call attach_file with path {paths} "
                                "and put the markdown it returns in your reply.",
        **result,
        "images": images,
    }
    # Plain next step first: small local models follow it far better than a field buried in the JSON.
    # Observed in Bionic: without it the model looped while trying to show the image.
    attach = " Then".join(f" call attach_file once with path {image['path']}" for image in images)
    used = f'\nPrompt used: "{positive_prompt}"' if positive_prompt else ""  # lets the user check the model's prompt
    next_step = (f"Image saved: {paths}{used}\nNext step:{attach}, and put the markdown it returns in your reply. "
                 "Do not call generate_image again for this request.")
    content.insert(0, TextContent(type="text", text=next_step))
    content.append(TextContent(type="text", text=json.dumps(metadata, ensure_ascii=False)))
    return CallToolResult(content=content, structured_content=metadata)


@server.tool()
async def generate_image(
    positive_prompt: Annotated[str, Field(description=(
        "What the image shows, in English (image models understand English). Translate the user's request "
        "by meaning, not word by word (for example 'perro salchicha' is 'dachshund', not 'dog sausage'), "
        "and keep every subject and detail the user named. You may add style or lighting words, never "
        "replace what the user asked for."))],
    negative_prompt: Annotated[str, Field(description=(
        "Optional, in English: what the image must not contain, for example 'blurry, low quality'."))] = "",
) -> CallToolResult:
    """Generate one image with the configured ComfyUI workflow (only the two prompt texts change).

    Call it once per image the user asks for; it waits until the image is finished, which can take
    minutes. It returns the saved image path. To show the image, call attach_file once with that path
    and put the markdown it returns in your reply. Do not call generate_image again for the same request.

    Pass the prompts inside an object, never a bare string.
    Example arguments: {"positive_prompt": "a dachshund sleeping on a red sofa, soft morning light", "negative_prompt": "blurry, low quality"}
    """
    if not isinstance(positive_prompt, str) or not positive_prompt.strip():
        return _error_result("positive_prompt must be a non-empty string.")
    if not isinstance(negative_prompt, str):
        return _error_result("negative_prompt must be a string when provided.")
    future = _submit_or_join(positive_prompt, negative_prompt)
    control: _JobControl | None = getattr(future, "_andesito_control", None)
    if control is not None:
        with control.lock:
            control.waiters += 1
    left = False
    try:
        # The wait is shielded: a timeout or a disconnect stops waiting without cancelling the job.
        # Only a client cancel of the last call waiting on it (the user's stop) cancels it, below.
        waiting = asyncio.wrap_future(future)
        # Once nothing awaits it (stop, timeout), its outcome is read here so asyncio does not log it as lost.
        waiting.add_done_callback(lambda done: done.cancelled() or done.exception())
        result = await asyncio.wait_for(asyncio.shield(waiting),
                                        timeout=GENERATION_TIMEOUT_SECONDS + HTTP_TIMEOUT_SECONDS)
        return _success_result(result, positive_prompt)
    except asyncio.CancelledError:
        if control is not None:
            left = True
            if control.leave() == 0 and not future.done() and not _shutting_down.is_set():
                if CANCEL_ON_CLIENT_STOP:
                    # Synchronous awaits are not possible while cancelled; the HTTP calls run on a thread.
                    _in_background(_cancel_job, control, "the client stopped the request")
                else:
                    logger.info("The client stopped the request; the generation continues "
                                "(cancel_on_client_stop is off).")
        raise
    except asyncio.TimeoutError:
        logger.warning("MCP wait ended before generation completed; background job continues.")
        return _error_result("The MCP wait timed out; ComfyUI generation was not cancelled. Calling generate_image "
                             "again with the same prompts returns this same job instead of starting a new one.")
    except GenerationCancelled as exc:
        return _error_result(f"{exc} No image was saved.")
    except Exception as exc:
        logger.error("Image generation failed: %s", exc)
        return _error_result(str(exc))
    finally:
        if control is not None and not left:
            control.leave()


@server.tool()
async def cancel_generation() -> dict[str, Any]:
    """Cancel the image generation that is in progress. Use it only when the user asks to stop or cancel it.

    It takes no arguments: pass an empty object. Example arguments: {}
    """
    with _jobs_lock:
        controls = [getattr(future, "_andesito_control", None) for future, done_at in _jobs.values()
                    if done_at is None and not future.done()]
    controls = [control for control in controls if control is not None and not control.cancelled.is_set()]
    if not controls:
        return {"cancelled": 0, "prompt_ids": [], "message": "No image generation is running."}
    prompt_ids = await asyncio.to_thread(
        lambda: [_cancel_job(control, "cancel_generation was called") for control in controls])
    return {"cancelled": len(controls), "prompt_ids": [prompt_id for prompt_id in prompt_ids if prompt_id],
            "message": "Cancelled. No image will be saved for it."}


class _StdinLines:
    """Line source for stdio_server that reports when the client closes stdin."""

    def __init__(self, on_eof: Any, source: Any = None) -> None:
        self._on_eof = on_eof
        self._source = source or anyio.wrap_file(io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8",
                                                                  errors="replace"))

    def __aiter__(self) -> Any:
        return self._lines()

    async def _lines(self) -> Any:
        async for line in self._source:
            yield line
        self._on_eof()


async def _serve_stdio() -> None:
    """Same as MCPServer.run_stdio_async (mcp==2.3.0), but stdin EOF ends the server at once.

    The SDK otherwise waits for in-flight tool calls (up to the generation timeout) after the
    client disconnects, so the client would have to force-kill the process.
    """
    lowlevel = server._lowlevel_server
    with anyio.CancelScope() as scope:
        def stdin_closed() -> None:
            logger.info("MCP client closed stdin; stopping without waiting for in-flight tool calls.")
            _shutting_down.set()  # the calls cancelled next were not stopped by the user
            scope.cancel()

        async with stdio_server(stdin=_StdinLines(stdin_closed)) as (read_stream, write_stream):
            await lowlevel.run(read_stream, write_stream, lowlevel.create_initialization_options())


def _run_stdio() -> None:
    if hasattr(server, "_lowlevel_server"):
        anyio.run(_serve_stdio)
    else:  # SDK internals changed: standard behaviour (exits once in-flight calls finish)
        logger.warning("MCP SDK layout changed; using server.run(), which waits for in-flight calls on disconnect.")
        server.run(transport="stdio")


def main() -> None:
    """Run over stdio until the client closes stdin, then exit at once.

    The client (e.g. LM Studio Bionic) spawns this process on connect and ends stdin on
    disconnect. Waiting for in-flight generations would block exit until the client
    force-kills us, so we exit immediately instead. ComfyUI is a separate process and
    keeps running any submitted prompt; its image stays in ComfyUI's own output folder.
    """
    _configure_logging()
    logger.info("MCP server starting (pid=%s, python=%s, comfyui=%s, config=%s)", os.getpid(), sys.executable,
                COMFYUI_URL, SETTINGS.config_path if SETTINGS.config_exists else "none")
    if SETTINGS_ERROR:
        logger.error("Invalid configuration (tools will report it): %s", SETTINGS_ERROR)
    global _state
    cleanup(STATE_DIR)
    _state = ServerState(STATE_DIR, pid=os.getpid(), comfyui_url=COMFYUI_URL)
    code = 0
    try:
        _run_stdio()
        logger.info("MCP stdio session ended; shutting down.")
    except KeyboardInterrupt:
        logger.info("Interrupted; shutting down.")
    except BaseException as exc:
        logger.error("MCP server stopped with an error: %r", exc)
        code = 1
    pending = _state_jobs()
    if pending:
        logger.warning("Exiting with ComfyUI prompts still running (not cancelled; output stays in ComfyUI's "
                       "output folder): %s", ", ".join(pending))
    try:
        comfy.shutdown("MCP server exiting")  # only a ComfyUI this server started; never an external one
    except Exception as exc:
        logger.error("Could not stop managed ComfyUI: %r", exc)
    _report(status="exited", exit_code=code)
    logger.info("MCP server exited (pid=%s, code=%s)", os.getpid(), code)
    logging.shutdown()
    # os._exit skips joining executor threads that are waiting on ComfyUI.
    os._exit(code)


if __name__ == "__main__":
    main()
