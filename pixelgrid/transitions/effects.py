"""The transitions themselves (see base.py for how they run)."""
from PIL import Image

from pixelgrid.matrix import SIZE
from pixelgrid.transitions.base import Transition, ease

BLACK = Image.new("RGB", (SIZE, SIZE))
WHITE = Image.new("RGB", (SIZE, SIZE), (255, 255, 255))


class FadeTransition(Transition):
    """Fade out to black, then fade the new screen in."""
    name = "fade"

    def render(self, old, new, p):
        if p < 0.5:
            return Image.blend(old, BLACK, ease(p * 2))
        return Image.blend(BLACK, new, ease(p * 2 - 1))


class WipeTransition(Transition):
    """A soft glowing edge sweeps slowly across, revealing the new screen behind it."""
    name = "wipe"
    OPTIONS = {**Transition.OPTIONS,
               "glow": (float, "brightness of the sweeping edge, 0-1 (0 = a hard edge)")}

    def validate(self):
        super().validate()
        if not 0 <= self.opts["glow"] <= 1:
            raise ValueError("wipe: glow must be 0-1")

    def render(self, old, new, p):
        edge = round(ease(p) * (SIZE + 4)) - 2   # starts and ends just off the panel
        out = old.copy()
        if edge > 0:
            out.paste(new.crop((0, 0, min(edge, SIZE), SIZE)), (0, 0))
        glow = self.opts["glow"]
        if glow > 0:
            # The edge column and its neighbors wash toward white, brightest at the edge.
            for dx, k in ((-2, 0.25), (-1, 0.6), (0, 1.0), (1, 0.4)):
                x = edge + dx
                if 0 <= x < SIZE:
                    column = out.crop((x, 0, x + 1, SIZE))
                    out.paste(Image.blend(column, WHITE.crop((0, 0, 1, SIZE)), glow * k), (x, 0))
        return out


class PixelateTransition(Transition):
    """The old screen breaks into ever bigger blocks, swaps to the new screen at the
    blockiest point, and sharpens back into it."""
    name = "pixelate"
    OPTIONS = {**Transition.OPTIONS,
               "max_block": (int, "biggest block in pixels at the midpoint (a power of 2, 2-32)")}

    def validate(self):
        super().validate()
        b = self.opts["max_block"]
        if b < 2 or b > 32 or b & (b - 1):
            raise ValueError("pixelate: max_block must be a power of 2, 2-32")

    def render(self, old, new, p):
        steps = self.opts["max_block"].bit_length() - 1      # 16 -> 4 steps: 2, 4, 8, 16
        level = 1 - abs(2 * p - 1)                            # 0 -> 1 -> 0
        block = 1 << min(steps, int(level * (steps + 1)))     # 1, 2, 4, ... at the midpoint
        frame = old if p < 0.5 else new
        if block == 1:
            return frame
        small = frame.resize((SIZE // block, SIZE // block), Image.BOX)   # average each block
        return small.resize((SIZE, SIZE), Image.NEAREST)
