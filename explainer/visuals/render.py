"""Timeline -> video.

The timeline is a flat list of shots with absolute start times and durations (built by the
planner from the narration's word timings). For each frame the renderer finds the shot on
screen, draws it (and, inside a transition window, the previous shot too) and adds the global
layers: chapter tag, film grain, vignette.

Frames are rendered in parallel: the frame range is cut into chunks; each worker process draws
its chunk with cairo and pipes raw BGRA frames into its own ffmpeg/x264 encoder; the segments
are then concatenated without re-encoding. Workers fork after the basemap rasters are loaded, so
those large arrays are shared, not copied."""

from __future__ import annotations

import json
import math
import multiprocessing as mp
import os
import subprocess
import time
from pathlib import Path

import cairo

from explainer import config
from explainer.run_state import log
from explainer.visuals import basemap, draw, ease, theme as themes
from explainer.visuals.scenes import Ctx, make
from explainer.visuals.scenes.base import chapter_tag

TRANSITIONS = ("cut", "fade", "push", "wipe", "zoom")


class Timeline:
    def __init__(self, data: dict, width: int | None = None, height: int | None = None, fps: int | None = None):
        self.data = data
        self.width = width or data.get("width", config.WIDTH)
        self.height = height or data.get("height", config.HEIGHT)
        self.fps = fps or data.get("fps", config.FPS)
        self.duration = float(data["duration"])
        self.shots = data["shots"]
        self.chapters = data.get("chapters", [])
        self.style = data.get("style", config.DEFAULT_STYLE)
        self.theme = themes.get(self.style)
        self.ctx = Ctx(theme=self.theme, width=self.width, height=self.height, fps=self.fps, style=self.style,
                       run_dir=data.get("run_dir", ""))
        self._scenes: dict[int, object] = {}
        self._starts = [float(s["start"]) for s in self.shots]

    @property
    def n_frames(self) -> int:
        return int(math.ceil(self.duration * self.fps))

    def scene(self, i: int):
        sc = self._scenes.get(i)
        if sc is None:
            # keep the cache small: a worker moves forward through the timeline
            for k in [k for k in self._scenes if k < i - 1]:
                del self._scenes[k]
            sc = make(self.shots[i], self.ctx)
            self._scenes[i] = sc
        return sc

    def index_at(self, T: float) -> int:
        lo, hi = 0, len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= T:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def chapter_at(self, T: float) -> dict | None:
        cur = None
        for ch in self.chapters:
            if ch["start"] <= T:
                cur = ch
        return cur

    def draw_frame(self, cr: cairo.Context, f: int) -> None:
        T = f / self.fps
        self.ctx.frame = f
        i = self.index_at(T)
        shot = self.shots[i]
        t = T - float(shot["start"])
        tr = shot.get("transition") or {}
        kind, dur = tr.get("type", "cut"), float(tr.get("duration", 0.0))
        if i > 0 and kind != "cut" and t < dur:
            prev = self.shots[i - 1]
            k = ease.in_out_cubic(t / max(dur, 1e-6))
            self._transition(cr, kind, k, i - 1, T - float(prev["start"]), i, t)
        else:
            self.scene(i).draw(cr, t)
        self._overlays(cr, T, shot)

    def _layer(self, idx: int, t: float) -> cairo.ImageSurface:
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, self.width, self.height)
        self.scene(idx).draw(cairo.Context(surf), t)
        return surf

    def _transition(self, cr, kind, k, ia, ta, ib, tb) -> None:
        W, H = self.width, self.height
        a = self._layer(ia, ta)
        b = self._layer(ib, tb)
        if kind == "push":
            cr.set_source_surface(a, -W * k, 0)
            cr.paint()
            cr.set_source_surface(b, W * (1 - k), 0)
            cr.paint()
        elif kind == "wipe":
            cr.set_source_surface(a, 0, 0)
            cr.paint()
            x = (W + H * 0.4) * k
            cr.move_to(0, 0)
            cr.line_to(x, 0)
            cr.line_to(x - H * 0.4, H)
            cr.line_to(0, H)
            cr.close_path()
            cr.save()
            cr.clip()
            cr.set_source_surface(b, 0, 0)
            cr.paint()
            cr.restore()
            draw.rgb(cr, self.theme["accent"])
            cr.set_line_width(10 * self.ctx.s)
            cr.move_to(x, 0)
            cr.line_to(x - H * 0.4, H)
            cr.stroke()
        elif kind == "zoom":
            z = 1 + 0.12 * k
            cr.save()
            cr.translate(W / 2, H / 2)
            cr.scale(z, z)
            cr.translate(-W / 2, -H / 2)
            cr.set_source_surface(a, 0, 0)
            cr.paint()
            cr.restore()
            cr.set_source_surface(b, 0, 0)
            cr.paint_with_alpha(k)
        else:  # fade
            cr.set_source_surface(a, 0, 0)
            cr.paint()
            cr.set_source_surface(b, 0, 0)
            cr.paint_with_alpha(k)

    def _overlays(self, cr, T: float, shot: dict) -> None:
        th = self.theme
        if shot.get("type") not in ("chapter", "title") and "chapter_tag" not in shot.get("suppress", []):
            ch = self.chapter_at(T)
            if ch:
                a = ease.fade_in_out(T, ch["start"], ch.get("end", self.duration), 0.6, 0.4)
                chapter_tag(cr, self.ctx, ch, a)
        if th.get("vignette"):
            draw.vignette(cr, self.width, self.height, th["vignette"] * 0.6)
        g = th.get("grain", 0) if config.FILM_GRAIN else 0
        if g:
            draw.grain(cr, self.width, self.height, self.ctx.frame, g)


