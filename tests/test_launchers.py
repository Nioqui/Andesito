import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from comfyui_mcp.config import Settings
from comfyui_mcp.runtime.launchers import LauncherError, launch_command


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return path


class LauncherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = Settings(home=self.root, config_path=self.root / "config.json", config_exists=False)
        self.env = {"LOCALAPPDATA": str(self.root / "Local"), "APPDATA": str(self.root / "Roaming")}

    def command(self, **changes):
        return launch_command(replace(self.settings, **changes), self.env, port=8188)

    def make_desktop(self):
        install = self.root / "Local" / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI"
        touch(install / "ComfyUI" / ".venv" / "Scripts" / "python.exe")
        touch(install / "ComfyUI" / "main.py")
        touch(self.root / "Roaming" / "Comfy Desktop" / "instance-model-paths" / "inst-1.yaml")
        return install

    def test_none_never_starts_comfyui(self):
        self.make_desktop()
        self.assertIsNone(self.command(launcher="none"))

    def test_auto_uses_desktop_when_installed_and_nothing_otherwise(self):
        self.assertIsNone(self.command(launcher="auto"))
        install = self.make_desktop()
        command, cwd = self.command(launcher="auto", extra_args=["--lowvram"])
        self.assertEqual(cwd, install)
        self.assertEqual(command[-1], "--lowvram")

    def test_desktop_missing_is_an_error(self):
        with self.assertRaises(LauncherError) as caught:
            self.command(launcher="desktop")
        self.assertIn("ComfyUI Desktop", str(caught.exception))

    def test_portable_command(self):
        portable = self.root / "ComfyUI_windows_portable"
        python = touch(portable / "python_embeded" / "python.exe")
        touch(portable / "ComfyUI" / "main.py")
        command, cwd = self.command(launcher="portable", comfyui_path=portable, extra_args=["--cpu"])
        self.assertEqual(cwd, portable)
        self.assertEqual(command, [str(python), "-s", str(Path("ComfyUI") / "main.py"), "--windows-standalone-build",
                                   "--listen", "127.0.0.1", "--port", "8188", "--cpu"])

    def test_portable_names_the_missing_file(self):
        portable = self.root / "portable"
        touch(portable / "ComfyUI" / "main.py")
        with self.assertRaises(LauncherError) as caught:
            self.command(launcher="portable", comfyui_path=portable)
        self.assertIn("python_embeded", str(caught.exception))
        with self.assertRaises(LauncherError) as caught:
            self.command(launcher="portable")
        self.assertIn("comfyui_path", str(caught.exception))

    def test_manual_finds_the_folder_venv(self):
        folder = self.root / "ComfyUI"
        touch(folder / "main.py")
        python = touch(folder / "venv" / "Scripts" / "python.exe")
        command, cwd = self.command(launcher="manual", comfyui_path=folder)
        self.assertEqual(cwd, folder)
        self.assertEqual(command, [str(python), "main.py", "--listen", "127.0.0.1", "--port", "8188"])

    def test_manual_prefers_the_configured_python(self):
        folder = self.root / "ComfyUI"
        touch(folder / "main.py")
        touch(folder / ".venv" / "Scripts" / "python.exe")
        python = touch(self.root / "conda" / "python.exe")
        command, _ = self.command(launcher="manual", comfyui_path=folder, comfyui_python=python)
        self.assertEqual(command[0], str(python))

    def test_manual_without_python_or_main_fails_clearly(self):
        folder = self.root / "ComfyUI"
        touch(folder / "main.py")
        with self.assertRaises(LauncherError) as caught:
            self.command(launcher="manual", comfyui_path=folder)
        self.assertIn("comfyui_python", str(caught.exception))
        with self.assertRaises(LauncherError) as caught:
            self.command(launcher="manual", comfyui_path=self.root / "empty")
        self.assertIn("main.py", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
