"""DisplayManager: owns the matrix, runs one activity at a time, and decides what plays next.

Scheduling (service):
  - Each item plays for its duration, or indefinitely if it has none.
  - An indefinite item gives way as soon as something is waiting in the queue.
  - When an item ends, the next queue item plays; if the queue is empty, what comes
    next depends on the mode (mode(): config "manager" -> "mode", cycled by a long press
    of the hardware button, pixelgrid/button.py; remembered across restarts):
      standard  a shuffled queue over config "manager" -> "rotation" (pixelgrid/scheduler.py):
                every item once per round, each for its own "duration"; a "group" (weather
                now + forecast) plays back to back.
      demo      the same queue, every item for DEMO_SECONDS (plus its transition);
                top-right LED blue.
      lock      stays on the activity that was playing when lock began and cycles its
                screens (its rotation items, else its SCREENS) every LOCK_SECONDS; one
                with a single screen just stays up. Top-right LED red.
      money     a shuffled queue of its own over stock-market's screens (one per symbol in
                activities.stock-market.symbols; money_rotation()), each for
                manager.money_seconds. Only this mode shows them. Top-right LED green.
    A mode change applies to what's on now too (it gets the new mode's length, measured
    from when it started). API/queue plays and the selftest keep their own length. When
    that ends what's on, the switch is a hard cut (no transition).
  - interject() (HTTP PUT /activity) takes over immediately; when it ends, the
    queue resumes.

Between two items, a transition (pixelgrid/transitions/) picked at random from config
"manager" -> "transitions" blends a still of the outgoing screen into the incoming one.

An entry is an activity plus optional widgets drawn on top of it:
    {"activity": "snow", "options": {...}, "duration": 60,
     "widgets": [{"name": "clock", "options": {"top": 4}}], "preset": None, "screen": None}
"screen" plays just that one of the activity's SCREENS (the others' "<screen>_seconds"
are set to 0 in options).
A preset (config "presets") is a named activity + widgets combination, usable
anywhere an activity name is (API, queue, rotation, run.py).

All matrix and activity work happens on the frame-loop thread. Other threads
(the HTTP API) only call interject(), skip(), notify_queue() and snapshot().
"""
import queue
import random
import signal
import threading
import time
import traceback
from datetime import datetime, timedelta
from types import SimpleNamespace

from pixelgrid.matrix import SIZE, TOP, build_matrix
from pixelgrid.scheduler import Rotation
from pixelgrid.transitions import TRANSITIONS
from pixelgrid.transitions.base import FrameBuffer, blit
from pixelgrid.activities import ACTIVITIES, configure
from pixelgrid.widgets import WIDGETS

MODES = ("standard", "lock", "demo", "money")   # a long press of the button steps through these in order
DEMO_SECONDS = 5.0    # demo mode: every screen plays this long, not counting its transition
LOCK_SECONDS = 120.0  # lock mode: each screen of the locked activity plays this long
MODE_LED = (63, 0)    # this pixel (top-right) shows the mode, on top of everything:
MODE_COLORS = {"demo": (0, 0, 255), "lock": (255, 0, 0), "money": (0, 255, 0)}   # standard: nothing
MONEY_ACTIVITY = "stock-market"   # money mode plays this activity, once per symbol
MONEY_SECONDS = 30.0  # money mode: each symbol plays this long, unless manager.money_seconds says otherwise
TRANSITION_FPS = 30   # frame rate while a transition plays (some activities draw at 2 fps)
PREFETCH_LEAD = 60.0  # seconds before a timed item ends to warm the next item's data
READY_WAIT = 20.0     # longest the current item is held while the next one has no data yet


