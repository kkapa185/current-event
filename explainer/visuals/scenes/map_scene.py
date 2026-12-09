"""The map shot: a camera flying over shaded terrain, with the grammar these channels use to make
geography explain something.

Elements (each appears at its cue time, usually the moment the narration names it):
    highlight  country/province filled in an accent colour, the rest of the world dimmed
    label      country, city, sea or free text labels
    pin        markers (dot, x for strikes, star for capitals, square for bases)
    route      a line drawn progressively along waypoints (shipping lanes, pipelines, flights),
               optionally with a moving ship/plane head
    arrow      thick curved arrows between places (pressure, migration, attack, trade)
    ring       a geodesic circle of a given radius (missile range, exclusion zone)
    measure    a distance bar between two places with a label ("33 km")
    caption    a black box with heavy caps at the bottom-left
"""

from __future__ import annotations

import math

import cairo
import numpy as np

from explainer import config
from explainer.visuals import basemap, draw, ease, geo, text
from explainer.visuals.scenes.base import Ctx, Scene
from explainer.visuals.text import TextStyle


def end_camera(shot: dict) -> geo.Camera:
    cam = shot["camera"]
    return geo.Camera(cam["lon"], cam["lat"], cam["radius"] * (1 + shot.get("drift", 0.05)))


class _Projected:
    """All rings of a layer projected for one frame."""

    def __init__(self, lay: geo.Layer, o: geo.Ortho):
        self.lay, self.o = lay, o
        self.x, self.y, self.z = o.project_xyz(lay.xyz)
        starts, ends, centres, radii = lay.ring_index()
        half_diag = math.hypot(o.w, o.h) / 2 / o.R
        view = math.asin(min(1.0, half_diag)) if half_diag < 1 else math.pi / 2
        ang = np.arccos(np.clip(centres @ o.out, -1, 1))
        self.visible = ang < (view + radii + 0.02)
        # pixel-space bounding test against the frame
        self.starts, self.ends = starts, ends

    def ring_points(self, s: int, e: int) -> np.ndarray | None:
        x, y, z = self.x[s:e], self.y[s:e], self.z[s:e]
        if np.all(z < 0):
            return None
        if np.any(z < 0):  # clamp the far side onto the horizon
            dx, dy = x - self.o.cx, y - self.o.cy
            d = np.hypot(dx, dy) + 1e-9
            k = np.where(z < 0, self.o.R / d, 1.0)
            x, y = self.o.cx + dx * k, self.o.cy + dy * k
        if (x.max() < -50 or x.min() > self.o.w + 50 or y.max() < -50 or y.min() > self.o.h + 50):
            return None
        if x.max() - x.min() < 0.6 and y.max() - y.min() < 0.6:
            return None
        pts = np.stack([x, y], axis=1)
        q = np.round(pts * 0.8).astype(np.int64)
        keep = np.ones(len(q), bool)
        keep[1:] = np.any(q[1:] != q[:-1], axis=1)
        pts = pts[keep]
        return pts if len(pts) >= 3 else None

    def add_rings(self, cr: cairo.Context, ring_ids) -> None:
        for i in ring_ids:
            pts = self.ring_points(int(self.starts[i]), int(self.ends[i]))
            if pts is None:
                continue
            cr.move_to(pts[0, 0], pts[0, 1])
            for px, py in pts[1:]:
                cr.line_to(px, py)
            cr.close_path()

    def add_all(self, cr: cairo.Context) -> None:
        self.add_rings(cr, np.nonzero(self.visible)[0])

    def add_feature(self, cr: cairo.Context, feat: geo.Feature) -> None:
        # rings of this feature, located by start offset
        starts = self.starts
        ids = [int(np.searchsorted(starts, s)) for s, _ in feat.rings]
        self.add_rings(cr, ids)


