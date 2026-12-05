"""Load an API-format ComfyUI workflow and find where the prompts go, from the graph alone.

Roles are found by following the sampler's conditioning links upstream, never by node
names, so workflows built with any custom node pack work without code changes. When the
graph is ambiguous, detection stops and names the override to use instead of guessing.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OVERRIDE_VARIABLE = "COMFYUI_WORKFLOW_NODES"
_ROLE_KEYS = ("positive", "negative", "output")


class WorkflowError(ValueError):
    """The workflow cannot be used as configured."""


@dataclass(frozen=True)
class PromptInput:
    """The node input that receives a prompt text."""
    node_id: str
    input_name: str

    def __str__(self) -> str:
        return f"{self.node_id}.{self.input_name}"


@dataclass(frozen=True)
class Roles:
    positive: PromptInput
    negative: PromptInput | None
    output: str | None = None  # None: collect images from every saving node


def validate_api_workflow(workflow: Any) -> dict[str, Any]:
    if isinstance(workflow, dict) and isinstance(workflow.get("nodes"), list):
        raise WorkflowError("This is a ComfyUI UI workflow, not the API format. In ComfyUI, open the workflow "
                            "and use Workflow > Export (API), then use that file.")
    if not isinstance(workflow, dict) or not workflow:
        raise WorkflowError("Workflow must be a non-empty ComfyUI API prompt object.")
    for node_id, node in workflow.items():
        if not isinstance(node, dict) or not isinstance(node.get("class_type"), str) \
                or not isinstance(node.get("inputs"), dict):
            raise WorkflowError(f"Node {node_id!r} is not in ComfyUI API format (expected class_type and inputs).")
    return workflow


def load_workflow(path: Path) -> dict[str, Any]:
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise WorkflowError(f"Cannot read workflow {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"Workflow {path} is not valid JSON: {exc}") from exc
    return validate_api_workflow(data)


def parse_node_overrides(text: str) -> dict[str, str]:
    """Parse 'positive=11,negative=12.text,output=16' (negative=none forces no negative prompt)."""
    overrides: dict[str, str] = {}
    for part in filter(None, (piece.strip() for piece in (text or "").split(","))):
        key, sep, value = (item.strip() for item in part.partition("="))
        if not sep or not value or key not in _ROLE_KEYS or key in overrides:
            raise WorkflowError(f"Invalid {OVERRIDE_VARIABLE} entry {part!r}: use role=node_id[.input] with roles "
                                f"{', '.join(_ROLE_KEYS)}, each at most once (example: positive=11,negative=12).")
        overrides[key] = value
    return overrides


def detect_roles(workflow: dict[str, Any], overrides: dict[str, str] | None = None) -> Roles:
    validate_api_workflow(workflow)
    overrides = overrides or {}
    output = overrides.get("output")
    if output is not None and output not in workflow:
        raise WorkflowError(f"{OVERRIDE_VARIABLE} output={output}: node {output} is not in the workflow.")

    if "positive" in overrides:
        positive = _override_input(workflow, "positive", overrides["positive"])
    else:
        starts = _links_named(workflow, "positive") or _links_named(workflow, "conditioning")
        positive = _single("positive", _upstream_prompt_inputs(workflow, starts))

    if "negative" in overrides:
        value = overrides["negative"]
        negative = None if value.lower() == "none" else _override_input(workflow, "negative", value)
    else:
        candidates = _upstream_prompt_inputs(workflow, _links_named(workflow, "negative")) - {positive}
        negative = _single("negative", candidates) if candidates else None
    if negative == positive:
        raise WorkflowError(f"Positive and negative prompts both resolve to {positive}; set {OVERRIDE_VARIABLE}.")
    return Roles(positive=positive, negative=negative, output=output)


def apply_prompts(workflow: dict[str, Any], roles: Roles, positive_prompt: str, negative_prompt: str = "") -> dict[str, Any]:
    """Return a copy with only the prompt texts replaced; the given workflow is left untouched."""
    if not isinstance(positive_prompt, str) or not positive_prompt.strip():
        raise ValueError("positive_prompt must be a non-empty string.")
    if not isinstance(negative_prompt, str):
        raise ValueError("negative_prompt must be a string when provided.")
    if roles.negative is None and negative_prompt.strip():
        raise ValueError("This workflow has no negative prompt node; call again with an empty negative_prompt.")
    result = copy.deepcopy(workflow)
    result[roles.positive.node_id]["inputs"][roles.positive.input_name] = positive_prompt
    if roles.negative is not None:
        result[roles.negative.node_id]["inputs"][roles.negative.input_name] = negative_prompt
    return result


def _is_link(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and isinstance(value[0], (str, int)) and isinstance(value[1], int)


def _links_named(workflow: dict[str, Any], name: str) -> list[str]:
    return [str(node["inputs"][name][0]) for node in workflow.values() if _is_link(node["inputs"].get(name))]


def _single_string_input(node: Any) -> str | None:
    if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
        return None
    names = [name for name, value in node["inputs"].items() if isinstance(value, str)]
    return names[0] if len(names) == 1 else None


def _upstream_prompt_inputs(workflow: dict[str, Any], starts: list[str]) -> set[PromptInput]:
    """Text inputs reachable upstream of the given nodes, stopping at the first text node on each path."""
    found: set[PromptInput] = set()
    seen: set[str] = set()
    stack = list(starts)
    while stack:
        node_id = stack.pop()
        if node_id in seen or node_id not in workflow:
            continue
        seen.add(node_id)
        inputs = workflow[node_id]["inputs"]
        text = inputs.get("text")
        if isinstance(text, str):
            found.add(PromptInput(node_id, "text"))
            continue
        if _is_link(text):
            source = str(text[0])
            name = _single_string_input(workflow.get(source))
            if name is not None:
                found.add(PromptInput(source, name))
                continue
        stack.extend(str(value[0]) for value in inputs.values() if _is_link(value))
    return found


def _single(role: str, candidates: set[PromptInput]) -> PromptInput:
    if len(candidates) == 1:
        return next(iter(candidates))
    if not candidates:
        raise WorkflowError(f"Could not find the {role} prompt node in the workflow. Set "
                            f"{OVERRIDE_VARIABLE}={role}=<node id> (the node whose text input holds the prompt).")
    listed = ", ".join(sorted(str(candidate) for candidate in candidates))
    raise WorkflowError(f"Several nodes could hold the {role} prompt ({listed}). Choose one with "
                        f"{OVERRIDE_VARIABLE}={role}=<node id>.")


def _override_input(workflow: dict[str, Any], role: str, value: str) -> PromptInput:
    node_id, _, input_name = value.partition(".")
    input_name = input_name or "text"
    node = workflow.get(node_id)
    if node is None:
        raise WorkflowError(f"{OVERRIDE_VARIABLE} {role}={value}: node {node_id} is not in the workflow.")
    if not isinstance(node["inputs"].get(input_name), str):
        raise WorkflowError(f"{OVERRIDE_VARIABLE} {role}={value}: node {node_id} ({node['class_type']}) has no "
                            f"text input named {input_name!r}.")
    return PromptInput(node_id, input_name)
