"""awdeck - Aither World Deck. A slides outline becomes a narrated video."""

__version__ = "0.1.1"

from .narrate import FALLBACK, PLANE, NarrationPath, probe_plane, synthesize
from .render import render, render_frame

__all__ = [
    "FALLBACK",
    "PLANE",
    "NarrationPath",
    "probe_plane",
    "render",
    "render_frame",
    "synthesize",
]
