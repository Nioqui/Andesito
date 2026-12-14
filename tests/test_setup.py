import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from andesito import cli, clients, setup
from test_cli import sd_workflow


class ScriptedUI:
    """Answers each prompt from a list; None stands for the user pressing Ctrl+C."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []
        self.offered = {}  # message -> (choices, default) of the last select with that message

    def _next(self, kind, message):
        self.asked.append((kind, message))
        if not self.answers:
            raise AssertionError(f"unexpected {kind} prompt: {message}")
        return self.answers.pop(0)

    def select(self, message, choices, default=None):
        self.offered[message] = (choices, default)
        answer = self._next("select", message)
        if answer is not None:
            assert answer in [value for value, *_ in choices], f"{answer!r} is not offered for {message!r}"
        return answer

    def text(self, message, default=""):
        return self._next("text", message)

    def path(self, message):
        return self._next("path", message)

    def confirm(self, message, default=True):
        return self._next("confirm", message)

    # Output: one plain line per call, "<kind>: <text>", so tests can read what the user saw.
    out = None

    def intro(self, text):
        print(f"intro: {text}", file=self.out)

    def note(self, title, rows):
        print(f"note: {title}", file=self.out)
        for kind, label, value in rows:
            print(f"  {kind}: {label} {value}", file=self.out)

    def log(self, kind, text):
        print(f"{kind}: {text}", file=self.out)

    def outro(self, text):
        print(f"outro: {text}", file=self.out)


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.env = {"ANDESITO_HOME": str(self.home), "LOCALAPPDATA": str(self.tmp / "Local"),
                    "APPDATA": str(self.tmp / "Roaming"), "USERPROFILE": str(self.tmp / "user"),
                    "HOME": str(self.tmp / "user")}
        self.out = io.StringIO()
        self.context = cli._Context(env=self.env, out=self.out, legacy_root=None)
        for name, value in (("bionic_running", False),):
            patcher = mock.patch.object(clients, name, return_value=value)
            self.addCleanup(patcher.stop)
            setattr(self, name, patcher.start())
        patcher = mock.patch.object(cli, "_reachable", return_value=False)
        self.addCleanup(patcher.stop)
        patcher.start()

    def run_setup(self, *answers):
        ui = ScriptedUI(*answers)
        ui.out = self.out
        code = setup.run_setup(self.context, ui)
        self.assertEqual(ui.answers, [], "not every scripted answer was used")
        return code, self.out.getvalue(), ui

    def workflow_file(self, data=None, name="my workflow.json"):
        path = self.tmp / name
        path.write_text(json.dumps(data or sd_workflow()), encoding="utf-8")
        return path

    def config(self):
        return json.loads((self.home / "config.json").read_text(encoding="utf-8"))

    def test_status_shows_what_is_set_up_and_exit_ends_without_changes(self):
        code, out, ui = self.run_setup("exit")
        self.assertEqual(code, 0)
        self.assertIn("Workflow", out)
        self.assertIn("none", out)
        self.assertIn("ComfyUI", out)
        for name in clients.CLIENT_NAMES.values():
            self.assertIn(name, out)
        self.assertIn("not connected", out)
        self.assertFalse((self.home / "config.json").exists())

    def test_first_suggestion_is_importing_a_workflow_then_connecting(self):
        _, _, ui = self.run_setup("exit")
        self.assertEqual(ui.offered["What do you want to do?"][1], "workflow")
        _, _, ui = self.run_setup("workflow", str(self.workflow_file()), "exit")
        self.assertEqual(ui.offered["What do you want to do?"][1], "connect")

    def test_import_workflow_from_the_menu_activates_it(self):
        code, out, _ = self.run_setup("workflow", str(self.workflow_file()), "exit")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.config()["workflow"], str(Path("workflows") / "my-workflow.json"))
        self.assertIn("positive: 11.text", out)

    def test_import_accepts_a_path_pasted_with_quotes(self):
        code, out, _ = self.run_setup("workflow", f'"{self.workflow_file()}"', "exit")
        self.assertEqual(code, 0, out)
        self.assertIn("workflow", self.config())

    def test_importing_the_same_name_again_asks_before_replacing(self):
        path = str(self.workflow_file())
        self.run_setup("workflow", path, "exit")
        code, out, ui = self.run_setup("workflow", path, False, "exit")
        self.assertIn(("confirm", "A workflow named my-workflow is already imported. Replace it?"), ui.asked)
        code, out, ui = self.run_setup("workflow", path, True, "exit")
        self.assertNotIn("error:", out)

    def test_ambiguous_prompt_nodes_are_asked_for_instead_of_failing(self):
        workflow = sd_workflow()
        workflow["17"] = {"class_type": "CLIPTextEncode", "inputs": {"text": "style", "clip": ["9", 0]}}
        workflow["18"] = {"class_type": "ConditioningCombine",
                          "inputs": {"conditioning_1": ["11", 0], "conditioning_2": ["17", 0]}}
        workflow["14"]["inputs"]["positive"] = ["18", 0]
        code, out, ui = self.run_setup("workflow", str(self.workflow_file(workflow)), "positive=11", "exit")
        self.assertEqual(self.config()["workflow_nodes"], "positive=11")
        self.assertIn("positive: 11.text", out)

    def test_choose_active_workflow_lists_the_imported_ones(self):
        self.run_setup("workflow", str(self.workflow_file(name="first.json")), "exit")
        self.run_setup("workflow", str(self.workflow_file(name="second.json")), "exit")
        code, out, ui = self.run_setup("use", "first", "exit")
        self.assertEqual(self.config()["workflow"], str(Path("workflows") / "first.json"))
        self.assertIn("Active workflow: first", out)

    def test_set_up_comfyui_folder_writes_the_launcher(self):
        portable = self.tmp / "ComfyUI_windows_portable"
        for rel in ("python_embeded/python.exe", "ComfyUI/main.py"):
            (portable / rel).parent.mkdir(parents=True, exist_ok=True)
            (portable / rel).write_text("")
        code, out, _ = self.run_setup("comfyui", str(portable), "exit")
        self.assertEqual(self.config()["launcher"], "portable")
        self.assertEqual(self.config()["comfyui_path"], str(portable))

    def test_a_failing_step_reports_the_error_and_returns_to_the_menu(self):
        code, out, _ = self.run_setup("comfyui", str(self.tmp / "not-comfyui"), "exit")
        self.assertEqual(code, 0)
        self.assertIn("error:", out)
        self.assertIn("does not look like a ComfyUI folder", out)

    def test_doctor_runs_from_the_menu(self):
        code, out, _ = self.run_setup("doctor", False, "exit")
        self.assertIn("error: workflow: No workflow configured", out)

    def test_connect_claude_from_the_menu_and_status_turns_connected(self):
        (self.tmp / "Roaming" / "Claude").mkdir(parents=True)
        code, out, ui = self.run_setup("connect", "claude", "exit")
        self.assertIn("Added Andesito to Claude Desktop", out)
        self.assertTrue(setup.is_connected("claude", self.env))
        code, out, ui = self.run_setup("connect", "claude", "exit")
        self.assertIn(("claude", "Claude Desktop", "connected, will update"), ui.offered["Connect to which app?"][0])

    def test_connect_bionic_waits_until_it_is_closed(self):
        config = clients.config_path("bionic", self.env)
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"servers": []}), encoding="utf-8")
        self.bionic_running.side_effect = [True, False, False]
        code, out, ui = self.run_setup("connect", "bionic", True, "exit")
        self.assertIn(("confirm", "I closed Bionic. Try again?"), ui.asked)
        self.assertIn("Added Andesito to Bionic", out)
        self.assertTrue(setup.is_connected("bionic", self.env))

    def test_connect_bionic_can_go_back_while_it_is_open(self):
        self.bionic_running.return_value = True
        code, out, ui = self.run_setup("connect", "bionic", False, "exit")
        self.assertEqual(code, 0)
        self.assertNotIn("Added", out)

    def test_step_results_are_shown_as_marked_lines_without_command_advice(self):
        code, out, _ = self.run_setup("doctor", False, "exit")
        self.assertNotIn("[ok]", out)
        self.assertNotIn("[fail]", out)
        self.assertIn("success: config:", out)
        self.assertIn("error: workflow: No workflow configured. Choose Import a workflow in this menu.", out)
        self.assertNotIn("andesito workflow add", out)
        self.assertNotIn("andesito init", out)
        self.assertIn("or choose Set the ComfyUI folder in this menu", out)
        self.assertRegex(out, r"warn: \d+ check\(s\) failed\.")

    def test_import_shows_the_roles_as_details_and_no_next_command(self):
        code, out, _ = self.run_setup("workflow", str(self.workflow_file()), "exit")
        self.assertIn("success: Imported", out)
        self.assertIn("detail: positive: 11.text", out)
        self.assertNotIn("Next: run", out)

    def test_status_is_one_note_with_a_mark_per_row(self):
        code, out, _ = self.run_setup("exit")
        self.assertIn("note: Status", out)
        self.assertIn("  todo: Workflow none", out)
        self.assertIn("  todo: Claude Desktop not connected", out)
        self.assertNotIn(str(self.home), out)  # no long paths in the status

    def test_comfyui_row_says_it_starts_by_itself_when_a_launcher_can(self):
        portable = self.tmp / "ComfyUI_windows_portable"
        for rel in ("python_embeded/python.exe", "ComfyUI/main.py"):
            (portable / rel).parent.mkdir(parents=True, exist_ok=True)
            (portable / rel).write_text("")
        _, out, _ = self.run_setup("comfyui", str(portable), "exit")
        self.assertIn("  done: ComfyUI starts by itself when needed", out)

    def test_ctrl_c_cancels_the_setup(self):
        code, out, _ = self.run_setup(None)
        self.assertEqual(code, 1)
        self.assertIn("Setup cancelled.", out)

    def test_ctrl_c_inside_a_step_cancels_the_setup(self):
        code, out, _ = self.run_setup("workflow", None)
        self.assertEqual(code, 1)
        self.assertIn("Setup cancelled.", out)


class QuestionaryUITests(unittest.TestCase):
    """Drives the real prompts with simulated keys."""

    def answer(self, keys, ask):
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        with create_pipe_input() as inp:
            def type_keys():
                for key in keys:
                    time.sleep(0.2)
                    inp.send_text(key)
            threading.Thread(target=type_keys, daemon=True).start()
            return ask(setup.QuestionaryUI(input=inp, output=DummyOutput()))

    def test_select_starts_on_the_default_and_returns_values(self):
        choices = [("workflow", "Import", "a hint"), ("connect", "Connect", ""), ("exit", "Exit", "")]
        self.assertEqual(self.answer(["\r"], lambda ui: ui.select("?", choices, default="connect")), "connect")
        self.assertEqual(self.answer(["\x1b[B", "\r"], lambda ui: ui.select("?", choices)), "connect")

    def test_text_path_and_confirm_return_what_was_typed(self):
        self.assertEqual(self.answer(["positive=11", "\r"], lambda ui: ui.text("?")), "positive=11")
        self.assertEqual(self.answer(["C:/flow.json", "\r"], lambda ui: ui.path("?")), "C:/flow.json")
        self.assertIs(self.answer(["n"], lambda ui: ui.confirm("?")), False)

    def test_ctrl_c_returns_none(self):
        self.assertIsNone(self.answer(["\x03"], lambda ui: ui.select("?", [("exit", "Exit", "")])))


class BoxTests(unittest.TestCase):
    def test_box_lines_have_the_same_width_and_hold_every_row(self):
        lines = setup.box("Status", ["✔ Workflow   my-flow", "· ComfyUI    not running"])
        self.assertEqual(len({len(line) for line in lines}), 1, lines)
        self.assertIn("Status", lines[0])
        self.assertTrue(any("my-flow" in line for line in lines))


class IsConnectedTests(unittest.TestCase):
    def test_missing_or_broken_configs_are_not_connected(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"USERPROFILE": tmp, "HOME": tmp, "APPDATA": tmp, "LOCALAPPDATA": tmp}
            self.assertFalse(setup.is_connected("cursor", env))
            path = clients.config_path("cursor", env)
            path.parent.mkdir(parents=True)
            path.write_text("not json", encoding="utf-8")
            self.assertFalse(setup.is_connected("cursor", env))
            path.write_text(json.dumps({"mcpServers": {"other": {"command": "node"}}}), encoding="utf-8")
            self.assertFalse(setup.is_connected("cursor", env))
            path.write_text(json.dumps({"mcpServers": {"x": {"command": "C:/bin/andesito-server.exe"}}}),
                            encoding="utf-8")
            self.assertTrue(setup.is_connected("cursor", env))


class EntryPointTests(unittest.TestCase):
    def run_cli(self, *argv, tty):
        out = io.StringIO()
        with mock.patch.object(cli, "_interactive", return_value=tty), \
                mock.patch.object(setup, "run_setup", return_value=0) as run_setup, \
                mock.patch.object(setup, "QuestionaryUI"):
            code = cli.main(list(argv), env={"ANDESITO_HOME": "unused"}, out=out, legacy_root=None)
        return code, out.getvalue(), run_setup

    def test_no_command_in_a_terminal_opens_the_setup(self):
        code, out, run_setup = self.run_cli(tty=True)
        self.assertEqual(code, 0)
        run_setup.assert_called_once()

    def test_no_command_without_a_terminal_still_prints_help(self):
        code, out, run_setup = self.run_cli(tty=False)
        self.assertEqual(code, 2)
        self.assertIn("setup", out)
        run_setup.assert_not_called()

    def test_setup_command_without_a_terminal_explains_it_needs_one(self):
        code, out, run_setup = self.run_cli("setup", tty=False)
        self.assertEqual(code, 1)
        self.assertIn("needs an interactive terminal", out)
        run_setup.assert_not_called()

    def test_setup_command_in_a_terminal_opens_the_setup(self):
        code, out, run_setup = self.run_cli("setup", tty=True)
        self.assertEqual(code, 0)
        run_setup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
