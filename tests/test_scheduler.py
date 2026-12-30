"""Rotation order (pixelgrid/scheduler.py), modes, and entries that play one screen.

    .venv/bin/python -m unittest discover tests
"""
import random
import unittest
from unittest import mock

from pixelgrid.scheduler import Rotation

ITEMS = [
    {"activity": "weather", "screen": "now", "group": "weather"},
    {"activity": "weather", "screen": "forecast", "group": "weather"},
    {"activity": "christmas", "screen": "snowflakes", "tags": ["clock"]},
    {"activity": "christmas", "screen": "christmas-lights"},
    {"activity": "tetris", "screen": "play-keep"},
    {"activity": "snow-clock", "tags": ["clock"]},
    {"activity": "selftest", "enabled": False},   # benched
]
NOW, FORECAST, PICKS = 0, 1, [0, 2, 3, 4, 5]   # 5 picks per round: the weather group + 4 singles


def take(order, n):
    return [order.next() for _ in range(n)]


class RotationTest(unittest.TestCase):
    def test_weather_pair_stays_together(self):
        seq = take(Rotation(ITEMS, shuffle=True, rng=random.Random(1)), 200)
        for a, b in zip(seq, seq[1:]):
            if a == NOW:
                self.assertEqual(b, FORECAST, "forecast must follow now")
            if b == FORECAST:
                self.assertEqual(a, NOW)
        self.assertNotIn(6, seq, "benched items don't play")

    def test_every_item_plays_once_per_round(self):
        seq = [i for i in take(Rotation(ITEMS, shuffle=True, rng=random.Random(2)), 400) if i != FORECAST]
        for start in range(0, len(seq) - len(PICKS) + 1, len(PICKS)):
            self.assertEqual(sorted(seq[start:start + len(PICKS)]), PICKS)

    def test_rounds_are_shuffled_and_never_repeat_back_to_back(self):
        seq = [i for i in take(Rotation(ITEMS, shuffle=True, rng=random.Random(3)), 400) if i != FORECAST]
        self.assertTrue(all(a != b for a, b in zip(seq, seq[1:])))
        rounds = {tuple(seq[k:k + len(PICKS)]) for k in range(0, len(seq) - len(PICKS) + 1, len(PICKS))}
        self.assertGreater(len(rounds), 5)

    def test_in_order_without_shuffle(self):
        self.assertEqual(take(Rotation(ITEMS, shuffle=False), 7), [0, 1, 2, 3, 4, 5, 0])

    def test_peek_matches_next(self):
        order = Rotation(ITEMS, shuffle=True, rng=random.Random(4))
        for _ in range(50):
            p = order.peek()
            self.assertEqual(order.peek(), p)
            self.assertEqual(order.next(), p)

    def test_tags_are_just_labels(self):
        items = [{"activity": "a", "tags": ["clock"]}, {"activity": "b"}, {"activity": "c", "tags": ["x"]}]
        self.assertEqual(take(Rotation(items), 6), [0, 1, 2, 0, 1, 2])

    def test_nothing_playable(self):
        with self.assertRaises(ValueError):
            Rotation([{"activity": "a", "enabled": False}]).peek()


class AvoidTest(unittest.TestCase):
    ACTIVE = [{"activity": n} for n in "abcd"]

    def test_avoided_pick_waits_for_later_in_the_round(self):
        order = Rotation(self.ACTIVE, shuffle=False)
        self.assertEqual(order.next(avoid={0}), 1)
        self.assertEqual([order.next() for _ in range(3)], [0, 2, 3])   # 0 still plays this round

    def test_borrows_from_the_next_round_when_only_a_repeat_is_left(self):
        order = Rotation(self.ACTIVE, shuffle=False)
        self.assertEqual([order.next() for _ in range(3)], [0, 1, 2])
        self.assertEqual(order.next(avoid={3}), 0)                       # borrowed
        self.assertEqual([order.next() for _ in range(4)], [3, 1, 2, 3])  # next round skips 0

    def test_repeat_only_when_nothing_else(self):
        order = Rotation([{"activity": "a"}], shuffle=True)
        self.assertEqual(order.next(avoid={0}), 0)

    def test_peeked_pick_is_redrawn_if_it_would_repeat(self):
        order = Rotation(self.ACTIVE, shuffle=True, rng=random.Random(5))
        p = order.peek()
        self.assertNotEqual(order.next(avoid={p}), p)
        self.assertIn(p, [order.next() for _ in range(3)])                # still plays this round

    def test_group_is_not_split(self):
        order = Rotation(ITEMS, shuffle=False)
        self.assertEqual(order.next(), NOW)
        self.assertEqual(order.next(avoid={FORECAST}), FORECAST)        # mid-group: always follows


