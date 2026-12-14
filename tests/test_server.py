import asyncio
import base64
import contextlib
import gc
import json
import re
import struct
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

from andesito import server


class StubComfy:
    """Replaces the process manager so unit tests never probe or launch a real ComfyUI."""

    autostart = True

    def __init__(self):
        self.sessions = 0
        self.shutdowns = []

    @contextlib.contextmanager
    def session(self):
        self.sessions += 1
        yield

    def shutdown(self, reason):
        self.shutdowns.append(reason)


_metadata_patch = mock.patch.object(server, "WRITE_METADATA", False)


def setUpModule():
    global _comfy_patch, _state_patch, _state_dir
    _comfy_patch = mock.patch.object(server, "comfy", StubComfy())
    _comfy_patch.start()
    # Never write state files into the real user home while testing.
    _state_dir = tempfile.TemporaryDirectory()
    _state_patch = mock.patch.object(server, "STATE_DIR", Path(_state_dir.name))
    _state_patch.start()
    # Sidecars would land next to fake image paths in the working directory; tests that need them opt in.
    _metadata_patch.start()


def tearDownModule():
    _comfy_patch.stop()
    _state_patch.stop()
    _metadata_patch.stop()
    _state_dir.cleanup()


def run_tool(*args):
    return asyncio.run(server.generate_image(*args))


def make_png(width=2, height=3):
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = {
            "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "old positive", "clip": ["9", 0]}},
            "12": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative", "clip": ["9", 0]}},
            "14": {"class_type": "KSampler", "inputs": {"seed": 42, "steps": 20, "positive": ["11", 0], "negative": ["12", 0]}},
            "16": {"class_type": "SaveImageAdvanced", "inputs": {"filename_prefix": "ComfyUI", "images": ["15", 0]}},
        }

    def test_prompt_copy_changes_only_text_inputs(self):
        result = server.prepare_workflow(self.workflow, "new positive", "new negative")
        self.assertEqual(result["11"]["inputs"]["text"], "new positive")
        self.assertEqual(result["12"]["inputs"]["text"], "new negative")
        self.assertEqual(result["14"], self.workflow["14"])
        self.assertEqual(result["16"], self.workflow["16"])
        self.assertEqual(self.workflow["11"]["inputs"]["text"], "old positive")

    def test_rejects_non_api_workflow(self):
        with self.assertRaises(server.WorkflowError):
            server.prepare_workflow({"nodes": []}, "positive", "")

    def test_uses_the_configured_workflow_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mine.json"
            path.write_text(json.dumps(self.workflow), encoding="utf-8")
            with mock.patch.object(server, "WORKFLOW_PATH", path):
                self.assertEqual(server.load_workflow(), self.workflow)

    def test_missing_workflow_setting_explains_how_to_configure_it(self):
        with mock.patch.object(server, "WORKFLOW_PATH", None):
            with self.assertRaises(server.WorkflowError) as caught:
                server.load_workflow()
        self.assertIn("andesito init", str(caught.exception))
        self.assertIn("ANDESITO_WORKFLOW", str(caught.exception))

    def test_invalid_config_file_is_reported_by_the_tools(self):
        with mock.patch.object(server, "SETTINGS_ERROR", "config.json: unknown setting(s) launchr"):
            with self.assertRaises(server.WorkflowError) as caught:
                server.load_workflow()
        self.assertIn("launchr", str(caught.exception))

    def test_server_settings_come_from_the_config_module(self):
        self.assertEqual(server.OUTPUT_DIR, server.SETTINGS.output_dir)
        self.assertEqual(server.LOG_PATH, server.SETTINGS.log_dir / "server.log")
        self.assertEqual(server.COMFYUI_URL, server.SETTINGS.comfyui_url)

    def test_node_overrides_are_applied(self):
        with mock.patch.object(server, "WORKFLOW_NODES", "positive=12,negative=11"):
            result = server.prepare_workflow(self.workflow, "new positive", "new negative")
        self.assertEqual(result["12"]["inputs"]["text"], "new positive")
        self.assertEqual(result["11"]["inputs"]["text"], "new negative")

    def test_extracts_images_from_actual_save_node(self):
        history = {"outputs": {"16": {"images": [{"filename": "result.png", "subfolder": "", "type": "output"}]}}}
        self.assertEqual(server.collect_output_images(history), [("16", history["outputs"]["16"]["images"][0])])

    def test_collects_saved_images_from_any_custom_save_node_but_not_previews(self):
        saved = {"filename": "a.png", "type": "output"}
        untyped = {"filename": "b.png"}
        history = {"outputs": {"40": {"images": [{"filename": "p.png", "type": "temp"}]},
                               "41": {"images": [saved]}, "42": {"images": [untyped]}, "43": {"text": ["x"]}}}
        self.assertEqual(server.collect_output_images(history), [("41", saved), ("42", untyped)])

    def test_output_override_limits_collection_to_that_node(self):
        history = {"outputs": {"41": {"images": [{"filename": "a.png"}]}, "42": {"images": [{"filename": "b.png"}]}}}
        self.assertEqual(server.collect_output_images(history, "42"), [("42", {"filename": "b.png"})])
        with self.assertRaises(RuntimeError) as caught:
            server.collect_output_images(history, "99")
        self.assertIn("node 99", str(caught.exception))

    def test_only_previews_is_a_clear_error(self):
        history = {"outputs": {"40": {"images": [{"filename": "p.png", "type": "temp"}]}}}
        with self.assertRaises(RuntimeError) as caught:
            server.collect_output_images(history)
        self.assertIn("no saved images", str(caught.exception))


