import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from andesito import cli


def sd_workflow():
    return {
        "9": {"class_type": "CLIPLoader", "inputs": {"clip_name": "clip.safetensors"}},
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "pos", "clip": ["9", 0]}},
        "12": {"class_type": "CLIPTextEncode", "inputs": {"text": "neg", "clip": ["9", 0]}},
        "14": {"class_type": "KSampler", "inputs": {"positive": ["11", 0], "negative": ["12", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0]}},
    }


OBJECT_INFO = {
    "CLIPLoader": {"input": {"required": {"clip_name": [["clip.safetensors"]]}}, "output_node": False},
    "CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}}, "output_node": False},
    "KSampler": {"input": {"required": {}}, "output_node": False},
    "SaveImage": {"input": {"required": {}}, "output_node": True},
}


class CliTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        # Empty LOCALAPPDATA/APPDATA: no real ComfyUI Desktop is ever detected by these tests.
        self.env = {"ANDESITO_HOME": str(self.home), "LOCALAPPDATA": str(self.tmp / "Local"),
                    "APPDATA": str(self.tmp / "Roaming")}

    def run_cli(self, *argv, env=None):
        out = io.StringIO()
        code = cli.main(list(argv), env=env or self.env, out=out, legacy_root=None)
        return code, out.getvalue()

    def workflow_file(self, data=None, name="my workflow.json"):
        path = self.tmp / name
        path.write_text(json.dumps(data or sd_workflow()), encoding="utf-8")
        return path

    def config(self):
        return json.loads((self.home / "config.json").read_text(encoding="utf-8"))

    def make_portable(self):
        portable = self.tmp / "ComfyUI_windows_portable"
        for rel in ("python_embeded/python.exe", "ComfyUI/main.py"):
            (portable / rel).parent.mkdir(parents=True, exist_ok=True)
            (portable / rel).write_text("")
        return portable


class HelpTests(CliTestCase):
    def test_no_command_prints_help_and_fails(self):
        code, out = self.run_cli()
        self.assertEqual(code, 2)
        for command in ("init", "doctor", "serve", "client-config", "workflow"):
            self.assertIn(command, out)


class WorkflowCommandTests(CliTestCase):
    def test_add_copies_validates_activates_and_reports_roles(self):
        code, out = self.run_cli("workflow", "add", str(self.workflow_file()))
        self.assertEqual(code, 0, out)
        copied = self.home / "workflows" / "my-workflow.json"
        self.assertEqual(json.loads(copied.read_text(encoding="utf-8")), sd_workflow())
        self.assertEqual(self.config()["workflow"], str(Path("workflows") / "my-workflow.json"))
        self.assertIn("positive: 11.text", out)
        self.assertIn("negative: 12.text", out)

    def test_add_rejects_ui_format_without_writing_anything(self):
        code, out = self.run_cli("workflow", "add", str(self.workflow_file({"nodes": [], "links": []})))
        self.assertEqual(code, 1)
        self.assertIn("Export (API)", out)
        self.assertFalse((self.home / "config.json").exists())
        self.assertFalse((self.home / "workflows").exists())

    def test_add_ambiguous_graph_needs_nodes_then_stores_them(self):
        workflow = sd_workflow()
        workflow["17"] = {"class_type": "CLIPTextEncode", "inputs": {"text": "style", "clip": ["9", 0]}}
        workflow["18"] = {"class_type": "ConditioningCombine",
                          "inputs": {"conditioning_1": ["11", 0], "conditioning_2": ["17", 0]}}
        workflow["14"]["inputs"]["positive"] = ["18", 0]
        path = self.workflow_file(workflow)
        code, out = self.run_cli("workflow", "add", str(path))
        self.assertEqual(code, 1)
        self.assertIn("--nodes", out)
        code, out = self.run_cli("workflow", "add", str(path), "--nodes", "positive=11")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.config()["workflow_nodes"], "positive=11")

    def test_add_refuses_to_overwrite_without_force(self):
        path = self.workflow_file()
        self.run_cli("workflow", "add", str(path), "--name", "mine")
        code, out = self.run_cli("workflow", "add", str(path), "--name", "mine")
        self.assertEqual(code, 1)
        self.assertIn("--force", out)
        self.assertEqual(self.run_cli("workflow", "add", str(path), "--name", "mine", "--force")[0], 0)

    def test_add_without_activate_keeps_the_current_workflow(self):
        self.run_cli("workflow", "add", str(self.workflow_file()), "--name", "first")
        self.run_cli("workflow", "add", str(self.workflow_file()), "--name", "second", "--no-activate")
        self.assertEqual(self.config()["workflow"], str(Path("workflows") / "first.json"))

    def test_list_marks_the_active_workflow(self):
        self.run_cli("workflow", "add", str(self.workflow_file()), "--name", "first")
        self.run_cli("workflow", "add", str(self.workflow_file()), "--name", "second", "--no-activate")
        code, out = self.run_cli("workflow", "list")
        self.assertEqual(code, 0)
        self.assertIn("* first", out)
        self.assertIn("  second", out)

    def test_use_switches_the_active_workflow(self):
        self.run_cli("workflow", "add", str(self.workflow_file()), "--name", "first")
        self.run_cli("workflow", "add", str(self.workflow_file()), "--name", "second", "--no-activate")
        self.assertEqual(self.run_cli("workflow", "use", "second")[0], 0)
        self.assertEqual(self.config()["workflow"], str(Path("workflows") / "second.json"))
        code, out = self.run_cli("workflow", "use", "missing")
        self.assertEqual(code, 1)
        self.assertIn("first", out)

    def test_show_reports_the_active_workflow(self):
        self.run_cli("workflow", "add", str(self.workflow_file()))
        code, out = self.run_cli("workflow", "show")
        self.assertEqual(code, 0)
        self.assertIn("my-workflow.json", out)
        self.assertIn("positive: 11.text", out)


