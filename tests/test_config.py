import json
import tempfile
import unittest
from pathlib import Path

from andesito.config import ConfigError, home_dir, load_settings, update_config


class ConfigTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        self.env = {"ANDESITO_HOME": str(self.home)}

    def write_config(self, data):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps(data), encoding="utf-8")

    def legacy_checkout(self):
        root = self.tmp / "checkout"
        root.mkdir()
        (root / "pyproject.toml").write_text("")
        (root / "ComfyUI-Workflows-API.json").write_text("{}")
        return root


class HomeDirTests(ConfigTestCase):
    def test_env_override_wins(self):
        self.assertEqual(home_dir({"ANDESITO_HOME": "X:/mine"}), Path("X:/mine"))

    def test_platform_defaults(self):
        self.assertEqual(home_dir({"APPDATA": "C:/Users/a/AppData/Roaming"}, platform="win32"),
                         Path("C:/Users/a/AppData/Roaming/andesito"))
        self.assertEqual(home_dir({"XDG_CONFIG_HOME": "/cfg"}, platform="linux"), Path("/cfg/andesito"))
        self.assertEqual(home_dir({"HOME": "/home/a"}, platform="linux"), Path("/home/a/.config/andesito"))


class DefaultsTests(ConfigTestCase):
    def test_without_config_outputs_and_logs_live_in_home_and_no_workflow(self):
        settings = load_settings(self.env, legacy_root=None)
        self.assertEqual(settings.output_dir, self.home / "outputs")
        self.assertEqual(settings.log_dir, self.home / "logs")
        self.assertIsNone(settings.workflow)
        self.assertEqual(settings.comfyui_url, "http://127.0.0.1:8188")
        self.assertEqual(settings.launcher, "auto")
        self.assertFalse(settings.config_exists)
        self.assertEqual((settings.generation_timeout_seconds, settings.http_timeout_seconds,
                          settings.result_reuse_seconds, settings.idle_shutdown_seconds,
                          settings.startup_timeout_seconds), (1800, 10, 3600, 300, 300))

    def test_source_checkout_keeps_its_folders_and_workflow(self):
        root = self.legacy_checkout()
        settings = load_settings(self.env, legacy_root=root)
        self.assertEqual(settings.output_dir, root / "outputs")
        self.assertEqual(settings.log_dir, root / "logs")
        self.assertEqual(settings.workflow, root / "ComfyUI-Workflows-API.json")

    def test_folder_without_project_files_is_not_a_source_checkout(self):
        settings = load_settings(self.env, legacy_root=self.tmp)
        self.assertEqual(settings.output_dir, self.home / "outputs")


