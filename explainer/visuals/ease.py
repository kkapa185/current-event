"""Easing curves and timing helpers. Motion in these channels is never linear: things decelerate
into place (ease-out), cameras ease in and out, pop-ins overshoot a little."""

from __future__ import annotations

import math


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def progress(t: float, start: float, dur: float) -> float:
    if dur <= 0:
        return 1.0 if t >= start else 0.0
    return clamp((t - start) / dur)


def linear(x: float) -> float:
    return clamp(x)


def in_out_cubic(x: float) -> float:
    x = clamp(x)
    return 4 * x * x * x if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def in_out_sine(x: float) -> float:
    return -(math.cos(math.pi * clamp(x)) - 1) / 2


def out_cubic(x: float) -> float:
    return 1 - (1 - clamp(x)) ** 3


def out_quint(x: float) -> float:
    return 1 - (1 - clamp(x)) ** 5


def out_expo(x: float) -> float:
    x = clamp(x)
    return 1.0 if x >= 1 else 1 - 2 ** (-10 * x)


def out_back(x: float, s: float = 1.70158) -> float:
    x = clamp(x) - 1
    return x * x * ((s + 1) * x + s) + 1


def in_cubic(x: float) -> float:
    return clamp(x) ** 3


def smoothstep(x: float) -> float:
    x = clamp(x)
    return x * x * (3 - 2 * x)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def fade_in_out(t: float, start: float, end: float, fin: float = 0.35, fout: float = 0.3) -> float:
    """Opacity that rises at `start` and falls before `end`."""
    if t < start or t > end:
        return 0.0
    return min(out_cubic(progress(t, start, fin)), 1 - in_cubic(progress(t, end - fout, fout)))
