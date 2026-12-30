"""The top row stays dark on every screen except debugging ones (selftest) and the mode LED.

    .venv/bin/python -m unittest discover tests
"""
import unittest
from unittest import mock

from pixelgrid.matrix import SIZE, TOP
from pixelgrid.transitions.base import FrameBuffer
from tests.test_scheduler import FakeMatrix


class TopRowTest(unittest.TestCase):
    def setUp(self):
        from pixelgrid import display_manager
        from pixelgrid.config import CONFIG_PATH, load_config
        config = load_config(CONFIG_PATH.with_name("config.example.json"))
        config["manager"]["transitions"] = []
        with mock.patch.object(display_manager, "build_matrix", lambda *a: FakeMatrix()):
            self.dm = display_manager.DisplayManager(config)

    def frame(self, activity, mode="standard", **entry):
        dm = self.dm
        dm.config["manager"]["mode"] = mode
        dm._switch(dm.make_entry(activity, duration=60, **entry), "api", "test")
        dm.canvas = FrameBuffer()
        dm.canvas.Fill(255, 255, 255)        # as if the screen lit every pixel
        dm._mask()
        img = dm.canvas.image()
        dm._end_current("test")
        return [img.getpixel((x, y)) for y in range(TOP) for x in range(SIZE)], img

    def test_screens_never_light_the_top_row(self):
        top, img = self.frame("snow")
        self.assertEqual(set(top), {(0, 0, 0)})
        self.assertEqual(img.getpixel((10, TOP)), (255, 255, 255))   # the row below is untouched

    def test_selftest_and_the_demo_led_may(self):
        top, _ = self.frame("selftest")
        self.assertEqual(set(top), {(255, 255, 255)})
        top, _ = self.frame("snow", mode="demo")
        self.assertEqual(top[SIZE - 1], (0, 0, 255))
        self.assertEqual(set(top[:-1]), {(0, 0, 0)})
        top, _ = self.frame("snow", mode="lock")
        self.assertEqual(top[SIZE - 1], (255, 0, 0))
        top, _ = self.frame("snow")
        self.assertEqual(set(top), {(0, 0, 0)})

    def test_tetris_board_starts_below_it(self):
        from pixelgrid.activities.tetris import TetrisActivity
        buf = FrameBuffer()
        TetrisActivity.draw_cell(buf, 0, 0, (200, 0, 0), (100, 0, 0))
        img = buf.image()
        self.assertEqual(img.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(img.getpixel((0, TOP)), (200, 0, 0))


if __name__ == "__main__":
    unittest.main()