class PngValidationTests(unittest.TestCase):
    def test_accepts_complete_png_and_reports_size(self):
        self.assertEqual(server.validate_png(make_png(4, 5)), (4, 5))

    def test_rejects_truncated_png(self):
        with self.assertRaises(RuntimeError):
            server.validate_png(make_png()[:-12])

    def test_rejects_non_png(self):
        with self.assertRaises(RuntimeError):
            server.validate_png(b"GIF89a" + b"\x00" * 40)


class GenerateImageToolTests(unittest.TestCase):
    def setUp(self):
        server._jobs.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.png = make_png(4, 5)
        self.path = Path(self.tmp.name) / "result.png"
        self.path.write_bytes(self.png)

    def fake_result(self):
        return {"success": True, "prompt_id": "pid-1", "saved_images": [str(self.path)],
                "save_node_id": "16", "image_metadata": [{"filename": "result.png"}]}

    def test_returns_image_content_path_and_metadata(self):
        with mock.patch.object(server, "_execute_generation", return_value=self.fake_result()):
            result = run_tool("a fox", "blurry")
        self.assertFalse(result.is_error)
        image = [block for block in result.content if block.type == "image"]
        self.assertEqual(len(image), 1)
        self.assertEqual(image[0].mime_type, "image/png")
        self.assertEqual(base64.b64decode(image[0].data), self.png)
        text = json.loads([block for block in result.content if block.type == "text"][-1].text)
        self.assertEqual(text["prompt_id"], "pid-1")
        self.assertEqual(text["saved_images"], [str(self.path)])
        self.assertEqual(result.structured_content["prompt_id"], "pid-1")

    def test_result_tells_client_how_to_display_saved_image(self):
        with mock.patch.object(server, "_execute_generation", return_value=self.fake_result()):
            result = run_tool("a fox", "blurry")
        text = json.loads([block for block in result.content if block.type == "text"][-1].text)
        self.assertIn("attach_file", text["display_instructions"])
        self.assertIn(str(self.path), text["display_instructions"])

    def test_result_starts_with_a_short_plain_next_step(self):
        # Small local models follow a short plain instruction at the top better than a field buried in JSON.
        with mock.patch.object(server, "_execute_generation", return_value=self.fake_result()):
            result = run_tool("a fox", "blurry")
        first = result.content[0]
        self.assertEqual(first.type, "text")
        self.assertTrue(first.text.startswith(f"Image saved: {self.path}"), first.text)
        self.assertIn(f"call attach_file once with path {self.path}", first.text)
        self.assertIn("Do not call generate_image again", first.text)
        with self.assertRaises(json.JSONDecodeError):
            json.loads(first.text)

    def test_prompt_parameters_ask_for_a_faithful_english_prompt(self):
        tools = asyncio.run(server.server.list_tools())
        schema = next(tool for tool in tools if tool.name == "generate_image").input_schema["properties"]
        positive = schema["positive_prompt"]["description"]
        self.assertIn("English", positive)
        self.assertIn("dachshund", positive)  # translate the meaning, not word by word
        self.assertIn("every subject", positive)
        self.assertIn("description", schema["negative_prompt"])

    def test_every_tool_description_ends_with_example_arguments_that_fit_its_schema(self):
        tools = asyncio.run(server.server.list_tools())
        for tool in tools:
            with self.subTest(tool=tool.name):
                match = re.search(r"Example arguments: (\{.*\})$", tool.description.strip())
                self.assertIsNotNone(match, f"{tool.name} has no example arguments")
                example = json.loads(match.group(1))
                self.assertIsInstance(example, dict)
                properties = tool.input_schema.get("properties", {})
                for key in example:
                    self.assertIn(key, properties, f"{tool.name} example has unknown key {key}")
                for key in tool.input_schema.get("required", []):
                    self.assertIn(key, example, f"{tool.name} example misses required key {key}")

    def test_next_step_shows_the_prompt_that_was_used(self):
        with mock.patch.object(server, "_execute_generation", return_value=self.fake_result()):
            result = run_tool("a red fox", "blurry")
        self.assertIn('Prompt used: "a red fox"', result.content[0].text)

    def test_tool_description_names_the_next_step_without_contradicting_it(self):
        description = server.generate_image.__doc__
        self.assertIn("attach_file", description)
        self.assertIn("Do not call generate_image again", description)
        self.assertNotIn("No further tool calls are needed", description)

    def test_failure_is_error_result_without_image(self):
        with mock.patch.object(server, "_execute_generation", side_effect=RuntimeError("boom")):
            result = run_tool("a fox", "")
        self.assertTrue(result.is_error)
        self.assertIn("boom", result.content[0].text)
        self.assertEqual([block.type for block in result.content], ["text"])

    def test_rejects_empty_positive_prompt_without_submitting(self):
        with mock.patch.object(server, "_execute_generation") as execute:
            result = run_tool("   ", "")
        self.assertTrue(result.is_error)
        execute.assert_not_called()

    def test_concurrent_identical_requests_share_one_generation(self):
        release = threading.Event()
        calls = []

        def slow(positive, negative):
            calls.append((positive, negative))
            release.wait(5)
            return self.fake_result()

        with mock.patch.object(server, "_execute_generation", side_effect=slow):
            results = []
            threads = [threading.Thread(target=lambda: results.append(run_tool("a fox", "x"))) for _ in range(2)]
            for thread in threads:
                thread.start()
            time.sleep(0.2)
            release.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual([r.is_error for r in results], [False, False])

    def test_retry_after_completion_reuses_result_instead_of_regenerating(self):
        with mock.patch.object(server, "_execute_generation", return_value=self.fake_result()) as execute:
            run_tool("a fox", "x")
            run_tool("a fox", "x")
        self.assertEqual(execute.call_count, 1)

    def test_failed_generation_is_not_reused(self):
        with mock.patch.object(server, "_execute_generation", side_effect=[RuntimeError("boom"), self.fake_result()]) as execute:
            self.assertTrue(run_tool("a fox", "x").is_error)
            self.assertFalse(run_tool("a fox", "x").is_error)
        self.assertEqual(execute.call_count, 2)

    def test_cancelled_wait_leaves_generation_running_and_reusable(self):
        release = threading.Event()

        def slow(positive, negative):
            release.wait(5)
            return self.fake_result()

        async def cancel_wait():
            task = asyncio.ensure_future(server.generate_image("a fox", "x"))
            await asyncio.sleep(0.2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with mock.patch.object(server, "_execute_generation", side_effect=slow) as execute:
            asyncio.run(cancel_wait())
            job = server._jobs[("a fox", "x")][0]
            self.assertFalse(job.cancelled())
            release.set()
            self.assertFalse(run_tool("a fox", "x").is_error)
        self.assertEqual(execute.call_count, 1)

    def test_different_prompts_generate_separately(self):
        with mock.patch.object(server, "_execute_generation", return_value=self.fake_result()) as execute:
            run_tool("a fox", "x")
            run_tool("a wolf", "x")
        self.assertEqual(execute.call_count, 2)


class LoggingTests(unittest.TestCase):
    def test_logs_go_to_file_and_only_errors_to_stderr(self):
        import logging
        root = logging.getLogger()
        saved = root.handlers[:], root.level
        self.addCleanup(lambda: (setattr(root, "handlers", saved[0]), root.setLevel(saved[1])))
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "logs" / "server.log"
            with mock.patch.object(server, "LOG_PATH", log_path):
                server._configure_logging()
                logging.getLogger("andesito").info("hello file")
                for handler in root.handlers:
                    handler.flush()
                self.assertIn("hello file", log_path.read_text(encoding="utf-8"))
                streams = [h for h in root.handlers if type(h) is logging.StreamHandler]
                self.assertEqual([h.level for h in streams], [logging.ERROR])
                for handler in root.handlers:
                    handler.close()


class ComfyProcessIntegrationTests(unittest.TestCase):
    workflow = {
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "14": {"class_type": "KSampler", "inputs": {"positive": ["11", 0], "negative": ["12", 0]}},
        "16": {"class_type": "SaveImageAdvanced", "inputs": {}},
    }

    def test_generation_runs_inside_a_comfyui_session(self):
        stub = StubComfy()
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "r.png"}]}}}}
        calls = []

        def fake_request(path, **kwargs):
            calls.append(stub.sessions)
            return {"prompt_id": "pid"} if path == "/prompt" else done

        with mock.patch.object(server, "comfy", stub), \
                mock.patch.object(server, "load_workflow", return_value=self.workflow), \
                mock.patch.object(server, "_request_json", side_effect=fake_request), \
                mock.patch.object(server, "_download_image", return_value=Path("outputs/r.png")):
            server._execute_generation("p", "n")
        self.assertEqual(stub.sessions, 1)
        self.assertTrue(calls and all(count == 1 for count in calls))

    def test_output_override_reaches_result_collection(self):
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "a.png"}]},
                                    "17": {"images": [{"filename": "b.png"}]}}}}
        with mock.patch.object(server, "comfy", StubComfy()), \
                mock.patch.object(server, "WORKFLOW_NODES", "output=16"), \
                mock.patch.object(server, "load_workflow", return_value=self.workflow), \
                mock.patch.object(server, "_request_json",
                                  side_effect=lambda path, **kw: {"prompt_id": "pid"} if path == "/prompt" else done), \
                mock.patch.object(server, "_download_image", side_effect=lambda image, pid: Path(image["filename"])):
            result = server._execute_generation("p", "n")
        self.assertEqual(result["image_metadata"], [{"filename": "a.png"}])
        self.assertEqual((result["save_node_id"], result["output_node_ids"]), ("16", ["16"]))

    def test_check_reports_autostart_when_comfyui_is_down(self):
        with mock.patch.object(server, "_request_json", side_effect=RuntimeError("connection refused")):
            result = server.check_comfyui()
        self.assertFalse(result["reachable"])
        self.assertTrue(result["autostart"])
        self.assertIn("generate_image will start it", result["message"])

    def test_check_reports_workflow_roles_and_preflight_problems(self):
        info = {"CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}}, "output_node": False},
                "KSampler": {"input": {"required": {}}, "output_node": False},
                "SaveImageAdvanced": {"input": {"required": {}}, "output_node": True}}
        workflow = dict(self.workflow, **{"10": {"class_type": "VAELoader", "inputs": {"vae_name": "x"}}})
        replies = {"/system_stats": {"system": {}}, "/object_info": info}
        with mock.patch.object(server, "load_workflow", return_value=workflow), \
                mock.patch.object(server, "_request_json", side_effect=lambda path, **kw: replies[path]):
            result = server.check_comfyui()
        self.assertTrue(result["reachable"])
        report = result["workflow"]
        self.assertFalse(report["ok"])
        self.assertEqual((report["positive"], report["negative"]), ("11.text", "12.text"))
        self.assertIn("VAELoader", report["problems"][0])

    def test_check_reports_role_problems_even_when_comfyui_is_down(self):
        broken = {"1": {"class_type": "SaveImage", "inputs": {}}}
        with mock.patch.object(server, "load_workflow", return_value=broken), \
                mock.patch.object(server, "_request_json", side_effect=RuntimeError("down")):
            result = server.check_comfyui()
        self.assertFalse(result["reachable"])
        self.assertFalse(result["workflow"]["ok"])
        self.assertIn("positive prompt", result["workflow"]["problems"][0])

    def test_check_never_starts_comfyui(self):
        stub = StubComfy()
        with mock.patch.object(server, "comfy", stub), \
                mock.patch.object(server, "_request_json", side_effect=RuntimeError("down")):
            server.check_comfyui()
        self.assertEqual(stub.sessions, 0)

    def test_main_stops_managed_comfyui_on_exit(self):
        stub = StubComfy()
        with mock.patch.object(server, "comfy", stub), mock.patch.object(server, "_configure_logging"), \
                mock.patch.object(server, "_run_stdio"), \
                mock.patch.object(server.os, "_exit", side_effect=SystemExit), self.assertRaises(SystemExit):
            server.main()
        self.assertEqual(len(stub.shutdowns), 1)


