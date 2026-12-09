"""Layout check: no text on screen overlaps other text, leaves the frame, or holds a character
its font cannot draw.

Every shot is drawn at a few sample times (after its entrance animations) at half size while the
text module records the device-space box of each line of text and the font it used. Then:

* overlap: two visible text boxes intersect (more than a sliver);
* offscreen: a visible text box crosses the frame edge;
* glyph: a drawn string holds a character the font has no glyph for, a replacement character or
  a control character (text.clean() should make this impossible; this proves it).

Fixes, in order: an optional overlay involved in a problem (map/footage caption, footage place
label or credit, chart source note, chapter tag) is switched off for that shot; a card whose own
text collides is replaced by the map it came from (planner.back_to_map); the shots that changed
are checked again. What cannot be fixed is reported (the audit gate fails on it)."""

from __future__ import annotations

import multiprocessing as mp

import cairo

from explainer import config
from explainer.run_state import log
from explainer.visuals import geo, text

SAMPLES = (0.5, 0.97)
SCALE = 0.5
# overlays that may be switched off, least important first
OPTIONAL = ["chapter_tag", "source", "credit", "label", "caption"]

_TL = None


def _sample_times(tl: dict) -> list[tuple[int, float]]:
    out = []
    fps = tl.get("fps", config.FPS)
    for i, s in enumerate(tl["shots"]):
        dur = float(s["duration"])
        tr = float((s.get("transition") or {}).get("duration", 0.0))
        for f in SAMPLES:
            t = max(min(tr + 0.15, dur * 0.5), min(dur - 1.5 / fps, dur * f))
            out.append((i, float(s["start"]) + t))
    return out


def _boxes(job: tuple[int, float]) -> tuple[int, float, list]:
    i, T = job
    tl = _TL
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, tl.width, tl.height)
    cr = cairo.Context(surf)
    with text.recording() as rec:
        tl.draw_frame(cr, int(T * tl.fps))
    return i, T, list(rec)


def problems(boxes: list, W: int, H: int, s: float) -> list[dict]:
    vis = [b for b in boxes if b[4] >= 0.6 and b[2] - b[0] > 2 and b[3] - b[1] > 2 and b[6].strip()]
    out = []
    for b in vis:
        bad = text.unsafe_chars(b[6], b[7] or None)
        if bad:
            out.append({"kind": "glyph", "tags": [b[5]], "texts": [b[6][:60]], "chars": sorted(set(bad))})
        m = 2 * s
        if b[0] < -m or b[1] < -m or b[2] > W + m or b[3] > H + m:
            out.append({"kind": "offscreen", "tags": [b[5]], "texts": [b[6][:60]],
                        "box": [round(v / s) for v in b[:4]]})
    pairs = set()
    for k, a in enumerate(vis):
        for b in vis[k + 1:]:
            pair = (min(a[8], b[8]), max(a[8], b[8]))
            if a[8] == b[8] or pair in pairs:
                continue            # lines of one block of text, or a pair already reported
            w = min(a[2], b[2]) - max(a[0], b[0])
            h = min(a[3], b[3]) - max(a[1], b[1])
            if w <= 0 or h <= 0:
                continue
            inter = w * h
            small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            if inter > max(12 * s * s, 0.04 * small):
                pairs.add(pair)
                out.append({"kind": "overlap", "tags": [a[5], b[5]], "texts": [a[6][:60], b[6][:60]]})
    return out


def check(tl_data: dict, shots: set[int] | None = None, workers: int | None = None) -> tuple[list[dict], int]:
    """Problems found at the sample times of every shot (or of `shots`)."""
    global _TL
    from explainer.visuals import basemap
    from explainer.visuals.render import Timeline
    from explainer.visuals.scenes.footage import close_all
    W, H = int(config.WIDTH * SCALE), int(config.HEIGHT * SCALE)
    tl = Timeline(tl_data, W, H)
    jobs = [j for j in _sample_times(tl_data) if shots is None or j[0] in shots]
    for name in ("shade_0", "shade_1", "shade_2", "shade_3", "land_rgb", "ocean_lum", "landmask"):
        basemap._arr(name)
    geo.gazetteer()
    for d in ("110m", "50m", "10m"):
        geo.countries(d)
    _TL = tl
    close_all()
    found = []
    ctx = mp.get_context("fork")
    with ctx.Pool(workers or config.RENDER_WORKERS) as pool:
        for i, T, boxes in pool.imap_unordered(_boxes, jobs, chunksize=4):
            for p in problems(boxes, W, H, SCALE):
                found.append({"shot": i, "t": round(T, 2), "type": tl_data["shots"][i].get("type"), **p})
    _TL = None
    found.sort(key=lambda p: (p["shot"], p["t"]))
    return found, len(jobs)


def check_and_fix(tl_data: dict) -> dict:
    found, n = check(tl_data)
    fixed, touched = [], set()
    for p in found:
        i = p["shot"]
        shot = tl_data["shots"][i]
        opt = [t for t in OPTIONAL if t in p["tags"]]
        if opt:
            sup = shot.setdefault("suppress", [])
            if opt[0] not in sup:
                sup.append(opt[0])
                fixed.append({**p, "fix": f"hid {opt[0]}"})
            touched.add(i)
        elif p["kind"] in ("overlap", "offscreen") and shot.get("type") not in ("map", "title", "chapter") and i not in touched:
            m = _map_before(tl_data, i)
            if m is not None:
                from explainer.visuals.planner import back_to_map
                from explainer.visuals.scenes.map_scene import end_camera
                cam = end_camera(m)
                new = back_to_map(m, cam, float(shot["start"]), float(shot["duration"]), config.WIDTH)
                new["beat_id"] = shot.get("beat_id")
                tl_data["shots"][i] = new
                fixed.append({**p, "fix": "card replaced by the map"})
                touched.add(i)
    remaining = []
    if touched:
        again, n2 = check(tl_data, touched)
        n += n2
        remaining = again
    remaining += [p for p in found if p["shot"] not in touched]
    for p in remaining:
        log(f"layout: shot {p['shot']} ({p['type']}) at {p['t']}s: {p['kind']} {p['tags']} {p['texts']}")
    return {"frames": n, "found": found, "fixed": fixed, "remaining": remaining}


def _map_before(tl_data: dict, i: int) -> dict | None:
    for j in range(i - 1, -1, -1):
        s = tl_data["shots"][j]
        if s.get("type") == "map":
            return s
        if s.get("type") == "chapter":
            return None
    return None
