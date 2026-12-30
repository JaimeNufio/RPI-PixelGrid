import io
import json
import unittest
from unittest import mock

from pixelgrid.activities import stocks


def fake_response(timestamps, closes):
    body = {"chart": {"result": [{"timestamp": timestamps,
                                  "indicators": {"quote": [{"close": closes}]}}], "error": None}}
    return io.BytesIO(json.dumps(body).encode())


class FetchTest(unittest.TestCase):
    def test_window_is_24h_before_the_newest_bar(self):
        day = 24 * 3600
        ts = [0, 1000, day + 500, day + 900, 2 * day]   # weekend-style gap is fine: window ends at the newest bar
        closes = [1.0, 2.0, None, 4.0, 5.0]
        with mock.patch("urllib.request.urlopen", return_value=fake_response(ts, closes)):
            bars = stocks.fetch_bars("TSLA", "5m", True)
        d = stocks.window(bars, day)
        self.assertEqual(d["ohlc"], [(4.0, 4.0, 4.0, 4.0), (5.0, 5.0, 5.0, 5.0)])   # no o/h/l: the close
        self.assertEqual(d["values"], [4.0, 5.0])   # bar at 1000 is older than 24h; None skipped
        self.assertEqual((d["base"], d["price"]), (4.0, 5.0))
        self.assertEqual(stocks.window(bars, None)["values"], [1.0, 2.0, 4.0, 5.0])   # 1mo/1y: everything

    def test_no_result_raises(self):
        body = io.BytesIO(json.dumps({"chart": {"result": None, "error": {"code": "Not Found"}}}).encode())
        with mock.patch("urllib.request.urlopen", return_value=body):
            with self.assertRaises(RuntimeError):
                stocks.fetch_bars("NOPE", "5m", True)


class LayoutTest(unittest.TestCase):
    def test_columns_cover_spikes_between_columns(self):
        values = [1.0] * 50 + [9.0] + [1.0] * 50
        cols = stocks.graph_columns(values, 8)
        self.assertEqual(len(cols), 8)
        self.assertEqual(max(hi for _, _, hi in cols), 9.0)
        self.assertEqual(cols[0][0], 1.0)
        self.assertEqual(cols[-1][0], 1.0)

    def test_candles_merge_bars(self):
        bars = [(1, 2, 0, 1.5), (1.5, 3, 1, 2), (2, 2.5, 0.5, 1), (1, 1, 1, 1)]
        self.assertEqual(stocks.candles(bars, 2), [(1, 3, 0, 2), (2, 2.5, 0.5, 1)])
        self.assertEqual(len(stocks.candles(bars, 16)), 4)   # never more candles than bars

    def test_columns_interpolate_short_series(self):
        cols = stocks.graph_columns([0.0, 10.0], 11)
        self.assertAlmostEqual(cols[5][0], 5.0)

    def test_symbols_and_display_names(self):
        self.assertEqual(stocks.parse_symbols("tsla, ^GSPC=S&P 500,,"), [("TSLA", "TSLA"), ("^GSPC", "S&P 500")])

    def configure(self, **section):
        cls = stocks.StocksActivity
        saved = (cls._startup, cls.STOCKS, cls.SCREENS, cls.OPTIONS)
        self.addCleanup(lambda: setattr(cls, "_startup", saved[0]) or setattr(cls, "STOCKS", saved[1])
                        or setattr(cls, "SCREENS", saved[2]) or setattr(cls, "OPTIONS", saved[3]))
        cls.configure({"activities": {"stock-market": section}})
        return cls

    def test_screens_per_symbol_in_ascending_range(self):
        cls = self.configure(symbols="TSLA,^GSPC=S&P 500", show_24h=True, show_candles=True,
                             show_1w=True, show_1mo=True, show_1y=True)
        self.assertEqual(cls.SCREENS, ("tsla-24h", "tsla-candles", "tsla-1w", "tsla-1mo", "tsla-1y",
                                       "gspc-24h", "gspc-candles", "gspc-1w", "gspc-1mo", "gspc-1y"))
        self.assertEqual(cls.STOCKS["gspc-1mo"], ("^GSPC", "S&P 500", "1mo"))
        self.assertEqual(cls.pair("gspc-1y"), "gspc")
        self.assertIn("tsla_1mo_seconds", cls.OPTIONS)

    def test_switched_off_ranges_make_no_screens(self):
        cls = self.configure(symbols="BTC-USD", show_24h=False, show_1y=True)   # missing show_*: off
        self.assertEqual(cls.SCREENS, ("btc-usd-1y",))
        self.assertEqual(cls.needs({"btc_usd_1y_seconds": None}), [("BTC-USD", "1d"), ("BTC-USD", "5m")])

    def test_long_ranges_end_at_the_latest_price(self):
        daily = [(0, (1, 1, 1, 1.0)), (100, (1, 2, 1, 2.0))]
        self.assertEqual(stocks.with_latest(daily, [(200, (3, 3, 3, 3.5))])[-1], (200, (3.5, 3.5, 3.5, 3.5)))
        self.assertEqual(stocks.with_latest(daily, [(50, (3, 3, 3, 3.5))]), daily)   # older: unchanged
        self.assertEqual(stocks.with_latest(daily, None), daily)

    def test_needs_skips_zeroed_screens_and_shares_sources(self):
        cls = self.configure(symbols="TSLA", show_24h=True, show_candles=True, show_1w=True)
        self.assertEqual(cls.needs({"tsla_24h_seconds": None, "tsla_candles_seconds": None,
                                    "tsla_1w_seconds": 0}), [("TSLA", "5m")])   # candles share 24h's bars

    def test_formats(self):
        self.assertEqual(stocks.format_price(345.821), "345.82")
        self.assertEqual(stocks.format_price(1234.5), "1234")
        self.assertEqual(stocks.format_change(-7.64), "-7.6%")
        self.assertEqual(stocks.format_change(12.4), "+12%")

    def test_boolean_option(self):
        self.assertFalse(stocks.boolean("false"))
        self.assertTrue(stocks.boolean(True))
        with self.assertRaises(ValueError):
            stocks.boolean("maybe")


if __name__ == "__main__":
    unittest.main()
