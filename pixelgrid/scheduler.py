"""Rotation order: what plays next in standard and demo mode when the queue is empty.

A plain shuffled queue over config manager.rotation: every item plays once per round, in
a new random order each round ("shuffle": false keeps config order). Items with the same
"group" (weather "now" then "forecast") play back to back in config order and count as
one pick. "enabled": false benches an item. Tags are labels only. "season": ["MM-DD", "MM-DD"]
plays an item only between those dates, inclusive, wrapping over New Year (christmas:
["12-01", "01-06"]); out of season it sits out its rounds, checked at every pick so a
long-running service picks up the change at midnight. A group uses its first item's season.
peek()/next() take `avoid`: rotation indices that would show the same screen as what's
on the panel now (the manager works these out, including after an API/queue play). A pick
in `avoid` waits for a later turn in its round; if nothing else is left in the round, an
item is borrowed from the next one, or failing that one plays again early. Only when
every candidate repeats does one play anyway. A new round never starts with what just played.

    order = Rotation(items, shuffle=True)
    order.peek(avoid)   # index of the item that plays next (stays the same until next())
    order.next(avoid)   # index of the item to play now
"""
import datetime
import random
from collections import deque


def parse_season(season):
    """["MM-DD", "MM-DD"] -> ((m, d), (m, d)), or None for no season. Raises ValueError."""
    if season is None:
        return None
    if not (isinstance(season, (list, tuple)) and len(season) == 2):
        raise ValueError(f"'season' must be [\"MM-DD\", \"MM-DD\"], got {season!r}")
    out = []
    for s in season:
        try:
            m, d = (int(x) for x in str(s).split("-"))
            datetime.date(2000, m, d)   # leap year, so 02-29 is allowed
        except ValueError:
            raise ValueError(f"'season' date {s!r} isn't MM-DD") from None
        out.append((m, d))
    return tuple(out)


def in_season(season, day):
    """Whether date `day` falls in a parsed season (inclusive; may wrap over New Year)."""
    if season is None:
        return True
    start, end = season
    md = (day.month, day.day)
    return start <= md <= end if start <= end else md >= start or md <= end


class Bag:
    """Hands out units (lists of rotation indices) one at a time, each once per round."""

    def __init__(self, units, shuffle, rng):
        self.units = units
        self.shuffle = shuffle
        self.rng = rng
        self.pending = []
        self.borrowed = set()   # drawn early from the next round, so that round skips them
        self.last = None

    def new_round(self):
        order = [k for k in range(len(self.units)) if k not in self.borrowed]
        self.borrowed = set()
        if self.shuffle:
            self.rng.shuffle(order)
            if len(order) > 1 and order[0] == self.last:
                order.append(order.pop(0))   # no back-to-back repeat across rounds
        return order

    def draw(self, avoid=frozenset(), off=frozenset()):
        """Key of the unit to play next, skipping units whose first item is in `avoid`.
        Units in `off` (out of season) don't play at all and drop out of the round, unless
        every unit is off, in which case seasons are ignored rather than show nothing."""
        if len(off) >= len(self.units):
            off = frozenset()
        self.pending = [k for k in self.pending if k not in off]
        if not self.pending:
            self.pending = [k for k in self.new_round() if k not in off]
        ok = [k for k in self.pending if self.units[k][0] not in avoid]
        if ok:
            k = ok[0]
        else:
            # Everything left this round repeats what's on now: borrow from the next round.
            spare = [k for k in range(len(self.units))
                     if k not in self.pending and k not in self.borrowed and k not in off
                     and self.units[k][0] not in avoid]
            if spare:
                k = self.rng.choice(spare) if self.shuffle else spare[0]
                self.borrowed.add(k)
                self.last = k
                return k
            # Still nothing: play one again early rather than show the same screen twice.
            again = [k for k in range(len(self.units)) if k not in off and self.units[k][0] not in avoid]
            if again:
                self.last = self.rng.choice(again) if self.shuffle else again[0]
                return self.last
            # nothing else to play at all: repeat
            k = self.pending[0] if self.pending else next(k for k in range(len(self.units)) if k not in off)
        if k in self.pending:
            self.pending.remove(k)
        self.last = k
        return k

    def put_back(self, k):
        """Return a drawn unit to the front of the round (it hasn't played)."""
        if k in self.borrowed:
            self.borrowed.discard(k)
        else:
            self.pending.insert(0, k)


class Rotation:
    def __init__(self, items, shuffle=False, rng=None, today=datetime.date.today):
        rng = rng or random.Random()
        self.today = today
        units, groups = [], {}
        for i, item in enumerate(items):
            if item.get("enabled", True) is False:
                continue   # benched
            group = item.get("group")
            if group is None:
                units.append([i])
            elif group in groups:
                groups[group].append(i)
            else:
                groups[group] = [i]
                units.append(groups[group])
        self.seasons = [parse_season(items[u[0]].get("season")) for u in units]
        self.bag = Bag(units, shuffle, rng)
        self.upcoming = deque()
        self.drawn = None             # key of a unit drawn but not started yet

    def _fill(self, avoid):
        if self.upcoming:
            return
        if not self.bag.units:
            raise ValueError("manager.rotation has nothing to play: every item is \"enabled\": false")
        k = self.bag.draw(avoid, self._off())
        self.upcoming.extend(self.bag.units[k])
        self.drawn = k

    def _off(self):
        """Keys of units out of season today."""
        day = self.today()
        return frozenset(k for k, s in enumerate(self.seasons) if not in_season(s, day))

    def _redraw_if_repeat(self, avoid):
        """A unit picked earlier (e.g. at prefetch time) that now repeats what's on, because
        something else was played over the API meanwhile, or whose season ended since (past
        midnight), goes back and another is drawn."""
        if self.drawn is None or not self.upcoming:
            return
        off = self._off()
        if self.upcoming[0] in avoid or (self.drawn in off and len(off) < len(self.seasons)):
            self.bag.put_back(self.drawn)
            self.upcoming.clear()
            self.drawn = None

    def peek(self, avoid=frozenset()):
        self._redraw_if_repeat(avoid)
        self._fill(avoid)
        return self.upcoming[0]

    def next(self, avoid=frozenset()):
        self._redraw_if_repeat(avoid)
        self._fill(avoid)
        self.drawn = None   # started: the rest of a group follows no matter what
        return self.upcoming.popleft()