class LifecycleTests(unittest.TestCase):
    def test_prompt_id_is_pending_only_while_waiting(self):
        workflow = {
            "11": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "14": {"class_type": "KSampler", "inputs": {"positive": ["11", 0], "negative": ["12", 0]}},
            "16": {"class_type": "SaveImageAdvanced", "inputs": {}},
        }
        seen_during_wait = []
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "r.png"}]}}}}

        def fake_request(path, **kwargs):
            if path == "/prompt":
                return {"prompt_id": "pid"}
            seen_during_wait.append(set(server._pending_prompt_ids))
            return done

        with mock.patch.object(server, "load_workflow", return_value=workflow), \
                mock.patch.object(server, "_request_json", side_effect=fake_request), \
                mock.patch.object(server, "_download_image", return_value=Path("outputs/r.png")):
            server._execute_generation("p", "n")
        self.assertEqual(seen_during_wait, [{"pid"}])
        self.assertEqual(server._pending_prompt_ids, set())

    def test_main_exits_zero_after_stdio_closes_even_with_pending_work(self):
        server._pending_prompt_ids.add("still-running")
        self.addCleanup(server._pending_prompt_ids.clear)
        with mock.patch.object(server, "_configure_logging"), \
                mock.patch.object(server, "_run_stdio") as run, \
                mock.patch.object(server.os, "_exit", side_effect=SystemExit) as exit_, \
                self.assertLogs("andesito", level="INFO") as logs, self.assertRaises(SystemExit):
            server.main()
        run.assert_called_once_with()
        exit_.assert_called_once_with(0)
        self.assertTrue(any("still-running" in line for line in logs.output))

    def test_stdin_lines_yield_all_lines_then_report_eof_once(self):
        import io
        import anyio
        eof_calls = []

        async def collect():
            source = anyio.wrap_file(io.StringIO('{"a":1}\n{"b":2}\n'))
            return [line async for line in server._StdinLines(lambda: eof_calls.append(1), source)]

        self.assertEqual(asyncio.run(collect()), ['{"a":1}\n', '{"b":2}\n'])
        self.assertEqual(eof_calls, [1])

    def test_main_exits_one_and_logs_on_startup_failure(self):
        with mock.patch.object(server, "_configure_logging"), \
                mock.patch.object(server, "_run_stdio", side_effect=OSError("stdio unavailable")), \
                mock.patch.object(server.os, "_exit", side_effect=SystemExit) as exit_, \
                self.assertLogs("andesito", level="ERROR") as logs, self.assertRaises(SystemExit):
            server.main()
        exit_.assert_called_once_with(1)
        self.assertTrue(any("stdio unavailable" in line for line in logs.output))