class PrecedenceTests(ConfigTestCase):
    def test_config_file_overrides_defaults_and_resolves_relative_paths(self):
        self.write_config({"comfyui_url": "http://127.0.0.1:9000/", "workflow": "workflows/mine.json",
                           "output_dir": "D:/images", "launcher": "portable", "comfyui_path": "C:/ComfyUI_portable",
                           "extra_args": ["--lowvram"], "idle_shutdown_seconds": 60})
        settings = load_settings(self.env, legacy_root=None)
        self.assertTrue(settings.config_exists)
        self.assertEqual(settings.comfyui_url, "http://127.0.0.1:9000")
        self.assertEqual(settings.workflow, self.home / "workflows" / "mine.json")
        self.assertEqual(settings.output_dir, Path("D:/images"))
        self.assertEqual((settings.launcher, settings.comfyui_path), ("portable", Path("C:/ComfyUI_portable")))
        self.assertEqual(settings.extra_args, ["--lowvram"])
        self.assertEqual(settings.idle_shutdown_seconds, 60)

    def test_environment_overrides_config_file(self):
        self.write_config({"comfyui_url": "http://127.0.0.1:9000", "workflow": "a.json", "launcher": "desktop",
                           "workflow_nodes": "positive=1", "generation_timeout_seconds": 100})
        env = dict(self.env, COMFYUI_URL="http://10.0.0.2:8188", COMFYUI_WORKFLOW="E:/b.json",
                   COMFYUI_WORKFLOW_NODES="positive=2", COMFYUI_AUTOSTART="0", COMFYUI_TIMEOUT_SECONDS="50",
                   COMFYUI_HTTP_TIMEOUT_SECONDS="5", COMFYUI_RESULT_REUSE_SECONDS="7",
                   COMFYUI_IDLE_SHUTDOWN_SECONDS="8", COMFYUI_STARTUP_TIMEOUT_SECONDS="9")
        settings = load_settings(env, legacy_root=None)
        self.assertEqual(settings.comfyui_url, "http://10.0.0.2:8188")
        self.assertEqual(settings.workflow, Path("E:/b.json"))
        self.assertEqual(settings.workflow_nodes, "positive=2")
        self.assertEqual(settings.launcher, "none")
        self.assertEqual((settings.generation_timeout_seconds, settings.http_timeout_seconds,
                          settings.result_reuse_seconds, settings.idle_shutdown_seconds,
                          settings.startup_timeout_seconds), (50, 5, 7, 8, 9))

    def test_andesito_variables_override_config_file(self):
        self.write_config({"comfyui_url": "http://127.0.0.1:9000", "workflow": "a.json", "launcher": "desktop",
                           "workflow_nodes": "positive=1", "generation_timeout_seconds": 100})
        env = dict(self.env, ANDESITO_COMFYUI_URL="http://10.0.0.3:8188", ANDESITO_WORKFLOW="E:/c.json",
                   ANDESITO_WORKFLOW_NODES="positive=3", ANDESITO_AUTOSTART="0",
                   ANDESITO_GENERATION_TIMEOUT_SECONDS="51", ANDESITO_HTTP_TIMEOUT_SECONDS="6",
                   ANDESITO_RESULT_REUSE_SECONDS="17", ANDESITO_IDLE_SHUTDOWN_SECONDS="18",
                   ANDESITO_STARTUP_TIMEOUT_SECONDS="19")
        settings = load_settings(env, legacy_root=None)
        self.assertEqual(settings.comfyui_url, "http://10.0.0.3:8188")
        self.assertEqual(settings.workflow, Path("E:/c.json"))
        self.assertEqual(settings.workflow_nodes, "positive=3")
        self.assertEqual(settings.launcher, "none")
        self.assertEqual((settings.generation_timeout_seconds, settings.http_timeout_seconds,
                          settings.result_reuse_seconds, settings.idle_shutdown_seconds,
                          settings.startup_timeout_seconds), (51, 6, 17, 18, 19))

    def test_andesito_name_wins_over_its_old_comfyui_alias(self):
        env = dict(self.env, ANDESITO_COMFYUI_URL="http://new:1", COMFYUI_URL="http://old:1",
                   ANDESITO_WORKFLOW_NODES="", COMFYUI_WORKFLOW_NODES="positive=9",
                   ANDESITO_GENERATION_TIMEOUT_SECONDS="70", COMFYUI_TIMEOUT_SECONDS="80")
        settings = load_settings(env, legacy_root=None)
        self.assertEqual(settings.comfyui_url, "http://new:1")
        self.assertEqual(settings.workflow_nodes, "")
        self.assertEqual(settings.generation_timeout_seconds, 70)

    def test_autostart_on_keeps_the_configured_launcher(self):
        self.write_config({"launcher": "manual"})
        self.assertEqual(load_settings(dict(self.env, COMFYUI_AUTOSTART="1"), legacy_root=None).launcher, "manual")


