import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from comfyui_mcp.status import ServerState, cleanup, pid_alive, read_states, summarize


class StatusTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "state"
        self.now = 1_000_000.0

    def dead_pid(self):
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait()
        return process.pid

    def write_raw(self, pid, **fields):
        self.folder.mkdir(parents=True, exist_ok=True)
        data = {"pid": pid, "status": "running", "started_at": self.now, "updated_at": self.now,
                "comfyui_url": "http://127.0.0.1:8188", "comfyui": "stopped", "jobs": [], **fields}
        (self.folder / f"server-{pid}.json").write_text(json.dumps(data), encoding="utf-8")


class PidTests(StatusTestCase):
    def test_own_pid_is_alive_and_finished_process_is_not(self):
        self.assertTrue(pid_alive(os.getpid()))
        self.assertFalse(pid_alive(self.dead_pid()))


class ServerStateTests(StatusTestCase):
    def test_writes_on_create_and_merges_updates(self):
        state = ServerState(self.folder, pid=os.getpid(), comfyui_url="http://127.0.0.1:8188", clock=lambda: self.now)
        self.assertEqual(state.path, self.folder / f"server-{os.getpid()}.json")
        state.update(comfyui="running", jobs=["p1"])
        data = json.loads(state.path.read_text(encoding="utf-8"))
        self.assertEqual((data["status"], data["comfyui"], data["jobs"]), ("running", "running", ["p1"]))
        self.assertEqual(data["comfyui_url"], "http://127.0.0.1:8188")
        self.assertEqual(data["started_at"], self.now)

    def test_concurrent_updates_never_corrupt_the_file(self):
        state = ServerState(self.folder, pid=os.getpid(), comfyui_url="u")
        threads = [threading.Thread(target=lambda i=i: [state.update(jobs=[f"{i}-{n}"]) for n in range(50)])
                   for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(json.loads(state.path.read_text(encoding="utf-8"))["jobs"]), 1)

    def test_write_failure_never_raises(self):
        blocker = Path(self.folder.parent) / "file-not-folder"
        blocker.write_text("")
        state = ServerState(blocker / "state", pid=os.getpid(), comfyui_url="u")
        state.update(comfyui="running")  # logged, not raised


class ReadStatesTests(StatusTestCase):
    def test_marks_alive_exited_and_crashed_servers(self):
        self.write_raw(os.getpid())
        dead = self.dead_pid()
        self.write_raw(dead)  # still says running, but the process is gone: crashed
        exited = self.dead_pid()
        self.write_raw(exited, status="exited", exit_code=0)
        (self.folder / "garbage.json").write_text("{", encoding="utf-8")
        states = {state["pid"]: state for state in read_states(self.folder)}
        self.assertEqual(states[os.getpid()]["state"], "alive")
        self.assertEqual(states[dead]["state"], "crashed")
        self.assertEqual(states[exited]["state"], "exited")
        self.assertEqual(len(states), 3)

    def test_missing_folder_is_empty(self):
        self.assertEqual(read_states(self.folder / "nope"), [])

    def test_cleanup_removes_old_finished_servers_only(self):
        self.write_raw(os.getpid(), updated_at=self.now - 10 * 86400)
        old_dead = self.dead_pid()
        self.write_raw(old_dead, updated_at=self.now - 2 * 86400)
        recent_dead = self.dead_pid()
        self.write_raw(recent_dead, updated_at=self.now - 60)
        cleanup(self.folder, now=self.now)
        remaining = sorted(p.name for p in self.folder.iterdir())
        self.assertEqual(remaining, sorted([f"server-{os.getpid()}.json", f"server-{recent_dead}.json"]))


class SummaryTests(unittest.TestCase):
    def server(self, state="alive", comfyui="stopped", jobs=(), updated_at=100.0):
        return {"pid": 1, "state": state, "comfyui": comfyui, "jobs": list(jobs), "updated_at": updated_at}

    def test_colors(self):
        self.assertEqual(summarize([self.server()], comfyui_up=True)[0], "green")
        self.assertEqual(summarize([self.server(jobs=["p"])], comfyui_up=True)[0], "yellow")
        self.assertEqual(summarize([self.server(comfyui="starting")], comfyui_up=False)[0], "yellow")
        self.assertEqual(summarize([self.server()], comfyui_up=False)[0], "gray")
        self.assertEqual(summarize([], comfyui_up=True)[0], "red")

    def test_red_says_whether_the_last_server_crashed_or_closed(self):
        color, message = summarize([self.server(state="crashed", updated_at=50), self.server(state="exited",
                                                                                               updated_at=40)],
                                   comfyui_up=False)
        self.assertEqual(color, "red")
        self.assertIn("stopped unexpectedly", message)
        color, message = summarize([self.server(state="exited")], comfyui_up=False)
        self.assertIn("closed", message)


if __name__ == "__main__":
    unittest.main()