class PollingTests(unittest.TestCase):
    def test_execution_error_is_summarized_without_tensor_dump(self):
        workflow = {
            "11": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "14": {"class_type": "KSampler", "inputs": {"positive": ["11", 0], "negative": ["12", 0]}},
            "16": {"class_type": "SaveImageAdvanced", "inputs": {}},
        }
        error = {"node_id": "15", "node_type": "VAEDecode", "exception_type": "torch.AcceleratorError",
                 "exception_message": "CUDA error: unspecified launch failure",
                 "current_inputs": {"samples": ["tensor(" + "1.0, " * 5000 + ")"]}, "traceback": ["x" * 5000]}
        failed = {"pid": {"status": {"completed": False, "status_str": "error",
                                     "messages": [["execution_error", error]]}, "outputs": {}}}
        responses = [{"prompt_id": "pid"}, failed]
        with mock.patch.object(server, "load_workflow", return_value=workflow), \
                mock.patch.object(server, "_request_json", side_effect=lambda path, **kw: responses.pop(0)):
            with self.assertRaises(RuntimeError) as caught:
                server._execute_generation("p", "n")
        message = str(caught.exception)
        self.assertIn("pid", message)
        self.assertIn("VAEDecode", message)
        self.assertIn("node 15", message)
        self.assertIn("CUDA error: unspecified launch failure", message)
        self.assertNotIn("tensor(", message)
        self.assertLess(len(message), 600)

    def test_transient_history_error_does_not_abort_wait(self):
        workflow = {
            "11": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
            "14": {"class_type": "KSampler", "inputs": {"positive": ["11", 0], "negative": ["12", 0]}},
            "16": {"class_type": "SaveImageAdvanced", "inputs": {}},
        }
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "r.png", "subfolder": "", "type": "output"}]}}}}
        responses = [{"prompt_id": "pid"}, RuntimeError("connection reset"), done]

        def fake_request(path, **kwargs):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with mock.patch.object(server, "load_workflow", return_value=workflow), \
                mock.patch.object(server, "_request_json", side_effect=fake_request) as request, \
                mock.patch.object(server, "_download_image", return_value=Path("outputs/r.png")), \
                mock.patch.object(server, "POLL_INTERVAL_SECONDS", 0):
            result = server._execute_generation("p", "n")
        self.assertEqual(result["prompt_id"], "pid")
        self.assertEqual(sum(1 for call in request.call_args_list if call.args[0] == "/prompt"), 1)