class DisplayManager:
    def __init__(self, config, store=None, registry=ACTIVITIES, widget_registry=WIDGETS):
        self.config = config
        self.store = store
        self.registry = registry
        configure(config)   # config-driven screens (stock-market: one per symbol)
        self.widget_registry = widget_registry
        self.presets = config.get("presets", {})
        display = config["display"]
        self.default_fps = float(display["fps"])
        self.bad_pixels = ([tuple(p) for p in display.get("bad_pixels", [])]
                           if display.get("mask_bad_pixels", True) else [])
        self.matrix = build_matrix(SimpleNamespace(brightness=display["brightness"],
                                                   mapping=display["mapping"],
                                                   slowdown=display["slowdown"]),
                                   display.get("matrix_options", {}))
        self.canvas = self.matrix.CreateFrameCanvas()
        self.activity = None
        self.widgets = []
        self.current = None              # what's playing, for snapshot(); guarded by _lock
        self._lock = threading.Lock()
        self._commands = queue.Queue()   # from API threads to the frame loop
        self.queue_waiting = threading.Event()
        self._stop = False
        self._order = Rotation(self.rotation(), bool(config.get("manager", {}).get("shuffle")))
        self._money_items = self._make_money_rotation()   # built once, so its indices stay put
        self._money_order = Rotation(self._money_items, bool(config.get("manager", {}).get("shuffle")))
        self._transition = None          # (Transition, still of the outgoing screen, start time)
        self._shown = False              # the current item has drawn at least one frame
        self._last_transition = None
        self._cut_next = False           # the next switch skips its transition (a mode change forced it)
        self._prefetched_for = None      # _t0 of the item whose successor was already prefetched
        self._waiting_since = None       # when we started holding the current item for the next one's data
        self.restart_requested = False
        self._pending_resume = None  # item to resume after the startup selftest
        # Mode picked with the button (None = follow config manager.mode). It survives
        # restarts until config manager.mode itself is edited.
        saved = store.meta_get("mode") if store else None
        self._mode = (saved["value"] if isinstance(saved, dict) and saved.get("value") in MODES
                      and saved.get("config") == self._config_mode() else None)
        self._lock_pool = []   # lock mode: the locked activity's screens (entries), in order
        self._lock_index = -1  # ... and the one playing (the next is +1)
        if self.mode() == "lock" and store and (locked := store.meta_get("lock")):
            try:
                self._lock_on(locked, start=True)
            except (KeyError, ValueError, TypeError) as e:
                print(f"Manager: can't restore the lock ({e}); locking on the first screen instead", flush=True)
        self.started_at = datetime.now().isoformat(timespec="seconds")

    # ---- requests (validated anywhere, executed on the frame loop) ----

    def available(self):
        return sorted(set(self.registry) | set(self.presets))

    def make_entry(self, name, options=None, duration=None, widgets=None, screen=None):
        """Validate a request to play an activity or preset. Returns a normalized entry:
        {"activity", "preset", "options", "duration", "widgets": [{"name", "options"}], "screen"}.
        options hold only overrides; config defaults are merged in at play time.
        widgets=None means the preset's widgets (or none); [] means no widgets.
        screen = play only that screen (the others are set to 0 seconds in options)."""
        if not name:
            raise ValueError("'activity' is required")
        preset = None
        if name in self.presets:
            preset, p = name, self.presets[name]
            name = p.get("activity")
            if name not in self.registry:
                raise ValueError(f"preset {preset!r} uses unknown activity {name!r}")
            options = {**p.get("options", {}), **(options or {})}
            if widgets is None:
                widgets = p.get("widgets", [])
        elif name not in self.registry:
            raise ValueError(f"unknown activity {name!r}; available: {', '.join(self.available())}")
        if options is None:
            options = {}
        if not isinstance(options, dict):
            raise ValueError("'options' must be an object")
        if screen is not None:
            cls = self.registry[name]
            if screen not in cls.SCREENS:
                raise ValueError(f"{name} has no screen {screen!r}"
                                 + (f"; screens: {', '.join(cls.SCREENS)}" if cls.SCREENS else " (it has only one)"))
            options = {**options, **{cls.screen_option(s): (None if s == screen else 0) for s in cls.SCREENS}}
        if duration is not None:
            try:
                duration = float(duration)
            except (TypeError, ValueError):
                raise ValueError("'duration' must be a number of seconds, or null") from None
            if duration <= 0:
                raise ValueError("'duration' must be > 0, or null to run until replaced")
        self.registry[name](self._merged(self.registry[name], options))  # raises ValueError if invalid
        widget_list = self._normalize_widgets(widgets or [])
        for w in widget_list:
            self._build_widget(w)  # raises ValueError if invalid
        return {"activity": name, "preset": preset, "options": options, "duration": duration,
                "widgets": widget_list, "screen": screen}

    def _normalize_widgets(self, widgets):
        if not isinstance(widgets, list):
            raise ValueError("'widgets' must be a list of names or {\"name\", \"options\"} objects")
        out = []
        for w in widgets:
            if isinstance(w, str):
                w = {"name": w}
            if not isinstance(w, dict) or not w.get("name"):
                raise ValueError("each widget must be a name or an object with a 'name'")
            if w["name"] not in self.widget_registry:
                raise ValueError(f"unknown widget {w['name']!r}; available: {', '.join(sorted(self.widget_registry))}")
            opts = w.get("options") or {}
            if not isinstance(opts, dict):
                raise ValueError(f"widget {w['name']!r}: 'options' must be an object")
            out.append({"name": w["name"], "options": opts})
        return out

    def _merged(self, cls, overrides):
        return {**cls.defaults(self.config), **overrides}

    def _build_widget(self, w):
        cls = self.widget_registry[w["name"]]
        return cls(self._merged(cls, w["options"]))

    def transitions(self):
        """Names in config manager.transitions (the random pool; [] = no transitions)."""
        names = self.config.get("manager", {}).get("transitions") or []
        unknown = [n for n in names if n not in TRANSITIONS]
        if unknown:
            raise ValueError(f"unknown transition(s) {', '.join(unknown)}; available: {', '.join(sorted(TRANSITIONS))}")
        return list(names)

    def make_transition(self, name):
        cls = TRANSITIONS[name]
        return cls(self._merged(cls, {}))   # raises ValueError if its config is invalid

    def _pick_transition(self):
        """A random transition from the pool, not the same as last time when there's a choice."""
        pool = self.transitions()
        if not pool:
            return None
        name = random.choice([n for n in pool if n != self._last_transition] or pool)
        self._last_transition = name
        return self.make_transition(name)

    def _snapshot(self):
        """A still of what's on the panel now (activity + widgets), or None if nothing has been
        shown yet (an item replaced before its first frame: activities may not be ready to
        draw before their first update)."""
        if self.activity is None or not self._shown:
            return None
        buf = FrameBuffer()
        try:
            self.activity.draw(buf)
            for w in self.widgets:
                w.draw(buf)
            image = buf.image()
            if self._transition is not None:  # skipped mid-transition: start from the blend on screen
                tr, old, t0 = self._transition
                image = tr.render(old, image, min(1.0, (time.monotonic() - t0) / tr.duration))
        except Exception:
            traceback.print_exc()
            return None
        return image

    def _mask(self):
        """After drawing: keep the top TOP rows dark (unless a debugging screen uses them),
        black out bad pixels, then light the mode LED over everything."""
        if not self.activity or not self.activity.USE_TOP_ROW:
            for y in range(TOP):
                for x in range(SIZE):
                    self.canvas.SetPixel(x, y, 0, 0, 0)
        if not self.activity or self.activity.MASK_BAD_PIXELS:
            for x, y in self.bad_pixels:
                self.canvas.SetPixel(x, y, 0, 0, 0)
        color = MODE_COLORS.get(self.mode())
        if color:
            self.canvas.SetPixel(*MODE_LED, *color)

    def _draw_transition(self):
        """Draw the running transition's frame; False when none is running (or it just ended)."""
        if self._transition is None:
            return False
        tr, old, t0 = self._transition
        p = (time.monotonic() - t0) / tr.duration
        if p >= 1:
            self._transition = None
            return False
        try:
            buf = FrameBuffer()
            self.activity.draw(buf)
            for w in self.widgets:
                w.draw(buf)
            blit(self.canvas, tr.render(old, buf.image(), p))
        except Exception:
            print(f"Manager: transition {tr.name} failed; skipping it:", flush=True)
            traceback.print_exc()
            self._transition = None
            self.canvas.Clear()
            return False
        return True

    def interject(self, entry):
        """Play entry right away, replacing whatever is on (thread-safe)."""
        self._commands.put(("play", entry))

    def skip(self, cut=False):
        """End the current item and move on to the next (thread-safe). cut: no transition
        (the button: a press should feel immediate)."""
        self._commands.put(("skip", cut))

    def notify_queue(self):
        """Tell the frame loop the queue changed (thread-safe)."""
        self.queue_waiting.set()

    def snapshot(self):
        """What's playing right now (thread-safe)."""
        with self._lock:
            if self.current is None:
                return {"activity": None, "mode": self.mode()}
            cur = {k: v for k, v in self.current.items() if not k.startswith("_")}
            cur["mode"] = self.mode()
            if cur["duration"] is not None:
                cur["remaining"] = round(max(0.0, cur["duration"] - (time.monotonic() - self.current["_t0"])), 1)
            return cur

    def stop(self, *_):
        """Finish after the current frame (also the SIGTERM handler)."""
        self._stop = True

    def request_restart(self):
        """Stop cleanly and tell the entry point to exit with RESTART_EXIT_CODE, which
        systemd (Restart=on-failure) answers by starting a fresh process with the latest
        code and config (thread-safe)."""
        self.restart_requested = True
        self._stop = True

    # ---- switching (frame-loop thread only) ----

    def _switch(self, entry, source, reason):
        name = entry["activity"]
        label = (entry.get("preset") or name) + (f" ({entry['screen']})" if entry.get("screen") else "")
        widget_list = entry.get("widgets") or []
        try:
            new = self.registry[name](self._merged(self.registry[name], entry["options"]))
            new.duration = entry["duration"]  # lets activities with screens split the time
            new_widgets = [self._build_widget(w) for w in widget_list]
            new.widgets = new_widgets  # lets an activity work around what's drawn over it
        except (KeyError, ValueError) as e:
            print(f"Manager: can't play {label!r}: {e}", flush=True)
            return False
        still = self._snapshot()   # the outgoing screen, for a transition into the new one
        self._end_current(reason)
        started = []
        try:
            for part in [new, *new_widgets]:
                part.enter()
                started.append(part)
        except Exception:
            print(f"Manager: {label} failed to start:", flush=True)
            traceback.print_exc()
            for part in started:
                part.stop_workers()
            new.stop_workers()
            return False
        self.activity = new
        self.widgets = new_widgets
        self._waiting_since = None
        self._transition = None
        self._shown = False
        cut, self._cut_next = self._cut_next, False
        if still is not None and not cut:
            try:
                tr = self._pick_transition()
            except ValueError as e:
                print(f"Manager: no transition ({e})", flush=True)
                tr = None
            if tr is not None:
                self._transition = (tr, still, time.monotonic())
        duration = entry["duration"]
        if source == "rotation" and self.demo_mode() and duration is not None and self._transition:
            duration += self._transition[0].duration   # demo's few seconds start after the transition
        history_id = (self.store.history_start(name, entry["options"], duration, source,
                                               widgets=widget_list, preset=entry.get("preset"))
                      if self.store else None)
        t0 = time.monotonic()
        with self._lock:
            self.current = {
                "activity": name, "preset": entry.get("preset"), "screen": entry.get("screen"),
                "tags": entry.get("tags", []), "widgets": widget_list,
                "options": entry["options"], "duration": duration, "source": source,
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "ends_at": (datetime.now() + timedelta(seconds=duration)).isoformat(timespec="seconds")
                           if duration is not None else None,
                "_t0": t0, "_history": history_id, "_entry": entry,
                # where the item originally came from (survives being resumed after restarts)
                "_origin": entry.get("origin") or source,
            }
        shown = label + (f" + {', '.join(w['name'] for w in widget_list)}" if widget_list and not entry.get("preset") else "")
        print(f"Manager: now playing {shown} ({source}, "
              + ("until replaced" if duration is None else f"{duration:g}s") + ")"
              + (f" via {self._transition[0].name}" if self._transition else ""), flush=True)
        return True

    def _end_current(self, reason):
        if self.activity is None:
            return
        for part in [self.activity, *self.widgets]:
            try:
                part.exit()
            except Exception:
                traceback.print_exc()
            part.stop_workers()
        self.widgets = []
        if self.store and self.current and self.current["_history"] is not None:
            self.store.history_end(self.current["_history"], reason)
        self.activity = None
        with self._lock:
            self.current = None

    def _next(self, reason):
        """Play the item saved by a requested restart, else the next queue item,
        else the next rotation item."""
        if self._resume(reason):
            return
        while self.store and (item := self.store.queue_pop()) is not None:
            if self._switch(item, "queue", reason):
                return
        self._play_rotation(reason)

    def rotation(self):
        """Config manager.rotation as [{"activity", "duration"?, "options"?, "widgets"?, "screen"?,
        "tags"?, "group"?, "enabled"?, "season"?}]. A bare name is shorthand for {"activity": name} (plays until replaced)."""
        items = self.config.get("manager", {}).get("rotation") or ["snow-clock" if "snow-clock" in self.presets
                                                                    else sorted(self.registry)[0]]
        return [{"activity": i} if isinstance(i, str) else i for i in items]

    def money_rotation(self):
        """Money mode's items: one per stock-market screen (a line chart then a candles screen
        per symbol in activities.stock-market.symbols), each playing manager.money_seconds and
        grouped per stock so the pair plays back to back. Made at startup."""
        return self._money_items

    def _make_money_rotation(self):
        cls = self.registry.get(MONEY_ACTIVITY)
        if cls is None:
            return []
        seconds = self.config.get("manager", {}).get("money_seconds", MONEY_SECONDS)
        # Each stock's screens share a group, so its candles always follow its line chart.
        return [{"activity": MONEY_ACTIVITY, "screen": screen, "duration": seconds, "tags": ["money"],
                 "group": cls.pair(screen)}
                for screen in cls.SCREENS]

    def _pool(self):
        """(items, order) the rotation draws from in this mode: money mode has its own."""
        if self.mode() == "money":
            return self.money_rotation(), self._money_order
        return self.rotation(), self._order

    def mode(self):
        """"standard", "lock", "demo" or "money": set by the button (cycle_mode(), remembered across
        restarts), else config manager.mode."""
        return self._mode or self._config_mode()

    def demo_mode(self):
        return self.mode() == "demo"

    def _config_mode(self):
        m = self.config.get("manager", {})
        mode = m.get("mode") or ("demo" if m.get("demo") else "standard")   # "demo": before modes
        if mode not in MODES:
            raise ValueError(f"manager.mode must be one of {', '.join(MODES)}, not {mode!r}")
        return mode

    def cycle_mode(self):
        """Step to the next mode (thread-safe); the frame loop applies it on its next frame."""
        self._commands.put(("mode", None))

    def _cycle_mode(self):
        """Switch to the next mode on the fly (frame-loop thread), including what's on now."""
        previous = self.mode()
        mode = MODES[(MODES.index(previous) + 1) % len(MODES)]
        if mode == "money" and not self._money_items:
            mode = MODES[(MODES.index(mode) + 1) % len(MODES)]   # no symbols configured: skip it
        self._mode = mode
        if self.store:
            self.store.meta_set("mode", {"value": mode, "config": self._config_mode()})
        print(f"Manager: {mode} mode", flush=True)
        cur = self.current
        if cur is None:
            return
        ours = cur["source"] in ("rotation", "lock")   # API/queue plays and the selftest keep their length
        elapsed = time.monotonic() - cur["_t0"]
        if ours and (mode == "money" or previous == "money"):
            self._set_duration(elapsed)   # into or out of money mode: what's on belongs to the other pool
        elif mode == "lock":
            single = self._lock_on(cur["_entry"])
            if ours:
                self._set_duration(None if single else elapsed + LOCK_SECONDS)
        elif ours and mode == "demo":
            self._set_duration(max(DEMO_SECONDS, elapsed))   # past that already: move on now
        elif ours:   # standard: the screen's own rotation length (moves on now if it's past that)
            self._set_duration(cur["_entry"].get("rotation_duration", LOCK_SECONDS))
        # If that ended what's on, the switch it forces is a hard cut: a button press should
        # feel immediate, not wait out a transition (button skips cut too, see button_action()).
        if cur["duration"] is not None and time.monotonic() - cur["_t0"] >= cur["duration"]:
            self._cut_next = True

    def _set_duration(self, duration):
        """Change how long the current item plays (counted from when it started)."""
        cur = self.current
        if duration is not None:
            duration = round(duration, 3)
        ends = (None if duration is None else
                (datetime.now() + timedelta(seconds=duration - (time.monotonic() - cur["_t0"])))
                .isoformat(timespec="seconds"))
        with self._lock:
            cur["duration"], cur["ends_at"] = duration, ends
        self.activity.duration = duration
        self._prefetched_for = None  # recheck the prefetch lead against the new end

    def _lock_on(self, entry, start=False):
        """Lock mode: cycle the screens of the activity (or preset) `entry` plays. They're its
        items in config manager.rotation if it has any, else its SCREENS, else just `entry`.
        start: `entry` is what plays first (after a restart). True if there's only one screen."""
        name = entry.get("preset") or entry["activity"]
        items = [i for i in self.rotation() if i.get("activity") == name]
        if items:
            pool = [self._rotation_item_entry(i) for i in items]
        else:
            cls = self.registry[entry["activity"]]
            pool = [self.make_entry(name, entry.get("options"), None, entry.get("widgets"), s)
                    for s in (cls.SCREENS or (entry.get("screen"),))]
        for e in pool:
            e["duration"] = LOCK_SECONDS if len(pool) > 1 else None
        here = next((k for k, e in enumerate(pool) if e.get("screen") == entry.get("screen")), 0)
        self._lock_pool, self._lock_index = pool, here - 1 if start else here
        if self.store:
            self.store.meta_set("lock", {k: v for k, v in entry.items() if k != "origin"})
        print(f"Manager: locked on {name} ({len(pool)} screen{'s' if len(pool) != 1 else ''})", flush=True)
        return len(pool) == 1

    def _lock_next(self, consume):
        k = (self._lock_index + 1) % len(self._lock_pool)
        if consume:
            self._lock_index = k
        return dict(self._lock_pool[k])

    def check_button_action(self, action):
        """Raise ValueError if button_action(action) couldn't run."""
        if action in (None, "", "none", "skip", "mode", "restart"):
            return
        if isinstance(action, str) and action.startswith("play:"):
            self.make_entry(action[len("play:"):])
            return
        raise ValueError(f"unknown button action {action!r} (skip, mode, restart, play:<name>, none)")

    def button_action(self, action):
        """Run a config manager.button action (thread-safe): "skip", "mode" (next mode), "restart",
        "play:<activity or preset>", or None/"none"."""
        if action in (None, "", "none"):
            return
        if action == "skip":
            self.skip(cut=True)   # button presses switch with a hard cut, no transition
        elif action == "mode":
            self.cycle_mode()
        elif action == "restart":
            self.request_restart()
        elif isinstance(action, str) and action.startswith("play:"):
            self.interject(self.make_entry(action[len("play:"):]))
        else:
            raise ValueError(f"unknown button action {action!r}")

    def rotation_entry(self, item):
        """The entry a rotation item plays in the current mode (demo: DEMO_SECONDS)."""
        entry = self._rotation_item_entry(item)
        if self.demo_mode() and entry["duration"] is not None:
            entry["duration"] = DEMO_SECONDS
        return entry

    def _rotation_item_entry(self, item):
        tags = item.get("tags") or []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ValueError(f"{item.get('activity')}: 'tags' must be a list of names")
        if item.get("group") is not None and not isinstance(item["group"], str):
            raise ValueError(f"{item.get('activity')}: 'group' must be a name")
        entry = self.make_entry(item.get("activity"), item.get("options"), item.get("duration"),
                                item.get("widgets"), item.get("screen"))
        entry["tags"] = tags
        entry["rotation_duration"] = entry["duration"]   # its standard-mode length
        return entry

    def _screens(self, name, screen):
        """{(activity, screen)} an activity or preset shows: just `screen` if given, else all
        of the activity's screens ((activity, None) for one without SCREENS)."""
        activity = self.presets[name].get("activity") if name in self.presets else name
        cls = self.registry.get(activity)
        shown = (screen,) if screen else (cls.SCREENS if cls and cls.SCREENS else (None,))
        return {(activity, s) for s in shown}

    def _avoid(self):
        """Rotation indices that would show the same screen as what's playing now, so the
        rotation never puts the same screen up twice in a row."""
        cur = self.current and self.current.get("_entry")
        if not cur:
            return frozenset()
        items = self._pool()[0]
        now = self._screens(cur.get("preset") or cur["activity"], cur.get("screen"))
        return frozenset(i for i, item in enumerate(items)
                         if self._screens(item.get("activity"), item.get("screen")) & now)

    def _play_rotation(self, reason):
        if self.mode() == "lock" and self._lock_pool:
            if not self._switch(self._lock_next(consume=True), "lock", reason):
                raise RuntimeError("the locked screen can't start")
            return
        items, order = self._pool()
        item = items[order.next(self._avoid())]
        try:
            entry = self.rotation_entry(item)
        except ValueError as e:
            raise RuntimeError(f"rotation item {item!r} is invalid: {e}") from None
        if not self._switch(entry, "rotation", reason):
            raise RuntimeError(f"rotation item {item!r} can't start; check config.json")
        if self.mode() == "lock":   # lock mode with nothing locked yet (e.g. config says lock)
            if self._lock_on(entry):
                self._set_duration(None)

    def _schedule(self):
        while True:
            try:
                cmd, arg = self._commands.get_nowait()
            except queue.Empty:
                break
            if cmd == "play":
                # A newer deliberate choice: drop any item still waiting to resume after a
                # restart (e.g. one whose selftest this play interrupted), or it would cut in
                # ahead of the queue when this play ends.
                self._pending_resume = None
                self._switch(arg, "api", "interrupted")
            elif cmd == "skip":
                self._cut_next = bool(arg)
                self._next("skipped")
            elif cmd == "mode":
                self._cycle_mode()
        if self.activity is None:
            self._next("error")
            return
        cur = self.current
        if cur["duration"] is not None:
            elapsed = time.monotonic() - cur["_t0"]
            if cur["duration"] - elapsed <= PREFETCH_LEAD and self._prefetched_for != cur["_t0"]:
                self._prefetched_for = cur["_t0"]
                upcoming = self._peek_next()
                if upcoming:
                    self._prefetch_async([upcoming])
            if elapsed >= cur["duration"] and not self._hold_for_next():
                self._next("finished")
        elif self.queue_waiting.is_set():
            self.queue_waiting.clear()
            if self.store and self.store.queue_peek() is not None:
                self._next("replaced by queue")

    # ---- data warm-up (so an activity never opens on a blank "loading" frame) ----

    def _peek_next(self):
        """The entry that plays next if the current one ends now, without consuming it."""
        if self.store and (item := self.store.queue_peek()) is not None:
            return item
        if self.mode() == "lock" and self._lock_pool:
            return self._lock_next(consume=False)
        try:
            items, order = self._pool()
            return self.rotation_entry(items[order.peek(self._avoid())])
        except (ValueError, AttributeError, IndexError):
            return None

    def _prefetch_async(self, entries):
        """Run each entry's Activity.prefetch() in a background thread."""
        def run():
            for e in entries:
                cls = self.registry.get(e.get("activity"))
                if cls is None:
                    continue
                try:
                    cls.prefetch(self._merged(cls, e.get("options") or {}))
                except Exception as ex:  # network down, etc.: the activity retries when it plays
                    print(f"Manager: prefetch for {e.get('preset') or e['activity']} failed: {ex}", flush=True)
        threading.Thread(target=run, name="prefetch", daemon=True).start()

    def _ready(self, entry):
        cls = self.registry.get(entry.get("activity"))
        try:
            return cls is None or cls.ready(self._merged(cls, entry.get("options") or {}))
        except Exception:
            return True

    def _hold_for_next(self):
        """True to keep the current item up a little longer because the next one has no data
        yet (at most READY_WAIT seconds, then it switches anyway)."""
        upcoming = self._peek_next()
        if upcoming is None or self._ready(upcoming):
            self._waiting_since = None
            return False
        label = upcoming.get("preset") or upcoming["activity"]
        if self._waiting_since is None:
            self._waiting_since = time.monotonic()
            print(f"Manager: {label} has no data yet; holding the current item up to {READY_WAIT:g}s", flush=True)
            self._prefetch_async([upcoming])
        if time.monotonic() - self._waiting_since < READY_WAIT:
            return True
        print(f"Manager: {label} still has no data after {READY_WAIT:g}s; switching anyway", flush=True)
        self._waiting_since = None
        return False

    # ---- run loops ----

    def run_service(self):
        """Run forever: queue first, else the rotation; obey interjections and skips.
        Starts with the selftest (config manager.startup_selftest); after a requested
        restart, whatever was playing resumes next."""
        self._pending_resume = self.store.meta_pop("resume") if self.store else None
        # Warm every rotation item's data while the selftest plays, whatever comes first.
        warm = [self._pending_resume] if self._pending_resume else []
        for item in self.rotation() + self._money_items:   # both pools: the button can switch any time
            try:
                warm.append(self.rotation_entry(item))
            except (ValueError, AttributeError):
                pass
        self._prefetch_async([e for e in warm if e.get("activity")])
        if not (self.config.get("manager", {}).get("startup_selftest") and self._start_selftest()):
            self._next("startup")
        self._loop(service=True)

    def _start_selftest(self):
        cls = self.registry.get("selftest")
        if cls is None:
            return False
        try:
            entry = self.make_entry("selftest", duration=cls.total_seconds(self._merged(cls, {})))
        except (ValueError, KeyError) as e:
            print(f"Manager: skipping startup selftest ({e})", flush=True)
            return False
        return self._switch(entry, "selftest", "startup")

    def _save_resume(self):
        """Before a requested restart: remember the current item and its remaining time."""
        if not (self.store and self.current):
            return
        origin = self.current["_origin"]
        if origin in ("rotation", "lock", "random", "selftest"):
            return  # not a deliberate choice: start the (possibly updated) rotation fresh
        entry = dict(self.current["_entry"])
        entry["origin"] = origin
        if entry["duration"] is not None:
            remaining = entry["duration"] - (time.monotonic() - self.current["_t0"])
            if remaining < 1:
                return  # about to end anyway; let the queue/rotation take over
            entry["duration"] = round(remaining, 1)
        self.store.meta_set("resume", entry)

    def _resume(self, reason="startup"):
        entry, self._pending_resume = self._pending_resume, None
        if not entry:
            return False
        origin = entry.get("origin")
        try:
            name = entry.get("preset") or entry.get("activity") or entry["state"]  # "state": saved before the rename
            entry = self.make_entry(name, entry.get("options"), entry.get("duration"), entry.get("widgets"))
            entry["origin"] = origin
        except (KeyError, ValueError) as e:
            print(f"Manager: can't resume after restart ({e}); starting fresh", flush=True)
            return False
        return self._switch(entry, "resume", reason)

    def run_once(self, entry, duration=None):
        """Play one entry for `duration` seconds (None = until Ctrl+C / SIGTERM)."""
        entry = {**entry, "duration": duration}  # so logs and snapshot() show the real run length
        cls = self.registry.get(entry["activity"])
        if cls:
            try:
                cls.prefetch(self._merged(cls, entry["options"]))  # first frame shows real data
            except Exception as e:
                print(f"prefetch failed ({e}); the activity will retry", flush=True)
        if not self._switch(entry, "cli", "start"):
            raise ValueError(f"can't play {entry['activity']!r}")
        self._loop(service=False, deadline=None if duration is None else time.monotonic() + duration)

    def _loop(self, service, deadline=None):
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, self.stop)  # systemd stop -> clean shutdown
        try:
            while not self._stop and (deadline is None or time.monotonic() < deadline):
                start = time.monotonic()
                if service:
                    self._schedule()
                fps = (self.activity.FPS if self.activity and self.activity.FPS else None) or self.default_fps
                if self._transition is not None:
                    fps = max(fps, TRANSITION_FPS)
                frame_time = 1.0 / fps
                try:
                    self.activity.update(frame_time)
                    for w in self.widgets:
                        w.update(frame_time)
                    self.canvas.Clear()
                    if not self._draw_transition():
                        self.activity.draw(self.canvas)
                        for w in self.widgets:
                            w.draw(self.canvas)
                    self._shown = True
                except Exception:
                    if not service:
                        raise
                    print(f"Manager: {self.current and self.current['activity']} crashed; moving on:", flush=True)
                    traceback.print_exc()
                    self.canvas.Clear()
                    self._end_current("error")
                self._mask()
                self.canvas = self.matrix.SwapOnVSync(self.canvas)
                elapsed = time.monotonic() - start
                if elapsed < frame_time:
                    time.sleep(frame_time - elapsed)
        except KeyboardInterrupt:
            pass
        finally:
            if self.restart_requested:
                self._save_resume()
            self._end_current("restart" if self.restart_requested else "shutdown")
            self.matrix.Clear()
            print("Display: stopped.", flush=True)