class InitTests(CliTestCase):
    def test_init_with_workflow_and_portable_install(self):
        portable = self.make_portable()
        code, out = self.run_cli("init", "--workflow", str(self.workflow_file()), "--comfyui-path", str(portable),
                                 "--url", "http://127.0.0.1:8190")
        self.assertEqual(code, 0, out)
        config = self.config()
        self.assertEqual((config["launcher"], config["comfyui_path"]), ("portable", str(portable)))
        self.assertEqual(config["comfyui_url"], "http://127.0.0.1:8190")
        self.assertEqual(config["workflow"], str(Path("workflows") / "my-workflow.json"))
        self.assertIn("andesito doctor", out)
        self.assertIn("andesito client-config", out)

    def test_init_infers_manual_install_from_main_py(self):
        folder = self.tmp / "ComfyUI"
        (folder / ".venv" / "Scripts").mkdir(parents=True)
        (folder / ".venv" / "Scripts" / "python.exe").write_text("")
        (folder / "main.py").write_text("")
        code, out = self.run_cli("init", "--comfyui-path", str(folder))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.config()["launcher"], "manual")

    def test_init_rejects_a_broken_launcher_without_writing(self):
        code, out = self.run_cli("init", "--launcher", "portable", "--comfyui-path", str(self.tmp / "nothing"))
        self.assertEqual(code, 1)
        self.assertIn("python_embeded", out)
        self.assertFalse((self.home / "config.json").exists())

    def test_init_without_workflow_warns_that_one_is_needed(self):
        code, out = self.run_cli("init", "--launcher", "none")
        self.assertEqual(code, 0)
        self.assertIn("andesito workflow add", out)