class EmptyResponseTests(unittest.TestCase):
    def test_empty_200_body_is_success_not_an_error(self):
        # ComfyUI's POST /free answers 200 with no body (verified live and in its server.py).
        response = contextlib.nullcontext(mock.Mock(read=lambda: b""))
        with mock.patch("urllib.request.urlopen", return_value=response):
            self.assertIsNone(server._request_json("/free", method="POST", payload={"unload_models": True}))


class PromptRejectionTests(unittest.TestCase):
    """ComfyUI answers HTTP 400 with structured errors when it rejects a prompt."""

    def reject_with(self, body):
        import io
        import urllib.error
        error = urllib.error.HTTPError("http://x/prompt", 400, "Bad Request", {}, io.BytesIO(json.dumps(body).encode()))
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as caught:
                server._request_json("/prompt", method="POST", payload={"prompt": {}})
        return str(caught.exception)

    def test_missing_custom_node_names_node_and_type(self):
        message = self.reject_with({"error": {
            "type": "missing_node_type", "message": "Node 'Unet Loader (GGUF)' not found. The custom node may not be installed.",
            "details": "Node ID '#8'", "extra_info": {"node_id": "8", "class_type": "UnetLoaderGGUF"}}, "node_errors": {}})
        self.assertIn("rejected the workflow", message)
        self.assertIn("UnetLoaderGGUF", message)
        self.assertIn("node 8", message)
        self.assertIn("may not be installed", message)

    def test_missing_model_lists_each_node_error(self):
        message = self.reject_with({
            "error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation",
                      "details": "", "extra_info": {}},
            "node_errors": {"10": {"class_type": "VAELoader", "dependent_outputs": ["16"], "errors": [
                {"type": "value_not_in_list", "message": "Value not in list",
                 "details": "vae_name: 'missing.safetensors' not in (list of length 3)",
                 "extra_info": {"input_name": "vae_name"}}]}}})
        self.assertIn("node 10 (VAELoader)", message)
        self.assertIn("vae_name: 'missing.safetensors' not in", message)
        self.assertIn("Value not in list", message)

    def test_other_http_errors_keep_status(self):
        import io
        import urllib.error
        error = urllib.error.HTTPError("http://x/history", 500, "Server Error", {}, io.BytesIO(b"boom"))
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as caught:
                server._request_json("/history/x")
        self.assertIn("500", str(caught.exception))


