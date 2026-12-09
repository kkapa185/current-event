"""Typographic shots: title, chapter cards, big numbers, statements, quotes, lists, comparisons,
timelines and news headlines. Every element enters at its cue time and the frame keeps a slow
drift so nothing is ever a frozen slide."""

from __future__ import annotations

import math
import re

import cairo

from explainer.visuals import assets, basemap, draw, ease, geo, text
from explainer.visuals.scenes.base import Ctx, Scene
from explainer.visuals.text import TextStyle


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------
_NUM = re.compile(r"^(?P<pre>[^\d\-]*?)(?P<num>-?\d[\d,]*(?:\.\d+)?)(?P<suf>.*)$")


def parse_number(value: str) -> tuple[str, float, str, int, bool] | None:
    """'$4.2 trillion' -> ('$', 4.2, ' trillion', 1, False). None when there is no number."""
    m = _NUM.match(str(value).strip())
    if not m:
        return None
    raw = m.group("num")
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    return m.group("pre"), float(raw.replace(",", "")), m.group("suf"), decimals, "," in raw


def format_number(pre: str, val: float, suf: str, decimals: int, commas: bool) -> str:
    body = f"{val:,.{decimals}f}" if commas else f"{val:.{decimals}f}"
    return f"{pre}{body}{suf}"


class Backdrop:
    """A blurred, darkened map behind typographic shots, so cards keep the place in view."""

    def __init__(self, ctx: Ctx, cam: dict | None):
        self.ctx, self.cam, self.surf = ctx, cam, None

    def draw(self, cr: cairo.Context, t: float) -> bool:
        if not self.cam or self.ctx.theme["map"].get("relief", 0) <= 0.6:
            return False
        if self.surf is None:
            W, H = self.ctx.width, self.ctx.height
            o = geo.Ortho(geo.Camera(self.cam["lon"], self.cam["lat"], self.cam["radius"] * 0.8), W, H)
            gw, gh = W // 8, H // 8
            ocean, land, valid = basemap.render(o, self.ctx.theme, gw, gh)
            lon, lat, _ = o.inverse_grid(gw, gh)
            m = basemap.sample(basemap._arr("landmask").astype("float32"), lon, lat)[..., None]
            img = ocean * (1 - m) + land * m
            img[~valid] = self.ctx.theme["map"]["space"]
            self.surf = draw.surface_from_rgb(img * 0.42)
        W, H = self.ctx.width, self.ctx.height
        z = 1.0 + 0.03 * ease.in_out_sine(min(1.0, t / 12.0))
        cr.save()
        cr.translate(W / 2, H / 2)
        cr.scale(z, z)
        cr.translate(-W / 2, -H / 2)
        draw.paint_scaled(cr, self.surf, W, H)
        cr.restore()
        return True


def words_layout(words: list[str], style: TextStyle, max_w: float, space: float, line_h: float):
    """Greedy word wrap with per-word sprites; returns [(sprite, x, y, index)], width, height."""
    out, x, y, widest = [], 0.0, 0.0, 0.0
    for i, w in enumerate(words):
        sp = text.sprite(w, style)
        if x > 0 and x + sp.w > max_w:
            widest = max(widest, x - space)
            x, y = 0.0, y + line_h
        out.append((sp, x, y, i))
        x += sp.w + space
    widest = max(widest, x - space)
    return out, widest, y + line_h


class CardScene(Scene):
    def __init__(self, shot: dict, ctx: Ctx):
        super().__init__(shot, ctx)
        self.backdrop = Backdrop(ctx, shot.get("backdrop"))
        from explainer.visuals.scenes.footage import clip_path
        self.clip = clip_path(ctx, shot.get("backdrop_clip"))

    def bg(self, cr: cairo.Context, t: float) -> None:
        if self.clip is not None:
            # moving footage, blurred when it was cut, darkened here so the card reads on top
            from explainer.visuals.scenes.footage import paint_clip
            if paint_clip(cr, self.ctx, self.clip, t, zoom=1.0 + 0.03 * min(1.0, t / 8.0)):
                dark = 0.62 if not self.theme.get("paper") else 0.35
                fill = (0, 0, 0) if not self.theme.get("paper") else self.theme["bg"]
                draw.rgb(cr, fill, dark)
                cr.paint()
                draw.vignette(cr, self.ctx.width, self.ctx.height, 0.45)
                return
        if not self.backdrop.draw(cr, t):
            self.background(cr, t)
        else:
            draw.vignette(cr, self.ctx.width, self.ctx.height, 0.45)


