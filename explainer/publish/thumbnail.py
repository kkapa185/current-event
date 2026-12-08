"""Thumbnail in the RealLifeLore/Wendover idiom: a terrain map of the one place that matters,
the subject in red, a fat white curved arrow onto it and 2-4 words in black caption boxes with
one keyword in yellow."""

from __future__ import annotations

from pathlib import Path

import cairo
import numpy as np

from explainer.visuals import draw, geo, text, theme as themes
from explainer.visuals.planner import camera_for, place_points, resolve_name
from explainer.visuals.scenes import Ctx
from explainer.visuals.scenes.base import balance_lines
from explainer.visuals.scenes.map_scene import MapScene
from explainer.visuals.text import TextStyle

W, H = 1280, 720


def _hl(p, th) -> dict:
    h = {"name": p.name, "iso3": p.iso3, "at": -5, "color": list(th["accent"]), "label": False}
    if p.kind == "admin1":
        h.update({"layer": "admin1", "layer_name": p.layer})
    return h


def make(out: Path, *, place: str, words: str, style: str = "atlas", highlight_word: str | None = None,
         extra_places: list[str] | None = None, subject: str | None = None) -> Path:
    """`place` is the outline's thumbnail place (often a phrase); `extra_places` are fallbacks and
    context (e.g. the places the video's maps show most); `subject` is a country to paint red
    when the place itself is a point."""
    th = themes.get(style if style in ("atlas", "dossier") else "atlas")
    g = geo.gazetteer()
    p = resolve_name(g, place)
    for e in extra_places or []:
        if p is not None:
            break
        p = resolve_name(g, e)
    p = p or g.resolve("World") or g.resolve("Atlantic Ocean")
    pts = place_points(p)
    subj = resolve_name(g, subject) if subject else None
    if subj is not None and subj.kind in ("country", "admin1") and p.kind not in ("country", "admin1"):
        pts += [p.lonlat, p.lonlat]                       # keep the point the centre of attention
        o_km = geo.great_circle_km(subj.lonlat, p.lonlat)
        if o_km > 1500:
            subj = None
    else:
        subj = None
    cam = camera_for(pts, None if p.kind == "country" else "region", W, H)
    # leave room for the text on the left: shift the camera so the subject sits right of centre
    o = geo.Ortho(cam, W, H)
    shift = o.km_to_px(1) and (W * 0.16) / o.km_to_px(1)
    cam = geo.Camera(cam.lon - shift / 111.0 / max(0.2, np.cos(np.radians(cam.lat))), cam.lat, cam.radius * 1.05)
    shot = {"type": "map", "duration": 1, "camera": {"lon": cam.lon, "lat": cam.lat, "radius": cam.radius},
            "drift": 0.0, "highlight": [], "pin": []}
    if p.kind in ("country", "admin1"):
        shot["highlight"].append(_hl(p, th))
    else:
        if subj is not None:
            shot["highlight"].append(_hl(subj, th))
        shot["pin"].append({"lonlat": list(p.lonlat), "label": "", "icon": "dot", "at": -5})
    ctx = Ctx(theme=th, width=W, height=H, style=style)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(surf)
    MapScene(shot, ctx).draw(cr, 0.99)
    # punchy contrast like the channels' thumbnails
    draw.vignette(cr, W, H, 0.55)
    # target point on screen
    tx, ty = geo.Ortho(geo.Camera(cam.lon, cam.lat, cam.radius), W, H).project(*p.lonlat)[:2]
    # text boxes
    s = H / 1080
    ws = words.upper().split()[:5]
    hl = (highlight_word or ws[-1]).upper()
    lines = balance_lines(ws, 11)
    size = int(150 * s)
    st = TextStyle(role="display", size=size, weight="black", color=(255, 255, 255))
    st_h = TextStyle(role="display", size=size, weight="black", color=th["emph"])
    y = H * 0.5 - (len(lines) * (size * 1.25)) / 2
    x0 = 46 * s
    right = 0.0
    for line in lines:
        sprites = [text.sprite(w, st_h if w.strip(".,!?") == hl else st) for w in line]
        lw = sum(sp.w for sp in sprites) + size * 0.25 * (len(sprites) - 1)
        draw.rgb(cr, (8, 8, 10), 0.95)
        draw.rounded_rect(cr, x0, y, lw + 48 * s, size * 1.12, 8 * s)
        cr.fill()
        x = x0 + 24 * s
        for sp in sprites:
            sp.draw(cr, x, y + size * 0.56, anchor="lm")
            x += sp.w + size * 0.25
        right = max(right, x0 + lw + 48 * s)
        y += size * 1.25
    # the arrow from the text to the place
    ax, ay = right + 30 * s, H * 0.42
    if tx > ax + 80 * s:
        pts2 = draw.bezier_points((ax, ay), (tx - 26 * s, ty - 10 * s), curve=-0.25)
        draw.fat_arrow(cr, pts2, (255, 255, 255), 26 * s, 1.0)
    surf.write_to_png(str(out.with_suffix(".png")))
    from PIL import Image
    Image.open(out.with_suffix(".png")).convert("RGB").save(out, quality=92)
    return out
