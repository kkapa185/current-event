"""Cairo drawing helpers shared by all scenes: boxes, progressive lines and arrows, markers,
backgrounds, film grain and vignette."""

from __future__ import annotations

import math
from functools import lru_cache

import cairo
import numpy as np

from explainer.visuals import ease


def rgb(cr: cairo.Context, color, alpha: float = 1.0) -> None:
    r, g, b = color[:3]
    cr.set_source_rgba(r / 255.0, g / 255.0, b / 255.0, alpha)


def rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


def soft_shadow_rect(cr: cairo.Context, x, y, w, h, r, alpha=0.35, spread=14, offset=(0, 6)) -> None:
    for i in range(6, 0, -1):
        k = i / 6.0
        rounded_rect(cr, x - spread * k + offset[0], y - spread * k + offset[1],
                     w + 2 * spread * k, h + 2 * spread * k, r + spread * k)
        cr.set_source_rgba(0, 0, 0, alpha * (1 - k) * 0.35)
        cr.fill()


def polyline_length(pts: np.ndarray) -> np.ndarray:
    if len(pts) < 2:
        return np.zeros(len(pts))
    seg = np.hypot(np.diff(pts[:, 0]), np.diff(pts[:, 1]))
    return np.concatenate([[0.0], np.cumsum(seg)])


def trim_polyline(pts: np.ndarray, frac: float, start_frac: float = 0.0) -> np.ndarray:
    """The part of a polyline between start_frac and frac of its length."""
    if len(pts) < 2:
        return pts
    cum = polyline_length(pts)
    total = cum[-1]
    if total <= 0:
        return pts[:1]
    a, b = start_frac * total, ease.clamp(frac) * total
    if b <= a:
        return pts[:0]
    out = []
    for i in range(len(pts) - 1):
        s0, s1 = cum[i], cum[i + 1]
        if s1 < a or s0 > b:
            continue
        p0, p1 = pts[i], pts[i + 1]
        L = max(s1 - s0, 1e-9)
        t0 = max(0.0, (a - s0) / L)
        t1 = min(1.0, (b - s0) / L)
        if not out:
            out.append(p0 + (p1 - p0) * t0)
        out.append(p0 + (p1 - p0) * t1)
    return np.array(out)


def path_polyline(cr: cairo.Context, pts: np.ndarray) -> None:
    if len(pts) == 0:
        return
    cr.move_to(float(pts[0, 0]), float(pts[0, 1]))
    for x, y in pts[1:]:
        cr.line_to(float(x), float(y))


def bezier_points(p0, p1, curve: float = 0.25, n: int = 48) -> np.ndarray:
    """A quadratic curve from p0 to p1 bulging sideways by `curve` of its length."""
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    mid = (p0 + p1) / 2
    d = p1 - p0
    normal = np.array([-d[1], d[0]])
    ctrl = mid + normal * curve
    ts = np.linspace(0, 1, n)[:, None]
    return (1 - ts) ** 2 * p0 + 2 * (1 - ts) * ts * ctrl + ts ** 2 * p1


def arrowhead(cr: cairo.Context, tip, direction, size: float) -> None:
    dx, dy = direction
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    px, py = -uy, ux
    bx, by = tip[0] - ux * size, tip[1] - uy * size
    cr.move_to(tip[0], tip[1])
    cr.line_to(bx + px * size * 0.62, by + py * size * 0.62)
    cr.line_to(bx - ux * size * -0.18, by - uy * size * -0.18)
    cr.line_to(bx - px * size * 0.62, by - py * size * 0.62)
    cr.close_path()


def fat_arrow(cr: cairo.Context, pts: np.ndarray, color, width: float, frac: float, *,
              outline=(0, 0, 0), alpha: float = 1.0, head: float | None = None) -> None:
    """A thick, outlined, progressively drawn arrow along `pts` (RealLifeLore style)."""
    part = trim_polyline(pts, frac)
    if len(part) < 2:
        return
    head = head or width * 2.6
    # stop the shaft short of the head
    cum = polyline_length(part)
    shaft = trim_polyline(part, max(0.0, (cum[-1] - head * 0.6) / max(cum[-1], 1e-6)))
    tip = part[-1]
    direction = part[-1] - part[max(0, len(part) - 4)]
    for pass_ in (0, 1):
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        if pass_ == 0 and outline is not None:
            rgb(cr, outline, 0.55 * alpha)
            cr.set_line_width(width + 5)
        else:
            rgb(cr, color, alpha)
            cr.set_line_width(width)
        if len(shaft) >= 2:
            path_polyline(cr, shaft)
            cr.stroke()
        arrowhead(cr, tip, direction, head)
        if pass_ == 0 and outline is not None:
            cr.set_line_width(5)
            cr.stroke_preserve()
            rgb(cr, outline, 0.55 * alpha)
            cr.fill()
        else:
            rgb(cr, color, alpha)
            cr.fill()