class DoctorTests(CliTestCase):
    def setup_ready(self):
        self.run_cli("init", "--workflow", str(self.workflow_file()), "--comfyui-path", str(self.make_portable()))

    def test_all_good_when_comfyui_answers_and_has_everything(self):
        self.setup_ready()
        replies = {"/system_stats": {"system": {"comfyui_version": "0.9"}}, "/object_info": OBJECT_INFO}
        with mock.patch.object(cli, "get_json", side_effect=lambda url, path, timeout: replies[path]):
            code, out = self.run_cli("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("[ok]", out)
        self.assertNotIn("[fail]", out)

    def test_comfyui_down_with_a_launcher_is_fine(self):
        self.setup_ready()
        with mock.patch.object(cli, "get_json", side_effect=RuntimeError("refused")):
            code, out = self.run_cli("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("started on demand", out)

    def test_comfyui_down_without_a_launcher_fails(self):
        self.run_cli("init", "--workflow", str(self.workflow_file()), "--launcher", "none")
        with mock.patch.object(cli, "get_json", side_effect=RuntimeError("refused")):
            code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("[fail]", out)

    def test_missing_models_fail_with_the_preflight_problem(self):
        self.setup_ready()
        info = dict(OBJECT_INFO, CLIPLoader={"input": {"required": {"clip_name": [["other.safetensors"]]}},
                                             "output_node": False})
        replies = {"/system_stats": {}, "/object_info": info}
        with mock.patch.object(cli, "get_json", side_effect=lambda url, path, timeout: replies[path]):
            code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("clip.safetensors", out)

    def test_no_workflow_fails(self):
        self.run_cli("init", "--launcher", "none")
        with mock.patch.object(cli, "get_json", side_effect=RuntimeError("refused")):
            code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("No workflow configured", out)

    def test_invalid_config_fails_and_names_the_problem(self):
        self.home.mkdir(parents=True)
        (self.home / "config.json").write_text('{"launchr": "none"}', encoding="utf-8")
        code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("launchr", out)


class StatusCommandTests(CliTestCase):
    def write_state(self, pid, **fields):
        folder = self.home / "state"
        folder.mkdir(parents=True, exist_ok=True)
        data = {"pid": pid, "status": "running", "started_at": 1.0, "updated_at": 2.0,
                "comfyui_url": "http://127.0.0.1:8188", "comfyui": "stopped", "jobs": [], **fields}
        (folder / f"server-{pid}.json").write_text(json.dumps(data), encoding="utf-8")

    def test_running_server_and_comfyui_up_is_green(self):
        import os
        self.write_state(os.getpid(), comfyui="running")
        with mock.patch.object(cli, "_reachable", return_value=True):
            code, out = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("green", out)
        self.assertIn(f"pid {os.getpid()}", out)

    def test_no_server_is_red_and_exits_1(self):
        with mock.patch.object(cli, "_reachable", return_value=False):
            code, out = self.run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn("red", out)

    def test_json_output_for_other_tools(self):
        import os
        self.write_state(os.getpid(), jobs=["p1"])
        with mock.patch.object(cli, "_reachable", return_value=True):
            code, out = self.run_cli("status", "--json")
        data = json.loads(out)
        self.assertEqual(data["color"], "yellow")
        self.assertTrue(data["comfyui_up"])
        self.assertEqual(data["servers"][0]["state"], "alive")


class TrayCommandTests(CliTestCase):
    def test_runs_the_tray_with_the_configured_folders_and_releases_the_lock(self):
        calls = []

        def fake_run_tray(**kwargs):
            calls.append(kwargs)
            self.assertTrue((self.home / "state" / "tray.pid").is_file())

        with mock.patch("andesito.tray.run_tray", side_effect=fake_run_tray), \
                mock.patch.object(cli, "_reachable", return_value=False):
            code, out = self.run_cli("tray", "--interval", "5")
        self.assertEqual(code, 0, out)
        self.assertEqual(calls[0]["output_dir"], self.home / "outputs")
        self.assertEqual(calls[0]["interval"], 5.0)
        self.assertEqual(calls[0]["read_status"]()[0], "red")
        self.assertFalse((self.home / "state" / "tray.pid").exists())

    def test_second_tray_is_refused(self):
        import os
        (self.home / "state").mkdir(parents=True)
        (self.home / "state" / "tray.pid").write_text(str(os.getpid()), encoding="utf-8")
        with mock.patch("andesito.tray.run_tray") as run_tray:
            code, out = self.run_cli("tray")
        self.assertEqual(code, 1)
        self.assertIn("already running", out)
        run_tray.assert_not_called()

    def test_missing_dependencies_explain_how_to_install_them(self):
        with mock.patch.dict("sys.modules", {"pystray": None}):
            code, out = self.run_cli("tray")
        self.assertEqual(code, 1)
        self.assertIn("pip install", out)
        self.assertIn("pystray", out)


class ClientConfigTests(CliTestCase):
    def test_bionic_lists_the_fields_to_fill(self):
        code, out = self.run_cli("client-config", "bionic")
        self.assertEqual(code, 0)
        self.assertIn("andesito-server", out)
        self.assertIn("1900000", out)  # request timeout: generation timeout + margin, in ms
        self.assertIn(str(self.home), out)

    def test_custom_home_is_passed_to_the_client(self):
        code, out = self.run_cli("client-config", "bionic")
        self.assertIn(f"ANDESITO_HOME = {self.home}", out)
        code, out = self.run_cli("client-config", "claude")
        server = json.loads(out[out.index("{"):out.rindex("}") + 1])["mcpServers"]["andesito"]
        self.assertEqual(server["env"], {"ANDESITO_HOME": str(self.home)})

    def test_default_home_needs_no_environment(self):
        env = {key: value for key, value in self.env.items() if key != "ANDESITO_HOME"}
        code, out = self.run_cli("client-config", "claude", env=env)
        server = json.loads(out[out.index("{"):out.rindex("}") + 1])["mcpServers"]["andesito"]
        self.assertNotIn("env", server)
        bionic = self.run_cli("client-config", "bionic", env=env)[1]
        self.assertIn("ANDESITO_CANCEL_ON_STOP = 1", bionic)
        self.assertNotIn("ANDESITO_HOME =", bionic)
        self.assertIn("Settings come from", bionic)

    def test_claude_and_cursor_print_valid_json(self):
        for client in ("claude", "cursor"):
            with self.subTest(client=client):
                code, out = self.run_cli("client-config", client)
                self.assertEqual(code, 0)
                block = out[out.index("{"):out.rindex("}") + 1]
                server = json.loads(block)["mcpServers"]["andesito"]
                self.assertIn("andesito-server", server["command"])
                self.assertEqual(server["args"], [])


if __name__ == "__main__":
    unittest.main()