# --------------------------------------------------------------------------------------------
class TitleScene(CardScene):
    kind = "title"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        a = ease.out_cubic(ease.progress(t, 0.15, 0.8))
        st = self.style("font_display", 110, "black", color=self.theme["fg"], upper=True,
                        max_width=int(W * 0.78), align="center", line_height=1.02, shadow=0.5)
        sp = text.sprite(self.shot.get("text", ""), st)
        sp.draw(cr, W / 2, H / 2 - 10 * s + (1 - a) * 30 * s, anchor="cm", alpha=a, scale=1.0 + 0.02 * t / max(self.duration, 1))
        if self.shot.get("subtitle"):
            b = ease.out_cubic(ease.progress(t, 0.6, 0.6))
            st2 = self.style("font_body", 36, "medium", color=self.theme["muted"], align="center",
                             max_width=int(W * 0.66), line_height=1.2)
            text.sprite(self.shot["subtitle"], st2).draw(cr, W / 2, H / 2 + sp.h / 2 + 30 * s, anchor="ct", alpha=b)
        w = (W * 0.18) * ease.out_cubic(ease.progress(t, 0.4, 0.7))
        draw.rgb(cr, self.theme["accent"])
        cr.rectangle(W / 2 - w / 2, H / 2 - sp.h / 2 - 40 * s, w, 6 * s)
        cr.fill()


class ChapterScene(CardScene):
    kind = "chapter"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        a = ease.out_cubic(ease.progress(t, 0.05, 0.5))
        out = 1 - ease.in_cubic(ease.progress(t, self.duration - 0.35, 0.35))
        num = f"{int(self.shot.get('number', 1)):02d}"
        st_n = self.style("font_display", 64, "black", color=th["accent"])
        st_t = self.style("font_display", 104, "black", color=th["fg"], upper=True,
                          max_width=int(W * 0.7), line_height=1.0)
        n = text.sprite(num, st_n)
        tt = text.sprite(self.shot.get("title", ""), st_t)
        x = W * 0.12 + (1 - a) * -60 * s
        y = H / 2 - (n.h + tt.h + 30 * s) / 2
        n.draw(cr, x, y, alpha=a * out)
        bar = ease.out_cubic(ease.progress(t, 0.15, 0.6))
        draw.rgb(cr, th["accent"], out)
        cr.rectangle(x + n.w + 24 * s, y + n.h / 2 - 3 * s, (W * 0.5) * bar, 6 * s)
        cr.fill()
        tt.draw(cr, x, y + n.h + 24 * s, alpha=ease.out_cubic(ease.progress(t, 0.2, 0.5)) * out)


class StatScene(CardScene):
    kind = "stat"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        value = str(self.shot.get("value", ""))
        start = float(self.shot.get("at", 0.2))
        k = ease.out_expo(ease.progress(t, start, 1.3))
        parsed = parse_number(value)
        shown = value
        if parsed and self.shot.get("count", True):
            pre, num, suf, dec, commas = parsed
            shown = format_number(pre, num * k, suf, dec, commas)
        a = ease.out_cubic(ease.progress(t, start, 0.4))
        st_v = self.style("font_display", 230 if len(value) <= 8 else 160, "black", color=th["emph"], shadow=0.35 if not th.get("paper") else 0)
        # Lay out with the final value's width so the number doesn't jitter while counting.
        final = text.sprite(value, st_v)
        sp = text.sprite(shown, st_v)
        cy = H * 0.42
        sp.draw(cr, W / 2 - final.w / 2, cy, anchor="lm", alpha=a, scale=0.96 + 0.04 * a)
        b = ease.out_cubic(ease.progress(t, start + 0.5, 0.5))
        st_l = self.style("font_body", 50, "bold", color=th["fg"], max_width=int(W * 0.7), align="center")
        lab = text.sprite(self.shot.get("label", ""), st_l)
        lab.draw(cr, W / 2, cy + final.h / 2 + 40 * s + (1 - b) * 20 * s, anchor="ct", alpha=b)
        if self.shot.get("sub"):
            c = ease.out_cubic(ease.progress(t, float(self.shot.get("sub_at", start + 1.2)), 0.5))
            st_s = self.style("font_body", 34, "medium", color=th["muted"], max_width=int(W * 0.66), align="center")
            text.sprite(self.shot["sub"], st_s).draw(cr, W / 2, cy + final.h / 2 + lab.h + 70 * s, anchor="ct", alpha=c)


