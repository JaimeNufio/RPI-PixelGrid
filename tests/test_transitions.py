"""Transitions between items (pixelgrid/transitions/) and how the manager runs them.

    .venv/bin/python -m unittest discover tests
"""
import random
import unittest
from unittest import mock

from PIL import Image

from pixelgrid.matrix import SIZE
from pixelgrid.transitions import TRANSITIONS
from pixelgrid.transitions.base import FrameBuffer
from tests.test_scheduler import FakeCanvas, FakeMatrix

RED = Image.new("RGB", (SIZE, SIZE), (200, 0, 0))
CHECKER = Image.new("RGB", (SIZE, SIZE))
CHECKER.putdata([(0, 0, 255) if (x + y) % 2 else (0, 255, 0) for y in range(SIZE) for x in range(SIZE)])


def max_diff(a, b):
    """Largest per-channel difference between two images (cheap to report, unlike a list diff)."""
    return max(abs(x - y) for pa, pb in zip(a.getdata(), b.getdata()) for x, y in zip(pa, pb))


def make(name, **opts):
    cls = TRANSITIONS[name]
    defaults = {"duration": 1.0, "glow": 0.7, "max_block": 16}
    return cls({k: v for k, v in {**defaults, **opts}.items() if k in cls.OPTIONS})


class EffectTest(unittest.TestCase):
    def test_every_frame_is_a_panel_sized_rgb_image(self):
        for name in TRANSITIONS:
            for p in (0, 0.1, 0.3, 0.5, 0.7, 0.99):
                img = make(name).render(RED, CHECKER, p)
                self.assertEqual((img.mode, img.size), ("RGB", (SIZE, SIZE)), (name, p))

    def test_fade_goes_through_black(self):
        t = make("fade")
        self.assertEqual(t.render(RED, CHECKER, 0).getpixel((5, 5)), (200, 0, 0))
        self.assertEqual(t.render(RED, CHECKER, 0.5).getextrema(), ((0, 0), (0, 0), (0, 0)))
        self.assertLessEqual(max_diff(t.render(RED, CHECKER, 0.9999), CHECKER), 1)   # rounding

    def test_wipe_reveals_left_to_right(self):
        t = make("wipe", glow=0)
        mid = t.render(RED, CHECKER, 0.5)
        self.assertEqual(mid.getpixel((2, 10)), CHECKER.getpixel((2, 10)))   # left: new
        self.assertEqual(mid.getpixel((61, 10)), (200, 0, 0))                # right: old
        self.assertEqual(t.render(RED, CHECKER, 0).getpixel((0, 0)), (200, 0, 0))

    def test_pixelate_is_blockiest_in_the_middle(self):
        t = make("pixelate", max_block=16)
        mid = t.render(CHECKER, CHECKER, 0.5)
        block = {mid.getpixel((x, y)) for x in range(16) for y in range(16)}
        self.assertEqual(len(block), 1)                          # one 16 x 16 block, one color
        self.assertEqual(t.render(RED, CHECKER, 0.01).getpixel((0, 0)), (200, 0, 0))
        self.assertEqual(max_diff(t.render(RED, CHECKER, 0.999), CHECKER), 0)

    def test_bad_options(self):
        with self.assertRaises(ValueError):
            make("pixelate", max_block=12)
        with self.assertRaises(ValueError):
            make("fade", duration=0)


class FrameBufferTest(unittest.TestCase):
    def test_set_fill_clear(self):
        buf = FrameBuffer()
        buf.SetPixel(3, 4, 10, 20, 30)
        buf.SetPixel(99, 0, 255, 255, 255)        # off the panel: ignored
        self.assertEqual(buf.image().getpixel((3, 4)), (10, 20, 30))
        buf.Fill(1, 2, 3)
        self.assertEqual(buf.image().getpixel((63, 63)), (1, 2, 3))
        buf.Clear()
        self.assertEqual(buf.image().getextrema(), ((0, 0), (0, 0), (0, 0)))


class ManagerTransitionTest(unittest.TestCase):
    def setUp(self):
        from pixelgrid import display_manager
        from pixelgrid.config import CONFIG_PATH, load_config
        with mock.patch.object(display_manager, "build_matrix", lambda *a: FakeMatrix()):
            self.dm = display_manager.DisplayManager(load_config(CONFIG_PATH.with_name("config.example.json")))

    def test_switching_items_plays_a_random_transition(self):
        dm = self.dm
        random.seed(1)
        self.assertTrue(dm._switch(dm.make_entry("snow", duration=5), "api", "test"))
        self.assertIsNone(dm._transition)                       # nothing was on before
        names = []
        for i in range(6):
            dm.activity.update(0.04)
            dm._shown = True   # the loop sets this once a frame is drawn
            self.assertTrue(dm._switch(dm.make_entry("clock" if i % 2 else "snow", duration=5), "api", "test"))
            self.assertIsNotNone(dm._transition)
            names.append(dm._transition[0].name)
            dm.canvas = FakeCanvas()
            dm.activity.update(0.04)
            self.assertTrue(dm._draw_transition())
        dm._end_current("test")
        self.assertTrue(set(names) <= set(TRANSITIONS))
        self.assertTrue(all(a != b for a, b in zip(names, names[1:])))   # never the same twice in a row

    def test_no_pool_means_no_transitions(self):
        dm = self.dm
        dm.config["manager"]["transitions"] = []
        dm._switch(dm.make_entry("snow", duration=5), "api", "test")
        dm.activity.update(0.04)
        dm._shown = True
        dm._switch(dm.make_entry("clock", duration=5), "api", "test")
        self.assertIsNone(dm._transition)

    def test_no_transition_from_an_item_never_shown(self):
        dm = self.dm
        dm._switch(dm.make_entry("tetris", duration=5), "api", "test")   # replaced before any frame
        dm._switch(dm.make_entry("snow", duration=5), "api", "test")
        self.assertIsNone(dm._transition)
        dm._end_current("test")


if __name__ == "__main__":
    unittest.main()
