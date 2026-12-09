"""Stock footage on screen: full-screen B-roll with a slow push-in (Ken Burns), the style's
grade (applied when the clip was cut), an optional caption box or lower-third place label, and
the clip's credit in the corner, as news and documentary channels do.

Frames come from the clip cut for the shot (footage/clip_NNN.mp4 in the run folder) through a
persistent ffmpeg decoder per clip and per process: the renderer moves forward through time, so
each frame is one read from a pipe; a jump backwards or far ahead reopens the decoder at that
point."""

from __future__ import annotations

import subprocess
from pathlib import Path

import cairo

from explainer.visuals import draw, ease, text
from explainer.visuals.scenes.base import Scene
from explainer.visuals.text import TextStyle


class ClipReader:
    """Sequential BGRA frames of a video file at a fixed size and frame rate."""

    def __init__(self, path: Path, w: int, h: int, fps: int):
        self.path, self.w, self.h, self.fps = path, w, h, fps
        self.proc: subprocess.Popen | None = None
        self.next = 0
        self.buf = bytearray(w * h * 4)
        self.view = memoryview(self.buf)
        self.surface = cairo.ImageSurface.create_for_data(self.buf, cairo.FORMAT_ARGB32, w, h, w * 4)
        self.have = False

    def _open(self, idx: int) -> None:
        self.close()
        cmd = ["ffmpeg", "-v", "error", "-ss", f"{idx / self.fps:.3f}", "-i", str(self.path), "-an",
               "-vf", f"scale={self.w}:{self.h}:force_original_aspect_ratio=increase,crop={self.w}:{self.h},fps={self.fps}",
               "-f", "rawvideo", "-pix_fmt", "bgra", "-"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.next = idx

    def _read(self) -> bool:
        assert self.proc is not None and self.proc.stdout is not None
        got = 0
        n = len(self.buf)
        while got < n:
            k = self.proc.stdout.readinto(self.view[got:])
            if not k:
                return False
            got += k
        return True

    def frame(self, idx: int) -> cairo.ImageSurface | None:
        if self.proc is None or idx < self.next or idx > self.next + self.fps * 2:
            self._open(max(0, idx))
        while self.next <= idx:
            if not self._read():
                # past the end of the clip: hold the last frame
                self.close()
                self.next = idx + 1
                break
            self.have = True
            self.next += 1
        if not self.have:
            return None
        self.surface.mark_dirty()
        return self.surface

    def close(self) -> None:
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            self.proc = None


_READERS: dict[tuple, ClipReader] = {}


def reader(path: Path, w: int, h: int, fps: int) -> ClipReader:
    key = (str(path), w, h, fps)
    r = _READERS.get(key)
    if r is None:
        if len(_READERS) > 6:      # a worker moves forward: old clips are done
            for k in list(_READERS)[:-3]:
                _READERS.pop(k).close()
        r = _READERS[key] = ClipReader(path, w, h, fps)
    return r


def close_all() -> None:
    for r in _READERS.values():
        r.close()
    _READERS.clear()


def clip_path(ctx, rel: str | None) -> Path | None:
    if not rel:
        return None
    p = Path(rel)
    if not p.is_absolute():
        p = Path(ctx.run_dir or ".") / p
    return p if p.exists() else None


def paint_clip(cr: cairo.Context, ctx, path: Path, t: float, *, zoom: float = 1.0, dx: float = 0.0,
               dy: float = 0.0, alpha: float = 1.0) -> bool:
    surf = reader(path, ctx.width, ctx.height, ctx.fps).frame(int(round(t * ctx.fps)))
    if surf is None:
        return False
    W, H = ctx.width, ctx.height
    cr.save()
    cr.translate(W / 2 + dx, H / 2 + dy)
    cr.scale(zoom, zoom)
    cr.translate(-W / 2, -H / 2)
    cr.set_source_surface(surf, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_GOOD)
    cr.paint_with_alpha(alpha)
    cr.restore()
    return True


class FootageScene(Scene):
    kind = "footage"

    def __init__(self, shot: dict, ctx):
        super().__init__(shot, ctx)
        self.path = clip_path(ctx, shot.get("clip"))
        # alternate push-in and pull-out, drifting toward one side, so consecutive clips differ
        k = int(float(shot.get("start", 0)) * 10) % 4
        self.z0, self.z1 = (1.0, 1.07) if k % 2 == 0 else (1.07, 1.0)
        self.drift = (-1, 1, 1, -1)[k] * 18 * ctx.s

    def draw(self, cr: cairo.Context, t: float) -> None:
        W, H, s = self.ctx.width, self.ctx.height, self.ctx.s
        p = ease.in_out_sine(min(1.0, max(0.0, t / max(self.duration, 0.1))))
        ok = self.path is not None and paint_clip(cr, self.ctx, self.path, t, zoom=self.z0 + (self.z1 - self.z0) * p,
                                                  dx=self.drift * (p - 0.5))
        if not ok:
            self.background(cr, t)
        # gentle darkening at the bottom so captions and credits read on any picture
        g = cairo.LinearGradient(0, H * 0.55, 0, H)
        g.add_color_stop_rgba(0, 0, 0, 0, 0.0)
        g.add_color_stop_rgba(1, 0, 0, 0, 0.45)
        cr.set_source(g)
        cr.rectangle(0, H * 0.55, W, H * 0.45)
        cr.fill()
        if self.theme.get("hud"):
            self._hud_corners(cr)
        sup = set(self.shot.get("suppress", []))
        if self.shot.get("caption") and "caption" not in sup:
            self.caption(cr, t, self.shot.get("caption"))
        elif self.shot.get("label") and "label" not in sup:
            self._label(cr, t, str(self.shot["label"]))
        if "credit" not in sup:
            credit(cr, self.ctx, self.shot.get("credit"), ease.fade_in_out(t, 0.0, self.duration, 0.5, 0.3))

    def _label(self, cr, t: float, label: str) -> None:
        """News lower third: accent bar and the place name, sliding in."""
        s, H = self.ctx.s, self.ctx.height
        a = ease.out_cubic(ease.progress(t, 0.35, 0.45))
        if a <= 0:
            return
        th = self.theme
        st = TextStyle(role=th["font_display"], size=int(46 * s), weight="black", color=th["fg"], upper=True,
                       shadow=0.6, shadow_blur=8)
        with text.tagged("label"):
            sp = text.sprite(label[:48], st)
            x, y = 70 * s + (1 - a) * -30 * s, H - 150 * s
            draw.rgb(cr, th["accent"], a)
            cr.rectangle(x, y - sp.h * 0.1, 8 * s, sp.h * 1.2)
            cr.fill()
            sp.draw(cr, x + 22 * s, y, alpha=a)

    def _hud_corners(self, cr) -> None:
        """Dossier style: thin viewfinder corners over footage."""
        W, H, s = self.ctx.width, self.ctx.height, self.ctx.s
        m, L = 22 * s, 32 * s      # outside the chapter tag's box
        draw.rgb(cr, self.theme["fg"], 0.55)
        cr.set_line_width(2 * s)
        for x, y, sx, sy in ((m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)):
            cr.move_to(x, y + sy * L)
            cr.line_to(x, y)
            cr.line_to(x + sx * L, y)
        cr.stroke()


def credit(cr: cairo.Context, ctx, note: str | None, alpha: float) -> None:
    """Small footage credit, bottom right (attribution for CC BY clips)."""
    if not note or alpha <= 0:
        return
    th = ctx.theme
    st = TextStyle(role=th["font_body"], size=int(17 * ctx.s), weight="medium", color=(235, 235, 235), shadow=0.8,
                   max_width=int(ctx.width * 0.42))
    with text.tagged("credit"):
        text.sprite(f"Footage: {note}", st).draw(cr, ctx.width - 48 * ctx.s, ctx.height - 30 * ctx.s,
                                                 alpha=alpha * 0.85, anchor="rb")
