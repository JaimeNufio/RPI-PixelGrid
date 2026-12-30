import unittest

from pixelgrid.button import Classifier


class ClassifierTest(unittest.TestCase):
    def setUp(self):
        self.c = Classifier(long_press=1.0)

    def test_short_press_fires_on_release(self):
        self.c.press(10.0)
        self.assertIsNone(self.c.tick(10.2))
        self.assertEqual(self.c.release(10.3), "short")

    def test_long_press_fires_once_while_held(self):
        self.c.press(10.0)
        self.assertIsNone(self.c.tick(10.9))
        self.assertEqual(self.c.tick(11.0), "long")
        self.assertIsNone(self.c.tick(12.0))
        self.assertIsNone(self.c.release(13.0))  # letting go after a long press does nothing

    def test_bounce_is_ignored(self):
        self.c.press(10.0)
        self.assertIsNone(self.c.release(10.005))

    def test_release_without_press(self):
        self.assertIsNone(self.c.release(5.0))

    def test_repeated_press_events_keep_first_start(self):
        self.c.press(10.0)
        self.c.press(10.8)
        self.assertEqual(self.c.tick(11.0), "long")


if __name__ == "__main__":
    unittest.main()
