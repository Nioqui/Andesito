import tempfile
import threading
import time
import unittest
from pathlib import Path

from comfyui_mcp.runtime import manager as comfyui_process
from comfyui_mcp.runtime.manager import ComfyUIStartError, ManagedComfyUI


class FakeProcess:
    def __init__(self, exit_code=None):
        self.exit_code = exit_code
        self.terminated = False
        self.pid = 4242

    def poll(self):
        return self.exit_code

    def wait(self, timeout=None):
        return self.exit_code


class FakeLauncher:
    """Stands in for process start/stop so no real ComfyUI is launched."""

    def __init__(self, process_factory=FakeProcess):
        self.started = []
        self.stopped = []
        self.process_factory = process_factory

    def start(self, command, cwd, log_path):
        self.started.append((command, cwd, log_path))
        return self.process_factory()

    def stop(self, process):
        self.stopped.append(process)
        process.exit_code = 1


class ManagedComfyUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reachable = False
        self.launcher = FakeLauncher()

    def make(self, **overrides):
        options = dict(command=["python.exe", "main.py"], cwd=Path(self.tmp.name),
                       log_path=Path(self.tmp.name) / "comfyui.log", is_reachable=lambda: self.reachable,
                       idle_seconds=60, startup_timeout=2, poll_interval=0.01,
                       start_process=self.launcher.start, stop_process=self.launcher.stop)
        options.update(overrides)
        manager = ManagedComfyUI(**options)
        self.addCleanup(manager.shutdown, "test cleanup")
        return manager

    def become_reachable_after_start(self):
        original = self.launcher.start

        def start(*args):
            process = original(*args)
            self.reachable = True
            return process
        self.launcher.start = start

    def test_uses_already_running_comfyui_without_starting_or_stopping_it(self):
        self.reachable = True
        manager = self.make(idle_seconds=0.01)
        with manager.session():
            pass
        time.sleep(0.1)
        manager.shutdown("exit")
        self.assertEqual(self.launcher.started, [])
        self.assertEqual(self.launcher.stopped, [])

    def test_starts_comfyui_when_api_is_down_and_waits_until_reachable(self):
        self.become_reachable_after_start()
        manager = self.make()
        with manager.session():
            self.assertTrue(manager.owns_process)
        self.assertEqual(self.launcher.started[0][0], ["python.exe", "main.py"])

    def test_process_exit_during_startup_raises_clear_error_with_log_tail(self):
        self.launcher.process_factory = lambda: FakeProcess(exit_code=3)
        log_path = Path(self.tmp.name) / "comfyui.log"
        log_path.write_text("loading\nRuntimeError: no GPU found\n", encoding="utf-8")
        manager = self.make()
        with self.assertRaises(ComfyUIStartError) as caught:
            with manager.session():
                pass
        self.assertIn("exit code 3", str(caught.exception))
        self.assertIn("no GPU found", str(caught.exception))

    def test_startup_timeout_stops_the_process_and_raises(self):
        manager = self.make(startup_timeout=0.05)
        with self.assertRaises(ComfyUIStartError) as caught:
            with manager.session():
                pass
        self.assertIn("did not respond", str(caught.exception))
        self.assertEqual(len(self.launcher.stopped), 1)

    def test_owned_process_stops_after_idle_period(self):
        self.become_reachable_after_start()
        manager = self.make(idle_seconds=0.05)
        with manager.session():
            pass
        time.sleep(0.3)
        self.assertEqual(len(self.launcher.stopped), 1)
        self.assertFalse(manager.owns_process)

    def test_no_idle_stop_while_a_session_is_active(self):
        self.become_reachable_after_start()
        manager = self.make(idle_seconds=0.05)
        with manager.session():
            with manager.session():
                pass
            time.sleep(0.2)
            self.assertEqual(self.launcher.stopped, [])
        time.sleep(0.3)
        self.assertEqual(len(self.launcher.stopped), 1)

    def test_new_session_before_idle_expiry_reuses_process(self):
        self.become_reachable_after_start()
        manager = self.make(idle_seconds=0.2)
        with manager.session():
            pass
        time.sleep(0.05)
        with manager.session():
            pass
        self.assertEqual(len(self.launcher.started), 1)
        self.assertEqual(self.launcher.stopped, [])

    def test_restarts_after_idle_stop(self):
        self.become_reachable_after_start()
        manager = self.make(idle_seconds=0.05)
        with manager.session():
            pass
        time.sleep(0.3)
        self.reachable = False
        with manager.session():
            pass
        self.assertEqual(len(self.launcher.started), 2)

    def test_shutdown_stops_owned_process(self):
        self.become_reachable_after_start()
        manager = self.make()
        with manager.session():
            pass
        manager.shutdown("MCP exit")
        self.assertEqual(len(self.launcher.stopped), 1)

    def test_concurrent_sessions_start_comfyui_once(self):
        self.become_reachable_after_start()
        manager = self.make()
        barrier = threading.Barrier(3)

        def use():
            barrier.wait()
            with manager.session():
                time.sleep(0.05)
        threads = [threading.Thread(target=use) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(len(self.launcher.started), 1)

    def test_disabled_autostart_raises_without_starting(self):
        manager = self.make(command=None)
        with self.assertRaises(ComfyUIStartError):
            with manager.session():
                pass
        self.assertEqual(self.launcher.started, [])

    def test_disabled_autostart_reports_why(self):
        manager = self.make(command=None, unavailable_reason="launcher 'portable' needs comfyui_path")
        self.assertFalse(manager.autostart)
        with self.assertRaises(ComfyUIStartError) as caught:
            with manager.session():
                pass
        self.assertIn("needs comfyui_path", str(caught.exception))

    def test_reports_starting_running_and_stopped(self):
        events = []
        self.become_reachable_after_start()
        manager = self.make(on_state=events.append, idle_seconds=0.05)
        with manager.session():
            pass
        time.sleep(0.3)
        self.assertEqual(events, ["starting", "running", "stopped"])

    def test_reports_stopped_when_startup_fails(self):
        events = []
        manager = self.make(on_state=events.append, startup_timeout=0.05)
        with self.assertRaises(ComfyUIStartError):
            with manager.session():
                pass
        self.assertEqual(events, ["starting", "stopped"])

    def test_external_comfyui_reports_nothing(self):
        events = []
        self.reachable = True
        with self.make(on_state=events.append).session():
            pass
        self.assertEqual(events, [])


class DesktopCommandTests(unittest.TestCase):
    def test_builds_headless_command_from_desktop_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "Local" / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI"
            python = install / "ComfyUI" / ".venv" / "Scripts" / "python.exe"
            python.parent.mkdir(parents=True)
            python.write_text("")
            (install / "ComfyUI" / "main.py").write_text("")
            yaml = root / "Roaming" / "Comfy Desktop" / "instance-model-paths" / "inst-1.yaml"
            yaml.parent.mkdir(parents=True)
            yaml.write_text("")
            env = {"LOCALAPPDATA": str(root / "Local"), "APPDATA": str(root / "Roaming")}
            command, cwd = comfyui_process.desktop_command(env, port=8188)
        shared = root / "Local" / "Comfy-Desktop" / "ComfyUI-Shared"
        self.assertEqual(cwd, install)
        self.assertEqual(command, [str(python), "-s", "ComfyUI\\main.py", "--listen", "127.0.0.1", "--port", "8188",
                                   "--extra-model-paths-config", str(yaml),
                                   "--input-directory", str(shared / "input"),
                                   "--output-directory", str(shared / "output")])

    def test_missing_installation_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(comfyui_process.desktop_command({"LOCALAPPDATA": tmp, "APPDATA": tmp}, port=8188))


if __name__ == "__main__":
    unittest.main()
