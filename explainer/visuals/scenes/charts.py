"""Data shots: ranked bars, line charts and share (waffle) grids. Data comes only from the
research dossier's datasets (every value carries its source), so a chart is never invented."""

from __future__ import annotations

import math

import numpy as np

from explainer.visuals import assets, draw, ease, text
from explainer.visuals.scenes.base import source_note
from explainer.visuals.scenes.cards import CardScene, format_number, parse_number


def nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / max(n, 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw), default=10 * mag)
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 0.5:
        ticks.append(round(v, 10))
        v += step
    return ticks


def compact(v: float, unit: str = "") -> str:
    """12500000 -> '12.5M'; unit may be a prefix ('$') or a suffix ('%', ' bpd')."""
    a = abs(v)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div * 0.999 and a >= 10_000:
            s = f"{v / div:.1f}".rstrip("0").rstrip(".") + suf
            break
    else:
        s = f"{v:,.1f}".rstrip("0").rstrip(".") if a < 100 and v != int(v) else f"{v:,.0f}"
    if unit.startswith(("$", "€", "£", "¥")):
        return unit + s
    return s + unit


class _Chart(CardScene):
    def frame(self, cr, t):
        self.bg(cr, t)
        th, s, W = self.theme, self.ctx.s, self.ctx.width
        a = ease.out_cubic(ease.progress(t, 0.0, 0.45))
        if self.shot.get("title"):
            st = self.style("font_display", 64, "black", color=th["fg"], upper=True, max_width=int(W * 0.8))
            text.sprite(self.shot["title"], st).draw(cr, 110 * s, 80 * s, alpha=a)
        if self.shot.get("subtitle"):
            st = self.style("font_body", 30, "medium", color=th["muted"])
            text.sprite(self.shot["subtitle"], st).draw(cr, 112 * s, 168 * s, alpha=a)
        source_note(cr, self.ctx, self.shot.get("source"), a)


class BarsScene(_Chart):
    kind = "bars"

    def draw(self, cr, t):
        self.frame(cr, t)
        th, s, W, H = self.theme, self.ctx.s, self.ctx.width, self.ctx.height
        items = sorted(self.shot.get("items", []), key=lambda i: -float(i.get("value", 0)))[:10]
        if not items:
            return
        unit = self.shot.get("unit", "")
        vmax = max(float(i["value"]) for i in items) or 1.0
        top, bottom = 230 * s, H - 110 * s
        row = min(92 * s, (bottom - top) / len(items))
        bar_h = row * 0.66
        x0 = 560 * s
        max_w = W - x0 - 260 * s
        hl = str(self.shot.get("highlight", "")).lower()
        start = float(self.shot.get("at", 0.3))
        st_l = self.style("font_body", int(min(36, row / s * 0.42)), "bold", color=th["fg"])
        st_v = self.style("font_display", int(min(44, row / s * 0.5)), "black", color=th["fg"])
        for k, it in enumerate(items):
            at = float(it.get("at", start + k * 0.12))
            g = ease.out_expo(ease.progress(t, at, 1.1))
            a = ease.out_cubic(ease.progress(t, at, 0.3))
            if a <= 0:
                continue
            y = top + k * row
            is_hl = hl and hl in str(it.get("label", "")).lower()
            col = self.col(it.get("color")) if it.get("color") else (th["accent"] if is_hl or not hl else
                                                                    tuple(int(c * 0.55 + b * 0.45) for c, b in zip(th["fg"], th["bg"])))
            label_right = x0 - 18 * s
            if it.get("iso2"):
                fl = assets.flag(it["iso2"])
                if fl:
                    cache = self.__dict__.setdefault("_flags", {})
                    surf = cache.get(fl) or draw.image_surface(fl, 120)
                    cache[fl] = surf
                    fh = bar_h * 0.8
                    fw = fh * surf.get_width() / surf.get_height()
                    cr.save()
                    cr.translate(x0 - fw - 14 * s, y + (bar_h - fh) / 2)
                    cr.scale(fw / surf.get_width(), fh / surf.get_height())
                    cr.set_source_surface(surf, 0, 0)
                    cr.paint_with_alpha(a)
                    cr.restore()
                    label_right = x0 - fw - 30 * s
            text.sprite(str(it.get("label", "")), st_l).draw(cr, label_right, y + bar_h / 2, anchor="rm", alpha=a)
            w = max_w * float(it["value"]) / vmax * g
            draw.rgb(cr, col, a)
            draw.rounded_rect(cr, x0, y, max(w, 2 * s), bar_h, 4 * s)
            cr.fill()
            shown = compact(float(it["value"]) * g, unit) if g < 0.999 else (it.get("display") or compact(float(it["value"]), unit))
            text.sprite(shown, st_v).draw(cr, x0 + w + 16 * s, y + bar_h / 2, anchor="lm", alpha=a)