# --------------------------------------------------------------------------------------------
# parallel encode
# --------------------------------------------------------------------------------------------
_TL: Timeline | None = None


def _encoder(path: Path, w: int, h: int, fps: int) -> subprocess.Popen:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra",
           "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", config.X264_PRESET,
           "-crf", str(config.X264_CRF), "-pix_fmt", "yuv420p", "-g", str(fps * 2), "-threads", "2",
           "-movflags", "+faststart", str(path)]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


def _render_chunk(args) -> tuple[int, str, float]:
    k, f0, f1, out = args
    tl = _TL
    assert tl is not None
    t0 = time.time()
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, tl.width, tl.height)
    stride = surf.get_stride()
    assert stride == tl.width * 4
    enc = _encoder(Path(out), tl.width, tl.height, tl.fps)
    try:
        for f in range(f0, f1):
            cr = cairo.Context(surf)
            cr.set_operator(cairo.OPERATOR_SOURCE)
            cr.set_source_rgb(0, 0, 0)
            cr.paint()
            cr.set_operator(cairo.OPERATOR_OVER)
            tl.draw_frame(cr, f)
            surf.flush()
            enc.stdin.write(bytes(surf.get_data()))
    finally:
        enc.stdin.close()
        enc.wait()
        from explainer.visuals.scenes.footage import close_all
        close_all()
    if enc.returncode:
        raise RuntimeError(f"ffmpeg failed on chunk {k}")
    return k, out, time.time() - t0


def chunks_for(tl: Timeline, workers: int, max_len: int | None = None) -> list[tuple[int, int]]:
    """Cut the frame range near shot boundaries, so each worker builds few scene caches."""
    n = tl.n_frames
    target = max(tl.fps * 4, n // max(1, workers * 3))
    if max_len:
        target = min(target, max_len)
    bounds = sorted({int(round(float(s["start"]) * tl.fps)) for s in tl.shots} | {0, n})
    out, cur = [], 0
    while cur < n:
        end = min(n, cur + target)
        near = [b for b in bounds if cur + target * 0.6 <= b <= cur + target * 1.4]
        if near and end < n:
            end = min(near, key=lambda b: abs(b - (cur + target)))
        out.append((cur, end))
        cur = end
    return out


def render(timeline: dict, out: Path, *, workers: int | None = None, preview: bool = False,
           frames: tuple[int, int] | None = None) -> Path:
    global _TL
    w, h, fps = (960, 540, 15) if preview else (None, None, None)
    tl = Timeline(timeline, w, h, fps)
    # load shared rasters before forking
    for name in ("shade_0", "shade_1", "shade_2", "shade_3", "land_rgb", "ocean_lum", "landmask"):
        basemap._arr(name)
    from explainer.visuals import geo
    geo.gazetteer()
    for d in ("110m", "50m", "10m"):
        geo.countries(d)
    _TL = tl
    from explainer.visuals.scenes.footage import close_all
    close_all()                     # no clip decoder may be shared by forked workers
    workers = workers or config.RENDER_WORKERS
    seg_dir = out.parent / (out.stem + "_segments")
    seg_dir.mkdir(parents=True, exist_ok=True)
    ranges = [frames] if frames else chunks_for(tl, workers)
    jobs = [(k, a, b, str(seg_dir / f"seg_{k:04d}.mp4")) for k, (a, b) in enumerate(ranges)]
    log(f"render: {tl.n_frames} frames ({tl.duration:.1f}s) at {tl.width}x{tl.height}@{tl.fps}, "
        f"{len(jobs)} chunks on {workers} workers")
    t0 = time.time()
    results = []
    ctx = mp.get_context("fork")
    with ctx.Pool(workers) as pool:
        for k, path, dt in pool.imap_unordered(_render_chunk, jobs):
            results.append((k, path))
            done = len(results)
            if done % max(1, len(jobs) // 10) == 0 or done == len(jobs):
                log(f"render: {done}/{len(jobs)} chunks, {time.time() - t0:.0f}s")
    results.sort()
    lst = seg_dir / "list.txt"
    lst.write_text("".join(f"file '{Path(p).name}'\n" for _, p in results))
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i",
                    str(lst), "-c", "copy", "-movflags", "+faststart", str(out)], check=True)
    for _, p in results:
        os.remove(p)
    lst.unlink()
    seg_dir.rmdir()
    log(f"render: done in {time.time() - t0:.0f}s -> {out.name}")
    return out


def still(timeline: dict, T: float, out: Path, scale: float = 1.0) -> Path:
    """One frame at time T (for review sheets and thumbnails)."""
    tl = Timeline(timeline, int(config.WIDTH * scale), int(config.HEIGHT * scale))
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, tl.width, tl.height)
    tl.draw_frame(cairo.Context(surf), int(T * tl.fps))
    surf.write_to_png(str(out))
    return out


def mux(video: Path, audio: Path, out: Path, subtitles: Path | None = None) -> Path:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(video), "-i", str(audio)]
    if subtitles and subtitles.exists():
        cmd += ["-i", str(subtitles), "-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:s", "mov_text",
                "-metadata:s:s:0", "language=eng"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]
    # length follows the picture (-shortest would cut at the last subtitle cue)
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", f"{probe_duration(video):.3f}",
            "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return out


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return float(json.loads(r.stdout)["format"]["duration"])