class TextScene(CardScene):
    """A statement or question in large type, revealed word by word with the narration."""
    kind = "text"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        words = str(self.shot.get("text", "")).split()
        hl = {w.lower().strip(".,?!:;\"'") for w in str(self.shot.get("highlight", "")).split()}
        size = 92 if len(words) <= 10 else 74
        st = self.style("font_display", size, "black", color=th["fg"], upper=True)
        st_h = self.style("font_display", size, "black", color=th["emph"], upper=True)
        styled = [(w, st_h if w.lower().strip(".,?!:;\"'") in hl else st) for w in words]
        space, line_h = size * 0.3 * s, size * 1.08 * s
        # layout using the regular style for widths
        layout, tw, th_ = words_layout([w for w, _ in styled], st, W * 0.76, space, line_h)
        x0, y0 = (W - tw) / 2, (H - th_) / 2
        times = self.shot.get("word_times") or []
        for (sp, x, y, i) in layout:
            wt = times[i] if i < len(times) else float(self.shot.get("at", 0.1)) + i * 0.12
            a = ease.out_cubic(ease.progress(t, wt, 0.25))
            if a <= 0:
                continue
            real = text.sprite(styled[i][0], styled[i][1])
            real.draw(cr, x0 + x, y0 + y + (1 - a) * 18 * s, alpha=a)


class QuoteScene(CardScene):
    kind = "quote"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        words = str(self.shot.get("text", "")).strip().strip('"').split()
        size = 58 if len(words) < 30 else 46
        role = th.get("font_quote", "sans")
        st = TextStyle(role=role, size=int(size * s), weight="semibold", color=th["fg"])
        space, line_h = size * 0.28 * s, size * 1.3 * s
        layout, tw, tht = words_layout(words, st, W * 0.7, space, line_h)
        x0, y0 = (W - tw) / 2, (H - tht) / 2 - 30 * s
        a = ease.out_cubic(ease.progress(t, 0.1, 0.6))
        # big quote mark
        qm = text.sprite("“", TextStyle(role="serif", size=int(260 * s), weight="black", color=th["accent"]))
        qm.draw(cr, x0 - 30 * s, y0 - 40 * s, anchor="rt", alpha=a * 0.9)
        # highlighter behind the highlighted phrase
        hl_words = str(self.shot.get("highlight", "")).lower().split()
        hl_idx = _find_phrase([w.lower().strip(".,;:\"'") for w in words], [w.strip(".,;:\"'") for w in hl_words])
        hk = ease.in_out_cubic(ease.progress(t, float(self.shot.get("highlight_at", 1.2)), 0.7))
        if hl_idx and hk > 0:
            lines = {}
            for sp, x, y, i in layout:
                if i in hl_idx:
                    lines.setdefault(y, []).append((x, x + sp.w))
            total = sum(b - a_ for segs in lines.values() for a_, b in [(min(p[0] for p in segs), max(p[1] for p in segs))])
            budget = total * hk
            for y, segs in sorted(lines.items()):
                xa, xb = min(p[0] for p in segs), max(p[1] for p in segs)
                w = min(xb - xa, budget)
                budget -= w
                if w <= 0:
                    break
                draw.rgb(cr, th["highlighter"], 0.9)
                cr.rectangle(x0 + xa - 6 * s, y0 + y + line_h * 0.12, w + 12 * s, line_h * 0.78)
                cr.fill()
        for sp, x, y, i in layout:
            col_style = st if not (hl_idx and i in hl_idx and hk > 0.5) else \
                TextStyle(role=role, size=int(size * s), weight="semibold", color=(20, 20, 20))
            text.sprite(words[i], col_style).draw(cr, x0 + x, y0 + y, alpha=a)
        b = ease.out_cubic(ease.progress(t, 0.6, 0.5))
        who = self.shot.get("who", "")
        meta = ", ".join(p for p in (self.shot.get("role"), self.shot.get("date")) if p)
        room = int(W - x0 - 80 * s)
        st_w = self.style("font_body", 36, "bold", color=th["fg"], max_width=room)
        st_m = self.style("font_body", 28, "medium", color=th["muted"], max_width=room)
        yb = y0 + tht + 40 * s
        draw.rgb(cr, th["accent"], b)
        cr.rectangle(x0, yb, 60 * s * b, 5 * s)
        cr.fill()
        sw = text.sprite(who, st_w)
        sw.draw(cr, x0, yb + 22 * s, alpha=b)
        if meta:
            text.sprite(meta, st_m).draw(cr, x0, yb + 22 * s + sw.h + 14 * s, alpha=b)


