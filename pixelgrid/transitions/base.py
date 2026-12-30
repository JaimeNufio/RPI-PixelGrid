"""Transition: an effect played between two items, e.g. a fade through black.

When the manager switches from one item to the next, it keeps a still frame of the
outgoing screen (`old`) and draws the incoming one (`new`, still animating) into an
offscreen FrameBuffer every frame. For `duration` seconds the panel shows
render(old, new, p) instead, with p going 0 -> 1. Both frames are 64 x 64 RGB Pillow
images, so transitions can use Pillow's fast blends, crops and resizes.

Options and defaults work like activities and widgets (config "transitions" ->
"<name>"); the manager picks one at random from config manager.transitions per switch.
"""
from PIL import Image

from pixelgrid.component import Component
from pixelgrid.matrix import SIZE


def ease(p):
    """Smooth start and end (smoothstep) for a 0..1 progress."""
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)


class FrameBuffer:
    """An offscreen canvas with the calls activities and widgets use (SetPixel, Fill, Clear),
    readable back as a Pillow image (the matrix's own canvas can't be read)."""

    def __init__(self):
        self.data = bytearray(SIZE * SIZE * 3)

    def Clear(self):
        self.data[:] = bytes(len(self.data))

    def Fill(self, r, g, b):
        self.data[:] = bytes((clamp(r), clamp(g), clamp(b))) * (SIZE * SIZE)

    def SetPixel(self, x, y, r, g, b):
        if 0 <= x < SIZE and 0 <= y < SIZE:
            i = (y * SIZE + x) * 3
            self.data[i:i + 3] = bytes((clamp(r), clamp(g), clamp(b)))

    def image(self):
        return Image.frombytes("RGB", (SIZE, SIZE), bytes(self.data))


def clamp(v):
    return max(0, min(255, int(v)))


def blit(canvas, image):
    """Draw a 64 x 64 image onto the matrix canvas (SetImage when it has it, e.g. not a
    test's fake canvas)."""
    if hasattr(canvas, "SetImage"):
        canvas.SetImage(image)
        return
    for i, (r, g, b) in enumerate(image.getdata()):
        if r or g or b:
            canvas.SetPixel(i % SIZE, i // SIZE, r, g, b)


class Transition(Component):
    SECTION = "transitions"
    OPTIONS = {"duration": (float, "seconds the transition takes")}

    def validate(self):
        if self.opts["duration"] <= 0:
            raise ValueError(f"{self.name}: duration must be > 0")

    @property
    def duration(self):
        return self.opts["duration"]

    def render(self, old, new, p):
        """The frame at progress p (0..1) from the `old` still to the live `new` frame."""
        raise NotImplementedError
