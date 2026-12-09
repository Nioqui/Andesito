"""System tray dot for the MCP server: green, yellow, gray or red, with a notification on each change.

It is a separate process (`comfyui-mcp tray`) that reads the servers' state files, so the dot turns
red when a server stops instead of disappearing with it. Needs the optional `tray` extra
(pystray and Pillow).
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

COLORS = {"green": (46, 160, 67), "yellow": (210, 153, 34), "gray": (140, 140, 140), "red": (207, 34, 46)}


def dot_image(color: str, size: int = 64) -> Any:
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    margin = max(1, size // 8)
    ImageDraw.Draw(image).ellipse((margin, margin, size - margin - 1, size - margin - 1),
                                  fill=COLORS.get(color, COLORS["red"]) + (255,))
    return image


class Watcher:
    """Turns successive (color, message) readings into notifications, one per change."""

    def __init__(self, *, read_status: Callable[[], tuple[str, str]], notify: Callable[[str, str], None]) -> None:
        self._read_status, self._notify = read_status, notify
        self._last: tuple[str, str] | None = None

    def tick(self) -> tuple[str, str]:
        try:
            current = self._read_status()
        except Exception as exc:  # the dot must keep working even if reading fails
            current = ("red", f"Cannot read the server status: {exc}")
        previous, self._last = self._last, current
        if previous is not None and previous[0] != current[0]:
            self._notify(self._title(previous, current), current[1])
        return current

    @staticmethod
    def _title(previous: tuple[str, str], current: tuple[str, str]) -> str:
        before, after = previous[0], current[0]
        if after == "red":
            return "MCP server stopped"
        if before == "red":
            return "MCP server running"
        if after == "yellow":
            return "ComfyUI starting" if "starting" in current[1] else "Generating"
        if after == "green":
            return "ComfyUI is up" if before != "yellow" or "starting" in previous[1] else "Image ready"
        return "ComfyUI stopped"


def _open(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def run_tray(*, read_status: Callable[[], tuple[str, str]], output_dir: Path, log_dir: Path,
             interval: float = 3.0) -> None:
    """Show the dot until the user picks Quit. Blocks the calling (main) thread."""
    import pystray

    stop = threading.Event()
    state = {"message": "Starting..."}

    def quit_tray(icon: Any, item: Any) -> None:
        stop.set()
        icon.stop()

    icon = pystray.Icon("comfyui-mcp", dot_image("gray"), "ComfyUI MCP", menu=pystray.Menu(
        pystray.MenuItem(lambda item: state["message"], None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open images folder", lambda icon, item: _open(output_dir)),
        pystray.MenuItem("Open logs folder", lambda icon, item: _open(log_dir)),
        pystray.MenuItem("Quit", quit_tray)))
    watcher = Watcher(read_status=read_status, notify=lambda title, message: icon.notify(message, title))

    def loop(icon: Any) -> None:
        icon.visible = True
        while not stop.is_set():
            color, message = watcher.tick()
            state["message"] = message
            icon.icon = dot_image(color)
            icon.title = f"ComfyUI MCP: {message}"[:127]  # Windows tooltips are limited to 128 characters
            icon.update_menu()
            stop.wait(interval)

    icon.run(loop)