def _find_phrase(words: list[str], phrase: list[str]) -> set[int]:
    if not phrase:
        return set()
    n = len(phrase)
    for i in range(len(words) - n + 1):
        if words[i:i + n] == phrase:
            return set(range(i, i + n))
    return set()


class ListScene(CardScene):
    kind = "list"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        items = self.shot.get("items", [])
        title = self.shot.get("title")
        st_t = self.style("font_display", 70, "black", color=th["fg"], upper=True)
        st_i = self.style("font_body", 46, "bold", color=th["fg"], max_width=int(W * 0.62))
        st_n = self.style("font_display", 52, "black", color=th["box_fg"])
        y = H * 0.2
        if title:
            text.sprite(title, st_t).draw(cr, W * 0.14, y, alpha=ease.out_cubic(ease.progress(t, 0.05, 0.4)))
            y += 120 * s
        gap = min(130 * s, (H * 0.72 - y) / max(1, len(items)))
        for i, item in enumerate(items):
            at = float(item.get("at", 0.3 + i * 0.6)) if isinstance(item, dict) else 0.3 + i * 0.6
            label = item.get("text") if isinstance(item, dict) else str(item)
            a = ease.out_cubic(ease.progress(t, at, 0.45))
            if a <= 0:
                continue
            x = W * 0.14 + (1 - a) * -40 * s
            box = 76 * s
            draw.rgb(cr, th["accent"], a)
            draw.rounded_rect(cr, x, y, box, box, 6 * s)
            cr.fill()
            text.sprite(str(i + 1), st_n).draw(cr, x + box / 2, y + box / 2, anchor="cm", alpha=a)
            text.sprite(label, st_i).draw(cr, x + box + 30 * s, y + box / 2, anchor="lm", alpha=a)
            y += gap


