"""Registry of transitions (effects played between two items). Add new transitions here."""
from pixelgrid.transitions.effects import FadeTransition, PixelateTransition, WipeTransition

TRANSITIONS = {cls.name: cls for cls in (FadeTransition, WipeTransition, PixelateTransition)}
