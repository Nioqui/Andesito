import unittest

from comfyui_mcp.tray import COLORS, Watcher, dot_image


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.status = ("gray", "1 MCP server(s) running; ComfyUI is stopped.")
        self.notifications = []
        self.watcher = Watcher(read_status=lambda: self.status,
                               notify=lambda title, message: self.notifications.append((title, message)))

    def step(self, color, message="msg"):
        self.status = (color, message)
        return self.watcher.tick()

    def test_first_reading_sets_the_color_without_notifying(self):
        self.assertEqual(self.watcher.tick(), ("gray", "1 MCP server(s) running; ComfyUI is stopped."))
        self.assertEqual(self.notifications, [])

    def test_server_going_away_notifies_with_the_reason(self):
        self.watcher.tick()
        self.step("red", "No MCP server is running: the last one (pid 5) stopped unexpectedly after 10:00.")
        self.assertEqual(len(self.notifications), 1)
        title, message = self.notifications[0]
        self.assertIn("MCP server", title)
        self.assertIn("stopped unexpectedly", message)

    def test_each_transition_notifies_once_and_repeats_do_not(self):
        self.watcher.tick()
        self.step("green")
        self.step("green")
        self.step("yellow")
        self.step("green")
        self.step("gray")
        self.step("red")
        self.step("gray")
        titles = [title for title, _ in self.notifications]
        self.assertEqual(titles, ["ComfyUI is up", "Generating", "Image ready", "ComfyUI stopped",
                                  "MCP server stopped", "MCP server running"])

    def test_a_failing_reader_shows_red_without_crashing(self):
        def broken():
            raise OSError("disk gone")
        watcher = Watcher(read_status=broken, notify=lambda *a: None)
        color, message = watcher.tick()
        self.assertEqual(color, "red")
        self.assertIn("disk gone", message)


class DotImageTests(unittest.TestCase):
    def test_draws_a_dot_of_each_color(self):
        for color, rgb in COLORS.items():
            with self.subTest(color=color):
                image = dot_image(color, size=32)
                self.assertEqual(image.size, (32, 32))
                self.assertEqual(image.getpixel((16, 16))[:3], rgb)
                self.assertEqual(image.getpixel((0, 0))[3], 0)  # transparent corner


if __name__ == "__main__":
    unittest.main()
