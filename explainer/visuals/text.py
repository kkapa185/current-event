"""Text rendered once with Pillow (real font files, variable-font weights, strokes, soft shadows)
and cached as cairo surfaces, so per-frame work is only placing, scaling and fading sprites."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import cairo
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from explainer.visuals import assets

WEIGHTS = {"regular": 400, "medium": 500, "semibold": 600, "bold": 700, "extrabold": 800, "black": 900}


@lru_cache(maxsize=256)
def load_font(role: str, size: int, weight: str = "bold") -> ImageFont.FreeTypeFont:
    path = assets.font(role)
    f = ImageFont.truetype(str(path), size=size)
    try:
        axes = f.get_variation_axes()
    except (OSError, AttributeError):
        return f
    values = []
    for ax in axes:
        name = ax.get("name", b"")
        name = name.decode() if isinstance(name, bytes) else str(name)
        if name.lower().startswith("weight"):
            values.append(max(ax["minimum"], min(ax["maximum"], WEIGHTS.get(weight, 700))))
        elif "optical" in name.lower():
            values.append(max(ax["minimum"], min(ax["maximum"], size)))
        else:
            values.append(ax.get("default", ax["minimum"]))
    try:
        f.set_variation_by_axes(values)
    except OSError:
        pass
    return f


@dataclass(frozen=True)
class TextStyle:
    role: str = "sans"
    size: int = 48
    weight: str = "bold"
    color: tuple = (255, 255, 255)
    stroke: int = 0
    stroke_color: tuple = (0, 0, 0)
    shadow: float = 0.0          # shadow opacity 0..1
    shadow_blur: int = 6
    shadow_offset: tuple = (0, 3)
    tracking: float = 0.0        # extra letter spacing in px
    upper: bool = False
    max_width: int = 0           # wrap at this width in px (0 = no wrap)
    line_height: float = 1.12
    align: str = "left"          # left | center | right


class Sprite:
    def __init__(self, surface: cairo.ImageSurface, pad: int, text_w: int, text_h: int,
                 line_boxes: list[tuple[int, int, int, int]] | None = None):
        self.surface = surface
        self.pad = pad                # transparent margin around the text (for shadow/stroke)
        self.w, self.h = text_w, text_h
        self.line_boxes = line_boxes or []

    def draw(self, cr: cairo.Context, x: float, y: float, *, alpha: float = 1.0, scale: float = 1.0,
             anchor: str = "lt") -> None:
        """Draw with the text box's anchor at (x, y). anchor: l/c/r + t/m/b (e.g. 'cm')."""
        if alpha <= 0.002:
            return
        ax = {"l": 0.0, "c": 0.5, "r": 1.0}[anchor[0]]
        ay = {"t": 0.0, "m": 0.5, "b": 1.0}[anchor[1]]
        cr.save()
        cr.translate(x, y)
        cr.scale(scale, scale)
        cr.translate(-ax * self.w - self.pad, -ay * self.h - self.pad)
        cr.set_source_surface(self.surface, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint_with_alpha(min(1.0, alpha))
        cr.restore()


def _wrap(text: str, font: ImageFont.FreeTypeFont, max_width: int, tracking: float) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        words, cur = para.split(), ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if not max_width or _measure(trial, font, tracking) <= max_width or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


def _measure(text: str, font: ImageFont.FreeTypeFont, tracking: float) -> float:
    return font.getlength(text) + tracking * max(0, len(text) - 1)


def pil_to_surface(img: Image.Image) -> cairo.ImageSurface:
    """RGBA Pillow image -> premultiplied ARGB32 cairo surface."""
    arr = np.asarray(img.convert("RGBA"), dtype=np.float32)
    a = arr[..., 3:4] / 255.0
    rgb = arr[..., :3] * a
    bgra = np.empty(arr.shape, dtype=np.uint8)
    bgra[..., 0] = rgb[..., 2]
    bgra[..., 1] = rgb[..., 1]
    bgra[..., 2] = rgb[..., 0]
    bgra[..., 3] = arr[..., 3]
    h, w = bgra.shape[:2]
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, w)
    if stride != w * 4:
        padded = np.zeros((h, stride // 4, 4), np.uint8)
        padded[:, :w] = bgra
        bgra = padded
    data = bytearray(np.ascontiguousarray(bgra).tobytes())
    return cairo.ImageSurface.create_for_data(data, cairo.FORMAT_ARGB32, w, h, stride)


_cache: dict = {}


def sprite(text: str, style: TextStyle) -> Sprite:
    key = (text, style)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    if style.upper:
        text = text.upper()
    font = load_font(style.role, style.size, style.weight)
    lines = _wrap(text, font, style.max_width, style.tracking)
    ascent, descent = font.getmetrics()
    lh = int(round(style.size * style.line_height))
    widths = [int(np.ceil(_measure(ln, font, style.tracking))) for ln in lines]
    tw = max(widths) if widths else 1
    th = lh * (len(lines) - 1) + ascent + descent
    pad = style.stroke + (style.shadow_blur * 2 + max(abs(style.shadow_offset[0]), abs(style.shadow_offset[1])) if style.shadow else 0) + 4
    W, H = tw + 2 * pad, th + 2 * pad
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    boxes = []
    for i, (ln, lw) in enumerate(zip(lines, widths)):
        x0 = pad + {"left": 0, "center": (tw - lw) / 2, "right": tw - lw}[style.align]
        y0 = pad + i * lh
        boxes.append((int(x0 - pad), int(y0 - pad), lw, ascent + descent))
        if style.tracking:
            x = x0
            for ch in ln:
                draw.text((x, y0), ch, font=font, fill=style.color + (255,),
                          stroke_width=style.stroke, stroke_fill=style.stroke_color + (255,))
                x += font.getlength(ch) + style.tracking
        else:
            draw.text((x0, y0), ln, font=font, fill=style.color + (255,),
                      stroke_width=style.stroke, stroke_fill=style.stroke_color + (255,))
    if style.shadow:
        alpha = layer.split()[3].filter(ImageFilter.GaussianBlur(style.shadow_blur))
        alpha = alpha.point(lambda v: int(v * style.shadow))
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        shadow.putalpha(alpha)
        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        out.alpha_composite(shadow, dest=(int(style.shadow_offset[0]), int(style.shadow_offset[1])) if
                            min(style.shadow_offset) >= 0 else (0, 0))
        out.alpha_composite(layer)
        layer = out
    sp = Sprite(pil_to_surface(layer), pad, tw, th, boxes)
    if len(_cache) > 4000:
        _cache.clear()
    _cache[key] = sp
    return sp


def measure(text: str, style: TextStyle) -> tuple[int, int]:
    sp = sprite(text, style)
    return sp.w, sp.h
