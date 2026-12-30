r"""Stock market activity: line charts of a stock over several ranges (24 hours, a week, a
month, a year), from Yahoo Finance's chart endpoint (free, no API key; unofficial, so it may
change or rate-limit).

Screens are generated at startup from the config (configure()): for each symbol in `symbols`,
one screen per range switched on with `show_24h`, `show_1w`, `show_1mo`, `show_1y`, always in
ascending order, plus `show_candles` (24h candles, right after the 24h line). Names are
"<symbol>-<range>": "tsla-24h", "tsla-candles", "tsla-1w", "tsla-1mo", "tsla-1y" ("gspc-..." for
^GSPC, "btc-usd-..." for BTC-USD). Each has its own "<screen>_seconds" option like any other
activity's screens. A `symbols` entry may carry a display name after "=", for symbols that read
badly on the panel: "^GSPC=S&P 500". Money mode plays each stock's screens back to back
(DisplayManager.money_rotation()). A line screen:

    +----------------------------------+
    | TSLA                       1 Day |   <- symbol_font; tag_font: the range shown ("1D" for long names)
    | 345.82                    -7.6%  |   <- price (white), change over the range (green/red)
    | . . . . . . . . . . . . . . . . .|   <- dotted baseline: the price at the range's start
    |  /\_    __                       |
    |     \__/  \___/\                 |   <- the price, green above the baseline, red
    |                 \___/            |      below, with a dim fill down/up to it
    +----------------------------------+

The candles screen has the same header and baseline; below it, `candles` candles merged from
the 24h bars, with a body from open to close (green when it closed higher, red when lower) and
a 1px wick from high to low.

Each range ends at the newest data point, so on a weekend or a holiday the 24h screen shows the
last trading day instead of a flat line. The x axis is sample index, not time, so nights and
weekends with no trades take no room. Data per range (RANGES): 24h from 5-minute bars, 1w from
15-minute bars (both with pre-market and after-hours trades when `extended` is on), 1mo from
hourly bars, 1y from daily closes. The short ranges refresh every `refresh` seconds, the long
ones less often (their bars change slowly). The manager's prefetch warms what a play shows, so
the first frame has data.
"""
import json
import threading
import time
import urllib.parse
import urllib.request

from pixelgrid.activities.base import Activity
from pixelgrid.activities.clock import parse_color
from pixelgrid.activities.text import font_path, ink_bounds, load_font
from pixelgrid.component import optional
from pixelgrid.matrix import SIZE, TOP

API_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) pixelgrid"   # Yahoo refuses requests without one
DAY = 24 * 3600
# Yahoo requests: name -> (range, interval, extended hours follow the option?, minimum refresh seconds)
SOURCES = {
    "5m": ("5d", "5m", True, 0),
    "15m": ("10d", "15m", True, 300),
    "60m": ("1mo", "60m", False, 900),
    "1d": ("1y", "1d", False, 3600),
}
# Ranges in ascending order: name -> ((tag drawn top-right, shorter tag for when that doesn't fit
# beside the name), source, seconds kept before the newest bar, or None for everything the source
# returns). The order here is the screen order.
RANGES = {
    "24h": (("1 Day", "1D"), "5m", DAY),
    "1w": (("1 Week", "1W"), "15m", 7 * DAY),
    "1mo": (("1 Month", "1M"), "60m", None),
    "1y": (("1 Year", "1Y"), "1d", None),
}
TAG_GAP = 3          # minimum pixels between the name and the range tag
CANDLES = "candles"   # the 24h candles screen, right after the 24h line
PAD = 2              # visible blank pixels between the text and the panel edges (left, right, and
                     # below the masked TOP rows)
TEXT_GAP = 3         # rows between the symbol line and the price line
GRAPH_GAP = 3        # rows between the price line and the graph

_cache = {}          # (symbol, source, extended) -> (time.monotonic() of fetch, bars)
_cache_lock = threading.Lock()
_fetch_lock = threading.Lock()   # one network fetch at a time


def boolean(value):
    """Option type for true/false that also takes the strings the CLI passes ("false" isn't true)."""
    if isinstance(value, str):
        if value.strip().lower() not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise ValueError(f"expected true or false, got {value!r}")
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


boolean.__name__ = "bool"