class RobustnessTests(unittest.TestCase):
    def test_dropped_connection_is_a_transient_api_error(self):
        import http.client
        for error in (http.client.RemoteDisconnected("closed"), ConnectionResetError("reset"),
                      http.client.IncompleteRead(b"")):
            with self.subTest(error=type(error).__name__), mock.patch("urllib.request.urlopen", side_effect=error):
                with self.assertRaises(RuntimeError):
                    server._request_json("/history/pid")

    def test_dropped_connection_while_polling_does_not_kill_the_job(self):
        import http.client
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "r.png"}]}}}}
        replies = [http.client.RemoteDisconnected("closed"), done]

        def fake_urlopen(request, timeout=None):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return contextlib.nullcontext(mock.Mock(read=lambda: json.dumps(reply).encode()))

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
                mock.patch.object(server, "POLL_INTERVAL_SECONDS", 0), \
                mock.patch.object(server, "_download_image", return_value=Path("outputs/r.png")):
            result = server._wait_and_collect("pid")
        self.assertEqual(result["saved_images"], [str(Path("outputs/r.png"))])

    def test_finished_jobs_are_logged_even_when_nobody_waits(self):
        from concurrent.futures import Future
        ok, failed = Future(), Future()
        ok.set_result({"prompt_id": "p1", "saved_images": ["outputs/a.png"]})
        failed.set_exception(RuntimeError("disk full"))
        with self.assertLogs("andesito", level="INFO") as logs:
            for key, future in ((("a", ""), ok), (("b", ""), failed)):
                with server._jobs_lock:
                    server._jobs[key] = (future, None)
                server._job_finished(key, future)
        text = "\n".join(logs.output)
        self.assertIn("p1", text)
        self.assertIn("outputs/a.png", text)
        self.assertIn("ERROR", text)
        self.assertIn("disk full", text)


class StateFileTests(unittest.TestCase):
    def read_state(self, folder):
        return json.loads((Path(folder) / f"server-{__import__('os').getpid()}.json").read_text(encoding="utf-8"))

    def test_main_writes_running_then_exited_state(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "STATE_DIR", Path(tmp)), \
                mock.patch.object(server, "_state", None), \
                mock.patch.object(server, "_configure_logging"), \
                mock.patch.object(server, "_run_stdio",
                                  side_effect=lambda: self.assertEqual(self.read_state(tmp)["status"], "running")), \
                mock.patch.object(server.os, "_exit", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                server.main()
            data = self.read_state(tmp)
            self.assertEqual((data["status"], data["exit_code"]), ("exited", 0))

    def test_running_jobs_are_reported_while_waiting(self):
        seen = []
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "r.png"}]}}}}

        def fake_request(path, **kwargs):
            if path == "/prompt":
                return {"prompt_id": "pid"}
            seen.append(list(server._state_jobs()))
            return done

        with mock.patch.object(server, "_request_json", side_effect=fake_request), \
                mock.patch.object(server, "_report") as report, \
                mock.patch.object(server, "_download_image", return_value=Path("outputs/r.png")):
            server._submit_and_wait({"1": {"class_type": "X", "inputs": {}}})
        self.assertEqual(seen, [["pid"]])
        self.assertEqual([call.kwargs["jobs"] for call in report.call_args_list], [["pid"], []])