class CompareScene(CardScene):
    kind = "compare"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        sides = [self.shot.get("left", {}), self.shot.get("right", {})]
        cols = [th["accent"], th["palette"][1]]
        rows = max(len(sides[0].get("rows", [])), len(sides[1].get("rows", [])))
        # each side keeps to its own column: long names wrap (and shrink) instead of meeting in
        # the middle; rows start under the taller name on both sides
        col_w = int(W * 0.40)
        names = []
        for side in sides:
            for size in (76, 62, 52):
                st_name = self.style("font_display", size, "black", color=th["fg"], upper=True, max_width=col_w,
                                     align="center", line_height=1.0)
                sp = text.sprite(side.get("name", ""), st_name)
                if sp.h <= 2.3 * size * s:
                    break
            names.append(sp)
        name_h = max(sp.h for sp in names)
        st_lab = self.style("font_body", 28, "semibold", color=th["muted"], upper=True, tracking=2 * s,
                            max_width=col_w, align="center")
        st_val = self.style("font_display", 64, "black", color=th["fg"], max_width=col_w, align="center")
        for k, side in enumerate(sides):
            a = ease.out_cubic(ease.progress(t, 0.1 + 0.25 * k, 0.5))
            cx = W * (0.28 if k == 0 else 0.72)
            y = H * 0.16
            fl = assets.flag(side["iso2"]) if side.get("iso2") else None
            if fl:
                if not hasattr(self, "_flags"):
                    self._flags = {}
                surf = self._flags.get(fl) or draw.image_surface(fl, 240)
                self._flags[fl] = surf
                fw, fh = 150 * s, 150 * s * surf.get_height() / surf.get_width()
                cr.save()
                cr.translate(cx - fw / 2, y)
                cr.scale(fw / surf.get_width(), fh / surf.get_height())
                cr.set_source_surface(surf, 0, 0)
                cr.paint_with_alpha(a)
                cr.restore()
                y += fh + 20 * s
            names[k].draw(cr, cx, y + (name_h - names[k].h) / 2, anchor="ct", alpha=a)
            draw.rgb(cr, cols[k], a)
            cr.rectangle(cx - 90 * s, y + name_h + 16 * s, 180 * s, 6 * s)
            cr.fill()
            y += name_h + 60 * s
            for r, row in enumerate(side.get("rows", [])):
                at = float(row[2]) if len(row) > 2 else 0.8 + r * 0.55
                b = ease.out_cubic(ease.progress(t, at, 0.45))
                lab = text.sprite(str(row[0]), st_lab)
                lab.draw(cr, cx, y, anchor="ct", alpha=b)
                text.sprite(str(row[1]), st_val).draw(cr, cx, y + lab.h + 12 * s, anchor="ct", alpha=b)
                y += (H * 0.84 - y) / max(rows - r, 1) if rows - r > 1 else 0
        draw.rgb(cr, th["fg"], 0.25)
        cr.rectangle(W / 2 - 1, H * 0.18, 2, H * 0.66)
        cr.fill()
        vs = text.sprite("VS", self.style("font_display", 54, "black", color=th["muted"]))
        vs.draw(cr, W / 2, H * 0.5, anchor="cm", alpha=0.8)


class TimelineScene(CardScene):
    kind = "timeline"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        th = self.theme
        events = self.shot.get("events", [])
        if not events:
            return
        n = len(events)
        fit = W * 0.78 / max(n - 1, 1)
        spacing = max(fit, W * 0.2)
        total = spacing * (n - 1)
        times = [float(e.get("at", 0.3 + i * 0.9)) for i, e in enumerate(events)]
        cur = max(sum(1 for tt in times if t >= tt) - 1, 0)
        overflow = max(0.0, total - W * 0.78)

        def pan(i: int) -> float:
            # keep event i inside the frame; never scroll past either end
            return min(max(0.0, i * spacing - W * 0.7), overflow)

        k = ease.in_out_cubic(ease.progress(t, times[cur], 0.8))
        offset = pan(cur - 1) + (pan(cur) - pan(cur - 1)) * k if cur > 0 else pan(0)
        x0 = W * 0.11 - offset
        y = H * 0.55
        line_frac = ease.out_cubic(ease.progress(t, 0.0, 0.8))
        draw.rgb(cr, th["fg"], 0.6)
        cr.rectangle(0, y - 2 * s, W * line_frac, 4 * s)
        cr.fill()
        st_d = self.style("font_display", 54, "black", color=th["emph"])
        st_l = self.style("font_body", 32, "semibold", color=th["fg"], max_width=int(min(spacing * 0.86, W * 0.3)),
                          align="center")
        margin = 40 * s

        def inside(x: float, w: float) -> float:
            """Keep a label in frame while its marker is on screen (labels may sit off-centre)."""
            if not 0 <= x <= W:
                return x
            return min(max(x, margin + w / 2), W - margin - w / 2)
        for i, e in enumerate(events):
            a = ease.out_back(ease.progress(t, times[i], 0.5))
            if a <= 0:
                continue
            x = x0 + i * spacing
            draw.marker(cr, x, y, th["accent"], r=11 * s * min(a, 1.2), ring=th["fg"])
            up = i % 2 == 0
            d = text.sprite(str(e.get("date", "")), st_d)
            l = text.sprite(str(e.get("label", "")), st_l)
            al = min(1.0, a)
            dx, lx = inside(x, d.w), inside(x, l.w)
            if up:
                d.draw(cr, dx, y - 40 * s, anchor="cb", alpha=al)
                l.draw(cr, lx, y - 40 * s - d.h - 10 * s, anchor="cb", alpha=al)
            else:
                d.draw(cr, dx, y + 40 * s, anchor="ct", alpha=al)
                l.draw(cr, lx, y + 40 * s + d.h + 10 * s, anchor="ct", alpha=al)


