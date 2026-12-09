import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from andesito import clients
from test_cli import CliTestCase

OTHER_BIONIC_SERVER = {
    "id": "other-id", "name": "Web search", "description": "Someone else's server", "enabled": False,
    "connection": {"type": "stdio", "command": "C:\\tools\\search.exe", "args": ["--x"], "env": {"KEY": "v"},
                   "cwd": "C:\\tools", "timeoutMs": 60000},
}


class ConnectTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.user = self.tmp / "user"
        self.env = dict(self.env, USERPROFILE=str(self.user), HOME=str(self.user))
        patcher = mock.patch.object(clients, "bionic_running", return_value=False)
        self.bionic_running = patcher.start()
        self.addCleanup(patcher.stop)

    def bionic_file(self, data):
        path = self.user / ".lmstudio" / "apps" / "bionic" / ".internal" / "ng-mcp.json"
        path.parent.mkdir(parents=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, indent=2), encoding="utf-8")
        return path

    def backups(self):
        folder = self.home / "backups"
        return sorted(folder.iterdir()) if folder.is_dir() else []


class ConnectBionicTests(ConnectTestCase):
    def test_adds_andesito_and_keeps_other_servers(self):
        path = self.bionic_file({"servers": [OTHER_BIONIC_SERVER]})
        original = path.read_text(encoding="utf-8")
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 0, out)
        servers = json.loads(path.read_text(encoding="utf-8"))["servers"]
        self.assertEqual(servers[0], OTHER_BIONIC_SERVER)
        added = servers[1]
        self.assertEqual(added["name"], "Andesito")
        self.assertTrue(added["enabled"])
        self.assertTrue(added["id"])
        connection = added["connection"]
        self.assertEqual((connection["type"], connection["args"]), ("stdio", []))
        self.assertIn("andesito-server", connection["command"])
        self.assertEqual(connection["cwd"], str(self.home))
        self.assertEqual(connection["timeoutMs"], 1900000)
        self.assertEqual(connection["env"], {"ANDESITO_HOME": str(self.home), "ANDESITO_CANCEL_ON_STOP": "1"})
        self.assertIn("Added Andesito", out)
        self.assertIn("Restart Bionic", out)
        self.assertEqual([b.read_text(encoding="utf-8") for b in self.backups()], [original])

    def test_updates_the_old_entry_in_place_keeping_id_enabled_and_env(self):
        old = {"id": "keep-me", "name": "ComfyUI Image Server", "description": "old", "enabled": False,
               "connection": {"type": "stdio", "command": "C:\\x\\.venv\\Scripts\\comfyui-image-server.exe",
                              "args": [], "env": {"COMFYUI_URL": "http://127.0.0.1:8188"}, "cwd": "C:\\x",
                              "timeoutMs": 1900000}}
        path = self.bionic_file({"servers": [old, OTHER_BIONIC_SERVER]})
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 0, out)
        servers = json.loads(path.read_text(encoding="utf-8"))["servers"]
        self.assertEqual(len(servers), 2)
        updated = servers[0]
        self.assertEqual((updated["id"], updated["enabled"], updated["name"]), ("keep-me", False, "Andesito"))
        self.assertIn("andesito-server", updated["connection"]["command"])
        self.assertEqual(updated["connection"]["env"],
                         {"COMFYUI_URL": "http://127.0.0.1:8188", "ANDESITO_HOME": str(self.home), "ANDESITO_CANCEL_ON_STOP": "1"})
        self.assertEqual(servers[1], OTHER_BIONIC_SERVER)
        self.assertIn("Updated", out)

    def test_running_again_changes_nothing(self):
        path = self.bionic_file({"servers": []})
        self.run_cli("connect", "bionic")
        first = path.read_text(encoding="utf-8")
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 0)
        self.assertEqual(path.read_text(encoding="utf-8"), first)
        self.assertIn("already", out)
        self.assertEqual(len(self.backups()), 1)

    def test_unexpected_format_writes_nothing_and_prints_manual_values(self):
        for content in ('{"mcp": {}}', "not json", '{"servers": {"a": 1}}'):
            with self.subTest(content=content):
                path = self.user / ".lmstudio" / "apps" / "bionic" / ".internal" / "ng-mcp.json"
                if path.exists():
                    path.unlink()
                    path.parent.rmdir()
                path = self.bionic_file(content)
                code, out = self.run_cli("connect", "bionic")
                self.assertEqual(code, 1)
                self.assertEqual(path.read_text(encoding="utf-8"), content)
                self.assertIn("not in the expected format", out)
                self.assertIn("andesito-server", out)  # the manual values follow
                self.assertEqual(self.backups(), [])

    def test_missing_bionic_is_reported(self):
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 1)
        self.assertIn("Bionic", out)
        self.assertIn("not found", out)

    def test_refuses_while_bionic_is_open(self):
        path = self.bionic_file({"servers": []})
        self.bionic_running.return_value = True
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 1)
        self.assertIn("Close Bionic", out)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"servers": []})