class InvalidConfigTests(ConfigTestCase):
    def assert_config_error(self, data_or_text, *fragments):
        self.home.mkdir(parents=True, exist_ok=True)
        text = data_or_text if isinstance(data_or_text, str) else json.dumps(data_or_text)
        (self.home / "config.json").write_text(text, encoding="utf-8")
        with self.assertRaises(ConfigError) as caught:
            load_settings(self.env, legacy_root=None)
        for fragment in fragments:
            self.assertIn(fragment, str(caught.exception))

    def test_broken_json_names_the_file(self):
        self.assert_config_error("{", "config.json")

    def test_unknown_key_is_reported_to_catch_typos(self):
        self.assert_config_error({"launchr": "none"}, "launchr")

    def test_bad_launcher_lists_valid_values(self):
        self.assert_config_error({"launcher": "docker"}, "docker", "portable")

    def test_bad_number_names_the_setting(self):
        self.assert_config_error({"idle_shutdown_seconds": "soon"}, "idle_shutdown_seconds")
        self.assert_config_error({"http_timeout_seconds": 0}, "http_timeout_seconds")

    def test_bad_extra_args_type(self):
        self.assert_config_error({"extra_args": "--lowvram"}, "extra_args")

    def test_bad_environment_number_names_the_variable(self):
        with self.assertRaises(ConfigError) as caught:
            load_settings(dict(self.env, COMFYUI_TIMEOUT_SECONDS="ten"), legacy_root=None)
        self.assertIn("COMFYUI_TIMEOUT_SECONDS", str(caught.exception))
        with self.assertRaises(ConfigError) as caught:
            load_settings(dict(self.env, ANDESITO_GENERATION_TIMEOUT_SECONDS="ten"), legacy_root=None)
        self.assertIn("ANDESITO_GENERATION_TIMEOUT_SECONDS", str(caught.exception))


class GenerationOptionTests(ConfigTestCase):
    def test_defaults_keep_current_behavior(self):
        settings = load_settings(self.env, legacy_root=None)
        self.assertEqual((settings.seed, settings.free_vram_after_generation, settings.write_metadata),
                         ("fixed", False, True))

    def test_values_from_config(self):
        self.write_config({"seed": "random", "free_vram_after_generation": True, "write_metadata": False})
        settings = load_settings(self.env, legacy_root=None)
        self.assertEqual((settings.seed, settings.free_vram_after_generation, settings.write_metadata),
                         ("random", True, False))

    def test_invalid_values(self):
        for data, fragment in (({"seed": "sometimes"}, "seed"), ({"free_vram_after_generation": "yes"},
                                                                  "free_vram_after_generation")):
            with self.subTest(data=data):
                self.write_config(data)
                with self.assertRaises(ConfigError) as caught:
                    load_settings(self.env, legacy_root=None)
                self.assertIn(fragment, str(caught.exception))


class CancelOnClientStopTests(ConfigTestCase):
    def test_off_by_default(self):
        self.assertFalse(load_settings(self.env, legacy_root=None).cancel_on_client_stop)

    def test_config_and_environment(self):
        self.write_config({"cancel_on_client_stop": True})
        self.assertTrue(load_settings(self.env, legacy_root=None).cancel_on_client_stop)
        self.env["ANDESITO_CANCEL_ON_STOP"] = "0"
        self.assertFalse(load_settings(self.env, legacy_root=None).cancel_on_client_stop)
        self.write_config({})
        self.env["ANDESITO_CANCEL_ON_STOP"] = "1"
        self.assertTrue(load_settings(self.env, legacy_root=None).cancel_on_client_stop)


class UpdateConfigTests(ConfigTestCase):
    def test_creates_then_merges_and_keeps_other_keys(self):
        path = update_config(self.home, workflow="workflows/a.json", launcher="desktop")
        self.assertEqual(path, self.home / "config.json")
        update_config(self.home, launcher="none")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data, {"workflow": "workflows/a.json", "launcher": "none"})
        self.assertEqual(load_settings(self.env, legacy_root=None).launcher, "none")

    def test_rejects_invalid_values_without_writing(self):
        update_config(self.home, launcher="desktop")
        with self.assertRaises(ConfigError):
            update_config(self.home, launcher="docker")
        self.assertEqual(json.loads((self.home / "config.json").read_text(encoding="utf-8")), {"launcher": "desktop"})


if __name__ == "__main__":
    unittest.main()
