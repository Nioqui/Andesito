import json
import tempfile
import unittest
from pathlib import Path

from comfyui_mcp.workflow import (PromptInput, WorkflowError, apply_prompts, detect_roles, load_workflow,
                                  parse_node_overrides)

ROOT = Path(__file__).resolve().parents[1]


def sd_workflow():
    """Minimal text-to-image graph with the same ids as the project workflow."""
    return {
        "9": {"class_type": "CLIPLoader", "inputs": {"clip_name": "clip.safetensors"}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "pos", "clip": ["9", 0]}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": "neg", "clip": ["9", 0]}},
        "14": {"class_type": "KSampler", "inputs": {"seed": 1, "positive": ["11", 0], "negative": ["12", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0]}},
    }


class RoleDetectionTests(unittest.TestCase):
    def test_project_workflow_resolves_to_nodes_11_and_12(self):
        workflow = load_workflow(ROOT / "ComfyUI-Workflows-API.json")
        roles = detect_roles(workflow)
        self.assertEqual(roles.positive, PromptInput("11", "text"))
        self.assertEqual(roles.negative, PromptInput("12", "text"))

    def test_follows_conditioning_through_custom_nodes(self):
        workflow = sd_workflow()
        workflow["20"] = {"class_type": "MyPack.ControlNetApply",
                          "inputs": {"conditioning": ["11", 0], "strength": 0.8, "image": ["21", 0]}}
        workflow["21"] = {"class_type": "LoadImage", "inputs": {"image": "pose.png"}}
        workflow["14"]["inputs"]["positive"] = ["20", 0]
        roles = detect_roles(workflow)
        self.assertEqual(roles.positive, PromptInput("11", "text"))

    def test_text_fed_by_a_primitive_node_patches_the_primitive(self):
        workflow = sd_workflow()
        workflow["30"] = {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a castle"}}
        workflow["11"]["inputs"]["text"] = ["30", 0]
        roles = detect_roles(workflow)
        self.assertEqual(roles.positive, PromptInput("30", "value"))

    def test_negative_derived_from_positive_means_no_negative_node(self):
        workflow = sd_workflow()
        del workflow["12"]
        workflow["13"] = {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["11", 0]}}
        workflow["14"]["inputs"]["negative"] = ["13", 0]
        roles = detect_roles(workflow)
        self.assertEqual(roles.positive, PromptInput("11", "text"))
        self.assertIsNone(roles.negative)

    def test_guider_with_conditioning_input_is_used_when_no_positive_link_exists(self):
        workflow = {
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "pos", "clip": ["1", 0]}},
            "22": {"class_type": "BasicGuider", "inputs": {"model": ["2", 0], "conditioning": ["6", 0]}},
            "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}},
        }
        roles = detect_roles(workflow)
        self.assertEqual(roles.positive, PromptInput("6", "text"))
        self.assertIsNone(roles.negative)

    def test_two_text_nodes_combined_is_ambiguous_and_names_the_override(self):
        workflow = sd_workflow()
        workflow["17"] = {"class_type": "CLIPTextEncode", "inputs": {"text": "style", "clip": ["9", 0]}}
        workflow["18"] = {"class_type": "ConditioningCombine",
                          "inputs": {"conditioning_1": ["11", 0], "conditioning_2": ["17", 0]}}
        workflow["14"]["inputs"]["positive"] = ["18", 0]
        with self.assertRaises(WorkflowError) as caught:
            detect_roles(workflow)
        message = str(caught.exception)
        self.assertIn("11", message)
        self.assertIn("17", message)
        self.assertIn("COMFYUI_WORKFLOW_NODES", message)

    def test_no_prompt_node_found_names_the_override(self):
        workflow = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
                    "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}}}
        with self.assertRaises(WorkflowError) as caught:
            detect_roles(workflow)
        self.assertIn("COMFYUI_WORKFLOW_NODES=positive=", str(caught.exception))

    def test_overrides_win_over_detection(self):
        workflow = sd_workflow()
        roles = detect_roles(workflow, parse_node_overrides("positive=12, negative=11.text, output=16"))
        self.assertEqual(roles.positive, PromptInput("12", "text"))
        self.assertEqual(roles.negative, PromptInput("11", "text"))
        self.assertEqual(roles.output, "16")

    def test_override_to_missing_node_or_non_text_input_fails(self):
        with self.assertRaises(WorkflowError):
            detect_roles(sd_workflow(), parse_node_overrides("positive=99"))
        with self.assertRaises(WorkflowError):
            detect_roles(sd_workflow(), parse_node_overrides("positive=14.seed"))

    def test_malformed_override_text_fails(self):
        for text in ("positive", "colour=11", "positive=", "positive=11,positive=12"):
            with self.subTest(text=text), self.assertRaises(WorkflowError):
                parse_node_overrides(text)


class ApplyPromptsTests(unittest.TestCase):
    def test_changes_only_prompt_texts_and_never_the_original(self):
        workflow = sd_workflow()
        result = apply_prompts(workflow, detect_roles(workflow), "new pos", "new neg")
        self.assertEqual(result["11"]["inputs"]["text"], "new pos")
        self.assertEqual(result["12"]["inputs"]["text"], "new neg")
        self.assertEqual({k: v for k, v in result.items() if k not in {"11", "12"}},
                         {k: v for k, v in workflow.items() if k not in {"11", "12"}})
        self.assertEqual(workflow["11"]["inputs"]["text"], "pos")

    def test_workflow_without_negative_rejects_a_negative_prompt(self):
        workflow = sd_workflow()
        del workflow["12"]
        workflow["14"]["inputs"]["negative"] = ["11", 0]
        roles = detect_roles(workflow)
        self.assertIsNone(roles.negative)
        self.assertEqual(apply_prompts(workflow, roles, "pos", "")["11"]["inputs"]["text"], "pos")
        with self.assertRaises(ValueError) as caught:
            apply_prompts(workflow, roles, "pos", "ugly")
        self.assertIn("no negative prompt", str(caught.exception))


class LoadWorkflowTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wf.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return load_workflow(path)

    def test_ui_format_is_rejected_with_export_guidance(self):
        with self.assertRaises(WorkflowError) as caught:
            self.load({"last_node_id": 9, "nodes": [{"id": 1}], "links": []})
        self.assertIn("Export (API)", str(caught.exception))

    def test_missing_file_and_bad_json_fail_clearly(self):
        with self.assertRaises(WorkflowError) as caught:
            load_workflow(Path("does-not-exist.json"))
        self.assertIn("does-not-exist.json", str(caught.exception))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(WorkflowError):
                load_workflow(path)


if __name__ == "__main__":
    unittest.main()