class ConnectHardeningTests(ConnectTestCase):
    def test_connection_that_is_not_an_object_is_an_unexpected_format(self):
        path = self.bionic_file({"servers": [{"id": "x", "connection": "weird"}]})
        before = path.read_text(encoding="utf-8")
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 1)
        self.assertIn("not in the expected format", out)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_file_that_is_not_utf8_is_an_unexpected_format(self):
        path = self.bionic_file("x")
        path.write_bytes(b'{"servers": [], "name": "\xff\xfe"}')
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 1)
        self.assertIn("not in the expected format", out)

    def test_file_with_a_byte_order_mark_is_accepted(self):
        path = self.bionic_file("x")
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"servers": []}).encode("utf-8"))
        code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 0, out)

    def test_two_runs_in_the_same_second_keep_both_backups(self):
        path = self.bionic_file({"servers": [OTHER_BIONIC_SERVER]})
        original = path.read_text(encoding="utf-8")
        with mock.patch("time.strftime", return_value="20260101-000000"):
            self.run_cli("connect", "bionic")
            env = dict(self.env, ANDESITO_HOME=str(self.home))
            with mock.patch.object(clients, "DESCRIPTION", "changed"):
                self.run_cli("connect", "bionic", env=env)
        contents = [b.read_text(encoding="utf-8") for b in self.backups()]
        self.assertEqual(len(contents), 2)
        self.assertIn(original, contents)

    def test_default_home_removes_a_stale_home_override(self):
        old = {"id": "a", "name": "Andesito", "description": "d", "enabled": True,
               "connection": {"type": "stdio", "command": "C:\\v\\andesito-server.exe", "args": [],
                              "env": {"ANDESITO_HOME": "C:\\old", "COMFYUI_URL": "u"}, "cwd": "C:\\old",
                              "timeoutMs": 1}}
        path = self.bionic_file({"servers": [old]})
        env = {key: value for key, value in self.env.items() if key != "ANDESITO_HOME"}
        env["APPDATA"] = str(self.tmp / "Roaming")
        code, out = self.run_cli("connect", "bionic", env=env)
        self.assertEqual(code, 0, out)
        connection = json.loads(path.read_text(encoding="utf-8"))["servers"][0]["connection"]
        self.assertEqual(connection["env"], {"COMFYUI_URL": "u", "ANDESITO_CANCEL_ON_STOP": "1"})

    def test_default_home_removes_a_stale_home_override_from_json_clients(self):
        path = self.user / ".cursor" / "mcp.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"mcpServers": {"andesito": {
            "command": "C:\\v\\andesito-server.exe", "args": [], "env": {"ANDESITO_HOME": "C:\\old"}}}}),
            encoding="utf-8")
        env = {key: value for key, value in self.env.items() if key != "ANDESITO_HOME"}
        env["APPDATA"] = str(self.tmp / "Roaming")
        code, out = self.run_cli("connect", "cursor", env=env)
        self.assertEqual(code, 0, out)
        self.assertNotIn("env", json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["andesito"])

    def test_only_the_old_key_is_migrated_other_andesito_entries_stay(self):
        path = self.user / ".cursor" / "mcp.json"
        path.parent.mkdir(parents=True)
        second = {"command": "D:\\other\\andesito-server.exe", "args": [], "env": {"ANDESITO_HOME": "D:\\h"}}
        path.write_text(json.dumps({"mcpServers": {"andesito-work": second,
                                                   "comfyui-image": {"command": "x\\comfyui-image-server.exe"}}}),
                        encoding="utf-8")
        code, out = self.run_cli("connect", "cursor")
        self.assertEqual(code, 0, out)
        servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(set(servers), {"andesito-work", "andesito"})
        self.assertEqual(servers["andesito-work"], second)

    def test_a_failed_replace_leaves_the_file_and_no_temporary_file(self):
        path = self.bionic_file({"servers": []})
        with mock.patch("os.replace", side_effect=PermissionError("locked")):
            code, out = self.run_cli("connect", "bionic")
        self.assertEqual(code, 1)
        self.assertIn("locked", out)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"servers": []})
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["ng-mcp.json"])


