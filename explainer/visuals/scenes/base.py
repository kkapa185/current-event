"""What every scene shares: the render context, the background, caption boxes, source notes and
the chapter tag. A scene is constructed from a resolved shot (all names turned into places, all
cue phrases turned into seconds) and draws itself for any time t since its start; for t past its
duration it holds its final state (needed while the next shot fades in)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cairo

from explainer.visuals import draw, ease, text, theme as themes
from explainer.visuals.text import TextStyle


@dataclass
class Ctx:
    theme: dict
    width: int = 1920
    height: int = 1080
    fps: int = 30
    style: str = "atlas"
    frame: int = 0
    run_dir: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def s(self) -> float:
        """Scale factor relative to 1080p."""
        return self.height / 1080.0


class Scene:
    kind = "base"

    def __init__(self, shot: dict, ctx: Ctx):
        self.shot = shot
        self.ctx = ctx
        self.duration = float(shot.get("duration", 4.0))
        self.theme = ctx.theme

    def draw(self, cr: cairo.Context, t: float) -> None:
        raise NotImplementedError

    # -- shared pieces --------------------------------------------------------------------
    def col(self, name, default: str = "accent"):
        return themes.color(self.theme, name, default)

    def style(self, role_key: str = "font_body", size: int = 40, weight: str = "bold", **kw) -> TextStyle:
        role = self.theme.get(role_key, role_key) if role_key.startswith("font_") else role_key
        return TextStyle(role=role, size=int(size * self.ctx.s), weight=weight, **kw)

    def background(self, cr: cairo.Context, t: float) -> None:
        th, W, H = self.theme, self.ctx.width, self.ctx.height
        draw.gradient_bg(cr, W, H, th["bg2"], th["bg"], 100)
        if th.get("paper"):
            return
        # slow drifting light so card scenes never look frozen
        x = W * (0.3 + 0.1 * math.sin(t * 0.25))
        g = cairo.RadialGradient(x, H * 0.35, 10, x, H * 0.35, W * 0.7)
        g.add_color_stop_rgba(0, 1, 1, 1, 0.06)
        g.add_color_stop_rgba(1, 1, 1, 1, 0.0)
        cr.set_source(g)
        cr.paint()
        if th.get("hud"):
            self.hud_grid(cr, t)

    def hud_grid(self, cr: cairo.Context, t: float) -> None:
        W, H = self.ctx.width, self.ctx.height
        step = 80 * self.ctx.s
        cr.set_line_width(1)
        draw.rgb(cr, self.theme["fg"], 0.045)
        x = -(t * 6) % step
        while x < W:
            cr.move_to(x, 0)
            cr.line_to(x, H)
            x += step
        y = 0.0
        while y < H:
            cr.move_to(0, y)
            cr.line_to(W, y)
            y += step
        cr.stroke()

    def caption(self, cr: cairo.Context, t: float, cap: dict | None, *, pos: str = "bl") -> None:
        """Black box with heavy caps and one highlighted word (RealLifeLore/PolyMatter)."""
        if not cap or not cap.get("text") or "caption" in self.shot.get("suppress", []):
            return
        start = float(cap.get("at", 0.3))
        a = ease.out_cubic(ease.progress(t, start, 0.35))
        if a <= 0:
            return
        s = self.ctx.s
        th = self.theme
        words = str(cap["text"]).upper().split()
        hl = {w.upper() for w in str(cap.get("highlight", "")).split()}
        size = int(58 * s)
        st_norm = TextStyle(role=th["font_display"], size=size, weight="black", color=th["box_fg"])
        st_hl = TextStyle(role=th["font_display"], size=size, weight="black", color=th["accent2"])
        lines = balance_lines(words, 20)
        pad_x, pad_y, gap = 22 * s, 10 * s, 8 * s
        space = size * 0.28
        x0 = 70 * s
        line_h = size * 1.16
        total_h = len(lines) * (line_h + 2 * pad_y) + (len(lines) - 1) * gap
        y = (self.ctx.height - 90 * s - total_h) if pos == "bl" else 90 * s
        slide = (1 - a) * -40 * s
        with text.tagged("caption"):
            self._caption_lines(cr, lines, st_hl, st_norm, hl, x0, y, slide, a, pad_x, pad_y, gap, space, line_h)

    def _caption_lines(self, cr, lines, st_hl, st_norm, hl, x0, y, slide, a, pad_x, pad_y, gap, space, line_h):
        s, th = self.ctx.s, self.theme
        for line in lines:
            sprites = [text.sprite(w, st_hl if w.strip(".,!?") in hl else st_norm) for w in line]
            lw = sum(sp.w for sp in sprites) + space * (len(sprites) - 1)
            draw.rounded_rect(cr, x0 + slide, y, lw + 2 * pad_x, line_h + 2 * pad_y, 4 * s)
            draw.rgb(cr, th["box"], 0.92 * a)
            cr.fill()
            x = x0 + slide + pad_x
            for sp in sprites:
                sp.draw(cr, x, y + pad_y + (line_h - sp.h) / 2, alpha=a)
                x += sp.w + space
            y += line_h + 2 * pad_y + gap


def balance_lines(words: list[str], max_chars: int) -> list[list[str]]:
    """Split words into the fewest lines of at most max_chars, as even in length as possible."""
    total = len(" ".join(words))
    n = max(1, -(-total // max_chars))
    best = None
    import itertools
    for n_lines in range(n, min(n + 2, len(words)) + 1):
        for cuts in itertools.combinations(range(1, len(words)), n_lines - 1):
            parts = [words[a:b] for a, b in zip((0,) + cuts, cuts + (len(words),))]
            longest = max(len(" ".join(p)) for p in parts)
            if best is None or (longest, n_lines) < best[0]:
                best = ((longest, n_lines), parts)
        if best and best[0][0] <= max_chars:
            break
    return best[1] if best else [words]


def source_note(cr: cairo.Context, ctx: Ctx, note: str | None, alpha: float) -> None:
    if not note or alpha <= 0:
        return
    th = ctx.theme
    st = TextStyle(role=th["font_body"], size=int(19 * ctx.s), weight="medium",
                   color=th["fg"] if not th.get("paper") else th["muted"], shadow=0.6 if not th.get("paper") else 0)
    with text.tagged("source"):
        sp = text.sprite(f"Source: {note}", st)
        sp.draw(cr, 48 * ctx.s, ctx.height - 30 * ctx.s, alpha=alpha * 0.8, anchor="lb")


def chapter_tag(cr: cairo.Context, ctx: Ctx, chapter: dict | None, alpha: float) -> None:
    """Small persistent chapter marker, top-left (dossier style)."""
    if not chapter or alpha <= 0 or not ctx.theme.get("hud"):
        return
    th = ctx.theme
    s = ctx.s
    num = f"{int(chapter.get('number', 0)):02d}"
    st_n = TextStyle(role="mono", size=int(20 * s), weight="bold", color=th["accent"])
    st_t = TextStyle(role="mono", size=int(20 * s), weight="medium", color=th["fg"], upper=True)
    a = text.sprite(num, st_n)
    b = text.sprite(str(chapter.get("title", ""))[:40], st_t)
    x, y = 48 * s, 40 * s
    draw.rgb(cr, (0, 0, 0), 0.45 * alpha)
    draw.rounded_rect(cr, x - 12 * s, y - 8 * s, a.w + b.w + 40 * s, max(a.h, b.h) + 16 * s, 3 * s)
    cr.fill()
    with text.tagged("chapter_tag"):
        a.draw(cr, x, y, alpha=alpha)
        b.draw(cr, x + a.w + 16 * s, y, alpha=alpha)