def dashed_line(cr: cairo.Context, pts: np.ndarray, color, width: float, frac: float, *,
                dash: tuple = (14, 9), alpha: float = 1.0, glow: bool = True) -> None:
    part = trim_polyline(pts, frac)
    if len(part) < 2:
        return
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    if glow:
        rgb(cr, (0, 0, 0), 0.35 * alpha)
        cr.set_line_width(width + 4)
        cr.set_dash(dash)
        path_polyline(cr, part)
        cr.stroke()
    rgb(cr, color, alpha)
    cr.set_line_width(width)
    cr.set_dash(dash)
    path_polyline(cr, part)
    cr.stroke()
    cr.set_dash([])


def marker(cr: cairo.Context, x: float, y: float, color, r: float = 7, alpha: float = 1.0,
           pulse: float = 0.0, ring=(255, 255, 255)) -> None:
    if pulse > 0:
        pr = r * (1 + 2.2 * pulse)
        cr.arc(x, y, pr, 0, 2 * math.pi)
        rgb(cr, color, alpha * 0.45 * (1 - pulse))
        cr.fill()
    cr.arc(x, y, r + 2.5, 0, 2 * math.pi)
    rgb(cr, ring, alpha)
    cr.fill()
    cr.arc(x, y, r, 0, 2 * math.pi)
    rgb(cr, color, alpha)
    cr.fill()


def gradient_bg(cr: cairo.Context, w: int, h: int, c1, c2, angle_deg: float = 90) -> None:
    a = math.radians(angle_deg)
    cx, cy = w / 2, h / 2
    dx, dy = math.cos(a) * w / 2, math.sin(a) * h / 2
    g = cairo.LinearGradient(cx - dx, cy - dy, cx + dx, cy + dy)
    g.add_color_stop_rgb(0, *(c / 255 for c in c1))
    g.add_color_stop_rgb(1, *(c / 255 for c in c2))
    cr.set_source(g)
    cr.paint()


def vignette(cr: cairo.Context, w: int, h: int, strength: float) -> None:
    if strength <= 0:
        return
    g = cairo.RadialGradient(w / 2, h / 2, min(w, h) * 0.35, w / 2, h / 2, max(w, h) * 0.75)
    g.add_color_stop_rgba(0, 0, 0, 0, 0)
    g.add_color_stop_rgba(1, 0, 0, 0, strength)
    cr.set_source(g)
    cr.paint()


@lru_cache(maxsize=4)
def _grain_tiles(w: int, h: int, n: int = 8) -> list[cairo.ImageSurface]:
    from explainer.visuals.text import pil_to_surface
    from PIL import Image
    rng = np.random.default_rng(7)
    tiles = []
    for _ in range(n):
        noise = rng.normal(0.5, 0.5, (h // 2, w // 2)).clip(0, 1)
        img = np.zeros((h // 2, w // 2, 4), np.uint8)
        v = (noise * 255).astype(np.uint8)
        img[..., 0] = img[..., 1] = img[..., 2] = v
        img[..., 3] = 255
        tiles.append(pil_to_surface(Image.fromarray(img, "RGBA")))
    return tiles


def grain(cr: cairo.Context, w: int, h: int, frame: int, strength: float) -> None:
    if strength <= 0:
        return
    tile = _grain_tiles(w, h)[frame % 8]
    cr.save()
    cr.scale(2, 2)
    cr.set_source_surface(tile, 0, 0)
    cr.set_operator(cairo.OPERATOR_OVERLAY)
    cr.paint_with_alpha(strength)
    cr.restore()


def surface_from_rgb(arr: np.ndarray) -> cairo.ImageSurface:
    """(h, w, 3) float/uint8 RGB -> opaque ARGB32 surface."""
    h, w = arr.shape[:2]
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, w)
    buf = np.zeros((h, stride // 4, 4), np.uint8)
    a = np.clip(arr, 0, 255).astype(np.uint8)
    buf[:, :w, 0] = a[..., 2]
    buf[:, :w, 1] = a[..., 1]
    buf[:, :w, 2] = a[..., 0]
    buf[:, :w, 3] = 255
    return cairo.ImageSurface.create_for_data(bytearray(buf.tobytes()), cairo.FORMAT_ARGB32, w, h, stride)


def paint_scaled(cr: cairo.Context, surf: cairo.ImageSurface, w: int, h: int, alpha: float = 1.0) -> None:
    cr.save()
    cr.scale(w / surf.get_width(), h / surf.get_height())
    cr.set_source_surface(surf, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_BILINEAR)
    cr.get_source().set_extend(cairo.EXTEND_PAD)
    cr.paint_with_alpha(alpha)
    cr.restore()


def image_surface(path, max_w: int | None = None) -> cairo.ImageSurface:
    from PIL import Image
    from explainer.visuals.text import pil_to_surface
    img = Image.open(path).convert("RGBA")
    if max_w and img.width > max_w:
        img = img.resize((max_w, int(img.height * max_w / img.width)), Image.LANCZOS)
    return pil_to_surface(img)