class GenerationOptionsTests(unittest.TestCase):
    workflow = {
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "14": {"class_type": "KSampler", "inputs": {"seed": 42, "positive": ["11", 0], "negative": ["12", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {}},
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.submitted = []
        self.requests = []

    def generate(self, **settings):
        done = {"pid": {"status": {"completed": True, "status_str": "success", "messages": []},
                        "outputs": {"16": {"images": [{"filename": "r.png"}]}}}}

        def fake_request(path, **kwargs):
            self.requests.append((path, kwargs))
            if path == "/prompt":
                self.submitted.append(kwargs["payload"]["prompt"])
                return {"prompt_id": "pid"}
            if path == "/free":
                if settings.get("free_fails"):
                    raise RuntimeError("free refused")
                return {}
            return done

        image = self.out / "r.png"
        image.write_bytes(make_png())
        options = {"SEED_MODE": settings.get("seed", "fixed"),
                   "FREE_VRAM_AFTER_GENERATION": settings.get("free", False),
                   "WRITE_METADATA": settings.get("metadata", True)}
        with contextlib.ExitStack() as stack:
            for name, value in options.items():
                stack.enter_context(mock.patch.object(server, name, value))
            stack.enter_context(mock.patch.object(server, "comfy", StubComfy()))
            stack.enter_context(mock.patch.object(server, "load_workflow", return_value=self.workflow))
            stack.enter_context(mock.patch.object(server, "_request_json", side_effect=fake_request))
            stack.enter_context(mock.patch.object(server, "_download_image", return_value=image))
            return server._execute_generation("a red fox", "blurry")

    def test_fixed_seed_keeps_the_workflow_value_and_reports_it(self):
        result = self.generate()
        self.assertEqual(self.submitted[0]["14"]["inputs"]["seed"], 42)
        self.assertEqual(result["seeds"], {"14.seed": 42})

    def test_random_seed_changes_every_generation(self):
        first = self.generate(seed="random")["seeds"]["14.seed"]
        second = self.generate(seed="random")["seeds"]["14.seed"]
        self.assertNotEqual(first, second)
        self.assertEqual([wf["14"]["inputs"]["seed"] for wf in self.submitted], [first, second])

    def test_free_vram_after_generation_when_enabled(self):
        self.generate(free=True)
        self.assertIn(("/free", {"method": "POST", "payload": {"unload_models": True, "free_memory": True}}),
                      self.requests)

    def test_no_free_vram_by_default_and_failure_never_fails_the_generation(self):
        self.generate()
        self.assertNotIn("/free", [path for path, _ in self.requests])
        result = self.generate(free=True, free_fails=True)
        self.assertTrue(result["success"])

    def test_metadata_sidecar_next_to_each_image(self):
        result = self.generate()
        sidecar = self.out / "r.png.json"
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        self.assertEqual((data["prompt_id"], data["positive_prompt"], data["negative_prompt"]),
                         ("pid", "a red fox", "blurry"))
        self.assertEqual(data["seeds"], {"14.seed": 42})
        self.assertEqual((data["prompt_inputs"]["positive"], data["prompt_inputs"]["negative"]), ("11.text", "12.text"))
        self.assertIn("created_at", data)
        self.assertEqual(result["metadata_files"], [str(sidecar)])

    def test_no_sidecar_when_disabled(self):
        result = self.generate(metadata=False)
        self.assertFalse((self.out / "r.png.json").exists())
        self.assertEqual(result["metadata_files"], [])


class RandomSeedReuseTests(unittest.TestCase):
    def test_random_mode_joins_running_jobs_but_does_not_reuse_finished_ones(self):
        from concurrent.futures import Future
        release = threading.Event()
        calls = []

        def slow(positive, negative):
            calls.append(positive)
            release.wait(5)
            return {"success": True, "prompt_id": f"p{len(calls)}", "saved_images": []}

        with mock.patch.object(server, "SEED_MODE", "random"), \
                mock.patch.object(server, "_execute_generation", side_effect=slow), \
                mock.patch.dict(server._jobs, clear=True):
            first = server._submit_or_join("same", "")
            joined = server._submit_or_join("same", "")
            self.assertIs(first, joined)
            release.set()
            first.result(5)
            time.sleep(0.05)
            again = server._submit_or_join("same", "")
            again.result(5)
        self.assertIsNot(again, first)
        self.assertEqual(len(calls), 2)
        self.assertIsInstance(again, Future)

class CancellationTests(unittest.TestCase):
    """Stopping a request in the client, or calling cancel_generation, drops the prompt in ComfyUI."""

    workflow = {
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
        "14": {"class_type": "KSampler", "inputs": {"seed": 1, "positive": ["11", 0], "negative": ["12", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {}},
    }

    def setUp(self):
        server._jobs.clear()
        self.addCleanup(server._jobs.clear)
        self.calls = []
        self.running = True
        self.polling = threading.Event()

        def fake_request(path, *, method="GET", payload=None):
            self.calls.append((method, path, payload))
            if path == "/prompt":
                return {"prompt_id": "pid-c"}
            if path == "/queue":
                running = [[1, "pid-c", {}, {}, []]] if self.running else []
                return {"queue_running": running, "queue_pending": []} if method == "GET" else None
            if path.startswith("/history/"):
                self.polling.set()
                return {}  # never finishes on its own
            return None

        for target, value in (("_request_json", mock.Mock(side_effect=fake_request)),
                              ("load_workflow", mock.Mock(return_value=self.workflow)),
                              ("comfy", StubComfy()), ("POLL_INTERVAL_SECONDS", 0.01),
                              ("FREE_VRAM_AFTER_GENERATION", False), ("CANCEL_ON_CLIENT_STOP", True),
                              ("_in_background", lambda fn, *args: fn(*args))):
            patcher = mock.patch.object(server, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def requests(self, path):
        return [(method, payload) for method, p, payload in self.calls if p == path]

    def wait_until(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                self.fail("condition not reached")
            time.sleep(0.01)

    async def start(self, prompt="a fox"):
        task = asyncio.create_task(server.generate_image(prompt, ""))
        await asyncio.to_thread(self.polling.wait, 5)
        return task

    def test_client_stop_removes_and_interrupts_the_running_prompt(self):
        async def scenario():
            task = await self.start()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with self.assertLogs(server.logger, "INFO") as logs:
            asyncio.run(scenario())
            self.wait_until(lambda: not server._jobs)
        self.assertIn(("POST", {"delete": ["pid-c"]}), self.requests("/queue"))
        self.assertEqual(self.requests("/interrupt"), [("POST", {"prompt_id": "pid-c"})])
        self.assertTrue(any("client stopped" in line for line in logs.output), logs.output)

    def test_client_stop_leaves_no_unretrieved_exception(self):
        reported = []

        async def scenario():
            asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(context))
            task = await self.start()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            for _ in range(100):  # the job ends on its thread; its result reaches the loop afterwards
                if not server._jobs:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.1)
            gc.collect()

        with self.assertLogs(server.logger, "INFO"):
            asyncio.run(scenario())
        self.assertEqual([context.get("message") for context in reported], [])

    def test_client_stop_does_not_cancel_when_the_option_is_off(self):
        async def scenario():
            task = await self.start()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with mock.patch.object(server, "CANCEL_ON_CLIENT_STOP", False), \
                self.assertLogs(server.logger, "INFO") as logs:
            asyncio.run(scenario())
        self.assertEqual(self.requests("/interrupt"), [])
        self.assertNotIn(("POST", {"delete": ["pid-c"]}), self.requests("/queue"))
        self.assertTrue(any("cancel_on_client_stop is off" in line for line in logs.output), logs.output)
        for future, _ in list(server._jobs.values()):
            future._andesito_control.cancel()  # let the worker thread end

    def test_a_prompt_that_is_not_running_is_only_removed_from_the_queue(self):
        self.running = False

        async def scenario():
            task = await self.start()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(scenario())
        self.wait_until(lambda: not server._jobs)
        self.assertIn(("POST", {"delete": ["pid-c"]}), self.requests("/queue"))
        self.assertEqual(self.requests("/interrupt"), [])

    def test_stopping_one_of_two_identical_requests_keeps_the_job(self):
        async def scenario():
            first = await self.start()
            second = asyncio.create_task(server.generate_image("a fox", ""))
            await asyncio.sleep(0.05)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            await asyncio.sleep(0.05)
            self.assertEqual(self.requests("/interrupt"), [])
            second.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await second

        asyncio.run(scenario())
        self.wait_until(lambda: not server._jobs)
        self.assertEqual(len(self.requests("/interrupt")), 1)

    def test_client_disconnect_does_not_cancel(self):
        async def scenario():
            task = await self.start()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with mock.patch.object(server, "_shutting_down", threading.Event()) as shutting_down:
            shutting_down.set()
            asyncio.run(scenario())
        self.assertEqual(self.requests("/interrupt"), [])
        self.assertNotIn(("POST", {"delete": ["pid-c"]}), self.requests("/queue"))
        for control in [getattr(f, "_andesito_control") for f, _ in server._jobs.values()]:
            control.cancel()  # let the worker thread end

    def test_cancel_generation_tool_cancels_and_the_waiting_call_reports_it(self):
        async def scenario():
            task = await self.start()
            report = await server.cancel_generation()
            result = await task
            return report, result

        report, result = asyncio.run(scenario())
        self.assertEqual((report["cancelled"], report["prompt_ids"]), (1, ["pid-c"]))
        self.assertTrue(result.is_error)
        self.assertIn("cancelled", result.content[0].text)
        self.assertEqual(self.requests("/interrupt"), [("POST", {"prompt_id": "pid-c"})])

    def test_a_new_request_after_a_cancel_starts_a_new_job(self):
        release = threading.Event()

        def slow(positive, negative):
            release.wait(5)
            return {"success": True, "prompt_id": "p", "saved_images": []}

        with mock.patch.object(server, "_execute_generation", side_effect=slow):
            first = server._submit_or_join("same", "")
            first._andesito_control.cancel()
            second = server._submit_or_join("same", "")
            release.set()
            second.result(5)
        self.assertIsNot(first, second)

    def test_the_cancelled_job_ending_keeps_the_new_one(self):
        releases = [threading.Event(), threading.Event()]
        calls = iter(releases)

        def slow(positive, negative):
            next(calls).wait(5)
            return {"success": True, "prompt_id": "p", "saved_images": []}

        with mock.patch.object(server, "_execute_generation", side_effect=slow):
            first = server._submit_or_join("same", "")
            self.wait_until(lambda: first.running())
            first._andesito_control.cancel()
            second = server._submit_or_join("same", "")
            releases[0].set()  # the cancelled job ends while the new one still runs
            first.result(5)  # the stub ignores the cancel; what matters is when it ends
            time.sleep(0.1)  # let its done callback run
            self.assertIs(server._jobs[("same", "")][0], second)
            self.assertEqual(asyncio.run(server.cancel_generation())["cancelled"], 1)
            releases[1].set()
            with contextlib.suppress(server.GenerationCancelled):
                second.result(5)

    def test_cancel_generation_with_nothing_running(self):
        report = asyncio.run(server.cancel_generation())
        self.assertEqual(report["cancelled"], 0)
        self.assertIn("No image generation is running", report["message"])

    def test_cancel_while_comfyui_starts_never_submits(self):
        release = threading.Event()
        entered = threading.Event()

        class SlowComfy(StubComfy):
            @contextlib.contextmanager
            def session(self):
                entered.set()
                release.wait(5)
                yield

        async def scenario():
            task = asyncio.create_task(server.generate_image("a fox", ""))
            await asyncio.to_thread(entered.wait, 5)
            report = await server.cancel_generation()
            release.set()
            return report, await task

        with mock.patch.object(server, "comfy", SlowComfy()):
            report, result = asyncio.run(scenario())
        self.assertEqual((report["cancelled"], report["prompt_ids"]), (1, []))
        self.assertTrue(result.is_error)
        self.assertEqual(self.requests("/prompt"), [])

if __name__ == "__main__":
    unittest.main()