class FakeCanvas:
    def Clear(self): pass
    def SetPixel(self, *a): pass


class FakeMatrix:
    def Clear(self): pass
    def CreateFrameCanvas(self): return FakeCanvas()
    def SwapOnVSync(self, c): return c


class ScreenEntryTest(unittest.TestCase):
    def setUp(self):
        from pixelgrid import display_manager
        from pixelgrid.config import CONFIG_PATH, load_config
        path = CONFIG_PATH.with_name("config.example.json")
        with mock.patch.object(display_manager, "build_matrix", lambda *a: FakeMatrix()):
            self.dm = display_manager.DisplayManager(load_config(path))

    def test_screen_zeroes_the_others(self):
        e = self.dm.make_entry("weather", screen="forecast")
        self.assertEqual(e["options"], {"now_seconds": 0, "forecast_seconds": None})
        self.assertEqual(e["screen"], "forecast")

    def test_unknown_screen(self):
        with self.assertRaises(ValueError):
            self.dm.make_entry("weather", screen="radar")
        with self.assertRaises(ValueError):
            self.dm.make_entry("clock", screen="now")

    def test_demo_mode_plays_rotation_items_for_a_few_seconds(self):
        item = {"activity": "weather", "screen": "now", "duration": 60}
        self.assertEqual(self.dm.rotation_entry(item)["duration"], 60)
        self.dm.config["manager"]["mode"] = "demo"
        self.assertEqual(self.dm.rotation_entry(item)["duration"], 5)
        self.assertEqual(self.dm.make_entry("weather", duration=120)["duration"], 120)   # API plays aren't

    def test_same_screen_never_twice_in_a_row(self):
        # tetris-clock shows the same screen as tetris play-keep, and snow-clock the same as
        # snow; a shuffle would put them back to back now and then without avoid.
        self.dm.config["manager"]["rotation"] = [
            {"activity": "tetris", "screen": "play-keep", "duration": 1},
            {"activity": "snow", "duration": 1},
            {"activity": "tetris-clock", "duration": 1},
            {"activity": "snow-clock", "duration": 1},
        ]
        self.dm._order = Rotation(self.dm.rotation(), shuffle=True, rng=random.Random(9))
        shown = []
        for i in range(60):
            if i % 7 == 3:   # now and then something is played over the API
                self.dm._switch(self.dm.make_entry("snow", duration=1), "api", "interrupted")
            else:
                self.dm._play_rotation("finished")
            cur = self.dm.current["_entry"]
            shown.append((self.dm.current["source"],
                          self.dm._screens(cur.get("preset") or cur["activity"], cur.get("screen"))))
        self.dm._end_current("shutdown")
        for (_, a), (source, b) in zip(shown, shown[1:]):
            if source == "rotation":   # an API play is the user's call; the rotation never repeats
                self.assertFalse(a & b, f"{a} twice in a row")

    def test_rotation_items_start_and_draw_in_manager_order(self):
        # The manager enters the activity before its widgets, then updates and draws. An activity
        # that asks its widgets where they are must wait for its first update (christmas-lights).
        for item in self.dm.rotation():
            if item["activity"] == "weather":
                continue   # would fetch from the network
            self.assertTrue(self.dm._switch(self.dm.rotation_entry(item), "rotation", "test"), item)
            for _ in range(3):
                self.dm.activity.update(0.04)
                for w in self.dm.widgets:
                    w.update(0.04)
                self.dm.activity.draw(FakeCanvas())
                for w in self.dm.widgets:
                    w.draw(FakeCanvas())
            self.dm._end_current("test")

    def test_example_rotation_is_valid(self):
        for item in self.dm.rotation():
            e = self.dm.rotation_entry(item)
            self.assertEqual(e["tags"], item.get("tags", []))


def FAKE_STOCK(symbol, source, extended):
    """Offline stand-in for stocks.fetch_bars."""
    return [(0, (1.0, 1.0, 1.0, 1.0)), (60, (1.0, 2.0, 1.0, 2.0))]