class LineScene(_Chart):
    kind = "line"

    def draw(self, cr, t):
        self.frame(cr, t)
        th, s, W, H = self.theme, self.ctx.s, self.ctx.width, self.ctx.height
        series = [sr for sr in self.shot.get("series", []) if len(sr.get("points", [])) >= 2]
        if not series:
            return
        unit = self.shot.get("unit", "")
        xs = [float(p[0]) for sr in series for p in sr["points"]]
        ys = [float(p[1]) for sr in series for p in sr["points"]]
        x_lo, x_hi = min(xs), max(xs)
        y_lo = min(0.0, min(ys)) if self.shot.get("zero", True) else min(ys)
        ticks = nice_ticks(y_lo, max(ys) * 1.05)
        y_lo, y_hi = ticks[0], ticks[-1]
        L, R, T, B = 200 * s, W - 300 * s, 240 * s, H - 150 * s

        def px(x, y):
            return (L + (x - x_lo) / max(x_hi - x_lo, 1e-9) * (R - L),
                    B - (y - y_lo) / max(y_hi - y_lo, 1e-9) * (B - T))

        a = ease.out_cubic(ease.progress(t, 0.1, 0.5))
        st_t = self.style("font_body", 26, "semibold", color=th["muted"])
        cr.set_line_width(1.2 * s)
        for v in ticks:
            _, y = px(x_lo, v)
            draw.rgb(cr, th["fg"], 0.14 * a)
            cr.move_to(L, y)
            cr.line_to(R, y)
            cr.stroke()
            text.sprite(compact(v, unit), st_t).draw(cr, L - 18 * s, y, anchor="rm", alpha=a)
        # x labels: first, last and a few between
        xt = sorted({p[0] for sr in series for p in sr["points"]})
        step = max(1, len(xt) // 6)
        for i, xv in enumerate(xt):
            if i % step and i != len(xt) - 1:
                continue
            x, _ = px(float(xv), y_lo)
            lab = str(int(xv)) if float(xv) == int(float(xv)) else str(xv)
            text.sprite(lab, st_t).draw(cr, x, B + 16 * s, anchor="ct", alpha=a)
        start = float(self.shot.get("at", 0.4))
        dur = float(self.shot.get("draw_seconds", max(1.5, min(4.0, self.duration * 0.55))))
        k = ease.in_out_sine(ease.progress(t, start, dur))
        st_end = self.style("font_display", 40, "black", color=th["fg"])
        st_name = self.style("font_body", 26, "bold", color=th["fg"])
        for j, sr in enumerate(series):
            col = self.col(sr.get("color") or f"p{j}")
            pts = np.array([px(float(x), float(y)) for x, y in sorted(sr["points"], key=lambda p: float(p[0]))])
            part = draw.trim_polyline(pts, k)
            if len(part) < 2:
                continue
            # soft area under the main series
            if j == 0 and len(series) == 1:
                cr.move_to(part[0][0], B)
                for x, y in part:
                    cr.line_to(x, y)
                cr.line_to(part[-1][0], B)
                cr.close_path()
                draw.rgb(cr, col, 0.16)
                cr.fill()
            cr.set_line_width(6 * s)
            cr.set_line_join(1)
            cr.set_line_cap(1)
            draw.rgb(cr, col)
            draw.path_polyline(cr, part)
            cr.stroke()
            ex, ey = part[-1]
            draw.marker(cr, ex, ey, col, r=8 * s, ring=th["bg"])
            # running value at the pen tip
            n = len(sr["points"])
            idx = min(n - 1, int(round(k * (n - 1))))
            val = sorted(sr["points"], key=lambda p: float(p[0]))[idx][1]
            text.sprite(compact(float(val), unit), st_end).draw(cr, ex + 18 * s, ey, anchor="lm")
            if sr.get("name") and len(series) > 1:
                text.sprite(sr["name"], st_name).draw(cr, ex + 18 * s, ey + 34 * s, anchor="lm", alpha=k)
        for ann in self.shot.get("annotations", []):
            try:
                xv = float(ann["x"])
            except (KeyError, TypeError, ValueError):
                continue
            frac = (xv - x_lo) / max(x_hi - x_lo, 1e-9)
            b = ease.out_cubic(ease.progress(k, frac, 0.08)) if k < 1 else 1.0
            if b <= 0:
                continue
            x, _ = px(xv, y_lo)
            draw.dashed_line(cr, np.array([[x, B], [x, T]]), th["fg"], 2 * s, b, dash=(8 * s, 8 * s), alpha=0.6, glow=False)
            st_a = self.style("font_label", 30, "bold", color=th["fg"], upper=True, max_width=int(320 * s),
                              shadow=0.6 if not th.get("paper") else 0)
            text.sprite(str(ann.get("text", "")), st_a).draw(cr, x + 12 * s, T + 10 * s, alpha=b)


class WaffleScene(_Chart):
    """'One in five' as a 10x10 grid filling up: shares that are hard to feel as a number."""
    kind = "share"

    def draw(self, cr, t):
        self.frame(cr, t)
        th, s, W, H = self.theme, self.ctx.s, self.ctx.width, self.ctx.height
        p = parse_number(str(self.shot.get("value", "0")))
        pct = max(0.0, min(100.0, p[1] if p else 0.0))
        start = float(self.shot.get("at", 0.3))
        k = ease.in_out_cubic(ease.progress(t, start, 1.6))
        cell, gap = 46 * s, 10 * s
        size = 10 * cell + 9 * gap
        x0, y0 = W * 0.16, (H - size) / 2 + 30 * s
        filled = pct * k
        for i in range(100):
            r, c = divmod(i, 10)
            x, y = x0 + c * (cell + gap), y0 + (9 - r) * (cell + gap)
            f = max(0.0, min(1.0, filled - i))
            draw.rgb(cr, th["fg"], 0.12)
            draw.rounded_rect(cr, x, y, cell, cell, 6 * s)
            cr.fill()
            if f > 0:
                draw.rgb(cr, th["accent"], 1.0)
                draw.rounded_rect(cr, x, y + cell * (1 - f), cell, cell * f, 6 * s)
                cr.fill()
        shown = format_number(p[0], p[1] * k, p[2], p[3], p[4]) if p else str(self.shot.get("value"))
        st_v = self.style("font_display", 200, "black", color=th["accent"])
        text.sprite(shown, st_v).draw(cr, x0 + size + 120 * s, H / 2 - 30 * s, anchor="lb")
        st_l = self.style("font_body", 46, "bold", color=th["fg"], max_width=int(W - (x0 + size + 220 * s)))
        b = ease.out_cubic(ease.progress(t, start + 0.6, 0.5))
        text.sprite(self.shot.get("label", ""), st_l).draw(cr, x0 + size + 124 * s, H / 2 + 10 * s, alpha=b)