def parse_symbols(text):
    """"TSLA, ^GSPC=S&P 500" -> [("TSLA", "TSLA"), ("^GSPC", "S&P 500")]: (Yahoo symbol, display name)."""
    out = []
    for part in text.split(","):
        sym, _, label = part.partition("=")
        if sym.strip():
            out.append((sym.strip().upper(), label.strip() or sym.strip().upper()))
    return out


def screen_name(symbol):
    """Yahoo symbol -> the start of its screen names: "^GSPC" -> "gspc", "BTC-USD" -> "btc-usd"."""
    return "".join(ch for ch in symbol.lower() if ch.isalnum() or ch == "-").strip("-")


def view_source(view):
    """The SOURCES entry a view ("24h", "candles", "1w", ...) draws from."""
    return RANGES["24h" if view == CANDLES else view][1]


def cache_key(symbol, source, opts):
    return symbol, source, bool(opts["extended"]) and SOURCES[source][2]


def cache_get(symbol, source, opts):
    """(age in seconds, bars) from the shared cache, or None."""
    with _cache_lock:
        hit = _cache.get(cache_key(symbol, source, opts))
    return (time.monotonic() - hit[0], hit[1]) if hit else None


def cached_or_fetch(symbol, source, opts):
    """Bars no older than the source's refresh, fetching (and caching) if needed."""
    with _fetch_lock:
        hit = cache_get(symbol, source, opts)
        if hit and hit[0] < max(opts["refresh"], SOURCES[source][3]):
            return hit[1]
        key = cache_key(symbol, source, opts)
        bars = fetch_bars(symbol, source, key[2])
        with _cache_lock:
            _cache[key] = (time.monotonic(), bars)
        return bars