class MapScene(Scene):
    kind = "map"

    def __init__(self, shot: dict, ctx: Ctx):
        super().__init__(shot, ctx)
        c = shot["camera"]
        self.cam_to = geo.Camera(c["lon"], c["lat"], c["radius"])
        cf = shot.get("camera_from")
        self.cam_from = geo.Camera(cf["lon"], cf["lat"], cf["radius"]) if cf else None
        self.fly = float(shot.get("fly", 1.6)) if self.cam_from else 0.0
        self.drift = float(shot.get("drift", 0.05))
        self.mstyle = self.theme["map"]
        self.highlights = shot.get("highlight", [])
        self.flags = {}

    # -- camera ---------------------------------------------------------------------------
    def camera(self, t: float) -> geo.Camera:
        if self.cam_from is not None and t < self.fly:
            return geo.interpolate_camera(self.cam_from, self.cam_to, ease.in_out_cubic(t / self.fly))
        span = max(self.duration - self.fly, 0.5)
        k = ease.in_out_sine((t - self.fly) / span)
        return geo.Camera(self.cam_to.lon, self.cam_to.lat, self.cam_to.radius * (1 + self.drift * k))

    @staticmethod
    def _layer_for(radius: float, height: int) -> geo.Layer:
        span_km = 1920 / radius * geo.EARTH_KM * (height / 1080)
        if span_km > 9000:
            return geo.countries("110m")
        if span_km > 1600:
            return geo.countries("50m")
        return geo.countries("10m")

    @staticmethod
    def _feature_in(lay: geo.Layer, name: str, iso3: str | None) -> geo.Feature | None:
        for f in lay.features:
            if iso3 and (f.props.get("ADM0_A3") == iso3 or f.props.get("ISO_A3") == iso3):
                return f
        for f in lay.features:
            if f.name == name:
                return f
        return None

    # -- frame ----------------------------------------------------------------------------
    def draw(self, cr: cairo.Context, t: float) -> None:
        W, H, s = self.ctx.width, self.ctx.height, self.ctx.s
        self._texts = []
        self._obst = []          # screen boxes of arrows, routes and pins that text must not cover
        cam = self.camera(t)
        o = geo.Ortho(cam, W, H)
        ocean_surf, land_surf, zoom = self._base_surfaces(o, t)
        globe_edge = o.R < math.hypot(W, H) / 2

        if globe_edge:
            draw.rgb(cr, self.mstyle["space"])
            cr.paint()
            self._atmosphere(cr, o)
        self._paint_base(cr, ocean_surf, zoom)
        if globe_edge:
            cr.save()
            cr.arc(o.cx, o.cy, o.R, 0, 2 * math.pi)
            cr.clip()

        lay = self._layer_for(cam.radius, H)
        proj = _Projected(lay, o)
        cr.new_path()
        proj.add_all(cr)
        land_path = cr.copy_path()
        cr.new_path()

        cr.save()
        cr.append_path(land_path)
        cr.set_fill_rule(cairo.FILL_RULE_WINDING)
        cr.clip()
        self._paint_base(cr, land_surf, zoom)
        cr.restore()

        self._lakes(cr, o)
        self._base_rivers(cr, o)
        if self.mstyle.get("graticule"):
            self._graticule(cr, o)

        # highlights: dim the world, restore and tint the subjects
        active = []
        for h in self.highlights:
            a = ease.out_cubic(ease.progress(t, float(h.get("at", 0.0)), 0.6))
            if a > 0:
                feat = self._highlight_feature(h, lay)
                if feat is not None:
                    active.append((h, feat, a))
        dim = self.mstyle.get("dim_others", 0.3)
        if active and dim > 0:
            amax = max(a for _, _, a in active)
            cr.append_path(land_path)
            cr.set_source_rgba(0, 0, 0, dim * amax)
            cr.fill()
        for h, feat, a in active:
            cr.new_path()
            own = self._lay_of(feat, lay)
            proj_h = proj if own is lay else _Projected(own, o)
            proj_h.add_feature(cr, feat)
            hp = cr.copy_path()
            cr.save()
            cr.clip()
            if dim > 0:
                self._paint_base(cr, land_surf, zoom, alpha=a)
            col = h.get("color", self.theme["accent"])
            if self.mstyle.get("highlight_blend") == "multiply":
                cr.set_operator(cairo.OPERATOR_MULTIPLY)
                draw.rgb(cr, col, 0.85 * a)
                cr.paint()
                cr.set_operator(cairo.OPERATOR_OVER)
                draw.rgb(cr, col, 0.25 * a)
                cr.paint()
            else:
                draw.rgb(cr, col, 0.78 * a)
                cr.paint()
            cr.restore()
            cr.append_path(hp)
            cr.set_line_width(2.6 * s)
            draw.rgb(cr, (255, 255, 255), 0.9 * a)
            cr.stroke()

        # borders and coast
        cr.append_path(land_path)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_width(self.mstyle["border_width"] * s)
        draw.rgb(cr, self.mstyle["border"], self.mstyle["border_alpha"])
        cr.stroke()

        if globe_edge:
            cr.restore()

        self._rings(cr, o, t)
        self._rivers(cr, o, t)
        self._routes(cr, o, t)
        self._measures(cr, o, t)
        self._arrows(cr, o, t)
        placed: list = []
        if self.theme.get("hud"):       # labels keep clear of the coordinate readout and the tick ruler
            hs = self._hud_sprite(cam)
            W = self.ctx.width
            placed.append((W - 48 * s - hs.w - 8 * s, 32 * s, hs.w + 16 * s, hs.h + 16 * s))
            placed.append((W * 0.2 - 6 * s, 16 * s, W * 0.6 + 12 * s, 22 * s))
        pin_labels = self._pins(cr, o, t)
        self._labels(cr, o, t, active, placed)
        self._pin_labels(cr, pin_labels, placed)
        self._flush_texts(cr, placed)
        if self.theme.get("hud"):
            self._hud(cr, cam)
        self.caption(cr, t, self.shot.get("caption"))

    # -- terrain --------------------------------------------------------------------------
    def _render_base(self, o: geo.Ortho):
        W, H = self.ctx.width, self.ctx.height
        gw, gh = max(64, int(W * config.BASEMAP_SCALE)), max(36, int(H * config.BASEMAP_SCALE))
        ocean, land, valid = basemap.render(o, self.theme, gw, gh)
        space = np.array(self.mstyle["space"], np.float32)
        ocean[~valid] = space
        land[~valid] = space
        return draw.surface_from_rgb(ocean), draw.surface_from_rgb(land)

    def _base_surfaces(self, o: geo.Ortho, t: float):
        """Terrain for this frame. While the camera only drifts (a zoom about the centre, which
        in orthographic is an exact scale), one render at the drift's start is reused and scaled."""
        if self.cam_from is not None and t < self.fly:
            ocean, land = self._render_base(o)
            return ocean, land, 1.0
        if getattr(self, "_static", None) is None:
            o0 = geo.Ortho(self.cam_to, o.w, o.h)
            self._static = self._render_base(o0)
        return self._static[0], self._static[1], o.R / self.cam_to.radius

    def _paint_base(self, cr, surf, zoom: float, alpha: float = 1.0) -> None:
        W, H = self.ctx.width, self.ctx.height
        cr.save()
        cr.translate(W / 2, H / 2)
        cr.scale(zoom, zoom)
        cr.translate(-W / 2, -H / 2)
        draw.paint_scaled(cr, surf, W, H, alpha=alpha)
        cr.restore()

    # -- pieces ---------------------------------------------------------------------------
    @staticmethod
    def _lay_of(feat, default):
        """Highlights of provinces live in their own layer; countries in the frame's layer."""
        return getattr(feat, "_layer", default)

    def _highlight_feature(self, h: dict, lay: geo.Layer):
        key = (h.get("name"), h.get("iso3"), id(lay))
        if key in self.flags:
            return self.flags[key]
        feat = None
        if h.get("layer") == "admin1" and h.get("layer_name"):
            al = geo.layer(h["layer_name"])
            for f in al.features:
                if f.name == h.get("name"):
                    feat = f
                    feat._layer = al  # type: ignore[attr-defined]
                    break
        else:
            feat = self._feature_in(lay, h.get("name", ""), h.get("iso3"))
        self.flags[key] = feat
        return feat

    def _atmosphere(self, cr, o: geo.Ortho) -> None:
        col = self.mstyle["atmosphere"]
        g = cairo.RadialGradient(o.cx, o.cy, o.R * 0.98, o.cx, o.cy, o.R * 1.12)
        g.add_color_stop_rgba(0, col[0] / 255, col[1] / 255, col[2] / 255, 0.55)
        g.add_color_stop_rgba(1, col[0] / 255, col[1] / 255, col[2] / 255, 0.0)
        cr.set_source(g)
        cr.arc(o.cx, o.cy, o.R * 1.12, 0, 2 * math.pi)
        cr.fill()

    def _lakes(self, cr, o: geo.Ortho) -> None:
        if o.R < 900:
            return
        lay = geo.layer("ne_50m_lakes")
        proj = _Projected(lay, o)
        cr.new_path()
        proj.add_all(cr)
        ramp = self.mstyle["ocean_ramp"]
        draw.rgb(cr, ramp[-2][1] if len(ramp) > 1 else ramp[0][1])
        cr.fill()

    def _base_rivers(self, cr, o: geo.Ortho) -> None:
        """Major rivers, thin and in water colour, at regional zooms (as RealLifeLore draws them)."""
        if o.R < 1400:
            return
        lay = geo.layer("ne_50m_rivers_lake_centerlines")
        x, y, z = o.project_xyz(lay.xyz)
        W, H = self.ctx.width, self.ctx.height
        cr.new_path()
        for f in lay.features:
            rank = f.props.get("scalerank", 5) or 5
            if o.R < 3000 and rank > 6:
                continue
            for s0, e0 in f.rings:
                zs = z[s0:e0]
                if not (zs > 0).any():
                    continue
                xs, ys = x[s0:e0], y[s0:e0]
                if xs.max() < 0 or xs.min() > W or ys.max() < 0 or ys.min() > H:
                    continue
                self._poly_visible(cr, xs, ys, zs)
        ramp = self.mstyle["ocean_ramp"]
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(max(1.0, 1.6 * self.ctx.s * min(2.0, o.R / 3000)))
        draw.rgb(cr, ramp[-2][1] if len(ramp) > 1 else ramp[0][1], 0.9)
        cr.stroke()

    def _rivers(self, cr, o: geo.Ortho, t: float) -> None:
        """Rivers named in the shot: drawn bright and progressively from source to mouth."""
        s = self.ctx.s
        gaz = geo.gazetteer()
        for r in self.shot.get("river", []) or []:
            p = gaz.resolve(r.get("name", ""))
            if not p or not p.lines:
                continue
            frac = ease.in_out_cubic(ease.progress(t, float(r.get("at", 0.3)), float(r.get("dur", 1.6))))
            if frac <= 0:
                continue
            col = r.get("color") or (70, 170, 255)
            longest = None
            for line in p.lines:
                xx, yy, zz = o.project(line[:, 0], line[:, 1])
                pts = np.stack([xx, yy], axis=1)[zz > 0]
                if len(pts) < 2:
                    continue
                part = draw.trim_polyline(pts, frac)
                if len(part) < 2:
                    continue
                cr.set_line_cap(cairo.LINE_CAP_ROUND)
                cr.set_line_join(cairo.LINE_JOIN_ROUND)
                cr.set_line_width(9 * s)
                draw.rgb(cr, (0, 0, 0), 0.25)
                draw.path_polyline(cr, part)
                cr.stroke()
                cr.set_line_width(4.5 * s)
                draw.rgb(cr, col)
                draw.path_polyline(cr, part)
                cr.stroke()
                if longest is None or len(pts) > len(longest):
                    longest = pts
            if r.get("label", True) and longest is not None and frac > 0.6:
                mx, my = longest[len(longest) // 2]
                sp = text.sprite(str(r.get("label_text") or p.name), self._label_style(26))
                self._queue(sp, mx, my - 18 * s, min(1.0, (frac - 0.6) / 0.3), priority=2)

    def _graticule(self, cr, o: geo.Ortho) -> None:
        step = 10 if o.R < 3000 else 5 if o.R < 9000 else 1
        cr.set_line_width(0.8)
        draw.rgb(cr, self.theme["fg"], 0.10)
        for lon in range(-180, 180, step):
            lats = np.linspace(-85, 85, 120)
            x, y, z = o.project(np.full_like(lats, lon), lats)
            self._poly_visible(cr, x, y, z)
        for lat in range(-80, 90, step):
            lons = np.linspace(-180, 180, 240)
            x, y, z = o.project(lons, np.full_like(lons, lat))
            self._poly_visible(cr, x, y, z)
        cr.stroke()

    @staticmethod
    def _poly_visible(cr, x, y, z) -> None:
        pen = False
        for xi, yi, zi in zip(x, y, z):
            if zi <= 0:
                pen = False
                continue
            if pen:
                cr.line_to(xi, yi)
            else:
                cr.move_to(xi, yi)
                pen = True

    def _screen(self, o: geo.Ortho, lonlat) -> tuple[float, float, bool]:
        return o.point(float(lonlat[0]), float(lonlat[1]))

    def _label_style(self, size: int, weight: str = "bold") -> TextStyle:
        """Map annotation text: light with a shadow on dark maps, dark with a light halo on light ones."""
        fg = self.mstyle["label_fg"]
        if self.mstyle.get("label_shadow"):
            return self.style("font_label", size, weight, color=fg, upper=True, shadow=0.9, shadow_blur=5)
        return self.style("font_label", size, weight, color=fg, upper=True, stroke=max(2, int(3 * self.ctx.s)),
                          stroke_color=(250, 248, 240))

    def _routes(self, cr, o: geo.Ortho, t: float) -> None:
        s = self.ctx.s
        for r in self.shot.get("route", []):
            pts = r.get("points") or []
            if len(pts) < 2:
                continue
            start, dur = float(r.get("at", 0.3)), float(r.get("dur", 2.2))
            frac = ease.in_out_cubic(ease.progress(t, start, dur))
            if frac <= 0:
                continue
            dense = np.concatenate([geo.slerp_points(tuple(pts[i]), tuple(pts[i + 1]), 48)[:-1]
                                    for i in range(len(pts) - 1)] + [np.array([pts[-1]], float)])
            x, y, z = o.project(dense[:, 0], dense[:, 1])
            spts = np.stack([x, y], axis=1)[z > 0]
            if len(spts) < 2:
                continue
            col = r.get("color", self.theme["accent2"])
            width = float(r.get("width", 5)) * s
            self._block_path(draw.trim_polyline(spts, frac), width + 6 * s)
            if r.get("style", "dashed") == "dashed":
                draw.dashed_line(cr, spts, col, width, frac, dash=(16 * s, 10 * s))
            else:
                draw.fat_arrow(cr, spts, col, width, frac, head=width * 2.4) if r.get("arrow", True) else None
            part = draw.trim_polyline(spts, frac)
            if len(part) >= 2 and r.get("mover"):
                hx, hy = part[-1]
                d = part[-1] - part[max(0, len(part) - 3)]
                ang = math.atan2(d[1], d[0])
                cr.save()
                cr.translate(hx, hy)
                cr.rotate(ang)
                draw.rgb(cr, (0, 0, 0), 0.5)
                cr.move_to(14 * s, 0)
                cr.line_to(-10 * s, 9 * s)
                cr.line_to(-6 * s, 0)
                cr.line_to(-10 * s, -9 * s)
                cr.close_path()
                cr.set_line_width(4 * s)
                cr.stroke_preserve()
                draw.rgb(cr, (255, 255, 255))
                cr.fill()
                cr.restore()
            elif len(part) >= 2 and r.get("style", "dashed") == "dashed" and r.get("arrow", True) and frac >= 0.999:
                d = part[-1] - part[max(0, len(part) - 4)]
                draw.arrowhead(cr, part[-1], d, width * 3.2)
                draw.rgb(cr, col)
                cr.fill()
            if r.get("label") and frac > 0.5:
                mid = spts[len(spts) // 2]
                sp = text.sprite(r["label"], self._label_style(30))
                self._queue(sp, mid[0], mid[1], ease.out_cubic((frac - 0.5) * 2), 2,
                            options=self._along(spts, sp, width + 10 * s))

    def _arrows(self, cr, o: geo.Ortho, t: float) -> None:
        s = self.ctx.s
        for a in self.shot.get("arrow", []):
            p0 = self._screen(o, a["from"])
            p1 = self._screen(o, a["to"])
            start, dur = float(a.get("at", 0.3)), float(a.get("dur", 0.9))
            frac = ease.out_cubic(ease.progress(t, start, dur))
            if frac <= 0:
                continue
            # leave space at both ends so arrows point at places instead of covering them
            v = np.array([p1[0] - p0[0], p1[1] - p0[1]])
            L = float(np.hypot(*v)) or 1.0
            trim = min(40 * s, L * 0.15)
            a0 = np.array(p0[:2]) + v / L * trim
            a1 = np.array(p1[:2]) - v / L * trim
            pts = draw.bezier_points(a0, a1, float(a.get("curve", 0.22)))
            col = a.get("color", (255, 255, 255))
            width = float(a.get("width", 13)) * s
            draw.fat_arrow(cr, pts, col, width, frac)
            self._block_path(draw.trim_polyline(pts, frac), width * 2.2)
            if a.get("label") and frac > 0.6:
                sp = text.sprite(a["label"], self._label_style(32))
                self._queue(sp, *pts[len(pts) // 2], (frac - 0.6) / 0.4, 2,
                            options=self._beside(pts, sp, width * 1.1 + 10 * s))

    def _rings(self, cr, o: geo.Ortho, t: float) -> None:
        s = self.ctx.s
        for r in self.shot.get("ring", []):
            a = ease.out_cubic(ease.progress(t, float(r.get("at", 0.3)), 0.9))
            if a <= 0:
                continue
            c = geo.lonlat_to_xyz(*r["center"])
            east = np.array([-c[1], c[0], 0.0])
            east = east / (np.linalg.norm(east) or 1.0)
            north = np.cross(c, east)
            ang = float(r["radius_km"]) / geo.EARTH_KM * a
            th = np.linspace(0, 2 * math.pi, 180)
            pts = (math.cos(ang) * c[None, :] + math.sin(ang) * (np.cos(th)[:, None] * east + np.sin(th)[:, None] * north))
            x, y, z = o.project_xyz(pts)
            col = r.get("color", self.theme["accent"])
            cr.new_path()
            self._poly_visible(cr, x, y, z)
            cr.close_path()
            draw.rgb(cr, col, 0.18 * a)
            cr.fill_preserve()
            cr.set_dash([12 * s, 8 * s])
            cr.set_line_width(3 * s)
            draw.rgb(cr, col, 0.95 * a)
            cr.stroke()
            cr.set_dash([])
            if r.get("label"):
                top = np.argmin(np.where(z > 0, y, 1e9))
                st = self._label_style(30)
                self._queue(text.sprite(r["label"], st), x[top], y[top], a, 3)

    def _measures(self, cr, o: geo.Ortho, t: float) -> None:
        s = self.ctx.s
        for m in self.shot.get("measure", []):
            a = ease.out_cubic(ease.progress(t, float(m.get("at", 0.3)), 0.8))
            if a <= 0:
                continue
            p0, p1 = self._screen(o, m["from"]), self._screen(o, m["to"])
            x0, y0 = p0[0], p0[1]
            x1, y1 = x0 + (p1[0] - x0) * a, y0 + (p1[1] - y0) * a
            cr.set_line_width(3.5 * s)
            draw.rgb(cr, (0, 0, 0), 0.5)
            cr.move_to(x0, y0)
            cr.line_to(x1, y1)
            cr.stroke()
            cr.set_line_width(2.4 * s)
            draw.rgb(cr, (255, 255, 255))
            cr.move_to(x0, y0)
            cr.line_to(x1, y1)
            cr.stroke()
            for (px, py) in ((x0, y0), (x1, y1)):
                draw.marker(cr, px, py, (255, 255, 255), r=4 * s, ring=(0, 0, 0))
            if m.get("label") and a > 0.7:
                st = self.style("font_display", 44, "black", color=self.theme["box_fg"], upper=True)
                sp = text.sprite(m["label"], st)
                mx, my = (x0 + x1) / 2, (y0 + y1) / 2
                draw.rounded_rect(cr, mx - sp.w / 2 - 14 * s, my - sp.h - 30 * s, sp.w + 28 * s, sp.h + 14 * s, 4 * s)
                draw.rgb(cr, self.theme["box"], 0.92 * (a - 0.7) / 0.3)
                cr.fill()
                sp.draw(cr, mx, my - 23 * s, anchor="cb", alpha=(a - 0.7) / 0.3)

    def _pins(self, cr, o: geo.Ortho, t: float) -> list:
        """Draw pin markers (registered as obstacles); return their labels for placement."""
        s = self.ctx.s
        labels: list = []
        for p in self.shot.get("pin", []):
            a = ease.out_back(ease.progress(t, float(p.get("at", 0.2)), 0.45))
            if a <= 0:
                continue
            x, y, vis = self._screen(o, p["lonlat"])
            if not vis:
                continue
            col = p.get("color", self.theme["accent"])
            icon = p.get("icon", "dot")
            r = 9 * s * max(a, 0.01)
            pulse = (t * 0.8) % 1.0 if p.get("pulse") else 0.0
            if icon == "x":
                draw.marker(cr, x, y, col, r=r * 1.6, ring=(255, 255, 255))
                cr.set_line_width(3.2 * s)
                draw.rgb(cr, (255, 255, 255))
                k = r * 0.8
                cr.move_to(x - k, y - k)
                cr.line_to(x + k, y + k)
                cr.move_to(x + k, y - k)
                cr.line_to(x - k, y + k)
                cr.stroke()
            elif icon == "square":
                cr.rectangle(x - r, y - r, 2 * r, 2 * r)
                draw.rgb(cr, (255, 255, 255))
                cr.set_line_width(5 * s)
                cr.stroke_preserve()
                draw.rgb(cr, col)
                cr.fill()
            elif icon == "star":
                self._star(cr, x, y, r * 1.6, col)
            else:
                draw.marker(cr, x, y, col, r=r, pulse=pulse)
            rr = r * (1.6 if icon in ("x", "star") else 1.15) + 3 * s
            self._obst.append((x - rr, y - rr, 2 * rr, 2 * rr))
            if p.get("label"):
                st = self.style("font_label", 30, "semibold", color=self.mstyle["label_fg"],
                                shadow=0.9 if self.mstyle.get("label_shadow") else 0.0, shadow_blur=4)
                labels.append((text.sprite(p["label"], st), x, y, rr, min(1.0, a)))
        return labels

    def _pin_labels(self, cr, labels: list, placed: list) -> None:
        """Pin names go right of the pin, else left, above or below; never over another label."""
        gap = 6 * self.ctx.s
        for sp, x, y, rr, a in labels:
            d = (rr + gap) * 0.75
            for ox, oy, anchor in ((x + rr + gap, y, "lm"), (x - rr - gap, y, "rm"),
                                   (x, y - rr - gap, "cb"), (x, y + rr + gap, "ct"),
                                   (x + d, y - d, "lb"), (x + d, y + d, "lt"),
                                   (x - d, y - d, "rb"), (x - d, y + d, "rt")):
                rect = self._rect(sp, ox, oy, anchor)
                if self._free(rect, placed):
                    placed.append(rect)
                    sp.draw(cr, ox, oy, anchor=anchor, alpha=a)
                    break

    @staticmethod
    def _star(cr, x, y, r, col) -> None:
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            rr = r if i % 2 == 0 else r * 0.45
            (cr.move_to if i == 0 else cr.line_to)(x + rr * math.cos(ang), y + rr * math.sin(ang))
        cr.close_path()
        draw.rgb(cr, (255, 255, 255))
        cr.set_line_width(3)
        cr.stroke_preserve()
        draw.rgb(cr, col)
        cr.fill()

    def _queue(self, sp, x: float, y: float, alpha: float, priority: int, force: bool = False,
               options: list | None = None) -> None:
        self._texts.append((priority, sp, float(x), float(y), alpha, force, options))

    @staticmethod
    def _rect(sp, x: float, y: float, anchor: str) -> tuple:
        fx = {"l": 0.0, "c": 0.5, "r": 1.0}[anchor[0]]
        fy = {"t": 0.0, "m": 0.5, "b": 1.0}[anchor[1]]
        return (x - fx * sp.w, y - fy * sp.h, sp.w, sp.h)

    def _block_path(self, pts, width: float) -> None:
        """Register a drawn line as boxes along its length so labels keep off it."""
        if pts is None or len(pts) < 2:
            return
        h = width / 2
        step = max(1, int(len(pts) / max(2.0, float(np.sum(np.hypot(*np.diff(pts, axis=0).T))) / max(h, 1.0))))
        for x, y in pts[::step]:
            self._obst.append((x - h, y - h, 2 * h, 2 * h))
        x, y = pts[-1]
        self._obst.append((x - h, y - h, 2 * h, 2 * h))

    @classmethod
    def _along(cls, pts, sp, dist: float) -> list:
        """Positions beside a line at its middle, then further towards either end."""
        out = []
        for f in (0.5, 0.38, 0.62, 0.26, 0.74):
            out += cls._beside(pts, sp, dist, at=f)[:2]
        return out

    @staticmethod
    def _beside(pts, sp, dist: float, at: float = 0.5) -> list:
        """Label positions on either side of a line (perpendicular offset) at fraction `at` of it."""
        i = min(len(pts) - 1, max(0, int(round((len(pts) - 1) * at))))
        d = pts[min(len(pts) - 1, i + 1)] - pts[max(0, i - 1)]
        n = np.array([-d[1], d[0]]) / (float(np.hypot(*d)) or 1.0)
        reach = abs(n[0]) * sp.w / 2 + abs(n[1]) * sp.h / 2 + dist
        mx, my = pts[i]
        out = []
        for sign in (1, -1) if n[1] <= 0 else (-1, 1):       # prefer the side above the line
            out.append((mx + sign * n[0] * reach, my + sign * n[1] * reach, "cm"))
        out += [(mx + sign * n[0] * (reach + sp.h), my + sign * n[1] * (reach + sp.h), "cm") for sign in (1, -1)]
        return out

    def _flush_texts(self, cr, placed: list) -> None:
        """Place queued labels around their anchor point, first free spot wins."""
        s = self.ctx.s
        for priority, sp, x, y, alpha, force, options in sorted(self._texts, key=lambda it: it[0]):
            gap = 14 * s
            options = options or [(x, y - gap, "cb"), (x, y + gap, "ct"), (x + gap * 1.5, y, "lm"),
                                  (x - gap * 1.5, y, "rm")]
            for k in (2.5, 4.0):                     # then a ring of farther spots
                options = options + [(x + math.cos(a) * gap * k, y + math.sin(a) * gap * k, "cm")
                                     for a in np.linspace(-math.pi / 2, 1.5 * math.pi, 8, endpoint=False)]
            chosen = None
            for ox, oy, anchor in options:
                rect = self._rect(sp, ox, oy, anchor)
                if self._free(rect, placed):
                    chosen = (ox, oy, anchor, rect)
                    break
            if chosen is None and force:
                ox, oy, anchor = options[0]
                chosen = (ox, oy, anchor, self._rect(sp, ox, oy, anchor))
            if chosen is None:
                continue
            placed.append(chosen[3])
            sp.draw(cr, chosen[0], chosen[1], anchor=chosen[2], alpha=alpha)

    def _free(self, rect, placed) -> bool:
        """True if `rect` stays clear of other labels (with a small margin), of drawn arrows, routes
        and pins, and of the frame edge."""
        x, y, w, h = rect
        m = 5 * self.ctx.s
        if x < m or y < m or x + w > self.ctx.width - m or y + h > self.ctx.height - m:
            return False
        for px, py, pw, ph in placed:
            ox = min(x + w + m, px + pw) - max(x - m, px)
            oy = min(y + h + m, py + ph) - max(y - m, py)
            if ox > 0 and oy > 0:
                return False
        inset = 2 * self.ctx.s
        for px, py, pw, ph in getattr(self, "_obst", ()):
            if (min(x + w - inset, px + pw) > max(x + inset, px)
                    and min(y + h - inset, py + ph) > max(y + inset, py)):
                return False
        return True

    def _labels(self, cr, o: geo.Ortho, t: float, active, placed: list) -> None:
        s = self.ctx.s
        labels = list(self.shot.get("label", []))
        for h, feat, a in active:
            if h.get("label", True):
                labels.append({"text": h.get("label_text") or h.get("name"), "lonlat": feat.label,
                               "kind": "country", "at": h.get("at", 0.0)})
        for lb in labels:
            a = ease.out_cubic(ease.progress(t, float(lb.get("at", 0.2)), 0.5))
            if a <= 0 or not lb.get("text"):
                continue
            x, y, vis = self._screen(o, lb["lonlat"])
            if not vis or not (-200 < x < self.ctx.width + 200 and -100 < y < self.ctx.height + 100):
                continue
            kind = lb.get("kind", "country")
            shadow = 0.9 if self.mstyle.get("label_shadow") else 0.0
            if kind == "sea":
                st = self.style("font_label", 28, "medium", color=(190, 228, 255) if shadow else (60, 90, 120),
                                upper=True, tracking=4 * s, shadow=shadow * 0.6)
            elif kind == "city":
                st = self.style("font_label", 30, "semibold", color=self.mstyle["label_fg"], shadow=shadow)
            else:
                size = 46 if lb.get("big") else 38
                st = self.style("font_label", size, "bold", color=self.mstyle["label_fg"], upper=True,
                                tracking=1.5 * s, shadow=shadow, shadow_blur=6)
            sp = text.sprite(str(lb["text"]), st)
            if kind == "city":
                draw.marker(cr, x, y, (255, 255, 255), r=5 * s, ring=(0, 0, 0), alpha=a)
                self._queue(sp, x, y, a, 1)
                continue
            if kind != "country":
                self._queue(sp, x, y + sp.h / 2 + 14 * s, a, 4)
                continue
            edge = 8 * s
            cx = min(max(x, edge + sp.w / 2), self.ctx.width - edge - sp.w / 2)
            if abs(cx - x) < sp.w * 0.6:              # nudge labels of countries cut by the frame
                x = cx
            for dy in (0.0, 0.9, -0.9, 1.8):
                rect = (x - sp.w / 2, y + dy * sp.h - sp.h / 2, sp.w, sp.h)
                if self._free(rect, placed):
                    placed.append(rect)
                    sp.draw(cr, x, y + dy * sp.h, anchor="cm", alpha=a, scale=0.94 + 0.06 * a)
                    break

    def _hud_sprite(self, cam: geo.Camera):
        st = TextStyle(role="mono", size=int(17 * self.ctx.s), weight="medium", color=self.theme["fg"])
        lat = f"{abs(cam.lat):.4f}°{'N' if cam.lat >= 0 else 'S'}"
        lon = f"{abs(cam.lon):.4f}°{'E' if cam.lon >= 0 else 'W'}"
        return text.sprite(f"{lat}  {lon}", st)

    def _hud(self, cr, cam: geo.Camera) -> None:
        s, W = self.ctx.s, self.ctx.width
        self._hud_sprite(cam).draw(cr, W - 48 * s, 40 * s, anchor="rt", alpha=0.75)
        cr.set_line_width(1)
        draw.rgb(cr, self.theme["fg"], 0.35)
        for i in range(0, 41):
            x = W * 0.2 + i * (W * 0.6 / 40)
            h = 10 * s if i % 5 == 0 else 5 * s
            cr.move_to(x, 22 * s)
            cr.line_to(x, 22 * s + h)
        cr.stroke()
