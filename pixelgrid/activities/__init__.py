"""Registry of display activities. Add new activities here."""
from pixelgrid.activities.christmas import ChristmasActivity
from pixelgrid.activities.clock import ClockActivity
from pixelgrid.activities.selftest import SelfTestActivity
from pixelgrid.activities.snow import SnowActivity
from pixelgrid.activities.stocks import StocksActivity
from pixelgrid.activities.tetris import TetrisActivity
from pixelgrid.activities.weather import WeatherActivity

ACTIVITIES = {cls.name: cls for cls in (SnowActivity, ClockActivity, SelfTestActivity, WeatherActivity, ChristmasActivity,
                                        TetrisActivity, StocksActivity)}


def configure(config):
    """Let activities derive config-driven parts (stock-market's screens) from the loaded config.
    Call once after loading config, before building or listing activities."""
    for cls in ACTIVITIES.values():
        cls.configure(config)