class HeadlinesScene(CardScene):
    """News cards stacking in (outlet, date, headline) with a highlighter on the key phrase."""
    kind = "headlines"

    def draw(self, cr, t):
        self.bg(cr, t)
        s, W, H = self.ctx.s, self.ctx.width, self.ctx.height
        items = self.shot.get("items", [])[:4]
        n = len(items)
        cw = W * 0.58
        st_o = TextStyle(role="sans", size=int(26 * s), weight="extrabold", color=(150, 30, 30), upper=True)
        st_d = TextStyle(role="sans", size=int(22 * s), weight="medium", color=(110, 110, 110))
        st_h = TextStyle(role="serif", size=int(44 * s), weight="bold", color=(20, 20, 20),
                         max_width=int(cw - 70 * s), line_height=1.15)
        heads = [text.sprite(str(it.get("headline", "")), st_h) for it in items]
        heights = [hs.h + 120 * s for hs in heads]
        step = min(max(heights) + 34 * s, (H * 0.86 - max(heights)) / max(n - 1, 1)) if n > 1 else 0
        for i, it in enumerate(items):
            at = float(it.get("at", 0.2 + i * 0.8))
            a = ease.out_cubic(ease.progress(t, at, 0.5))
            if a <= 0:
                continue
            chh = heights[i]
            cx = W * 0.5 + (i - (n - 1) / 2) * 60 * s
            cy = H * 0.5 + (i - (n - 1) / 2) * step
            rot = math.radians((-1.4, 1.1, -0.8, 1.3)[i % 4])
            cr.save()
            cr.translate(cx, cy + (1 - a) * 80 * s)
            cr.rotate(rot)
            draw.soft_shadow_rect(cr, -cw / 2, -chh / 2, cw, chh, 6 * s, alpha=0.6 * a)
            draw.rgb(cr, (250, 249, 246), a)
            draw.rounded_rect(cr, -cw / 2, -chh / 2, cw, chh, 6 * s)
            cr.fill()
            text.sprite(str(it.get("outlet", "")), st_o).draw(cr, -cw / 2 + 34 * s, -chh / 2 + 26 * s, alpha=a)
            text.sprite(str(it.get("date", "")), st_d).draw(cr, cw / 2 - 34 * s, -chh / 2 + 28 * s, anchor="rt", alpha=a)
            hsp = heads[i]
            hx, hy = -cw / 2 + 34 * s, -chh / 2 + 78 * s
            if it.get("highlight") and hsp.line_boxes:
                hk = ease.in_out_cubic(ease.progress(t, at + 0.6, 0.4 + 0.4 * len(hsp.line_boxes)))
                total = sum(b[2] for b in hsp.line_boxes)
                budget = total * hk
                for bx, by, bw, bh in hsp.line_boxes:
                    w = min(bw, budget)
                    budget -= w
                    if w <= 0:
                        break
                    draw.rgb(cr, (255, 222, 0), 0.75 * a)
                    cr.rectangle(hx + bx - 4, hy + by + bh * 0.12, w + 8, bh * 0.8)
                    cr.fill()
            hsp.draw(cr, hx, hy, alpha=a)
            cr.restore()
