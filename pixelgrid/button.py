"""Hardware push button: a momentary switch between a GPIO pin and GND.

Config "manager" -> "button":
    {"gpio": 25, "chip": "/dev/gpiochip0", "long_press": 1.0,
     "short": "skip", "long": "mode"}

The pin uses the Pi's internal pull-up, so it reads high when idle and low while
pressed. A press shorter than `long_press` seconds fires the "short" action when
the button is let go; holding it for `long_press` seconds fires the "long" action
right then (no need to let go), once per press.

Actions (DisplayManager.button_action()): "skip", "mode" (next mode: standard -> lock -> demo),
"restart", "play:<activity or preset>", or null / "none".

Uses the gpiod character-device API (pip package `gpiod`), so it doesn't touch the
matrix library's memory-mapped GPIO and needs no root (the user is in the `gpio` group).
"""
import threading
import time
from datetime import timedelta

DEBOUNCE = 0.02     # s: ignore contact bounce shorter than this (kernel debounce + our own check)
POLL = 0.05         # s: how often a held button is checked against long_press


class Classifier:
    """Turns press/release events into "short"/"long" (no hardware; unit-testable)."""

    def __init__(self, long_press):
        self.long_press = float(long_press)
        self.down_at = None     # when the current press started
        self.fired_long = False

    def press(self, t):
        if self.down_at is None:
            self.down_at, self.fired_long = t, False

    def release(self, t):
        """Returns "short" for a completed short press, else None."""
        if self.down_at is None:
            return None
        held, self.down_at = t - self.down_at, None
        if self.fired_long or held < DEBOUNCE:
            return None
        return "short" if held < self.long_press else None

    def tick(self, t):
        """Call while waiting; returns "long" once when the press has been held long enough."""
        if self.down_at is not None and not self.fired_long and t - self.down_at >= self.long_press:
            self.fired_long = True
            return "long"
        return None


class Button:
    def __init__(self, cfg, on_press):
        """on_press("short" | "long") runs on the button thread; keep it quick."""
        self.gpio = int(cfg.get("gpio", 25))
        self.chip = cfg.get("chip", "/dev/gpiochip0")
        self.classifier = Classifier(cfg.get("long_press", 1.0))
        self.on_press = on_press
        self._stop = threading.Event()
        self._req = None
        self._thread = None

    def start(self):
        """Claim the pin and start listening. Raises if gpiod is missing or the pin is busy."""
        import gpiod
        from gpiod.line import Bias, Direction, Edge
        self._req = gpiod.request_lines(self.chip, consumer="pixelgrid-button", config={
            self.gpio: gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP, active_low=True,
                                          edge_detection=Edge.BOTH,
                                          debounce_period=timedelta(seconds=DEBOUNCE))})
        self._thread = threading.Thread(target=self._run, name="button", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        if self._req:
            self._req.release()
            self._req = None

    def _fire(self, kind):
        try:
            self.on_press(kind)
        except Exception as e:
            print(f"Button: {kind} press action failed: {e}", flush=True)

    def _run(self):
        from gpiod.line import Value
        from gpiod.edge_event import EdgeEvent
        c = self.classifier
        if self._req.get_value(self.gpio) == Value.ACTIVE:
            c.press(time.monotonic())   # held at startup: count from now
        while not self._stop.is_set():
            if self._req.wait_edge_events(timedelta(seconds=POLL)):
                for ev in self._req.read_edge_events():
                    now = time.monotonic()  # monotonic, like the kernel's default event clock, but simpler
                    if ev.event_type == EdgeEvent.Type.FALLING_EDGE:   # active_low: falling = released
                        if c.release(now) == "short":
                            self._fire("short")
                    else:
                        c.press(now)
            if c.tick(time.monotonic()) == "long":
                self._fire("long")