class ModeTest(unittest.TestCase):
    def setUp(self):
        from pixelgrid import display_manager
        from pixelgrid.config import CONFIG_PATH, load_config
        config = load_config(CONFIG_PATH.with_name("config.example.json"))
        config["manager"]["transitions"] = []
        with mock.patch.object(display_manager, "build_matrix", lambda *a: FakeMatrix()):
            self.dm = display_manager.DisplayManager(config)

    def play(self, **item):
        self.assertTrue(self.dm._switch(self.dm.rotation_entry(item), "rotation", "test"))

    def tearDown(self):
        self.dm._end_current("test")

    def test_long_press_cycles_standard_lock_demo_money(self):
        seen = []
        for _ in range(5):
            self.dm._cycle_mode()
            seen.append(self.dm.mode())
        self.assertEqual(seen, ["lock", "demo", "money", "standard", "lock"])

    def test_lock_cycles_the_current_activitys_screens(self):
        self.play(activity="christmas", screen="christmas-lights", duration=120,
                  widgets=[{"name": "clock", "options": {"top": -1}}])
        self.dm._cycle_mode()   # -> lock
        self.assertEqual(self.dm.current["duration"] // 1, 120)
        shown = []
        for _ in range(4):
            self.dm._play_rotation("finished")
            shown.append(self.dm.current["screen"])
            self.assertEqual(self.dm.current["duration"], 120)
            self.assertEqual([w["name"] for w in self.dm.current["widgets"]], ["clock"])
        self.assertEqual(shown, ["christmas-tree", "snowflakes", "christmas-lights", "christmas-tree"])

    def test_lock_on_a_single_screen_stays_up(self):
        self.play(activity="snow-clock", duration=120)
        self.dm._cycle_mode()
        self.assertIsNone(self.dm.current["duration"])

    def test_leaving_lock_for_demo(self):
        self.play(activity="weather", screen="now", duration=60, group="weather")
        self.dm._cycle_mode()   # lock
        self.dm._cycle_mode()   # demo: 5 s (already past: ends now)
        self.assertEqual(self.dm.current["duration"], 5)
        self.dm._play_rotation("finished")
        self.assertEqual(self.dm.current["source"], "rotation")

    def test_standard_and_demo_never_show_stocks(self):
        self.assertNotIn("stock-market", [i["activity"] for i in self.dm.rotation()])

    def test_money_mode_plays_each_screen_once_per_round(self):
        from pixelgrid.activities import stocks
        cfg = self.dm.config["activities"]["stock-market"]
        views = [v for v in stocks.VIEWS if cfg[f"show_{v}"]]
        screens = [f"{stocks.screen_name(s)}-{v}" for s, _ in stocks.parse_symbols(cfg["symbols"]) for v in views]
        self.assertEqual([i["screen"] for i in self.dm.money_rotation()], screens)
        self.dm._mode = "money"
        shown = []
        with mock.patch.object(stocks, "fetch_bars", side_effect=FAKE_STOCK):
            for _ in range(len(screens)):
                self.dm._play_rotation("finished")
                self.assertEqual(self.dm.current["activity"], "stock-market")
                self.assertEqual(self.dm.current["duration"], 30)
                shown.append(self.dm.current["screen"])
                sym, _, view = stocks.StocksActivity.STOCKS[shown[-1]]
                self.assertEqual(stocks.StocksActivity.needs(self.dm.activity.opts)[0],
                                 (sym, stocks.view_source(view)))   # one screen's data per play
        self.assertEqual(sorted(shown), sorted(screens))
        for k in range(0, len(shown), len(views)):   # each stock's screens back to back, ascending range
            self.assertEqual(shown[k:k + len(views)], [shown[k].rsplit("-", 1)[0] + "-" + v for v in views])

    def test_entering_and_leaving_money_ends_what_is_on(self):
        from pixelgrid.activities import stocks
        self.play(activity="snow-clock", duration=120)
        self.dm._mode = "demo"
        self.dm._cycle_mode()   # money: the snow-clock isn't a ticker, so it ends now
        self.assertEqual(self.dm.mode(), "money")
        self.assertLess(self.dm.current["duration"], 1)
        with mock.patch.object(stocks, "fetch_bars", side_effect=FAKE_STOCK):
            self.dm._play_rotation("finished")
            self.assertEqual(self.dm.current["activity"], "stock-market")
            self.dm._cycle_mode()   # standard: the ticker ends now
        self.assertEqual(self.dm.mode(), "standard")
        self.assertLess(self.dm.current["duration"], 1)
        self.dm._play_rotation("finished")
        self.assertNotEqual(self.dm.current["activity"], "stock-market")

    def test_mode_change_that_ends_the_item_cuts_without_a_transition(self):
        self.dm.config["manager"]["transitions"] = ["fade"]
        self.play(activity="snow-clock", duration=120)
        self.dm._shown = True
        self.dm._mode = "demo"
        self.dm._cycle_mode()   # money: ends the snow-clock now
        from pixelgrid.activities import stocks
        with mock.patch.object(stocks, "fetch_bars", side_effect=FAKE_STOCK):
            self.dm._play_rotation("finished")
            self.assertIsNone(self.dm._transition)
            self.dm.activity.update(0.1)
            self.dm._shown = True
            self.dm._play_rotation("finished")   # an ordinary switch afterwards still fades
            self.assertIsNotNone(self.dm._transition)

    def test_button_skip_cuts_but_api_skip_fades(self):
        self.dm.config["manager"]["transitions"] = ["fade"]
        self.play(activity="snow-clock", duration=120)
        self.dm._shown = True
        self.dm.button_action("skip")
        self.dm._schedule()
        self.assertIsNone(self.dm._transition)
        self.dm.activity.update(0.1)
        self.dm._shown = True
        self.dm.skip()   # POST /activity/skip
        self.dm._schedule()
        self.assertIsNotNone(self.dm._transition)

    def test_mode_change_that_keeps_the_item_leaves_transitions_alone(self):
        self.dm.config["manager"]["transitions"] = ["fade"]
        self.play(activity="christmas", screen="snowflakes", duration=120)
        self.dm._cycle_mode()   # lock: keeps playing
        self.assertFalse(self.dm._cut_next)

    def test_api_plays_keep_their_length(self):
        self.dm._switch(self.dm.make_entry("snow", duration=300), "api", "test")
        for _ in range(3):
            self.dm._cycle_mode()
            self.assertEqual(self.dm.current["duration"], 300)

    def test_demo_seconds_exclude_the_transition(self):
        self.dm.config["manager"]["transitions"] = ["fade"]
        self.dm.config["manager"]["mode"] = "demo"
        self.play(activity="snow-clock", duration=120)
        self.dm._shown = True
        self.play(activity="tetris-clock", duration=120)
        self.assertEqual(self.dm.current["duration"], 5 + self.dm._transition[0].duration)


class SeasonTest(unittest.TestCase):
    SEASONAL = [{"activity": "christmas", "screen": "snowflakes", "season": ["12-01", "01-06"]},
                {"activity": "snow-clock"}, {"activity": "tetris-clock"}]

    def played(self, day, n=30):
        import datetime
        order = Rotation(self.SEASONAL, shuffle=True, rng=random.Random(3),
                         today=lambda: datetime.date.fromisoformat(day))
        return set(take(order, n))

    def test_in_and_out_of_season(self):
        for day in ("2026-12-01", "2026-12-25", "2027-01-01", "2027-01-06"):
            self.assertIn(0, self.played(day), day)
        for day in ("2026-11-30", "2027-01-07", "2027-07-04"):
            self.assertNotIn(0, self.played(day), day)

    def test_season_ends_while_running(self):
        import datetime
        day = [datetime.date(2027, 1, 6)]
        order = Rotation(self.SEASONAL, shuffle=True, rng=random.Random(4), today=lambda: day[0])
        while order.peek() != 0:
            order.next()
        day[0] = datetime.date(2027, 1, 7)   # midnight passes between prefetch and the switch
        self.assertNotIn(0, take(order, 30))

    def test_everything_out_of_season_still_plays(self):
        import datetime
        order = Rotation([{"activity": "a", "season": ["12-01", "01-06"]}],
                         today=lambda: datetime.date(2027, 6, 1))
        self.assertEqual(take(order, 3), [0, 0, 0])

    def test_bad_season(self):
        for bad in ("12-01", ["12-01"], ["13-01", "01-06"], ["12-xx", "01-06"]):
            with self.assertRaises(ValueError):
                Rotation([{"activity": "a", "season": bad}])


if __name__ == "__main__":
    unittest.main()