@unittest.skipUnless(sys.platform == "win32", "Claude Desktop paths in these tests are the Windows ones")
class ConnectJsonClientTests(ConnectTestCase):
    def test_claude_creates_the_file_in_an_existing_claude_folder(self):
        folder = self.tmp / "Roaming" / "Claude"
        folder.mkdir(parents=True)
        code, out = self.run_cli("connect", "claude")
        self.assertEqual(code, 0, out)
        data = json.loads((folder / "claude_desktop_config.json").read_text(encoding="utf-8"))
        self.assertIn("andesito-server", data["mcpServers"]["andesito"]["command"])
        self.assertIn("Restart Claude Desktop", out)

    def test_claude_store_version_uses_its_package_folder(self):
        folder = self.tmp / "Local" / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
        folder.mkdir(parents=True)
        code, out = self.run_cli("connect", "claude")
        self.assertEqual(code, 0, out)
        self.assertTrue((folder / "claude_desktop_config.json").is_file())

    def test_cursor_keeps_other_servers_and_settings_and_replaces_the_old_key(self):
        path = self.user / ".cursor" / "mcp.json"
        path.parent.mkdir(parents=True)
        other = {"command": "npx", "args": ["-y", "something"]}
        path.write_text(json.dumps({"mcpServers": {"other": other, "comfyui-image": {
            "command": "C:\\x\\comfyui-image-server.exe", "args": []}}, "extra": 1}), encoding="utf-8")
        code, out = self.run_cli("connect", "cursor")
        self.assertEqual(code, 0, out)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["extra"], 1)
        self.assertEqual(set(data["mcpServers"]), {"other", "andesito"})
        self.assertNotIn("ANDESITO_CANCEL_ON_STOP", data["mcpServers"]["andesito"].get("env", {}))  # Bionic only
        self.assertEqual(data["mcpServers"]["other"], other)
        self.assertEqual(len(self.backups()), 1)

    def test_missing_client_is_reported(self):
        for client, name in (("claude", "Claude Desktop"), ("cursor", "Cursor")):
            with self.subTest(client=client):
                code, out = self.run_cli("connect", client)
                self.assertEqual(code, 1)
                self.assertIn(f"{name} was not found", out)


class ConfigPathTests(unittest.TestCase):
    def test_paths_per_platform(self):
        env = {"HOME": "/home/u", "APPDATA": "C:\\R", "LOCALAPPDATA": "C:\\L", "USERPROFILE": "C:\\U"}
        self.assertEqual(clients.config_path("cursor", env, "linux"), Path("/home/u/.cursor/mcp.json"))
        self.assertEqual(clients.config_path("claude", env, "darwin"),
                         Path("/home/u/Library/Application Support/Claude/claude_desktop_config.json"))
        self.assertEqual(clients.config_path("claude", env, "linux"),
                         Path("/home/u/.config/Claude/claude_desktop_config.json"))
        self.assertEqual(clients.config_path("bionic", env, "win32"),
                         Path("C:\\U") / ".lmstudio" / "apps" / "bionic" / ".internal" / "ng-mcp.json")


if __name__ == "__main__":
    unittest.main()