def fetch_bars(symbol, source, extended):
    """[(time, (open, high, low, close))], oldest first, for a SOURCES entry."""
    rng, interval, _, _ = SOURCES[source]
    query = urllib.parse.urlencode({"range": rng, "interval": interval,
                                    "includePrePost": "true" if extended else "false"})
    req = urllib.request.Request(f"{API_URL}{urllib.parse.quote(symbol)}?{query}",
                                 headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = json.load(resp)
    result = (raw.get("chart") or {}).get("result")
    if not result:
        raise RuntimeError(f"stock-market: no data for {symbol}: {(raw.get('chart') or {}).get('error')}")
    r = result[0]
    quote = (r.get("indicators", {}).get("quote") or [{}])[0]
    ts = r.get("timestamp") or []
    col = lambda k: (quote.get(k) or []) + [None] * len(ts)
    bars = []
    for t, o, h, lo, c in zip(ts, col("open"), col("high"), col("low"), col("close")):
        if c is None:
            continue
        o = c if o is None else o   # a bar missing its open/high/low still has a close
        bars.append((t, (o, max(x for x in (h, o, c) if x is not None),
                         min(x for x in (lo, o, c) if x is not None), c)))
    if len(bars) < 2:
        raise RuntimeError(f"stock-market: too little data for {symbol}")
    return bars


def window(bars, seconds):
    """{"price" (newest close), "base" (first close), "values": closes, "ohlc": [(o, h, l, c)],
    "time": newest bar} for the bars in the `seconds` before the newest (None = all)."""
    newest = bars[-1][0]
    ohlc = [b for t, b in bars if seconds is None or t >= newest - seconds]
    values = [b[3] for b in ohlc]
    return {"price": values[-1], "base": values[0], "values": values, "ohlc": ohlc, "time": newest}


def with_latest(bars, latest):
    """`bars` ending at the newest 5-minute close too, if that's newer: the hourly and daily
    sources stop at the last regular-hours bar (and refresh slowly), and every range should
    show the same current price as the 24h screen."""
    if not latest or latest[-1][0] <= bars[-1][0]:
        return bars
    c = latest[-1][1][3]
    return bars + [(latest[-1][0], (c, c, c, c))]


def candles(ohlc, count):
    """Bars merged into `count` candles (fewer if there are fewer bars), oldest first, by sample
    index like the line chart: [(open, high, low, close)]."""
    n = len(ohlc)
    count = min(count, n)
    out = []
    for k in range(count):
        part = ohlc[k * n // count:(k + 1) * n // count]
        out.append((part[0][0], max(b[1] for b in part), min(b[2] for b in part), part[-1][3]))
    return out


def format_price(p):
    return f"{p:.0f}" if p >= 1000 else f"{p:.2f}"


def format_change(pct):
    sign = "+" if pct >= 0 else "-"
    return f"{sign}{abs(pct):.1f}%" if abs(pct) < 10 else f"{sign}{abs(pct):.0f}%"


def scale(color, k):
    return tuple(int(c * k) for c in color)


def graph_columns(values, width):
    """[(value, lo, hi)] per column: the price at that column (linear interpolation over sample
    index) and the range the line must cover to reach it from the previous column, including
    any samples squeezed in between (so a spike narrower than a column still shows)."""
    n = len(values)
    pos = [c * (n - 1) / (width - 1) for c in range(width)]

    def at(p):
        i = min(int(p), n - 2)
        return values[i] + (values[i + 1] - values[i]) * (p - i)

    cols, prev = [], None
    for c, p in enumerate(pos):
        v = at(p)
        span = [v] if prev is None else [v, prev] + values[int(pos[c - 1]) + 1:int(p) + 1]
        cols.append((v, min(span), max(span)))
        prev = v
    return cols


BASE_OPTIONS = {
    "symbols": (str, "comma-separated Yahoo symbols, each optionally =display name (^GSPC=S&P 500); "
                     "each gets a screen per range. Read at startup: change it in config.json, then restart"),
    "show_24h": (boolean, "make a <symbol>-24h screen per symbol (read at startup)"),
    "show_candles": (boolean, "make a <symbol>-candles screen (24h candles) per symbol (read at startup)"),
    "show_1w": (boolean, "make a <symbol>-1w screen per symbol (read at startup)"),
    "show_1mo": (boolean, "make a <symbol>-1mo screen per symbol (read at startup)"),
    "show_1y": (boolean, "make a <symbol>-1y screen per symbol (read at startup)"),
    "refresh": (int, "seconds between price updates for 24h/1w (at least 30; 1mo/1y refresh less often)"),
    "extended": (boolean, "include pre-market and after-hours trading on 24h and 1w"),
    "symbol_font": (str, "BDF font for the ticker symbol"),
    "font": (str, "BDF font for the price and the change"),
    "tag_font": (str, "BDF font for the range tag (1 Day, 1 Week, ...; 1D, 1W, ... beside long names)"),
    "symbol_color": (str, "ticker symbol color as #rrggbb"),
    "price_color": (str, "price color as #rrggbb"),
    "tag_color": (str, "range tag color as #rrggbb"),
    "up_color": (str, "color above the range's starting price as #rrggbb"),
    "down_color": (str, "color below the range's starting price as #rrggbb"),
    "baseline_color": (str, "dotted starting-price line color as #rrggbb"),
    "fill": (float, "brightness of the area between the line and the baseline, 0-1 (0 = no fill)"),
    "candles": (int, "candles across the panel on <symbol>-candles screens; at most 32"),
}
VIEWS = ("24h", CANDLES, "1w", "1mo", "1y")   # screen order per symbol: ascending range
STARTUP = ("symbols",) + tuple(f"show_{v}" for v in VIEWS)   # options the screens are made from


class StocksActivity(Activity):
    name = "stock-market"
    FPS = 1
    SCREENS = ()        # set by configure()
    STOCKS = {}         # screen -> (Yahoo symbol, display name, view), set by configure()
    OPTIONS = dict(BASE_OPTIONS)
    _startup = {}       # the STARTUP option values the screens were made from

    @classmethod
    def configure(cls, config):
        """Make one screen (and its "<screen>_seconds" option) per symbol and switched-on view,
        in VIEWS order per symbol: "tsla-24h", "tsla-1w", ..."""
        section = config.get("activities", {}).get(cls.name, {})
        missing = {"symbols": "", "show_24h": True}   # other show_* default to off
        startup = {k: BASE_OPTIONS[k][0](section.get(k, missing.get(k, False))) for k in STARTUP}
        views = [v for v in VIEWS if startup[f"show_{v}"]]
        stocks = {}
        for sym, label in parse_symbols(startup["symbols"]):
            for v in views:
                stocks.setdefault(f"{screen_name(sym)}-{v}", (sym, label, v))
        cls._startup, cls.STOCKS, cls.SCREENS = startup, stocks, tuple(stocks)
        cls.OPTIONS = {**BASE_OPTIONS, **{
            cls.screen_option(sc): (optional(float), f"seconds on the {sym} {v} screen each cycle; "
                                                     "null = share the play time evenly; 0 = never")
            for sc, (sym, _, v) in stocks.items()}}

    @classmethod
    def pair(cls, screen):
        """The stock a screen belongs to ("tsla-1w" -> "tsla"): money mode groups its screens."""
        return screen_name(cls.STOCKS[screen][0])

    @classmethod
    def defaults(cls, config):
        """Config defaults, with the generated "<screen>_seconds" options null unless set."""
        return {**{cls.screen_option(sc): None for sc in cls.SCREENS}, **super().defaults(config)}

    def validate(self):
        o = self.opts
        if not self.SCREENS:
            raise ValueError("stock-market: no screens (set symbols and switch on a show_* range in config.json)")
        changed = [k for k in STARTUP if o[k] != self._startup.get(k)]
        if changed:
            raise ValueError(f"stock-market: {', '.join(changed)} can only be changed in config.json (then restart)")
        if o["refresh"] < 30:
            raise ValueError("stock-market: refresh must be at least 30 seconds")
        if not 0 <= o["fill"] <= 1:
            raise ValueError("stock-market: fill must be 0-1")
        if not 1 <= o["candles"] <= SIZE // 2:
            raise ValueError(f"stock-market: candles must be 1-{SIZE // 2}")
        for key in ("symbol_font", "font", "tag_font"):
            if not font_path(o[key]).is_file():
                raise ValueError(f"stock-market: {key} not found: {font_path(o[key])}")
        self.colors = {k: parse_color(o[k]) for k in
                       ("symbol_color", "price_color", "tag_color", "up_color", "down_color", "baseline_color")}
        self.validate_screens()

    @classmethod
    def needs(cls, opts):
        """[(symbol, source)] the screens a play with these options shows need (seconds not 0),
        in screen order. Every screen also takes its current price from the 5-minute bars."""
        out = []
        for sc in cls.SCREENS:
            sym, _, view = cls.STOCKS[sc]
            if opts.get(cls.screen_option(sc)) != 0:
                for need in ((sym, view_source(view)), (sym, "5m")):
                    if need not in out:
                        out.append(need)
        return out

    @classmethod
    def prefetch(cls, opts):
        """Warm everything this play shows. One failing fetch doesn't stop the rest."""
        errors = []
        for sym, source in cls.needs(opts):
            try:
                cached_or_fetch(sym, source, opts)
            except Exception as e:
                errors.append(f"{sym} {source}: {e}")
        if errors:
            raise RuntimeError("; ".join(errors))

    @classmethod
    def ready(cls, opts):
        """The first screen has data (later ones fill in while it plays)."""
        needs = cls.needs(opts)
        return bool(needs) and cache_get(*needs[0], opts) is not None

    def enter(self):
        o = self.opts
        self.big = load_font(o["symbol_font"])
        self.small = load_font(o["font"])
        self.tag_font = load_font(o["tag_font"])
        self.t = 0.0
        self._drawn_for = None   # (screen, bars, 5-minute bars) the pixels were laid out for
        self.pixels = []
        self.every(o["refresh"], self.fetch)

    def fetch(self):
        """Refresh what this play shows (cached_or_fetch() skips sources that are still fresh)."""
        for sym, source in self.needs(self.opts):
            cached_or_fetch(sym, source, self.opts)

    def update(self, dt):
        self.t += dt
        screen = self.screen_at(self.t)
        sym, label, view = self.STOCKS[screen]
        hit = cache_get(sym, view_source(view), self.opts)
        latest = cache_get(sym, "5m", self.opts)
        key = (screen, hit[1] if hit else None, latest[1] if latest else None)
        if key != self._drawn_for:
            self._drawn_for = key
            bars = with_latest(key[1], key[2]) if key[1] else None
            data = window(bars, RANGES["24h" if view == CANDLES else view][2]) if bars else None
            self.pixels = self.layout(label, data, view)

    def draw(self, canvas):
        for x, y, (r, g, b) in self.pixels:
            if 0 <= x < SIZE and 0 <= y < SIZE:
                canvas.SetPixel(x, y, r, g, b)

    # --- layout ---

    def text(self, font, text, top, color, left=None, right=None):
        """Text with its ink's top-left at (left, top), or its ink's right edge at column `right`."""
        pts = font.render(text)
        x0, y0, x1, _ = ink_bounds(pts)
        dx = left - x0 if right is None else right - x1
        return [(x + dx, y - y0 + top, color) for x, y in pts]

    def cap_height(self, font):
        _, y0, _, y1 = ink_bounds(font.render("M8"))
        return y1 - y0 + 1

    def layout(self, label, data, view="24h"):
        c = self.colors
        top = TOP + PAD       # PAD visible blank rows below the masked TOP rows
        pixels = self.text(self.big, label, top, c["symbol_color"], left=PAD)
        # The range tag ("1 Day", ...; "1D" if that would crowd the name): top-right, its bottom
        # on the name's baseline.
        cap = self.cap_height(self.big)
        name_right = max(x for x, _, _ in pixels)
        for tag in RANGES["24h" if view == CANDLES else view][0]:
            x0, _, x1, _ = ink_bounds(self.tag_font.render(tag))
            if SIZE - 1 - PAD - (x1 - x0) - name_right - 1 >= TAG_GAP:
                break
        pixels += self.text(self.tag_font, tag, top + cap - self.cap_height(self.tag_font), c["tag_color"],
                            right=SIZE - 1 - PAD)
        line2 = top + cap + TEXT_GAP
        if data is None:
            return pixels + self.text(self.small, "--", line2, c["price_color"], left=PAD)
        up = data["price"] >= data["base"]
        pct = (data["price"] - data["base"]) / data["base"] * 100 if data["base"] else 0.0
        pixels += self.text(self.small, format_price(data["price"]), line2, c["price_color"], left=PAD)
        pixels += self.text(self.small, format_change(pct), line2,
                            c["up_color"] if up else c["down_color"], right=SIZE - 1 - PAD)
        graph_top = line2 + self.cap_height(self.small) + GRAPH_GAP
        if view == CANDLES:
            return pixels + self.candle_chart(data["ohlc"], data["base"], graph_top, SIZE - 1)
        return pixels + self.graph(data["values"], data["base"], graph_top, SIZE - 1)

    def candle_chart(self, ohlc, base, y0, y1):
        """Candles from rows y0 to y1, centered across the panel, over the dotted baseline: a body
        from open to close (green if it closed higher, red lower) and a 1px wick from high to low."""
        c = self.colors
        bars = candles(ohlc, self.opts["candles"])
        lo = min(min(b[2] for b in bars), base)
        hi = max(max(b[1] for b in bars), base)

        def row(v):
            return y1 - round((v - lo) / (hi - lo) * (y1 - y0)) if hi > lo else (y0 + y1) // 2

        slot = SIZE // len(bars)            # body + 1px gap
        body = max(1, slot - 1)
        if body > 1 and body % 2 == 0:
            body -= 1                       # odd bodies, so the wick sits dead center
        left = (SIZE - (len(bars) - 1) * slot - body) // 2
        pixels = [(x, row(base), c["baseline_color"]) for x in range(0, SIZE, 2)]
        for k, (o, h, l, cl) in enumerate(bars):
            color = c["up_color"] if cl >= o else c["down_color"]
            x0 = left + k * slot
            mid = x0 + body // 2
            pixels += [(mid, y, color) for y in range(row(h), row(l) + 1)]
            top, bottom = sorted((row(o), row(cl)))
            pixels += [(x, y, color) for x in range(x0, x0 + body) for y in range(top, bottom + 1)]
        return pixels

    def graph(self, values, base, y0, y1):
        """The price line from rows y0 to y1 across the full width, with the dotted baseline."""
        c = self.colors
        lo, hi = min(min(values), base), max(max(values), base)
        rows = y1 - y0

        def row(v):
            return y1 - round((v - lo) / (hi - lo) * rows) if hi > lo else (y0 + y1) // 2

        yb = row(base)
        up, down = c["up_color"], c["down_color"]
        fill = self.opts["fill"]
        line, area = {}, {}
        for x, (v, vlo, vhi) in enumerate(graph_columns(values, SIZE)):
            for y in range(row(vhi), row(vlo) + 1):
                above = y < yb or (y == yb and v >= base)
                line[(x, y)] = up if above else down
            if fill > 0:
                y = row(v)
                for fy in (range(y + 1, yb) if y < yb else range(yb + 1, y)):
                    area[(x, fy)] = scale(up if y < yb else down, fill)
        pixels = [(x, yb, c["baseline_color"]) for x in range(0, SIZE, 2)]
        pixels += [(x, y, col) for (x, y), col in area.items() if (x, y) not in line]
        pixels += [(x, y, col) for (x, y), col in line.items()]
        return pixels
